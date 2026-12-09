"""Registry behavior over real SQLite databases and synthetic Pi v3 files."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

import pytest

from pitgw.protocol.framing import encode_frame
from pitgw.sessions.models import (
    Association,
    CleanupEvidence,
    NativeSession,
    OperationKey,
    OperationKind,
    RegistryBusy,
    RegistryError,
    Rejected,
    UnaffectedSessionEvidence,
    UnsafeStorage,
    UnusableTranscript,
)
from pitgw.sessions.registry import SessionRegistry

CONNECTION = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"
SYNTHETIC_TEXT = "synthetic conversation content and test-provider-credential"


@dataclass(frozen=True)
class Paths:
    database: Path
    root: Path
    cwd: Path

    def open(self) -> SessionRegistry:
        return SessionRegistry(str(self.database), str(self.root), str(self.cwd))


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    base = tmp_path.resolve()
    root, cwd, db_parent = (base / name for name in ("sessions", "cwd", "private"))
    for directory in (root, cwd, db_parent):
        directory.mkdir(mode=0o700)
    return Paths(db_parent / "registry.sqlite3", root, cwd)


@pytest.fixture
def registry(paths: Paths) -> Iterator[SessionRegistry]:
    with paths.open() as instance:
        yield instance


def admit(
    registry: SessionRegistry,
    user: int = 1,
    kind: OperationKind = "prompt",
    generation: str | None = None,
    request: int = 1,
) -> OperationKey:
    return registry.admit(user, kind, generation, CONNECTION, request)


def current(registry: SessionRegistry, user: int = 1) -> Association:
    session = registry.status(user).association
    assert session is not None
    return session


def observe(directory: Path, cwd: Path) -> NativeSession:
    pi_id = str(uuid4())
    return NativeSession(pi_id, str(directory / f"{pi_id}.jsonl"), str(cwd))


def synthetic_transcript(native: NativeSession) -> bytes:
    return encode_frame(
        {
            "type": "session",
            "version": 3,
            "id": native.pi_id,
            "cwd": native.cwd,
            "timestamp": "2026-01-01T00:00:00.000Z",
        },
        4096,
    ) + encode_frame(
        {
            "type": "message",
            "id": "0123abcd",
            "parentId": None,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "message": {"role": "user", "content": SYNTHETIC_TEXT},
        },
        4096,
    )


def persist(registry: SessionRegistry, user: int = 1) -> NativeSession:
    key = admit(registry, user)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.restore_path is None
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    assert current(registry, user).state == "provisional"
    registry.mark_dispatch(child)
    Path(native.file_path).write_bytes(synthetic_transcript(native))
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(key, "succeeded", None, native=native)
    assert result.outcome == "succeeded"
    assert result.result_generation == current(registry, user).generation
    return native


def test_schema_permissions_and_reopened_metadata(
    registry: SessionRegistry, paths: Paths
) -> None:
    assert registry.status(1).association is None
    assert registry.status(1).last is None
    native = persist(registry)
    directory = Path(native.file_path).parent
    assert paths.database.stat().st_mode & 0o777 == 0o600
    for private in (directory, directory.parent):
        assert private.stat().st_mode & 0o777 == 0o700
    assert not list(paths.database.parent.glob("*-journal"))
    with closing(sqlite3.connect(paths.database)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        dump = "\n".join(conn.iterdump())
    assert SYNTHETIC_TEXT not in dump
    assert SYNTHETIC_TEXT.encode() not in paths.database.read_bytes()
    with paths.open() as reopened:
        assert reopened.status(1) == registry.status(1)
        assert current(reopened).state == "persisted"
        assert reopened.status(2).association is None


@pytest.mark.parametrize(
    "problem", ["empty", "corrupt", "version", "unexpected-schema"]
)
def test_invalid_database_is_never_reinitialized(paths: Paths, problem: str) -> None:
    if problem in ("version", "unexpected-schema"):
        with paths.open():
            pass
        with sqlite3.connect(paths.database) as conn:
            conn.execute(
                "PRAGMA user_version=9"
                if problem == "version"
                else "CREATE TABLE unexpected(content TEXT)"
            )
        conn.close()
    else:
        paths.database.write_bytes(
            b"synthetic-damaged" if problem == "corrupt" else b""
        )
        paths.database.chmod(0o600)
    old = paths.database.read_bytes()
    with pytest.raises(RegistryError):
        paths.open()
    assert paths.database.read_bytes() == old


@pytest.mark.parametrize(
    "problem",
    [
        "symlink",
        "hardlink",
        "fifo",
        "mode",
        "directory",
        "unsafe-parent",
        "symlink-parent",
        "journal-link",
        "wal",
        "missing",
    ],
)
def test_unsafe_database_paths_fail_closed(paths: Paths, problem: str) -> None:
    external = paths.database.parent / "unrelated"
    external.write_bytes(b"keep")
    external.chmod(0o600)
    if problem == "symlink":
        paths.database.symlink_to(external)
    elif problem == "hardlink":
        os.link(external, paths.database)
    elif problem == "fifo":
        os.mkfifo(paths.database, 0o600)
    elif problem == "mode":
        paths.database.write_bytes(b"bad")
        paths.database.chmod(0o644)
    elif problem == "directory":
        paths.database.mkdir()
    elif problem == "unsafe-parent":
        paths.database.parent.chmod(0o770)
    elif problem == "symlink-parent":
        alias = paths.root.parent / "alias"
        alias.symlink_to(paths.database.parent)
        paths = replace(paths, database=alias / paths.database.name)
    elif problem in ("journal-link", "wal"):
        with paths.open():
            pass
        if problem == "journal-link":
            Path(str(paths.database) + "-journal").symlink_to(external)
        else:
            Path(str(paths.database) + "-wal").touch(mode=0o600)
    else:
        (paths.root / "orphan").mkdir()
    with pytest.raises(RegistryError):
        paths.open()
    assert external.read_bytes() == b"keep"


def test_replaced_database_identity_is_fenced(
    registry: SessionRegistry,
    paths: Paths,
) -> None:
    paths.database.rename(paths.database.with_suffix(".old"))
    paths.database.write_bytes(b"do not replace")
    paths.database.chmod(0o600)
    with pytest.raises(UnsafeStorage):
        registry.status(1)
    assert paths.database.read_bytes() == b"do not replace"


def test_bounded_contention_leaves_other_work_untouched(
    registry: SessionRegistry,
    paths: Paths,
) -> None:
    with closing(sqlite3.connect(paths.database)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(RegistryBusy):
            admit(registry)
    assert registry.status(1).active is None
    assert admit(registry)


def test_user_routing_fences_cross_user_access_and_sql_input(
    registry: SessionRegistry,
    paths: Paths,
) -> None:
    one = persist(registry, 1)
    gen = current(registry).generation
    assert registry.status(2).last is None
    with pytest.raises(Rejected, match="stale_session"):
        admit(registry, 2, generation=gen)
    with pytest.raises(RegistryError, match="invalid registry"):
        registry.admit(2, "prompt", None, "'; DROP TABLE owners; --", 1)
    key = admit(registry, 2)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        other = observe(plan.directory, plan.cwd)
        assert Path(one.file_path).parent.parent != plan.directory.parent
    with pytest.raises(UnusableTranscript, match="owned storage"):
        registry.record_preflight(child, one)
    with pytest.raises(Rejected, match="stale_operation"):
        registry.cancel(replace(key, user_id=1))
    with pytest.raises(Rejected, match="stale_operation"):
        registry.mark_dispatch(replace(child, generation=str(uuid4())))
    registry.record_preflight(child, other)
    registry.confirm_cleanup(CleanupEvidence(child))
    registry.finish(key, "failed", "preflight_rejected")
    assert current(registry).generation == gen
    assert registry.check_association(1) is None


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "empty",
        "truncated",
        "header",
        "cwd",
        "version",
        "symlink",
        "hardlink",
        "inode-replaced",
        "permissions",
        "duplicate-keys",
        "lineage",
    ],
)
def test_damaged_persisted_history_is_never_recreated(
    registry: SessionRegistry,
    paths: Paths,
    problem: str,
) -> None:
    native = persist(registry)
    file = Path(native.file_path)
    good = file.read_bytes()
    generation = current(registry).generation
    if problem == "missing":
        file.unlink()
    elif problem == "empty":
        file.write_bytes(b"")
    elif problem == "truncated":
        file.write_bytes(good[:-1])
    elif problem == "header":
        file.write_bytes(good.replace(native.pi_id.encode(), b"wrong"))
    elif problem == "cwd":
        file.write_bytes(good.replace(native.cwd.encode(), b"/wrong"))
    elif problem == "version":
        file.write_bytes(good.replace(b'"version":3', b'"version":2'))
    elif problem == "symlink":
        file.rename(file.with_suffix(".saved"))
        file.symlink_to(file.with_suffix(".saved"))
    elif problem == "hardlink":
        os.link(file, file.with_suffix(".link"))
    elif problem == "inode-replaced":
        file.rename(file.with_suffix(".saved"))
        file.write_bytes(good)
    elif problem == "permissions":
        file.chmod(0o666)
    elif problem == "duplicate-keys":
        file.write_bytes(good.replace(b'"version":3', b'"version":3,"version":3'))
    else:
        file.write_bytes(good.replace(b'"parentId":null', b'"parentId":"0123abcd"'))
    with pytest.raises(Rejected, match="recovery_required"):
        admit(registry, generation=generation)
    assert current(registry).generation == generation
    assert current(registry).state == "recovery_required"
    assert registry.status(1).recovery_reason == "transcript_unusable"
    assert registry.status(1).active is None
    if problem == "missing":
        assert not file.exists()


def test_restore_has_exact_path_and_detects_handoff_replacement(
    registry: SessionRegistry,
) -> None:
    native = persist(registry)
    gen = current(registry).generation
    key = admit(registry, generation=gen)
    child = registry.begin_child(key)
    file = Path(native.file_path)
    with pytest.raises(UnusableTranscript, match="handoff"):
        with registry.launch_plan(child) as plan:
            assert plan.restore_path == file
            assert plan.directory == file.parent
            file.rename(file.with_suffix(".saved"))
            file.write_bytes(synthetic_transcript(native))
    with pytest.raises(UnusableTranscript, match="identity"):
        registry.record_preflight(child, native)
    registry.confirm_cleanup(CleanupEvidence(child))
    assert registry.finish(key, "failed", "preflight_rejected").outcome == "uncertain"


@pytest.mark.parametrize("bad", ["escape", "cwd", "id", "relative", "existing"])
def test_preflight_validates_the_trusted_observation(
    registry: SessionRegistry,
    bad: str,
) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        if bad == "escape":
            native = replace(
                native, file_path=str(plan.directory / ".." / "other.jsonl")
            )
        elif bad == "cwd":
            native = replace(native, cwd="/wrong")
        elif bad == "id":
            native = replace(native, pi_id="'; select users;")
        elif bad == "relative":
            native = replace(native, file_path="local.jsonl")
        else:
            Path(native.file_path).write_bytes(synthetic_transcript(native))
        with pytest.raises(UnusableTranscript) as error:
            registry.record_preflight(child, native)
        assert native.file_path not in str(error.value)
        assert str(plan.directory) not in str(error.value)
    assert current(registry).pi_id is None


def test_provisional_can_rebind_only_after_clean_unused_operation(
    registry: SessionRegistry,
) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    with pytest.raises(Rejected, match="recovery_required"):
        registry.finish(key, "failed", "startup_failed")
    registry.confirm_cleanup(CleanupEvidence(child))
    assert registry.finish(key, "failed", "startup_failed").outcome == "failed"
    gen = current(registry).generation
    fresh = admit(registry, generation=gen)
    new_child = registry.begin_child(fresh)
    with registry.launch_plan(new_child) as plan:
        assert plan.restore_path is None
        registry.record_preflight(new_child, observe(plan.directory, plan.cwd))
    assert current(registry).generation == gen
    assert current(registry).pi_id != native.pi_id
    with pytest.raises(Rejected, match="stale_operation"):
        registry.confirm_cleanup(CleanupEvidence(child))


def test_dispatched_provisional_missing_file_requires_recovery(
    registry: SessionRegistry,
) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    registry.mark_dispatch(child)
    registry.confirm_cleanup(CleanupEvidence(child))
    outcome = registry.finish(key, "failed", "native_failure", native=native)
    assert outcome.outcome == "uncertain"
    assert registry.status(1).recovery_reason == "transcript_unusable"
    assert current(registry).state == "recovery_required"


def test_healthy_replacement_and_native_veto_preserve_previous_transcript(
    registry: SessionRegistry,
) -> None:
    old = persist(registry)
    gen = current(registry).generation
    key = admit(registry, kind="new_session", generation=gen, request=2)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.restore_path == Path(old.file_path)
        registry.record_preflight(child, old)
    registry.mark_dispatch(child)
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(key, "failed", "session_vetoed", native=old)
    assert result.outcome == "failed"
    assert result.reason == "session_vetoed"
    assert current(registry).generation == gen
    assert Path(old.file_path).exists()

    key = admit(registry, kind="new_session", generation=gen, request=3)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.restore_path == Path(old.file_path)
        registry.record_preflight(child, old)
        new = observe(plan.directory, plan.cwd)
    registry.mark_dispatch(child)
    with pytest.raises(UnusableTranscript):
        registry.record_replacement(child, old)
    registry.record_replacement(child, new)
    assert current(registry).generation == gen
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(key, "succeeded", None, native=new)
    assert result.outcome == "succeeded"
    session = current(registry)
    assert session.generation != gen and session.state == "provisional"
    assert session.pi_id == new.pi_id
    assert Path(old.file_path).read_bytes() == synthetic_transcript(old)
    assert not Path(new.file_path).exists()
    with pytest.raises(Rejected, match="stale_operation"):
        registry.cancel(key)
    with pytest.raises(Rejected, match="stale_session"):
        admit(registry, generation=gen)


def test_damaged_replacement_never_inspects_old_transcript(
    registry: SessionRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = persist(registry)
    gen = current(registry).generation
    old_path = Path(old.file_path)
    old_path.write_bytes(b"synthetic-damaged-evidence")
    assert registry.check_association(1) == "transcript_unusable"
    import pitgw.sessions.registry as implementation

    def prohibit_old(*args: object, **kwargs: object) -> None:
        pytest.fail("replacement attempted to inspect a transcript")

    monkeypatch.setattr(implementation, "transcript", prohibit_old)
    key = admit(registry, kind="new_session", generation=gen)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.fresh_replacement and plan.restore_path is None
        assert plan.directory != old_path.parent
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    with pytest.raises(Rejected, match="stale_operation"):
        registry.mark_dispatch(child)
    registry.cancel(key)
    with pytest.raises(Rejected, match="recovery_required"):
        registry.finish(key, "cancelled", "cancel_requested")
    registry.confirm_cleanup(CleanupEvidence(child))
    assert registry.finish(key, "cancelled", "cancel_requested").outcome == "cancelled"
    assert old_path.read_bytes() == b"synthetic-damaged-evidence"
    assert Path(native.file_path).parent.exists()
    assert registry.status(1).recovery_reason == "transcript_unusable"
    assert current(registry).generation == gen

    key = admit(registry, kind="new_session", generation=gen)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        assert plan.directory != Path(native.file_path).parent
        next_native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, next_native)
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(key, "succeeded", None, native=next_native)
    assert result.result_generation != gen
    assert current(registry).state == "provisional"


def test_damaged_replacement_requires_exact_owner_storage(
    registry: SessionRegistry,
) -> None:
    native = persist(registry)
    file = Path(native.file_path)
    generation = current(registry).generation
    file.unlink()
    assert registry.check_association(1) == "transcript_unusable"
    folder = file.parent
    old = folder.with_name("preserved")
    folder.rename(old)
    folder.mkdir(mode=0o700)
    with pytest.raises(Rejected, match="recovery_required"):
        admit(registry, kind="new_session", generation=generation)
    assert registry.status(1).recovery_reason == "ownership_unverified"
    folder.rmdir()
    old.rename(folder)
    assert registry.check_association(1) == "transcript_unusable"


def test_recovery_requires_cleanup_and_dispatch_proof(
    registry: SessionRegistry,
    paths: Paths,
) -> None:
    native = persist(registry)
    gen = current(registry).generation
    key = admit(registry, generation=gen, request=2)
    child = registry.begin_child(key)
    with registry.launch_plan(child):
        registry.record_preflight(child, native)
    registry.mark_dispatch(child)

    with paths.open() as restarted:
        restarted.begin_restart()
        (op,) = restarted.recovery_operations()
        assert op.dispatched and op.child == child
        assert restarted.status(1).recovery_reason == "cleanup_unverified"
        result = restarted.reconcile(key)
        assert result.outcome == "uncertain" and result.reason == "cleanup_unverified"
        assert restarted.status(1).active is None
        with pytest.raises(Rejected, match="recovery_required"):
            admit(restarted, kind="new_session", generation=gen)
        with pytest.raises(Rejected, match="stale_operation"):
            restarted.confirm_cleanup(
                CleanupEvidence(replace(child, generation=str(uuid4())))
            )
        restarted.confirm_cleanup(CleanupEvidence(child))
        assert restarted.reconcile(key) == result
        assert restarted.status(1).recovery_reason == "interrupted_reconciling"
        restarted.reconcile(key, UnaffectedSessionEvidence(key, str(uuid4())))
        assert restarted.status(1).recovery_reason == "interrupted_reconciling"
        assert restarted.reconcile(key, UnaffectedSessionEvidence(key, gen)) == result
        assert restarted.status(1).recovery_reason is None
        assert restarted.recovery_operations() == ()
        assert current(restarted).generation == gen
        with pytest.raises(Rejected, match="stale_operation"):
            restarted.mark_dispatch(child)
    assert Path(native.file_path).read_bytes() == synthetic_transcript(native)


def test_restart_reconciles_unused_admission_and_keeps_provisional(
    registry: SessionRegistry,
) -> None:
    key = admit(registry)
    gen = current(registry).generation
    registry.begin_restart()
    result = registry.reconcile(key)
    assert result.outcome == "interrupted"
    assert result.reason == "adapter_restart"
    assert current(registry).state == "provisional"
    assert current(registry).generation == gen
    assert registry.status(1).active is None


def test_native_session_mismatch_is_not_a_success(registry: SessionRegistry) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    registry.mark_dispatch(child)
    Path(native.file_path).write_bytes(synthetic_transcript(native))
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(
        key, "succeeded", None, native=replace(native, pi_id=str(uuid4()))
    )
    assert result.outcome == "uncertain" and result.reason == "completion_unverified"
    assert current(registry).state == "recovery_required"


def test_cancellation_blocks_native_dispatch_and_terminal_success(
    registry: SessionRegistry,
) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    registry.cancel(key)
    registry.cancel(key)
    with pytest.raises(Rejected, match="recovery_required"):
        registry.mark_dispatch(child)
    registry.confirm_cleanup(CleanupEvidence(child))
    with pytest.raises(Rejected, match="stale_operation"):
        registry.finish(key, "succeeded", None, native=native)
    assert registry.finish(key, "cancelled", "cancel_requested").outcome == "cancelled"


def test_known_preflight_rejection_can_preserve_unused_session(
    registry: SessionRegistry,
) -> None:
    key = admit(registry)
    child = registry.begin_child(key)
    gen = current(registry).generation
    with registry.launch_plan(child) as plan:
        native = observe(plan.directory, plan.cwd)
        registry.record_preflight(child, native)
    registry.mark_dispatch(child)
    registry.confirm_cleanup(CleanupEvidence(child))
    result = registry.finish(
        key,
        "failed",
        "preflight_rejected",
        unaffected=UnaffectedSessionEvidence(key, gen),
    )
    assert result.outcome == "failed" and current(registry).state == "provisional"
    assert registry.status(1).recovery_reason is None


def test_transcript_inspection_limits_are_enforced(
    registry: SessionRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native = persist(registry)
    import pitgw.sessions.files as storage

    monkeypatch.setattr(storage, "MAX_RECORD_BYTES", 16)
    assert registry.check_association(1) == "transcript_unusable"
    assert Path(native.file_path).read_bytes() == synthetic_transcript(native)


def test_wrong_working_directory_identity_blocks_ordinary_admission(
    registry: SessionRegistry,
    paths: Paths,
) -> None:
    persist(registry)
    generation = current(registry).generation
    old = paths.cwd.with_name("old-cwd")
    paths.cwd.rename(old)
    paths.cwd.mkdir(mode=0o700)
    assert registry.check_association(1) == "ownership_unverified"
    with pytest.raises(Rejected, match="recovery_required"):
        admit(registry, kind="new_session", generation=generation)
    paths.cwd.rmdir()
    old.rename(paths.cwd)
    assert registry.check_association(1) is None


def test_replacement_does_not_adopt_files_found_after_allocation(
    registry: SessionRegistry,
) -> None:
    key = admit(registry, kind="new_session")
    child = registry.begin_child(key)
    with registry.launch_plan(child) as plan:
        orphan = plan.directory / "orphan.jsonl"
    orphan.write_bytes(b"synthetic evidence")
    with pytest.raises(UnsafeStorage, match="not empty"):
        with registry.launch_plan(child):
            pytest.fail("unverified directory used for replacement")
    assert orphan.read_bytes() == b"synthetic evidence"


def test_failed_registry_initialization_preserves_evidence(
    paths: Paths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pitgw.sessions.database import Database

    def abort(conn: sqlite3.Connection, created: bool) -> None:
        assert created
        conn.execute("CREATE TABLE interrupted (id INTEGER)")
        raise sqlite3.OperationalError("synthetic private diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_schema", staticmethod(abort))
        with pytest.raises(RegistryError, match="database operation failed") as info:
            paths.open()
        assert "synthetic private" not in str(info.value)
    assert paths.database.exists()
    with closing(sqlite3.connect(paths.database)) as conn:
        assert conn.execute("SELECT name FROM sqlite_schema").fetchall() == []
    with pytest.raises(RegistryError, match="uninitialized"):
        paths.open()
