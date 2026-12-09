# Gateway–adapter protocol v1

This contract covers the local connection between `pitgw` and `pitgw-rpc`.
Pi 1.8.0 is the initial target behind the adapter. See
[RPC policy](rpc-policy.md), [session lifecycle](session-lifecycle.md) and
[configuration](configuration.md). Pi's native wire format is independent
of this contract.

## Transport and identity

Use a Unix domain stream socket and strict UTF-8 JSON Lines. Each record is
one JSON object ending in LF. Accept one CR immediately before LF. Count
encoded bytes before LF, including that CR, against the frame limit.
Reject blank lines, BOMs, invalid UTF-8, surrogate escapes, duplicate keys
at any depth, non-finite numbers, trailing JSON values and incomplete
frames. Split only on LF. Schema fields are closed, JSON booleans are
distinct from integers, and an omitted field differs from a nullable field.

The adapter checks Linux `SO_PEERCRED` against its UID allowlist before
reading application data. The gateway checks the socket path and Linux
`SO_PEERCRED` against its configured adapter UID before sending any data,
including hello. Failed identity checks close the connection without a
protocol reply. A matching UID authenticates the peer account, with no
guarantee about the executable or the integrity of a same-UID process.
`user_id` is a gateway assertion about a
Telegram user already authorized for a private chat. It is an integer in
`1..9007199254740991`. A gateway trusted by the adapter can assert Telegram
identities, so the adapter cannot independently detect impersonation by a
compromised gateway. Use a protected socket parent and restrict write
access to trusted deployment identities. Connection privileges are fixed
for the lifetime of the authenticated socket.

## Handshake and identifiers

The client sends one bootstrap `hello` as its first record, within
`server.handshake_timeout_seconds` of acceptance. Its nonempty, unique
`versions` array has at most eight positive integers. The server selects
the highest common version or sends the bootstrap error and closes. v1
supports only version 1. Bootstrap records are limited to 4096 bytes and
have no application version field. After negotiation, every record
carries the selected `v`. Schema changes incompatible with v1 require a
new negotiated version. A runtime change in Pi does not change this
protocol version by itself.

```json
{"type":"hello","versions":[1]}
{"type":"hello_ok","version":1,"connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","max_frame_bytes":65536}
{"type":"hello_error","error":{"code":"unsupported_version"}}
```

| Identifier | Scope and semantics |
| --- | --- |
| `connection_id` | Adapter-issued UUID, unique across reconnects and restarts. Required on all post-handshake records. |
| `id` | Request sequence per connection, starting at 1 and incrementing by one. Maximum `9007199254740991`. The client opens a fresh connection before reuse. Responses echo it and can arrive out of order. |
| `user_id` | Asserted Telegram identity. Included and checked on every request, response and event. Session ownership is global across adapter connections for that user. |
| `operation_id` | Adapter-issued UUID for an accepted operation. Cancellation targets it and its admission session generation. |
| `session_generation` | Adapter-issued UUID for the current association, or null before the first association exists. A newly committed association gets a fresh UUID. Persistence promotion and exact restore retain the generation. Operation handles retain the admission generation, even when the operation creates a replacement. |
| `seq` | Per-operation event sequence on the admission connection, starting at 1 and incrementing by one. |
| Native identifiers | Child generation and native request IDs remain internal. Never copy client IDs or routing fields into native request payloads. |

UUID fields use lowercase hyphenated UUIDv4 strings. Compare identifiers
exactly. They identify objects and do not confer authorization.

## Requests and responses

Every request contains exactly `v, type, connection_id, id, user_id,
method, params`. `type` is `request`. Every response echoes
`v, connection_id, id, user_id`, uses `type: "response"` and contains
`ok` plus exactly one of `result` (when true) or `error` (when false).
Key order is irrelevant. Errors contain exactly `code`. Render messages
locally using the code. Pi errors, filesystem paths and diagnostic text
are excluded from the socket.

| Core method | Exact params | Success result |
| --- | --- | --- |
| `prompt` | `text`, valid under the conversation profile, and `expected_generation`, nullable | Operation admission. |
| `new_session` | `expected_generation`, nullable | Operation admission. Also supports eligible explicit replacement for `transcript_unusable`. |
| `status` | Empty object | Current operation state, session state, session generation, active operation and latest terminal summary. |
| `cancel` | `operation_id` and `session_generation` from the target admission, the latter nullable | `operation_id, session_generation, state` with state `cancelling`. It acknowledges a cancellation request. |

