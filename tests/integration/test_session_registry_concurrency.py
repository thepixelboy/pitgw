"""Independent SQLite connections and real process interruption at commit boundaries."""

import multiprocessing
import os
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from uuid import uuid4

import pytest

from pitgw.protocol.framing import encode_frame
from pitgw.sessions.database import Database
from pitgw.sessions.models import (
    ChildIntent,
    CleanupEvidence,
    NativeSession,
    OperationKey,
    Rejected,
)
from pitgw.sessions.registry import SessionRegistry

CONNECTION = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"
type RegistryPaths = tuple[str, str, str]
type Boundary = Literal["before", "after"]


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
) -> tuple[ChildIntent, NativeSession]:
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.fresh_replacement is fresh_replacement
        if fresh_replacement:
            assert plan.restore_path is None
        pi_id = str(uuid4())
        native = NativeSession(
            pi_id, str(plan.directory / f"{pi_id}.jsonl"), str(plan.cwd)
        )
        registry.record_preflight(child, native)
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
    with SessionRegistry(*paths):
        pass
    barrier = threading.Barrier(2, timeout=5)

    def contender(request_id: int) -> OperationKey | str:
        with SessionRegistry(*paths) as registry:
            barrier.wait()
            try:
                return registry.admit(1, "new_session", None, CONNECTION, request_id)
            except Rejected as error:
                return error.code

    with ThreadPoolExecutor(2) as pool:
        first, second = tuple(pool.map(contender, (1, 2)))
    assert isinstance(first, OperationKey) != isinstance(second, OperationKey)
    assert "busy" in (first, second)
    with SessionRegistry(*paths) as registry:
        assert registry.status(1).association is None
        active = registry.status(1).active
        assert active is not None and active.key in (first, second)
        assert registry.admit(2, "new_session", None, CONNECTION, 3)


def test_cancellation_race_has_one_winner(paths: RegistryPaths) -> None:
    with SessionRegistry(*paths) as registry:
        key = registry.admit(1, "new_session", None, CONNECTION, 1)
        child, native = preflight(registry, key, fresh_replacement=True)
        registry.confirm_cleanup(CleanupEvidence(child))
    barrier = threading.Barrier(2, timeout=5)

    def contender(cancel: bool) -> str:
        with SessionRegistry(*paths) as registry:
            barrier.wait()
            try:
                if cancel:
                    registry.cancel(key)
                    return "cancelled"
                return registry.finish(key, "succeeded", None, native=native).outcome
            except Rejected as error:
                return error.code

    with ThreadPoolExecutor(2) as pool:
        results = set(pool.map(contender, (True, False)))
    assert "stale_operation" in results and len(results) == 2
    with SessionRegistry(*paths) as registry:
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
    child: ChildIntent,
    native: NativeSession | None,
) -> None:
    with SessionRegistry(*paths) as registry:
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
    child: ChildIntent,
    native: NativeSession | None,
) -> None:
    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=_crash_worker, args=(paths, boundary, child, native))
    process.start()
    try:
        process.join(timeout=10)
        assert process.exitcode == (81 if boundary == "before" else 82)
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
    with SessionRegistry(*paths) as registry:
        key = registry.admit(1, "prompt", None, CONNECTION, 1)
        child, native = preflight(registry, key)
    crash(paths, boundary, child, None)
    with SessionRegistry(*paths) as reopened:
        reopened.begin_restart()
        (active,) = reopened.recovery_operations()
        assert active.dispatched == (boundary == "after")
        assert active.child == child
        assert not Path(native.file_path).exists()
        assert reopened.reconcile(key).reason == "cleanup_unverified"
        reopened.confirm_cleanup(CleanupEvidence(child))
        reopened.reconcile(key)
        assert reopened.status(1).recovery_reason == (
            "interrupted_reconciling" if boundary == "after" else None
        )
        if boundary == "after":
            assert reopened.recovery_operations()
        else:
            assert reopened.recovery_operations() == ()


@pytest.mark.parametrize("boundary", ["before", "after"])
def test_crash_around_damaged_session_replacement_commit(
    paths: RegistryPaths,
    boundary: Boundary,
) -> None:
    with SessionRegistry(*paths) as registry:
        first = registry.admit(1, "prompt", None, CONNECTION, 1)
        child, old = preflight(registry, first)
        registry.mark_dispatch(child)
        written_history(old)
        registry.confirm_cleanup(CleanupEvidence(child))
        result = registry.finish(first, "succeeded", None, native=old)
        old_gen = result.result_generation
        assert old_gen is not None
        old_file = Path(old.file_path)
        old_file.write_bytes(b"synthetic-damaged-evidence")
        assert registry.check_association(1) == "transcript_unusable"
        key = registry.admit(1, "new_session", old_gen, CONNECTION, 2)
        child, candidate = preflight(registry, key, fresh_replacement=True)
        written_history(candidate)
        registry.confirm_cleanup(CleanupEvidence(child))
    crash(paths, boundary, child, candidate)

    with SessionRegistry(*paths) as reopened:
        reopened.begin_restart()
        status = reopened.status(1)
        assert status.association is not None and status.last is not None
        if boundary == "before":
            assert status.association.generation == old_gen
            assert status.last.key == first
            reconciled = reopened.reconcile(key)
            assert reconciled.outcome == "uncertain"
            assert reopened.status(1).recovery_reason == "transcript_unusable"
            another = reopened.admit(1, "new_session", old_gen, CONNECTION, 3)
            another_child = reopened.begin_child(another)
            with reopened.launch_plan(another_child) as plan:
                assert plan.directory != Path(candidate.file_path).parent
        else:
            assert reopened.recovery_operations() == ()
            assert status.association.generation != old_gen
            assert status.association.pi_id == candidate.pi_id
            assert status.last.key == key and status.last.outcome == "succeeded"
            with pytest.raises(Rejected, match="stale_operation"):
                reopened.cancel(key)
        assert old_file.read_bytes() == b"synthetic-damaged-evidence"
        assert Path(candidate.file_path).exists()
