# PiTGW — Architecture

## 1. Overview

PiTGW (Pi Telegram Gateway) is a lightweight, self-hosted gateway that connects Telegram users to Pi Agent through its native RPC interface.

PiTGW is independent of LLM providers, models, MCP servers, Pi extensions, and deployment-specific configurations.

The initial target platform is Linux.

## 2. System architecture

PiTGW consists of two independently executable components distributed within a single Python package:

- `pitgw`: Telegram gateway.
- `pitgw-rpc`: Pi RPC adapter and process supervisor.

```text
                  Telegram Bot API
                         |
                       HTTPS
                         |
                  +-------------+
                  |    pitgw    |
                  +-------------+
                         |
                  Unix domain socket
                     UTF-8 JSONL
                         |
                  +-------------+
                  |  pitgw-rpc  |
                  +-------------+
                         |
                    stdin/stdout
                         |
                  +-------------+
                  |  Pi Agent   |
                  +-------------+
```

Both components must support execution under separate operating system identities.

No inbound TCP ports, HTTP servers, external databases, or message brokers are required.

## 3. Component responsibilities

### 3.1 Telegram gateway

The `pitgw` component is responsible for:

- Telegram Bot API communication.
- Long polling.
- Telegram user authorization.
- Private chat validation.
- Command handling.
- Message classification and preservation of accepted text.
- Response formatting and splitting.
- Typing indicators.
- Per-user rate limiting.
- Telegram update deduplication.
- Routing requests and responses.
- RPC client connection management.

The gateway owns the Telegram bot token.

It must not launch Pi directly or require access to Pi credentials, configuration files, or conversation history.

### 3.2 RPC adapter

The `pitgw-rpc` component is responsible for:

- Unix socket lifecycle.
- Mutual local peer authentication.
- RPC message validation.
- RPC policy enforcement.
- Pi subprocess creation.
- Process supervision.
- Session lifecycle management.
- Per-user session association.
- Request correlation.
- Event routing.
- Execution timeouts.
- Cancellation.
- Resource limits.
- Graceful shutdown and subprocess cleanup.

The adapter provides the execution environment required by Pi.

It must not require access to Telegram credentials or import Telegram-specific application modules.

## 4. Repository structure

```text
pitgw/
├── .github/
│   ├── workflows/
│   │   ├── ci.yml
│   │   └── release.yml
│   └── dependabot.yml
├── docs/
│   ├── architecture.md
│   ├── configuration.md
│   ├── deployment.md
│   ├── mvp.md
│   └── security.md
├── examples/
│   ├── config/
│   └── systemd/
├── src/
│   └── pitgw/
│       ├── gateway/
│       ├── rpc/
│       ├── protocol/
│       ├── config/
│       ├── security/
│       ├── storage/
│       ├── cli.py
│       └── __init__.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── fixtures/
├── .gitignore
├── AGENTS.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── SECURITY.md
├── LICENSE
├── README.md
├── pyproject.toml
└── uv.lock
```

This structure defines architectural boundaries rather than mandatory empty modules.

Modules and directories should be introduced when required by the implementation.

## 5. Module boundaries

### gateway

Telegram-specific application logic, command handlers, authorization, message processing, and RPC client integration.

### rpc

Unix socket server, Pi subprocess management, session management, RPC policy enforcement, and process supervision.

### protocol

Shared message models, serialization, validation, request correlation, and protocol definitions.

### config

Configuration loading, CLI overrides, defaults, and configuration validation.

### security

Shared security primitives, local authentication, RPC policies, and sensitive data handling.

### storage

SQLite-backed persistence, session associations, and update deduplication.

### cli

Independent command-line entry points for both executables.

Shared modules must not depend on Telegram gateway or RPC adapter implementation details.

The RPC adapter must not import Telegram-specific modules.

## 6. Interprocess communication

Communication between the gateway and the RPC adapter uses Unix domain stream sockets.

Messages are encoded as UTF-8 JSON Lines.

Both endpoints use Linux `SO_PEERCRED`. The adapter checks the gateway
UID against its allowlist before reading. The gateway checks the adapter
UID and protected socket path before sending hello.

