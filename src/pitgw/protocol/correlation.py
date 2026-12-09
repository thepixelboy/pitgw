"""Transport-independent request numbering and operation correlation."""

from pitgw.protocol.framing import ProtocolError
from pitgw.protocol.schema import (
    Admission,
    Event,
    NewSessionRequest,
    PromptRequest,
    Request,
    RequestRoute,
    Response,
    parse_event,
    parse_response,
)


class RequestSequence:
    """Track the next request number for one negotiated connection."""

    def __init__(self, connection_id: str) -> None:
        self.connection_id = connection_id
        self._next = 1

    def accept(self, route: RequestRoute) -> None:
        """Consume a request number even when the parameters are invalid."""
        if route["connection_id"] != self.connection_id or route["id"] != self._next:
            raise ProtocolError("unexpected request connection or number")
        self._next += 1


class OperationEvents:
    """Correlate validated events to a single admission and terminal boundary."""

    def __init__(
        self, request: PromptRequest | NewSessionRequest, admission: Admission
    ) -> None:
        self._connection = request["connection_id"]
        self._request_id = request["id"]
        self._user = request["user_id"]
        self._operation = admission["operation_id"]
        self._generation = admission["session_generation"]
        self._expects_text = request["method"] == "prompt"
        self._next = 1
        self._finished = False

    def accept(self, value: object, *, max_text_bytes: int) -> Event:
        """Require matching routing, ordered sequences and one terminal event."""
        event = parse_event(value, max_text_bytes=max_text_bytes)
        self.accept_event(event)
        return event

    def accept_event(self, event: Event) -> None:
        """Correlate an event whose envelope has already been validated."""
        if (
            self._finished
            or event["connection_id"] != self._connection
            or event["user_id"] != self._user
            or event["operation_id"] != self._operation
            or event["session_generation"] != self._generation
            or event["request_id"] != self._request_id
            or event["seq"] != self._next
        ):
            raise ProtocolError("event does not match active admission or sequence")
        if event["event"] == "operation_finished":
            data = event["data"]
            expects_text = self._expects_text and data["outcome"] == "succeeded"
            if ("text" in data) != expects_text:
                raise ProtocolError("terminal result does not match admission")
            self._finished = True
        self._next += 1


class PendingResponses:
    """Bound and correlate outstanding replies on a single connection."""

    def __init__(self, connection_id: str, max_pending: int) -> None:
        self._sequence = RequestSequence(connection_id)
        self._max_pending = max_pending
        self._requests: dict[int, Request] = {}

    def add(self, request: Request) -> None:
        """Register a validated request before sending it."""
        if len(self._requests) >= self._max_pending:
            raise ProtocolError("too many pending responses")
        self._sequence.accept(request)
        self._requests[request["id"]] = request

    def accept(self, value: object, *, max_text_bytes: int) -> Response:
        """Complete a pending request once, allowing out-of-order replies."""
        if not isinstance(value, dict) or type(number := value.get("id")) is not int:
            raise ProtocolError("response lacks a request number")
        request = self._requests.get(number)
        if request is None:
            raise ProtocolError("response has no pending request")
        response = parse_response(value, request, max_text_bytes=max_text_bytes)
        del self._requests[number]
        return response
