"""Exercise both transports over real Unix sockets with deterministic handlers."""

import asyncio
import os
import socket
import sys
import tempfile
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import cast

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
    PreAdmissionError,
    ShutdownError,
    unavailable,
)
from pitgw.ipc.socket_path import BoundSocket, SocketPathError
from pitgw.ipc.wire import Wire
from pitgw.policy import Method, Policy
from pitgw.protocol.framing import ProtocolError, encode_frame
from pitgw.protocol.schema import Event, Request, StatusResult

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
    return RPCClient(config.server.socket_path, "synthetic-adapter", 0.5, 0.6)


def expected_adapter(sock: socket.socket) -> Peer:
    return Peer(5, os.geteuid(), os.getegid())


async def connect_client(config: AdapterConfig, *, max_pending: int = 32) -> UnixClient:
    return await UnixClient.connect(
        client_settings(config),
        expected_adapter_uid=os.geteuid(),
        peer_reader=expected_adapter,
        max_pending=max_pending,
    )


@pytest.mark.asyncio
async def test_authentication_policy_and_default_handler(config: AdapterConfig) -> None:
    seen: list[tuple[ConnectionContext, Request]] = []

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        seen.append((context, req))
        return await unavailable(context, req, emit)

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with await connect_client(config) as client:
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
    packet = encode_frame({"type": "hello", "versions": [1]}, 4096)
    async with AdapterServer(config, peer_reader=denied):
        with socket.socket(socket.AF_UNIX) as sock:
            # Connect and send before the accept task gets a turn.
            sock.connect(config.server.socket_path)
            sock.sendall(packet)
            sock.setblocking(False)
            assert await receive(Wire(sock, 0.6)) is None
    authorized = replace(config, peer_uids=(42,))
    async with AdapterServer(authorized, peer_reader=accepted):
        async with raw_socket(authorized) as wire:
            await wire.send(packet)
            assert (await receive(wire) or {})["type"] == "hello_ok"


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
        async with await UnixClient.connect(
            client_settings(config), expected_adapter_uid=os.geteuid()
        ) as client:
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
@pytest.mark.parametrize("final_offset", [9, 11])
async def test_partial_deadline_is_not_reset_by_more_bytes(
    monkeypatch: pytest.MonkeyPatch,
    final_offset: int,
) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()
    fragments = iter([(0, b'{"a"'), (3, b":1"), (final_offset, b"}\n")])

    async def recv(sock: socket.socket, limit: int) -> bytes:
        nonlocal now
        offset, data = next(fragments)
        now = start + offset
        return data

    start = now
    with socket.socket() as sock, monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: now)
        patch.setattr(loop, "sock_recv", recv)
        wire = Wire(sock, 10)
        if final_offset < 10:
            assert await wire.read(4096) == {"a": 1}
        else:
            with pytest.raises(TimeoutError, match="partial IPC frame timed out"):
                await wire.read(4096)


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
            raise PreAdmissionError("synthetic-sensitive-error")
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
        async with await connect_client(config) as client:
            result = await client.request(
                25, Method.PROMPT, {"text": "hello", "expected_generation": None}
            )
            assert result["ok"]
            assert (await client.next_event())["operation_id"] == OP
        async with await connect_client(config) as other:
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
        client = await connect_client(config, max_pending=1)
        task = asyncio.create_task(client.request(25, Method.STATUS, {}))
        await asyncio.wait_for(began.wait(), 1)
        with pytest.raises(ClientCapacityError):
            await client.request(25, Method.STATUS, {})
    with pytest.raises(ConnectionFailure):
        await task
    await asyncio.wait_for(ended.wait(), 1)
    await client.close()


