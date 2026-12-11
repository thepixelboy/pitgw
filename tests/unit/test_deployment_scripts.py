"""Exercise Bash swap and recovery using isolated paths and controlled services."""

import os
import subprocess
from pathlib import Path

import pytest

_DEPLOY = Path(__file__).resolve().parents[2] / "packaging" / "deploy"
_OLD = "a" * 40
_OLDER = "b" * 40
_NEW = "c" * 40


def _environment(path: Path, commit: str) -> None:
    path.mkdir()
    (path / ".pitgw-install").write_text(f"pitgw-bundle-v1\n{commit}\ngate=1\n")


def _run(
    root: Path,
    script: str,
    *,
    fail_start: str = "",
    fail_install: bool = False,
    busy: bool = False,
    adopt: bool = False,
    stopped: bool = False,
    lose_rotated_marker: bool = False,
) -> subprocess.CompletedProcess[str]:
    path = _DEPLOY / f"{script}.sh"
    # Run the real entry point below its preamble, substituting only the
    # privileged boundaries. The swaps, metadata and EXIT recovery remain real.
    body = path.read_text().split('/common.sh"\n', 1)[1]
    fixture = r"""
set -Eeuo pipefail
source "$TEST_HELPER"
LIVE="$TEST_ROOT/live"
PREVIOUS="$TEST_ROOT/previous"
CONFIG="$TEST_ROOT/config"
WORK="$TEST_ROOT/work"
begin() {
    mkdir "$WORK"
    transaction=0
    trap cleanup EXIT
}
log() { printf '%s\n' "$*" >>"$TEST_ROOT/events"; }
verify_layout() { :; }
verify_environment() { test -d "$1"; }
verify_bundle() { commit="$TEST_NEW"; }
verify_compatible() { log compatible; }
prepare_packages() { log staged; }
acquire_gate() {
    [[ $TEST_BUSY == 0 ]] || die 'Pi has an active operation.'
    log locked
}
require_live_gate() { log gate-verified; }
require_stopped() { [[ $TEST_STOPPED == 1 ]]; }
install_gate() { log gate-installed; }
stop_services() { log 'stop gateway adapter'; }
start_services() {
    read_install "$LIVE"
    log "start adapter gateway $installed_commit"
    if [[ $TEST_LOSE_ROTATED_MARKER == 1 && -d $WORK/older ]]; then
        rm -- "$WORK/older/.pitgw-rollback"
    fi
    [[ $installed_commit != "$TEST_FAIL_START" ]]
}
install_env() {
    mkdir "$1"
    [[ $TEST_FAIL_INSTALL == 0 ]] || die 'Synthetic installation failure.'
    printf 'pitgw-bundle-v1\n%s\ngate=1\n' "$TEST_NEW" >"$1/.pitgw-install"
}
mv() {
    # The fixture also runs on macOS, where mv has no GNU -T flag.
    if [[ $1 == -T ]]; then shift; fi
    command mv "$@"
}
"""
    args: tuple[str, ...] = ("bundle",) if script == "update" else ()
    if adopt:
        args += ("--adopt-stopped", _OLD)
    return subprocess.run(
        ["bash", "-c", fixture + body, "fixture", *args],
        env={
            **os.environ,
            "TEST_ROOT": str(root),
            "TEST_HELPER": str(_DEPLOY / "common.sh"),
            "TEST_NEW": _NEW,
            "TEST_BUSY": str(int(busy)),
            "TEST_FAIL_START": fail_start,
            "TEST_FAIL_INSTALL": str(int(fail_install)),
            "TEST_STOPPED": str(int(stopped)),
            "TEST_LOSE_ROTATED_MARKER": str(int(lose_rotated_marker)),
        },
        check=False,
        text=True,
        capture_output=True,
        timeout=10,
    )


@pytest.fixture
def deployed(tmp_path: Path) -> Path:
    _environment(tmp_path / "live", _OLD)
    _environment(tmp_path / "previous", _OLDER)
    (tmp_path / "previous" / ".pitgw-rollback").write_text(f"{_OLDER}\n")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "state").write_text("protected fixture")
    return tmp_path


def _commit(path: Path) -> str:
    return (path / ".pitgw-install").read_text().splitlines()[1]


def test_busy_update_never_stops_units(deployed: Path) -> None:
    result = _run(deployed, "update", busy=True)
    assert result.returncode == 1
    assert "active operation" in result.stderr
    assert (deployed / "events").read_text().splitlines() == ["staged", "compatible"]
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER


def test_failed_update_restores_both_slots(deployed: Path) -> None:
    result = _run(deployed, "update", fail_start=_NEW)
    assert result.returncode == 1
    assert "Restoring the previous installation" in result.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "config" / "state").read_text() == "protected fixture"
    assert (deployed / "events").read_text().splitlines() == [
        "staged",
        "compatible",
        "locked",
        "gate-verified",
        "stop gateway adapter",
        f"start adapter gateway {_NEW}",
        "stop gateway adapter",
        f"start adapter gateway {_OLD}",
    ]


