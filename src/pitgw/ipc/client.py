"""A single negotiated gateway connection with no reconnect or replay."""

import asyncio
import socket
from typing import Self, cast

from pitgw.config.models import RPCClient
from pitgw.ipc.peer import (
    Peer,
    PeerError,
    PeerReader,
    linux_peer,
    require_linux_peer_credentials,
)
from pitgw.ipc.socket_path import check_gateway_socket_path
from pitgw.ipc.wire import Wire
from pitgw.policy import Method
from pitgw.protocol.correlation import OperationEvents, PendingResponses
from pitgw.protocol.framing import (
    BOOTSTRAP_MAX_BYTES,
    VERSION,
    ProtocolError,
    encode_frame,
)
from pitgw.protocol.schema import (
    Admission,
    CancelParams,
    EmptyParams,
    Event,
    Hello,
    NewSessionParams,
    PromptParams,
    Request,
    Response,
    parse_event,
    parse_hello_reply,
    parse_request,
)

type Params = PromptParams | NewSessionParams | CancelParams | EmptyParams


class ConnectionFailure(ConnectionError):
    """Connection or delivery failed. An already sent request may have run."""


class ClientCapacityError(RuntimeError):
    """This connection cannot submit another request yet."""


class UnixClient:
    """One bounded v1 connection. Call connect explicitly for a fresh connection."""

    def __init__(
        self,
        wire: Wire,
        connection_id: str,
        max_frame_bytes: int,
        max_pending: int,
        max_events: int,
        max_prompt_bytes: int,
        max_text_bytes: int,
    ) -> None:
        self.connection_id = connection_id
        self._wire = wire
        self._frame_bytes = max_frame_bytes
        self._max_pending = max_pending
        self._max_prompt_bytes = max_prompt_bytes
        self._max_text_bytes = max_text_bytes
        self._sequence = 1
        self._pending = PendingResponses(connection_id, max_pending)
        self._requests: dict[int, tuple[Request, asyncio.Future[Response | None]]] = {}
        self._operations: dict[str, OperationEvents] = {}
        self._operation_slots = 0
        self._submissions = 0
        self._write_lock = asyncio.Lock()
        self._events: asyncio.Queue[Event | None] = asyncio.Queue(max_events)
        self._closed = False
        self._writer: asyncio.Task[None] | None = None
        self._teardown: asyncio.Task[None] | None = None
        self._reader = asyncio.create_task(self._receive())

    @classmethod
    async def connect(
        cls,
        settings: RPCClient,
        *,
        expected_adapter_uid: int,
        max_frame_bytes: int = 65536,
        max_pending: int = 32,
        max_events: int = 32,
        max_prompt_bytes: int = 16384,
        max_text_bytes: int = 32768,
        peer_reader: PeerReader = linux_peer,
    ) -> Self:
        """Connect and negotiate with local caps bounded by the advertised limit."""
        if (
            min(
                max_frame_bytes,
                max_pending,
                max_events,
                max_prompt_bytes,
                max_text_bytes,
            )
            <= 0
        ):
            raise ValueError("client limits must be positive")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connected = False
        try:
            if peer_reader is linux_peer:
                require_linux_peer_credentials()
            if type(expected_adapter_uid) is not int or not (
                0 <= expected_adapter_uid < 0xFFFFFFFF
            ):
                raise PeerError("an expected adapter account is required")
            endpoint = check_gateway_socket_path(
                settings.socket_path, expected_adapter_uid, required=True
            )
            sock.setblocking(False)
            async with asyncio.timeout(settings.connect_timeout_seconds):
                await asyncio.get_running_loop().sock_connect(
                    sock, settings.socket_path
                )
            peer = peer_reader(sock)
            if not isinstance(peer, Peer) or peer.uid != expected_adapter_uid:
                raise PeerError("unexpected adapter identity")
            if endpoint != check_gateway_socket_path(
                settings.socket_path, expected_adapter_uid, required=True
            ):
                raise PeerError("socket path changed during connection")
            wire = Wire(sock, settings.response_timeout_seconds)
            hello: Hello = {"type": "hello", "versions": [VERSION]}
            async with asyncio.timeout(settings.response_timeout_seconds):
                await wire.send(encode_frame(hello, BOOTSTRAP_MAX_BYTES))
                reply = parse_hello_reply(await wire.read(BOOTSTRAP_MAX_BYTES), hello)
            if reply["type"] != "hello_ok":
                raise ProtocolError("adapter rejected protocol version")
            client = cls(
                wire,
                reply["connection_id"],
                min(max_frame_bytes, reply["max_frame_bytes"]),
                max_pending,
                max_events,
                max_prompt_bytes,
                max_text_bytes,
            )
            connected = True
            return client
        except (OSError, ValueError):
            raise ConnectionFailure("cannot establish adapter IPC connection") from None
        finally:
            if not connected:
                sock.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def request(self, user_id: int, method: Method, params: Params) -> Response:
        """Send a typed request once and await its routed response."""
        if self._closed:
            raise ConnectionFailure("adapter IPC connection is closed")
        reserves = method in (Method.PROMPT, Method.NEW_SESSION)
        if self._submissions >= self._max_pending or (
            reserves and self._operation_slots >= self._max_pending
        ):
            raise ClientCapacityError("adapter IPC client capacity exhausted")
        self._submissions += 1
        if reserves:
            self._operation_slots += 1
        registered = False
        try:
            async with self._write_lock:
                if self._closed:
                    raise ConnectionFailure("adapter IPC connection is closed")
                request = parse_request(
                    {
                        "v": VERSION,
                        "type": "request",
                        "connection_id": self.connection_id,
                        "id": self._sequence,
                        "user_id": user_id,
                        "method": method,
                        "params": dict(params),
                    },
                    max_prompt_bytes=self._max_prompt_bytes,
                )
                frame = encode_frame(request, self._frame_bytes)
                future: asyncio.Future[Response | None] = (
                    asyncio.get_running_loop().create_future()
                )
                self._pending.add(request)
                self._requests[self._sequence] = (request, future)
                self._sequence += 1
                registered = True
                self._writer = asyncio.create_task(self._wire.send(frame))
                await asyncio.shield(self._writer)
                self._writer = None
            async with asyncio.timeout(self._wire.timeout):
                reply = await future
            if reply is None:
                raise ConnectionFailure("adapter IPC response was lost")
            return reply
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if self._closed and current is not None and not current.cancelling():
                raise ConnectionFailure("adapter IPC response was lost") from None
            if registered:
                self._disconnect()
            raise
        except OSError:
            self._disconnect()
            raise ConnectionFailure(
                "adapter IPC response or delivery was lost"
            ) from None
        finally:
            self._submissions -= 1
            if reserves and not registered:
                self._operation_slots -= 1

    def _accept_response(self, value: object) -> None:
        reply = self._pending.accept(value, max_text_bytes=self._max_text_bytes)
        request, future = self._requests[reply["id"]]
        if request["method"] in ("prompt", "new_session"):
            if reply["ok"]:
                admission = cast(Admission, reply["result"])
                op = admission["operation_id"]
                if op in self._operations:
                    raise ProtocolError("duplicate operation identity")
                self._operations[op] = OperationEvents(request, admission)
            else:
                self._operation_slots -= 1
        del self._requests[reply["id"]]
        if not future.done():
            future.set_result(reply)

    def _accept_event(self, value: object) -> None:
        event = parse_event(value, max_text_bytes=self._max_text_bytes)
        operation = event["operation_id"]
        tracker = self._operations.get(operation)
        if tracker is None:
            raise ProtocolError("event has no admitted operation")
        tracker.accept_event(event)
        if self._events.full():
            raise ProtocolError("client event buffer is full")
        self._events.put_nowait(event)
        if event["event"] == "operation_finished":
            del self._operations[operation]
            self._operation_slots -= 1

    async def _receive(self) -> None:
        try:
            while (raw := await self._wire.read(self._frame_bytes)) is not None:
                if raw.get("type") == "response":
                    self._accept_response(raw)
                elif raw.get("type") == "event":
                    self._accept_event(raw)
                else:
                    raise ProtocolError("unexpected record from adapter")
                await asyncio.sleep(0)
        except (OSError, ProtocolError):
            pass
        finally:
            self._disconnect()

    async def next_event(self) -> Event:
        """Read a validated event, or raise when the connection has ended."""
        if self._closed and self._events.empty():
            raise ConnectionFailure("adapter IPC event stream ended")
        event = await self._events.get()
        if event is None:
            self._events.put_nowait(None)
            raise ConnectionFailure("adapter IPC event stream ended")
        return event

    def _disconnect(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._teardown = asyncio.create_task(self._stop_io(self._writer))
        for _, future in self._requests.values():
            if not future.done():
                future.set_result(None)
        self._requests.clear()
        self._pending = PendingResponses(self.connection_id, self._max_pending)
        self._operations.clear()
        if not self._events.full():
            self._events.put_nowait(None)

    async def _stop_io(self, writer: asyncio.Task[None] | None) -> None:
        tasks = [self._reader]
        if writer is not None:
            tasks.append(writer)
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._wire.close()

    async def close(self) -> None:
        """Close the socket and wake pending readers without replay."""
        self._disconnect()
        if self._teardown is not None:
            await asyncio.shield(self._teardown)
