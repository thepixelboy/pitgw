# Milestone 0 specification review follow-up

The approved specifications stay in place until the relevant milestone
reviews. The MIT notice and GitHub Private Vulnerability Reporting method were
approved for the scaffold. Enable private reporting when the public repository
is created.

| Milestone | Decision or verification required |
| --- | --- |
| 1 · Protocol and configuration | Pin supported Pi versions and verify the RPC command and event catalogue, request correlation, readiness, completion, cancellation, and session restoration. Define the versioned IPC envelope before implementation. |
| 1 · Protocol and configuration | Apply mandatory session ownership and lifecycle protections in every RPC mode. Define how commands that select sessions, queue work, or run shell commands are mediated. Clarify the scope of the shell-free subprocess requirement for PiTGW launches and how it relates to Pi capabilities. |
| 1 · Protocol and configuration | Specify one active operation per user as a mandatory invariant. Distinguish application peer identity configuration, including name-to-UID resolution and any numeric UID support, from deployment service identities and groups. |
| 1 · Protocol and configuration | Review extension commands, skill invocations, and template interpretation before implementing RPC prompt handling. Define supported text behavior and test it against the pinned Pi versions. |
| 2 · RPC adapter | Verify child and descendant cleanup on Linux under systemd and direct execution, including adapter failure and escalation after a timeout. Test socket ownership, permissions, and peer credentials under separate service identities. |
| 3 · Telegram gateway | Verify polling acknowledgement and persistent deduplication semantics before gateway implementation. Test crash windows around durable recording, polling offset advancement, and dispatch, including update-ID behavior after inactivity. |
| 4–5 · Hardening and deployment validation | Verify wrapper and systemd credential delivery, measure the proposed resource limits, and validate hardening with the supported deployment. Keep credentialed end-to-end testing outside public CI. |
| 6 · Release preparation | Review redistribution obligations, including LGPL requirements for any bundle containing the Telegram library, and generate the release SBOM. |