def test_update_and_rollback_preserve_state(deployed: Path) -> None:
    update = _run(deployed, "update")
    assert update.returncode == 0, update.stderr
    assert _commit(deployed / "live") == _NEW
    assert _commit(deployed / "previous") == _OLD
    assert (deployed / "previous" / ".pitgw-rollback").read_text() == f"{_OLD}\n"
    rollback = _run(deployed, "rollback")
    assert rollback.returncode == 0, rollback.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _NEW
    assert (deployed / "previous" / ".pitgw-rollback").read_text() == f"{_NEW}\n"
    assert (deployed / "config" / "state").read_text() == "protected fixture"


def test_failed_rollback_restores_original_version(deployed: Path) -> None:
    result = _run(deployed, "rollback", fail_start=_OLDER)
    assert result.returncode == 1
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "events").read_text().splitlines()[-1] == (
        f"start adapter gateway {_OLD}"
    )


def test_install_failure_removes_partial_environment_and_restores_slots(
    deployed: Path,
) -> None:
    result = _run(deployed, "update", fail_install=True)
    assert result.returncode == 1
    assert "Synthetic installation failure" in result.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "events").read_text().splitlines()[-1] == (
        f"start adapter gateway {_OLD}"
    )


def test_legacy_adoption_requires_stopped_units(deployed: Path) -> None:
    (deployed / "live" / ".pitgw-install").unlink()
    refused = _run(deployed, "update", adopt=True)
    assert refused.returncode == 1
    assert "both units stopped" in refused.stderr
    assert not (deployed / "events").exists()
    assert not (deployed / "live" / ".pitgw-install").exists()
    allowed = _run(deployed, "update", adopt=True, stopped=True)
    assert allowed.returncode == 0, allowed.stderr
    assert _commit(deployed / "live") == _NEW
    assert (deployed / "previous" / ".pitgw-install").read_text().splitlines() == [
        "pitgw-bundle-v1",
        _OLD,
        "gate=0",
    ]
    assert (deployed / "previous" / ".pitgw-rollback").read_text() == f"{_OLD}\n"


def test_standard_update_after_rollback_to_adopted_install(tmp_path: Path) -> None:
    live = tmp_path / "live"
    previous = tmp_path / "previous"
    live.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    state = config / "state"
    state.write_text("protected fixture")
    adopted_metadata = f"pitgw-bundle-v1\n{_OLD}\ngate=0\n"

    update = _run(tmp_path, "update", adopt=True, stopped=True)
    assert update.returncode == 0, update.stderr
    assert _commit(live) == _NEW
    assert (previous / ".pitgw-install").read_text() == adopted_metadata

    rollback = _run(tmp_path, "rollback")
    assert rollback.returncode == 0, rollback.stderr
    assert (live / ".pitgw-install").read_text() == adopted_metadata
    assert _commit(previous) == _NEW
    events = tmp_path / "events"
    assert events.read_text().splitlines()[-1] == f"start adapter gateway {_OLD}"
    events_before_update = events.read_text()

    update = _run(tmp_path, "update")
    assert update.returncode == 0, update.stderr
    assert _commit(live) == _NEW
    assert (previous / ".pitgw-install").read_text() == adopted_metadata
    assert (previous / ".pitgw-rollback").read_text() == f"{_OLD}\n"
    assert state.read_text() == "protected fixture"
    assert events.read_text().removeprefix(events_before_update).splitlines() == [
        "staged",
        "compatible",
        "locked",
        "stop gateway adapter",
        f"start adapter gateway {_NEW}",
    ]


@pytest.mark.parametrize("script", ["update", "rollback"])
@pytest.mark.parametrize("marker_state", ["missing", "wrong-commit", "symlink"])
def test_unmanaged_rollback_slot_is_preserved_before_staging_or_stop(
    deployed: Path, script: str, marker_state: str
) -> None:
    previous = deployed / "previous"
    marker = previous / ".pitgw-rollback"
    marker.unlink()
    backup = previous / "manual-backup"
    backup.write_text(f"{_OLDER}\n")
    if marker_state == "wrong-commit":
        marker.write_text(f"{_OLD}\n")
    elif marker_state == "symlink":
        marker.symlink_to(backup.name)
    adopting = script == "update" and marker_state == "missing"
    if adopting:
        (deployed / "live" / ".pitgw-install").unlink()

    result = _run(deployed, script, adopt=adopting, stopped=adopting)

    assert result.returncode == 1
    assert "marker" in result.stderr
    assert not (deployed / "events").exists()
    assert backup.read_text() == f"{_OLDER}\n"
    assert _commit(previous) == _OLDER
    if adopting:
        assert not (deployed / "live" / ".pitgw-install").exists()
    else:
        assert _commit(deployed / "live") == _OLD


@pytest.mark.parametrize("fail_start", ["", _NEW])
def test_cleanup_preserves_rotated_directory_if_marker_disappears(
    deployed: Path, fail_start: str
) -> None:
    (deployed / "previous" / "manual-backup").write_text("preserve")
    result = _run(deployed, "update", fail_start=fail_start, lose_rotated_marker=True)
    assert result.returncode == 1
    assert "marker" in result.stderr
    assert (deployed / "work" / "older" / "manual-backup").read_text() == "preserve"
    assert _commit(deployed / "live") == (_OLD if fail_start else _NEW)
