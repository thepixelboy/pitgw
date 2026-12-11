"""One bounded Pi RPC conversation over a fresh subprocess generation."""

import asyncio
import errno
import os
import re
import signal
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pitgw.config.models import AdapterConfig
from pitgw.config.validation import inherited_environment
from pitgw.protocol.framing import decode_frame, encode_frame
from pitgw.protocol.schema import Outcome, OutcomeReason
from pitgw.sessions.registry import Session, Sessions


class ProviderFailure(StrEnum):
    BILLING = "provider_billing"
    AUTH = "provider_auth"
    REQUEST = "provider_request"
    RATE_LIMIT = "provider_rate_limit"
    TIMEOUT = "provider_timeout"
    UNAVAILABLE = "provider_unavailable"
    NETWORK = "provider_network"
    TLS = "provider_tls"
    OTHER = "provider_unknown"


_HTTP_FAILURES = {
    400: ProviderFailure.REQUEST,
    401: ProviderFailure.AUTH,
    402: ProviderFailure.BILLING,
    403: ProviderFailure.AUTH,
    404: ProviderFailure.REQUEST,
    408: ProviderFailure.TIMEOUT,
    422: ProviderFailure.REQUEST,
    429: ProviderFailure.RATE_LIMIT,
    500: ProviderFailure.UNAVAILABLE,
    502: ProviderFailure.UNAVAILABLE,
    503: ProviderFailure.UNAVAILABLE,
    504: ProviderFailure.TIMEOUT,
    529: ProviderFailure.UNAVAILABLE,
}
_HTTP_STATUS = re.compile(
    r"(?:^\s*|\b(?:http|status(?:\s+code)?)\s*[:=]?\s*)([45][0-9]{2})\b"
)

type FailureStage = Literal[
    "session_prepare",
    "spawn",
    "preflight",
    "prompt",
    "final_state",
    "shutdown",
    "cancel",
    "transcript",
    "cleanup",
]
type FailureDetail = (
    ProviderFailure
    | Literal[
        "unexpected_rpc",
        "unexpected_eof",
        "invalid_frame",
        "output_limit",
        "locator_changed",
        "nonzero_exit",
        "deadline",
        "io_error",
        "executable_missing",
        "permission_denied",
        "invalid_executable",
        "abort_unverified",
        "process_group_unverified",
        "transcript_rejected",
        "transcript_recovery_failed",
        "registry_error",
        "internal_error",
    ]
)


class NativeError(Exception):
    """Native output could not establish the required lifecycle evidence."""

    def __init__(self, detail: FailureDetail = "unexpected_rpc") -> None:
        super().__init__()
        self.detail = detail


class CleanupError(Exception):
    """The service must exit so systemd can clean up its entire unit."""


@dataclass
class Run:
    outcome: Outcome = "uncertain"
    reason: OutcomeReason | None = "completion_unverified"
    locator: tuple[str, str] | None = None
    text: str | None = None
    stage: FailureStage | None = None
    detail: FailureDetail | None = None


def _provider_failure(error: object) -> ProviderFailure:
    if not isinstance(error, str):
        return ProviderFailure.OTHER
    # Provider text is untrusted. Only return a fixed diagnostic category.
    sample = error[:4096].casefold()
    status = _HTTP_STATUS.search(sample)
    if status and (code := int(status[1])) in _HTTP_FAILURES:
        return _HTTP_FAILURES[code]
    for kind, terms in (
        (ProviderFailure.BILLING, ("payment required", "insufficient credits")),
        (
            ProviderFailure.AUTH,
            ("invalid api key", "unauthorized", "authentication failed"),
        ),
        (ProviderFailure.RATE_LIMIT, ("rate limit", "too many requests")),
        (ProviderFailure.UNAVAILABLE, ("overloaded", "service unavailable")),
        (ProviderFailure.TLS, ("certificate", "tls")),
        (ProviderFailure.TIMEOUT, ("timed out", "timeout")),
        (
            ProviderFailure.NETWORK,
            ("econnreset", "econnrefused", "enotfound", "fetch failed"),
        ),
    ):
        if any(term in sample for term in terms):
            return kind
    return ProviderFailure.OTHER


def _signal(process: asyncio.subprocess.Process, sig: int) -> bool:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        return False
    return True


