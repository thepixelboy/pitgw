"""Authenticated adapter transport with a typed application boundary."""

import asyncio
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast
from uuid import uuid4

from pitgw.config.models import AdapterConfig
from pitgw.ipc.peer import (
    Peer,
    PeerError,
    PeerReader,
    linux_peer,
    require_linux_peer_credentials,
)
from pitgw.ipc.socket_path import BoundSocket
from pitgw.ipc.wire import Wire
from pitgw.protocol.correlation import OperationEvents, RequestSequence
from pitgw.protocol.framing import BOOTSTRAP_MAX_BYTES, ProtocolError, encode_frame
from pitgw.protocol.schema import (
    Admission,
    CancelResult,
    ErrorCode,
    Event,
    Request,
    RequestError,
    RequestRoute,
    ResponseError,
    StatusResult,
    ThinkingLevelsResult,
    negotiate,
    parse_event,
    parse_hello,
    parse_request,
    parse_request_route,
    parse_response,
)


@dataclass(frozen=True)
class ConnectionContext:
    """Authenticated peer context. The request separately asserts its user_id."""

    peer: Peer
    connection_id: str


type HandlerResult = (
    Admission | StatusResult | CancelResult | ThinkingLevelsResult | ResponseError
)
type Handler = Callable[
    [ConnectionContext, Request, Callable[[Event], None]], Awaitable[HandlerResult]
]


class PreAdmissionError(Exception):
    """A handler has established that it failed before committing any mutation."""


class ShutdownError(OSError):
    """Transport shutdown elapsed with unresolved tasks."""


async def unavailable(
    context: ConnectionContext, request: Request, emit: Callable[[Event], None]
) -> HandlerResult:
    """Fail closed while production adapter operations are unimplemented."""
    return {"code": "unavailable"}


class _Connection:
    def __init__(
        self, config: AdapterConfig, sock: socket.socket, peer: Peer, handler: Handler
    ) -> None:
        self.config = config
        self.context = ConnectionContext(peer, str(uuid4()))
        self.handler = handler
        self.wire = Wire(sock, config.limits.response_timeout_seconds)
        self.sequence = RequestSequence(self.context.connection_id)
        self.queue: asyncio.Queue[tuple[bytes, bool]] = asyncio.Queue()
        self.buffered = 0
        self.pending = 0
        self.inflight: set[asyncio.Task[None]] = set()
        self.operations: dict[str, OperationEvents] = {}
        self.admitting = 0
        self.closed = False
        self.started = False
        self.owner: asyncio.Task[None] | None = None

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if (
            self.started
            and self.owner is not None
            and self.owner is not asyncio.current_task()
        ):
            self.owner.cancel()

    def enqueue(self, value: object, *, completes_request: bool = False) -> None:
        if self.closed:
            raise ProtocolError("connection is closed")
        frame = encode_frame(value, self.config.limits.max_ipc_frame_bytes)
        if self.buffered + len(frame) > self.config.server.max_write_buffer_bytes:
            self.close()
            raise ProtocolError("connection write buffer exhausted")
        self.buffered += len(frame)
        self.queue.put_nowait((frame, completes_request))

    def error(
        self, route: RequestRoute, code: ErrorCode, *, completes_request: bool = False
    ) -> None:
        self.enqueue(
            {**route, "type": "response", "ok": False, "error": {"code": code}},
            completes_request=completes_request,
        )

    def emit(self, event: Event) -> None:
        """Queue a correlated event after its admission response is queued."""
        if self.closed:
            return
        try:
            event = parse_event(
                event, max_text_bytes=self.config.limits.max_response_text_bytes
            )
            tracker = self.operations.get(event["operation_id"])
            if tracker is None:
                raise ProtocolError("event has no admission")
            tracker.accept_event(event)
            self.enqueue(event)
        except ProtocolError:
            self.close()
            return
        if event["event"] == "operation_finished":
            del self.operations[event["operation_id"]]

    async def write(self) -> None:
        try:
            while True:
                frame, completes_request = await self.queue.get()
                await self.wire.send(frame)
                self.buffered -= len(frame)
                self.pending -= completes_request
        except (OSError, TimeoutError):
            self.close()

    async def handle(self, request: Request, route: RequestRoute) -> None:
        try:
            # Handlers are cancellable request work. Future committed operations
            # must be supervised independently of this task and this socket.
            async with asyncio.timeout(self.config.limits.response_timeout_seconds):
                result = await self.handler(self.context, request, self.emit)
        except TimeoutError:
            self.close()
            return
        except PreAdmissionError:
            self.error(route, "internal_error", completes_request=True)
            return
        except Exception:
            if request["method"] in ("status", "thinking_levels"):
                self.error(route, "internal_error", completes_request=True)
            else:
                self.close()
            return
        if "code" in result:
            record = {**route, "type": "response", "ok": False, "error": result}
        else:
            record = {**route, "type": "response", "ok": True, "result": result}
        reply = parse_response(
            record, request, max_text_bytes=self.config.limits.max_response_text_bytes
        )
        if reply["ok"] and request["method"] in ("prompt", "new_session"):
            admission = cast(Admission, reply["result"])
            op = admission["operation_id"]
            if op in self.operations:
                raise ProtocolError("duplicate operation admission")
            self.operations[op] = OperationEvents(request, admission)
        self.enqueue(reply, completes_request=True)

    async def dispatch(
        self, request: Request, route: RequestRoute, reserves: bool
    ) -> None:
        try:
            await self.handle(request, route)
        except Exception:
            # A malformed handler result may follow admission. Never report that
            # such an operation definitively failed before it was admitted.
            self.close()
        finally:
            self.admitting -= reserves

    async def read_requests(self) -> None:
        limit = self.config.limits.max_ipc_frame_bytes
        capacity = self.config.server.max_inflight_requests
        while (raw := await self.wire.read(limit)) is not None:
            await asyncio.sleep(0)
            route = parse_request_route(raw)
            self.sequence.accept(route)
            try:
                request = parse_request(raw, max_prompt_bytes=limit)
            except RequestError as error:
                self.error(route, error.code)
                continue
            if not self.config.security.rpc.allows(request["method"]):
                self.error(route, "forbidden")
                continue
            reserves = request["method"] in ("prompt", "new_session")
            if self.pending >= capacity or (
                reserves and self.admitting + len(self.operations) >= capacity
            ):
                self.error(route, "capacity")
                continue
            self.pending += 1
            self.admitting += reserves
            task = asyncio.create_task(self.dispatch(request, route, reserves))
            self.inflight.add(task)
            task.add_done_callback(self.inflight.discard)

    async def run(self) -> None:
        writer = None
        try:
            self.started = True
            if self.closed:
                return
            async with asyncio.timeout(self.config.server.handshake_timeout_seconds):
                hello = parse_hello(await self.wire.read(BOOTSTRAP_MAX_BYTES))
                reply = negotiate(
                    hello,
                    self.context.connection_id,
                    self.config.limits.max_ipc_frame_bytes,
                )
                await self.wire.send(encode_frame(reply, BOOTSTRAP_MAX_BYTES))
            if reply["type"] == "hello_ok":
                writer = asyncio.create_task(self.write())
                await self.read_requests()
        except (OSError, ProtocolError, TimeoutError):
            pass
        finally:
            self.closed = True
            tasks = tuple(self.inflight)
            for task in tasks:
                task.cancel()
            try:
                if writer is not None:
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
            finally:
                self.wire.close()
                self.operations.clear()
                while not self.queue.empty():
                    self.queue.get_nowait()
                self.buffered = 0
            # Keep the connection slot until all its handlers have terminated.
            # Server shutdown has its own deadline and reports unresolved work.
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)


