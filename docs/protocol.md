# Internal IPC v1

The gateway and adapter communicate over a local Unix stream socket. Both
check Linux peer credentials before hello. The adapter checks configured
gateway UIDs. The gateway checks the configured adapter UID. The gateway's
asserted numeric Telegram user ID is carried in application requests.

The transport uses bounded UTF-8 JSON Lines, exact JSON schemas, duplicate
key rejection, a timed version handshake and adapter-assigned connection
IDs. Request identifiers start at 1 and increase by 1. Responses correlate
to the original connection, user and request. An accepted mutation returns
an operation ID and generation. Its terminal event carries the same
routing fields and the operation ID, generation and event sequence. The
adapter may finish an operation after its originating connection closes.

Core requests are `status`, `prompt`, `cancel` and `new_session`. For the
authoritative wire shapes see [schema.py](../src/pitgw/protocol/schema.py).
Examples below use an illustrative connection ID. Each handshake reply represents a separate negotiation outcome.

```json
{"type":"hello","versions":[1]}
{"type":"hello_ok","version":1,"connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","max_frame_bytes":65536}
{"type":"hello_error","error":{"code":"unsupported_version"}}
```

```json
{"v":1,"type":"request","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":1,"user_id":123,"method":"status","params":{}}
{"v":1,"type":"response","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":1,"user_id":123,"ok":true,"result":{"state":"idle","session_state":null,"session_generation":null,"recovery_reason":null,"active":null,"last":null}}
{"v":1,"type":"request","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":2,"user_id":123,"method":"prompt","params":{"text":"Explain the test result.","expected_generation":null}}
{"v":1,"type":"response","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":2,"user_id":123,"ok":true,"result":{"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null,"state":"starting"}}
{"v":1,"type":"request","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":3,"user_id":123,"method":"cancel","params":{"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null}}
{"v":1,"type":"response","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":3,"user_id":123,"ok":true,"result":{"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null,"state":"cancelling"}}
{"v":1,"type":"request","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":4,"user_id":123,"method":"new_session","params":{"expected_generation":null}}
{"v":1,"type":"response","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":4,"user_id":123,"ok":false,"error":{"code":"busy"}}
```

```json
{"v":1,"type":"event","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","event":"operation_finished","request_id":2,"user_id":123,"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null,"seq":1,"data":{"outcome":"cancelled","reason":"cancel_requested","result_generation":"37a75f44-ee2f-4efb-99d1-bc31c32ae946"}}
```

Frames, outstanding requests, event buffers and writes are bounded.
Malformed framing, invalid routing and uncorrelated replies terminate the
connection. Unknown well-formed methods receive a structured error. There
is no stream resynchronization, mutation replay or response-text
redelivery. Use status after reconnect. See [Unix transport](unix-transport.md)
and [session lifecycle](session-lifecycle.md).
