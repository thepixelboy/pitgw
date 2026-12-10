"""Exact transcript associations. Pi remains the sole conversation store."""

import fcntl
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from pitgw.sessions.database import Database
from pitgw.sessions.files import (
    absolute_path,
    create_directory,
    directory,
    directory_empty,
    identity,
    native_basename,
    owned_directory,
    transcript,
)
from pitgw.sessions.models import Identity, UnsafeStorage, UnusableTranscript


@dataclass(frozen=True)
class Session:
    generation: str
    directory_id: Identity
    filename: str | None
    native_id: str | None
    file_id: Identity | None
    interrupted: bool


class Sessions:
    def __init__(self, path: str, root: str, cwd: str) -> None:
        self.root, self.cwd = absolute_path(root), absolute_path(cwd)
        if absolute_path(path).is_relative_to(self.root):
            raise UnsafeStorage("database must be outside transcript storage")
        with directory(self.root, private=True) as fd:
            self.root_id = identity(os.fstat(fd))
        with directory(self.cwd) as fd:
            self.cwd_id = identity(os.fstat(fd))
        self.db = Database(path, self._unused)

    def _unused(self) -> bool:
        with directory(self.root, private=True) as fd:
            return identity(os.fstat(fd)) == self.root_id and directory_empty(fd)

    def get(self, user: int) -> Session | None:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE user_id=?", (user,)
            ).fetchone()
        if row is None:
            return None
        generation = row["generation"]
        if str(UUID(generation, version=4)) != generation:
            raise UnsafeStorage("invalid stored session identifier")
        file_id = (
            None if row["file_dev"] is None else (row["file_dev"], row["file_ino"])
        )
        return Session(
            generation,
            (row["dir_dev"], row["dir_ino"]),
            row["filename"],
            row["native_id"],
            file_id,
            bool(row["interrupted"]),
        )

    def replace(self, user: int) -> Session:
        generation = str(uuid4())
        with directory(self.root, private=True) as root:
            if identity(os.fstat(root)) != self.root_id:
                raise UnsafeStorage("session root changed")
            previous = self.get(user)
            if previous is not None:
                with owned_directory(root, previous.generation, previous.directory_id):
                    pass
            stamp = create_directory(root, generation)
            os.fsync(root)
        with self.db.transaction(write=True) as conn:
            conn.execute(
                """INSERT INTO conversations (user_id,generation,dir_dev,dir_ino)
                   VALUES (?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET generation=excluded.generation,
                     dir_dev=excluded.dir_dev, dir_ino=excluded.dir_ino,
                     filename=NULL, native_id=NULL, file_dev=NULL, file_ino=NULL,
                     interrupted=0""",
                (user, generation, *stamp),
            )
        return Session(generation, stamp, None, None, None, False)

    def check_locator(self, session: Session, native_id: str, path: str) -> str:
        name = native_basename(self.root / session.generation, path, native_id)
        if session.filename is not None and (name, native_id) != (
            session.filename,
            session.native_id,
        ):
            raise UnusableTranscript("native session changed")
        return name

    def verify(
        self, session: Session, native_id: str | None = None, path: str | None = None
    ) -> tuple[str, Identity] | None:
        folder = self.root / session.generation
        with directory(self.root, private=True) as root, directory(self.cwd) as cwd:
            if (
                identity(os.fstat(root)) != self.root_id
                or identity(os.fstat(cwd)) != self.cwd_id
            ):
                raise UnsafeStorage("session root or working directory changed")
            with owned_directory(root, session.generation, session.directory_id) as fd:
                if native_id is None or path is None:
                    if session.filename is None:
                        if not directory_empty(fd):
                            raise UnusableTranscript("unexpected provisional history")
                        return None
                    path = str(folder / session.filename)
                    native_id = session.native_id
                if native_id is None:
                    raise UnusableTranscript("missing native session identity")
                name = self.check_locator(session, native_id, path)
                with transcript(
                    fd, name, native_id, self.cwd, session.file_id, durable=True
                ) as evidence:
                    return name, evidence

    def begin(self, user: int, session: Session) -> None:
        with self.db.transaction(write=True) as conn:
            if (
                conn.execute(
                    """UPDATE conversations SET interrupted=1
                   WHERE user_id=? AND generation=? AND interrupted=0""",
                    (user, session.generation),
                ).rowcount
                != 1
            ):
                raise UnsafeStorage("session admission changed")

    def mark_unusable(self, user: int, session: Session) -> None:
        with self.db.transaction(write=True) as conn:
            conn.execute(
                "UPDATE conversations SET interrupted=1"
                " WHERE user_id=? AND generation=?",
                (user, session.generation),
            )

    def clear_intent(self, user: int, session: Session) -> None:
        self.verify(session)
        with self.db.transaction(write=True) as conn:
            if (
                conn.execute(
                    "UPDATE conversations SET interrupted=0"
                    " WHERE user_id=? AND generation=?",
                    (user, session.generation),
                ).rowcount
                != 1
            ):
                raise UnsafeStorage("session association changed")

    def finish(self, user: int, session: Session, native_id: str, path: str) -> None:
        result = self.verify(session, native_id, path)
        if result is None:
            raise UnusableTranscript("no durable transcript")
        name, file_id = result
        with self.db.transaction(write=True) as conn:
            if (
                conn.execute(
                    """UPDATE conversations SET filename=?, native_id=?, file_dev=?,
                   file_ino=?, interrupted=0 WHERE user_id=? AND generation=?""",
                    (name, native_id, *file_id, user, session.generation),
                ).rowcount
                != 1
            ):
                raise UnsafeStorage("session association changed")


@contextmanager
def exclusive_registry(path: str) -> Iterator[None]:
    """Hold ownership across admission, external execution and shutdown."""
    target = absolute_path(path)
    with directory(target.parent, private=True) as parent:
        fd = os.open(
            target.name + ".lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
            dir_fd=parent,
        )
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise UnsafeStorage("unsafe service lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)
