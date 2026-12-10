"""Versioned SQLite storage with a private filesystem boundary."""

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Self

from pitgw.sessions.files import (
    absolute_path,
    directory,
    entry_stat,
    identity,
)
from pitgw.sessions.models import Identity, RegistryBusy, RegistryError, UnsafeStorage

SCHEMA_VERSION = 3
_APPLICATION_ID = 0x50495447
_BUSY_SECONDS = 0.25
_VERSION_2 = (
    """CREATE TABLE owners (
        user_id INTEGER PRIMARY KEY CHECK(user_id BETWEEN 1 AND 9007199254740991),
        storage_id TEXT NOT NULL UNIQUE,
        storage_dev TEXT NOT NULL,
        storage_ino TEXT NOT NULL,
        recovery TEXT CHECK(recovery IN ('cleanup_unverified', 'ownership_unverified',
                        'interrupted_reconciling', 'transcript_unusable'))
    )""",
    """CREATE TABLE sessions (
        user_id INTEGER NOT NULL REFERENCES owners(user_id),
        slot TEXT NOT NULL CHECK(slot IN ('owned', 'candidate')),
        session_id TEXT NOT NULL UNIQUE,
        generation TEXT NOT NULL UNIQUE,
        dir_id TEXT NOT NULL,
        dir_dev TEXT NOT NULL,
        dir_ino TEXT NOT NULL,
        cwd TEXT NOT NULL,
        cwd_dev TEXT NOT NULL,
        cwd_ino TEXT NOT NULL,
        pi_id TEXT UNIQUE,
        filename TEXT,
        file_dev TEXT,
        file_ino TEXT,
        namespace TEXT,
        touched INTEGER NOT NULL DEFAULT 0 CHECK(touched IN (0, 1)),
        PRIMARY KEY(user_id, slot),
        UNIQUE(user_id, dir_id, filename),
        UNIQUE(file_dev, file_ino),
        CHECK((pi_id IS NULL) = (filename IS NULL)),
        CHECK((file_dev IS NULL) = (file_ino IS NULL)),
        CHECK(file_dev IS NULL OR pi_id IS NOT NULL),
        CHECK(touched = 0 OR pi_id IS NOT NULL)
    )""",
    """CREATE TABLE operations (
        user_id INTEGER PRIMARY KEY REFERENCES owners(user_id),
        op_id TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK(kind IN ('prompt', 'new_session')),
        admission_gen TEXT,
        fence_gen TEXT,
        origin_connection TEXT NOT NULL,
        origin_id INTEGER NOT NULL CHECK(origin_id BETWEEN 1 AND 9007199254740991),
        child_id TEXT UNIQUE,
        instance_id TEXT UNIQUE,
        instance_session_gen TEXT,
        baseline TEXT,
        launch_stamps TEXT,
        started INTEGER NOT NULL DEFAULT 0 CHECK(started IN (0, 1)),
        preflight_id TEXT,
        preflight_pi_id TEXT,
        preflight_filename TEXT,
        dispatch_id TEXT,
        replacement_id TEXT,
        terminal_id TEXT,
        replacement TEXT CHECK(replacement IN ('vetoed', 'replaced')),
        preflight INTEGER NOT NULL DEFAULT 0 CHECK(preflight IN (0, 1)),
        dispatched INTEGER NOT NULL DEFAULT 0 CHECK(dispatched IN (0, 1)),
        cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0, 1)),
        recovering INTEGER NOT NULL DEFAULT 0 CHECK(recovering IN (0, 1)),
        cleaned INTEGER NOT NULL DEFAULT 0 CHECK(cleaned IN (0, 1)),
        abandoned INTEGER NOT NULL CHECK(abandoned IN (0, 1)),
        reported INTEGER NOT NULL DEFAULT 0 CHECK(reported IN (0, 1)),
        CHECK((instance_id IS NULL) = (baseline IS NULL)),
        CHECK((instance_id IS NULL) = (instance_session_gen IS NULL)),
        CHECK((instance_id IS NULL) = (launch_stamps IS NULL)),
        CHECK(instance_id IS NULL OR child_id IS NOT NULL),
        CHECK(instance_id IS NOT NULL OR (started = 0 AND cleaned = 0)),
        CHECK(preflight_id IS NULL OR started = 1),
        CHECK(preflight = 0 OR (preflight_id IS NOT NULL
            AND preflight_pi_id IS NOT NULL AND preflight_filename IS NOT NULL)),
        CHECK(dispatched = 0 OR (preflight = 1 AND dispatch_id IS NOT NULL)),
        CHECK(replacement_id IS NULL OR (kind = 'new_session' AND dispatched = 1)),
        CHECK(replacement IS NULL OR replacement_id IS NOT NULL),
        CHECK(abandoned = 0 OR kind = 'new_session'),
        CHECK(reported = 0 OR recovering = 1)
    )""",
    """CREATE TABLE terminal (
        user_id INTEGER PRIMARY KEY REFERENCES owners(user_id),
        op_id TEXT NOT NULL UNIQUE,
        admission_gen TEXT,
        origin_connection TEXT NOT NULL,
        origin_id INTEGER NOT NULL CHECK(origin_id BETWEEN 1 AND 9007199254740991),
        outcome TEXT NOT NULL CHECK(outcome IN
                      ('succeeded', 'failed', 'cancelled', 'interrupted', 'uncertain')),
        reason TEXT,
        result_generation TEXT,
        CHECK(
            (outcome = 'succeeded' AND reason IS NULL) OR
            (reason IS NOT NULL AND (
                (outcome = 'failed' AND reason IN
                    ('startup_failed', 'preflight_rejected', 'native_failure',
                     'session_vetoed', 'output_limit')) OR
                (outcome = 'cancelled' AND reason = 'cancel_requested') OR
                (outcome = 'interrupted' AND reason IN
                    ('process_exit', 'deadline_exceeded', 'adapter_restart')) OR
                (outcome = 'uncertain' AND reason IN
                    ('protocol_violation', 'completion_unverified',
                     'cancellation_unverified', 'cleanup_unverified',
                     'session_inconsistent', 'replacement_unverified',
                     'adapter_restart'))
            ))
        )
    )""",
)
_SCOPE_SCHEMA = """CREATE TABLE containment (
    scope_id TEXT PRIMARY KEY NOT NULL,
    user_id INTEGER NOT NULL REFERENCES owners(user_id),
    op_id TEXT NOT NULL,
    admission_gen TEXT,
    session_gen TEXT NOT NULL,
    instance_id TEXT NOT NULL UNIQUE,
    anchor TEXT NOT NULL,
    leaf_dev TEXT,
    leaf_ino TEXT,
    cleaned INTEGER NOT NULL DEFAULT 0 CHECK(cleaned IN (0, 1)),
    CHECK((leaf_dev IS NULL) = (leaf_ino IS NULL))
)"""
_SCHEMA = (*_VERSION_2, _SCOPE_SCHEMA)


