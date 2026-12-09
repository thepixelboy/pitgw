"""Exercise both transports over real Unix sockets with deterministic handlers."""

import asyncio
import os
import socket
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from pitgw.config.models import (
    AdapterConfig,
    AdapterLimits,
    Logging,
    Pi,
    Prompt,
    RPCClient,
    Security,
    Server,
    Storage,
)
from pitgw.ipc.client import ClientCapacityError, ConnectionFailure, UnixClient
from pitgw.ipc.peer import Peer, PeerError
from pitgw.ipc.server import (
    AdapterServer,
    ConnectionContext,
    HandlerResult,
    unavailable,
)
from pitgw.ipc.socket_path import SocketPathError
from pitgw.ipc.wire import Wire
from pitgw.policy import Method, Policy
from pitgw.protocol.framing import ProtocolError, encode_frame
from pitgw.protocol.schema import Event, Request

OP = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"


@pytest.fixture
def config() -> Iterator[AdapterConfig]:
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        root = Path(name).resolve()
        yield AdapterConfig(
            Server(
                str(root / "rpc"),
                max_connections=2,
                max_inflight_requests=3,
                max_write_buffer_bytes=8192,
                handshake_timeout_seconds=0.15,
            ),
            Pi(sys.executable, str(root), str(root)),
            Security(Policy(), Prompt()),
            Storage(str(root / "db")),
            AdapterLimits(
                max_ipc_frame_bytes=4096,
                response_timeout_seconds=0.2,
                shutdown_timeout_seconds=0.5,
            ),
            Logging(),
            (42,),
            None,
        )


def accepted(sock: socket.socket) -> Peer:
    return Peer(5, 42, 16)


@asynccontextmanager
async def raw_socket(config: AdapterConfig) -> AsyncIterator[Wire]:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, config.server.socket_path)
        yield Wire(sock, 0.6)


async def receive(wire: Wire, limit: int = 4096) -> dict[str, object] | None:
    async with asyncio.timeout(1):
        try:
            return await wire.read(limit)
        except ConnectionResetError:
            return None


async def hello(wire: Wire, versions: list[int] | None = None) -> str:
    await wire.send(encode_frame({"type": "hello", "versions": versions or [1]}, 4096))
    reply = await receive(wire)
    assert reply is not None and reply["type"] == "hello_ok"
    connection = reply["connection_id"]
    assert isinstance(connection, str)
    return connection


def message(cid: str, number: int = 1, **change: object) -> bytes:
    return encode_frame(
        {
            "v": 1,
            "type": "request",
            "connection_id": cid,
            "id": number,
            "user_id": 25,
            "method": "status",
            "params": {},
        }
        | change,
        4096,
    )


def client_settings(config: AdapterConfig) -> RPCClient:
    return RPCClient(config.server.socket_path, 0.5, 0.6)


@pytest.mark.asyncio
async def test_authentication_policy_and_default_handler(config: AdapterConfig) -> None:
    seen: list[tuple[ConnectionContext, Request]] = []

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        seen.append((context, req))
        return await unavailable(context, req, emit)

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with await UnixClient.connect(client_settings(config)) as client:
            response = await client.request(999, Method.STATUS, {})
            assert not response["ok"] and response["error"]["code"] == "unavailable"
            response = await client.request(999, Method.THINKING_LEVELS, {})
            assert not response["ok"] and response["error"]["code"] == "forbidden"
    assert len(seen) == 1
    context, request = seen[0]
    assert context.peer == Peer(5, 42, 16)
    assert request["user_id"] == 999
    assert context.connection_id == request["connection_id"]
    assert not Path(config.server.socket_path).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["wrong-uid", "error", "empty-allowlist"])
async def test_peer_rejected_before_hello(config: AdapterConfig, scenario: str) -> None:
    def denied(sock: socket.socket) -> Peer:
        if scenario == "error":
            raise PeerError("synthetic failure")
        return Peer(5, 17 if scenario == "wrong-uid" else 42, 16)

    if scenario == "empty-allowlist":
        config = replace(config, peer_uids=())
    async with AdapterServer(config, peer_reader=denied):
        async with raw_socket(config) as wire:
            assert await receive(wire) is None


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "linux", reason="unsupported platform path")
async def test_production_no_fallback(config: AdapterConfig) -> None:
    with pytest.raises(PeerError, match="SO_PEERCRED"):
        async with AdapterServer(config):
            pytest.fail("production peer authentication did not fail closed")
    assert not Path(config.server.socket_path).exists()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="real Linux kernel peer check")