@pytest.mark.asyncio
async def test_competing_start_preserves_first_listener(
    config: AdapterConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from_absence = threading.Barrier(2, timeout=5)
    release = threading.Event()
    ready = asyncio.Event()
    main_loop = asyncio.get_running_loop()
    real_stat = BoundSocket._stat

    def examine_entry(listener: BoundSocket) -> os.stat_result:
        try:
            return real_stat(listener)
        except FileNotFoundError:
            if not listener._bound:
                from_absence.wait()
            raise

    monkeypatch.setattr(BoundSocket, "_stat", examine_entry)

    async def contender() -> bool:
        try:
            async with AdapterServer(config, peer_reader=accepted):
                main_loop.call_soon_threadsafe(ready.set)
                assert await asyncio.to_thread(release.wait, 5)
                return True
        except SocketPathError:
            return False

    def start() -> bool:
        return asyncio.run(contender())

    tasks = [asyncio.create_task(asyncio.to_thread(start)) for _ in range(2)]
    try:
        done, pending = await asyncio.wait(
            tasks, timeout=5, return_when=asyncio.FIRST_COMPLETED
        )
        assert len(done) == len(pending) == 1
        assert not done.pop().result()
        await asyncio.wait_for(ready.wait(), 1)
        async with raw_socket(config) as wire:
            cid = await hello(wire)
            await wire.send(message(cid))
            assert (await receive(wire) or {})["error"] == {"code": "unavailable"}
    finally:
        release.set()
        assert sorted(await asyncio.gather(*tasks)) == [False, True]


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
    os.chmod(config.server.socket_path, 0o600)
    async with server:
        async with await connect_client(config) as client:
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
        old = await connect_client(config)
        result = asyncio.create_task(
            old.request(
                25, Method.PROMPT, {"text": "ordinary", "expected_generation": None}
            )
        )
        await asyncio.wait_for(known.wait(), 1)
        await old.close()
        with pytest.raises(ConnectionFailure):
            await result
        async with await connect_client(config) as new:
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
        os.chmod(path, 0o600)
        async with server:
            adjusted = replace(config, server=replace(config.server, socket_path=path))
            async with await connect_client(adjusted) as client:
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


@pytest.mark.asyncio
async def test_draining_handler_retains_capacity_and_shutdown_reports_pending(
    config: AdapterConfig,
) -> None:
    config = replace(
        config,
        server=replace(config.server, max_connections=1),
        limits=replace(config.limits, shutdown_timeout_seconds=0.05),
    )
    started = asyncio.Event()
    draining = asyncio.Event()
    release = asyncio.Event()
    invocations = 0

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        nonlocal invocations
        invocations += 1
        started.set()
        try:
            await asyncio.Future()
        finally:
            draining.set()
            await release.wait()
        return {"code": "unavailable"}

    server = AdapterServer(config, handler, peer_reader=accepted)
    try:
        with pytest.raises(ShutdownError, match="IPC shutdown incomplete"):
            async with server:
                async with raw_socket(config) as wire:
                    cid = await hello(wire)
                    await wire.send(message(cid))
                    await asyncio.wait_for(started.wait(), 1)
                await asyncio.wait_for(draining.wait(), 1)
                for _ in range(3):
                    async with raw_socket(config) as wire:
                        assert await receive(wire) is None
        assert invocations == 1
        owners = tuple(server._connections)
        assert len(owners) == 1 and not owners[0].done()
        assert not Path(config.server.socket_path).exists()
        with pytest.raises(RuntimeError, match="still draining"):
            await server.__aenter__()
    finally:
        owners = tuple(server._connections)
        release.set()
        await asyncio.gather(*owners, return_exceptions=True)
    assert not server._connections
    async with server:
        async with raw_socket(config) as wire:
            await hello(wire)


@pytest.mark.asyncio
async def test_uncertain_admission_closes_without_replay_and_status_can_reconcile(
    config: AdapterConfig,
) -> None:
    calls: list[str] = []
    committed: tuple[str, int] | None = None

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        nonlocal committed
        calls.append(req["method"])
        if req["method"] == "new_session":
            raise PreAdmissionError("private sample")
        if req["method"] == "prompt":
            committed = (context.connection_id, req["id"])
            raise ValueError("private sample")
        assert committed is not None
        return {
            "state": "starting",
            "session_state": None,
            "session_generation": None,
            "recovery_reason": None,
            "active": {
                "operation_id": OP,
                "session_generation": None,
                "origin_connection_id": committed[0],
                "origin_id": committed[1],
            },
            "last": None,
        }

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                25, Method.NEW_SESSION, {"expected_generation": None}
            )
            assert not response["ok"] and response["error"] == {
                "code": "internal_error"
            }
            assert committed is None
            with pytest.raises(ConnectionFailure):
                await client.request(
                    25, Method.PROMPT, {"text": "ordinary", "expected_generation": None}
                )
        async with await connect_client(config) as new:
            response = await new.request(25, Method.STATUS, {})
            assert response["ok"]
            status = cast(StatusResult, response["result"])
            assert status["active"] is not None
            assert status["active"]["origin_connection_id"] == client.connection_id
            assert status["active"]["origin_id"] == 2
    assert calls == ["new_session", "prompt", "status"]


