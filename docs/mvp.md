# PiTGW — MVP Specification

## 1. Objective

Deliver a secure, lightweight, configurable, self-hosted Telegram gateway for Pi Agent.

The MVP must allow authorized Telegram users to interact with Pi through independent, persistent conversational sessions while maintaining separation between Telegram credentials and agent credentials.

The implementation must be suitable for public open-source distribution and must not depend on a specific deployment environment, LLM provider, model, or Pi tool configuration.

## 2. Target platform

- Linux.
- Python 3.12 or later.
- Self-hosted deployments.
- Telegram Bot API.
- Pi Agent 1.8.0 as the initial compatibility target.
- Systemd recommended but not required.

Development may take place on other operating systems, but Linux is the initial supported production platform.

The approved containment architecture targets Linux 5.14 or newer
on x86_64 and aarch64 with standard CPython 3.12–3.14. A delegated
cgroups v2 hierarchy and independently qualified workload separation
are prerequisites for native execution. See [process supervision](process-supervisor.md).

## 3. Deliverables

The MVP must provide:

- A Python package named `pitgw`.
- A Telegram gateway executable named `pitgw`.
- An RPC adapter executable named `pitgw-rpc`.
- TOML configuration support.
- Command-line configuration overrides.
- Example configuration files.
- Example systemd service units.
- Installation and deployment documentation.
- Security documentation.
- Automated tests.
- Continuous integration workflows.
- MIT licensing.

## 4. Functional requirements

### FR-001 — Telegram connectivity

The gateway must communicate with Telegram using the official Telegram Bot API through `python-telegram-bot`.

Requirements:

- Asynchronous communication.
- Long polling.
- No inbound network ports.
- Graceful startup and shutdown.
- Controlled recovery from temporary connectivity failures.
- Respect Telegram API rate limits and retry instructions.

### FR-002 — User authorization

The gateway must authorize users through an explicitly configured numeric Telegram user allowlist.

Requirements:

- Deny access by default.
- Support multiple authorized users.
- Accept private chats only.
- Enforce authorization before session creation or RPC communication.
- Never authorize users based on usernames or display names.

### FR-003 — Text messages

Authorized users must be able to send text messages to Pi through Telegram.

Requirements:

