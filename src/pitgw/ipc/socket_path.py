"""Listen only in a protected directory and remove only the owned socket."""

import os
import socket
import stat
from pathlib import Path


class SocketPathError(OSError):
    """A safe listener cannot be installed at the configured path."""


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _fingerprint(info: os.stat_result) -> tuple[int, int, int]:
    return (*_identity(info), info.st_ctime_ns)


def _open_parent(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    uid = os.geteuid()
    fd = os.open("/", flags)
    try:
        components = path.parent.parts[1:]
        for index, name in enumerate(components):
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            writable = info.st_mode & 0o022
            sticky_root = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if info.st_uid not in (0, uid) or (
                writable and (index == len(components) - 1 or not sticky_root)
            ):
                raise SocketPathError("socket directory ancestry is not protected")
        parent = os.fstat(fd)
        if parent.st_uid != uid or parent.st_mode & 0o022:
            raise SocketPathError("socket parent must be private to the adapter owner")
    except BaseException:
        os.close(fd)
        raise
    return fd


class BoundSocket:
    """Own a nonblocking listener and its pathname for one server lifetime."""

    def __init__(self, path: str, mode: int, gid: int | None, backlog: int) -> None:
        self.path = Path(path).absolute()
        if not self.path.name or ".." in self.path.parts or not 0 <= mode <= 0o770:
            raise SocketPathError("invalid socket path or mode")
        if mode & 0o007:
            raise SocketPathError("invalid socket mode")
        self._parent = _open_parent(self.path)
        self._created: tuple[int, int, int] | None = None
        self.sock: socket.socket
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except BaseException:
            os.close(self._parent)
            raise
        try:
            self._bind(mode, gid, backlog)
        except BaseException:
            self.close()
            raise

    def _stat(self) -> os.stat_result:
        return os.stat(self.path.name, dir_fd=self._parent, follow_symlinks=False)

    def _verify_parent(self) -> None:
        current = _open_parent(self.path)
        try:
            if _identity(os.fstat(current)) != _identity(os.fstat(self._parent)):
                raise SocketPathError("socket parent changed during startup")
        finally:
            os.close(current)

    def _bind(self, mode: int, gid: int | None, backlog: int) -> None:
        self._verify_parent()
        try:
            self._stat()
        except FileNotFoundError:
            pass
        else:
            raise SocketPathError("socket path is already occupied")
        try:
            # bind is exclusive. Never remove an entry after a competing bind.
            self.sock.bind(str(self.path))
        except OSError:
            raise SocketPathError("cannot bind the configured Unix socket") from None
        created = self._stat()
        if not stat.S_ISSOCK(created.st_mode) or created.st_uid != os.geteuid():
            raise SocketPathError("unexpected socket entry after bind")
        self._created = _fingerprint(created)
        self._verify_parent()
        if gid is not None:
            self._verify_entry()
            os.chown(
                self.path.name, -1, gid, dir_fd=self._parent, follow_symlinks=False
            )
            self._refresh(created)
        # CPython cannot combine dir_fd and follow_symlinks on chmod on all targets.
        # The protected parent and the identity checks bracket this call.
        self._verify_entry()
        os.chmod(self.path.name, mode, dir_fd=self._parent)
        verified = self._refresh(created)
        if stat.S_IMODE(verified.st_mode) != mode or (
            gid is not None and verified.st_gid != gid
        ):
            raise SocketPathError("socket permissions could not be verified")
        self._verify_parent()
        self.sock.setblocking(False)
        self.sock.listen(backlog)

    def _verify_entry(self) -> None:
        if _fingerprint(self._stat()) != self._created:
            raise SocketPathError("socket entry changed during startup")

    def _refresh(self, created: os.stat_result) -> os.stat_result:
        info = self._stat()
        if (
            _identity(info) != _identity(created)
            or not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != created.st_uid
        ):
            raise SocketPathError("socket entry was replaced")
        self._created = _fingerprint(info)
        return info

    def close(self) -> None:
        """Close the listener and clean up its original entry through the parent fd."""
        if self._parent < 0:
            return
        self.sock.close()
        try:
            if self._created is not None:
                info = self._stat()
                if stat.S_ISSOCK(info.st_mode) and _fingerprint(info) == self._created:
                    os.unlink(self.path.name, dir_fd=self._parent)
        except FileNotFoundError:
            pass
        finally:
            os.close(self._parent)
            self._parent = -1
