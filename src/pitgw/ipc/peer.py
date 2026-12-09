"""Linux kernel credentials for connected Unix stream sockets."""

import socket
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass

_UCRED = struct.Struct("=iII")


class PeerError(ValueError):
    """The socket cannot provide an authenticated local identity."""


@dataclass(frozen=True)
class Peer:
    """Kernel-reported identity at connect time, separate from IPC user_id."""

    pid: int
    uid: int
    gid: int


type PeerReader = Callable[[socket.socket], Peer]


def require_linux_peer_credentials() -> int:
    """Reject platforms without Linux SO_PEERCRED."""
    option = getattr(socket, "SO_PEERCRED", None)
    if sys.platform != "linux" or not isinstance(option, int):
        raise PeerError("Linux SO_PEERCRED is required")
    return option


def linux_peer(sock: socket.socket) -> Peer:
    """Read and validate the native Linux struct ucred."""
    option = require_linux_peer_credentials()
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, option, _UCRED.size)
    except OSError:
        raise PeerError("peer credentials are unavailable") from None
    if not isinstance(raw, bytes) or len(raw) != _UCRED.size:
        raise PeerError("malformed peer credentials")
    pid, uid, gid = _UCRED.unpack(raw)
    if pid <= 0 or uid == 0xFFFFFFFF or gid == 0xFFFFFFFF:
        raise PeerError("invalid peer credentials")
    return Peer(pid, uid, gid)