- Preserve accepted user text without silent rewriting. Apply the [conversation profile](rpc-policy.md#deterministic-conversation-input) and reject direct native extension commands, skill invocations and prompt templates.
- Support Unicode.
- Enforce configured message size limits.
- Reject unsupported message types safely.
- Never interpret user text as application configuration or subprocess arguments.

### FR-004 — Agent responses

Pi responses must be delivered to the originating Telegram user.

Requirements:

- Preserve readable text.
- Support common Markdown-style formatting where practical.
- Escape or transform formatting safely.
- Fall back to plain text when formatting cannot be represented safely.
- Split long responses according to Telegram API limits.
- Preserve message order.
- Never expose raw RPC diagnostics.

The MVP delivers completed responses rather than continuously streaming partial responses.

### FR-005 — Typing indicators

The gateway must provide Telegram typing indicators while an agent operation is active.

Requirements:

- Refresh indicators when necessary.
- Stop indicators when the operation completes, fails, or is cancelled.
- Avoid excessive Telegram API requests.

### FR-006 — Independent user sessions

Every authorized Telegram user must have an independent conversational session.

Requirements:

- No shared conversational sessions.
- Persistent user-to-session associations.
- Dedicated Pi subprocesses for active users.
- Session restoration after application or subprocess restarts.
- No user-controlled session identifiers or filesystem paths.
- No cross-user response routing.

Pi remains responsible for conversation history.

### FR-007 — Session lifecycle

Pi subprocesses must be created on demand.

Requirements:

- Configurable maximum number of active processes.
- A fresh child per operation under the `per_operation` strategy, bounded by startup, execution, cancellation and shutdown deadlines.
- Safe session restoration.
- Bounded process startup and shutdown.
- Cleanup of abandoned or failed subprocesses.

Process shutdown must preserve persistent conversation history. Persistent process reuse is outside the MVP.

### FR-008 — Concurrency

The gateway must support multiple authorized users interacting independently.

Requirements:

- Enforce one active operation per user as an adapter-owned invariant.
- Configurable global process limits.
- No automatic prompt queue.
- Explicit rejection of additional prompts while the user's agent is busy.
- Responsive status and cancellation commands during execution.
- Independent routing of concurrent responses.

### FR-009 — Cancellation

Authorized users must be able to cancel their own active agent operation.

Requirements:

- Use Pi's supported RPC cancellation mechanism.
- Apply a bounded cancellation timeout.
- Terminate the affected subprocess if graceful cancellation fails.
- Never cancel another user's operation.
- Report cancellation outcomes accurately.

Cancellation does not guarantee rollback of completed tool actions.

### FR-010 — Failure recovery

The gateway and adapter must handle operational failures without uncontrolled retries or data leakage.

Requirements:

- Recover local transport connections where appropriate.
- Detect Pi subprocess failures.
- Report interrupted operations safely.
- Preserve valid session associations.
- Never automatically replay interrupted prompts.
- Never report an unknown operation outcome as successful.
- Distinguish execution results from Telegram delivery. If a response was
  lost, report the known execution outcome and explain that the response
  text cannot be recovered through IPC. If outcome metadata is unavailable,
  report an unknown outcome and suppress automatic replay.

### FR-011 — Telegram update deduplication

The gateway must prevent duplicate Telegram updates from initiating repeated agent operations.

Requirements:

- Persistent deduplication across restarts.
- Atomic recording of accepted updates before dispatching agent operations.
- Bounded retention of deduplication state.
- Safe handling of interrupted dispatch operations.

When an operation outcome is uncertain, preventing duplicate execution takes precedence over automatically recovering a potentially lost request.

Exactly-once execution of external tool actions is not guaranteed.

## 5. Telegram commands

The MVP must provide the following commands.

### /start

Initialize interaction with the gateway.

Expected behavior:

- Verify authorization.
- Return a short introduction.
- Explain how to send messages and access help.
- Do not reset an existing session.
- Do not initiate an LLM request.

### /help

Display available gateway commands.

Expected behavior:

- Verify authorization.
- Explain supported functionality.
- Explain how to cancel active operations.
- Do not initiate an LLM request.

### /new

Start a new conversational session for the requesting user.

Expected behavior:

- Verify authorization.
- Create a new session using the supported Pi mechanism.
- Update the persistent session association safely.
- Preserve the previous transcript and available recovery evidence.
- If an owned transcript is damaged, allow explicit replacement after
  ownership, cleanup and absence of unresolved execution are verified.
  Start a fresh conversation without opening the damaged transcript.
  Explain through status and the replacement result that old context will
  be unavailable in the new conversation.
- Reject the command while an agent operation is active and instruct the user to cancel or wait.
- Never affect another user's session.

### /status

Display the requesting user's current session status.

Expected behavior:

- Verify authorization.
- Report whether the agent is idle, starting, running, cancelling, or unavailable.
- Include model or context information when safely available.
- Do not expose credentials, filesystem paths, or other users' information.
- Do not initiate an LLM request.

### /cancel

Cancel the requesting user's active operation.

Expected behavior:

- Verify authorization.
- Cancel only the requesting user's operation.
- Report when no operation is active.
- Remain available during agent execution.
- Do not initiate an LLM request.

## 6. RPC integration requirements

### RPC-001 — Local transport

The gateway and adapter must communicate using Unix domain stream sockets.

Messages must use UTF-8 JSON Lines.

The transport must support:

- Request correlation.
- Structured responses.
- Asynchronous events.
- Explicit user-session routing.
- Bounded message sizes.
- Backpressure.
- Controlled reconnection.

### RPC-002 — Native Pi integration

The adapter must communicate with Pi through its native stdin/stdout RPC interface.

The adapter must:

- Launch Pi using an administrator-controlled argument vector.
- Avoid shell interpretation in PiTGW's own process launches.
- Process RPC responses and asynchronous events.
- Consume diagnostic output separately.
- Correlate requests and responses.
- Detect process termination.

### RPC-003 — Configurable RPC policies

Support:

- `restricted`
- `custom`
- `unrestricted`

The default must be `restricted`.

The adapter must enforce the configured policy independently of the gateway.

Unrestricted permits all typed RPC capabilities implemented and supported by PiTGW. Every mode retains mandatory ownership, lifecycle, authentication, validation and resource protections. Additional permissions do not extend the Telegram command set. See [the RPC policy](rpc-policy.md).

### RPC-004 — Protocol compatibility

Pi 1.8.0 is the initial design target. Static [upstream research](pi-rpc-research.md) supports protocol design and simulated testing. Verify behavior for the deployed version and profile before enabling each real Pi capability.

The project must document:

- Supported Pi versions.
- Required RPC commands.
- Supported asynchronous events.
- Session creation and restoration behavior.
- Agent completion semantics.
- Cancellation semantics.
- Known compatibility limitations.

Unsupported protocol behavior must fail safely.

## 7. Configuration requirements

Both executables must support:

- TOML configuration files.
- Explicit CLI overrides.
- Secure defaults.
- Configuration validation.
- Sanitized effective configuration inspection.
- Version information.
- Help output.

Configuration precedence:

1. Explicit CLI arguments.
2. TOML configuration.
3. Application defaults.

Deployment-specific identities, paths, providers, models, and credentials must not be hardcoded.

The complete configuration contract is defined in `docs/configuration.md`.

## 8. Security requirements

The MVP must implement the security requirements defined in `docs/security.md`.

Mandatory controls include:

- Telegram user authorization.
- Private chat enforcement.
- Separate service identities in the recommended deployment.
- Credential separation.
- Unix socket access controls.
- Mutual Linux peer credential authentication before the IPC handshake.
- RPC policy enforcement.
- Structural input validation.
- Session ownership enforcement.
- Resource limits.
- Safe subprocess execution.
- Sensitive data protection.
- Dependency security checks.

The MVP must not be described as a secure multi-tenant execution platform.

Authorized users are assumed to be trusted relative to the shared Pi execution environment.

## 9. Non-functional requirements

### NFR-001 — Resource efficiency

PiTGW should remain lightweight and suitable for small self-hosted environments.

Requirements:

- Asynchronous network and subprocess operations.
- Bounded memory usage.
- No permanent Pi subprocess for every authorized user.
- No external database service.
- No message broker.
- No web server.

Actual CPU and memory consumption must be measured during integration testing.

### NFR-002 — Reliability

The application must provide predictable behavior during:

- Temporary network failures.
- Service restarts.
- Agent crashes.
- Invalid protocol messages.
- Execution timeouts.
- Resource exhaustion.

Failure handling must prioritize security and prevention of duplicate operations.

### NFR-003 — Maintainability

The implementation must:

- Use clearly defined module boundaries.
- Include explicit type annotations.
- Avoid unnecessary abstractions.
- Minimize runtime dependencies.
- Include meaningful automated tests.
- Maintain accurate documentation.

### NFR-004 — Observability

The application must provide useful operational diagnostics without exposing sensitive data.

Requirements:

- Configurable logging levels.
- Service lifecycle logging.
- Security policy violation logging.
- Process failure logging.
- Timeout and cancellation logging.
- No conversation content logging by default.
- No credential logging.

### NFR-005 — Deployment independence

PiTGW must support different:

- Operating system identities.
- Installation paths.
- Pi executables and wrappers.
- LLM providers.
- Models.
- Pi extensions.
- MCP configurations.
- Credential delivery mechanisms.

Systemd examples must not introduce mandatory application dependencies on systemd.

## 10. Explicitly excluded functionality

The following functionality is outside the MVP:

- Telegram groups and channels.
- File attachments.
- Image processing.
- Voice messages.
- Audio transcription.
- Text-to-speech.
- Streaming partial responses.
- Inline Telegram queries.
- Telegram webhooks.
- Web dashboards.
- Browser-based administration.
- Multiple messaging platforms.
- Shared conversational sessions.
- User-managed security policies.
- Dynamic configuration reload.
- Distributed execution.
- External databases.
- Message brokers.
- Per-user operating system isolation.
- Per-user LLM provider credentials.
- Automatic installation or modification of Pi extensions.
- Automatic modification of Pi tool permissions.
- Direct bash RPC and the native prompt profile.

Excluded functionality must not be implemented speculatively.

## 11. Testing strategy

### Unit tests

Cover:

- Configuration parsing.
- CLI precedence.
- Authorization.
- RPC policy enforcement.
- Protocol validation.
- Message formatting and splitting.
- Session association logic.
- Rate limiting.
- Deduplication.

### Integration tests

Cover:

- Unix socket communication.
- Peer authentication.
- Request correlation.
- Simulated Pi subprocesses.
- Asynchronous event routing.
- Session restoration.
- Concurrent users.
- Cancellation.
- Process cleanup.
- Database persistence.

### Security tests

Cover:

- Unauthorized Telegram access.
- Unauthorized local socket access.
- Malformed and oversized messages.
- Forbidden RPC commands.
- Cross-user session access attempts.
- Unsafe configuration.
- Credential exposure.
- Unexpected agent output.
- Resource exhaustion.

### Resilience tests

Cover:

- Telegram connectivity failures.
- Gateway disconnection.
- Adapter restart.
- Pi subprocess crashes.
- Invalid RPC responses.
- Cancellation failures.
- Execution timeouts.
- Interrupted operations.
- Duplicate updates.

### End-to-end tests

Use a real Telegram bot and a supported Pi installation in a controlled deployment environment.

End-to-end tests must verify:

- Authorized and unauthorized access.
- Real text prompt execution.
- Response delivery.
- Session persistence.
- Multiple independent users.
- Cancellation.
- Credential separation.
- Service restart recovery.
- Compatibility with administrator-configured Pi tools.

Real credentials must not be required by automated public CI workflows.

## 12. Development milestones

### Milestone 0 — Repository scaffolding

- Initialize repository structure.
- Configure Python packaging.
- Configure uv and dependency management.
- Configure development tools.
- Configure initial CI checks.
- Add project licensing.
- Preserve approved specifications.

No functional Telegram or Pi integration is required.

### Milestone 1 — Protocol and configuration

- Verify supported Pi RPC behavior.
- Define the internal IPC message schema.
- Define protocol versioning.
- Implement configuration models and CLI parsing.
- Implement message validation and RPC policies.
- Implement a simulated Pi RPC process.

### Milestone 2 — RPC adapter

- Implement Unix socket server.
- Authenticate the gateway and adapter using Linux peer credentials.
- Implement subprocess supervision.
- Implement request correlation.
- Implement session management.
- Implement cancellation and timeouts.
- Implement adapter persistence.

### Milestone 3 — Telegram gateway

- Implement Telegram connectivity.
- Implement authorization.
- Implement command handlers.
- Implement message processing.
- Implement response formatting.
- Implement typing indicators.
- Implement rate limiting and deduplication.

### Milestone 4 — Integration and hardening

- Integrate both components.
- Validate concurrent user sessions.
- Test failure recovery.
- Complete security and resilience tests.
- Prepare systemd deployment examples.
- Validate credential separation.

### Milestone 5 — Deployment validation

- Install in a controlled Linux environment.
- Test against a supported Pi installation.
- Validate real Telegram interactions.
- Measure resource consumption.
- Validate systemd hardening.
- Measure Pi startup, transcript restoration and extension initialization overhead.
- Resolve documented compatibility issues.

### Milestone 6 — Release preparation

- Complete public documentation.
- Complete dependency and security audits.
- Generate release artifacts and SBOM.
- Document known limitations.
- Review licensing obligations.
- Obtain explicit release approval.

Each milestone must be reviewed before proceeding to the next.

## 13. MVP acceptance criteria

The MVP is complete when:

- Both executables are installable and operational.
- Authorized users can interact with Pi through Telegram.
- Unauthorized users cannot initiate agent operations.
- Users maintain independent persistent conversational sessions.
- Concurrent users receive only their own responses.
- Session restoration works across service restarts.
- Cancellation works within documented limitations.
- RPC policies behave as documented.
- Credential separation has been validated.
- Resource limits are enforced.
- Duplicate updates do not repeat agent operations.
- Interrupted prompts are not automatically replayed.
- Subprocesses are cleaned up correctly.
- Configuration validation works without starting services.
- Relevant automated tests pass.
- Static analysis and dependency audits have been executed.
- Deployment documentation has been validated.
- Known limitations are documented accurately.

Completion of the MVP does not automatically authorize public release.

## 14. Outstanding decisions and verification

Resolve each item before enabling the relevant real capability or
deployment workflow. Simulated implementation and tests can proceed
from the approved protocol design.

- Runtime conformance of Pi 1.8.0 to the [RPC policy](rpc-policy.md), including the approved conversation profile.
- Real session restoration, operation completion and cancellation behavior under the [session lifecycle](session-lifecycle.md).
- Telegram polling acknowledgement and deduplication behavior.
- Process cleanup and descendant process handling.
- Final dependency versions and licensing obligations.
- Resource limits under realistic workloads.
- Systemd hardening compatibility.

These items must be resolved through documentation, source review, and actual tests.

Do not substitute assumptions for verified behavior.
