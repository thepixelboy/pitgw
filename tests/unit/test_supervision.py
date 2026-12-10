"""Registry and supervisor behavior through explicitly injected synthetic kernel I/O."""

import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest

from pitgw.config.models import (
    AdapterConfig,
    AdapterLimits,
    Logging,
    Pi,
    Prompt,
    Security,
    Server,
    Storage,
)
from pitgw.policy import Policy
from pitgw.sessions.models import Identity, OperationKey, RegistryBusy, Rejected
from pitgw.supervision import linux, supervisor
from pitgw.supervision.linux import ExitStatus, SupervisionError
from pitgw.supervision.supervisor import Supervisor

CONNECTION = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"


def config_for(tmp: Path, entry: str = "/synthetic/entry") -> AdapterConfig:
    base = tmp.resolve()
    for name in ("sessions", "working", "private"):
        (base / name).mkdir(mode=0o700, exist_ok=True)
    return AdapterConfig(
        Server(str(base / "private" / "test.socket")),
        Pi(entry, str(base / "working"), str(base / "sessions")),
        Security(Policy(), Prompt()),
        Storage(str(base / "private" / "test.db")),
        AdapterLimits(max_active_processes=2, shutdown_timeout_seconds=0.15),
        Logging(),
        (),
        None,
    )


class Kernel:
    anchor = json.dumps(["boot", "ns", "root", 17, "supervisor", "profile-1"])
    profile: "Kernel"

    def __init__(self) -> None:
        self.profile = self
        self.launcher = object()
        self.scopes: dict[str, int] = {}
        self.live: dict[int, bool] = {}
        self.killed: list[int] = []
        self.gated: list[int] = []
        self.return_early = False
        self.refuse_kill = False
        self.removal_fails = False
        self.cancel_at_gate: Event | None = None
        self.unblock_gate: Event | None = None
        self.create_then_fail = False

    def qualify(self) -> None:
        pass

    def executable(self, path: Path) -> nullcontext[int]:
        return nullcontext(7)

    def verify_child(self, pid: int) -> None:
        assert pid > 0

    def names(self) -> set[str]:
        return set(self.scopes)

    def exists(self, name: str) -> bool:
        return name in self.scopes

    def create(self, name: str) -> Identity:
        fd = len(self.live) + 10
        assert name not in self.scopes
        self.scopes[name] = fd
        self.live[fd] = False
        if self.create_then_fail:
            raise OSError("synthetic create interruption")
        return ("1", str(fd))

    @contextmanager
    def leaf(self, name: str, expected: Identity | None) -> Iterator[int]:
        if name not in self.scopes:
            raise FileNotFoundError
        fd = self.scopes[name]
        if expected != ("1", str(fd)):
            raise SupervisionError("scope identity changed")
        yield fd

    def populated(self, fd: int) -> bool:
        return self.live[fd]

    def members(self, fd: int) -> set[int]:
        return {fd} if self.live[fd] else set()

    def kill(self, fd: int) -> None:
        self.killed.append(fd)
        if not self.refuse_kill:
            self.live[fd] = False

    def remove(self, name: str, expected: Identity) -> None:
        if self.removal_fails:
            raise OSError("synthetic removal interruption")
        with self.leaf(name, expected) as leaf:
            assert not self.live[leaf]
        del self.scopes[name]

    def process(self) -> "SyntheticProcess":
        return SyntheticProcess(self)


class SyntheticProcess:
    def __init__(self, kernel: Kernel) -> None:
        self.kernel = kernel
        self.pid = self.pidfd = self.stdin = self.stdout = self.stderr = -1
        self.exit_status: ExitStatus | None = None

    def spawn(
        self,
        launcher: object,
        profile: Kernel,
        cgroup: int,
        executable: int,
        cwd: int,
        argv: tuple[bytes, ...],
        environment: tuple[bytes, ...],
    ) -> None:
        assert b"--mode" in argv and not environment
        self.pid = self.pidfd = cgroup
        self.kernel.live[cgroup] = True
        if self.kernel.return_early:
            raise OSError("synthetic failure after placement")

    def ready(self, deadline: float) -> None:
        if self.kernel.cancel_at_gate is not None:
            self.kernel.cancel_at_gate.set()
            assert self.kernel.unblock_gate is not None
            assert self.kernel.unblock_gate.wait(3)

    def release(self, deadline: float) -> None:
        self.kernel.gated.append(self.pid)

    def exec_finished(self, deadline: float) -> None:
        pass

    def close_io(self, name: str) -> None:
        pass

    def reap(self) -> bool:
        if not self.kernel.live[self.pid]:
            self.exit_status = ExitStatus(1, 0)
        return self.exit_status is not None

    def terminate(self) -> None:
        pass

    def close(self) -> None:
        self.pidfd = -1


