"""Transactional ownership, admission, replacement and recovery primitives."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Self, cast
from uuid import UUID, uuid4

from pitgw.protocol.schema import (
    MAX_IDENTIFIER,
    Outcome,
    OutcomeReason,
    RecoveryReason,
    valid_outcome_reason,
)
from pitgw.sessions.database import Database
from pitgw.sessions.files import (
    absolute_path,
    create_directory,
    directory,
    directory_empty,
    identity,
    native_basename,
    owned_directory,
    require_absent,
    transcript,
)
from pitgw.sessions.models import (
    Association,
    ChildIntent,
    CleanupEvidence,
    Identity,
    LaunchPlan,
    NativeSession,
    Operation,
    OperationKey,
    OperationKind,
    RegistryError,
    Rejected,
    Status,
    Terminal,
    UnaffectedSessionEvidence,
    UnsafeStorage,
    UnusableTranscript,
)

type Row = sqlite3.Row


def _uuid(value: str) -> str:
    try:
        if str(UUID(value, version=4)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise RegistryError("invalid registry identifier")


def _number(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_IDENTIFIER:
        raise RegistryError("invalid registry number")
    return value


def _id(row: Row, prefix: str) -> Identity:
    return row[prefix + "_dev"], row[prefix + "_ino"]


def _owned(conn: sqlite3.Connection, user_id: int) -> Row | None:
    return cast(
        Row | None,
        conn.execute(
            "SELECT * FROM sessions WHERE user_id=? AND slot='owned'", (user_id,)
        ).fetchone(),
    )


def _candidate(conn: sqlite3.Connection, user_id: int) -> Row:
    row = conn.execute(
        "SELECT * FROM sessions WHERE user_id=? AND slot='candidate'", (user_id,)
    ).fetchone()
    if row is None:
        raise RegistryError("replacement intent is unavailable")
    return cast(Row, row)


def _generation(session: Row | None) -> str | None:
    return session["generation"] if session is not None else None


def _key(row: Row) -> OperationKey:
    return OperationKey(row["user_id"], row["op_id"], row["admission_gen"])


def _operation(row: Row) -> Operation:
    key = _key(row)
    child = ChildIntent(key, row["child_id"]) if row["child_id"] is not None else None
    return Operation(
        key,
        row["kind"],
        row["origin_connection"],
        row["origin_id"],
        child,
        bool(row["dispatched"]),
        bool(row["cancelled"]),
        bool(row["recovering"]),
        bool(row["cleaned"]),
    )


def _active(conn: sqlite3.Connection, key: OperationKey) -> Row:
    _number(key.user_id)
    row = conn.execute(
        "SELECT * FROM operations WHERE user_id=? AND op_id=? AND admission_gen IS ?",
        (key.user_id, key.operation_id, key.admission_generation),
    ).fetchone()
    if row is None or row["fence_gen"] != _generation(_owned(conn, key.user_id)):
        raise Rejected("stale_operation")
    return cast(Row, row)


def _owner(conn: sqlite3.Connection, user_id: int) -> Row | None:
    return cast(
        Row | None,
        conn.execute("SELECT * FROM owners WHERE user_id=?", (user_id,)).fetchone(),
    )


def _operation_owner(conn: sqlite3.Connection, op: Row) -> Row:
    owner = _owner(conn, op["user_id"])
    if owner is None:
        raise RegistryError("operation has no storage owner")
    return owner


def _ready_child(conn: sqlite3.Connection, child: ChildIntent) -> Row:
    op = _active(conn, child.operation)
    if op["child_id"] != child.generation or op["cleaned"]:
        raise Rejected("stale_operation")
    if op["cancelled"] or op["recovering"]:
        raise Rejected("recovery_required")
    return op


def _terminal(
    conn: sqlite3.Connection,
    op: Row,
    outcome: Outcome,
    reason: OutcomeReason | None,
    generation: str | None,
) -> Terminal:
    if op["reported"]:
        row = conn.execute(
            "SELECT * FROM terminal WHERE user_id=? AND op_id=?",
            (op["user_id"], op["op_id"]),
        ).fetchone()
        if row is None:
            raise RegistryError("published terminal metadata is unavailable")
        return _summary(row)
    conn.execute(
        """INSERT INTO terminal VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id) DO UPDATE SET op_id=excluded.op_id,
              admission_gen=excluded.admission_gen,
              origin_connection=excluded.origin_connection,
              origin_id=excluded.origin_id,
              outcome=excluded.outcome, reason=excluded.reason,
              result_generation=excluded.result_generation""",
        (
            op["user_id"],
            op["op_id"],
            op["admission_gen"],
            op["origin_connection"],
            op["origin_id"],
            outcome,
            reason,
            generation,
        ),
    )
    return Terminal(
        _key(op), op["origin_connection"], op["origin_id"], outcome, reason, generation
    )


def _summary(row: Row) -> Terminal:
    return Terminal(
        _key(row),
        row["origin_connection"],
        row["origin_id"],
        row["outcome"],
        row["reason"],
        row["result_generation"],
    )


def _set_recovery(
    conn: sqlite3.Connection, user_id: int, reason: RecoveryReason | None
) -> None:
    conn.execute("UPDATE owners SET recovery=? WHERE user_id=?", (reason, user_id))


def _retire(conn: sqlite3.Connection, op: Row, reason: RecoveryReason | None) -> None:
    user = op["user_id"]
    _set_recovery(conn, user, reason)
    conn.execute("DELETE FROM sessions WHERE user_id=? AND slot='candidate'", (user,))
    conn.execute(
        "DELETE FROM operations WHERE user_id=? AND op_id=?", (user, op["op_id"])
    )


class SessionRegistry:
    """Open the registry. Call begin_restart only after taking service ownership."""

    def __init__(
        self, database_path: str, session_directory: str, working_directory: str
    ):
        self.root = absolute_path(session_directory)
        self.cwd = absolute_path(working_directory)
        with directory(self.root, private=True) as root, directory(self.cwd) as cwd:
            self._root_id = identity(os.fstat(root))
            self._cwd_id = identity(os.fstat(cwd))
        database = absolute_path(database_path)
        if database.is_relative_to(self.root):
            raise UnsafeStorage("database must be outside Pi session storage")
        self._db = Database(database_path, self._unused_storage)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _root(self) -> Iterator[int]:
        with directory(self.root, private=True) as fd:
            if identity(os.fstat(fd)) != self._root_id:
                raise UnsafeStorage("session root identity changed")
            yield fd
            with directory(self.root, private=True) as current:
                if identity(os.fstat(current)) != self._root_id:
                    raise UnsafeStorage("session root identity changed")

    def _unused_storage(self) -> bool:
        with self._root() as fd:
            return directory_empty(fd)

    def _new_owner(self, conn: sqlite3.Connection, user_id: int) -> Row:
        opaque = str(uuid4())
        with self._root() as root:
            dev, ino = create_directory(root, opaque)
        conn.execute(
            """INSERT INTO owners(user_id, storage_id, storage_dev, storage_ino)
               VALUES (?, ?, ?, ?)""",
            (user_id, opaque, dev, ino),
        )
        owner = _owner(conn, user_id)
        if owner is None:
            raise RegistryError("cannot read newly allocated storage owner")
        return owner

    @contextmanager
    def _user_dir(self, owner: Row) -> Iterator[int]:
        with (
            self._root() as root,
            owned_directory(
                root, _uuid(owner["storage_id"]), _id(owner, "storage")
            ) as user_fd,
        ):
            yield user_fd

    @contextmanager
    def _storage(self, owner: Row, session: Row | None) -> Iterator[int]:
        with self._user_dir(owner) as user_fd, directory(self.cwd) as cwd:
            expected = _id(session, "cwd") if session is not None else self._cwd_id
            if identity(os.fstat(cwd)) != expected or (
                session is not None and session["cwd"] != str(self.cwd)
            ):
                raise UnsafeStorage("approved working directory identity changed")
            if session is None:
                yield user_fd
            else:
                with owned_directory(
                    user_fd, _uuid(session["dir_id"]), _id(session, "dir")
                ) as folder:
                    yield folder
            with directory(self.cwd) as current:
                if identity(os.fstat(current)) != expected:
                    raise UnsafeStorage("approved working directory identity changed")

    def _path(self, owner: Row, session: Row) -> Path:
        return self.root / _uuid(owner["storage_id"]) / _uuid(session["dir_id"])

    def _allocate(
        self, conn: sqlite3.Connection, owner: Row, slot: str, reuse: Row | None
    ) -> str:
        generation, session_id = str(uuid4()), str(uuid4())
        if reuse is None:
            folder = str(uuid4())
            with self._storage(owner, None) as user_fd:
                dev, ino = create_directory(user_fd, folder)
        else:
            folder = reuse["dir_id"]
            dev, ino = _id(reuse, "dir")
        conn.execute(
            """INSERT INTO sessions(user_id, slot, session_id, generation, dir_id,
                   dir_dev, dir_ino, cwd, cwd_dev, cwd_ino)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                owner["user_id"],
                slot,
                session_id,
                generation,
                folder,
                dev,
                ino,
                str(self.cwd),
                *self._cwd_id,
            ),
        )
        return generation

    def _stored_name(self, owner: Row, session: Row) -> str:
        name = session["filename"]
        if not isinstance(name, str) or Path(name).name != name:
            raise UnusableTranscript("invalid stored transcript basename")
        path = self._path(owner, session)
        return native_basename(path, str(path / name), session["pi_id"])

    def _inspect(
        self,
        owner: Row,
        session: Row | None,
        *,
        skip_transcript: bool = False,
    ) -> RecoveryReason | None:
        try:
            with self._storage(owner, session) as folder:
                if session is None or skip_transcript:
                    return None
                if session["filename"] is None:
                    return None
                name = self._stored_name(owner, session)
                if session["file_dev"] is not None:
                    with transcript(
                        folder, name, session["pi_id"], self.cwd, _id(session, "file")
                    ):
                        pass
                elif session["touched"]:
                    raise UnusableTranscript("unreconciled provisional transcript")
                else:
                    require_absent(folder, name)
        except UnsafeStorage:
            return "ownership_unverified"
        except UnusableTranscript:
            return "transcript_unusable"
        return None

    def status(self, user_id: int) -> Status:
        """Read correlated metadata without opening a Pi transcript."""
        with self._db.transaction() as conn:
            owner = _owner(conn, _number(user_id))
            session = _owned(conn, user_id)
            active = conn.execute(
                "SELECT * FROM operations WHERE user_id=?", (user_id,)
            ).fetchone()
            last = conn.execute(
                "SELECT * FROM terminal WHERE user_id=?", (user_id,)
            ).fetchone()
            reason = owner["recovery"] if owner is not None else None
            if reason == "transcript_unusable" and active is not None:
                reason = "interrupted_reconciling"
            association = None
            if session is not None:
                association = Association(
                    session["session_id"],
                    session["generation"],
                    "recovery_required"
                    if reason
                    else (
                        "persisted"
                        if session["file_dev"] is not None
                        else "provisional"
                    ),
                    session["pi_id"],
                )
            return Status(
                association,
                _operation(active)
                if active is not None and not active["reported"]
                else None,
                _summary(last) if last is not None else None,
                reason,
            )

    def admit(
        self,
        user_id: int,
        kind: OperationKind,
        expected_generation: str | None,
        connection_id: str,
        request_id: int,
    ) -> OperationKey:
        """Durably reserve the single owner slot before any native work."""
        _number(user_id)
        _number(request_id)
        _uuid(connection_id)
        if expected_generation is not None:
            _uuid(expected_generation)
        if kind not in ("prompt", "new_session"):
            raise RegistryError("unsupported operation kind")
        key = OperationKey(user_id, str(uuid4()), expected_generation)
        with self._db.transaction(write=True) as conn:
            owner = _owner(conn, user_id)
            prior = _owned(conn, user_id)
            if _generation(prior) != expected_generation:
                raise Rejected("stale_session")
            if (
                conn.execute(
                    "SELECT 1 FROM operations WHERE user_id=?", (user_id,)
                ).fetchone()
                is not None
            ):
                if owner is not None and owner["recovery"] not in (
                    None,
                    "transcript_unusable",
                ):
                    raise Rejected("recovery_required")
                raise Rejected("busy")
            reason = owner["recovery"] if owner is not None else None
            abandoned = kind == "new_session" and reason == "transcript_unusable"
            if reason is not None and not abandoned:
                raise Rejected("recovery_required")
            if owner is None:
                owner = self._new_owner(conn, user_id)
            problem = self._inspect(owner, prior, skip_transcript=abandoned)
            if problem is not None:
                _set_recovery(conn, user_id, problem)
            else:
                fence = expected_generation
                if kind == "prompt" and prior is None:
                    fence = self._allocate(conn, owner, "owned", None)
                if kind == "new_session":
                    self._allocate(
                        conn, owner, "candidate", None if abandoned else prior
                    )
                conn.execute(
                    """INSERT INTO operations(user_id, op_id, kind, admission_gen,
                           fence_gen, origin_connection, origin_id, abandoned)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        user_id,
                        key.operation_id,
                        kind,
                        expected_generation,
                        fence,
                        connection_id,
                        request_id,
                        abandoned,
                    ),
                )
        if problem is not None:
            raise Rejected("recovery_required")
        return key

    def _launch_session(self, conn: sqlite3.Connection, op: Row) -> Row:
        owned = _owned(conn, op["user_id"])
        if owned is not None and not op["abandoned"]:
            return owned
        return _candidate(conn, op["user_id"])

    @contextmanager
    def launch_plan(self, child: ChildIntent) -> Iterator[LaunchPlan]:
        """Pin the exact restore file through launch and readiness verification."""
        with self._db.transaction() as conn:
            op = _ready_child(conn, child)
            owner, session = _operation_owner(conn, op), self._launch_session(conn, op)
        path = self._path(owner, session)
        with self._storage(owner, session) as folder:
            if session["slot"] == "candidate" and not directory_empty(folder):
                raise UnsafeStorage("fresh replacement storage is not empty")
            restore = None
            check: AbstractContextManager[Identity | None] = nullcontext()
            if session["file_dev"] is not None:
                name = self._stored_name(owner, session)
                restore = path / name
                check = transcript(
                    folder, name, session["pi_id"], self.cwd, _id(session, "file")
                )
            with check:
                yield LaunchPlan(
                    path, self.cwd, restore, session["slot"] == "candidate"
                )
        with self._db.transaction() as conn:
            _ready_child(conn, child)

    def begin_child(self, key: OperationKey) -> ChildIntent:
        """Persist possible launch before a process can be created."""
        child = ChildIntent(key, str(uuid4()))
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            if op["child_id"] is not None or op["cancelled"] or op["recovering"]:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET child_id=? WHERE user_id=?",
                (child.generation, key.user_id),
            )
        return child

    def _observe(
        self,
        conn: sqlite3.Connection,
        owner: Row,
        session: Row,
        native: NativeSession,
        *,
        bind: bool,
    ) -> None:
        name = native_basename(
            self._path(owner, session), native.file_path, native.pi_id
        )
        if native.cwd != str(self.cwd):
            raise UnusableTranscript("reported working directory does not match")
        with self._storage(owner, session) as folder:
            if session["file_dev"] is not None:
                if name != session["filename"] or native.pi_id != session["pi_id"]:
                    raise UnusableTranscript("Pi reported a different owned session")
                with transcript(
                    folder, name, native.pi_id, self.cwd, _id(session, "file")
                ):
                    pass
            else:
                if session["touched"]:
                    raise UnusableTranscript(
                        "cannot rebind an unresolved provisional session"
                    )
                if session["filename"] is not None:
                    require_absent(folder, self._stored_name(owner, session))
                require_absent(folder, name)
                if bind:
                    conn.execute(
                        """UPDATE sessions SET pi_id=?, filename=?
                           WHERE user_id=? AND generation=?""",
                        (native.pi_id, name, owner["user_id"], session["generation"]),
                    )

    def record_preflight(self, child: ChildIntent, native: NativeSession) -> None:
        """Bind or verify the exact native locator after qualified readiness."""
        with self._db.transaction(write=True) as conn:
            op = _ready_child(conn, child)
            if op["preflight"]:
                raise Rejected("stale_operation")
            session = self._launch_session(conn, op)
            owner = _operation_owner(conn, op)
            if session["slot"] == "candidate":
                with self._storage(owner, session) as folder:
                    if not directory_empty(folder):
                        raise UnsafeStorage("fresh replacement storage is not empty")
            self._observe(
                conn,
                owner,
                session,
                native,
                bind=op["kind"] == "prompt" or session["slot"] == "candidate",
            )
            conn.execute(
                "UPDATE operations SET preflight=1 WHERE user_id=?", (op["user_id"],)
            )

    def mark_dispatch(self, child: ChildIntent) -> None:
        """Commit dispatch uncertainty before native prompt or replacement writes."""
        with self._db.transaction(write=True) as conn:
            op = _ready_child(conn, child)
            if not op["preflight"] or op["dispatched"]:
                raise Rejected("stale_operation")
            if op["kind"] == "new_session" and (
                op["abandoned"] or op["fence_gen"] is None
            ):
                raise Rejected("stale_operation")
            own = _owned(conn, op["user_id"])
            if self._inspect(_operation_owner(conn, op), own) is not None:
                raise UnusableTranscript("cannot verify the session before dispatch")
            conn.execute(
                "UPDATE operations SET dispatched=1 WHERE user_id=?", (op["user_id"],)
            )
            if op["kind"] == "prompt":
                conn.execute(
                    """UPDATE sessions SET touched=1
                       WHERE user_id=? AND slot='owned' AND generation=?""",
                    (op["user_id"], op["fence_gen"]),
                )

    def record_replacement(self, child: ChildIntent, native: NativeSession) -> None:
        """Record a correlated native replacement locator for the pending intent."""
        with self._db.transaction(write=True) as conn:
            op = _ready_child(conn, child)
            if op["kind"] != "new_session" or not op["dispatched"]:
                raise Rejected("stale_operation")
            candidate = _candidate(conn, op["user_id"])
            if candidate["pi_id"] is not None:
                raise Rejected("stale_operation")
            self._observe(
                conn, _operation_owner(conn, op), candidate, native, bind=True
            )

    def cancel(self, key: OperationKey) -> None:
        """Arbitrate a cancellation against terminal commit in SQLite."""
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            if op["reported"] or op["recovering"]:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET cancelled=1 WHERE user_id=?", (key.user_id,)
            )

    def confirm_cleanup(self, evidence: CleanupEvidence) -> None:
        """Record trusted containment and cleanup proof for the operation's child."""
        child = evidence.child
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            if op["child_id"] != child.generation:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET cleaned=1 WHERE user_id=?", (op["user_id"],)
            )

    def _promote(
        self,
        conn: sqlite3.Connection,
        owner: Row,
        session: Row,
        *,
        allow_absent: bool,
    ) -> None:
        name = self._stored_name(owner, session)
        with self._storage(owner, session) as folder:
            if allow_absent:
                try:
                    os.stat(name, dir_fd=folder, follow_symlinks=False)
                except FileNotFoundError:
                    return
            expected = _id(session, "file") if session["file_dev"] is not None else None
            with transcript(
                folder, name, session["pi_id"], self.cwd, expected, durable=True
            ) as found:
                pass
        conn.execute(
            """UPDATE sessions SET file_dev=?, file_ino=?
               WHERE user_id=? AND generation=?""",
            (*found, owner["user_id"], session["generation"]),
        )

    def _matches_end(
        self, owner: Row, session: Row | None, native: NativeSession | None
    ) -> bool:
        if native is None or session is None or native.cwd != str(self.cwd):
            return False
        path = self._path(owner, session)
        try:
            name = native_basename(path, native.file_path, native.pi_id)
        except UnusableTranscript:
            return False
        pi_id: str | None = session["pi_id"]
        filename: str | None = session["filename"]
        return native.pi_id == pi_id and name == filename

    @staticmethod
    def _mark_unused(conn: sqlite3.Connection, op: Row) -> None:
        conn.execute(
            """UPDATE sessions SET touched=0 WHERE user_id=?
               AND generation=? AND file_dev IS NULL""",
            (op["user_id"], op["fence_gen"]),
        )

    @staticmethod
    def _pending_cleanup(conn: sqlite3.Connection, op: Row) -> Terminal:
        user = op["user_id"]
        _set_recovery(conn, user, "cleanup_unverified")
        conn.execute(
            "UPDATE operations SET recovering=1, reported=1 WHERE user_id=?", (user,)
        )
        return _terminal(conn, op, "uncertain", "cleanup_unverified", op["fence_gen"])

    def finish(
        self,
        key: OperationKey,
        outcome: Outcome,
        reason: OutcomeReason | None,
        *,
        native: NativeSession | None = None,
        unaffected: UnaffectedSessionEvidence | None = None,
    ) -> Terminal:
        """Commit a supervisor's terminal result with any association change."""
        if not valid_outcome_reason(outcome, reason):
            raise RegistryError("invalid operation outcome")
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            if op["recovering"]:
                raise Rejected("recovery_required")
            if op["child_id"] is not None and not op["cleaned"]:
                if outcome == "uncertain" and reason == "cleanup_unverified":
                    return self._pending_cleanup(conn, op)
                raise Rejected("recovery_required")
            if (op["cancelled"] and outcome not in ("cancelled", "uncertain")) or (
                outcome == "cancelled" and not op["cancelled"]
            ):
                raise Rejected("stale_operation")
            if outcome == "succeeded" and not op["preflight"]:
                raise Rejected("stale_operation")
            if reason == "session_vetoed" and (
                op["kind"] != "new_session" or not op["dispatched"]
            ):
                raise Rejected("stale_operation")
            if outcome == "uncertain":
                return self._uncertain(conn, op, reason)
            if unaffected is not None and unaffected != UnaffectedSessionEvidence(
                key, op["fence_gen"]
            ):
                raise Rejected("stale_operation")
            prior_unaffected = unaffected is not None and outcome in (
                "cancelled",
                "failed",
            )
            return self._finish_verified(
                conn, op, outcome, reason, native, prior_unaffected
            )

    def _uncertain(
        self,
        conn: sqlite3.Connection,
        op: Row,
        reason: OutcomeReason | None,
    ) -> Terminal:
        _set_recovery(conn, op["user_id"], "interrupted_reconciling")
        conn.execute(
            "UPDATE operations SET recovering=1, reported=1 WHERE user_id=?",
            (op["user_id"],),
        )
        return _terminal(conn, op, "uncertain", reason, op["fence_gen"])

    def _finish_verified(
        self,
        conn: sqlite3.Connection,
        op: Row,
        outcome: Outcome,
        reason: OutcomeReason | None,
        native: NativeSession | None,
        prior_unaffected: bool,
    ) -> Terminal:
        user = op["user_id"]
        owner, prior = _operation_owner(conn, op), _owned(conn, user)
        generation = op["fence_gen"]
        replace = op["kind"] == "new_session" and outcome == "succeeded"
        if op["kind"] == "prompt" and outcome == "succeeded" and not op["dispatched"]:
            raise Rejected("stale_operation")
        observed_session = _candidate(conn, user) if replace else prior
        needs_observation = replace or (bool(op["dispatched"]) and not prior_unaffected)
        if needs_observation and not self._matches_end(owner, observed_session, native):
            failure: OutcomeReason = (
                "completion_unverified"
                if op["kind"] == "prompt"
                else "replacement_unverified"
            )
            return self._uncertain(conn, op, failure)
        unused = op["kind"] == "prompt" and prior_unaffected
        if unused:
            self._mark_unused(conn, op)
            prior = _owned(conn, user)
        try:
            if (
                op["kind"] == "prompt"
                and op["dispatched"]
                and not unused
                and prior is not None
            ):
                self._promote(conn, owner, prior, allow_absent=False)
                prior = _owned(conn, user)
            problem = self._inspect(owner, prior, skip_transcript=bool(op["abandoned"]))
            if problem is None and replace:
                candidate = _candidate(conn, user)
                if candidate["filename"] is None:
                    raise UnusableTranscript("replacement has no verified locator")
                self._promote(conn, owner, candidate, allow_absent=True)
                conn.execute(
                    """DELETE FROM sessions
                       WHERE user_id=? AND slot='owned' AND generation=?""",
                    (user, generation),
                )
                conn.execute(
                    """UPDATE sessions SET slot='owned'
                       WHERE user_id=? AND slot='candidate'""",
                    (user,),
                )
                generation = candidate["generation"]
        except UnsafeStorage:
            problem = "ownership_unverified"
        except UnusableTranscript:
            if replace:
                return self._uncertain(conn, op, "replacement_unverified")
            problem = "transcript_unusable"
        if problem is not None:
            outcome, reason = "uncertain", "session_inconsistent"
        elif op["abandoned"] and not replace:
            problem = "transcript_unusable"
        terminal = _terminal(conn, op, outcome, reason, generation)
        _retire(conn, op, problem)
        return terminal

    def begin_restart(self) -> None:
        """Invalidate prior execution after gaining exclusive service ownership."""
        with self._db.transaction(write=True) as conn:
            conn.execute("UPDATE operations SET recovering=1")
            conn.execute(
                """UPDATE owners SET recovery = (
                       SELECT CASE WHEN child_id IS NOT NULL AND cleaned=0
                           THEN 'cleanup_unverified' ELSE 'interrupted_reconciling' END
                       FROM operations WHERE operations.user_id=owners.user_id
                   ) WHERE user_id IN (SELECT user_id FROM operations)"""
            )

    def reconcile(
        self,
        key: OperationKey,
        unaffected: UnaffectedSessionEvidence | None = None,
    ) -> Terminal:
        """Reconcile a prior operation without native dispatch or transcript writes."""
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            if not op["recovering"]:
                raise Rejected("stale_operation")
            if op["child_id"] is not None and not op["cleaned"]:
                return self._pending_cleanup(conn, op)
            if op["dispatched"] and unaffected != UnaffectedSessionEvidence(
                key, op["fence_gen"]
            ):
                return self._uncertain(conn, op, "adapter_restart")
            user = op["user_id"]
            owner = _operation_owner(conn, op)
            prior = _owned(conn, user)
            # Proof that an interrupted first dispatch left the provisional
            # association unused is still subject to the absent-file check.
            if op["kind"] == "prompt" and op["dispatched"] and prior is not None:
                self._mark_unused(conn, op)
                prior = _owned(conn, user)
            problem = self._inspect(owner, prior, skip_transcript=bool(op["abandoned"]))
            if op["abandoned"] and problem is None:
                problem = "transcript_unusable"
            outcome: Outcome = "interrupted" if problem is None else "uncertain"
            terminal = _terminal(conn, op, outcome, "adapter_restart", op["fence_gen"])
            _retire(conn, op, problem)
            return terminal

    def recovery_operations(self) -> tuple[Operation, ...]:
        """List only durable unresolved work for the exclusive restart coordinator."""
        with self._db.transaction() as conn:
            return tuple(
                _operation(row)
                for row in conn.execute(
                    "SELECT * FROM operations WHERE recovering=1 ORDER BY user_id"
                )
            )

    def check_association(self, user_id: int) -> RecoveryReason | None:
        """Validate one idle owner's current association before future admission."""
        with self._db.transaction(write=True) as conn:
            owner = _owner(conn, _number(user_id))
            if owner is None:
                return None
            if (
                conn.execute(
                    "SELECT 1 FROM operations WHERE user_id=?", (user_id,)
                ).fetchone()
                is not None
            ):
                raise Rejected("busy")
            previous = cast(RecoveryReason | None, owner["recovery"])
            if previous in ("cleanup_unverified", "interrupted_reconciling"):
                return previous
            problem = self._inspect(
                owner,
                _owned(conn, user_id),
                skip_transcript=previous == "transcript_unusable",
            )
            if problem is not None:
                _set_recovery(conn, user_id, problem)
                return problem
            if previous == "ownership_unverified":
                _set_recovery(conn, user_id, None)
                return None
            return previous