async def _reap(process: asyncio.subprocess.Process, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await process.wait()
            if not _signal(process, 0):
                return
    except TimeoutError:
        pass
    for sig in (signal.SIGTERM, signal.SIGKILL):
        _signal(process, sig)
        try:
            async with asyncio.timeout(seconds):
                await process.wait()
                while _signal(process, 0):
                    await asyncio.sleep(0.05)
                return
        except TimeoutError:
            continue
    raise CleanupError


class Exchange:
    def __init__(
        self, process: asyncio.subprocess.Process, config: AdapterConfig
    ) -> None:
        if process.stdin is None or process.stdout is None:
            raise CleanupError
        self.stdin, self.stdout = process.stdin, process.stdout
        self.limits = config.limits
        self.total = 0

    async def send(
        self, command: str, *, request_id: str | None = None, **params: str
    ) -> None:
        self.stdin.write(
            encode_frame(
                {"id": request_id or command, "type": command, **params},
                self.limits.max_request_bytes,
            )
        )
        await self.stdin.drain()

    async def read(self) -> dict[str, object] | None:
        try:
            raw = await self.stdout.readline()
        except ValueError:
            raise NativeError("output_limit") from None
        if not raw:
            return None
        self.total += len(raw)
        if self.total > self.limits.max_operation_output_bytes:
            raise NativeError("output_limit")
        return decode_frame(raw, self.limits.max_event_bytes)

    async def state(self, request_id: str) -> tuple[str, str]:
        await self.send("get_state", request_id=request_id)
        record = await self.read()
        if record is None:
            raise NativeError("unexpected_eof")
        if (
            record.get("type") != "response"
            or record.get("id") != request_id
            or record.get("command") != "get_state"
            or record.get("success") is not True
        ):
            raise NativeError
        data = record.get("data")
        if (
            not isinstance(data, dict)
            or data.get("isStreaming") is not False
            or data.get("isCompacting") is not False
            or type(data.get("pendingMessageCount")) is not int
            or data["pendingMessageCount"] != 0
        ):
            raise NativeError
        native_id, path = data.get("sessionId"), data.get("sessionFile")
        if not isinstance(native_id, str) or not isinstance(path, str):
            raise NativeError
        return native_id, path

    async def prompt(self, text: str) -> str | ProviderFailure:
        await self.send("prompt", message=text)
        acknowledged = settled = started = False
        answer: str | ProviderFailure | None = None
        while not (acknowledged and settled):
            record = await self.read()
            if record is None:
                raise NativeError("unexpected_eof")
            kind = record.get("type")
            if settled and kind != "response":
                raise NativeError
            if kind == "response":
                data = record.get("data")
                if (
                    acknowledged
                    or record.get("id") != "prompt"
                    or record.get("command") != "prompt"
                    or record.get("success") is not True
                    or not isinstance(data, dict)
                    or data.get("disposition") != "started"
                ):
                    raise NativeError
                acknowledged = True
            elif kind == "agent_start":
                started = True
                answer = None
            elif kind == "agent_settled":
                if not started or record.get("aborted") is not False:
                    raise NativeError
                settled = True
            elif kind == "extension_ui_request":
                raise NativeError
            elif kind == "message_end":
                message = record.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    # A failed attempt can precede Pi's own retry. Only the
                    # final assistant outcome counts once the agent settles.
                    answer = (
                        _provider_failure(message.get("errorMessage"))
                        if message.get("stopReason") == "error"
                        else self.answer(message)
                    )
        if answer is None:
            raise NativeError
        return answer

    def answer(self, message: dict[str, object]) -> str | None:
        stop = message.get("stopReason")
        if stop == "toolUse":
            return None
        if stop not in ("stop", "length"):
            raise NativeError
        blocks = message.get("content")
        if not isinstance(blocks, list):
            raise NativeError
        parts: list[str] = []
        size = 0
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "text":
                part = block.get("text")
                if not isinstance(part, str):
                    raise NativeError
                size += len(part.encode())
                if size > self.limits.max_response_text_bytes:
                    raise NativeError("output_limit")
                parts.append(part)
        return "".join(parts)


async def run(
    config: AdapterConfig,
    sessions: Sessions,
    session: Session,
    text: str,
    cancel: asyncio.Event,
) -> Run:
    pi, limits = config.pi, config.limits
    if cancel.is_set():
        return Run("cancelled", "cancel_requested")
    folder = sessions.root / session.generation
    argv = [pi.executable, *pi.args, "--mode", "rpc", "--session-dir", str(folder)]
    if not pi.enable_tools:
        argv.append("--no-tools")
    if not pi.enable_extensions:
        argv += ["--no-extensions", "--no-mcp"]
    argv += ["--no-skills", "--no-prompt-templates", "--no-context-files"]
    if session.filename is not None:
        argv += ["--session", str(folder / session.filename)]

    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=pi.working_directory,
            env=inherited_environment(pi.inherit_environment, os.environ),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=limits.max_event_bytes + 1,
        )
    except OSError as error:
        detail: FailureDetail = "io_error"
        match error.errno:
            case errno.ENOENT:
                detail = "executable_missing"
            case errno.EACCES | errno.EPERM:
                detail = "permission_denied"
            case errno.ENOEXEC:
                detail = "invalid_executable"
        return Run("failed", "startup_failed", stage="spawn", detail=detail)
    exchange = Exchange(process, config)

    initial: tuple[str, str] | None = None
    dispatched = False
    stage: FailureStage = "preflight"

    async def converse() -> Run:
        nonlocal initial, dispatched, stage
        async with asyncio.timeout(limits.startup_timeout_seconds):
            initial = await exchange.state("preflight")
            sessions.check_locator(session, *initial)
        async with asyncio.timeout(limits.execution_timeout_seconds):
            dispatched = True
            stage = "prompt"
            reply = await exchange.prompt(text)
            stage = "final_state"
            if await exchange.state("final") != initial:
                raise NativeError("locator_changed")
        stage = "shutdown"
        exchange.stdin.close()
        async with asyncio.timeout(limits.shutdown_timeout_seconds):
            if await exchange.read() is not None:
                raise NativeError
            if await process.wait() != 0:
                raise NativeError("nonzero_exit")
        if isinstance(reply, ProviderFailure):
            # Preserve the interruption marker and failed transcript evidence.
            return Run("failed", "native_failure", stage="prompt", detail=reply)
        return Run("succeeded", None, initial, reply)

    dialog = asyncio.create_task(converse())
    cancelling = asyncio.create_task(cancel.wait())
    try:
        await asyncio.wait((dialog, cancelling), return_when=asyncio.FIRST_COMPLETED)
        if dialog.done():
            return dialog.result()
        dialog.cancel()
        await asyncio.gather(dialog, return_exceptions=True)
        try:
            async with asyncio.timeout(limits.cancel_timeout_seconds):
                await exchange.send("abort")
                aborted = acknowledged = False
                while (record := await exchange.read()) is not None:
                    if record.get("type") == "agent_settled":
                        aborted = record.get("aborted") is True
                    elif aborted and record.get("type") == "agent_start":
                        raise NativeError
                    if record.get("type") == "response" and record.get("id") == "abort":
                        acknowledged = (
                            record.get("success") is True
                            and record.get("command") == "abort"
                        )
                    if acknowledged and (aborted or not dispatched):
                        # Pi stops forwarding lifecycle events on stdin EOF.
                        exchange.stdin.close()
                if await process.wait() != 0:
                    raise NativeError
                if acknowledged and (aborted or not dispatched):
                    return Run(
                        "cancelled", "cancel_requested", initial if dispatched else None
                    )
        except (OSError, ValueError, NativeError):
            pass
        return Run(
            "uncertain",
            "cancellation_unverified",
            stage="cancel",
            detail="abort_unverified",
        )
    except TimeoutError:
        return Run("interrupted", "deadline_exceeded", stage=stage, detail="deadline")
    except NativeError as error:
        return Run(stage=stage, detail=error.detail)
    except OSError:
        return Run(stage=stage, detail="io_error")
    except ValueError:
        return Run(stage=stage, detail="invalid_frame")
    finally:
        dialog.cancel()
        cancelling.cancel()
        exchange.stdin.close()

        # Drain discarded output while reaping so a full stdout pipe cannot block wait.
        async def drain() -> None:
            while await exchange.stdout.read(65536):
                pass

        await asyncio.gather(dialog, cancelling, return_exceptions=True)
        discard = asyncio.create_task(drain())
        try:
            await _reap(process, limits.shutdown_timeout_seconds)
        except OSError:
            raise CleanupError from None
        finally:
            discard.cancel()
            await asyncio.gather(discard, return_exceptions=True)
