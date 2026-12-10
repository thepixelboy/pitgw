"""Opt-in real kernel tests against an isolated, prequalified delegation."""

import os
import select
import sys
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import cast

import pytest

from pitgw.supervision.linux import Launcher
from pitgw.supervision.supervisor import Supervisor
from tests.unit.test_supervision import CONNECTION, config_for

BANNER = b"PITGW_PHASE_2C_SYNTHETIC_9f64"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux native extension required")
def test_native_boundary_rejects_bad_buffers_and_non_cgroup(tmp_path: Path) -> None:
    launch = cast(Launcher, import_module("pitgw.supervision._launch"))
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        assert not launch.is_cgroup(fd)
        result = bytearray(b"01234567")
        with pytest.raises(ValueError, match="native launch arguments"):
            launch.spawn((fd,) * 8, (b"\0",), (), b"synthetic", result)
        assert result == b"01234567"
        with pytest.raises(ValueError, match="native launch arguments"):
            launch.spawn((fd,) * 8, (b"synthetic",), (), b"synthetic", result)
        assert result == b"01234567"
        with pytest.raises(OSError):
            launch.is_cgroup(fd + 50000)
    finally:
        os.close(fd)


@pytest.mark.parametrize("descendant", [False, True])
def test_contained_synthetic_workload(tmp_path: Path, descendant: bool) -> None:
    if sys.platform != "linux" or os.getenv("PITGW_LINUX_SUPERVISION_TEST") != "1":
        pytest.skip("isolated qualified Linux delegation was not provided")
    entry = Path(os.environ["PITGW_TEST_WORKLOAD"])
    assert entry.stat().st_size <= 1024 * 1024 and BANNER in entry.read_bytes()
    config = config_for(tmp_path, str(entry))
    config = replace(
        config,
        pi=replace(config.pi, inherit_environment=("PITGW_TEST_DESCENDANT",)),
        limits=replace(config.limits, shutdown_timeout_seconds=3),
    )
    service = Supervisor(
        config,
        cgroup_root=os.environ["PITGW_TEST_CGROUP_ROOT"],
        supervisor_leaf=os.environ["PITGW_TEST_SUPERVISOR_LEAF"],
        qualification=os.environ["PITGW_TEST_QUALIFICATION"],
        max_tasks=16,
    )
    try:
        service.recover()
        key = service.registry.admit(1, "prompt", None, CONNECTION, 1)
        sibling = service.registry.admit(2, "prompt", None, CONNECTION, 2)
        with service.launch(sibling, {}) as runner:
            ready = select.poll()
            ready.register(runner.stdout, select.POLLIN)
            assert ready.poll(3000)
            assert os.read(runner.stdout, 128).strip() == BANNER
        with service.launch(
            key, {"PITGW_TEST_DESCENDANT": "1"} if descendant else {}
        ) as child:
            poll = select.poll()
            poll.register(child.stdout, select.POLLIN)
            assert poll.poll(3000)
            assert os.read(child.stdout, 128).strip() == BANNER
            scopes = service.registry.scopes()
            assert len(scopes) == 2 and all(scope.leaf is not None for scope in scopes)
        stopped = service.stop(key)
        assert stopped.exit_status is not None
        assert stopped.exit_status.status == (9 if descendant else 0)
        assert not runner.reap()
        assert service.stop(sibling).exit_status is not None
        assert not service.registry.scopes()
    finally:
        service.close()
