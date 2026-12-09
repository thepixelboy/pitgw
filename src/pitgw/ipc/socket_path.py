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


def _absolute_path(raw: str) -> Path:
    if not raw or "\0" in raw:
        raise SocketPathError("invalid socket path")
    path = Path(raw).absolute()
    if not path.name or ".." in path.parts:
        raise SocketPathError("invalid socket path")
    return path


def _open_parent(path: Path, uid: int) -> int:
    # On Linux the gateway needs traversal permission, including in directories
    # it cannot list. O_NOFOLLOW and O_DIRECTORY reject symlink components.
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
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


def check_gateway_socket_path(
    raw: str, uid: int, *, required: bool = False
) -> tuple[int, int, int, int, int] | None:
    """Verify protected ancestry and identify the expected adapter's socket."""
    path = _absolute_path(raw)
    parent = _open_parent(path, uid)
    try:
        try:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if required:
                raise
            return None
        if (
            not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != uid
            or info.st_mode & 0o007
        ):
            raise SocketPathError("socket is not a protected adapter-owned entry")
        return (*_identity(os.fstat(parent)), *_fingerprint(info))
    finally:
        os.close(parent)


class BoundSocket:
    """Own a nonblocking listener and its pathname for one server lifetime."""

    def __init__(self, path: str, mode: int, gid: int | None, backlog: int) -> None:
        self.path = _absolute_path(path)
        if not 0 <= mode <= 0o770 or mode & 0o007:
            raise SocketPathError("invalid socket mode")
        self._parent = _open_parent(self.path, os.geteuid())
        self._entry: int | None = None
        self._created: tuple[int, int, int] | None = None
        self._bound = False
        self.sock: socket.socket
        try:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except BaseException:
            os.close(self._parent)
            raise
        try:
            self._bind(mode, gid, backlog)
        except BaseException as error:
            try:
                removed = self._close()
            except OSError:
                removed = False
            if self._bound and not removed and isinstance(error, Exception):
                raise SocketPathError(
                    "socket startup failed; verify that no service owns the "
                    "configured socket entry before removing it"
                ) from None
            raise

    def _stat(self) -> os.stat_result:
        return os.stat(self.path.name, dir_fd=self._parent, follow_symlinks=False)

    def _verify_parent(self) -> None:
        current = _open_parent(self.path, os.geteuid())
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
        self._bound = True
        created = self._capture_entry()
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

    def _capture_entry(self) -> os.stat_result:
        # A Linux inode pin survives metadata changes and prevents reuse of
        # the inode number while cleanup compares names to it.
        if hasattr(os, "O_PATH"):
            self._entry = os.open(
                self.path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=self._parent
            )
        info = os.fstat(self._entry) if self._entry is not None else self._stat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
            raise SocketPathError("unexpected socket entry after bind")
        self._created = _fingerprint(info)
        return info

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
        self._close()

    def _close(self) -> bool:
        if self._parent < 0:
            return False
        try:
            self.sock.close()
            if self._created is not None:
                info = self._stat()
                same = (
                    _identity(info) == self._created[:2]
                    if self._entry is not None
                    else _fingerprint(info) == self._created
                )
                if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid() and same:
                    os.unlink(self.path.name, dir_fd=self._parent)
                    return True
        except FileNotFoundError:
            return self._created is not None
        finally:
            if self._entry is not None:
                os.close(self._entry)
                self._entry = None
            os.close(self._parent)
            self._parent = -1
        return False
