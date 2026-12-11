"""The production handlers with a synthetic bot and a real local Pi fixture process."""

import asyncio
import fcntl
import json
import os
import shlex
import sys
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Bot, Update
from telegram.ext import ContextTypes

from pitgw import cli, native
from pitgw.adapter import Active, Adapter
from pitgw.config import ConfigError
from pitgw.config.models import (
    AdapterConfig,
    GatewayConfig,
    GatewayLimits,
    RPCClient,
    Storage,
    Telegram,
)
from pitgw.gateway import Gateway
from pitgw.ipc.client import ConnectionFailure
from pitgw.ipc.server import AdapterServer
from pitgw.policy import Method
from pitgw.protocol.framing import decode_frame, encode_frame
from pitgw.protocol.schema import Admission, CancelParams, Event, StatusResult
from pitgw.sessions.registry import Session
from tests.integration.test_ipc_transport import accepted, connect_client
from tests.integration.test_ipc_transport import config as config

_SIMULATOR = Path(__file__).parents[1] / "fixtures" / "pi_rpc_simulator.py"


@pytest.fixture
def workspace() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        yield Path(name).resolve()


def workload(root: Path, scenario: str) -> str:
    path = root / "synthetic-pi"
    command = shlex.join(
        (
            sys.executable,
            str(_SIMULATOR),
            "--scenario",
            scenario,
            "--ready-marker",
            str(root / "active-cancel-ready"),
        )
    )
    path.write_text(f'#!/bin/sh\numask 077\nexec {command} "$@"\n', encoding="utf-8")
    path.chmod(0o700)
    return str(path)


