"""Closed v1 wire schemas, checked independently of sockets and admission."""

from typing import Literal, NotRequired, TypedDict, cast, get_args
from uuid import UUID

from pitgw.conversation import InputError, validate_prompt
from pitgw.policy import Method
from pitgw.protocol.framing import BOOTSTRAP_MAX_BYTES, VERSION, ProtocolError

MAX_IDENTIFIER = 9007199254740991
type State = Literal[
    "idle", "starting", "running", "settling", "cancelling", "recovery", "failed"
]
type SessionState = Literal["provisional", "persisted", "recovery_required"]
type RecoveryReason = Literal[
    "cleanup_unverified",
    "ownership_unverified",
    "interrupted_reconciling",
    "transcript_unusable",
]
type Outcome = Literal["succeeded", "failed", "cancelled", "interrupted", "uncertain"]
type OutcomeReason = Literal[
    "startup_failed",
    "preflight_rejected",
    "native_failure",
    "session_vetoed",
    "output_limit",
    "cancel_requested",
    "process_exit",
    "deadline_exceeded",
    "adapter_restart",
    "protocol_violation",
    "completion_unverified",
    "cancellation_unverified",
    "cleanup_unverified",
    "session_inconsistent",
    "replacement_unverified",
]
type ErrorCode = Literal[
    "invalid_request",
    "unknown_method",
    "forbidden",
    "busy",
    "capacity",
    "stale_session",
    "stale_operation",
    "recovery_required",
    "unavailable",
    "internal_error",
]
type ThinkingLevel = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]

_OUTCOME_REASONS: dict[str, set[str | None]] = {
    "succeeded": {None},
    "failed": {
        "startup_failed",
        "preflight_rejected",
        "native_failure",
        "session_vetoed",
        "output_limit",
    },
    "cancelled": {"cancel_requested"},
    "interrupted": {"process_exit", "deadline_exceeded", "adapter_restart"},
    "uncertain": {
        "protocol_violation",
        "completion_unverified",
        "cancellation_unverified",
        "cleanup_unverified",
        "session_inconsistent",
        "replacement_unverified",
        "adapter_restart",
    },
}


class Hello(TypedDict):
    type: Literal["hello"]
    versions: list[int]


class HelloOK(TypedDict):
    type: Literal["hello_ok"]
    version: Literal[1]
    connection_id: str
    max_frame_bytes: int


class UnsupportedVersion(TypedDict):
    code: Literal["unsupported_version"]


class HelloError(TypedDict):
    type: Literal["hello_error"]
    error: UnsupportedVersion


class Envelope(TypedDict):
    v: Literal[1]
    connection_id: str
    user_id: int


class RequestRoute(Envelope):
    id: int


class EmptyParams(TypedDict):
    pass


class NewSessionParams(TypedDict):
    expected_generation: str | None


class PromptParams(NewSessionParams):
    text: str


class CancelParams(TypedDict):
    operation_id: str
    session_generation: str | None


class PromptRequest(RequestRoute):
    type: Literal["request"]
    method: Literal["prompt"]
    params: PromptParams


class NewSessionRequest(RequestRoute):
    type: Literal["request"]
    method: Literal["new_session"]
    params: NewSessionParams


class StatusRequest(RequestRoute):
    type: Literal["request"]
    method: Literal["status"]
    params: EmptyParams


class CancelRequest(RequestRoute):
    type: Literal["request"]
    method: Literal["cancel"]
    params: CancelParams


class ThinkingLevelsRequest(RequestRoute):
    type: Literal["request"]
    method: Literal["thinking_levels"]
    params: EmptyParams


type Request = (
    PromptRequest
    | NewSessionRequest
    | StatusRequest
    | CancelRequest
    | ThinkingLevelsRequest
)


class OperationHandle(TypedDict):
    operation_id: str
    session_generation: str | None


class Admission(OperationHandle):
    state: Literal["starting"]


class CancelResult(OperationHandle):
    state: Literal["cancelling"]


class Origin(OperationHandle):
    origin_connection_id: str
    origin_id: int


class Terminal(TypedDict):
    outcome: Outcome
    reason: OutcomeReason | None
    result_generation: str | None


