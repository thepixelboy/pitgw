"""Exercise the IPC boundary, including the approved wire examples."""

import re
from pathlib import Path
from typing import cast

import pytest

from pitgw.protocol.correlation import OperationEvents, RequestSequence
from pitgw.protocol.framing import (
    FrameReader,
    ProtocolError,
    decode_frame,
    encode_frame,
)
from pitgw.protocol.schema import (
    Admission,
    Request,
    RequestError,
    negotiate,
    parse_event,
    parse_hello,
    parse_hello_reply,
    parse_request,
    parse_request_route,
    parse_response,
)

CID = "57e2df58-7fbe-41c5-9185-8774dfc45bd0"
OP = "98f2f258-144d-4987-9680-6a020e376d42"


def request() -> dict[str, object]:
    return {
        "v": 1,
        "type": "request",
        "connection_id": CID,
        "id": 1,
        "user_id": 123,
        "method": "prompt",
        "params": {"text": "é 🌍", "expected_generation": None},
    }


def terminal() -> dict[str, object]:
    return {
        "v": 1,
        "type": "event",
        "connection_id": CID,
        "user_id": 123,
        "request_id": 1,
        "operation_id": OP,
        "session_generation": None,
        "seq": 1,
        "event": "operation_finished",
        "data": {
            "outcome": "succeeded",
            "reason": None,
            "result_generation": None,
            "text": "Synthetic answer.",
        },
    }


@pytest.mark.parametrize(
    "record",
    [
        b"{}",
        b"{}\n{}\n",
        b"\n",
        b"[]\n",
        b"\xef\xbb\xbf{}\n",
        b'{"a":"\xff"}\n',
        b'{"a":NaN}\n',
        b'{"a":-Infinity}\n',
        b'{"a":1e999}\n',
        b'{"a":{"k":1,"k":2}}\n',
        b'{"k":1,"\\u006b":2}\n',
        b'{"a":"\\ud800"}\n',
        b'{"a":"\\ud83d\\ude00"}\n',
        b"{}x\n",
    ],
)
def test_rejects_invalid_frame(record: bytes) -> None:
    with pytest.raises(ProtocolError):
        decode_frame(record, 4096)


@pytest.mark.parametrize(
    "value", [{1: 1}, {"a": "\udc00"}, {"a": float("inf")}, {"a": (1,)}]
)
def test_encoder_rejects_non_wire_objects(value: object) -> None:
    with pytest.raises(ProtocolError):
        encode_frame(value, 4096)


def test_framing_byte_and_nesting_boundaries() -> None:
    value = {"s": "\u2028\r\n🌍", "escaped": r"\ud800"}
    encoded = encode_frame(value, 100)
    reader = FrameReader(len(encoded) - 1)
    decoded = [
        record for byte in encoded + b"{}\r\n" for record in reader.feed(bytes([byte]))
    ]
    assert decoded == [value, {}]
    reader.finish()
    with pytest.raises(ProtocolError):
        decode_frame(encoded, len(encoded) - 2)
    with pytest.raises(ProtocolError):
        encode_frame(value, len(encoded) - 2)
    assert decode_frame(b'{"x":' + b"[" * 31 + b"]" * 31 + b"}\n", 100)
    with pytest.raises(ProtocolError):
        decode_frame(b'{"x":' + b"[" * 32 + b"]" * 32 + b"}\n", 100)


def test_frame_reader_fails_permanently() -> None:
    reader = FrameReader(2)
    assert list(reader.feed(b"{}")) == []
    with pytest.raises(ProtocolError):
        list(reader.feed(b" "))
    with pytest.raises(ProtocolError):
        list(reader.feed(b"{}\n"))
    other = FrameReader(2)
    assert not list(other.feed(b"{"))
    with pytest.raises(ProtocolError):
        other.finish()


@pytest.mark.parametrize(
    "versions", [[], [True], [1, 1], [0], [1, "2"], list(range(1, 10))]
)
def test_invalid_hello(versions: list[object]) -> None:
    with pytest.raises(ProtocolError):
        parse_hello({"type": "hello", "versions": versions})


def test_version_and_handshake_limits() -> None:
    hello = parse_hello({"type": "hello", "versions": [3, 1]})
    assert negotiate(hello, CID, 4096)["type"] == "hello_ok"
    wrong = parse_hello({"type": "hello", "versions": [3]})
    assert negotiate(wrong, CID, 4096)["type"] == "hello_error"
    with pytest.raises(ProtocolError):
        negotiate(hello, CID, 4095)
    with pytest.raises(ProtocolError):
        parse_hello_reply(negotiate(hello, CID, 4096), wrong)


