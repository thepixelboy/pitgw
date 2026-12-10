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

SCHEMA_VERSION = 4
_APPLICATION_ID = 0x50495447
_BUSY_SECONDS = 0.25
_SCHEMA = (
    """CREATE TABLE conversations (
        user_id INTEGER PRIMARY KEY,
        generation TEXT NOT NULL UNIQUE,
        dir_dev TEXT NOT NULL,
        dir_ino TEXT NOT NULL,
        filename TEXT,
        native_id TEXT,
        file_dev TEXT,
        file_ino TEXT,
        interrupted INTEGER NOT NULL DEFAULT 0 CHECK(interrupted IN (0, 1)),
        CHECK((filename IS NULL) = (native_id IS NULL)),
        CHECK((filename IS NULL) = (file_dev IS NULL)),
        CHECK((filename IS NULL) = (file_ino IS NULL))
    )""",
    """CREATE TABLE telegram_updates (
        update_id INTEGER PRIMARY KEY,
        seen INTEGER NOT NULL
    )""",
)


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
                with self.transaction(write=created, _initialize=created) as conn:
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
            conn.execute("PRAGMA user_version=4")
            return
        actual = {
            row[0]
            for row in conn.execute(
                "SELECT sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"
            )
        }
        if actual != set(_SCHEMA):
            raise RegistryError(
                "session database schema does not match the supported version"
            )
        if (
            conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok"
            or conn.execute("PRAGMA foreign_key_check").fetchone() is not None
        ):
            raise RegistryError("session database failed its integrity check")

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