class TerminalSummary(Origin, Terminal):
    pass


class StatusResult(TypedDict):
    state: State
    session_state: SessionState | None
    session_generation: str | None
    recovery_reason: RecoveryReason | None
    active: Origin | None
    last: TerminalSummary | None
    model_label: NotRequired[str]


class ThinkingLevelsResult(TypedDict):
    levels: list[ThinkingLevel]


class SuccessResponse(RequestRoute):
    type: Literal["response"]
    ok: Literal[True]
    result: Admission | CancelResult | StatusResult | ThinkingLevelsResult


class ResponseError(TypedDict):
    code: ErrorCode


class ErrorResponse(RequestRoute):
    type: Literal["response"]
    ok: Literal[False]
    error: ResponseError


type Response = SuccessResponse | ErrorResponse


class EventEnvelope(Envelope, OperationHandle):
    type: Literal["event"]
    request_id: int
    seq: int


class StateData(TypedDict):
    state: State


class FinishedData(Terminal):
    text: NotRequired[str]


class OperationStateEvent(EventEnvelope):
    event: Literal["operation_state"]
    data: StateData


class OperationFinishedEvent(EventEnvelope):
    event: Literal["operation_finished"]
    data: FinishedData


type Event = OperationStateEvent | OperationFinishedEvent


class RequestError(ProtocolError):
    """A trusted envelope with an invalid method, eligible for a correlated error."""

    def __init__(self, code: ErrorCode, route: RequestRoute) -> None:
        super().__init__(code)
        self.code = code
        self.route = route


def _object(
    value: object, required: set[str], optional: frozenset[str] = frozenset()
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ProtocolError("expected an object")
    obj = cast(dict[str, object], value)
    if not required <= obj.keys() or obj.keys() - required - optional:
        raise ProtocolError("record has missing or unknown fields")
    return obj


def _integer(value: object, minimum: int, maximum: int | None = None) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < minimum
        or (maximum is not None and value > maximum)
    ):
        raise ProtocolError("invalid integer")
    return value


def _string(value: object, max_bytes: int | None = None) -> str:
    if not isinstance(value, str):
        raise ProtocolError("expected a string")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise ProtocolError("invalid Unicode in string") from None
    if max_bytes is not None and size > max_bytes:
        raise ProtocolError("string exceeds its byte limit")
    return value


def _uuid(value: object, *, nullable: bool = False) -> None:
    if nullable and value is None:
        return
    text = _string(value)
    try:
        parsed = UUID(text)
    except ValueError:
        raise ProtocolError("invalid UUID") from None
    if parsed.version != 4 or str(parsed) != text:
        raise ProtocolError("identifier must be a canonical UUIDv4")


def _version(value: object) -> None:
    if _integer(value, 1) != VERSION:
        raise ProtocolError("unsupported record version")


def _identity(obj: dict[str, object]) -> None:
    _version(obj["v"])
    _uuid(obj["connection_id"])
    _integer(obj["user_id"], 1, MAX_IDENTIFIER)


def parse_hello(value: object) -> Hello:
    """Validate the version offer before negotiation."""
    obj = _object(value, {"type", "versions"})
    versions = obj["versions"]
    if (
        obj["type"] != "hello"
        or not isinstance(versions, list)
        or not 1 <= len(versions) <= 8
    ):
        raise ProtocolError("invalid hello")
    numbers = [_integer(item, 1) for item in versions]
    if len(set(numbers)) != len(numbers):
        raise ProtocolError("hello versions must be unique")
    return cast(Hello, obj)


def negotiate(
    hello: Hello, connection_id: str, max_frame_bytes: int
) -> HelloOK | HelloError:
    """Select the supported version or return the bootstrap incompatibility error."""
    hello = parse_hello(hello)
    if VERSION not in hello["versions"]:
        return {"type": "hello_error", "error": {"code": "unsupported_version"}}
    return cast(
        HelloOK,
        parse_hello_reply(
            {
                "type": "hello_ok",
                "version": VERSION,
                "connection_id": connection_id,
                "max_frame_bytes": max_frame_bytes,
            },
            hello,
        ),
    )