@pytest.mark.parametrize(
    "key,value",
    [
        ("id", True),
        ("user_id", 0),
        ("id", 9007199254740992),
        ("connection_id", CID.upper()),
        ("connection_id", OP.replace("-4", "-5", 1)),
        ("v", 1.0),
        ("type", "event"),
        ("version", 1),
    ],
)
def test_invalid_envelope_is_not_correlatable(key: str, value: object) -> None:
    with pytest.raises(ProtocolError) as err:
        parse_request(request() | {key: value}, max_prompt_bytes=64)
    assert not isinstance(err.value, RequestError)


@pytest.mark.parametrize(
    "extra,code",
    [
        ({"method": "bash"}, "unknown_method"),
        ({"params": {"text": "/help", "expected_generation": None}}, "invalid_request"),
        (
            {"params": {"text": "x", "expected_generation": None, "images": []}},
            "invalid_request",
        ),
        ({"params": {"text": "x"}}, "invalid_request"),
        ({"params": {"text": "x", "expected_generation": ""}}, "invalid_request"),
        ({"params": []}, "invalid_request"),
        ({"method": "cancel", "params": {"operation_id": OP}}, "invalid_request"),
    ],
)
def test_invalid_parameters_preserve_verified_route(
    extra: dict[str, object], code: str
) -> None:
    with pytest.raises(RequestError) as exc:
        parse_request(request() | extra, max_prompt_bytes=64)
    assert exc.value.code == code
    assert exc.value.route == {"v": 1, "id": 1, "user_id": 123, "connection_id": CID}


def test_sequence_and_outcome_correlation() -> None:
    raw = request()
    route = parse_request_route(raw)
    sequence = RequestSequence(CID)
    sequence.accept(route)
    for bad in (raw, raw | {"id": 3}, raw | {"connection_id": OP, "id": 2}):
        with pytest.raises(ProtocolError):
            sequence.accept(parse_request_route(bad))
    sequence.accept(parse_request_route(raw | {"id": 2}))
    req = parse_request(raw, max_prompt_bytes=7)
    assert req["method"] == "prompt"
    admission: Admission = {
        "operation_id": OP,
        "session_generation": None,
        "state": "starting",
    }
    events = OperationEvents(req, admission)
    single = terminal()
    for bad in (
        single | {"user_id": 124},
        single | {"seq": 2},
        single | {"request_id": 2},
    ):
        with pytest.raises(ProtocolError):
            events.accept(bad, max_text_bytes=100)
    assert events.accept(single, max_text_bytes=100)["event"] == "operation_finished"
    with pytest.raises(ProtocolError):
        events.accept(single | {"seq": 2}, max_text_bytes=100)


@pytest.mark.parametrize(
    "data",
    [
        {"outcome": "failed", "reason": None, "result_generation": None},
        {
            "outcome": "failed",
            "reason": "native_failure",
            "result_generation": None,
            "text": "x",
        },
        {
            "outcome": "succeeded",
            "reason": None,
            "result_generation": None,
            "text": "xx",
        },
        {"outcome": "cancelled", "reason": "native_failure", "result_generation": None},
    ],
)
def test_invalid_terminal_payload(data: dict[str, object]) -> None:
    with pytest.raises(ProtocolError):
        parse_event(terminal() | {"data": data}, max_text_bytes=1)


def test_response_has_request_specific_shape() -> None:
    req = parse_request(request(), max_prompt_bytes=32)
    response = {
        "v": 1,
        "type": "response",
        "id": 1,
        "user_id": 123,
        "connection_id": CID,
        "ok": True,
        "result": {"operation_id": OP, "session_generation": None, "state": "starting"},
    }
    assert parse_response(response, req, max_text_bytes=32)["ok"]
    for bad in (
        response | {"id": 2},
        response | {"ok": 1},
        response | {"error": {}},
        response | {"result": {"levels": ["off"]}},
        response | {"user_id": 124},
    ):
        with pytest.raises(ProtocolError):
            parse_response(bad, req, max_text_bytes=32)


def test_approved_json_examples() -> None:
    content = (Path(__file__).resolve().parents[2] / "docs/protocol.md").read_text(
        encoding="utf-8"
    )
    examples = re.findall(r"^```json\n(.*?)^```$", content, re.M | re.S)
    pending: dict[tuple[object, object], Request] = {}
    count = 0
    for block in examples:
        for line in block.splitlines():
            wire = decode_frame(line.encode() + b"\n", 65536)
            assert decode_frame(encode_frame(wire, 65536), 65536) == wire
            match wire["type"]:
                case "request":
                    req = parse_request(wire, max_prompt_bytes=16384)
                    pending[(req["connection_id"], req["id"])] = req
                case "response":
                    parse_response(
                        wire,
                        pending[(wire["connection_id"], wire["id"])],
                        max_text_bytes=32768,
                    )
                case "event":
                    parse_event(wire, max_text_bytes=32768)
                case "hello":
                    parse_hello(wire)
                case "hello_ok":
                    parse_hello_reply(wire, {"type": "hello", "versions": [1]})
                case "hello_error":
                    parse_hello_reply(wire, {"type": "hello", "versions": [2]})
                case _:
                    pytest.fail("unknown or unverified example")
            count += 1
    assert count == 16


