# PiTGW — Configuration Specification

## 1. Configuration principles

PiTGW must be configurable without modifying its source code.

Configuration must remain independent of:

- Operating system usernames and groups.
- Installation methods.
- Filesystem layouts.
- LLM providers and models.
- Pi extensions and tools.
- MCP servers.
- Network configurations.
- Service managers.

The application must provide secure defaults without assuming deployment-specific identities, paths, or credentials.

All configuration examples are illustrative.

## 2. Configuration ownership

Each executable has its own configuration.

- `pitgw`: Telegram gateway configuration.
- `pitgw-rpc`: RPC adapter configuration.

The recommended system-wide configuration layout is:

```text
/etc/pitgw/
├── gateway.toml
└── rpc.toml
```

These paths are recommendations, not mandatory installation locations.

Each executable must support an explicitly selected configuration file.

```bash
pitgw --config /path/to/gateway.toml
pitgw-rpc --config /path/to/rpc.toml
```

The gateway must not require access to the adapter's configuration file.

The adapter must not require access to the gateway's configuration file.

## 3. Configuration precedence

Configuration values are resolved in the following order, from highest to lowest priority:

1. Explicit command-line arguments.
2. TOML configuration file.
3. Application defaults.

Credential resolution is handled separately.

CLI arguments that are not explicitly supplied must not override TOML values.

Lists must be replaced rather than implicitly merged.

Unknown configuration keys must be rejected.

Invalid configuration must prevent service startup.

Configuration errors must identify the affected setting without exposing sensitive values.

## 4. Gateway configuration

The following example illustrates a complete gateway configuration.

```toml
[telegram]
token_file = "/path/to/telegram-token"
allowed_user_ids = [123456789]
poll_timeout_seconds = 30

[rpc]
socket_path = "/path/to/pitgw.sock"
expected_adapter_user = "example-adapter-user"
connect_timeout_seconds = 5
response_timeout_seconds = 10

[storage]
database_path = "/path/to/gateway.sqlite3"

[limits]
rate_limit_messages = 10
rate_limit_window_seconds = 60
max_message_bytes = 16384

[logging]
level = "INFO"
```

The numeric Telegram identifier is illustrative and must be replaced by an actual authorized user identifier.

### 4.1 Telegram settings

| Setting | Default | Description |
|---|---|---|
| `token_file` | Required unless another supported credential source is configured | Protected Telegram bot token file |
| `allowed_user_ids` | `[]` | Authorized numeric Telegram user identifiers |
| `poll_timeout_seconds` | `30` | Telegram long polling timeout |

An empty allowlist denies access to all users.

Private chat enforcement is mandatory within the MVP and is not configurable.

Telegram usernames must not be used for authorization.

### 4.2 RPC client settings

| Setting | Default | Description |
|---|---|---|
| `socket_path` | Required | Unix socket location |
| `expected_adapter_user` | Required | Exact operating system account name of the expected adapter |
| `connect_timeout_seconds` | `5` | Socket connection timeout |
| `response_timeout_seconds` | `10` | Timeout for RPC command acknowledgements and synchronous responses |

Resolve `expected_adapter_user` at configuration load using the same account
lookup and validation as the adapter allowlist. Retain the resolved UID
until configuration is loaded again. Direct numeric UIDs and group-based
peer authorization are unsupported. Choose the actual service identity
separately through the launcher. Sanitized inspection shows the configured
account name and omits the resolved UID.