The transport must support:

- Request identifiers.
- Response correlation.
- Asynchronous events.
- Explicit user-session routing.
- Structured errors.
- Bounded message sizes.
- Backpressure.
- Connection lifecycle management.
- Cancellation.

The [internal IPC protocol](protocol.md) defines versioned, typed gateway operations. The adapter builds native Pi requests from validated operations.

Gateway-specific routing and control metadata must remain separate from native Pi RPC payloads.

Routing metadata must never be forwarded to Pi as arbitrary RPC parameters.

The gateway's authenticated operating system identity and its asserted Telegram user identity are separate. The adapter owns request and operation correlation.

## 7. Pi RPC integration

Pi is launched as a subprocess using an administrator-configured executable and argument list.

PiTGW must launch subprocesses directly using structured argument vectors. Administrator-approved Pi tools may retain their configured shell capabilities.

Pi must run in its native RPC mode.

Communication channels:

- stdin: RPC commands.
- stdout: RPC responses and asynchronous events.
- stderr: diagnostic output.

All channels must be consumed without blocking the application event loop.

Diagnostic output must not be forwarded directly to Telegram.

The adapter must validate RPC requests before forwarding them to Pi.

The exact supported RPC commands, response schemas, asynchronous events, cancellation semantics, and session restoration mechanisms must be verified against the supported Pi versions.

PiTGW must not rely on undocumented behavior without explicit documentation and compatibility tests.

## 8. Session architecture

Every authorized Telegram user has an independent conversational session.

Shared conversational sessions are not supported.

```text
Telegram user A --> PiTGW --> Pi process A --> Session A
Telegram user B --> PiTGW --> Pi process B --> Session B
Telegram user C --> PiTGW --> Pi process C --> Session C
```

The MVP uses `per_operation`. Each admitted native operation gets a dedicated Pi subprocess for its user, started on demand and retired through bounded shutdown before the next operation. The [session lifecycle](session-lifecycle.md) governs restoration and reconciliation between children.

Conversation history remains managed by Pi.

PiTGW maintains the persistent association between Telegram users and their Pi sessions.

Session identifiers and filesystem paths must be managed internally.

Users must not be able to supply arbitrary session identifiers or filesystem paths through Telegram.

The RPC adapter is the authoritative owner of session associations.

## 9. Concurrency model

Both components use Python asyncio.

The concurrency model must support:

- Multiple authorized users.
- Independent Pi subprocesses.
- One active operation per user, enforced by the adapter as a mandatory invariant.
- Configurable global process limits.
- Independent cancellation.
- Asynchronous RPC event processing.
- Responsive Telegram command handling during agent execution.

Additional prompts received while a user has an active operation must be rejected with a clear status message.

Prompts must not be silently queued.

Cancellation and status requests must remain available while an agent operation is active.

Process capacity exhaustion must result in an explicit response rather than an unbounded queue.

## 10. Process lifecycle

The [session lifecycle](session-lifecycle.md) defines separate child and
operation state machines. A Pi child is tied to one admitted native
operation. The adapter retains the slot through validated terminal evidence,
bounded shutdown and storage reconciliation. Unconfirmed cleanup blocks
further admission. Process supervision manages launch, bounded shutdown
and containment evidence independently of socket and Telegram handling.
Session ownership checks stay with the adapter's session logic. The MVP
needs no process-strategy abstraction for future reuse. Persistent reuse
would require separate evidence and review.

The lifecycle implementation must prevent:

- Duplicate subprocess creation.
- Concurrent prompts within the same session.
- Orphaned subprocesses.
- Incorrect response routing.
- Unbounded resource consumption.
- Automatic replay of interrupted operations.

Cancellation must use Pi's supported RPC cancellation mechanism when available.

If cancellation fails, the adapter must terminate the affected subprocess using a bounded shutdown procedure.

The outcome of an interrupted operation must be treated as potentially unknown.

Cancellation does not guarantee rollback of completed tool actions.