def state_event(context: ConnectionContext, req: Request) -> Event:
    return {
        "type": "event",
        "v": 1,
        "seq": 1,
        "connection_id": context.connection_id,
        "user_id": req["user_id"],
        "operation_id": OP,
        "session_generation": None,
        "request_id": req["id"],
        "event": "operation_state",
        "data": {"state": "running"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["missing", "unhashable", "invalid", "foreign-user"])
async def test_malformed_handler_events_after_admission_are_contained(
    config: AdapterConfig, defect: str, caplog: pytest.LogCaptureFixture
) -> None:
    publish: Callable[[], None] | None = None

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        nonlocal publish
        event = dict(state_event(context, req))
        if defect == "missing":
            del event["operation_id"]
        elif defect == "unhashable":
            event["operation_id"] = ["synthetic-sensitive-marker"]
        elif defect == "invalid":
            event["operation_id"] = "synthetic-sensitive-marker"
        else:
            event["user_id"] = req["user_id"] + 1

        publish = partial(emit, cast(Event, event))
        return {"operation_id": OP, "session_generation": None, "state": "starting"}

    async with AdapterServer(config, handler, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                25, Method.PROMPT, {"text": "sample", "expected_generation": None}
            )
            assert response["ok"]
            assert publish is not None
            asyncio.get_running_loop().call_soon(publish)
            async with asyncio.timeout(1):
                with pytest.raises(ConnectionFailure):
                    await client.next_event()
    assert "Exception in callback" not in caplog.text
    assert "synthetic-sensitive-marker" not in caplog.text


@pytest.mark.asyncio
async def test_event_during_admission_cannot_precede_admission_reply(
    config: AdapterConfig,
) -> None:
    sent_early = asyncio.Event()

    async def handler(
        context: ConnectionContext, req: Request, emit: Callable[[Event], None]
    ) -> HandlerResult:
        emit(state_event(context, req))
        sent_early.set()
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
            assert await receive(wire) is None
            assert sent_early.is_set()


@pytest.mark.asyncio
async def test_duplicate_active_admission_fails_all_pending_callers() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.setblocking(False)
        b.setblocking(False)
        client = UnixClient(Wire(a, 10), OP, 4096, 4, 2, 2048, 2048)
        peer = Wire(b, 1)
        requests = []
        try:
            for number in (1, 2, 3):
                task = asyncio.create_task(
                    client.request(
                        25,
                        Method.PROMPT,
                        {"text": "sample", "expected_generation": None},
                    )
                )
                requests.append(task)
                assert (await receive(peer) or {})["id"] == number
                if number == 1:
                    await send_admission(peer, 1)
                    assert (await task)["ok"]
            await send_admission(peer, 2)
            async with asyncio.timeout(1):
                for task in requests[1:]:
                    with pytest.raises(ConnectionFailure):
                        await asyncio.shield(task)
            assert await receive(peer) is None
        finally:
            await client.close()
            for task in requests:
                task.cancel()
            await asyncio.gather(*requests, return_exceptions=True)


async def send_admission(peer: Wire, number: int) -> None:
    await peer.send(
        encode_frame(
            {
                "type": "response",
                "v": 1,
                "id": number,
                "connection_id": OP,
                "user_id": 25,
                "ok": True,
                "result": {
                    "state": "starting",
                    "operation_id": OP,
                    "session_generation": None,
                },
            },
            4096,
        )
    )


@pytest.mark.asyncio
async def test_client_close_stops_blocked_kernel_write(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, b = socket.socketpair()
    with a, b:
        a.setblocking(False)
        a.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        loop = asyncio.get_running_loop()
        sendall = loop.sock_sendall
        writing = asyncio.Event()

        async def watch_send(sock: socket.socket, data: bytes) -> None:
            writing.set()
            await sendall(sock, data)

        monkeypatch.setattr(loop, "sock_sendall", watch_send)
        client = UnixClient(Wire(a, 10), OP, 400000, 2, 2, 300000, 2048)
        active = asyncio.create_task(
            client.request(
                25, Method.PROMPT, {"text": "x" * 262144, "expected_generation": None}
            )
        )
        queued = asyncio.create_task(client.request(25, Method.STATUS, {}))
        try:
            await asyncio.wait_for(writing.wait(), 1)
            assert not active.done() and not queued.done()
            async with asyncio.timeout(1):
                await client.close()
                for task in (active, queued):
                    with pytest.raises(ConnectionFailure):
                        await asyncio.shield(task)
            assert a.fileno() == -1
            b.setblocking(False)
            raw = b.recv(400000)
            assert raw and b"\n" not in raw
            assert b.recv(400000) == b""
            assert "Exception in callback" not in caplog.text
        finally:
            await client.close()
            for task in (active, queued):
                task.cancel()
            await asyncio.gather(active, queued, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["wrong-uid", "unavailable", "malformed"])
async def test_client_sends_no_hello_to_unauthenticated_listener(
    config: AdapterConfig,
    failure: str,
) -> None:
    def untrusted(sock: socket.socket) -> Peer:
        if failure == "unavailable":
            raise PeerError("synthetic unavailable credentials")
        if failure == "malformed":
            return cast(Peer, None)
        return Peer(5, os.geteuid() + 1, os.getegid())

    with bound_listener(config.server.socket_path) as listener:
        with pytest.raises(ConnectionFailure):
            await UnixClient.connect(
                client_settings(config),
                expected_adapter_uid=os.geteuid(),
                peer_reader=untrusted,
            )
        async with asyncio.timeout(1):
            sock, _ = await asyncio.get_running_loop().sock_accept(listener)
            with sock:
                assert await asyncio.get_running_loop().sock_recv(sock, 4096) == b""


@contextmanager
def bound_listener(path: str) -> Iterator[socket.socket]:
    listener = BoundSocket(path, 0o600, None, 1)
    try:
        yield listener.sock
    finally:
        listener.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe", ["writable-ancestor", "symlink-ancestor", "symlink-entry"]
)
async def test_client_rejects_unsafe_socket_path_before_connect(
    config: AdapterConfig,
    unsafe: str,
) -> None:
    real = Path(config.server.socket_path)
    checked = real
    if unsafe != "symlink-entry":
        parent = real.parent / "ancestor"
        parent.mkdir(mode=0o700)
        dedicated = parent / "dir"
        dedicated.mkdir(mode=0o700)
        real = dedicated / "rpc"
        checked = real

    with bound_listener(str(real)) as listener:
        if unsafe == "writable-ancestor":
            parent.chmod(0o770)
        elif unsafe == "symlink-ancestor":
            link = parent.parent / "alias"
            link.symlink_to(parent, target_is_directory=True)
            checked = link / "dir" / "rpc"
        else:
            checked = real.with_name("alias")
            checked.symlink_to(real)

        def not_connected(sock: socket.socket) -> Peer:
            pytest.fail("unsafe path allowed a connection")

        settings = replace(client_settings(config), socket_path=str(checked))
        with pytest.raises(ConnectionFailure):
            await UnixClient.connect(
                settings,
                expected_adapter_uid=os.geteuid(),
                peer_reader=not_connected,
            )
        with pytest.raises(BlockingIOError):
            listener.accept()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "linux", reason="unsupported platform path")