The socket parent must be owned by the expected adapter account and
protected against group and other write access. Ancestors must also
meet the [transport's ownership and permission checks](unix-transport.md#filesystem-requirements).
Inspection checks ancestry and any existing socket without connecting.
The gateway rechecks the endpoint when connecting and verifies the
adapter UID via Linux `SO_PEERCRED` before sending hello. An unsafe path,
missing socket, mismatched UID or unavailable credential check prevents
the connection from negotiating.

The RPC response timeout bounds IPC delivery. The agent operation has a separate execution timeout.

### 4.3 Gateway storage

| Setting | Default | Description |
|---|---|---|
| `database_path` | Required | Gateway-owned SQLite database |

The database stores gateway-specific state, including Telegram update deduplication information.

The gateway must not store Pi conversation history.

### 4.4 Gateway limits

| Setting | Default | Description |
|---|---|---|
| `rate_limit_messages` | `10` | Maximum accepted user messages per rate limit window |
| `rate_limit_window_seconds` | `60` | Rate limit window |
| `max_message_bytes` | `16384` | Maximum original incoming text size in UTF-8 bytes |

Rate limits must be enforced independently for each authorized user.

Rate limiting must not prevent an authorized user from cancelling an active operation.

Cancellation and status requests may have separate protective limits.

## 5. RPC adapter configuration

The following example illustrates a complete adapter configuration.

```toml
[server]
socket_path = "/path/to/pitgw.sock"
socket_mode = "0660"
socket_group = "example-ipc-group"
allowed_peer_users = ["example-gateway-user"]
max_connections = 1
max_inflight_requests = 32
max_write_buffer_bytes = 262144
handshake_timeout_seconds = 5

[pi]
executable = "/path/to/pi"
process_strategy = "per_operation"
args = []
working_directory = "/path/to/workspace"
session_directory = "/path/to/sessions"
inherit_environment = []

[security.rpc]
mode = "restricted"
additional_commands = []

[security.prompt]
profile = "conversation"

[storage]
database_path = "/path/to/rpc.sqlite3"

[limits]
max_active_processes = 3
max_request_bytes = 65536
max_event_bytes = 8388608
max_operation_output_bytes = 16777216
max_response_text_bytes = 32768
max_ipc_frame_bytes = 65536
startup_timeout_seconds = 30
response_timeout_seconds = 10
execution_timeout_seconds = 300
cancel_timeout_seconds = 10
shutdown_timeout_seconds = 10

[logging]
level = "INFO"
```

All paths, usernames, and group names are illustrative.

The Pi executable may be a native executable or an administrator-controlled wrapper.

### 5.1 Socket server settings

| Setting | Default | Description |
|---|---|---|
| `socket_path` | Required | Unix domain socket location |
| `socket_mode` | `"0660"` | Socket filesystem permissions |
| `socket_group` | Unset | Optional socket group |
| `allowed_peer_users` | `[]` | Authorized operating system usernames |
| `max_connections` | `1` | Maximum live or draining authenticated gateway connections, including handshakes |
| `max_inflight_requests` | `32` | Maximum outstanding requests per negotiated connection |
| `max_write_buffer_bytes` | `262144` | Maximum serialized output queued per connection, including LF |
| `handshake_timeout_seconds` | `5` | Maximum time to complete IPC negotiation |

`allowed_peer_users` accepts exact operating system account names only.
Resolve each via the Linux account database during validation and retain its
numeric UID for `SO_PEERCRED` checks until restart. Empty names, whitespace,
NUL, all-digit values, unknown accounts and duplicate resolved UIDs are invalid.
Direct numeric UID and group-based authorization are outside the MVP.
`socket_group` controls the filesystem permission gate only. Service
User/Group and process UID/GID selection belong to the launcher or service
manager and are independent of this application allowlist.

An empty peer allowlist must not authorize any connection.

The socket must never be accessible to arbitrary local users.

The adapter must verify the effective socket permissions after creation.

The configured service identity must have sufficient permissions to establish the requested socket ownership without privilege escalation.

### 5.2 Pi execution settings

| Setting | Default | Description |
|---|---|---|
| `executable` | Required | Absolute executable or wrapper path |
| `process_strategy` | `"per_operation"` | Fresh child for each native operation. The only accepted MVP value. |
| `args` | `[]` | Administrator-controlled extra arguments for the qualified Pi profile |
| `working_directory` | Required | Pi working directory |
| `session_directory` | Required | Adapter-managed session storage location |
| `inherit_environment` | `[]` | Additional environment variable names permitted for inheritance |

The reserved value `"persistent"` and all unknown strategy values fail
configuration validation. The MVP has no idle-process timeout. A
per-operation child is covered by startup, execution, cancellation and
shutdown deadlines and is never retained between operations.

PiTGW launches the absolute executable with a structured argument vector
and its configured absolute working directory. The adapter supplies
`--mode rpc`, `--session-dir` and any exact `--session` restore path.
Reserve mode, session and selection flags (`--mode`, `--session`,
`--session-id`, `--session-dir`, `--no-session`, `--continue`/`-c`,
`--resume`/`-r`, `--fork`, `--name`/`-n`) and reject their use in
`pi.args`. Also reject control flags that bypass RPC (including
`--print`/`-p`, `--help`/`-h`, `--version`/`-v`, `--export` and
`--list-models`), credential flags such as `--api-key`, positional and
`@file` arguments, and the `--` separator.

Validate extra arguments against a closed Pi 1.8.0 grammar. The MVP
accepts canonical long options with separate values only. Single-value
options are `--agent-dir`, `--tools`, `--exclude-tools` and
`--system-prompt`.
Repeatable options with values are `--extension`, `--skill`,
`--prompt-template` and `--append-system-prompt`. Switches are
`--no-extensions`, `--no-skills`, `--no-prompt-templates`,
`--no-context-files`, `--no-tools`, `--no-builtin-tools`, `--no-mcp`,
`--offline`, `--approve` and `--no-approve`. Reject unknown options,
duplicate nonrepeatable options, missing values and conflicts. The
`--approve` and `--no-approve` switches conflict. `--no-tools` conflicts
with `--tools`, `--exclude-tools` and `--no-builtin-tools`. Accept the
resource-disable switches with explicit resource paths where Pi 1.8.0
allows that combination. Values must be nonempty and must not start
with `-` or `@`. Require an absolute `--agent-dir` if supplied. Tool
and resource switches are administrator choices and PiTGW adds none
automatically. Configure provider/model selection and extension-specific
settings in the trusted Pi profile outside PiTGW.

Build the child environment from an empty map. Copy only present variables
whose names appear in `inherit_environment`, with ASCII names matching
`[A-Za-z_][A-Za-z0-9_]*` and no duplicates. Do not copy
`PI_CODING_AGENT_SESSION_DIR`, `PITGW_TELEGRAM_TOKEN` or gateway-owned
credentials, even when requested. An administrator may explicitly allow
adapter-side `CREDENTIALS_DIRECTORY` for a trusted wrapper and allow
runtime requirements such as `PATH`, `HOME`, locale and temp settings.
Any required missing input is a deployment error. Keep provider- and
tool-specific credential resolution in the Pi profile or administrator
wrapper, with no credential values in PiTGW configuration or argv.

The wrapper must preserve effective RPC arguments and the approved
working directory, pipes and lifecycle behavior. Static validation and
`--check-config` never execute the wrapper or Pi. Validate the installed
version and its profile separately before enabling real traffic.

Phase 2C.2 takes the delegated cgroup path, supervisor leaf, finite
task budget and protected qualification record through the internal
supervisor interface. Production operation wiring and its configuration
entry point follow later. Static inspection does not load policy, launch
a child, or qualify a deployment. See the [supervisor inputs](process-supervisor.md).

### 5.3 RPC security policy

| Setting | Default | Description |
|---|---|---|
| `mode` | `"restricted"` | RPC command authorization mode |
| `additional_commands` | `[]` | Additional permitted RPC commands in custom mode |

Supported modes:

- `restricted`
- `custom`
- `unrestricted`

Restricted mode:

```toml
[security.rpc]
mode = "restricted"
```

Custom mode:

```toml
[security.rpc]
mode = "custom"
additional_commands = ["get_available_thinking_levels"]
```

Unrestricted mode:

```toml
[security.rpc]
mode = "unrestricted"
```

The read-only example enables the typed IPC `thinking_levels` capability after runtime verification. It adds no Telegram command. The [RPC policy](rpc-policy.md) lists implemented capabilities and mandatory exclusions. Direct bash is deferred beyond the MVP.

A nonempty `additional_commands` list is valid only in custom mode. Entries must be unique native names classified as supported opt-ins for this PiTGW protocol version.

Unsupported commands and contradictory policy settings must prevent startup.

All modes retain mandatory authentication, structural validation, session ownership checks, resource limits, and credential protections.

Unrestricted mode must produce a startup warning.

RPC policy does not modify Pi's configured tools.

The separate `security.prompt.profile` setting defaults to
`"conversation"`. It is the only supported value. It requires a trusted
compatible Pi execution profile and enforces the
[conversation input rules](rpc-policy.md#deterministic-conversation-input).

### 5.4 Adapter storage

| Setting | Default | Description |
|---|---|---|
| `database_path` | Required | Adapter-owned SQLite database |

The adapter database stores persistent user-to-session associations and required lifecycle metadata.

The gateway must not require direct access to this database.

### 5.5 Adapter limits

| Setting | Default | Description |
|---|---|---|
| `max_active_processes` | `3` | Maximum simultaneous Pi subprocesses |
| `max_request_bytes` | `65536` | Maximum incoming JSONL request size |
| `max_event_bytes` | `8388608` | Maximum individual native Pi stdout record size |
| `max_operation_output_bytes` | `16777216` | Maximum aggregate native stdout bytes for one operation |
| `max_response_text_bytes` | `32768` | Maximum UTF-8 bytes of completed answer text |
| `max_ipc_frame_bytes` | `65536` | Maximum negotiated IPC frame bytes before LF |
| `startup_timeout_seconds` | `30` | Pi startup timeout |
| `response_timeout_seconds` | `10` | RPC command response timeout |
| `execution_timeout_seconds` | `300` | Maximum agent operation duration |
| `cancel_timeout_seconds` | `10` | Maximum graceful cancellation duration |
| `shutdown_timeout_seconds` | `10` | Grace period for adapter transport shutdown and for native process shutdown, applied separately |

These limits are initial engineering defaults and must be validated through integration and resource consumption tests.

Timeouts must be finite and positive. Counts and byte limits are positive
integers. Require `max_event_bytes <= max_operation_output_bytes`,
`max_ipc_frame_bytes >= 4096`, and `max_write_buffer_bytes` large enough
for one maximum IPC frame plus LF. The adapter must independently check
each serialized frame and its output budgets. See [IPC v1](protocol.md)
for byte accounting and backpressure.

The MVP must enforce one active agent operation per user.

Additional prompts must not be queued.

Interrupted prompts must not be automatically replayed.

These invariants are not configurable within the MVP.

## 6. Logging configuration

Both components support independent logging configuration.

```toml
[logging]
level = "INFO"
```

Supported logging levels:

- `DEBUG`
- `INFO`
- `WARNING`
- `ERROR`
- `CRITICAL`

The default is `INFO`.

Debug logging must not automatically enable raw conversation, credential, or RPC payload logging.

Sensitive information must remain protected at every logging level.

Logs should use standard error by default, allowing integration with systemd or alternative service managers.

## 7. Command-line interface

Both executables must provide:

```bash
--help
--version
--config PATH
--check-config
--show-config
--log-level LEVEL
```

### 7.1 Gateway arguments

| Argument | Configuration equivalent |
|---|---|
| `--token-file PATH` | `telegram.token_file` |
| `--allow-user ID` | `telegram.allowed_user_ids` |
| `--poll-timeout SECONDS` | `telegram.poll_timeout_seconds` |
| `--socket PATH` | `rpc.socket_path` |
| `--expected-adapter-user USER` | `rpc.expected_adapter_user` |
| `--connect-timeout SECONDS` | `rpc.connect_timeout_seconds` |
| `--response-timeout SECONDS` | `rpc.response_timeout_seconds` |
| `--database PATH` | `storage.database_path` |
| `--rate-limit-messages COUNT` | `limits.rate_limit_messages` |
| `--rate-limit-window SECONDS` | `limits.rate_limit_window_seconds` |
| `--max-message-bytes BYTES` | `limits.max_message_bytes` |

Example:

```bash
pitgw \
  --config /path/to/gateway.toml \
  --allow-user 123456789 \
  --log-level DEBUG
```

### 7.2 RPC adapter arguments

| Argument | Configuration equivalent |
|---|---|
| `--socket PATH` | `server.socket_path` |
| `--socket-mode MODE` | `server.socket_mode` |
| `--socket-group GROUP` | `server.socket_group` |
| `--allow-peer-user USER` | `server.allowed_peer_users` |
| `--max-connections COUNT` | `server.max_connections` |
| `--max-inflight-requests COUNT` | `server.max_inflight_requests` |
| `--max-write-buffer-bytes BYTES` | `server.max_write_buffer_bytes` |
| `--handshake-timeout SECONDS` | `server.handshake_timeout_seconds` |
| `--pi-executable PATH` | `pi.executable` |
| `--process-strategy STRATEGY` | `pi.process_strategy` |
| `--pi-arg ARG` | `pi.args` |
| `--working-directory PATH` | `pi.working_directory` |
| `--session-directory PATH` | `pi.session_directory` |
| `--inherit-env NAME` | `pi.inherit_environment` |
| `--rpc-mode MODE` | `security.rpc.mode` |
| `--prompt-profile PROFILE` | `security.prompt.profile` |
| `--allow-rpc-command COMMAND` | `security.rpc.additional_commands` |
| `--database PATH` | `storage.database_path` |
| `--max-active-processes COUNT` | `limits.max_active_processes` |
| `--max-request-bytes BYTES` | `limits.max_request_bytes` |
| `--max-event-bytes BYTES` | `limits.max_event_bytes` |
| `--max-operation-output-bytes BYTES` | `limits.max_operation_output_bytes` |
| `--max-response-text-bytes BYTES` | `limits.max_response_text_bytes` |
| `--max-ipc-frame-bytes BYTES` | `limits.max_ipc_frame_bytes` |
| `--startup-timeout SECONDS` | `limits.startup_timeout_seconds` |
| `--response-timeout SECONDS` | `limits.response_timeout_seconds` |
| `--execution-timeout SECONDS` | `limits.execution_timeout_seconds` |
| `--cancel-timeout SECONDS` | `limits.cancel_timeout_seconds` |
| `--shutdown-timeout SECONDS` | `limits.shutdown_timeout_seconds` |

Examples:

```bash
pitgw-rpc --rpc-mode restricted
```

```bash
pitgw-rpc \
  --config /path/to/rpc.toml \
  --rpc-mode custom \
  --allow-rpc-command get_available_thinking_levels
```

```bash
pitgw-rpc \
  --config /path/to/rpc.toml \
  --rpc-mode unrestricted
```

Arguments that accept lists must support repeated occurrences.

For example:

```bash
pitgw \
  --config /path/to/gateway.toml \
  --allow-user 123456789 \
  --allow-user 987654321
```

The resulting CLI list replaces the corresponding TOML list.

Use the corresponding no-value clear option to replace a TOML list
with an empty list. Clear and append flags for the same list are mutually
exclusive, independent of order. An absent append and clear flag leaves
the TOML value or application default in effect.

| List | Append option | Clear option |
|---|---|---|
| `telegram.allowed_user_ids` | `--allow-user` | `--clear-allowed-users` |
| `server.allowed_peer_users` | `--allow-peer-user` | `--clear-allowed-peer-users` |
| `pi.args` | `--pi-arg` | `--clear-pi-args` |
| `pi.inherit_environment` | `--inherit-env` | `--clear-inherit-environment` |
| `security.rpc.additional_commands` | `--allow-rpc-command` | `--clear-additional-commands` |

Pi arguments beginning with hyphens must be supported using unambiguous syntax:

```bash
pitgw-rpc \
  --config /path/to/rpc.toml \
  --pi-arg=--offline
```

The final Pi argument vector must be validated before process creation.

## 8. Credential configuration

Credential values must not be accepted through CLI arguments or TOML configuration.

The gateway must support protected token files and systemd credentials.

An optional environment-based token source may be supported for deployments without systemd.

The proposed environment variable is:

```text
PITGW_TELEGRAM_TOKEN
```

The proposed systemd credential name is:

```text
telegram-token
```

Systemd credentials must be resolved through the service-provided credential directory.

An explicitly configured token file must take precedence over implicit credential discovery.

When no token file is explicitly configured, systemd credentials take precedence over the environment variable.

A configured credential source that cannot be read or validated must cause startup failure rather than silent fallback.

The RPC adapter must remain independent of LLM and MCP credential formats.

Provider-specific credentials must be supplied through the administrator's Pi execution environment or wrapper.

Secrets must never appear in:

- CLI arguments.
- TOML files.
- Effective configuration output.
- Logs.
- Exception messages.
- Example configurations.

Credential paths may be configurable, but credential contents must remain protected.

## 9. Configuration inspection

### 9.1 Validation

```bash
pitgw --config /path/to/gateway.toml --check-config
pitgw-rpc --config /path/to/rpc.toml --check-config
```

Validation must:

- Parse the selected configuration.
- Apply CLI overrides.
- Resolve defaults.
- Validate required fields.
- Validate types and permitted values.
- Validate configured operating system identities.
- Check relevant filesystem and credential prerequisites.
- Report configuration errors safely.

Validation must not start Telegram polling, launch Pi, create sessions, or perform external API requests.

A successful validation returns exit code `0`.

Invalid configuration returns a non-zero exit code.

### 9.2 Effective configuration

```bash
pitgw --config /path/to/gateway.toml --show-config
pitgw-rpc --config /path/to/rpc.toml --show-config
```

Effective configuration output must:

- Reflect resolved defaults and overrides.
- Display the effective RPC security mode and prompt profile for the adapter.
- Exclude credential values.
- Redact potentially sensitive executable arguments and environment information.
- Avoid exposing raw secret-bearing configuration.

Inspection must not start either service.

## 10. Configuration lifecycle

Configuration is loaded and validated at startup.

The MVP does not support dynamic configuration reload.

Changes require an administrator-controlled restart.

Configuration must not be modified through Telegram, Pi tools, or RPC messages.

Deployment documentation must describe filesystem permissions that prevent unauthorized modification of configuration files.

## 11. Configuration examples

The repository must provide:

```text
examples/config/gateway.toml
examples/config/rpc.toml
examples/systemd/pitgw.service
examples/systemd/pitgw-rpc.service
```

Examples must:

- Use clearly identifiable placeholder values.
- Contain no real credentials.
- Avoid deployment-specific assumptions.
- Explain required administrator substitutions.
- Demonstrate separate operating system identities.
- Demonstrate protected credential delivery.
- Use restricted RPC mode by default.
- Document optional custom and unrestricted modes.

## 12. Configuration acceptance criteria

Configuration tests must verify:

- Secure defaults.
- Required field validation.
- Unknown key rejection.
- CLI precedence.
- List replacement and explicit clearing.
- Invalid configuration rejection.
- Credential source precedence.
- Missing credential handling.
- Credential redaction.
- Operating system identity resolution.
- RPC policy and process strategy validation. Reject the reserved strategy and obsolete idle-timeout settings.
- Resource limit validation.
- Safe handling of executable argument vectors.
- Configuration inspection without service startup.

## 13. Outstanding verification

The following details require verification before real Pi traffic or deployment:

- Runtime compatibility of the supported Pi 1.8.0 capabilities and prompt profile.
- Pi session directory and restoration arguments.
- Required environment variables for supported Pi execution environments.
- Systemd credential inheritance by Pi wrappers.
- Socket ownership and permission behavior.
- Suitable resource limits under realistic workloads.
- Argument and list-clearing conformance using deterministic configuration tests.

Any changes to this specification must be documented and reviewed before implementation.