@pytest.fixture
def lab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[AdapterConfig, Kernel]:
    kernel = Kernel()
    monkeypatch.setattr(supervisor, "Linux", lambda *_args: kernel)
    monkeypatch.setattr(supervisor, "Process", kernel.process)
    return config_for(tmp_path), kernel


def make(config: AdapterConfig) -> Supervisor:
    return Supervisor(
        config,
        cgroup_root="/synthetic/cg",
        supervisor_leaf="svc",
        qualification="/synthetic/profile",
        max_tasks=8,
    )


def admit(service: Supervisor, user: int = 1) -> OperationKey:
    return service.registry.admit(user, "prompt", None, CONNECTION, user)


def test_capacity_and_independent_shutdown(lab: tuple[AdapterConfig, Kernel]) -> None:
    config, kernel = lab
    service = make(config)
    service.recover()
    first, second, third = (admit(service, user) for user in (1, 2, 3))
    with service.launch(first, {}) as one:
        first_pid = one.pid
    with service.launch(second, {}) as two:
        second_pid = two.pid
    with pytest.raises(SupervisionError, match="capacity"), service.launch(third, {}):
        pytest.fail("over-capacity launch")
    completed = service.stop(first)
    assert completed.exit_status == ExitStatus(1, 0)
    assert kernel.killed == [first_pid] and kernel.live[second_pid]
    with service.launch(third, {}):
        pass
    service.close(seconds=2)
    assert not kernel.names() and not any(kernel.live.values())


