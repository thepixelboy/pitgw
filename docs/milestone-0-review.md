# Milestone 0 specification review follow-up

The MIT notice and GitHub Private Vulnerability Reporting method were
approved in Milestone 0. Enable private reporting when the public
repository is created.

## Resolved in Phase 1B

| Topic | Decision |
|---|---|
| Compatibility target and IPC | Pi 1.8.0 static research supports design. The [versioned gateway protocol](protocol.md) uses typed operations and keeps native metadata separate. |
| RPC policies and shell scope | [Every mode enforces mandatory invariants](rpc-policy.md). Unrestricted covers supported PiTGW capabilities. PiTGW launches children directly. Direct bash RPC is deferred beyond MVP. |
| Prompt interpretation | Only the [conversation profile](rpc-policy.md#deterministic-conversation-input) is supported. It preserves accepted text and requires a trusted compatible extension and tool profile. |
| Concurrency and ownership | One slot per user is mandatory. The [session lifecycle](session-lifecycle.md) defines bounded cancellation, generation tracking, exact restoration and crash reconciliation. |
| Peer and CLI configuration | [Peer authorization](configuration.md#51-socket-server-settings) resolves configured account names to Linux UIDs separately from deployment identity. [CLI clear options](configuration.md#72-rpc-adapter-arguments) replace lists explicitly. |

## Phase 1B review amendments

| Item | Resolution |
|---|---|
| M1B-01 | `per_operation` is the only MVP process strategy. Reserve and reject `persistent`. Existing per-operation deadlines replace the idle timeout. |
| M1B-02 | The existing `new_session` operation can explicitly abandon an unusable owned transcript after cleanup and execution are reconciled. It starts with fresh storage and preserves prior evidence. |
| M1B-03 | Successful execution and Telegram delivery are separate outcomes. Reconnect recovers only available terminal metadata. Missing metadata means the outcome is unknown. A lost acknowledgement or response never triggers automatic replay. |

## Outstanding verification

| Milestone | Required evidence |
|---|---|
| 1C · Protocol and configuration implementation | Test wire schemas, examples, limits, command permissions, input classification and configuration precedence using deterministic fixtures and a simulated Pi process. |
| 2 · RPC adapter | Before enabling each real Pi 1.8.0 capability, verify framing, request correlation, readiness, lifecycle, extension continuation, cancellation, owned restoration, transcript persistence and vetoes. Verify socket ownership, peer credentials and independent child/descendant cleanup on Linux under systemd and direct execution. Exercise explicit damaged-transcript replacement, cancellation and replacement crash boundaries. |
| 3 · Telegram gateway | Verify polling acknowledgement and persistent deduplication before gateway implementation. Test crash windows around durable recording, polling offset advancement and dispatch, including update-ID behavior after inactivity. Verify lost delivery with matching, superseded and absent terminal metadata. |
| 4–5 · Hardening and deployment validation | Verify wrapper and systemd credential delivery, measure startup, transcript restoration and extension initialization overhead, validate the proposed limits and test the full supported profile. Keep credentialed end-to-end testing outside public CI. |
| 6 · Release preparation | Review redistribution obligations, including LGPL requirements for a bundle containing the Telegram library, and generate the release SBOM. |
