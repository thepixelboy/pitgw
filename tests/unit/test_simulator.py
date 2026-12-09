"""Test the synthetic Pi subprocess through its actual stdin/stdout pipes."""

import json
import select
import subprocess
import sys
from pathlib import Path

import pytest

from pitgw.protocol.framing import FrameReader, ProtocolError

SCRIPT = Path(__file__).resolve().parents[1] / "fixtures" / "pi_rpc_simulator.py"
PROBE = {"type": "get_state", "id": "probe"}
PROMPT = {"type": "prompt", "id": "op", "message": "Synthetic prompt"}
ABORT = {"type": "abort", "id": "cancel"}


def launch(scenario: str, root: Path) -> list[str]:
    return [
        sys.executable,
        str(SCRIPT),
        "--scenario",
        scenario,
        "--session-dir",
        str(root),
        "--oversized-bytes",
        "9000",
        "--delay-seconds",
        "0.01",
    ]


def conversation(
    scenario: str, root: Path, *commands: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    lines = "".join(json.dumps(command) + "\n" for command in commands)
    return subprocess.run(
        launch(scenario, root),
        input=lines,
        cwd=root,
        env={"PYTHONUTF8": "1"},
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )


def records(result: subprocess.CompletedProcess[str]) -> list[dict[str, object]]:
    assert result.returncode == 0 and not result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize(
    "scenario", ["success", "early-events", "retry", "post-settlement"]
)
def test_prompt_timing_and_transcript(scenario: str, tmp_path: Path) -> None:
    output = records(conversation(scenario, tmp_path, PROBE, PROMPT))
    assert output[0]["id"] == "probe"
    assert output[0]["command"] == "get_state"
    assert output[0]["success"] is True
    assert output[1]["type"] == (
        "agent_start" if scenario == "early-events" else "response"
    )
    assert {
        "type": "response",
        "command": "prompt",
        "id": "op",
        "success": True,
        "data": {"disposition": "started"},
    } in output
    types = [item["type"] for item in output]
    assert ("auto_retry_start" in types) is (scenario == "retry")
    assert types[-1] == (
        "turn_start" if scenario == "post-settlement" else "agent_settled"
    )
    assert (tmp_path / "synthetic-1.jsonl").is_file()


@pytest.mark.parametrize(
    "scenario", ["startup-cancel", "preflight-cancel", "active-cancel"]
)
def test_cancellation_boundaries(scenario: str, tmp_path: Path) -> None:
    output = records(conversation(scenario, tmp_path, PROBE, PROMPT, ABORT))
    if scenario == "startup-cancel":
        assert [item["type"] for item in output] == ["extension_ui_request"]
    else:
        assert output[-1]["id"] == "cancel"
        if scenario == "preflight-cancel":
            assert output[1]["id"] == "op" and output[1]["success"] is False
        else:
            assert {"type": "agent_settled", "aborted": True} in output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("scenario", ["queued", "handled"])
def test_unexpected_disposition(scenario: str, tmp_path: Path) -> None:
    output = records(conversation(scenario, tmp_path, PROMPT))
    assert len(output) == 1 and output[0]["data"] == {"disposition": scenario}


def test_extension_ui_and_no_normal_ui_reply(tmp_path: Path) -> None:
    output = records(
        conversation(
            "extension-ui",
            tmp_path,
            PROMPT,
            {"type": "extension_ui_response", "id": "synthetic-dialog"},
        )
    )
    assert [item["type"] for item in output] == ["extension_ui_request", "response"]
    assert output[-1]["id"] == "op"


@pytest.mark.parametrize("scenario", ["malformed", "oversized", "truncated"])
def test_malformed_native_output_scenarios(scenario: str, tmp_path: Path) -> None:
    result = conversation(scenario, tmp_path, PROMPT)
    assert result.returncode == 0
    stream = FrameReader(4096)
    with pytest.raises(ProtocolError):
        list(stream.feed(result.stdout.encode()))
        stream.finish()


@pytest.mark.parametrize("scenario", ["missing", "delayed", "process-exit"])
def test_pipe_failure_and_delayed_response(scenario: str, tmp_path: Path) -> None:
    result = conversation(
        scenario, tmp_path, PROMPT if scenario == "process-exit" else PROBE
    )
    if scenario == "process-exit":
        assert result.returncode == 17 and not result.stdout
    elif scenario == "missing":
        assert not records(result)
    else:
        assert records(result)[0]["id"] == "probe"


@pytest.mark.parametrize("scenario", ["success", "session-veto"])
def test_session_replacement_and_veto(scenario: str, tmp_path: Path) -> None:
    result = records(
        conversation(
            scenario,
            tmp_path,
            PROBE,
            PROMPT,
            {"type": "new_session", "id": "new"},
            PROBE,
        )
    )
    assert result[-2]["data"] == {"cancelled": scenario == "session-veto"}
    same = result[-1]["data"] == result[0]["data"]
    if scenario == "success":
        assert not same
        assert "synthetic-2" in str(result[-1]["data"])
    else:
        assert "synthetic-1" in str(result[-1]["data"])
    assert (tmp_path / "synthetic-1.jsonl").is_file()
    assert not (tmp_path / "synthetic-2.jsonl").exists()


def test_stalled_shutdown_requires_kill(tmp_path: Path) -> None:
    with subprocess.Popen(
        launch("stalled-shutdown", tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PYTHONUTF8": "1"},
        cwd=tmp_path,
        text=True,
    ) as process:
        try:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps(PROBE) + "\n")
            process.stdin.flush()
            ready, _, _ = select.select([process.stdout], [], [], 5)
            assert ready and json.loads(process.stdout.readline())["id"] == "probe"
            process.stdin.close()
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.1)
            process.terminate()
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.1)
        finally:
            process.kill()
            process.wait(timeout=5)


def test_late_prompt_start_after_preflight_abort(tmp_path: Path) -> None:
    result = records(conversation("preflight-late-start", tmp_path, PROMPT, ABORT))
    assert result[0]["id"] == "cancel"
    assert result[1]["id"] == "op" and result[1]["data"] == {"disposition": "started"}
    assert result[-1] == {"type": "agent_settled", "aborted": False}