@pytest.mark.asyncio
async def test_gateway_prompt_delivery_restore_and_replacement(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "early-events"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    bot_db = workspace / "gateway.db"
    gateway = Gateway(
        GatewayConfig(
            Telegram(allowed_user_ids=(10, 11)),
            RPCClient(config.server.socket_path, "synthetic"),
            Storage(str(bot_db)),
            GatewayLimits(),
            config.logging,
            os.geteuid(),
        )
    )
    bot = MagicMock(spec=Bot)
    bot.send_message = AsyncMock()
    bot.send_chat_action = AsyncMock()
    ctx = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx.bot.username = "test_bot"

    def update(number: int, user: int, text: str) -> Update:
        return Update.de_json(
            {
                "update_id": number,
                "message": {
                    "message_id": number,
                    "date": 1,
                    "chat": {"id": user, "type": "private"},
                    "from": {"id": user, "is_bot": False, "first_name": "Synthetic"},
                    "text": text,
                },
            },
            bot,
        )

    async def send(number: int, user: int, text: str) -> None:
        await gateway.update(update(number, user, text), ctx)
        async with asyncio.timeout(5):
            await asyncio.gather(*tuple(gateway.deliveries))

    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        gateway.client = await connect_client(config)
        try:
            await send(1, 999, "unauthorized")
            assert not bot.send_message.await_count
            bot.send_chat_action.assert_not_awaited()
            await send(2, 10, "Synthetic prompt")
            assert bot.send_message.call_args.kwargs["text"] == "Synthetic answer."
            bot.send_chat_action.assert_awaited_once()
            assert bot.send_chat_action.await_args.kwargs["chat_id"] == 10
            assert bot.send_chat_action.await_args.kwargs["action"] == "typing"
            first = adapter.sessions.get(10)
            assert first is not None and first.filename is not None
            previous = transcripts / first.generation / first.filename
            assert len(previous.read_text().splitlines()) == 2
            await send(2, 10, "Duplicate")
            assert len(previous.read_text().splitlines()) == 2
            await send(3, 10, "Restore exact transcript")
            assert len(previous.read_text().splitlines()) == 3
            await send(4, 11, "Separate history")
            other = adapter.sessions.get(11)
            assert other is not None and other.generation != first.generation
            assert len(previous.read_text().splitlines()) == 3
            previous.write_text("invalid history")
            bot.send_chat_action.reset_mock()
            await send(5, 10, "/new@test_bot")
            bot.send_chat_action.assert_not_awaited()
            assert "New conversation" in bot.send_message.call_args.kwargs["text"]
            assert previous.read_text() == "invalid history"
            for db in (bot_db, Path(config.storage.database_path)):
                assert b"Synthetic answer" not in db.read_bytes()
                assert b"Synthetic prompt" not in db.read_bytes()
        finally:
            await gateway.shutdown(None)
            await adapter.close()


@pytest.mark.asyncio
async def test_busy_and_cancellation_are_global_but_routed_by_owner(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "active-cancel"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                while not (workspace / "active-cancel-ready").exists():
                    await asyncio.sleep(0.01)
            busy = await client.request(
                11,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert not busy["ok"] and busy["error"]["code"] == "busy"
            params: CancelParams = {
                "operation_id": cast(Admission, response["result"])["operation_id"],
                "session_generation": None,
            }
            denied = await client.request(11, Method.CANCEL, params)
            assert not denied["ok"] and denied["error"]["code"] == "stale_operation"
            assert (await client.request(10, Method.CANCEL, params))["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "cancelled"
            assert not adapter.fatal.is_set()
        await adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "stage", "detail"),
    [
        ("post-settlement", "final_state", "unexpected_rpc"),
        ("malformed", "prompt", "invalid_frame"),
        ("handled", "prompt", "unexpected_rpc"),
        ("process-exit", "prompt", "unexpected_eof"),
    ],
)
async def test_uncertain_work_is_preserved_and_never_resubmitted(
    config: AdapterConfig,
    workspace: Path,
    scenario: str,
    stage: str,
    detail: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, scenario),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "uncertain"
            assert "text" not in event["data"]
    await adapter.close()
    assert caplog.messages == [
        f"adapter_operation_failed operation=prompt stage={stage} outcome=uncertain "
        f"reason=completion_unverified detail={detail}"
    ]

    restarted = Adapter(config)
    previous = restarted.sessions.get(10)
    assert previous is not None and previous.interrupted
    folder = transcripts / previous.generation
    evidence = {item.name: item.read_bytes() for item in folder.iterdir()}
    async with AdapterServer(config, restarted.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            status = await client.request(10, Method.STATUS, {})
            assert status["ok"]
            result = cast(StatusResult, status["result"])
            assert result["session_state"] == "recovery_required"
            retry = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": previous.generation,
                },
            )
            assert not retry["ok"] and retry["error"]["code"] == "recovery_required"
            replacement = await client.request(
                10,
                Method.NEW_SESSION,
                {
                    "expected_generation": previous.generation,
                },
            )
            assert replacement["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "succeeded"
            assert event["data"]["result_generation"] != previous.generation
    await restarted.close()
    assert {item.name: item.read_bytes() for item in folder.iterdir()} == evidence


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "outcome", "reason", "stage", "detail", "attempts"),
    [
        ("retry", "succeeded", None, None, None, ["error", "stop"]),
        (
            "retry-exhausted",
            "failed",
            "native_failure",
            "prompt",
            "provider_unavailable",
            ["error", "error"],
        ),
        (
            "provider-error",
            "failed",
            "native_failure",
            "prompt",
            "provider_billing",
            ["error"],
        ),
        ("retry-hold", "cancelled", "cancel_requested", None, None, ["error"]),
        (
            "retry-hold",
            "interrupted",
            "deadline_exceeded",
            "prompt",
            "deadline",
            ["error"],
        ),
        (
            "bad-transcript",
            "uncertain",
            "session_inconsistent",
            "transcript",
            "transcript_rejected",
            ["stop"],
        ),
        (
            "transcript-recovery-fault",
            "uncertain",
            "session_inconsistent",
            "transcript",
            "transcript_recovery_failed",
            ["stop"],
        ),
        (
            "spawn-missing",
            "failed",
            "startup_failed",
            "spawn",
            "executable_missing",
            [],
        ),
    ],
)
async def test_native_retry_and_failure_diagnostics(
    config: AdapterConfig,
    workspace: Path,
    scenario: str,
    outcome: str,
    reason: str | None,
    stage: str | None,
    detail: str | None,
    attempts: list[str],
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    recovery_fault = scenario == "transcript-recovery-fault"
    executable = (
        str(workspace / "missing-pi")
        if scenario == "spawn-missing"
        else workload(workspace, "bad-transcript" if recovery_fault else scenario)
    )
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=executable,
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    if outcome == "interrupted":
        config = replace(
            config, limits=replace(config.limits, execution_timeout_seconds=0.5)
        )
    adapter = Adapter(config)
    if recovery_fault:
        mark_unusable = MagicMock(
            side_effect=RuntimeError("synthetic-private-recovery-exception")
        )
        monkeypatch.setattr(adapter.sessions, "mark_unusable", mark_unusable)
        loop = asyncio.get_running_loop()
        asyncio_errors = MagicMock(wraps=loop.call_exception_handler)
        monkeypatch.setattr(loop, "call_exception_handler", asyncio_errors)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10,
                Method.PROMPT,
                {"text": "synthetic-private-prompt", "expected_generation": None},
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                if outcome == "cancelled":
                    while not (workspace / "active-cancel-ready").exists():
                        await asyncio.sleep(0.01)
                    operation = cast(Admission, response["result"])
                    cancelled = await client.request(
                        10,
                        Method.CANCEL,
                        {
                            "operation_id": operation["operation_id"],
                            "session_generation": None,
                        },
                    )
                    assert cancelled["ok"]
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            data = event["data"]
            assert (data["outcome"], data["reason"]) == (outcome, reason)
            if outcome == "succeeded":
                assert data["text"] == "Synthetic answer."
            else:
                assert "text" not in data
            assert adapter.fatal.is_set() is recovery_fault
            session = adapter.sessions.get(10)
            assert session is not None
            assert session.interrupted is (outcome not in {"succeeded", "cancelled"})
            if session.interrupted:
                refused = await client.request(
                    10,
                    Method.PROMPT,
                    {
                        "text": "synthetic-private-prompt",
                        "expected_generation": session.generation,
                    },
                )
                assert not refused["ok"] and refused["error"]["code"] == (
                    "unavailable" if recovery_fault else "recovery_required"
                )
    await adapter.close()
    if recovery_fault:
        mark_unusable.assert_called_once()
        task = adapter.task
        assert task is not None and task.done() and task.exception() is None
        adapter.task = None
        del task
        await asyncio.sleep(0)
        asyncio_errors.assert_not_called()

    evidence = list(transcripts.glob("*/*.jsonl"))
    assert len(evidence) == int(bool(attempts))
    if evidence:
        rows = [json.loads(line) for line in evidence[0].read_text().splitlines()]
        assert [row["message"]["stopReason"] for row in rows[1:]] == attempts
    assert caplog.messages == (
        []
        if stage is None
        else [
            f"adapter_operation_failed operation=prompt stage={stage} "
            f"outcome={outcome} reason={reason} detail={detail}"
        ]
    )
    captured = capfd.readouterr()
    assert "synthetic-private-" not in caplog.text + captured.out + captured.err
    if recovery_fault:
        assert "Traceback" not in captured.err


@pytest.mark.asyncio
async def test_stalled_subprocess_shutdown_escalates(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "stalled-shutdown"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
        limits=replace(config.limits, shutdown_timeout_seconds=0.15),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10, Method.PROMPT, {"text": "synthetic", "expected_generation": None}
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "interrupted"
            assert event["data"]["reason"] == "deadline_exceeded"
            assert not adapter.fatal.is_set()
            session = adapter.sessions.get(10)
            assert session is not None and session.interrupted
    await adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_order", ["settled-first", "ack-first", "no-settlement"])
async def test_abort_waits_for_evidence_before_closing_stdin(
    config: AdapterConfig,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    reply_order: str,
) -> None:
    config = replace(
        config,
        pi=replace(
            config.pi,
            working_directory=str(workspace),
            session_directory=str(workspace),
        ),
        limits=replace(config.limits, cancel_timeout_seconds=0.1),
    )
    sessions = Adapter(config).sessions
    session = sessions.replace(10)
    path = sessions.root / session.generation / "synthetic-1.jsonl"
    stdout = asyncio.StreamReader()
    stdin = MagicMock(spec=asyncio.StreamWriter)
    stdin.drain = AsyncMock()
    cancellation = asyncio.Event()
    closed = asyncio.Event()
    stdin.is_closing.side_effect = closed.is_set

    def close() -> None:
        if not closed.is_set():
            closed.set()
            stdout.feed_eof()

    stdin.close.side_effect = close

    def reply(record: dict[str, object]) -> None:
        # Pi's EOF shutdown stops forwarding lifecycle events.
        if not closed.is_set():
            stdout.feed_data(encode_frame(record, 4096))

    def write(frame: bytes) -> None:
        request = decode_frame(frame, 4096)
        success = {
            "type": "response",
            "id": request["id"],
            "command": request["type"],
            "success": True,
        }
        if request["type"] == "get_state":
            reply(
                {
                    **success,
                    "data": {
                        "sessionId": "synthetic-1",
                        "sessionFile": str(path),
                        "isStreaming": False,
                        "isCompacting": False,
                        "pendingMessageCount": 0,
                    },
                }
            )
        elif request["type"] == "prompt":
            reply({**success, "data": {"disposition": "started"}})
            cancellation.set()
        else:
            assert request["type"] == "abort"
            settled: dict[str, object] = {"type": "agent_settled", "aborted": True}
            records = (
                [settled, success]
                if reply_order == "settled-first"
                else [success, settled]
                if reply_order == "ack-first"
                else [success]
            )
            for record in records:
                asyncio.get_running_loop().call_soon(reply, record)

    async def exit_after_eof() -> int:
        await closed.wait()
        return 0

    stdin.write.side_effect = write
    child = MagicMock(spec=asyncio.subprocess.Process)
    child.stdin, child.stdout = stdin, stdout
    child.wait = AsyncMock(side_effect=exit_after_eof)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=child)
    )
    monkeypatch.setattr(native, "_signal", lambda *args: False)
    async with asyncio.timeout(2):
        result = await native.run(config, sessions, session, "synthetic", cancellation)

    assert closed.is_set()
    if reply_order == "no-settlement":
        assert (result.outcome, result.reason) == (
            "uncertain",
            "cancellation_unverified",
        )
    else:
        assert (result.outcome, result.reason) == ("cancelled", "cancel_requested")
        assert result.locator == ("synthetic-1", str(path))


