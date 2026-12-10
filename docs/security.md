# PiTGW — Security Architecture and Threat Model

## 1. Security philosophy

PiTGW follows these security principles:

- Security by design.
- Secure by default.
- Least privilege.
- Defense in depth.
- Fail closed.
- Explicit authorization.
- Separation of responsibilities.
- Configurable security policies.
- Transparent security limitations.

PiTGW provides security mechanisms rather than imposing a mandatory usage policy.

Administrators must retain control over the capabilities available to their Pi Agent installation.

Enabling additional capabilities must not silently disable unrelated security controls.

## 2. Scope

This document defines the security requirements for:

- Telegram communication.
- User authentication and authorization.
- Local interprocess communication.
- RPC command validation.
- Subprocess execution.
- Session management.
- Credential handling.
- Configuration integrity.
- Resource protection.
- Logging and diagnostics.
- Software supply chain.
- Deployment hardening.

PiTGW does not replace the security mechanisms provided by Pi, its extensions, external tools, LLM providers, or the operating system.

## 3. Assets to protect

The following assets require protection:

- Telegram bot credentials.
- LLM provider credentials.
- MCP server credentials.
- Pi configuration.
- Conversation history.
- User-to-session associations.
- Authorization configuration.
- RPC security policies.
- Application code and executables.
- Persistent application state.
- Host filesystem and system resources.
- External services accessible through Pi tools.

## 4. Threat model

| Threat | Primary mitigation |
|---|---|
| Unauthorized Telegram access | Explicit numeric user allowlist |
| Unauthorized group access | Private chat enforcement |
| Unauthorized local RPC access | Unix socket permissions and peer credential validation |
| RPC command injection | Structural validation and configurable RPC policies |
| Shell injection | Subprocess argument vectors without shell interpretation |
| Prompt injection | Restricted tool capabilities and operating system permissions |
| Credential exposure | Separate service identities and credential ownership |
| Cross-user conversation disclosure | Independent session ownership and response routing |
| Resource exhaustion | Rate limits, bounded messages, concurrency limits, and timeouts |
| Duplicate operations | Persistent deduplication and no automatic prompt replay |
| Malformed protocol messages | Strict parsing and schema validation |
| Sensitive logging | Minimal logging and secret redaction |
| Configuration tampering | Filesystem permissions and administrator-controlled configuration |
| Dependency compromise | Dependency auditing and reproducible installations |
| Privilege escalation | Unprivileged execution and deployment hardening |
| Process abandonment | Supervised subprocess lifecycle and bounded cleanup |

Mitigations reduce risk but do not guarantee protection against every possible attack.

## 5. Trust boundaries

PiTGW defines the following trust boundaries:

1. Telegram users and incoming updates.
2. Telegram Bot API and the gateway.
3. Gateway and RPC adapter.
4. RPC adapter and Pi subprocesses.
5. Pi and its configured tools.
6. Pi and external services.
7. Application components and the operating system.

All data crossing these boundaries must be treated as potentially untrusted.

Authorization of a Telegram user does not imply that every message, attachment, model response, or tool result is trustworthy.

## 6. Telegram authorization

### 6.1 Default policy

Access must be denied by default.

Only explicitly authorized numeric Telegram user identifiers may interact with the agent.

An empty allowlist must not grant access to anyone.

### 6.2 User identity

Authorization must use Telegram's numeric user identifiers.

Do not authorize users based on:

- Usernames.
- Display names.
- Profile information.
- Message content.
- Forwarded message metadata.
- User-supplied identifiers.

### 6.3 Chat restrictions

The MVP supports private Telegram chats only.

Group chats, supergroups, channels, and unsupported update types must not be allowed to initiate agent operations.

Authorization must be enforced before command handling, session creation, RPC communication, or agent execution.

### 6.4 Unauthorized requests

Unauthorized requests must not disclose:

- Authorized user identities.
- Agent configuration.
- Session information.
- Internal errors.
- Software configuration.
- Available tools or credentials.

Unauthorized requests should be ignored or handled using a generic response.

Repeated unauthorized activity may be logged using bounded and rate-limited security diagnostics.

## 7. Privilege separation

The recommended deployment uses separate operating system identities for:

- `pitgw`
- `pitgw-rpc` and its Pi subprocesses

Deployments choose service usernames, groups, UIDs and GIDs through the
service manager or launcher. Application peer authorization uses the
adapter's [peer allowlist](configuration.md#51-socket-server-settings)
and the gateway's [expected adapter user](configuration.md#42-rpc-client-settings).

Neither component requires root privileges during normal execution.

The gateway must not require sudo or other privilege escalation mechanisms to communicate with the adapter.

The gateway must not have direct access to:

- Pi credentials.
- Pi conversation history.
- Pi configuration.
- Adapter-owned session databases.

