"""Synthetic Pi 1.8.0-style pipe fixture. These scenarios are not real Pi tests."""

import argparse
import json
import signal
import sys
import time
from pathlib import Path
from threading import Event

SCENARIOS = (
    "success",
    "early-events",
    "retry",
    "retry-exhausted",
    "retry-hold",
    "provider-error",
    "bad-transcript",
    "startup-cancel",
    "preflight-cancel",
    "preflight-late-start",
    "active-cancel",
    "queued",
    "handled",
    "post-settlement",
    "extension-ui",
    "malformed",
    "oversized",
    "truncated",
    "process-exit",
    "delayed",
    "missing",
    "stalled-shutdown",
    "session-veto",
)


def emit(record: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def response(
    command: dict[str, object],
    data: dict[str, object] | None = None,
    *,
    error: str | None = None,
) -> None:
    record: dict[str, object] = {
        "type": "response",
        "command": command.get("type"),
        "success": error is None,
    }
    if "id" in command:
        record["id"] = command["id"]
    if data is not None:
        record["data"] = data
    if error is not None:
        record["error"] = error
    emit(record)


class Simulator:
    def __init__(self, scenario: str, root: Path, delay: float, size: int) -> None:
        self.scenario = scenario
        self.root = root
        self.cwd = Path.cwd()
        self.delay = delay
        self.size = size
        self.session = 1
        self.messages = 0
        self.ready_marker: Path | None = None
        self.pending: dict[str, object] | None = None
        self.streaming = False
        self.ui_id: str | None = None

    @property
    def transcript(self) -> Path:
        return self.root / f"synthetic-{self.session}.jsonl"

    def state(self) -> dict[str, object]:
        return {
            "model": {"id": "synthetic-model", "provider": "synthetic"},
            "thinkingLevel": "off",
            "isStreaming": self.streaming,
            "isCompacting": False,
            "steeringMode": "one-at-a-time",
            "followUpMode": "one-at-a-time",
            "sessionFile": str(self.transcript),
            "sessionId": f"synthetic-{self.session}",
            "autoCompactionEnabled": False,
            "messageCount": self.messages,
            "pendingMessageCount": 0,
        }

    def start(self) -> None:
        self.streaming = True
        emit({"type": "agent_start"})
        emit({"type": "turn_start"})

    def finish_prompt(self, *, retried: bool = False) -> None:
        assistant: dict[str, object] = {
            "role": "assistant",
            "content": [{"type": "text", "text": "Synthetic answer."}],
            "api": "openai-completions",
            "provider": "synthetic",
            "model": "synthetic-model",
            "usage": {
                "input": 1,
                "output": 1,
                "cacheRead": 0,
                "cacheWrite": 0,
                "totalTokens": 2,
            },
            "stopReason": "stop",
            "timestamp": 1,
        }
        emit({"type": "message_end", "message": assistant})
        if retried:
            emit({"type": "auto_retry_end", "success": True, "attempt": 1})
        emit({"type": "turn_end", "message": assistant, "toolResults": []})
        emit({"type": "agent_end", "messages": [assistant], "willRetry": False})
        self.persist(assistant)
        self.settle()
        if self.scenario == "post-settlement":
            self.start()

    def settle(self) -> None:
        self.streaming = False
        emit({"type": "agent_settled", "aborted": False})
        self.pending = None

    def fail_attempt(self, status: int, *, will_retry: bool) -> None:
        assistant: dict[str, object] = {
            "role": "assistant",
            "content": [{"type": "text", "text": "synthetic-private-response"}],
            "stopReason": "error",
            "errorMessage": f"HTTP {status}: Authorization: synthetic-private-key",
        }
        if self.scenario == "provider-error":
            sys.stderr.write("synthetic-private-stderr\n")
        self.persist(assistant)
        emit({"type": "message_end", "message": assistant})
        emit({"type": "agent_end", "messages": [assistant], "willRetry": will_retry})

    def persist(self, assistant: dict[str, object]) -> None:
        with self.transcript.open("a", encoding="utf-8") as stream:
            if not self.messages:
                stream.write(
                    json.dumps(
                        {
                            "type": "session",
                            "version": 3,
                            "id": f"synthetic-{self.session}",
                            "cwd": "synthetic-private-cwd"
                            if self.scenario == "bad-transcript"
                            else str(self.cwd),
                            "timestamp": "2000-01-01T00:00:00.000Z",
                        }
                    )
                    + "\n"
                )
            self.messages += 1
            stream.write(
                json.dumps(
                    {
                        "type": "message",
                        "id": f"{self.messages:08x}",
                        "parentId": f"{self.messages - 1:08x}"
                        if self.messages > 1
                        else None,
                        "timestamp": "2000-01-01T00:00:00.000Z",
                        "message": assistant,
                    }
                )
                + "\n"
            )

    def prompt(self, command: dict[str, object]) -> None:
        if self.scenario in {"queued", "handled"}:
            response(command, {"disposition": self.scenario})
            return
        if self.scenario == "process-exit":
            raise SystemExit(17)
        if self.scenario in {"preflight-cancel", "preflight-late-start"}:
            self.pending = command
            return
        if self.scenario in {"malformed", "oversized", "truncated"}:
            record = {
                "malformed": '{"type":]}\n',
                "oversized": '{"type":"synthetic","data":"' + "x" * self.size + '"}\n',
                "truncated": '{"type":"response"',
            }[self.scenario]
            sys.stdout.write(record)
            sys.stdout.flush()
            if self.scenario == "truncated":
                raise SystemExit(0)
            return
        if self.scenario == "extension-ui":
            self.pending = command
            self.ui_id = "synthetic-dialog"
            emit(
                {
                    "type": "extension_ui_request",
                    "id": self.ui_id,
                    "method": "confirm",
                    "title": "Synthetic dialog",
                    "message": "Continue?",
                }
            )
            return
        if self.scenario == "early-events":
            self.start()
        response(command, {"disposition": "started"})
        if self.scenario != "early-events":
            self.start()
        if self.scenario == "active-cancel":
            if self.ready_marker is not None:
                self.ready_marker.touch()
            return
        if self.scenario == "provider-error":
            self.fail_attempt(402, will_retry=False)
            self.settle()
            return
        if self.scenario in {"retry", "retry-exhausted", "retry-hold"}:
            self.fail_attempt(503, will_retry=True)
            emit(
                {
                    "type": "auto_retry_start",
                    "attempt": 1,
                    "maxAttempts": 2,
                    "delayMs": 1,
                    "errorMessage": "HTTP 503: synthetic-private-key",
                }
            )
            if self.scenario == "retry-hold":
                if self.ready_marker is not None:
                    self.ready_marker.touch()
                return
            self.start()
            if self.scenario == "retry-exhausted":
                self.fail_attempt(503, will_retry=False)
                emit({"type": "auto_retry_end", "success": False, "attempt": 1})
                self.settle()
                return
            self.finish_prompt(retried=True)
            return
        self.finish_prompt()

    def handle(self, command: dict[str, object]) -> None:
        kind = command.get("type")
        if self.scenario in {"missing", "startup-cancel"}:
            return
        if self.scenario == "delayed":
            time.sleep(self.delay)
        if kind == "get_state":
            response(command, self.state())
        elif kind == "prompt":
            self.prompt(command)
        elif kind == "abort":
            if self.scenario == "preflight-late-start" and self.pending is not None:
                response(command)
                response(self.pending, {"disposition": "started"})
                self.start()
                self.finish_prompt()
                return
            if self.pending is not None:
                response(self.pending, error="Synthetic preflight cancellation")
                self.pending = None
            if self.streaming:
                emit({"type": "agent_end", "messages": [], "willRetry": False})
                emit({"type": "agent_settled", "aborted": True})
                self.streaming = False
            response(command)
        elif kind == "clear_queue":
            response(command, {"steering": [], "followUp": []})
        elif kind == "extension_ui_response":
            if self.ui_id is not None and command.get("id") == self.ui_id:
                self.ui_id = None
                if self.pending is not None:
                    response(self.pending, {"disposition": "handled"})
                    self.pending = None
        elif kind == "new_session":
            veto = self.scenario == "session-veto"
            if not veto:
                self.session += 1
                self.messages = 0
            response(command, {"cancelled": veto})
        elif kind == "get_available_thinking_levels":
            response(command, {"levels": ["off", "low"]})
        else:
            response(command, error="Unsupported synthetic command")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="success")
    parser.add_argument("--session-dir", type=Path, required=True)
    parser.add_argument("--delay-seconds", type=float, default=0.05)
    parser.add_argument("--oversized-bytes", type=int, default=100_000)
    parser.add_argument("--mode", choices=["rpc"])
    parser.add_argument("--session", type=Path)
    parser.add_argument("--ready-marker", type=Path)
    for switch in (
        "tools",
        "extensions",
        "skills",
        "prompt-templates",
        "context-files",
        "mcp",
    ):
        parser.add_argument(f"--no-{switch}", action="store_true")
    options = parser.parse_args()
    if options.scenario == "stalled-shutdown":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    simulator = Simulator(
        options.scenario,
        options.session_dir,
        options.delay_seconds,
        options.oversized_bytes,
    )
    simulator.ready_marker = options.ready_marker
    if options.session is not None:
        if options.session != simulator.transcript:
            raise SystemExit(29)
        simulator.messages = (
            len(options.session.read_text(encoding="utf-8").splitlines()) - 1
        )
    if options.scenario == "startup-cancel":
        emit(
            {
                "type": "extension_ui_request",
                "id": "startup-dialog",
                "method": "editor",
                "title": "Synthetic startup wait",
            }
        )
    for line in sys.stdin:
        try:
            value = json.loads(line)
        except ValueError:
            response({"type": "parse"}, error="Synthetic parse failure")
            continue
        if isinstance(value, dict):
            simulator.handle(value)
    if options.scenario == "stalled-shutdown":
        Event().wait()


if __name__ == "__main__":
    main()