def parse_hello_reply(value: object, offered: Hello) -> HelloOK | HelloError:
    """Validate the handshake result against the original version offer."""
    if isinstance(value, dict) and value.get("type") == "hello_error":
        obj = _object(value, {"type", "error"})
        error = _object(obj["error"], {"code"})
        if error["code"] != "unsupported_version" or VERSION in offered["versions"]:
            raise ProtocolError("unexpected hello error")
        return cast(HelloError, obj)
    obj = _object(value, {"type", "version", "connection_id", "max_frame_bytes"})
    _version(obj["version"])
    if obj["type"] != "hello_ok" or obj["version"] not in offered["versions"]:
        raise ProtocolError("unexpected hello reply")
    _uuid(obj["connection_id"])
    _integer(obj["max_frame_bytes"], BOOTSTRAP_MAX_BYTES)
    return cast(HelloOK, obj)


def _handle(obj: dict[str, object]) -> None:
    _uuid(obj["operation_id"])
    _uuid(obj["session_generation"], nullable=True)


def parse_request_route(value: object) -> RequestRoute:
    """Validate request routing before a connection checks sequence or sends errors."""
    obj = _object(
        value, {"v", "type", "connection_id", "id", "user_id", "method", "params"}
    )
    if obj["type"] != "request":
        raise ProtocolError("expected request")
    _identity(obj)
    _integer(obj["id"], 1, MAX_IDENTIFIER)
    _string(obj["method"])
    return cast(
        RequestRoute, {key: obj[key] for key in ("v", "connection_id", "id", "user_id")}
    )


def parse_request(value: object, *, max_prompt_bytes: int) -> Request:
    """Validate routing and the exact parameters for a typed v1 method."""
    route = parse_request_route(value)
    obj = cast(dict[str, object], value)
    try:
        method = Method(_string(obj["method"]))
    except ValueError:
        raise RequestError("unknown_method", route) from None
    try:
        if method in {Method.PROMPT, Method.NEW_SESSION}:
            fields = {"expected_generation"}
            if method is Method.PROMPT:
                fields.add("text")
            params = _object(obj["params"], fields)
            _uuid(params["expected_generation"], nullable=True)
            if method is Method.PROMPT:
                validate_prompt(_string(params["text"]), max_prompt_bytes)
        elif method is Method.CANCEL:
            _handle(_object(obj["params"], {"operation_id", "session_generation"}))
        else:
            _object(obj["params"], set())
    except (ProtocolError, InputError):
        raise RequestError("invalid_request", route) from None
    return cast(Request, obj)


def valid_outcome_reason(outcome: str, reason: str | None) -> bool:
    """Check the shared terminal outcome vocabulary."""
    return outcome in _OUTCOME_REASONS and reason in _OUTCOME_REASONS[outcome]


def _terminal(obj: dict[str, object]) -> None:
    outcome = _string(obj["outcome"])
    reason = obj["reason"]
    if reason is not None:
        reason = _string(reason)
    if not valid_outcome_reason(outcome, reason):
        raise ProtocolError("invalid outcome or reason")
    _uuid(obj["result_generation"], nullable=True)


def _status(value: object, max_text_bytes: int) -> None:
    fields = {
        "state",
        "session_state",
        "session_generation",
        "recovery_reason",
        "active",
        "last",
    }
    obj = _object(value, fields, frozenset({"model_label"}))
    if obj["state"] not in get_args(State.__value__):
        raise ProtocolError("invalid operation state")
    if obj["session_state"] is not None and obj["session_state"] not in get_args(
        SessionState.__value__
    ):
        raise ProtocolError("invalid session state")
    _uuid(obj["session_generation"], nullable=True)
    if (obj["session_state"] is None) != (obj["session_generation"] is None):
        raise ProtocolError("session identity is inconsistent")
    reason = obj["recovery_reason"]
    if reason is not None and reason not in get_args(RecoveryReason.__value__):
        raise ProtocolError("invalid recovery reason")
    state = obj["state"]
    active = obj["active"]
    if state == "idle" and (
        active is not None
        or reason is not None
        or obj["session_state"] == "recovery_required"
    ):
        raise ProtocolError(
            "idle status cannot have an active operation or unresolved recovery"
        )
    if state in ("starting", "running", "settling", "cancelling") and active is None:
        raise ProtocolError("operation state requires an active operation")
    if reason == "transcript_unusable" and (
        obj["session_state"] != "recovery_required"
        or obj["state"] != "failed"
        or obj["active"] is not None
    ):
        raise ProtocolError("unusable transcript status is inconsistent")
    if "model_label" in obj:
        _string(obj["model_label"], max_text_bytes)
    origin = {"operation_id", "session_generation", "origin_connection_id", "origin_id"}
    for kind in ("active", "last"):
        if obj[kind] is not None:
            data = _object(
                obj[kind],
                origin
                if kind == "active"
                else origin
                | {
                    "outcome",
                    "reason",
                    "result_generation",
                },
            )
            _handle(data)
            _uuid(data["origin_connection_id"])
            _integer(data["origin_id"], 1, MAX_IDENTIFIER)
            if kind == "last":
                _terminal(data)