@pytest.mark.asyncio
@pytest.mark.parametrize("rejection", ["busy", "adapter-busy", "rate-limit"])
async def test_rejected_telegram_update_is_not_run_after_redelivery(
    config: AdapterConfig,
    workspace: Path,
    rejection: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = GatewayConfig(
        Telegram(allowed_user_ids=(10,)),
        RPCClient(config.server.socket_path, "synthetic"),
        Storage(str(workspace / "gateway.db")),
        GatewayLimits(rate_limit_messages=1),
        config.logging,
        os.geteuid(),
    )
    first = Gateway(settings)
    bot = MagicMock(spec=Bot)
    bot.send_message = AsyncMock()
    bot.send_chat_action = AsyncMock()
    ctx = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx.bot.username = "test_bot"

    def update(number: int) -> Update:
        return Update.de_json(
            {
                "update_id": number,
                "message": {
                    "message_id": number,
                    "date": 1,
                    "chat": {"id": 10, "type": "private"},
                    "from": {"id": 10, "is_bot": False, "first_name": "Synthetic"},
                    "text": "synthetic prompt",
                },
            },
            bot,
        )

    if rejection == "busy":

        async def hold_delivery() -> None:
            await asyncio.Event().wait()

        task = asyncio.create_task(hold_delivery())
        first.deliveries.add(task)
        expected = "Nothing was queued"
    elif rejection == "adapter-busy":
        client = MagicMock()
        client.request = AsyncMock(
            side_effect=[
                {"ok": True, "result": {"session_generation": None}},
                {"ok": False, "error": {"code": "busy"}},
            ]
        )
        monkeypatch.setattr(first, "get_client", AsyncMock(return_value=client))
        expected = "Pi is busy. Nothing was queued."
    else:
        assert not first.over_limit(10)
        expected = "Rate limit reached"
    try:
        await first.update(update(42), ctx)
        assert expected in bot.send_message.call_args.kwargs["text"]
        bot.send_chat_action.assert_not_awaited()
    finally:
        await first.shutdown(None)
    bot.send_message.reset_mock()
    restarted = Gateway(settings)
    get_client = AsyncMock(side_effect=ConnectionFailure("synthetic adapter"))
    monkeypatch.setattr(restarted, "get_client", get_client)
    await restarted.update(update(42), ctx)
    get_client.assert_not_awaited()
    bot.send_message.assert_not_awaited()

    await restarted.update(update(43), ctx)
    get_client.assert_awaited_once()


@pytest.fixture
def service_cgroup(workspace: Path) -> tuple[Path, Path, Path]:
    membership = workspace / "membership"
    membership.write_text("0::/system.slice/pitgw-rpc.service\n")
    hierarchy = workspace / "cgroups"
    unit = hierarchy / "system.slice/pitgw-rpc.service"
    unit.mkdir(parents=True)
    (unit / "cgroup.stat").write_text("nr_descendants 0\nnr_dying_descendants 0\n")
    (unit / "cgroup.procs").write_text(f"{os.getpid()}\n")
    return membership, hierarchy, unit


def test_startup_verification_accepts_only_the_current_process(
    service_cgroup: tuple[Path, Path, Path],
) -> None:
    membership, hierarchy, _ = service_cgroup
    cli._verify_adapter_unit(membership, hierarchy)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remaining", ["previous-pi", "subgroup", "unreadable", "wrong-unit"]
)
async def test_admission_stays_closed_without_clean_unit(
    config: AdapterConfig,
    service_cgroup: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    remaining: str,
) -> None:
    membership, hierarchy, unit = service_cgroup
    if remaining == "previous-pi":
        (unit / "cgroup.procs").write_text(f"{os.getpid()}\n{os.getpid() + 1}\n")
    elif remaining == "subgroup":
        (unit / "cgroup.stat").write_text("nr_descendants 1\n")
    elif remaining == "unreadable":
        (unit / "cgroup.procs").unlink()
    else:
        membership.write_text("0::/system.slice\n")
    verify = cli._verify_adapter_unit
    monkeypatch.setattr(
        cli, "_verify_adapter_unit", lambda *_: verify(membership, hierarchy)
    )
    adapter = MagicMock(
        side_effect=AssertionError("adapter initialized before unit check")
    )
    monkeypatch.setattr(cli, "Adapter", adapter)

    with pytest.raises(ConfigError):
        await cli._serve_adapter(config)
    adapter.assert_not_called()
    assert not Path(config.server.socket_path).exists()


