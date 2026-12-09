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
| `connect_timeout_seconds` | `5` | Socket connection timeout |
| `response_timeout_seconds` | `10` | Timeout for RPC command acknowledgements and synchronous responses |

The RPC response timeout must not be interpreted as the maximum duration of an agent operation.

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
| `max_message_bytes` | `16384` | Maximum normalized incoming text size in UTF-8 bytes |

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

[pi]
executable = "/path/to/pi"
args = ["--mode", "rpc"]
working_directory = "/path/to/workspace"
session_directory = "/path/to/sessions"
inherit_environment = []

[security.rpc]
mode = "restricted"
additional_commands = []

[storage]
database_path = "/path/to/rpc.sqlite3"

[limits]
max_active_processes = 3
max_request_bytes = 65536
max_event_bytes = 8388608
startup_timeout_seconds = 30
response_timeout_seconds = 10
execution_timeout_seconds = 300
cancel_timeout_seconds = 10
shutdown_timeout_seconds = 10
idle_timeout_seconds = 900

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
| `max_connections` | `1` | Maximum concurrent authenticated gateway connections |

Authorized operating system usernames must be resolved to numeric UIDs during configuration validation.

Unknown identities must prevent startup.

An empty peer allowlist must not authorize any connection.

The socket must never be accessible to arbitrary local users.

The adapter must verify the effective socket permissions after creation.

The configured service identity must have sufficient permissions to establish the requested socket ownership without privilege escalation.

### 5.2 Pi execution settings

| Setting | Default | Description |
|---|---|---|
| `executable` | Required | Absolute executable or wrapper path |
| `args` | `["--mode", "rpc"]` | Administrator-controlled argument vector |
| `working_directory` | Required | Pi working directory |
| `session_directory` | Required | Adapter-managed session storage location |
| `inherit_environment` | `[]` | Additional environment variable names permitted for inheritance |

Executable arguments must remain a structured list.

Shell command strings must not be accepted as executable arguments.

The adapter must ensure that Pi operates in RPC mode.

Session-related arguments must remain under adapter control.

The exact mechanism for enforcing RPC mode and supplying session paths must be verified against supported Pi versions.

Environment inheritance must use an explicit allowlist, supplemented by documented runtime requirements.

The adapter must support administrator-controlled wrappers and systemd credential delivery.

The configuration must not contain LLM or MCP credential values.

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
additional_commands = ["bash"]
```

Unrestricted mode:

```toml
[security.rpc]
mode = "unrestricted"
```

The `bash` command is illustrative and must be verified against the supported Pi RPC command catalogue.

Additional commands are only meaningful in custom mode.

Unsupported commands and contradictory policy settings must prevent startup.

All modes retain mandatory authentication, structural validation, session ownership checks, resource limits, and credential protections.

Unrestricted mode must produce a startup warning.

RPC policy does not modify Pi's configured tools.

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
| `max_event_bytes` | `8388608` | Maximum individual Pi RPC event size |
| `startup_timeout_seconds` | `30` | Pi startup timeout |
| `response_timeout_seconds` | `10` | RPC command response timeout |
| `execution_timeout_seconds` | `300` | Maximum agent operation duration |
| `cancel_timeout_seconds` | `10` | Maximum graceful cancellation duration |
| `shutdown_timeout_seconds` | `10` | Maximum graceful process shutdown duration |
| `idle_timeout_seconds` | `900` | Idle subprocess lifetime |

These limits are initial engineering defaults and must be validated through integration and resource consumption tests.

Timeouts and resource limits must use finite, positive values.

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
| `--pi-executable PATH` | `pi.executable` |
| `--pi-arg ARG` | `pi.args` |
| `--working-directory PATH` | `pi.working_directory` |
| `--session-directory PATH` | `pi.session_directory` |
| `--inherit-env NAME` | `pi.inherit_environment` |
| `--rpc-mode MODE` | `security.rpc.mode` |
| `--allow-rpc-command COMMAND` | `security.rpc.additional_commands` |
| `--database PATH` | `storage.database_path` |
| `--max-active-processes COUNT` | `limits.max_active_processes` |
| `--max-request-bytes BYTES` | `limits.max_request_bytes` |
| `--max-event-bytes BYTES` | `limits.max_event_bytes` |
| `--startup-timeout SECONDS` | `limits.startup_timeout_seconds` |
| `--response-timeout SECONDS` | `limits.response_timeout_seconds` |
| `--execution-timeout SECONDS` | `limits.execution_timeout_seconds` |
| `--cancel-timeout SECONDS` | `limits.cancel_timeout_seconds` |
| `--shutdown-timeout SECONDS` | `limits.shutdown_timeout_seconds` |
| `--idle-timeout SECONDS` | `limits.idle_timeout_seconds` |

Examples:

```bash
pitgw-rpc --rpc-mode restricted
```

```bash
pitgw-rpc \
  --config /path/to/rpc.toml \
  --rpc-mode custom \
  --allow-rpc-command bash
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

The CLI must provide an explicit mechanism to clear configurable lists.

Pi arguments beginning with hyphens must be supported using unambiguous syntax:

```bash
pitgw-rpc \
  --config /path/to/rpc.toml \
  --pi-arg=--mode \
  --pi-arg=rpc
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
- Display the effective RPC security mode.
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
- RPC policy validation.
- Resource limit validation.
- Safe handling of executable argument vectors.
- Configuration inspection without service startup.

## 13. Outstanding verification

The following details must be validated before the configuration interface is finalized:

- Supported Pi RPC command catalogue.
- Pi session directory and restoration arguments.
- Required environment variables for supported Pi execution environments.
- Systemd credential inheritance by Pi wrappers.
- Socket ownership and permission behavior.
- Suitable resource limits under realistic workloads.
- Final CLI argument naming and list-clearing syntax.

Any changes to this specification must be documented and reviewed before implementation.
