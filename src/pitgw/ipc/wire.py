"""Bounded asynchronous I/O using the shared JSON Lines codec."""

import asyncio
import socket

from pitgw.protocol.framing import ProtocolError, decode_frame


class Wire:
    """One reader and one serialized writer on a nonblocking connected socket."""

    def __init__(self, sock: socket.socket, timeout: float) -> None:
        self.sock = sock
        self.timeout = timeout
        self._buffer = bytearray()
        self._received_at = 0.0

    async def read(self, limit: int) -> dict[str, object] | None:
        """Receive a frame, or return None for clean EOF."""
        loop = asyncio.get_running_loop()
        scanned = 0
        while True:
            end = self._buffer.find(b"\n", scanned)
            if end != -1:
                if end > limit:
                    raise ProtocolError("frame byte limit exceeded")
                frame = bytes(self._buffer[: end + 1])
                del self._buffer[: end + 1]
                return decode_frame(frame, limit)
            if len(self._buffer) > limit:
                raise ProtocolError("frame byte limit exceeded")
            deadline = self._received_at + self.timeout if self._buffer else None
            if deadline is not None and loop.time() >= deadline:
                raise TimeoutError("partial IPC frame timed out")
            async with asyncio.timeout_at(deadline):
                data = await loop.sock_recv(
                    self.sock, min(8192, limit + 1 - len(self._buffer))
                )
            if deadline is not None and loop.time() >= deadline:
                raise TimeoutError("partial IPC frame timed out")
            if not data:
                if self._buffer:
                    raise ProtocolError("incomplete frame at EOF")
                return None
            if not self._buffer or b"\n" in data:
                # Any suffix after a delimiter starts in this receive.
                self._received_at = loop.time()
            scanned = len(self._buffer)
            self._buffer.extend(data)

    async def send(self, frame: bytes) -> None:
        """Send a complete encoded frame within the write budget."""
        async with asyncio.timeout(self.timeout):
            await asyncio.get_running_loop().sock_sendall(self.sock, frame)

    def close(self) -> None:
        """Close the connected socket."""
        self.sock.close()