@pytest.mark.asyncio
async def test_maintenance_lock_fences_database_mutations_and_survives_disconnect(
    config: AdapterConfig,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = workspace / "sessions"
    sessions.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            working_directory=str(workspace),
            session_directory=str(sessions),
        ),
    )
    path = workspace / "maintenance"
    path.touch()
    started, release = asyncio.Event(), asyncio.Event()
    with path.open("rb") as service, path.open("rb") as maintenance:
        adapter = Adapter(config, service.fileno())
        execute = adapter.execute

        async def hold(
            operation: Active,
            session: Session | None,
            text: str | None,
            emit: Callable[[Event], None],
        ) -> None:
            started.set()
            await release.wait()
            await execute(operation, session, text, emit)

        monkeypatch.setattr(adapter, "execute", hold)
        async with AdapterServer(config, adapter.handle, peer_reader=accepted):
            try:
                fcntl.flock(maintenance, fcntl.LOCK_EX | fcntl.LOCK_NB)
                async with await connect_client(config) as client:
                    assert (await client.request(10, Method.STATUS, {}))["ok"]
                    for reply in (
                        await client.request(
                            10, Method.NEW_SESSION, {"expected_generation": None}
                        ),
                        await client.request(
                            10,
                            Method.PROMPT,
                            {"expected_generation": None, "text": "test"},
                        ),
                    ):
                        assert (
                            not reply["ok"] and reply["error"]["code"] == "unavailable"
                        )
                    assert adapter.active is None
                    assert adapter.sessions.get(10) is None
                    fcntl.flock(maintenance, fcntl.LOCK_UN)
                    accepted_reply = await client.request(
                        10, Method.NEW_SESSION, {"expected_generation": None}
                    )
                    assert accepted_reply["ok"]
                    await asyncio.wait_for(started.wait(), 2)
                with pytest.raises(BlockingIOError):
                    fcntl.flock(maintenance, fcntl.LOCK_EX | fcntl.LOCK_NB)
                assert adapter.task is not None
                release.set()
                await asyncio.wait_for(adapter.task, 2)
                fcntl.flock(maintenance, fcntl.LOCK_EX | fcntl.LOCK_NB)
                assert adapter.sessions.get(10) is not None
            finally:
                release.set()
                await adapter.close()