The RPC adapter and Pi subprocesses must not have access to the Telegram bot token.

Application binaries and installed source code should be owned by a trusted deployment identity and must not be writable by service identities in a hardened deployment.

Separate operating system identities are required for the recommended security boundary. Running both components under the same identity weakens credential and filesystem isolation.

## 8. Local IPC security

### 8.1 Transport

Communication between the gateway and adapter uses Unix domain stream sockets.

The MVP must not expose the internal RPC interface through TCP, HTTP, or other remotely accessible transports.

### 8.2 Socket permissions

Socket ownership and permissions must restrict access to authorized local identities.

Socket parent directories must be protected against unauthorized modification.

The adapter must not blindly remove or replace existing filesystem entries when creating its socket.

Unsafe paths, unexpected filesystem objects, and insecure ownership must be handled explicitly.

### 8.3 Peer authentication

Both endpoints must authenticate their peer using Linux `SO_PEERCRED`.
The adapter checks the connecting UID against its configured gateway
allowlist. The gateway verifies that the connected UID matches its
configured adapter account before sending application data, including
hello. Both sides fail closed if credentials are unavailable, invalid or
unsupported by the platform.

Filesystem permissions and peer credential validation are complementary controls.

Client-provided usernames, UIDs, GIDs, or identity fields must never be accepted as proof of operating system identity.

The adapter must reject unauthorized connections before processing application messages.

### 8.4 Trust limitations

Local peer authentication establishes the kernel-reported account identity.
A matching UID gives no assurance about the executable or a process
running under a compromised service account. Telegram identity remains
an assertion from the authenticated gateway.

The adapter must enforce session ownership and routing rules, but it necessarily trusts the authenticated gateway to provide accurate Telegram identity information.

A compromised gateway may impersonate authorized Telegram users within the capabilities exposed by the adapter.

## 9. RPC security policies

### 9.1 Policy ownership

The RPC adapter is responsible for enforcing RPC security policies.

Policy configuration must be controlled by the administrator.

Policies must not be modifiable through:

- Telegram messages.
- Telegram commands.
- RPC requests.
- Model-generated output.
- Pi tool responses.

### 9.2 Restricted mode

`restricted` is the default mode.

Only explicitly approved core RPC commands required by PiTGW are permitted.

All other commands must be denied.

### 9.3 Custom mode

`custom` permits the core RPC commands and administrator-configured additional commands.

Additional permissions must be explicitly declared.

Invalid or unsupported command names must be rejected during configuration validation.

### 9.4 Unrestricted mode

`unrestricted` permits all PiTGW-supported capabilities through their typed handlers. The [RPC policy](rpc-policy.md) defines the same mandatory invariants in every mode.

Enabling this mode must generate a clear startup warning.

Unrestricted mode must not disable:

- Mutual local peer authentication.
- Telegram authorization.
- Structural message validation.
- Session routing protections.
- Resource limits.
- Credential separation.
- Subprocess safety.
- Logging protections.

Commands that affect session ownership, routing, or adapter-managed lifecycle state must remain mediated by the adapter. Every mode excludes caller-supplied session paths, cross-user access, queued prompts, direct steering and follow-up, shared Pi profile mutation, arbitrary command types and lifecycle bypass. Additional RPC permissions never add Telegram commands.

Unrestricted mode does not imply unrestricted operating system privileges.

### 9.5 Policy verification

The exact command catalogue and command-specific validation requirements must be verified against supported Pi versions.

Do not assume that a command exists based solely on its name or behavior in another agent framework.

Unknown commands must not be silently accepted.

## 10. RPC permissions versus Pi tool permissions

RPC command permissions and Pi tool permissions are independent controls.

Disabling an RPC command that executes shell commands does not prevent Pi from executing shell commands through an enabled agent tool.

Similarly, allowing an RPC command does not grant operating system privileges that the Pi process does not already possess.

PiTGW must not silently alter the administrator's Pi tool configuration. MVP direct bash RPC is deferred. The independent [conversation profile](rpc-policy.md#deterministic-conversation-input) rejects direct native slash invocation and requires a trusted, compatible Pi execution profile. Extension input hooks can still transform accepted text.

Administrators remain responsible for selecting appropriate:

- Built-in tools.
- Extensions.
- MCP servers.
- Filesystem permissions.
- Network access.
- Execution environments.
- External service credentials.

Documentation must explain this distinction clearly.

## 11. Input validation

All incoming protocol messages must be validated before processing.

Validation must include:

- UTF-8 encoding.
- JSON syntax.
- Expected top-level object type.
- Required fields.
- Field types.
- Request identifiers.
- Command-specific parameters.
- Message size limits.
- Session routing metadata.
- Applicable RPC policy.

Malformed, oversized, or unauthorized requests must not reach Pi.

