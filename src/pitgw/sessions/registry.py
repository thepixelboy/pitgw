"""Transactional ownership, admission, replacement and recovery primitives."""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self, cast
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
    EMPTY_NAMESPACE,
    FileEvidence,
    Stamp,
    absolute_path,
    create_directory,
    directory,
    directory_empty,
    entry_stat,
    identity,
    namespace,
    native_basename,
    owned_directory,
    require_absent,
    stamp,
    transcript,
)
from pitgw.sessions.models import (
    Association,
    ChildInstance,
    ChildIntent,
    Containment,
    Identity,
    LaunchPlan,
    NativeObservation,
    NativeRequest,
    NativeSession,
    Operation,
    OperationKey,
    OperationKind,
    RegistryError,
    Rejected,
    Status,
    SupervisorEvidence,
    Terminal,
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


def _launch_stamps(folder: Stamp, file: Stamp | None) -> str:
    return json.dumps([folder, file])


def _instance(row: Row) -> ChildInstance | None:
    if row["instance_id"] is None:
        return None
    return ChildInstance(
        _key(row), row["instance_session_gen"], row["child_id"], row["instance_id"]
    )


def _operation(row: Row) -> Operation:
    key = _key(row)
    return Operation(
        key,
        row["kind"],
        row["origin_connection"],
        row["origin_id"],
        _instance(row),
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


def _same_child(op: Row, child: ChildInstance) -> None:
    if _instance(op) != child:
        raise Rejected("stale_operation")


def _scope(row: Row) -> Containment:
    child = ChildInstance(
        OperationKey(row["user_id"], _uuid(row["op_id"]), row["admission_gen"]),
        _uuid(row["session_gen"]),
        _uuid(row["scope_id"]),
        _uuid(row["instance_id"]),
    )
    leaf = None if row["leaf_dev"] is None else _id(row, "leaf")
    return Containment(child, row["anchor"], leaf, bool(row["cleaned"]))


def _recorded_scope(
    conn: sqlite3.Connection, child: ChildInstance
) -> Containment | None:
    row = conn.execute(
        "SELECT * FROM containment WHERE scope_id=?", (child.containment_id,)
    ).fetchone()
    if row is None:
        return None
    scope = _scope(row)
    if scope.child != child:
        raise Rejected("stale_operation")
    return scope


def _live_child(op: Row, child: ChildInstance) -> None:
    _same_child(op, child)
    if not op["started"] or op["cleaned"]:
        raise Rejected("stale_operation")
    if op["cancelled"] or op["recovering"]:
        raise Rejected("recovery_required")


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


@dataclass(frozen=True)
class _View:
    user: int
    owner: Row | None
    prior: Row | None
    op: Row | None
    candidate: Row | None


def _view(conn: sqlite3.Connection, user: int) -> _View:
    return _View(
        user,
        _owner(conn, user),
        _owned(conn, user),
        conn.execute("SELECT * FROM operations WHERE user_id=?", (user,)).fetchone(),
        conn.execute(
            "SELECT * FROM sessions WHERE user_id=? AND slot='candidate'", (user,)
        ).fetchone(),
    )


def _recheck(conn: sqlite3.Connection, view: _View) -> None:
    if _view(conn, view.user) != view:
        raise Rejected("stale_operation")


@dataclass(frozen=True)
class _Inspection:
    folder: Stamp
    name: str | None
    file: FileEvidence | None
    inventory: str | None

    def baseline(self) -> str:
        # Content equality uses identity and digest. Timestamps only fence the
        # shorter inspection-to-commit window.
        file = [*self.file.identity, self.file.digest] if self.file else None
        name = self.name if file else None
        return json.dumps([self.folder[:2], name, file, self.inventory])


@dataclass(frozen=True)
class _Allocation:
    session_id: str
    generation: str
    directory_id: str
    identity: Identity


class SessionRegistry:
    """Open the registry. Call begin_restart only after taking service ownership."""

    def __init__(
        self,
        database_path: str,
        session_directory: str,
        working_directory: str,
        *,
        supervisor: SupervisorEvidence | None = None,
    ):
        self._supervisor = supervisor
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

    def _stored_name(self, owner: Row, session: Row) -> str:
        name = session["filename"]
        if not isinstance(name, str) or Path(name).name != name:
            raise UnusableTranscript("invalid stored transcript basename")
        path = self._path(owner, session)
        return native_basename(path, str(path / name), session["pi_id"])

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

    @contextmanager
    def _scan(
        self,
        owner: Row,
        session: Row | None,
        *,
        skip: bool = False,
        promote: bool = False,
        inventory: bool = False,
        inventory_exclude: str | None = None,
    ) -> Iterator[_Inspection]:
        """Prepare filesystem evidence. Call outside the global write transaction."""
        with self._storage(owner, session) as folder:
            folder_stamp = stamp(os.fstat(folder))
            if session is None or skip:
                yield _Inspection(folder_stamp, None, None, None)
                return
            name, pi_id = None, None
            if session["filename"] is not None:
                name, pi_id = self._stored_name(owner, session), session["pi_id"]
            content: AbstractContextManager[FileEvidence | None] = nullcontext()
            if session["file_dev"] is not None:
                if name is None or pi_id is None:
                    raise UnusableTranscript("persisted transcript has no locator")
                content = transcript(
                    folder, name, pi_id, self.cwd, _id(session, "file"), durable=promote
                )
            elif name is not None:
                if promote:
                    try:
                        entry_stat(folder, name)
                    except FileNotFoundError:
                        pass
                    else:
                        if pi_id is None:
                            raise UnusableTranscript(
                                "transcript has no native identity"
                            )
                        content = transcript(
                            folder, name, pi_id, self.cwd, None, durable=True
                        )
                else:
                    require_absent(folder, name)
            with content as evidence:
                listing = None
                if inventory or session["file_dev"] is None:
                    listing = namespace(
                        folder,
                        exclude=name if evidence and promote else inventory_exclude,
                    )
                    if session["file_dev"] is None and listing != session["namespace"]:
                        raise UnusableTranscript(
                            "unexpected files in provisional storage"
                        )
                proof = _Inspection(folder_stamp, name, evidence, listing)
                self._verify_scan(folder, proof)
                yield proof

    def _verify_launch_stamps(self, fd: int, owner: Row, session: Row, op: Row) -> None:
        file = None
        if session["file_dev"] is not None:
            try:
                file = stamp(entry_stat(fd, self._stored_name(owner, session)))
            except OSError:
                raise UnusableTranscript("owned transcript disappeared") from None
        if _launch_stamps(stamp(os.fstat(fd)), file) != op["launch_stamps"]:
            raise UnusableTranscript("session changed since launch authorization")

    @staticmethod
    def _verify_scan(fd: int, proof: _Inspection) -> None:
        if stamp(os.fstat(fd)) != proof.folder:
            raise UnsafeStorage("inspected session directory changed")
        if proof.name is None:
            return
        if proof.file is None:
            require_absent(fd, proof.name)
        else:
            try:
                unchanged = stamp(entry_stat(fd, proof.name)) == proof.file.stamp
            except OSError:
                unchanged = False
            if not unchanged:
                raise UnusableTranscript("inspected transcript changed")

    def _verify_prepared(
        self, owner: Row, session: Row | None, proof: _Inspection | None
    ) -> None:
        if proof is not None:
            with self._storage(owner, session) as fd:
                self._verify_scan(fd, proof)

    def _prepare(
        self,
        owner: Row,
        session: Row | None,
        *,
        skip: bool = False,
        promote: bool = False,
        inventory: bool = False,
        inventory_exclude: str | None = None,
    ) -> tuple[_Inspection | None, RecoveryReason | None]:
        try:
            with self._scan(
                owner,
                session,
                skip=skip,
                promote=promote,
                inventory=inventory,
                inventory_exclude=inventory_exclude,
            ) as proof:
                return proof, None
        except UnsafeStorage:
            return None, "ownership_unverified"
        except UnusableTranscript:
            return None, "transcript_unusable"

    def _create_owner(self, user: int) -> Row:
        opaque = str(uuid4())
        with self._root() as fd:
            dev, ino = create_directory(fd, opaque)
        # Match the schema's columns and row type so the usual ownership
        # checks apply to prepared storage before inserting the owner.
        with self._db.transaction() as conn:
            return cast(
                Row,
                conn.execute(
                    """SELECT ? AS user_id, ? AS storage_id, ? AS storage_dev,
                          ? AS storage_ino, NULL AS recovery""",
                    (user, opaque, dev, ino),
                ).fetchone(),
            )

    def _allocate(self, owner: Row, reuse: Row | None) -> _Allocation:
        if reuse is None:
            dirname = str(uuid4())
            with self._storage(owner, None) as fd:
                file_id = create_directory(fd, dirname)
        else:
            dirname, file_id = reuse["dir_id"], _id(reuse, "dir")
        return _Allocation(str(uuid4()), str(uuid4()), dirname, file_id)

    def _insert_session(
        self, conn: sqlite3.Connection, owner: Row, slot: str, allocation: _Allocation
    ) -> None:
        with (
            self._storage(owner, None) as parent,
            owned_directory(parent, allocation.directory_id, allocation.identity),
        ):
            conn.execute(
                """INSERT INTO sessions(user_id, slot, session_id, generation, dir_id,
                   dir_dev, dir_ino, cwd, cwd_dev, cwd_ino, namespace)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    owner["user_id"],
                    slot,
                    allocation.session_id,
                    allocation.generation,
                    allocation.directory_id,
                    *allocation.identity,
                    str(self.cwd),
                    *self._cwd_id,
                    EMPTY_NAMESPACE,
                ),
            )

    @staticmethod
    def _admission(view: _View, kind: OperationKind, expected: str | None) -> bool:
        if _generation(view.prior) != expected:
            raise Rejected("stale_session")
        reason = view.owner["recovery"] if view.owner is not None else None
        if view.op is not None:
            if reason not in (None, "transcript_unusable"):
                raise Rejected("recovery_required")
            raise Rejected("busy")
        abandoned = kind == "new_session" and reason == "transcript_unusable"
        if reason is not None and not abandoned:
            raise Rejected("recovery_required")
        return abandoned

    def admit(
        self,
        user_id: int,
        kind: OperationKind,
        expected_generation: str | None,
        connection_id: str,
        request_id: int,
    ) -> OperationKey:
        _number(user_id)
        _number(request_id)
        _uuid(connection_id)
        if expected_generation is not None:
            _uuid(expected_generation)
        if kind not in ("prompt", "new_session"):
            raise RegistryError("unsupported operation kind")
        key = OperationKey(user_id, str(uuid4()), expected_generation)
        with self._db.transaction() as conn:
            view = _view(conn, user_id)
            abandoned = self._admission(view, kind, expected_generation)
        owner = view.owner if view.owner is not None else self._create_owner(user_id)
        prepared, problem = self._prepare(owner, view.prior, skip=abandoned)
        allocation = None
        if problem is None and (view.prior is None or kind == "new_session"):
            allocation = self._allocate(owner, None if abandoned else view.prior)
            if view.prior is None:
                prepared, problem = self._prepare(owner, None)

        with self._db.transaction(write=True) as conn:
            self._admission(_view(conn, user_id), kind, expected_generation)
            _recheck(conn, view)
            if (
                conn.execute(
                    """SELECT 1 FROM operations WHERE op_id=?
                   UNION ALL SELECT 1 FROM terminal WHERE op_id=?""",
                    (key.operation_id, key.operation_id),
                ).fetchone()
                is not None
            ):
                raise RegistryError("operation identifier already exists")
            if view.owner is None:
                conn.execute(
                    "INSERT INTO owners VALUES (?, ?, ?, ?, NULL)",
                    (user_id, owner["storage_id"], *_id(owner, "storage")),
                )
            if problem is not None:
                _set_recovery(conn, user_id, problem)
            else:
                self._verify_prepared(owner, view.prior, prepared)
                fence = expected_generation
                if allocation is not None:
                    slot = "candidate" if kind == "new_session" else "owned"
                    self._insert_session(conn, owner, slot, allocation)
                    if kind == "prompt":
                        fence = allocation.generation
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

    def begin_child(self, key: OperationKey) -> ChildIntent:
        """Reserve an unconsumed launch claim. It cannot authorize execution."""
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

    @staticmethod
    def _launch_session(view: _View, op: Row) -> Row:
        if view.prior is not None and not op["abandoned"]:
            return view.prior
        if view.candidate is None:
            raise RegistryError("replacement intent is unavailable")
        return view.candidate

    @contextmanager
    def launch_plan(self, claim: ChildIntent) -> Iterator[LaunchPlan]:
        """Consume the claim and persist evidence before yielding one launch plan."""
        if self._supervisor is None:
            raise Rejected("recovery_required")
        key = claim.operation
        with self._db.transaction() as conn:
            op = _active(conn, key)
            if (
                op["child_id"] != claim.generation
                or op["instance_id"] is not None
                or op["cancelled"]
                or op["recovering"]
            ):
                raise Rejected("stale_operation")
            view = _view(conn, key.user_id)
            owner = _operation_owner(conn, op)
            session = self._launch_session(view, op)
        path = self._path(owner, session)
        child = ChildInstance(
            key, session["generation"], claim.generation, str(uuid4())
        )
        inventory = op["kind"] == "new_session" and session["slot"] == "owned"
        with self._scan(owner, session, inventory=inventory) as proof:
            with self._db.transaction(write=True) as conn:
                _recheck(conn, view)
                self._verify_prepared(owner, session, proof)
                if inventory:
                    conn.execute(
                        """UPDATE sessions SET namespace=?
                           WHERE user_id=? AND slot='candidate'""",
                        (proof.inventory, key.user_id),
                    )
                conn.execute(
                    """UPDATE operations SET instance_id=?, instance_session_gen=?,
                           baseline=?, launch_stamps=?
                       WHERE user_id=?""",
                    (
                        child.instance_id,
                        child.session_generation,
                        proof.baseline(),
                        _launch_stamps(
                            proof.folder, proof.file.stamp if proof.file else None
                        ),
                        key.user_id,
                    ),
                )
            restore = (
                path / proof.name if proof.file is not None and proof.name else None
            )
            yield LaunchPlan(
                path,
                self.cwd,
                restore,
                session["slot"] == "candidate",
                child,
                _id(session, "cwd"),
            )
            self._verify_prepared(owner, session, proof)

    def confirm_started(self, child: ChildInstance, receipt: object) -> None:
        """Bind the concrete incarnation to a supervisor-verified process."""
        if (
            not isinstance(child, ChildInstance)
            or self._supervisor is None
            or not self._supervisor.child_started(child, receipt)
        ):
            raise Rejected("recovery_required")
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            if op["started"] or op["cleaned"] or op["recovering"]:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET started=1 WHERE user_id=?", (op["user_id"],)
            )

    def reserve_scope(self, child: ChildInstance, anchor: str) -> Containment:
        """Record the owned name before creating the kernel scope."""
        if not anchor or len(anchor) > 8192:
            raise RegistryError("invalid containment anchor")
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            if op["started"] or op["cleaned"] or op["recovering"] or op["cancelled"]:
                raise Rejected("stale_operation")
            conn.execute(
                """INSERT INTO containment
                   (scope_id, user_id, op_id, admission_gen, session_gen,
                    instance_id, anchor)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    child.containment_id,
                    child.operation.user_id,
                    child.operation.operation_id,
                    child.operation.admission_generation,
                    child.session_generation,
                    child.instance_id,
                    anchor,
                ),
            )
        return Containment(child, anchor, None, False)

    def arm_scope(self, scope: Containment, leaf: Identity) -> Containment:
        """Commit an exclusive, verified leaf before external execution is possible."""
        child = scope.child
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            if (
                op["recovering"]
                or op["cleaned"]
                or op["started"]
                or scope.leaf is not None
                or scope.cleaned
                or _recorded_scope(conn, child) != scope
            ):
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE containment SET leaf_dev=?, leaf_ino=? WHERE scope_id=?",
                (*leaf, child.containment_id),
            )
        return Containment(child, scope.anchor, leaf, False)

    def placement_permitted(self, child: ChildInstance) -> bool:
        """Check cancellation before cloning. Gate release has a separate fence."""
        with self._db.transaction() as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            return not (op["cancelled"] or op["recovering"] or op["cleaned"])

    def verify_gated_storage(self, child: ChildInstance) -> None:
        """Recheck inspected metadata before a gated child can open the transcript."""
        with self._db.transaction() as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            owner = _operation_owner(conn, op)
            session = self._launch_session(_view(conn, child.operation.user_id), op)
        with self._storage(owner, session) as folder:
            self._verify_launch_stamps(folder, owner, session, op)

    def scopes(self) -> tuple[Containment, ...]:
        with self._db.transaction() as conn:
            return tuple(
                _scope(row) for row in conn.execute("SELECT * FROM containment")
            )

    @contextmanager
    def child_release(self, child: ChildInstance) -> Iterator[None]:
        """Order a single nonblocking gate write against durable cancellation."""
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            scope = _recorded_scope(conn, child)
            if (
                not op["started"]
                or op["cleaned"]
                or op["cancelled"]
                or op["recovering"]
                or scope is None
                or scope.leaf is None
                or scope.cleaned
            ):
                raise Rejected("stale_operation")
            yield

    def scope(self, child: ChildInstance) -> Containment | None:
        with self._db.transaction() as conn:
            return _recorded_scope(conn, child)

    def forget_scope(self, scope: Containment) -> None:
        """Retire the removal record after a verified empty scope was removed."""
        with self._db.transaction(write=True) as conn:
            if not scope.cleaned or _recorded_scope(conn, scope.child) != scope:
                raise Rejected("stale_operation")
            conn.execute(
                "DELETE FROM containment WHERE scope_id=?",
                (scope.child.containment_id,),
            )

    def request_observation(
        self,
        child: ChildInstance,
        phase: Literal["preflight", "replacement", "terminal"],
    ) -> NativeRequest:
        """Reserve the native request ID before sending a correlated state probe."""
        request = NativeRequest(child, str(uuid4()), phase)
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            if not op["started"] or op["cleaned"] or op["recovering"]:
                raise Rejected("stale_operation")
            if (
                phase == "preflight"
                and not op["cancelled"]
                and op["preflight_id"] is None
            ):
                conn.execute(
                    "UPDATE operations SET preflight_id=? WHERE user_id=?",
                    (request.request_id, op["user_id"]),
                )
            elif (
                phase == "replacement"
                and op["kind"] == "new_session"
                and op["dispatched"]
                and not op["cancelled"]
                and op["replacement_id"] is None
            ):
                conn.execute(
                    "UPDATE operations SET replacement_id=? WHERE user_id=?",
                    (request.request_id, op["user_id"]),
                )
            elif (
                phase == "terminal"
                and op["preflight"]
                and op["terminal_id"] is None
                and (
                    op["kind"] == "prompt"
                    or not op["dispatched"]
                    or op["replacement"] is not None
                    or op["cancelled"]
                )
            ):
                conn.execute(
                    "UPDATE operations SET terminal_id=? WHERE user_id=?",
                    (request.request_id, op["user_id"]),
                )
            else:
                raise Rejected("stale_operation")
        return request

    @staticmethod
    def _correlate(
        op: Row,
        request: NativeRequest,
        phase: Literal["preflight", "dispatch", "replacement", "terminal"],
    ) -> None:
        _same_child(op, request.child)
        if (
            request.phase != phase
            or request.request_id != op[phase + "_id"]
            or not request.request_id
        ):
            raise Rejected("stale_operation")

    def _locator(self, owner: Row, session: Row, native: NativeSession) -> str:
        name = native_basename(
            self._path(owner, session), native.file_path, native.pi_id
        )
        if native.cwd != str(self.cwd):
            raise UnusableTranscript("reported working directory does not match")
        return name

    def record_preflight(self, observation: NativeObservation) -> None:
        """Consume the readiness observation and retain the child's exact locator."""
        request, native = observation.request, observation.session
        key = request.child.operation
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            _live_child(op, request.child)
            self._correlate(op, request, "preflight")
            if op["preflight"]:
                raise Rejected("stale_operation")
            owner = _operation_owner(conn, op)
            session = self._launch_session(_view(conn, key.user_id), op)
            name = self._locator(owner, session, native)
            with self._storage(owner, session) as folder:
                self._verify_launch_stamps(folder, owner, session, op)
                if session["file_dev"] is not None:
                    if name != session["filename"] or native.pi_id != session["pi_id"]:
                        raise UnusableTranscript(
                            "Pi reported a different owned session"
                        )
                    try:
                        actual = identity(entry_stat(folder, name))
                    except OSError:
                        raise UnusableTranscript(
                            "owned transcript is unavailable"
                        ) from None
                    if actual != _id(session, "file"):
                        raise UnusableTranscript("transcript identity changed")
                else:
                    if session["touched"]:
                        raise UnusableTranscript("cannot rebind an unresolved session")
                    if session["filename"] is not None:
                        require_absent(folder, self._stored_name(owner, session))
                    require_absent(folder, name)
                    if op["kind"] == "prompt" or session["slot"] == "candidate":
                        conn.execute(
                            "UPDATE sessions SET pi_id=?, filename=? "
                            "WHERE user_id=? AND generation=?",
                            (native.pi_id, name, key.user_id, session["generation"]),
                        )
            conn.execute(
                """UPDATE operations SET preflight=1, preflight_pi_id=?,
                   preflight_filename=? WHERE user_id=?""",
                (native.pi_id, name, key.user_id),
            )

    def mark_dispatch(self, child: ChildInstance) -> NativeRequest:
        """Commit dispatch uncertainty and its native request ID before writing."""
        key = child.operation
        request = NativeRequest(child, str(uuid4()), "dispatch")
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            _live_child(op, child)
            if not op["preflight"] or op["dispatched"] or op["terminal_id"] is not None:
                raise Rejected("stale_operation")
            if op["kind"] == "new_session" and (
                op["abandoned"] or op["fence_gen"] is None
            ):
                raise Rejected("stale_operation")
            owner, prior = _operation_owner(conn, op), _owned(conn, key.user_id)
            if prior is None:
                raise Rejected("stale_operation")
            with self._storage(owner, prior) as fd:
                self._verify_launch_stamps(fd, owner, prior, op)
                if prior["file_dev"] is None:
                    require_absent(fd, op["preflight_filename"])
            conn.execute(
                "UPDATE operations SET dispatched=1, dispatch_id=? WHERE user_id=?",
                (request.request_id, key.user_id),
            )
            if op["kind"] == "prompt":
                conn.execute(
                    """UPDATE sessions SET touched=1
                       WHERE user_id=? AND slot='owned' AND generation=?""",
                    (key.user_id, op["fence_gen"]),
                )
        return request

    def record_replacement(
        self, dispatch: NativeRequest, observation: NativeObservation, *, vetoed: bool
    ) -> None:
        """Consume the native replacement result and corroborating locator."""
        request, native = observation.request, observation.session
        key = request.child.operation
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            _live_child(op, request.child)
            self._correlate(op, dispatch, "dispatch")
            self._correlate(op, request, "replacement")
            if op["kind"] != "new_session" or op["replacement"] is not None:
                raise Rejected("stale_operation")
            owner, candidate = _operation_owner(conn, op), _candidate(conn, key.user_id)
            name = self._locator(owner, candidate, native)
            same = (
                name == op["preflight_filename"]
                and native.pi_id == op["preflight_pi_id"]
            )
            if vetoed:
                if not same:
                    raise UnusableTranscript("veto contradicted the preflight session")
            else:
                if (
                    native.pi_id == op["preflight_pi_id"]
                    or name == op["preflight_filename"]
                ):
                    raise UnusableTranscript("replacement reused the preflight locator")
                with self._storage(owner, candidate) as folder:
                    require_absent(folder, name)
                    conn.execute(
                        """UPDATE sessions SET pi_id=?, filename=?
                           WHERE user_id=? AND slot='candidate'""",
                        (native.pi_id, name, key.user_id),
                    )
            conn.execute(
                "UPDATE operations SET replacement=? WHERE user_id=?",
                ("vetoed" if vetoed else "replaced", key.user_id),
            )

    def cancel(self, key: OperationKey) -> None:
        with self._db.transaction(write=True) as conn:
            op = _active(conn, key)
            if op["reported"] or op["recovering"]:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET cancelled=1 WHERE user_id=?", (key.user_id,)
            )

    def confirm_cleanup(self, child: ChildInstance, receipt: object) -> None:
        """Record a dedicated supervisor attestation, never a launch claim alone."""
        if (
            not isinstance(child, ChildInstance)
            or self._supervisor is None
            or not self._supervisor.containment_clean(child, receipt)
        ):
            raise Rejected("recovery_required")
        with self._db.transaction(write=True) as conn:
            op = _active(conn, child.operation)
            _same_child(op, child)
            if op["cleaned"]:
                raise Rejected("stale_operation")
            conn.execute(
                "UPDATE operations SET cleaned=1 WHERE user_id=?", (op["user_id"],)
            )
            scope = _recorded_scope(conn, child)
            if scope is not None:
                if scope.cleaned:
                    raise Rejected("stale_operation")
                conn.execute(
                    "UPDATE containment SET cleaned=1 WHERE scope_id=?",
                    (child.containment_id,),
                )

    @staticmethod
    def _pending_cleanup(conn: sqlite3.Connection, op: Row) -> Terminal:
        user = op["user_id"]
        _set_recovery(conn, user, "cleanup_unverified")
        conn.execute(
            "UPDATE operations SET recovering=1, reported=1 WHERE user_id=?", (user,)
        )
        return _terminal(conn, op, "uncertain", "cleanup_unverified", op["fence_gen"])

    @staticmethod
    def _uncertain(
        conn: sqlite3.Connection,
        op: Row,
        reason: OutcomeReason | None,
        recovery: RecoveryReason = "interrupted_reconciling",
    ) -> Terminal:
        _set_recovery(conn, op["user_id"], recovery)
        conn.execute(
            "UPDATE operations SET recovering=1, reported=1 WHERE user_id=?",
            (op["user_id"],),
        )
        return _terminal(conn, op, "uncertain", reason, op["fence_gen"])

    @staticmethod
    def _terminal_transition(
        op: Row, outcome: Outcome, reason: OutcomeReason | None
    ) -> None:
        if (op["cancelled"] and outcome not in ("cancelled", "uncertain")) or (
            outcome == "cancelled" and not op["cancelled"]
        ):
            raise Rejected("stale_operation")
        if outcome == "succeeded" and (
            not op["preflight"]
            or op["kind"] == "prompt"
            and not op["dispatched"]
            or op["kind"] == "new_session"
            and op["dispatched"]
            and op["replacement"] != "replaced"
        ):
            raise Rejected("stale_operation")
        if reason == "session_vetoed" and op["replacement"] != "vetoed":
            raise Rejected("stale_operation")
        if (
            op["replacement"] == "vetoed"
            and outcome == "failed"
            and reason != "session_vetoed"
        ):
            raise Rejected("stale_operation")
        if reason == "startup_failed" and op["preflight"]:
            raise Rejected("stale_operation")
        if (
            reason in ("process_exit", "output_limit", "native_failure")
            and not op["started"]
        ):
            raise Rejected("stale_operation")

    def _matching_terminal(
        self,
        op: Row,
        owner: Row,
        session: Row | None,
        observation: NativeObservation | None,
        replacing: bool,
    ) -> bool:
        if observation is None or session is None:
            return False
        native = observation.session
        try:
            name = self._locator(owner, session, native)
        except UnusableTranscript:
            return False
        if replacing:
            return bool(
                native.pi_id == session["pi_id"] and name == session["filename"]
            )
        return bool(
            native.pi_id == op["preflight_pi_id"] and name == op["preflight_filename"]
        )

    def _unaffected(self, child: ChildInstance | None, receipt: object) -> bool:
        return bool(
            child is not None
            and self._supervisor is not None
            and self._supervisor.session_unaffected(child, receipt)
        )

    def finish(
        self,
        key: OperationKey,
        outcome: Outcome,
        reason: OutcomeReason | None,
        *,
        native: NativeObservation | None = None,
        unaffected: object = None,
    ) -> Terminal:
        """Publish terminal metadata and any association change atomically."""
        if not valid_outcome_reason(outcome, reason):
            raise RegistryError("invalid operation outcome")
        with self._db.transaction() as conn:
            op = _active(conn, key)
            if op["recovering"]:
                raise Rejected("recovery_required")
            view, owner = _view(conn, key.user_id), _operation_owner(conn, op)
        child = _instance(op)
        if child is not None and not op["cleaned"]:
            if outcome != "uncertain" or reason != "cleanup_unverified":
                raise Rejected("recovery_required")
            with self._db.transaction(write=True) as conn:
                _recheck(conn, view)
                return self._pending_cleanup(conn, op)
        if reason == "cleanup_unverified":
            raise Rejected("stale_operation")
        self._terminal_transition(op, outcome, reason)
        if native is not None:
            self._correlate(op, native.request, "terminal")
        if outcome == "uncertain":
            with self._db.transaction(write=True) as conn:
                _recheck(conn, view)
                return self._uncertain(conn, op, reason)

        replacing = op["kind"] == "new_session" and outcome == "succeeded"
        prior_unchanged = unaffected is not None and self._unaffected(child, unaffected)
        if unaffected is not None and not prior_unchanged:
            raise Rejected("recovery_required")
        terminal_match = self._matching_terminal(
            op, owner, view.candidate if replacing else view.prior, native, replacing
        )
        if (
            replacing or op["dispatched"] and not prior_unchanged
        ) and not terminal_match:
            with self._db.transaction(write=True) as conn:
                _recheck(conn, view)
                failure: OutcomeReason = (
                    "completion_unverified"
                    if op["kind"] == "prompt"
                    else "replacement_unverified"
                )
                return self._uncertain(conn, op, failure)

        promote = op["kind"] == "prompt" and op["dispatched"] and not prior_unchanged
        healthy_replacement = (
            replacing and view.prior is not None and not op["abandoned"]
        )
        exclude = (
            self._stored_name(owner, view.candidate)
            if healthy_replacement and view.candidate is not None
            else None
        )
        prior_proof, problem = self._prepare(
            owner,
            view.prior,
            skip=bool(op["abandoned"]),
            promote=promote,
            inventory=bool(op["kind"] == "new_session" and not op["abandoned"]),
            inventory_exclude=exclude,
        )
        candidate_proof = None
        if problem is None and replacing:
            if view.candidate is None or view.candidate["filename"] is None:
                raise RegistryError("replacement lacks an observed candidate")
            candidate_proof, problem = self._prepare(
                owner, view.candidate, promote=True
            )
        expect_baseline = (
            child is not None
            and not op["abandoned"]
            and (
                prior_unchanged
                or not op["dispatched"]
                and not replacing
                or reason == "session_vetoed"
                or healthy_replacement
            )
        )
        baseline_proof = prior_proof
        if expect_baseline and view.prior is None:
            baseline_proof, baseline_problem = self._prepare(owner, view.candidate)
            if baseline_problem is not None:
                problem = baseline_problem
        with self._db.transaction(write=True) as conn:
            _recheck(conn, view)
            self._verify_prepared(owner, view.prior, prior_proof)
            self._verify_prepared(owner, view.candidate, candidate_proof)
            if expect_baseline and view.prior is None:
                self._verify_prepared(owner, view.candidate, baseline_proof)
            if expect_baseline and (
                baseline_proof is None or baseline_proof.baseline() != op["baseline"]
            ):
                return self._uncertain(
                    conn,
                    op,
                    "session_inconsistent",
                    "ownership_unverified"
                    if problem == "ownership_unverified"
                    else "interrupted_reconciling",
                )
            if replacing and problem is not None:
                return self._uncertain(
                    conn,
                    op,
                    "replacement_unverified",
                    "ownership_unverified"
                    if problem == "ownership_unverified"
                    else "interrupted_reconciling",
                )
            if promote and (prior_proof is None or prior_proof.file is None):
                outcome, reason = "uncertain", "session_inconsistent"
                if problem is None:
                    problem = "transcript_unusable"
            if problem is not None:
                outcome, reason = "uncertain", "session_inconsistent"
            generation = op["fence_gen"]
            if replacing and candidate_proof is not None and view.candidate is not None:
                generation = view.candidate["generation"]
                self._attach_file(conn, view.user, generation, candidate_proof)
                conn.execute(
                    """DELETE FROM sessions
                       WHERE user_id=? AND slot='owned' AND generation IS ?""",
                    (view.user, op["fence_gen"]),
                )
                conn.execute(
                    """UPDATE sessions SET slot='owned'
                       WHERE user_id=? AND slot='candidate'""",
                    (view.user,),
                )
            elif promote and prior_proof is not None and prior_proof.file is not None:
                self._attach_file(conn, view.user, generation, prior_proof)
            if prior_unchanged and not replacing:
                self._mark_unused(conn, op)
            if op["abandoned"] and not replacing and problem is None:
                problem = "transcript_unusable"
            terminal = _terminal(conn, op, outcome, reason, generation)
            _retire(conn, op, problem)
            return terminal

    @staticmethod
    def _attach_file(
        conn: sqlite3.Connection,
        user: int,
        generation: str | None,
        proof: _Inspection,
    ) -> None:
        if proof.file is not None:
            conn.execute(
                """UPDATE sessions SET file_dev=?, file_ino=?
                   WHERE user_id=? AND generation=?""",
                (*proof.file.identity, user, generation),
            )

    @staticmethod
    def _mark_unused(conn: sqlite3.Connection, op: Row) -> None:
        conn.execute(
            """UPDATE sessions SET touched=0 WHERE user_id=?
               AND generation=? AND file_dev IS NULL""",
            (op["user_id"], op["fence_gen"]),
        )

    def begin_restart(self, ownership: object) -> None:
        """Mark prior operations only under verified exclusive service ownership."""
        if self._supervisor is None or not self._supervisor.owns_adapter(ownership):
            raise Rejected("recovery_required")
        with self._db.transaction(write=True) as conn:
            conn.execute("UPDATE operations SET recovering=1")
            conn.execute(
                """UPDATE owners SET recovery = (
                       SELECT CASE WHEN instance_id IS NOT NULL AND cleaned=0
                           THEN 'cleanup_unverified' ELSE 'interrupted_reconciling' END
                       FROM operations WHERE operations.user_id=owners.user_id
                   ) WHERE user_id IN (SELECT user_id FROM operations)"""
            )

    def reconcile(self, key: OperationKey, unaffected: object = None) -> Terminal:
        """Reconcile a prior operation. Never resume native work."""
        with self._db.transaction() as conn:
            op = _active(conn, key)
            if not op["recovering"]:
                raise Rejected("stale_operation")
            view, owner = _view(conn, key.user_id), _operation_owner(conn, op)
        child = _instance(op)
        if child is not None and not op["cleaned"]:
            with self._db.transaction(write=True) as conn:
                _recheck(conn, view)
                return self._pending_cleanup(conn, op)
        # Scans run only after independent containment cleanup. A retained,
        # damaged prior transcript is never opened on the abandonment path.
        target = self._launch_session(view, op) if child is not None else view.prior
        proof, problem = self._prepare(
            owner,
            target,
            skip=child is None and bool(op["abandoned"]),
            inventory=op["kind"] == "new_session" and target is view.prior,
        )
        old_proof = None
        if child is not None and op["abandoned"]:
            old_proof, old_problem = self._prepare(owner, view.prior, skip=True)
            if old_problem is not None:
                problem = old_problem
        dispatch_reconciled = not op["dispatched"] or self._unaffected(
            child, unaffected
        )
        with self._db.transaction(write=True) as conn:
            _recheck(conn, view)
            self._verify_prepared(owner, target, proof)
            self._verify_prepared(owner, view.prior, old_proof)
            if child is not None and (
                proof is None
                or proof.baseline() != op["baseline"]
                or not dispatch_reconciled
                or problem is not None
            ):
                return self._uncertain(
                    conn,
                    op,
                    "adapter_restart",
                    "ownership_unverified"
                    if problem == "ownership_unverified"
                    else "interrupted_reconciling",
                )
            if op["kind"] == "prompt" and op["dispatched"]:
                self._mark_unused(conn, op)
            if op["abandoned"] and problem is None:
                problem = "transcript_unusable"
            outcome: Outcome = "interrupted" if problem is None else "uncertain"
            terminal = _terminal(conn, op, outcome, "adapter_restart", op["fence_gen"])
            _retire(conn, op, problem)
            return terminal

    def recovery_operations(self) -> tuple[Operation, ...]:
        """List durable recovery work, including possible launches without a PID."""
        with self._db.transaction() as conn:
            return tuple(
                _operation(row)
                for row in conn.execute(
                    "SELECT * FROM operations WHERE recovering=1 ORDER BY user_id"
                )
            )

    def check_association(self, user_id: int) -> RecoveryReason | None:
        """Inspect one idle association without opening a damaged transcript."""
        with self._db.transaction() as conn:
            view = _view(conn, _number(user_id))
        if view.owner is None:
            return None
        if view.op is not None:
            raise Rejected("busy")
        previous = cast(RecoveryReason | None, view.owner["recovery"])
        if previous in ("cleanup_unverified", "interrupted_reconciling"):
            return previous
        proof, problem = self._prepare(
            view.owner, view.prior, skip=previous == "transcript_unusable"
        )
        with self._db.transaction(write=True) as conn:
            _recheck(conn, view)
            self._verify_prepared(view.owner, view.prior, proof)
            if problem is not None or previous == "ownership_unverified":
                _set_recovery(conn, user_id, problem)
                return problem
            return previous