async def test_production_kernel_listener(config: AdapterConfig) -> None:
    config = replace(config, peer_uids=(os.geteuid(),))
    async with AdapterServer(config):
        async with await UnixClient.connect(client_settings(config)) as client:
            reply = await client.request(42, Method.STATUS, {})
            assert not reply["ok"] and reply["error"]["code"] == "unavailable"


@pytest.mark.asyncio
async def test_handshake_timeout_version_mismatch_and_connection_cap(
    config: AdapterConfig,
) -> None:
    config = replace(config, server=replace(config.server, max_connections=1))
    async with AdapterServer(config, peer_reader=accepted):
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            async with raw_socket(config) as extra:
                assert await receive(extra) is None
            await wire.send(message(cid))
            assert await receive(wire) is not None
        async with raw_socket(config) as late:
            assert await receive(late) is None
        async with raw_socket(config) as wrong:
            await wrong.send(b'{"type":"hello","versions":[2]}\n')
            assert await receive(wrong) == {
                "type": "hello_error",
                "error": {"code": "unsupported_version"},
            }
            assert await receive(wrong) is None


@pytest.mark.asyncio
async def test_fragmentation_combined_frames_and_recoverable_request_errors(
    config: AdapterConfig,
) -> None:
    async with AdapterServer(config, peer_reader=accepted):
        async with raw_socket(config) as wire:
            await wire.send(b'{"type":"he')
            await wire.send(b'llo","versions":[1]}\r\n')
            reply = await receive(wire)
            assert reply is not None and isinstance(cid := reply["connection_id"], str)
            frames = [
                message(cid, method="bash"),
                message(cid, 2, params={"pid": 42}),
                message(cid, 3),
            ]
            await wire.send(b"".join(frames))
            observed = {}
            for _ in frames:
                response = await receive(wire)
                assert response is not None
                observed[response["id"]] = response["error"]
            assert observed == {
                1: {"code": "unknown_method"},
                2: {"code": "invalid_request"},
                3: {"code": "unavailable"},
            }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "duplicate",
        "skipped",
        "stale",
        "oversize",
        "incomplete",
        "invalid",
        "peer-field",
    ],
)
async def test_bad_wire_closes_without_resynchronizing(
    config: AdapterConfig, scenario: str
) -> None:
    async with AdapterServer(config, peer_reader=accepted):
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            if scenario == "duplicate":
                await wire.send(message(cid))
                assert await receive(wire) is not None
            packets = {
                "duplicate": message(cid),
                "skipped": message(cid, 2),
                "stale": message(OP),
                "oversize": b" " * 4097,
                "incomplete": b'{"a":',
                "invalid": b'{"a":1,"a":2}\n',
                "peer-field": message(cid, uid=42),
            }
            await wire.send(packets[scenario])
            if scenario not in {"oversize", "incomplete"}:
                try:
                    await wire.send(message(cid))
                except OSError:
                    pass
            assert await receive(wire) is None


@pytest.mark.asyncio
async def test_partial_deadline_is_not_reset_by_more_bytes(
    config: AdapterConfig,
) -> None:
    config = replace(
        config, limits=replace(config.limits, response_timeout_seconds=0.06)
    )
    async with AdapterServer(config, peer_reader=accepted):
        async with raw_socket(config) as wire:
            await hello(wire)
            await wire.send(b"{")
            await asyncio.sleep(0.035)
            await wire.send(b'"')
            async with asyncio.timeout(0.3):
                assert await receive(wire) is None


@pytest.mark.asyncio
async def test_concurrent_controls_capacity_and_handler_exception(
    config: AdapterConfig,
) -> None:
    began = asyncio.Event()
    release = asyncio.Event()
    config = replace(config, server=replace(config.server, max_inflight_requests=2))

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        if req["method"] == "prompt":
            began.set()
            await release.wait()
            raise ValueError("synthetic-sensitive-error")
        return {"code": "unavailable"}

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            prompt = {"text": "ordinary text", "expected_generation": None}
            await wire.send(message(cid, method="prompt", params=prompt))
            await asyncio.wait_for(began.wait(), 1)
            await wire.send(message(cid, 2))
            assert (await receive(wire) or {})["error"] == {"code": "unavailable"}
            await wire.send(
                message(
                    cid,
                    3,
                    method="cancel",
                    params={"operation_id": OP, "session_generation": None},
                )
            )
            assert (await receive(wire) or {})["id"] == 3
            # One running handler and one newly scheduled request fill the cap.
            await wire.send(message(cid, 4, method="prompt", params=prompt))
            await wire.send(message(cid, 5))
            assert (await receive(wire) or {})["error"] == {"code": "capacity"}
            release.set()
            for _ in range(2):
                response = await receive(wire)
                assert response is not None and response["error"] == {
                    "code": "internal_error"
                }


