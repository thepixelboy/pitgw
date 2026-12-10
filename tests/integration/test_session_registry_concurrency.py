"""Independent SQLite connections and real process interruption at commit boundaries."""

import multiprocessing
import os
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, BinaryIO, Literal
from unittest.mock import patch
from uuid import uuid4

import pytest

from pitgw.protocol.framing import encode_frame
from pitgw.protocol.schema import RecoveryReason
from pitgw.sessions.database import Database
from pitgw.sessions.models import (
    ChildInstance,
    NativeObservation,
    NativeSession,
    OperationKey,
    RegistryError,
    Rejected,
    UnsafeStorage,
    UnusableTranscript,
)
from pitgw.sessions.registry import SessionRegistry
from tests.fixtures.session_evidence import (
    EXCLUSIVE,
    SUPERVISOR,
    cleanup,
    started,
    terminal,
)
from tests.fixtures.session_evidence import (
    preflight as observed_preflight,
)

CONNECTION = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"
type RegistryPaths = tuple[str, str, str]
type Boundary = Literal["before", "hot", "after"]


@pytest.fixture
def paths(tmp_path: Path) -> RegistryPaths:
    base = tmp_path.resolve()
    sessions, cwd = base / "sessions", base / "working"
    for folder in sessions, cwd:
        folder.mkdir(mode=0o700)
    db_parent = base / "db"
    db_parent.mkdir(mode=0o700)
    return str(db_parent / "registry.sqlite3"), str(sessions), str(cwd)


def preflight(
    registry: SessionRegistry, key: OperationKey, *, fresh_replacement: bool = False
) -> tuple[ChildInstance, NativeSession]:
    claim = registry.begin_child(key)
    with registry.launch_plan(claim) as plan:
        child = plan.child
        started(registry, child)
        assert plan.fresh_replacement is fresh_replacement
        if fresh_replacement:
            assert plan.restore_path is None
        pi_id = str(uuid4())
        native = NativeSession(
            pi_id, str(plan.directory / f"{pi_id}.jsonl"), str(plan.cwd)
        )
        observed_preflight(registry, child, native)
    return child, native


def written_history(native: NativeSession) -> None:
    Path(native.file_path).write_bytes(
        encode_frame(
            {
                "type": "session",
                "version": 3,
                "id": native.pi_id,
                "cwd": native.cwd,
                "timestamp": "2026-01-01T00:00:00.000Z",
            },
            1024,
        )
        + encode_frame(
            {
                "type": "message",
                "id": "1234abcd",
                "parentId": None,
                "timestamp": "2026-01-01T00:00:00.000Z",
                "message": {"role": "user", "content": "synthetic input"},
            },
            1024,
        )
    )


def test_two_independent_connections_cannot_admit_same_user(
    paths: RegistryPaths,
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR):
        pass
    barrier = threading.Barrier(2, timeout=5)

    def contender(request_id: int) -> OperationKey | str:
        with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
            barrier.wait()
            try:
                return registry.admit(1, "new_session", None, CONNECTION, request_id)
            except Rejected as error:
                return error.code

    with ThreadPoolExecutor(2) as pool:
        first, second = tuple(pool.map(contender, (1, 2)))
    assert isinstance(first, OperationKey) != isinstance(second, OperationKey)
    assert "busy" in (first, second)
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        assert registry.status(1).association is None
        active = registry.status(1).active
        assert active is not None and active.key in (first, second)
        assert registry.admit(2, "new_session", None, CONNECTION, 3)