For a mutation, compare `expected_generation` with the current
association atomically with slot reservation. A mismatch returns
`stale_session`. Null matches only an absent association. An accepted
operation returns exactly `operation_id, session_generation, state` with
state `starting`. It records the adapter's admission, before native
dispatch and independent of Pi's prompt acknowledgement. Enqueue the
admission response before any event for that operation. Once admission
is committed, delivery failure is a disconnect, even if the gateway
received no response. For explicit damaged-session replacement, the
adapter rechecks the supplied generation, verified ownership, confirmed
cleanup and absence of unresolved execution when reserving the slot.
No recovery flag or filesystem path is accepted. Duplicate cancellation for the active matching
operation is accepted while cancelling. A request to cancel a different
or completed operation receives `stale_operation` when an operation ID
is supplied. With no active operation, the gateway can report that fact
using `status` without attempting cancellation.

`status` returns `state, session_state, session_generation,
recovery_reason, active, last` and optionally `model_label`. It reads adapter state and does not start Pi. `session_state`
is `provisional`, `persisted`, `recovery_required`, or null for an
absent association. `recovery_reason` is null or one of
`cleanup_unverified`, `ownership_unverified`, `interrupted_reconciling`
and `transcript_unusable`. The [recovery classification](session-lifecycle.md#recovery-classification-and-explicit-replacement)
defines precedence and admission. Only the last reason permits explicit
replacement while the session needs recovery. `active` and `last` are nullable. Active fields are
`operation_id, session_generation, origin_connection_id, origin_id`.
The last terminal summary has those fields plus `outcome, reason,
result_generation`, with the same meanings as the terminal event.
Optionally the result can include `model_label`, a bounded,
administrator-approved public label. Otherwise the field is omitted.
Status never returns prompts or answer text. State and outcomes are
defined in [session lifecycle](session-lifecycle.md).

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

The `new_session` example illustrates rejection while the previous
operation holds the slot. When accepted it uses the same admission result
as `prompt`.

The only additional v1 method is `thinking_levels`. Its params are an
empty object. It returns `{"levels":[...]}` where each item is one of
`off, minimal, low, medium, high, xhigh, max`. It reads a verified snapshot
for the current owned generation and does not start Pi or reserve an
operation. If no snapshot is available, return `unavailable`. The
snapshot is invalidated on model or session change, recovery or restart.
When this capability is enabled, the adapter can collect it on an already
owned child through a correlated native read after verifying the model,
before shutdown. Publish it only after successful reconciliation and
bind it to the resulting association and verified selection. Return
`forbidden` when policy denies this method. The gateway exposes no
Telegram command for it.

```json
{"v":1,"type":"request","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":5,"user_id":123,"method":"thinking_levels","params":{}}
{"v":1,"type":"response","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","id":5,"user_id":123,"ok":true,"result":{"levels":["off","low","medium"]}}
```

## Events

Events carry exactly `v, type, connection_id, event, request_id, user_id,
operation_id, session_generation, seq, data`. `type` is `event`.
`request_id` is the admission request ID. `session_generation` is the
admission generation. A gateway validates every event against its
admission mapping and the next sequence. It delivers only to the
originating authorized private chat. `operation_state` reports state
changes after admission and carries `{"state":"..."}`. The adapter may
coalesce intermediate state changes before enqueueing. `operation_finished`
is the last event and carries `outcome, reason, result_generation`.
`result_generation` is the current association generation after
reconciliation or null if absent. A successful prompt also carries
`text`, the bounded completed assistant text. A successful session
replacement and every other outcome omit `text`. Events expose no raw
native records and no partial text. Persist the terminal summary before
enqueueing its event.

```json
{"v":1,"type":"event","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","event":"operation_state","request_id":2,"user_id":123,"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null,"seq":1,"data":{"state":"cancelling"}}
{"v":1,"type":"event","connection_id":"57e2df58-7fbe-41c5-9185-8774dfc45bd0","event":"operation_finished","request_id":2,"user_id":123,"operation_id":"98f2f258-144d-4987-9680-6a020e376d42","session_generation":null,"seq":2,"data":{"outcome":"cancelled","reason":"cancel_requested","result_generation":"37a75f44-ee2f-4efb-99d1-bc31c32ae946"}}
```

A separate successful prompt on a different connection can finish with
this event after its admission response:

```json
{"v":1,"type":"event","connection_id":"c9ac83ea-0f65-45c6-a037-af12e15932e4","event":"operation_finished","request_id":1,"user_id":123,"operation_id":"5c663c87-73ea-466c-9a15-fca1a6c58d5b","session_generation":"37a75f44-ee2f-4efb-99d1-bc31c32ae946","seq":1,"data":{"outcome":"succeeded","reason":null,"result_generation":"37a75f44-ee2f-4efb-99d1-bc31c32ae946","text":"The checks passed."}}
```

## Errors, limits and recovery

| Response error | Meaning |
| --- | --- |
| `invalid_request` | Valid envelope, invalid method parameters or unsupported conversation input. |
| `unknown_method` | Method is outside the v1 registry. |
| `forbidden` | The authenticated request fails policy or ownership verification. Use a generic response for hidden resources. A cancel lookup is scoped to the asserted user and reveals no foreign operation metadata. |
| `busy` | The user slot is occupied. No new operation was queued. |
| `capacity` | Admission or IPC capacity is exhausted. No new operation was accepted. |
| `stale_session`, `stale_operation` | The caller's owned generation or operation precondition is stale. |
| `recovery_required` | Session or child reconciliation prevents admission. |
| `unavailable` | Required profile, snapshot or service state is unavailable. |
| `internal_error` | The request failed before admission or a read-only request failed. When mutation admission is committed or uncertain, close the connection on failure and let the gateway use status. |

Reject malformed framing, envelopes, unknown top-level record kinds,
unexpected directions, stale connection IDs, version mismatches, and
duplicate or skipped request IDs by closing the connection without
echoing the record. Close on an unexpected response or event at the
gateway. Report well-formed requests with invalid method parameters via
the response error table. Never attempt stream resynchronization after a
framing failure.

The adapter advertises `limits.max_ipc_frame_bytes` in the handshake.
Local limits may be lower, in which case receiving peers fail closed
rather than renegotiating midstream. Bound JSON nesting at 32 levels
(count the root object as one), incomplete-read time by
`limits.response_timeout_seconds` from the first byte of a partial
post-handshake record, and live requests per connection by
`server.max_inflight_requests`. Bound the outgoing buffer by
`server.max_write_buffer_bytes`, counting LF. Use bounded writes and
`limits.response_timeout_seconds` for a stalled writer. If saturated,
reject a well-formed request with `capacity` when there is space for the
error. Otherwise close. Saturation is connection-local. Disconnected
writers release their queues. A connection with unfinished request
handlers counts against capacity until those handlers terminate. The
per-user slot remains supervised regardless of delivery.

Verify the serialized native request against `max_request_bytes` before
dispatch. Enforce `max_event_bytes` per native stdout record and
`max_operation_output_bytes` across raw native stdout attributable or
potentially attributable to one operation, from child startup or probe
through shutdown. Count UTF-8 bytes before LF, including CR. Attributable
completed text is also limited by `max_response_text_bytes` and the
serialized IPC frame limit. On overflow, discard answer text and use
the lifecycle's bounded termination and outcome rules. Drain stderr
separately with bounded diagnostic storage. Raw Pi records never become
IPC events.

## Lost acknowledgements and response delivery

An admitted operation may complete after a gateway disconnect. A socket
disconnect does not cancel or replay admitted work. The adapter
supervises it until terminal under its own deadlines. No event replay or
reattachment is supported. A reconnect negotiates a fresh connection and
uses `status` to reconcile, with the origin IDs when admission was
uncertain. It may cancel a currently active matching operation after
normal authorization. It must not resend a prior mutating request to
recover delivery, including a request whose acknowledgement was lost.
The gateway's durable Telegram update deduplication remains necessary
across connections and gateway restarts.

On adapter restart, treat any recorded unfinished operation as interrupted
or uncertain, reconcile its child and session, and expose its terminal
metadata through status. Latest terminal metadata is bounded to one
summary per user, so absence of a match does not establish that work
never ran. Answer text is never persisted for IPC redelivery. A successful
operation may have no successful Telegram delivery, even if the gateway
received the terminal event before disconnecting. A reconnect recovers
only available metadata through status. It cannot retrieve the original
answer text. If status matches an active operation, report that it is
still in progress and do not resubmit it.

When status matches the originating operation and confirms success but
the response is unavailable locally, tell the user that execution
completed and the response could not be recovered. If Telegram delivery
cannot be established, say so without claiming the operation failed or
the user never received it. If matching metadata reports failure,
cancellation, interruption or uncertainty, relay that known outcome.
If no matching active operation or terminal metadata remains, describe
the outcome as unknown and explain that response text is unavailable.
Never substitute another operation's metadata or response, and never
replay a prompt to recover a lost acknowledgement or response.
