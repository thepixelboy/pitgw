"""Exercise Bash swap and recovery using isolated paths and controlled services."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

_DEPLOY = Path(__file__).resolve().parents[2] / "packaging" / "deploy"
_OLD = "a" * 40
_OLDER = "b" * 40
_NEW = "c" * 40
_ADAPTER = "pitgw-rpc.service"
_GATEWAY = "pitgw.service"


def _environment(path: Path, commit: str) -> None:
    path.mkdir()
    (path / ".pitgw-install").write_text(f"pitgw-bundle-v1\n{commit}\ngate=1\n")


def _run(
    root: Path,
    script: str,
    *,
    fail_start: tuple[str, ...] = (),
    fail_unit: str = _GATEWAY,
    failed_cgroup: str = "absent",
    adapter_fault: tuple[str, str, str] | None = None,
    install_failure_status: int = 0,
    busy: bool = False,
    adopt: bool = False,
    services: tuple[str, str] | None = None,
    lose_rotated_marker: bool = False,
) -> subprocess.CompletedProcess[str]:
    path = _DEPLOY / f"{script}.sh"
    # Run the real entry point below its preamble, substituting only the
    # privileged boundaries. The swaps, metadata and EXIT recovery remain real.
    body = path.read_text().split('/common.sh"\n', 1)[1]
    for unit, state in zip((_ADAPTER, _GATEWAY), services or ("active", "active")):
        state_file = root / unit
        if services is not None or not state_file.exists():
            state_file.write_text(state)
        enabled_file = root / f"{unit}.enabled"
        if not enabled_file.exists():
            enabled_file.write_text("enabled")
    hierarchy = root / "cgroups"
    hierarchy.mkdir(exist_ok=True)
    if failed_cgroup != "missing-hierarchy":
        (hierarchy / "cgroup.controllers").touch()
    if failed_cgroup in {
        "empty",
        "descendants",
        "cleared-with-processes",
        "missing-events",
        "bad-events",
        "inspection-error",
    }:
        group = hierarchy / "system.slice" / fail_unit
        group.mkdir(parents=True, exist_ok=True)
        events = group / "cgroup.events"
        if failed_cgroup in {"descendants", "cleared-with-processes"}:
            (group / "cgroup.procs").touch()
            child = group / "worker"
            child.mkdir()
            (child / "cgroup.procs").write_text("123\n")
            events.write_text("populated 1\nfrozen 0\n")
        elif failed_cgroup == "empty":
            events.write_text("populated 0\nfrozen 0\n")
        elif failed_cgroup == "bad-events":
            events.write_text("populated 0\npopulated 1\n")
        elif failed_cgroup == "inspection-error":
            events.mkdir()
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
install_gate() { log gate-installed; }
new_adapter_invocation() {
    local counter=0
    if [[ -f $TEST_ROOT/invocation-count ]]; then
        counter=$(cat "$TEST_ROOT/invocation-count")
    fi
    printf '%s\n' "$((counter + 1))" >"$TEST_ROOT/invocation-count"
    printf '%032x\n' "$((counter + 1))" >"$TEST_ROOT/invocation"
}
change_adapter() {
    local stage=$1 installed_commit installed_gate
    [[ $TEST_ADAPTER_FAULT == *" $stage "* ]] || return 0
    read_install "$LIVE"
    [[ $TEST_ADAPTER_FAULT == "$installed_commit $stage "* ]] || return 0
    case ${TEST_ADAPTER_FAULT##* } in
        exit) printf inactive >"$TEST_ROOT/$ADAPTER" ;;
        replace) new_adapter_invocation ;;
        missing-id) : >"$TEST_ROOT/invocation" ;;
        query-error) printf 'error\n' >"$TEST_ROOT/invocation" ;;
    esac
}
python3() {
    if [[ $* == '-I - /sys/fs/cgroup '* ]]; then
        "$TEST_PYTHON" -I - "$TEST_ROOT/cgroups" "$4"
    else
        return 1
    fi
}
systemctl() {
    local unit=${@: -1} state
    [[ $unit == "$ADAPTER" || $unit == "$GATEWAY" ]] || return 1
    state=$(cat "$TEST_ROOT/$unit")
    case $1 in
        show)
            if [[ $# == 8 ]]; then
                [[ $* == "show -p ActiveState -p InvocationID -p MainPID $ADAPTER" ]] ||
                    return 1
                local invocation pid=0
                invocation=$(cat "$TEST_ROOT/invocation")
                [[ $invocation != error ]] || return 1
                if [[ $state == active ]]; then pid=42; fi
                printf 'ActiveState=%s\nMainPID=%s\nInvocationID=%s\n' \
                    "$state" "$pid" "$invocation"
                return 0
            fi
            case $3 in
                ActiveState) printf '%s\n' "$state" ;;
                MainPID)
                    if [[ $state == active ||
                          ( $state == failed && $TEST_FAILED_CGROUP == pid ) ]]; then
                        echo 42
                    else
                        echo 0
                    fi ;;
                Job)
                    if [[ -f $TEST_ROOT/$unit.job ]]; then
                        cat "$TEST_ROOT/$unit.job"
                    elif [[ $state == failed && $TEST_FAILED_CGROUP == job ]]; then
                        echo 23
                    fi
                    ;;
                ControlGroup)
                    if [[ $state == failed &&
                          ! -f $TEST_ROOT/$unit.cgroup-released ]]; then
                        if [[ $TEST_FAILED_CGROUP == property-error ]]; then
                            return 1
                        fi
                        printf '/system.slice/%s\n' "$unit"
                    fi ;;
                User) echo fixture-user ;;
                Group | SupplementaryGroups) echo fixture-group ;;
                NRestarts) change_adapter before-gateway; echo 0 ;;
                *) return 1 ;;
            esac ;;
        is-active) [[ $state == active ]] ;;
        stop)
            log "stop $unit"
            if [[ $state != failed ]]; then
                printf inactive >"$TEST_ROOT/$unit"
            elif [[ $TEST_FAILED_CGROUP == cleared-with-processes ]]; then
                touch "$TEST_ROOT/$unit.cgroup-released"
            fi ;;
        start)
            local installed_commit installed_gate
            read_install "$LIVE"
            log "start $unit $installed_commit"
            if [[ $TEST_LOSE_ROTATED_MARKER == 1 &&
                  -f $WORK/older/.pitgw-rollback ]]; then
                rm -- "$WORK/older/.pitgw-rollback"
            fi
            if [[ $unit == "$TEST_FAIL_UNIT" &&
                  " $TEST_FAIL_START " == *" $installed_commit "* ]]; then
                printf failed >"$TEST_ROOT/$unit"
                return 1
            fi
            if [[ $unit == "$ADAPTER" ]]; then
                new_adapter_invocation
            elif ! systemctl is-active --quiet "$ADAPTER"; then
                # The supplied gateway unit pulls in the adapter via Wants=.
                new_adapter_invocation
                printf active >"$TEST_ROOT/$ADAPTER"
            fi
            printf active >"$TEST_ROOT/$unit"
            if [[ $unit == "$GATEWAY" ]]; then
                change_adapter gateway
            else
                change_adapter adapter-start
            fi ;;
        enable | disable)
            log "$1 $unit"
            printf '%sd' "$1" >"$TEST_ROOT/$unit.enabled" ;;
        *) return 1 ;;
    esac
}
runuser() {
    if [[ " $* " == *" -- $LIVE/bin/python "* ]]; then
        log 'probe adapter'
        [[ ${@: -1} == 42 ]] && systemctl is-active --quiet "$ADAPTER" || return 1
        change_adapter probe
    else
        log gate-verified
        change_adapter lock
    fi
}
sleep() { if [[ $1 == 3 ]]; then change_adapter settling; fi; }
install_env() {
    mkdir "$1"
    if ((TEST_INSTALL_FAILURE_STATUS)); then
        printf '%s\n' 'Synthetic installation failure.' >&2
        exit "$TEST_INSTALL_FAILURE_STATUS"
    fi
    printf 'pitgw-bundle-v1\n%s\ngate=1\n' "$TEST_NEW" >"$1/.pitgw-install"
}
mv() {
    # The fixture also runs on macOS, where mv has no GNU -T flag.
    if [[ $1 == -T ]]; then shift; fi
    command mv "$@" || return 1
    if [[ ${@: -2:1} == "$WORK/original" && ${@: -1} == "$PREVIOUS" ]]; then
        change_adapter publish
    fi
}
new_adapter_invocation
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
            "TEST_PYTHON": sys.executable,
            "TEST_NEW": _NEW,
            "TEST_BUSY": str(int(busy)),
            "TEST_FAIL_START": " ".join(fail_start),
            "TEST_FAIL_UNIT": fail_unit,
            "TEST_FAILED_CGROUP": failed_cgroup,
            "TEST_ADAPTER_FAULT": " ".join(adapter_fault or ()),
            "TEST_INSTALL_FAILURE_STATUS": str(install_failure_status),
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
    result = _run(deployed, "update", fail_start=(_NEW,))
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
        f"stop {_GATEWAY}",
        f"stop {_ADAPTER}",
        f"start {_ADAPTER} {_NEW}",
        "probe adapter",
        "gate-verified",
        f"start {_GATEWAY} {_NEW}",
        f"stop {_GATEWAY}",
        f"stop {_ADAPTER}",
        f"start {_ADAPTER} {_OLD}",
        "probe adapter",
        "gate-verified",
        f"start {_GATEWAY} {_OLD}",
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
    result = _run(deployed, "rollback", fail_start=(_OLDER,))
    assert result.returncode == 1
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "events").read_text().splitlines()[-1] == (
        f"start {_GATEWAY} {_OLD}"
    )


@pytest.mark.parametrize(("script", "target"), [("update", _NEW), ("rollback", _OLDER)])
@pytest.mark.parametrize(
    ("services", "enablement"),
    [
        (("active", "inactive"), ("enabled", "disabled")),
        (("inactive", "inactive"), ("disabled", "enabled")),
        (("active", "active"), ("disabled", "enabled")),
    ],
)
def test_restore_runtime_activity_independently_of_enablement(
    deployed: Path,
    script: str,
    target: str,
    services: tuple[str, str],
    enablement: tuple[str, str],
) -> None:
    for unit, setting in zip((_ADAPTER, _GATEWAY), enablement):
        (deployed / f"{unit}.enabled").write_text(setting)

    result = _run(deployed, script, services=services)

    assert result.returncode == 0, result.stderr
    expected = []
    if services[0] == "active":
        expected += [f"start {_ADAPTER} {target}", "probe adapter"]
    if services[1] == "active":
        expected += [f"start {_GATEWAY} {target}"]
    events = (deployed / "events").read_text().splitlines()
    assert [line for line in events if line.startswith(("start ", "probe "))] == (
        expected
    )
    assert not any(line.startswith(("enable ", "disable ")) for line in events)
    for unit, state, setting in zip((_ADAPTER, _GATEWAY), services, enablement):
        assert (deployed / unit).read_text() == state
        assert (deployed / f"{unit}.enabled").read_text() == setting


@pytest.mark.parametrize(("script", "target"), [("update", _NEW), ("rollback", _OLDER)])
@pytest.mark.parametrize("fail_unit", [_ADAPTER, _GATEWAY])
@pytest.mark.parametrize("fail_recovery", [False, True])
def test_restore_original_runtime_snapshot_after_start_failure(
    deployed: Path, script: str, target: str, fail_unit: str, fail_recovery: bool
) -> None:
    (deployed / f"{_GATEWAY}.enabled").write_text("disabled")
    failures = (target, _OLD) if fail_recovery else (target,)
    gateway_state = "active" if fail_unit == _GATEWAY else "inactive"

    result = _run(
        deployed,
        script,
        fail_start=failures,
        fail_unit=fail_unit,
        failed_cgroup="empty" if fail_unit == _GATEWAY else "absent",
        services=("active", gateway_state),
    )

    assert result.returncode == 1
    assert "Restoring the previous installation" in result.stderr
    assert ("Automatic recovery failed" in result.stderr) is fail_recovery
    assert (deployed / "work").exists() is fail_recovery
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    events = (deployed / "events").read_text().splitlines()
    expected = []
    for version in (target, _OLD):
        expected.append(f"start {_ADAPTER} {version}")
        if fail_unit == _GATEWAY:
            expected += ["probe adapter", f"start {_GATEWAY} {version}"]
        elif version == _OLD and not fail_recovery:
            expected.append("probe adapter")
    assert [line for line in events if line.startswith(("start ", "probe "))] == (
        expected
    )
    assert not any(line.startswith(("enable ", "disable ")) for line in events)
    assert (deployed / _ADAPTER).read_text() == (
        "failed" if fail_recovery and fail_unit == _ADAPTER else "active"
    )
    assert (deployed / _GATEWAY).read_text() == (
        "failed" if fail_recovery and fail_unit == _GATEWAY else gateway_state
    )
    assert (deployed / f"{_ADAPTER}.enabled").read_text() == "enabled"
    assert (deployed / f"{_GATEWAY}.enabled").read_text() == "disabled"


@pytest.mark.parametrize(("script", "target"), [("update", _NEW), ("rollback", _OLDER)])
@pytest.mark.parametrize(
    "failed_cgroup",
    [
        "pid",
        "job",
        "descendants",
        "cleared-with-processes",
        "missing-hierarchy",
        "property-error",
        "missing-events",
        "bad-events",
        "inspection-error",
    ],
)
def test_recovery_refuses_unverified_failed_unit(
    deployed: Path, script: str, target: str, failed_cgroup: str
) -> None:
    result = _run(
        deployed,
        script,
        fail_start=(target,),
        failed_cgroup=failed_cgroup,
    )

    assert result.returncode == 1
    assert "Automatic recovery failed" in result.stderr
    assert _commit(deployed / "live") == target
    assert _commit(deployed / "work" / "original") == _OLD
    assert (deployed / _GATEWAY).read_text() == "failed"
    events = (deployed / "events").read_text().splitlines()
    assert [line for line in events if line.startswith("start ")] == [
        f"start {_ADAPTER} {target}",
        f"start {_GATEWAY} {target}",
    ]


@pytest.mark.parametrize(("script", "target"), [("update", _NEW), ("rollback", _OLDER)])
@pytest.mark.parametrize(
    ("stage", "fault", "gateway_active"),
    [
        ("adapter-start", "missing-id", True),
        ("probe", "exit", True),
        ("probe", "replace", True),
        ("lock", "replace", True),
        ("before-gateway", "replace", True),
        ("gateway", "exit", True),
        ("gateway", "replace", True),
        ("settling", "replace", True),
        ("publish", "replace", True),
        ("probe", "exit", False),
        ("probe", "replace", False),
        ("probe", "query-error", False),
        ("publish", "replace", False),
    ],
)
def test_adapter_invocation_must_survive_readiness_and_startup(
    deployed: Path,
    script: str,
    target: str,
    stage: str,
    fault: str,
    gateway_active: bool,
) -> None:
    gateway_state = "active" if gateway_active else "inactive"
    (deployed / f"{_GATEWAY}.enabled").write_text("disabled")

    result = _run(
        deployed,
        script,
        services=("active", gateway_state),
        adapter_fault=(target, stage, fault),
    )

    assert result.returncode == 1
    assert "Restoring the previous installation" in result.stderr
    assert "Automatic recovery failed" not in result.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    events = (deployed / "events").read_text().splitlines()
    expected_starts = [f"start {_ADAPTER} {target}"]
    if gateway_active and stage in {"gateway", "settling", "publish"}:
        expected_starts.append(f"start {_GATEWAY} {target}")
    expected_starts.append(f"start {_ADAPTER} {_OLD}")
    if gateway_active:
        expected_starts.append(f"start {_GATEWAY} {_OLD}")
    assert [line for line in events if line.startswith("start ")] == expected_starts
    assert events.count("probe adapter") == (1 if stage == "adapter-start" else 2)
    assert (deployed / _ADAPTER).read_text() == "active"
    assert (deployed / _GATEWAY).read_text() == gateway_state
    assert (deployed / f"{_GATEWAY}.enabled").read_text() == "disabled"


@pytest.mark.parametrize(("script", "target"), [("update", _NEW), ("rollback", _OLDER)])
@pytest.mark.parametrize(
    ("stage", "gateway_active"), [("probe", False), ("gateway", True)]
)
def test_recovery_rejects_replaced_adapter(
    deployed: Path, script: str, target: str, stage: str, gateway_active: bool
) -> None:
    gateway_state = "active" if gateway_active else "inactive"
    result = _run(
        deployed,
        script,
        fail_start=(target,),
        fail_unit=_ADAPTER,
        services=("active", gateway_state),
        adapter_fault=(_OLD, stage, "replace"),
    )

    assert result.returncode == 1
    assert "Automatic recovery failed" in result.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "work").is_dir()
    events = (deployed / "events").read_text().splitlines()
    expected_starts = [f"start {_ADAPTER} {target}", f"start {_ADAPTER} {_OLD}"]
    if gateway_active:
        expected_starts.append(f"start {_GATEWAY} {_OLD}")
    assert [line for line in events if line.startswith("start ")] == expected_starts
    assert events.count("probe adapter") == 1


@pytest.mark.parametrize("script", ["update", "rollback"])
@pytest.mark.parametrize(
    ("services", "pending_job", "message"),
    [
        (("inactive", "active"), False, "gateway is active while the adapter"),
        (("active", "deactivating"), False, "Gateway runtime state is not stable"),
        (("active", "inactive"), True, "Gateway runtime state is not stable"),
        (("active", "failed"), False, "Gateway runtime state is not stable"),
    ],
)
def test_unstable_runtime_state_is_rejected_before_stopping(
    deployed: Path,
    script: str,
    services: tuple[str, str],
    pending_job: bool,
    message: str,
) -> None:
    if pending_job:
        (deployed / f"{_GATEWAY}.job").write_text("23\n")

    result = _run(deployed, script, services=services)

    assert result.returncode == 1
    assert message in result.stderr
    events = (deployed / "events").read_text().splitlines()
    assert "locked" in events
    assert not any(line.startswith(("stop ", "start ")) for line in events)
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    for unit, state in zip((_ADAPTER, _GATEWAY), services):
        assert (deployed / unit).read_text() == state


def test_install_failure_removes_partial_environment_and_restores_slots(
    deployed: Path,
) -> None:
    result = _run(deployed, "update", install_failure_status=1)
    assert result.returncode == 1
    assert "Synthetic installation failure" in result.stderr
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / "events").read_text().splitlines()[-1] == (
        f"start {_GATEWAY} {_OLD}"
    )


@pytest.mark.parametrize("adapter_state", ["active", "inactive"])
def test_exit_trap_recovery_preserves_original_failure_status(
    deployed: Path, adapter_state: str
) -> None:
    result = _run(
        deployed,
        "update",
        install_failure_status=23,
        services=(adapter_state, "inactive"),
    )

    assert result.returncode == 23, result.stderr
    assert "Restoring the previous installation" in result.stderr
    assert "Automatic recovery failed" not in result.stderr
    assert not (deployed / "work").exists()
    assert _commit(deployed / "live") == _OLD
    assert _commit(deployed / "previous") == _OLDER
    assert (deployed / _ADAPTER).read_text() == adapter_state
    assert (deployed / _GATEWAY).read_text() == "inactive"
    events = (deployed / "events").read_text().splitlines()
    startup = [line for line in events if line.startswith(("start ", "probe "))]
    if adapter_state == "active":
        assert startup == [f"start {_ADAPTER} {_OLD}", "probe adapter"]
    else:
        assert startup == []


def test_legacy_adoption_requires_stopped_units(deployed: Path) -> None:
    (deployed / "live" / ".pitgw-install").unlink()
    refused = _run(deployed, "update", adopt=True)
    assert refused.returncode == 1
    assert "both units stopped" in refused.stderr
    assert not (deployed / "events").exists()
    assert not (deployed / "live" / ".pitgw-install").exists()
    allowed = _run(deployed, "update", adopt=True, services=("inactive", "inactive"))
    assert allowed.returncode == 0, allowed.stderr
    assert _commit(deployed / "live") == _NEW
    assert (deployed / "previous" / ".pitgw-install").read_text().splitlines() == [
        "pitgw-bundle-v1",
        _OLD,
        "gate=0",
    ]
    assert (deployed / "previous" / ".pitgw-rollback").read_text() == f"{_OLD}\n"
    assert not any(
        line.startswith("start ")
        for line in (deployed / "events").read_text().splitlines()
    )
    assert (deployed / _ADAPTER).read_text() == "inactive"
    assert (deployed / _GATEWAY).read_text() == "inactive"


def test_standard_update_after_rollback_to_adopted_install(tmp_path: Path) -> None:
    live = tmp_path / "live"
    previous = tmp_path / "previous"
    live.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    state = config / "state"
    state.write_text("protected fixture")
    adopted_metadata = f"pitgw-bundle-v1\n{_OLD}\ngate=0\n"

    update = _run(tmp_path, "update", adopt=True, services=("inactive", "inactive"))
    assert update.returncode == 0, update.stderr
    assert _commit(live) == _NEW
    assert (previous / ".pitgw-install").read_text() == adopted_metadata

    rollback = _run(tmp_path, "rollback", services=("active", "inactive"))
    assert rollback.returncode == 0, rollback.stderr
    assert (live / ".pitgw-install").read_text() == adopted_metadata
    assert _commit(previous) == _NEW
    events = tmp_path / "events"
    assert events.read_text().splitlines()[-2:] == [
        f"start {_ADAPTER} {_OLD}",
        "probe adapter",
    ]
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
        f"stop {_GATEWAY}",
        f"stop {_ADAPTER}",
        f"start {_ADAPTER} {_NEW}",
        "probe adapter",
        "gate-verified",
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

    services = ("inactive", "inactive") if adopting else None
    result = _run(deployed, script, adopt=adopting, services=services)

    assert result.returncode == 1
    assert "marker" in result.stderr
    assert not (deployed / "events").exists()
    assert backup.read_text() == f"{_OLDER}\n"
    assert _commit(previous) == _OLDER
    if adopting:
        assert not (deployed / "live" / ".pitgw-install").exists()
    else:
        assert _commit(deployed / "live") == _OLD


@pytest.mark.parametrize("fail_start", [(), (_NEW,)])
def test_cleanup_preserves_rotated_directory_if_marker_disappears(
    deployed: Path, fail_start: tuple[str, ...]
) -> None:
    (deployed / "previous" / "manual-backup").write_text("preserve")
    result = _run(deployed, "update", fail_start=fail_start, lose_rotated_marker=True)
    assert result.returncode == 1
    assert "marker" in result.stderr
    assert (deployed / "work" / "older" / "manual-backup").read_text() == "preserve"
    assert _commit(deployed / "live") == (_OLD if fail_start else _NEW)