class AdapterServer:
    """Own the Phase 2A listener and authenticated connection tasks."""

    def __init__(
        self,
        config: AdapterConfig,
        handler: Handler = unavailable,
        *,
        peer_reader: PeerReader = linux_peer,
    ) -> None:
        self.config = config
        self.handler = handler
        self._peer_reader = peer_reader
        self._listener: BoundSocket | None = None
        self._accept: asyncio.Task[None] | None = None
        self._connections: dict[asyncio.Task[None], _Connection] = {}

    async def __aenter__(self) -> "AdapterServer":
        if self._listener is not None or any(
            not task.done() for task in self._connections
        ):
            raise RuntimeError("server already started or still draining")
        if self._peer_reader is linux_peer:
            require_linux_peer_credentials()
        server = self.config.server
        self._listener = BoundSocket(
            server.socket_path,
            int(server.socket_mode, 8),
            self.config.socket_gid,
            server.max_connections,
        )
        self._accept = asyncio.create_task(self._serve(self._listener.sock))
        return self

    async def serve(self) -> None:
        """Wait for the accept loop while the server context is open."""
        if self._accept is None:
            raise RuntimeError("server is not started")
        await self._accept

    async def _serve(self, listener: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        allowed = frozenset(self.config.peer_uids)
        while True:
            # Yield even if every accepted connection is rejected immediately.
            await asyncio.sleep(0)
            sock, _ = await loop.sock_accept(listener)
            try:
                if len(self._connections) >= self.config.server.max_connections:
                    sock.close()
                    continue
                peer = self._peer_reader(sock)
                if not isinstance(peer, Peer) or peer.uid not in allowed:
                    sock.close()
                    continue
            except (OSError, PeerError):
                sock.close()
                continue
            connection = _Connection(self.config, sock, peer, self.handler)
            task = asyncio.create_task(connection.run())
            connection.owner = task
            self._connections[task] = connection
            task.add_done_callback(self._forget)

    def _forget(self, task: asyncio.Task[None]) -> None:
        self._connections.pop(task, None)
        if not task.cancelled():
            task.exception()

    async def __aexit__(self, *exc: object) -> None:
        listener = self._listener
        accept, self._accept = self._accept, None
        tasks = set(self._connections)
        if accept is not None:
            accept.cancel()
            tasks.add(accept)
        for connection in self._connections.values():
            connection.close()
        try:
            if tasks:
                _, pending = await asyncio.wait(
                    tasks, timeout=self.config.limits.shutdown_timeout_seconds
                )
                if pending:
                    raise ShutdownError(
                        "IPC shutdown incomplete; terminate the service "
                        "if it remains running"
                    )
        finally:
            self._listener = None
            if listener is not None:
                listener.close()