Duplicate JSON object keys and non-standard numeric values must be rejected.

Parsing and validation must not permit unbounded memory consumption.

Model-generated content and tool output must never be interpreted as privileged application commands.

## 12. Subprocess security

Pi must be launched using an administrator-configured executable and argument vector.

PiTGW must launch its own subprocesses without shell interpretation. Administrator-approved shell capabilities inside Pi remain a separate control.

Untrusted data must not influence:

- Executable selection.
- Command-line arguments.
- Working directories.
- Environment variable names.
- Credential locations.
- Filesystem paths.
- Process ownership.

Telegram messages must be passed as validated RPC data, not executable arguments.

The adapter must control process creation, termination, and cleanup.

Pi subprocesses must inherit only the environment required by the configured deployment.

Subprocess diagnostics must be treated as potentially sensitive.

The workload requires verified control-plane separation before exec.
The initial deployment profile pairs enforcing AppArmor with workload-
only seccomp. This is a qualified deployment policy requirement.
A different mechanism, including SELinux, needs separate qualification.
The shared adapter/workload UID does not grant workload access to
cgroup management or adapter metadata. Preserve host policy and
quarantine scopes when containment evidence is incomplete. See the
[process supervisor](process-supervisor.md#reference-enforcement-and-qualification).

## 13. Session security

Every authorized Telegram user must have an independent conversational session.

Shared conversational sessions are prohibited.

Users must not be able to:

- Select another user's session.
- Read another user's conversation through gateway commands.
- Cancel another user's operation.
- Receive another user's RPC events.
- Provide arbitrary session file paths.
- Modify persistent session associations.

The RPC adapter is the authoritative owner of session associations.

Session-related RPC commands must not bypass adapter-managed ownership checks, regardless of the configured RPC policy.

Session associations must be persisted safely and updated atomically where required.
Explicit replacement after transcript damage requires verified ownership,
confirmed process and descendant cleanup and no unresolved execution.
Use fresh adapter-owned storage and retain the prior transcript and
recovery evidence. Ownership or cleanup uncertainty blocks replacement.

### 13.1 Isolation limitations

Independent Pi subprocesses do not provide operating system isolation when they run under the same identity.

Users with access to powerful Pi tools may be able to access files, credentials, or conversation data belonging to other sessions.

The MVP is intended for trusted authorized users.

PiTGW must not be advertised as a secure multi-tenant execution platform.

## 14. Credential management

Credentials must be supplied through secure, administrator-controlled mechanisms.

Supported deployment approaches may include:

- Protected credential files.
- Systemd credentials.
- Environment variables where required by external integrations.

Credential values must never be supplied through command-line arguments.

The gateway must receive only the credentials required for Telegram communication.

The adapter and Pi must receive only the credentials required for agent execution.

Credentials must not be stored in:

- Source code.
- Example configurations.
- Git history.
- Application databases unless explicitly required and protected.
- Logs.
- Diagnostic output.
- Test fixtures.

Environment variables are not an independent security boundary between processes sharing an operating system identity.

Credential separation depends on effective operating system permissions and deployment isolation.

## 15. Configuration security

Configuration files and executable arguments are trusted administrator-controlled inputs.

Configuration must be validated before service startup.

Invalid or ambiguous security configuration must prevent startup.

Configuration precedence:

1. Explicit CLI arguments.
2. TOML configuration.
3. Secure application defaults.

Permission lists must not be implicitly merged.

The effective RPC security mode must be logged during startup.

Configuration inspection commands must redact sensitive information.

The gateway must not have write access to the adapter's security configuration.

The adapter must not have write access to the gateway's authorization configuration.

Configuration changes require administrator-controlled service restart or another explicitly approved mechanism.

## 16. Resource protection

PiTGW must enforce configurable limits for:

- Incoming Telegram message frequency.
- RPC message size.
- RPC event size.
- Concurrent local connections.
- Active Pi subprocesses.
- Process startup time.
- RPC response time.
- Agent execution time.
- Cancellation time.
- Process shutdown time.

One active operation per user is a mandatory invariant. Buffers, pending requests, and event queues must remain bounded.

Backpressure must be handled explicitly.

Resource exhaustion must result in controlled rejection or cleanup rather than unlimited queuing.

Operating system resource limits should complement application-level limits.

## 17. Replay and cancellation safety

Never automatically replay a prompt after interruption, lost admission
acknowledgement or lost response delivery. Recover status metadata where
available. Successful execution does not establish Telegram delivery.

Telegram update deduplication must be persistent across application restarts.

A duplicate update must not trigger a second agent operation.

Transport retries must be distinguished from retries of agent operations.

If an operation's outcome cannot be established, it must be reported as unknown rather than successful.

Cancellation does not guarantee that previously completed tool actions have been reversed.

PiTGW does not guarantee exactly-once execution of external tool actions.

## 18. Output handling

Agent responses and tool output must be treated as untrusted content.

Telegram formatting must be generated or escaped safely.

Model output must not be interpreted as application configuration, executable commands, or authorization instructions.

Diagnostic output must not be forwarded directly to Telegram.

Unknown RPC events must not be forwarded blindly.

Errors exposed to users must not contain credentials, internal filesystem paths, or unnecessary implementation details.

## 19. Logging and privacy

Logs must contain only information necessary for operation, troubleshooting, and security monitoring.

Conversation content must not be logged by default.

Raw RPC payload logging must be disabled by default.

Credentials and authorization headers must never be logged.

Telegram API URLs containing bot tokens must be sanitized.

Sensitive diagnostic modes must require explicit administrator activation and must continue to protect known secrets.

Logs should include:

- Service lifecycle events.
- Effective security mode.
- Authorization failures.
- RPC policy violations.
- Process failures.
- Resource limit violations.
- Cancellation and timeout events.

Untrusted log content must be sanitized to prevent log injection.

Redaction is a secondary protection and cannot guarantee detection of every possible secret.

## 20. Deployment hardening

Systemd is the recommended Linux deployment mechanism.

Candidate hardening directives include:

```ini
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictRealtime=true
CapabilityBoundingSet=
AmbientCapabilities=
UMask=0077
```

Additional controls may include:

- Explicit writable directories.
- Restricted address families.
- Memory limits.
- CPU limits.
- Process count limits.
- Protected credential directories.
- Restricted network access.
- Service-specific runtime directories.

Socket permissions must be configured explicitly where shared group access
is required. Keep the socket in an adapter-owned protected runtime
directory that both services can traverse. Verify both peer checks with
distinct service accounts before deploying. See the [Unix socket deployment guide](unix-transport.md).

Hardening directives must be validated against the target environment, including LXC deployments and Pi's runtime requirements.

Incompatible controls must be documented rather than silently removed.

Administrators enabling additional Pi capabilities may require different deployment restrictions.

## 21. Software supply chain

The project must maintain:

- A committed dependency lockfile.
- Reproducible dependency installation.
- Direct and transitive dependency auditing.
- Automated dependency update monitoring.
- Static security analysis.
- Least-privilege CI workflows.
- Appropriately pinned third-party CI actions.
- Release artifact integrity information.
- Software bills of materials for published releases.

New dependencies require documented justification.

Dependency selection must consider maintenance, security history, licensing, and transitive dependencies.

Real production credentials must never be required by automated CI tests.

## 22. Security testing

Security tests must cover at least:

- Unauthorized Telegram users.
- Unsupported chat types.
- Unauthorized local socket clients.
- Invalid peer credentials.
- Unsafe socket paths.
- Malformed JSON.
- Oversized messages.
- Invalid RPC parameters.
- Forbidden RPC commands.
- All supported RPC security modes.
- Cross-user session access attempts.
- Incorrect response routing.
- Configuration precedence.
- Invalid security configuration.
- Credential leakage in diagnostics.
- Duplicate Telegram updates.
- Resource exhaustion.
- Cancellation failures.
- Subprocess termination and cleanup.
- Unexpected agent output.

Tests must include negative cases and failure conditions.

Security controls must not be weakened to make tests pass.

## 23. Vulnerability reporting

The repository must provide a dedicated `SECURITY.md` describing:

- Supported versions.
- Private vulnerability reporting procedures.
- Responsible disclosure expectations.
- Security support limitations.

This architecture document does not replace the public vulnerability reporting policy.

## 24. Residual risks

The following risks remain outside the guarantees of the MVP:

- Compromise of an authorized Telegram account.
- Compromise of the authenticated gateway process.
- Compromise of the host operating system.
- Malicious or vulnerable Pi extensions.
- Malicious or vulnerable MCP servers.
- Prompt injection resulting in permitted tool actions.
- Credential exposure within the Pi execution environment.
- Cross-user filesystem access through powerful agent tools.
- Irreversible external tool actions.
- Compromise of external providers.
- Unknown software vulnerabilities.

Telegram bot conversations are not end-to-end encrypted.

PiTGW must not be presented as providing confidentiality guarantees beyond those supported by its actual deployment and external services.

## 25. Security acceptance criteria

The MVP must not be considered ready for release until:

- Authorization is enforced before agent execution.
- Separate service identities have been validated.
- Credential separation has been tested.
- Unix socket authentication has been tested.
- RPC security policies have been tested.
- Cross-user session routing protections have been tested.
- Resource limits and cancellation behavior have been tested.
- Subprocess cleanup has been verified.
- Dependency and static security checks have been executed.
- Known security limitations are documented.
- Deployment instructions describe the required security controls.

Security claims must be supported by actual implementation behavior and test results.