The approved backend uses one delegated cgroups v2 leaf per
operation, atomic placement and a pidfd for the direct child. The
[Phase 2C.2 supervisor](process-supervisor.md) implements that
boundary. Native RPC and production operation coordination follow
in separate phases. Systemd can provision the delegation. Direct and
unprivileged LXC operation require the same verified guarantees.

## 11. Persistence

SQLite is used for lightweight local persistence.

Persistent information includes:

- Telegram user-to-session associations.
- Session lifecycle metadata where necessary.
- Telegram update deduplication state.

The gateway and RPC adapter must maintain separate persistence ownership.

The gateway must not require direct access to the adapter's session database.

Pi remains responsible for storing conversation history. The adapter can explicitly replace a damaged owned session after verifying ownership and cleanup, using fresh storage and preserving old evidence.

Persistence operations must be atomic where required and safe across application restarts.

Sensitive information must not be stored unnecessarily.

## 12. Failure handling

The architecture must tolerate:

- Telegram API connectivity failures.
- Unix socket disconnections.
- Gateway restarts.
- RPC adapter restarts.
- Pi subprocess crashes.
- Invalid RPC responses.
- Unexpected RPC events.
- Execution timeouts.
- Cancellation failures.
- Resource exhaustion.

Transport reconnection may be automatic.

Never automatically replay a prompt after interruption, a lost acknowledgement or lost delivery. Execution and Telegram delivery have separate outcomes. After reconnect, status can recover bounded terminal metadata only.

An interrupted operation must not be reported as successfully completed without confirmation.

Unknown or unsupported RPC events must not be forwarded blindly to Telegram.

## 13. Deployment

The recommended Linux deployment uses two independent systemd services.

Example service names:

- `pitgw.service`
- `pitgw-rpc.service`

Systemd is recommended but not required.

Both executables must support direct execution.

Deployment-specific usernames, groups, executable paths, working directories, credentials, socket paths, and session directories must be configurable.

Set each service's account in the launcher. Independently configure the
adapter's gateway allowlist and the gateway's expected adapter user.
Give the gateway traversal and socket access through the protected
runtime directory and its shared group. See the [Unix socket deployment guide](unix-transport.md).

Installed application code and executable files must not be writable by unprivileged service identities in a hardened deployment.

The gateway and adapter must not share credentials.

## 14. Technology stack

- Python 3.12+
- python-telegram-bot
- asyncio
- Unix domain sockets
- UTF-8 JSON Lines
- TOML
- argparse
- SQLite
- uv

Prefer standard library functionality.

Additional dependencies require documented justification.

## 15. Distribution

PiTGW is distributed as a single Python package with two console entry points.

Intended installation methods:

```bash
uv tool install pitgw
pipx install pitgw
pip install pitgw
```

Development environments use:

```bash
uv sync
```

The project is licensed under MIT.

## 16. Architectural limitations

The MVP provides conversational isolation, independent subprocesses, and independent session routing.

It does not provide operating system isolation between individual Telegram users.

Pi subprocesses running under the same operating system identity may share access to files, tools, credentials, and other system resources.

PiTGW is therefore intended for trusted authorized users rather than mutually untrusted tenants.

RPC restrictions do not replace Pi tool restrictions or operating system security controls.

## 17. Future extensions

The architecture should permit future extensions without implementing them prematurely:

- Attachments.
- Images.
- Voice messages.
- Streaming responses.
- Telegram group support.
- Per-user operating system isolation.
- Additional deployment models.

Multi-platform messaging gateways and web dashboards are outside the initial project scope.

## 18. Outstanding design verification

Phase 1B uses the tagged Pi 1.8.0 [research](pi-rpc-research.md) as its static design basis. Before enabling real Pi capabilities, verify:

- The deployed Pi version, wrapper and conversation profile.
- Native RPC command and event schemas required by each supported capability.
- Session creation and restoration behavior.
- Agent completion and cancellation semantics.
- Process termination behavior.
- Compatibility of deployment hardening with Pi and its extensions.

These items must be resolved through official documentation and integration tests rather than assumptions.
