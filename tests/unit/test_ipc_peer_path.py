"""Kernel identity decoding and owned Unix socket paths."""

import os
import socket
import stat
import struct
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from pitgw.ipc.peer import Peer, PeerError, linux_peer, require_linux_peer_credentials
from pitgw.ipc.socket_path import BoundSocket, SocketPathError


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"x" * 11,
        struct.pack("=iII", 0, 100, 100),
        struct.pack("=iII", 9, 0xFFFFFFFF, 1),
    ],
)
def test_invalid_linux_credentials(monkeypatch: pytest.MonkeyPatch, raw: bytes) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)

    class FakeSocket:
        def getsockopt(self, level: int, option: int, size: int) -> bytes:
            assert (level, option, size) == (socket.SOL_SOCKET, 17, 12)
            return raw

    with pytest.raises(PeerError):
        linux_peer(cast(socket.socket, FakeSocket()))


def test_platform_support_and_kernel_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(PeerError, match="required"):
        require_linux_peer_credentials()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delattr(socket, "SO_PEERCRED", raising=False)
    with pytest.raises(PeerError, match="required"):
        require_linux_peer_credentials()
    monkeypatch.setattr(socket, "SO_PEERCRED", 17, raising=False)

    class FakeSocket:
        def getsockopt(self, level: int, option: int, size: int) -> bytes:
            raise OSError("raw diagnostic")

    with pytest.raises(PeerError, match="unavailable") as error:
        linux_peer(cast(socket.socket, FakeSocket()))
    assert "raw diagnostic" not in str(error.value)


@pytest.mark.skipif(sys.platform != "linux", reason="requires actual Linux SO_PEERCRED")
def test_real_kernel_credentials() -> None:
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with a, b:
        assert linux_peer(a) == Peer(os.getpid(), os.geteuid(), os.getegid())


@pytest.fixture
def root() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        yield Path(name).resolve()


def test_listener_permissions_and_cleanup(root: Path) -> None:
    path = root / "rpc"
    listener = BoundSocket(str(path), 0o660, os.getegid(), 1)
    try:
        info = path.lstat()
        assert stat.S_ISSOCK(info.st_mode)
        assert stat.S_IMODE(info.st_mode) == 0o660
        assert info.st_gid == os.getegid()
    finally:
        listener.close()
    assert not path.exists()
    listener.close()


@pytest.mark.parametrize("kind", ["file", "symlink", "directory", "stale-socket"])
def test_existing_entries_are_never_removed(root: Path, kind: str) -> None:
    path = root / "rpc"
    if kind == "file":
        path.write_text("synthetic")
    elif kind == "symlink":
        path.symlink_to(root / "absent")
    elif kind == "directory":
        path.mkdir()
    else:
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(path))
    original = path.lstat()
    with pytest.raises(SocketPathError, match="occupied"):
        BoundSocket(str(path), 0o600, None, 1)
    assert path.lstat().st_ino == original.st_ino


@pytest.mark.parametrize("kind", ["symlink", "writable", "non-directory"])
def test_unsafe_parent_rejected(root: Path, kind: str) -> None:
    parent = root / "parent"
    if kind == "symlink":
        parent.symlink_to(root)
    elif kind == "writable":
        parent.mkdir()
        parent.chmod(0o777)
    else:
        parent.touch()
    with pytest.raises(OSError):
        BoundSocket(str(parent / "rpc"), 0o600, None, 1)


def test_cleanup_preserves_replacement_socket(root: Path) -> None:
    path = root / "rpc"
    original = BoundSocket(str(path), 0o600, None, 1)
    path.unlink()
    replacement = BoundSocket(str(path), 0o600, None, 1)
    try:
        original.close()
        assert path.exists()
    finally:
        replacement.close()


@pytest.mark.parametrize("scenario", ["no-identity", "metadata", "replacement"])
def test_failed_startup_closes_descriptors_and_only_unlinks_owned_entries(
    root: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    path = root / "rpc"
    original_entry: tuple[int, int] | None = None
    opened: list[int] = []

    def fail(listener: BoundSocket) -> None:
        nonlocal original_entry
        info = path.lstat()
        original_entry = (info.st_dev, info.st_ino)
        opened.extend((listener.sock.fileno(), listener._parent))
        if listener._entry is not None:
            opened.append(listener._entry)
        raise OSError("synthetic private diagnostic")

    with socket.socket(socket.AF_UNIX) as replacement:
        if scenario == "no-identity":
            monkeypatch.setattr(BoundSocket, "_capture_entry", fail)
        else:

            def failed_refresh(listener: BoundSocket, created: os.stat_result) -> None:
                if scenario == "replacement":
                    path.rename(root / "old")
                    replacement.bind(str(path))
                    replacement.listen(1)
                fail(listener)

            monkeypatch.setattr(BoundSocket, "_refresh", failed_refresh)

        pinned = hasattr(os, "O_PATH")
        expected = OSError if scenario == "metadata" and pinned else SocketPathError
        with pytest.raises(expected) as exc:
            BoundSocket(str(path), 0o600, None, 1)
        if expected is SocketPathError:
            assert "verify that no service owns" in str(exc.value)
            assert "synthetic private diagnostic" not in str(exc.value)
        for fd in opened:
            with pytest.raises(OSError):
                os.fstat(fd)
        if scenario == "metadata" and pinned:
            assert not path.exists()
        else:
            found = path.lstat()
            assert (found.st_dev, found.st_ino) == original_entry
        if scenario == "replacement":
            with socket.socket(socket.AF_UNIX) as probe:
                probe.connect(str(path))
                caller, _ = replacement.accept()
                caller.close()
