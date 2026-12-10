# PiTGW — Agent Instructions

## Project overview

PiTGW (Pi Telegram Gateway) is an open-source, self-hosted Telegram gateway for Pi Agent.

The project provides a secure, configurable, lightweight interface between Telegram and Pi Agent through its native RPC protocol.

- Project name: PiTGW
- Package name: `pitgw`
- License: MIT
- Language: Python 3.12+
- Initial target platform: Linux
- Documentation and source code language: English

## Core principles

- Security by design.
- Secure by default.
- Least privilege.
- Defense in depth.
- Fail closed.
- Environment and provider independence.
- Explicit configuration.
- Minimal dependencies.
- Maintainability over unnecessary abstraction.
- Configurable security policies rather than mandatory usage restrictions.

## Sources of truth

Read the following documents before making architectural or implementation decisions:

- `docs/architecture.md`
- `docs/security.md`
- `docs/configuration.md`
- `docs/mvp.md`

Do not silently resolve contradictions between specifications. Report them and request clarification.

Verify Pi RPC behavior against the official documentation and supported Pi versions. Do not invent commands, events, parameters, or capabilities.

## Architecture constraints

- Provide two independent executables: `pitgw` and `pitgw-rpc`.
- Use Unix domain sockets for local interprocess communication.
- Use UTF-8 JSON Lines for RPC communication.
- Use Pi's native stdin/stdout RPC interface.
- Keep Pi process supervision independent from IPC, session ownership and Telegram handling. Use a fresh Python-supervised Pi subprocess per prompt. Require systemd for supported deployment and exceptional cleanup.
- Require separate unprivileged operating system identities for both services.
- Never require root privileges during normal application execution.
- Never require sudo for communication between components.
- Do not introduce HTTP servers, external databases, message brokers, or additional network services without explicit approval.

## Environment independence

Never hardcode deployment-specific:

- Operating system usernames, groups, UIDs, or GIDs.
- Executable paths or working directories.
- Session or configuration directories.
- Telegram user or chat identifiers.
- LLM providers or models.
- MCP servers or tools.
- Credentials or certificate paths.
- Hostnames, IP addresses, or network configurations.

Example configurations must remain clearly distinguishable from application defaults.

Do not assume how Pi was installed or configured.

## Security requirements

- Deny unauthorized Telegram users by default.
- Use numeric Telegram identifiers for authorization.
- Support private Telegram chats only within the MVP.
- Authenticate both Unix socket peers using protected filesystem paths and Linux peer credentials.
- Keep Telegram credentials separate from Pi credentials.
- Never pass secrets through command-line arguments.
- Never expose secrets in logs, exceptions, diagnostics, or configuration output.
- Launch PiTGW subprocesses directly with structured argument vectors. Administrator-approved shell capabilities inside Pi are independent of this launch rule.
- Never construct executable arguments from untrusted input.
- Validate all messages crossing trust boundaries.
- Enforce configurable resource and execution limits.
- Treat Telegram messages, model output, RPC events, and tool output as untrusted data.
- Never automatically replay prompts after interruption, a lost acknowledgement or lost response delivery.
- Never allow security policies to be modified through Telegram or RPC requests.

## Configurable RPC policies

Support three administrator-controlled modes:

- `restricted`: allow only explicitly approved core RPC commands.
- `custom`: allow core commands and explicitly configured additional commands.
- `unrestricted`: allow all RPC capabilities implemented and supported by PiTGW, subject to mandatory security and lifecycle invariants.

The default mode must be `restricted`. The functional MVP exposes only the four core methods.

Authentication, structural validation, resource limits, and credential protection must remain active in every mode. Enforce the mandatory ownership and lifecycle rules in [the RPC policy](docs/rpc-policy.md).

RPC policy and Pi tool permissions are independent security controls.

Pi tools and extensions are disabled by default and can be enabled by the administrator.

## Session management

- Maintain independent conversational sessions for each authorized Telegram user.
- Never implement shared conversational sessions.
- Prevent cross-user session selection, cancellation, and response routing.
- Enforce one active operation across the installation. The adapter owns operation state.
- Do not queue additional prompts in the MVP.
- Persist session associations across application restarts. Allow explicit replacement of an owned damaged transcript only after ownership, execution and cleanup are reconciled. Preserve the prior transcript and recovery evidence.
- Do not duplicate Pi's conversation history.
- Clearly distinguish conversational isolation from operating system isolation.

The MVP is intended for trusted authorized users, not mutually untrusted tenants.

## Configuration

Support TOML configuration files and command-line overrides.

Configuration precedence:

1. Explicit CLI arguments.
2. TOML configuration.
3. Secure application defaults.

Invalid configuration must prevent startup.

Permission lists must not be implicitly merged.

Provide configuration validation and sanitized effective configuration output.

Security-sensitive configuration must be controlled by the component responsible for enforcing it.

## Technology stack

Use:

- Python 3.12+
- python-telegram-bot
- asyncio
- argparse
- tomllib
- dataclasses
- json
- sqlite3
- logging
- uv

Prefer the Python standard library whenever practical.

Do not introduce additional runtime dependencies without documenting their purpose, maintenance status, license compatibility, and security implications.

## Code quality

- Follow PEP 8.
- Use explicit type annotations.
- Prefer small, focused functions and modules.
- Use structured exception handling.
- Avoid unnecessary inheritance and abstraction.
- Use asynchronous APIs for network and subprocess operations.
- Handle cancellation, timeouts, and resource cleanup explicitly.
- Keep public interfaces documented.
- Write comments that explain intent rather than restating code.

## Testing

Use:

- pytest
- pytest-asyncio
- pytest-cov
- Ruff
- mypy
- Bandit
- pip-audit

Provide unit, integration, security, and resilience tests.

Use a simulated Pi RPC subprocess and mocked Telegram interfaces.

Automated tests must not require real Telegram tokens, LLM credentials, external API access, or a production Pi installation.

Security tests must cover unauthorized access, malformed messages, forbidden commands, resource limits, cross-user session access, and subprocess cleanup.

Do not disable or weaken security checks to make tests pass.

## Supply chain security

- Maintain a committed dependency lockfile.
- Use reproducible dependency installation.
- Audit direct and transitive dependencies.
- Apply least privilege to GitHub Actions.
- Review third-party CI actions and pin them appropriately.
- Never commit secrets.
- Generate an SBOM for published releases.
- Document vulnerability reporting in `SECURITY.md`.

## Development workflow

- Work in small, reviewable increments.
- Follow the approved implementation scope.
- Do not implement speculative features.
- Do not introduce breaking architectural changes without approval.
- Do not perform unrelated refactoring.
- Run relevant tests and quality checks before declaring a task complete.
- Report unresolved issues, assumptions, security implications, and test failures.
- Never claim that a test passed unless it was actually executed.

Local Git commits are permitted after completing and verifying approved tasks.

Explicit authorization is required for remote pushes, publications, releases,
destructive Git operations, and production deployment changes.

## Definition of done

A task is complete when:

- Its acceptance criteria are satisfied.
- Relevant tests pass.
- Static analysis and applicable security checks pass.
- Documentation reflects actual behavior.
- No secrets or deployment-specific assumptions have been introduced.
- Known limitations and unresolved issues are explicitly reported.