def _safe_file(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and stat.S_IMODE(info.st_mode) == 0o600
    )


def _auxiliary(parent: int, name: str, *, creating: bool = False) -> None:
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            info = entry_stat(parent, name + suffix)
        except FileNotFoundError:
            continue
        if creating or suffix != "-journal" or not _safe_file(info):
            raise UnsafeStorage("unexpected or unsafe SQLite auxiliary file")


def _sql_error(error: sqlite3.Error) -> RegistryError:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return RegistryBusy("session database is busy")
    return RegistryError("session database operation failed")


class Database:
    """Open independent transactions against a pinned registry identity."""

    def __init__(self, path: str, may_initialize: Callable[[], bool]) -> None:
        self.path = absolute_path(path)
        self._closed = False
        try:
            with directory(self.path.parent, private=True) as parent:
                self._parent_id = identity(os.fstat(parent))
                created, self._identity = self._open(parent, may_initialize)
                legacy = False
                if not created:
                    with self.transaction(_initialize=True) as conn:
                        legacy = conn.execute("PRAGMA user_version").fetchone()[0] == 2
                # The schema check and any upgrade share a write fence.
                with self.transaction(
                    write=created or legacy, _initialize=True
                ) as conn:
                    self._schema(conn, created)
                if created:
                    os.fsync(parent)
        except OSError:
            self.close()
            raise UnsafeStorage(
                "cannot initialize protected session database"
            ) from None
        except BaseException:
            self.close()
            raise

    def _open(
        self, parent: int, may_initialize: Callable[[], bool]
    ) -> tuple[bool, Identity]:
        name = self.path.name
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            previous = entry_stat(parent, name)
        except FileNotFoundError:
            _auxiliary(parent, name, creating=True)
            if not may_initialize():
                raise RegistryError("database is missing while session evidence exists")
            try:
                fresh = os.open(
                    name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent
                )
            except FileExistsError:
                raise RegistryBusy(
                    "session database initialization is in progress"
                ) from None
            try:
                os.fchmod(fresh, 0o600)
                return True, identity(os.fstat(fresh))
            finally:
                os.close(fresh)
        if not _safe_file(previous):
            raise UnsafeStorage("unsafe session database type or permissions")
        return False, identity(previous)

    def _verify(self, parent: int) -> None:
        if identity(os.fstat(parent)) != self._parent_id:
            raise UnsafeStorage("database directory identity changed")
        info = entry_stat(parent, self.path.name)
        if not _safe_file(info) or identity(info) != self._identity:
            raise UnsafeStorage(
                "session database identity, permissions or links changed"
            )
        _auxiliary(parent, self.path.name)

    @contextmanager
    def transaction(
        self, *, write: bool = False, _initialize: bool = False
    ) -> Iterator[sqlite3.Connection]:
        """Run one bounded transaction. Every write takes the lock before reading."""
        if self._closed:
            raise RegistryError("session registry is closed")
        try:
            with directory(self.path.parent, private=True) as parent:
                self._verify(parent)
                connection = sqlite3.connect(
                    self.path.as_uri() + "?mode=rw",
                    uri=True,
                    timeout=_BUSY_SECONDS,
                    isolation_level=None,
                )
                try:
                    self._verify(parent)
                    connection.row_factory = sqlite3.Row
                    connection.execute("PRAGMA foreign_keys=ON")
                    connection.execute("PRAGMA trusted_schema=OFF")
                    connection.execute("PRAGMA synchronous=EXTRA")
                    connection.execute("PRAGMA temp_store=MEMORY")
                    connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    if not _initialize:
                        self._verify_version(connection)
                    yield connection
                    self._verify(parent)
                    with directory(self.path.parent, private=True) as current:
                        if identity(os.fstat(current)) != self._parent_id:
                            raise UnsafeStorage("database ancestry changed")
                    connection.execute("COMMIT")
                finally:
                    connection.close()
        except sqlite3.Error as error:
            raise _sql_error(error) from None
        except OSError:
            raise UnsafeStorage("cannot verify protected session database") from None

    @staticmethod
    def _schema(conn: sqlite3.Connection, created: bool) -> None:
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise RegistryError("unsupported session database journal mode")
        if created:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute("PRAGMA application_id=1346982983")
            conn.execute("PRAGMA user_version=3")
            return
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        legacy = version == 2 and (
            conn.execute("PRAGMA application_id").fetchone()[0] == _APPLICATION_ID
        )
        if not legacy:
            Database._verify_version(conn)
        actual = {
            row[0]
            for row in conn.execute(
                "SELECT sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
            )
        }
        if actual != set(_VERSION_2 if legacy else _SCHEMA):
            raise RegistryError(
                "session database schema does not match the supported version"
            )
        if (
            conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
            or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
        ):
            raise RegistryError("session database failed its integrity check")
        if legacy:
            if conn.execute(
                "SELECT 1 FROM operations "
                "WHERE instance_id IS NOT NULL AND cleaned=0 LIMIT 1"
            ).fetchone():
                raise RegistryError(
                    "preserve the version 2 registry with unresolved launch for review"
                )
            conn.execute(_SCOPE_SCHEMA)
            conn.execute("PRAGMA user_version=3")

    @staticmethod
    def _verify_version(conn: sqlite3.Connection) -> None:
        if (
            conn.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
            or conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
        ):
            raise RegistryError(
                "unsupported or uninitialized session database schema; preserve "
                "the database and use a registry initialized for this version"
            )

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