def parse_response(value: object, request: Request, *, max_text_bytes: int) -> Response:
    """Correlate a response and validate its method-specific result."""
    fields = {"v", "type", "connection_id", "id", "user_id", "ok"}
    obj = _object(value, fields, frozenset({"result", "error"}))
    if obj["type"] != "response" or type(obj["ok"]) is not bool:
        raise ProtocolError("invalid response envelope")
    _identity(obj)
    _integer(obj["id"], 1, MAX_IDENTIFIER)
    if any(obj[key] != request[key] for key in ("connection_id", "id", "user_id")):
        raise ProtocolError("response route does not match request")
    if obj["ok"] is False:
        if "result" in obj or "error" not in obj:
            raise ProtocolError("invalid error response")
        error = _object(obj["error"], {"code"})
        if error["code"] not in get_args(ErrorCode.__value__):
            raise ProtocolError("unknown error code")
        return cast(ErrorResponse, obj)
    if "error" in obj or "result" not in obj:
        raise ProtocolError("invalid success response")
    method = request["method"]
    if method == "status":
        _status(obj["result"], max_text_bytes)
    elif method == "thinking_levels":
        result = _object(obj["result"], {"levels"})
        levels = result["levels"]
        if not isinstance(levels, list) or any(
            level not in get_args(ThinkingLevel.__value__) for level in levels
        ):
            raise ProtocolError("invalid thinking levels")
    else:
        handle = _object(obj["result"], {"operation_id", "session_generation", "state"})
        _handle(handle)
        if request["method"] == "cancel":
            if handle["state"] != "cancelling" or any(
                handle[key] != request["params"][key]
                for key in (
                    "operation_id",
                    "session_generation",
                )
            ):
                raise ProtocolError("cancel result does not match target")
        elif request["method"] in {"prompt", "new_session"} and (
            handle["state"] != "starting"
            or handle["session_generation"] != request["params"]["expected_generation"]
        ):
            raise ProtocolError("admission does not match expected generation")
    return cast(SuccessResponse, obj)


def parse_event(value: object, *, max_text_bytes: int) -> Event:
    """Validate event structure before checking its admission and sequence."""
    obj = _object(
        value,
        {
            "v",
            "type",
            "connection_id",
            "user_id",
            "event",
            "request_id",
            "operation_id",
            "session_generation",
            "seq",
            "data",
        },
    )
    if obj["type"] != "event":
        raise ProtocolError("expected event")
    _identity(obj)
    _handle(obj)
    _integer(obj["request_id"], 1, MAX_IDENTIFIER)
    _integer(obj["seq"], 1)
    if obj["event"] == "operation_state":
        state = _object(obj["data"], {"state"})
        if state["state"] not in get_args(State.__value__):
            raise ProtocolError("invalid operation state")
    elif obj["event"] == "operation_finished":
        data = _object(
            obj["data"], {"outcome", "reason", "result_generation"}, frozenset({"text"})
        )
        _terminal(data)
        if "text" in data:
            if data["outcome"] != "succeeded":
                raise ProtocolError("unsuccessful operation cannot carry answer text")
            _string(data["text"], max_text_bytes)
    else:
        raise ProtocolError("unknown event")
    return cast(Event, obj)