async def test_client_production_no_peer_auth_fallback(config: AdapterConfig) -> None:
    with bound_listener(config.server.socket_path) as listener:
        with pytest.raises(ConnectionFailure):
            await UnixClient.connect(
                client_settings(config), expected_adapter_uid=os.geteuid()
            )
        with pytest.raises(BlockingIOError):
            listener.accept()


@pytest.mark.asyncio
async def test_client_sends_no_hello_if_the_path_changes_after_connect(
    config: AdapterConfig,
) -> None:
    path = Path(config.server.socket_path)
    with bound_listener(str(path)) as listener:
        replacement: BoundSocket | None = None

        def move_entry(sock: socket.socket) -> Peer:
            nonlocal replacement
            path.rename(path.with_name("old"))
            replacement = BoundSocket(str(path), 0o600, None, 1)
            return expected_adapter(sock)

        try:
            with pytest.raises(ConnectionFailure):
                await UnixClient.connect(
                    client_settings(config),
                    expected_adapter_uid=os.geteuid(),
                    peer_reader=move_entry,
                )
            assert replacement is not None
            async with asyncio.timeout(1):
                sock, _ = await asyncio.get_running_loop().sock_accept(listener)
                with sock:
                    assert await asyncio.get_running_loop().sock_recv(sock, 4096) == b""
        finally:
            if replacement is not None:
                replacement.close()