@pytest.mark.asyncio
async def test_events_after_admission_and_no_replay_after_disconnect(
    config: AdapterConfig,
) -> None:
    observed = 0

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        nonlocal observed
        observed += 1
        if req["method"] != "prompt":
            return {"code": "unavailable"}
        event: Event = {
            "v": 1,
            "type": "event",
            "connection_id": context.connection_id,
            "user_id": req["user_id"],
            "request_id": req["id"],
            "operation_id": OP,
            "seq": 1,
            "session_generation": None,
            "event": "operation_finished",
            "data": {
                "outcome": "failed",
                "reason": "native_failure",
                "result_generation": None,
            },
        }
        asyncio.get_running_loop().call_soon(emit, event)
        return {"operation_id": OP, "session_generation": None, "state": "starting"}

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with await UnixClient.connect(client_settings(config)) as client:
            result = await client.request(
                25, Method.PROMPT, {"text": "hello", "expected_generation": None}
            )
            assert result["ok"]
            assert (await client.next_event())["operation_id"] == OP
        async with await UnixClient.connect(client_settings(config)) as other:
            assert other.connection_id != client.connection_id
            assert observed == 1
            reply = await other.request(25, Method.STATUS, {})
            assert not reply["ok"]
        assert observed == 2


@pytest.mark.asyncio
async def test_disconnect_and_shutdown_cancel_request_tasks(
    config: AdapterConfig,
) -> None:
    began, ended = asyncio.Event(), asyncio.Event()

    async def waiting(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        began.set()
        try:
            await asyncio.Future()
        finally:
            ended.set()
        return {"code": "unavailable"}

    async with AdapterServer(config, waiting, peer_reader=accepted):
        client = await UnixClient.connect(client_settings(config), max_pending=1)
        task = asyncio.create_task(client.request(25, Method.STATUS, {}))
        await asyncio.wait_for(began.wait(), 1)
        with pytest.raises(ClientCapacityError):
            await client.request(25, Method.STATUS, {})
    with pytest.raises(ConnectionFailure):
        await task
    await asyncio.wait_for(ended.wait(), 1)
    await client.close()


@pytest.mark.asyncio
async def test_competing_start_preserves_first_listener(config: AdapterConfig) -> None:
    async def try_start() -> bool:
        try:
            async with AdapterServer(config, peer_reader=accepted):
                await asyncio.sleep(0.03)
                return True
        except SocketPathError:
            return False

    assert sorted(await asyncio.gather(try_start(), try_start())) == [False, True]


@pytest.mark.asyncio
async def test_wire_write_timeout_with_slow_reader() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.setblocking(False)
        a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        with pytest.raises(TimeoutError):
            await Wire(a, 0.02).send(b"x" * 262144)


@pytest.mark.asyncio
async def test_unexpected_record_fails_client_without_retry(
    config: AdapterConfig,
) -> None:
    server = await asyncio.start_unix_server(
        lambda reader, writer: asyncio.create_task(rogue(reader, writer)),
        config.server.socket_path,
    )
    async with server:
        async with await UnixClient.connect(client_settings(config)) as client:
            with pytest.raises(ConnectionFailure):
                await client.request(25, Method.STATUS, {})
            with pytest.raises(ConnectionFailure):
                await client.next_event()


async def rogue(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await reader.readline()
        writer.write(
            encode_frame(
                {
                    "type": "hello_ok",
                    "version": 1,
                    "connection_id": OP,
                    "max_frame_bytes": 4096,
                },
                4096,
            )
        )
        await writer.drain()
        await reader.readline()
        writer.write(b'{"type":"event","seq":9}\n')
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.asyncio
async def test_wire_rejects_truncated_at_eof() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.setblocking(False)
        b.sendall(b'{"type"')
        b.shutdown(socket.SHUT_WR)
        with pytest.raises(ProtocolError, match="incomplete"):
            await Wire(a, 0.2).read(4096)


@pytest.mark.asyncio
async def test_lost_mutating_reply_is_not_replayed(config: AdapterConfig) -> None:
    known = asyncio.Event()
    calls: list[str] = []

    async def vanish(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        calls.append(req["method"])
        if req["method"] == "prompt":
            known.set()
            await asyncio.Future()
        return {"code": "unavailable"}

    async with AdapterServer(config, vanish, peer_reader=accepted):
        old = await UnixClient.connect(client_settings(config))
        result = asyncio.create_task(
            old.request(
                25, Method.PROMPT, {"text": "ordinary", "expected_generation": None}
            )
        )
        await asyncio.wait_for(known.wait(), 1)
        await old.close()
        with pytest.raises(ConnectionFailure):
            await result
        async with await UnixClient.connect(client_settings(config)) as new:
            response = await new.request(25, Method.STATUS, {})
            assert not response["ok"]
        assert calls == ["prompt", "status"]


@pytest.mark.asyncio
async def test_outbound_buffer_counts_frame_waiting_in_writer(
    config: AdapterConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = replace(config, server=replace(config.server, max_write_buffer_bytes=150))
    entered = asyncio.Event()
    send = Wire.send

    async def stalled_send(self: Wire, frame: bytes) -> None:
        if b'"type":"response"' in frame:
            entered.set()
            await asyncio.Future()
        await send(self, frame)

    monkeypatch.setattr(Wire, "send", stalled_send)
    async with AdapterServer(config, peer_reader=accepted):
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            await wire.send(message(cid))
            await asyncio.wait_for(entered.wait(), 1)
            await wire.send(message(cid, 2))
            assert await receive(wire) is None


@pytest.mark.asyncio
async def test_foreign_handler_event_closes_connection(config: AdapterConfig) -> None:
    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        event: Event = {
            "v": 1,
            "type": "event",
            "connection_id": context.connection_id,
            "user_id": req["user_id"] + 1,
            "request_id": req["id"],
            "operation_id": OP,
            "seq": 1,
            "session_generation": None,
            "event": "operation_finished",
            "data": {
                "outcome": "failed",
                "reason": "native_failure",
                "result_generation": None,
            },
        }
        asyncio.get_running_loop().call_soon(emit, event)
        return {"operation_id": OP, "session_generation": None, "state": "starting"}

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            await wire.send(
                message(
                    cid,
                    method="prompt",
                    params={"text": "sample", "expected_generation": None},
                )
            )
            first = await receive(wire)
            if first is not None:
                assert first["type"] == "response"
                assert await receive(wire) is None


@pytest.mark.asyncio
async def test_wrong_response_route_and_duplicate_event_are_connection_failures(
    config: AdapterConfig,
) -> None:
    for mode in ("foreign-response", "duplicate-event"):

        async def handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await reader.readline()
                writer.write(
                    encode_frame(
                        {
                            "type": "hello_ok",
                            "version": 1,
                            "connection_id": OP,
                            "max_frame_bytes": 4096,
                        },
                        4096,
                    )
                )
                await writer.drain()
                await reader.readline()
                response = {
                    "type": "response",
                    "v": 1,
                    "id": 1,
                    "connection_id": OP,
                    "user_id": 25,
                    "ok": True,
                    "result": {
                        "state": "starting",
                        "operation_id": OP,
                        "session_generation": None,
                    },
                }
                if mode == "foreign-response":
                    writer.write(encode_frame(response | {"user_id": 26}, 4096))
                else:
                    event = {
                        "type": "event",
                        "v": 1,
                        "seq": 1,
                        "connection_id": OP,
                        "user_id": 25,
                        "operation_id": OP,
                        "session_generation": None,
                        "request_id": 1,
                        "event": "operation_state",
                        "data": {"state": "running"},
                    }
                    writer.write(
                        encode_frame(response, 4096) + 2 * encode_frame(event, 4096)
                    )
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        path = config.server.socket_path + mode
        server = await asyncio.start_unix_server(
            lambda read, write: asyncio.create_task(handler(read, write)), path
        )
        async with server:
            async with await UnixClient.connect(RPCClient(path, 0.5, 0.6)) as client:
                if mode == "foreign-response":
                    with pytest.raises(ConnectionFailure):
                        await client.request(
                            25,
                            Method.PROMPT,
                            {"text": "sample", "expected_generation": None},
                        )
                else:
                    reply = await client.request(
                        25,
                        Method.PROMPT,
                        {"text": "sample", "expected_generation": None},
                    )
                    assert reply["ok"]
                    assert (await client.next_event())["seq"] == 1
                    with pytest.raises(ConnectionFailure):
                        await client.next_event()