def test_stop_quarantines_even_after_successful_signal(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, kernel = lab
    service = make(
        replace(config, limits=replace(config.limits, max_active_processes=1))
    )
    service.recover()
    first, second = admit(service), admit(service, 2)
    with service.launch(first, {}):
        pass
    kernel.refuse_kill = True
    with pytest.raises(SupervisionError, match="deadline"):
        service.stop(first)
    (scope,) = service.registry.scopes()
    assert kernel.killed and not scope.cleaned
    assert service.registry.status(1).active is not None
    with pytest.raises(SupervisionError, match="incomplete"):
        service.close()
    with pytest.raises(SupervisionError, match="lock is held"):
        make(config)
    with (
        pytest.raises(SupervisionError, match="accepting|capacity"),
        service.launch(second, {}),
    ):
        pytest.fail("launched after shutdown began")
    kernel.refuse_kill = False
    service.close(seconds=2)


def test_crash_between_placement_and_pid_publication(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, kernel = lab
    original = make(config)
    original.recover()
    key = admit(original)
    with original.registry.launch_plan(original.registry.begin_child(key)) as plan:
        child = plan.child
        reserved = original.registry.reserve_scope(child, kernel.anchor)
        name = f"operation-{child.containment_id}"
        leaf = kernel.create(name)
        original.registry.arm_scope(reserved, leaf)
        kernel.live[int(leaf[1])] = True
    assert original._lease is not None
    original._lease.close()  # Synthetic crash: no PID and no stop.
    original.registry.close()
    recovered = make(config)
    recovered.recover()
    assert kernel.killed == [int(leaf[1])]
    assert not kernel.names()
    assert recovered.registry.status(1).active is None
    summary = recovered.registry.status(1).last
    assert summary is not None and summary.outcome == "interrupted"
    assert kernel.gated == []
    recovered.close()


def test_removal_is_after_atomic_cleanup_and_retried_on_restart(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, kernel = lab
    original = make(config)
    original.recover()
    key = admit(original)
    with original.launch(key, {}):
        pass
    kernel.removal_fails = True
    with pytest.raises(SupervisionError, match="unresolved"):
        original.stop(key)
    (scope,) = original.registry.scopes()
    operation = original.registry.status(1).active
    assert scope.cleaned and operation is not None and operation.cleanup_confirmed
    assert kernel.names()
    original.registry.close()
    assert original._lease is not None
    original._lease.close()
    kernel.removal_fails = False
    reopened = make(config)
    reopened.recover()
    assert not reopened.registry.scopes() and not kernel.names()
    reopened.close()


def test_cancel_before_gate_release(lab: tuple[AdapterConfig, Kernel]) -> None:
    config, kernel = lab
    service = make(config)
    service.recover()
    key = admit(service)
    entered, proceed = Event(), Event()
    kernel.cancel_at_gate, kernel.unblock_gate = entered, proceed
    errors: list[BaseException] = []

    def launch() -> None:
        try:
            with service.launch(key, {}):
                pytest.fail("cancellation did not fence the gate")
        except BaseException as error:
            errors.append(error)

    thread = Thread(target=launch)
    thread.start()
    try:
        assert entered.wait(3)
        service.registry.cancel(key)
    finally:
        proceed.set()
        thread.join(3)
    assert not thread.is_alive() and len(errors) == 1
    assert isinstance(errors[0], Rejected) and kernel.gated == []
    operation = service.registry.status(1).active
    assert operation is not None and operation.cleanup_confirmed
    service.close()


@pytest.mark.parametrize("problem", ["replaced", "missing", "foreign", "unarmed"])
def test_restart_refuses_unprovable_scopes(
    lab: tuple[AdapterConfig, Kernel],
    problem: str,
) -> None:
    config, kernel = lab
    original = make(config)
    original.recover()
    key = admit(original)
    with original.registry.launch_plan(original.registry.begin_child(key)) as plan:
        child = plan.child
        stored = original.registry.reserve_scope(child, kernel.anchor)
        name = f"operation-{child.containment_id}"
        leaf = kernel.create(name)
        if problem != "unarmed":
            original.registry.arm_scope(stored, leaf)
    if problem == "missing":
        del kernel.scopes[name]
    if problem == "replaced":
        kernel.scopes[name] += 1
    if problem == "foreign":
        kernel.scopes["other"] = 91
    original.registry.close()
    assert original._lease is not None
    original._lease.close()
    restarted = make(config)
    try:
        if problem == "foreign":
            with pytest.raises(SupervisionError, match="unattributed"):
                restarted.recover()
            assert "other" in kernel.scopes
        else:
            restarted.recover()
            result = restarted.registry.status(1)
            assert result.recovery_reason == "cleanup_unverified"
            (pending,) = restarted.registry.recovery_operations()
            assert pending.key == key and not pending.cleanup_confirmed
            assert not kernel.killed
            assert bool(kernel.scopes) == (problem != "missing")
    finally:
        restarted.registry.close()
        assert restarted._lease is not None
        restarted._lease.close()


def test_existing_registry_migrates_without_replacement(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, _ = lab
    original = make(config)
    key = admit(original)
    before = original.registry.status(1)
    original.close()
    database = Path(config.storage.database_path)
    inode = database.stat().st_ino
    with sqlite3.connect(database) as conn:
        conn.execute("DROP TABLE containment")
        conn.execute("PRAGMA user_version=2")
    reopened = make(config)
    assert reopened.registry.status(1) == before
    assert database.stat().st_ino == inode
    assert reopened.registry.scopes() == ()
    assert before.active is not None and key == before.active.key
    reopened.close()


def test_unsupported_platform_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(SupervisionError, match="requires supported Linux"):
        linux._launcher()


def test_gated_status_deadline_and_failure() -> None:
    process = linux.Process()
    process.report, sender = os.pipe()
    try:
        with pytest.raises(SupervisionError, match="deadline"):
            process.ready(time.monotonic() - 0.1)
        os.write(sender, linux._REPORT.pack(1, 13))
        with pytest.raises(SupervisionError, match="trusted setup"):
            process.ready(time.monotonic() + 1)
        os.write(sender, linux._REPORT.pack(0, 0))
        process.ready(time.monotonic() + 1)
    finally:
        os.close(sender)
        process.close()


def test_sqlite_contention_does_not_authorize_unrecorded_launch(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, kernel = lab
    service = make(config)
    service.recover()
    key = admit(service)
    with sqlite3.connect(config.storage.database_path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(RegistryBusy), service.launch(key, {}):
            pytest.fail("started without a durable launch plan")
    assert not kernel.scopes and not kernel.gated
    service.close()


@pytest.mark.parametrize("wait_fails", [False, True])
def test_failed_term_or_wait_still_clears_the_scope(
    lab: tuple[AdapterConfig, Kernel],
    monkeypatch: pytest.MonkeyPatch,
    wait_fails: bool,
) -> None:
    config, kernel = lab
    service = make(config)
    service.recover()
    key = admit(service)
    with service.launch(key, {}) as child:
        pid = child.pid

    def denied(_process: SyntheticProcess) -> None:
        raise PermissionError("synthetic signal denial")

    def reap_denied(_process: SyntheticProcess) -> bool:
        raise ChildProcessError("synthetic missing wait evidence")

    with monkeypatch.context() as patch:
        patch.setattr(SyntheticProcess, "terminate", denied)
        if wait_fails:
            patch.setattr(SyntheticProcess, "reap", reap_denied)
            with pytest.raises(SupervisionError, match="deadline"):
                service.stop(key)
            (scope,) = service.registry.scopes()
            assert not scope.cleaned
        else:
            assert service.stop(key).exit_status is not None
        assert kernel.killed == [pid] and not kernel.live[pid]
    service.close(seconds=2)


def test_failed_start_owns_child_and_keeps_stale_receipts_out(
    lab: tuple[AdapterConfig, Kernel],
) -> None:
    config, kernel = lab
    service = make(config)
    service.recover()
    key = admit(service)
    kernel.return_early = True
    with (
        pytest.raises(SupervisionError, match="trusted child setup"),
        service.launch(key, {}),
    ):
        pytest.fail("start returned a child")
    assert len(kernel.killed) == 1 and not kernel.names()
    operation = service.registry.status(1).active
    assert operation is not None and operation.cleanup_confirmed and operation.child
    assert not service.containment_clean(operation.child, object())
    with pytest.raises(Rejected, match="recovery_required"):
        service.registry.confirm_cleanup(operation.child, object())
    service.close()


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (b"populated 0\nfrozen 0\n", False),
        (b"populated 1\n", True),
        (b"populated 0\npopulated 0\n", None),
        (b"populated 2\n", None),
        (b"unrelated 0\n", None),
    ],
)
def test_population_evidence_is_closed(
    tmp_path: Path, record: bytes, expected: bool | None
) -> None:
    (tmp_path / "cgroup.events").write_bytes(record)
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        if expected is None:
            with pytest.raises(SupervisionError, match="population evidence"):
                linux.Linux.populated(fd)
        else:
            assert linux.Linux.populated(fd) is expected
    finally:
        os.close(fd)


def test_qualification_requires_clean_record_and_matching_pinned_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    content = b"\x7fELF synthetic test data"
    entry = tmp_path / "exe"
    entry.write_bytes(content)
    record = tmp_path / "record"
    values = {
        "revision": "test-1",
        "boot": "synthetic-boot",
        "kernel": "synthetic-kernel",
        "supervisor": "supervisor (enforce)",
        "workload": "workload (enforce)",
        "stack": "workload",
        "executable_sha256": hashlib.sha256(content).hexdigest(),
        "service_uid": str(os.getuid()),
        "cgroup_root": "/test",
        "supervisor_leaf": "sup",
    }

    @contextmanager
    def opened(path: Path) -> Iterator[int]:
        fd = os.open(path, os.O_RDONLY)
        try:
            yield fd
        finally:
            os.close(fd)

    monkeypatch.setattr(linux, "_admin_file", opened)
    record.write_text(json.dumps(values), encoding="utf-8")
    profile = linux.Profile.read(record)
    with profile.executable(entry) as fd:
        assert os.pread(fd, len(content), 0) == content
    entry.write_bytes(content + b" altered")
    with (
        pytest.raises(SupervisionError, match="does not match"),
        profile.executable(entry),
    ):
        pytest.fail("altered binary passed the qualification fence")
    record.write_text(
        json.dumps(values).replace(
            '{"revision":', '{"revision":"duplicate","revision":'
        ),
        encoding="utf-8",
    )
    with pytest.raises(SupervisionError, match="qualification record"):
        linux.Profile.read(record)
    record.write_text(
        json.dumps(values | {"workload": "workload (complain)"}), encoding="utf-8"
    )
    with pytest.raises(SupervisionError, match="qualification record"):
        linux.Profile.read(record)