@pytest.mark.parametrize("cancel_first", [False, True])
def test_cancellation_race_has_one_winner(
    paths: RegistryPaths, cancel_first: bool
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        key = registry.admit(1, "new_session", None, CONNECTION, 1)
        child, native = preflight(registry, key, fresh_replacement=True)
        ending = terminal(registry, child, native)
        cleanup(registry, child)
    barrier = threading.Barrier(2, timeout=5)
    first_committed = threading.Event()

    def contender(cancel: bool) -> str:
        with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
            barrier.wait()
            first = cancel == cancel_first
            if not first:
                assert first_committed.wait(5)
            try:
                if cancel:
                    registry.cancel(key)
                    return "cancelled"
                return registry.finish(key, "succeeded", None, native=ending).outcome
            except Rejected as error:
                return error.code
            finally:
                if first:
                    first_committed.set()

    with ThreadPoolExecutor(2) as pool:
        results = set(pool.map(contender, (True, False)))
    assert results == {"stale_operation", "cancelled" if cancel_first else "succeeded"}
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        rolled_back = "cancelled" in results
        if rolled_back:
            assert (
                registry.finish(key, "cancelled", "cancel_requested").outcome
                == "cancelled"
            )
        summary = registry.status(1).last
        assert summary is not None
        assert summary.outcome == ("cancelled" if rolled_back else "succeeded")
        assert (registry.status(1).association is None) == rolled_back


def _crash_worker(
    paths: RegistryPaths,
    boundary: Boundary,
    child: ChildInstance,
    native: NativeObservation | None,
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        transaction = Database.transaction

        @contextmanager
        def crash_on_write(
            db: Database,
            *,
            write: bool = False,
            _initialize: bool = False,
        ) -> Iterator[sqlite3.Connection]:
            with transaction(db, write=write, _initialize=_initialize) as conn:
                yield conn
                if write and boundary == "hot":
                    # Force real SQLite page spill while association changes
                    # are still uncommitted. A reopened connection must roll back.
                    conn.execute("PRAGMA cache_size=5")
                    conn.execute("PRAGMA cache_spill=ON")
                    conn.execute("CREATE TABLE crash_test(data BLOB)")
                    conn.executemany(
                        "INSERT INTO crash_test VALUES (zeroblob(?))",
                        [(8192,)] * 96,
                    )
                    os._exit(83)
                if write and boundary == "before":
                    os._exit(81)
            if write and boundary == "after":
                os._exit(82)

        with patch.object(Database, "transaction", crash_on_write):
            if native is None:
                registry.mark_dispatch(child)
            else:
                registry.finish(child.operation, "succeeded", None, native=native)


def crash(
    paths: RegistryPaths,
    boundary: Boundary,
    child: ChildInstance,
    native: NativeObservation | None,
) -> None:
    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=_crash_worker, args=(paths, boundary, child, native))
    process.start()
    try:
        process.join(timeout=10)
        assert process.exitcode == {"before": 81, "hot": 83, "after": 82}[boundary]
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
        process.close()


@pytest.mark.parametrize("boundary", ["before", "after"])
def test_crash_around_dispatch_record(
    paths: RegistryPaths,
    boundary: Boundary,
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        key = registry.admit(1, "prompt", None, CONNECTION, 1)
        child, native = preflight(registry, key)
    crash(paths, boundary, child, None)
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as reopened:
        reopened.begin_restart(EXCLUSIVE)
        (active,) = reopened.recovery_operations()
        assert active.dispatched == (boundary == "after")
        assert active.child == child
        assert not Path(native.file_path).exists()
        assert reopened.reconcile(key).reason == "cleanup_unverified"
        cleanup(reopened, child)
        reopened.reconcile(key)
        assert reopened.status(1).recovery_reason == (
            "interrupted_reconciling" if boundary == "after" else None
        )
        if boundary == "after":
            assert reopened.recovery_operations()
        else:
            assert reopened.recovery_operations() == ()


@pytest.mark.parametrize("boundary", ["before", "hot", "after"])
def test_crash_around_damaged_session_replacement_commit(
    paths: RegistryPaths,
    boundary: Boundary,
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        first = registry.admit(1, "prompt", None, CONNECTION, 1)
        child, old = preflight(registry, first)
        registry.mark_dispatch(child)
        written_history(old)
        ending = terminal(registry, child, old)
        cleanup(registry, child)
        result = registry.finish(first, "succeeded", None, native=ending)
        old_gen = result.result_generation
        assert old_gen is not None
        old_file = Path(old.file_path)
        old_file.write_bytes(b"synthetic-damaged-evidence")
        assert registry.check_association(1) == "transcript_unusable"
        key = registry.admit(1, "new_session", old_gen, CONNECTION, 2)
        child, candidate = preflight(registry, key, fresh_replacement=True)
        written_history(candidate)
        ending = terminal(registry, child, candidate)
        cleanup(registry, child)
    crash(paths, boundary, child, ending)
    if boundary == "hot":
        journal = Path(paths[0] + "-journal")
        assert journal.stat().st_mode & 0o777 == 0o600
        # A nonzero journal header and spilled pages demonstrate more than
        # an exit before the first database write.
        assert any(journal.read_bytes()[:8])
        assert Path(paths[0]).stat().st_size > 128 * 1024
        evidence = journal.read_bytes()
        journal.chmod(0o644)
        with pytest.raises(UnsafeStorage):
            SessionRegistry(*paths, supervisor=SUPERVISOR)
        assert journal.read_bytes() == evidence
        journal.chmod(0o600)

    with SessionRegistry(*paths, supervisor=SUPERVISOR) as reopened:
        reopened.begin_restart(EXCLUSIVE)
        status = reopened.status(1)
        assert status.association is not None and status.last is not None
        if boundary != "after":
            assert status.association.generation == old_gen
            assert status.last.key == first
            reconciled = reopened.reconcile(key)
            assert reconciled.outcome == "uncertain"
            assert reopened.status(1).recovery_reason == "interrupted_reconciling"
            with pytest.raises(Rejected, match="recovery_required"):
                reopened.admit(1, "new_session", old_gen, CONNECTION, 3)
        else:
            assert reopened.recovery_operations() == ()
            assert status.association.generation != old_gen
            assert status.association.pi_id == candidate.pi_id
            assert status.last.key == key and status.last.outcome == "succeeded"
            with pytest.raises(Rejected, match="stale_operation"):
                reopened.cancel(key)
        assert old_file.read_bytes() == b"synthetic-damaged-evidence"
        assert Path(candidate.file_path).exists()


def _admission_worker(paths: RegistryPaths, port: Connection, request: int) -> None:
    with port, SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        port.send("ready")
        assert port.recv() == "admit"
        try:
            admitted = registry.admit(1, "new_session", None, CONNECTION, request)
            port.send(admitted)
        except Rejected as error:
            port.send(error.code)


def test_separate_processes_contend_for_the_same_admission(
    paths: RegistryPaths,
) -> None:
    with SessionRegistry(*paths, supervisor=SUPERVISOR):
        pass
    ctx = multiprocessing.get_context("spawn")
    pipes = [ctx.Pipe(), ctx.Pipe()]
    workers = [
        ctx.Process(target=_admission_worker, args=(paths, pipe[1], index))
        for index, pipe in enumerate(pipes, start=1)
    ]
    try:
        for worker in workers:
            worker.start()
        for parent, child in pipes:
            child.close()
            assert parent.poll(5) and parent.recv() == "ready"
        for parent, _ in pipes:
            parent.send("admit")
        results = []
        for parent, _ in pipes:
            assert parent.poll(5)
            results.append(parent.recv())
        keys = [result for result in results if isinstance(result, OperationKey)]
        assert len(keys) == 1 and "busy" in results
        for worker in workers:
            worker.join(timeout=5)
            assert worker.exitcode == 0
        with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
            active = registry.status(1).active
            assert active is not None and active.key == keys[0]
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=5)
            worker.close()
        for parent, child in pipes:
            parent.close()
            child.close()


def test_concurrent_initialization_preserves_single_database(
    paths: RegistryPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    schema = Database._schema

    def initialize(conn: sqlite3.Connection, created: bool) -> None:
        if created:
            entered.set()
            assert release.wait(5)
        schema(conn, created)

    def opener() -> None:
        with SessionRegistry(*paths, supervisor=SUPERVISOR):
            pass

    monkeypatch.setattr(Database, "_schema", staticmethod(initialize))
    db = Path(paths[0])
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(opener)
        try:
            assert entered.wait(5)
            original = db.stat()
            assert original.st_mode & 0o777 == 0o600
            with pytest.raises(RegistryError, match="uninitialized"):
                opener()
            assert db.stat().st_ino == original.st_ino
        finally:
            release.set()
        pending.result(timeout=5)
    assert db.stat().st_ino == original.st_ino
    opener()


def persisted(registry: SessionRegistry) -> tuple[str, NativeSession]:
    key = registry.admit(1, "prompt", None, CONNECTION, 1)
    child, native = preflight(registry, key)
    registry.mark_dispatch(child)
    written_history(native)
    ending = terminal(registry, child, native)
    cleanup(registry, child)
    result = registry.finish(key, "succeeded", None, native=ending)
    assert result.result_generation is not None and result.outcome == "succeeded"
    return result.result_generation, native


def test_other_users_can_admit_and_cancel_during_a_transcript_scan(
    paths: RegistryPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pitgw.sessions.files as files

    scanning = threading.Event()
    release = threading.Event()
    examine = files._inspect
    with (
        SessionRegistry(*paths, supervisor=SUPERVISOR) as one,
        SessionRegistry(*paths, supervisor=SUPERVISOR) as other,
    ):
        expected, native = persisted(one)

        def paused(file: BinaryIO, pi_id: str, cwd: Path) -> str:
            if pi_id == native.pi_id:
                scanning.set()
                assert release.wait(5)
            return examine(file, pi_id, cwd)

        monkeypatch.setattr(files, "_inspect", paused)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(one.admit, 1, "prompt", expected, CONNECTION, 2)
            try:
                assert scanning.wait(5)
                second = other.admit(2, "prompt", None, CONNECTION, 3)
                other.cancel(second)
                assert (
                    other.finish(second, "cancelled", "cancel_requested").outcome
                    == "cancelled"
                )
            finally:
                release.set()
            assert result.result(timeout=5)


@pytest.mark.parametrize("change", ["append", "replace", "cancel"])
def test_terminal_commit_rechecks_prepared_transcript_evidence(
    paths: RegistryPaths,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    import pitgw.sessions.registry as implementation

    ready = threading.Event()
    release = threading.Event()
    with SessionRegistry(*paths, supervisor=SUPERVISOR) as registry:
        gen, native = persisted(registry)
        key = registry.admit(1, "prompt", gen, CONNECTION, 2)
        with registry.launch_plan(registry.begin_child(key)) as plan:
            child = plan.child
            started(registry, child)
            observed_preflight(registry, child, native)
        registry.mark_dispatch(child)
        ending = terminal(registry, child, native)
        cleanup(registry, child)
        prepare = registry._prepare

        def pause(
            owner: sqlite3.Row, session: sqlite3.Row | None, **flags: Any
        ) -> tuple[implementation._Inspection | None, RecoveryReason | None]:
            value = prepare(owner, session, **flags)
            ready.set()
            assert release.wait(5)
            return value

        monkeypatch.setattr(registry, "_prepare", pause)
        file = Path(native.file_path)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(registry.finish, key, "succeeded", None, native=ending)
            try:
                assert ready.wait(5)
                if change == "append":
                    with file.open("ab") as stream:
                        stream.write(b"synthetic new bytes\n")
                elif change == "replace":
                    saved = file.rename(file.with_suffix(".saved"))
                    file.write_bytes(saved.read_bytes())
                else:
                    registry.cancel(key)
            finally:
                release.set()
            expected = (
                Rejected if change == "cancel" else (UnsafeStorage, UnusableTranscript)
            )
            with pytest.raises(expected):
                result.result(timeout=5)
        status = registry.status(1)
        assert status.active is not None and status.active.key == key
        assert status.active.cancelled is (change == "cancel")
        assert status.last is not None and status.last.key != key