def test_new_session_terminal_cannot_include_text() -> None:
    req = parse_request(
        request() | {"method": "new_session", "params": {"expected_generation": None}},
        max_prompt_bytes=100,
    )
    assert req["method"] == "new_session"
    conn = OperationEvents(
        req, {"operation_id": OP, "session_generation": None, "state": "starting"}
    )
    with pytest.raises(ProtocolError):
        conn.accept(cast(object, terminal()), max_text_bytes=256)


def test_recovery_status_checks_nested_origin_and_generation() -> None:
    req = parse_request(
        request() | {"method": "status", "params": {}}, max_prompt_bytes=64
    )
    status = {
        "state": "failed",
        "session_state": "recovery_required",
        "session_generation": OP,
        "recovery_reason": "transcript_unusable",
        "active": None,
        "last": {
            "operation_id": OP,
            "session_generation": OP,
            "origin_id": 1,
            "origin_connection_id": CID,
            "outcome": "failed",
            "reason": "native_failure",
            "result_generation": OP,
        },
    }
    response = {
        "v": 1,
        "type": "response",
        "id": 1,
        "user_id": 123,
        "connection_id": CID,
        "ok": True,
    }
    assert parse_response(response | {"result": status}, req, max_text_bytes=64)["ok"]
    changes: tuple[dict[str, object], ...] = (
        {"session_generation": None},
        {"recovery_reason": "bogus"},
        {"state": "idle"},
        {"last": {}},
        {"model_label": "x" * 65},
    )
    for change in changes:
        with pytest.raises(ProtocolError):
            parse_response(
                response | {"result": status | change}, req, max_text_bytes=64
            )


def test_pending_responses_reject_replays_and_allow_out_of_order() -> None:
    from pitgw.protocol.correlation import PendingResponses

    one = parse_request(
        request() | {"method": "status", "params": {}}, max_prompt_bytes=64
    )
    two = parse_request(request() | {"id": 2}, max_prompt_bytes=64)
    pending = PendingResponses(CID, 2)
    pending.add(one)
    pending.add(two)
    with pytest.raises(ProtocolError, match="pending"):
        pending.add(two)
    failure = {
        "v": 1,
        "type": "response",
        "id": 2,
        "user_id": 123,
        "connection_id": CID,
        "ok": False,
        "error": {"code": "capacity"},
    }
    assert not pending.accept(failure, max_text_bytes=64)["ok"]
    for bad in (failure, failure | {"id": 1, "user_id": 987}, failure | {"id": True}):
        with pytest.raises(ProtocolError):
            pending.accept(bad, max_text_bytes=64)
    assert not pending.accept(failure | {"id": 1}, max_text_bytes=64)["ok"]


@pytest.mark.parametrize(
    "state,has_active,session_state,reason,valid",
    [
        ("idle", False, None, None, True),
        ("idle", False, "persisted", None, True),
        ("idle", True, "persisted", None, False),
        ("idle", False, "recovery_required", None, False),
        ("idle", False, None, "cleanup_unverified", False),
        ("starting", True, None, None, True),
        ("starting", True, "recovery_required", None, True),
        ("starting", False, None, None, False),
        ("running", True, "provisional", None, True),
        ("running", False, "persisted", None, False),
        ("settling", False, "persisted", None, False),
        ("cancelling", False, None, None, False),
        ("cancelling", True, "recovery_required", None, True),
        ("recovery", True, "persisted", "cleanup_unverified", True),
        ("recovery", False, None, "interrupted_reconciling", True),
        ("recovery", False, "recovery_required", "ownership_unverified", True),
        ("failed", False, "persisted", None, True),
        ("failed", True, None, "cleanup_unverified", True),
        ("failed", False, "recovery_required", "transcript_unusable", True),
        ("failed", True, "recovery_required", "transcript_unusable", False),
    ],
)
def test_status_snapshot_semantics(
    state: str,
    has_active: bool,
    session_state: str | None,
    reason: str | None,
    valid: bool,
) -> None:
    req = parse_request(
        request() | {"method": "status", "params": {}}, max_prompt_bytes=64
    )
    generation = OP if session_state else None
    status = {
        "state": state,
        "session_state": session_state,
        "session_generation": generation,
        "recovery_reason": reason,
        "last": None,
        "active": {
            "operation_id": OP,
            "session_generation": None,
            "origin_id": 1,
            "origin_connection_id": CID,
        }
        if has_active
        else None,
    }
    response = {
        "v": 1,
        "type": "response",
        "id": 1,
        "user_id": 123,
        "connection_id": CID,
        "ok": True,
        "result": status,
    }
    if valid:
        assert parse_response(response, req, max_text_bytes=64)["ok"]
    else:
        with pytest.raises(ProtocolError):
            parse_response(response, req, max_text_bytes=64)
