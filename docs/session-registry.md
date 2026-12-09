# Adapter session registry

Phase 2B implements the local persistence boundary for the
[operation and session lifecycle](session-lifecycle.md). The adapter
listener continues to return `unavailable`. The registry can be used
independently of IPC, Telegram and native Pi subprocesses.

## Database and filesystem

Use an existing, canonical, adapter-owned private directory for
`storage.database_path`, separate from `pi.session_directory`. Use a
local filesystem with SQLite locking and directory sync support. The
database uses schema version 1 and the PiTGW SQLite application ID. Its
four tables hold opaque owner storage identities, the committed and
pending session slots, one durable operation slot per user, and the
latest terminal summary per user. Writes take a SQLite
`BEGIN IMMEDIATE` transaction before checking state. Every operation
checks the registry identity and version. Opening an existing registry
also checks the schema and database integrity.

The registry creates the database exclusively with mode `0600`.
Existing database files and rollback journals must be regular files
with one link, mode `0600` and the adapter UID. SQLite manages the
rollback journal in DELETE mode with EXTRA synchronization. The
connection uses a 250 ms lock timeout and memory-backed temporary
storage. WAL and shared-memory sidecars are rejected. SQLite may
recover a valid hot rollback journal. Initialization leaves an
unverifiable database and journal in place for operator review. It
creates a new database only when the configured name is unused and
session storage contains no evidence. Use the deployment's protected
backup and restore procedures if the registry is lost.

The session root and adapter-created owner and session directories are
private to the adapter. Their names are randomly allocated UUIDs.
Stored device and inode identities fence the owner, current session
directory, approved working directory and persisted transcript.
Canonical ancestry must be owned by root or the adapter and protected
against other writers. Root-owned sticky ancestors such as the system
temporary directory are permitted above the private directory. Shares
with group or other write access are outside the contract.

A launch plan pins the registered transcript inode until readiness for
an exact restore. Transcript inspection uses descriptor-relative opens,
rejects symlinks, multiple hard links and unsafe ownership or mode, and
checks the named entry against the descriptor. It validates strict
JSON Lines, the Pi 1.8.0 version 3 header, session identity, cwd and
entry lineage. The engineering bounds are 64 MiB total, 8 MiB per
record and 100,000 entries. The validator reads conversation records
only to check their envelopes. The registry stores neither their
contents nor model, tool, or provider data. Promotion synchronizes the
verified file and its directory before publishing its durable
association. [Tagged Pi 1.8.0 session manager](https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/session-manager.ts)

SQLite and Pi still open files by pathname. Descriptor checks and
private ancestry reduce replacement risk. They cannot exclude a
privileged or same-UID process that can change the path between system
calls. Application ownership scopes admitted operations and prevents
cross-user session selection through PiTGW. A shared Pi execution
identity cannot isolate mutually untrusted tenants. Qualify the
execution profile and filesystem before enabling real restores.

## Phase 2C integration contract

- Open the registry after securing exclusive adapter service ownership.
  Call `begin_restart` before serving mutations and enumerate
  `recovery_operations`. Independent connections may read and write
  concurrent transactions, but a second live service must never run
  restart reconciliation against the first service's operations.
- Call `admit` with the authenticated route's asserted Telegram user,
  the typed operation and its expected generation. Keep the returned
  operation key. Its admission generation stays fixed even when a
  first prompt allocates a provisional association in the admission
  transaction.
- Commit `begin_child` before any launch. Keep the `launch_plan` context
  through exact startup and readiness. Supply a child-correlated
  `NativeSession` observation to `record_preflight`. Its cwd comes from
  verified launch and restore evidence. Pi 1.8.0's `get_state` reports
  the native session ID and file. Commit
  `mark_dispatch` before writing a native mutation. A healthy session
  replacement records the new locator after the correlated native
  result. When the launch plan marks a fresh replacement, use the
  candidate directory and launch without a resume selector or a native
  `new_session` call. This covers the first association and explicit
  replacement of a damaged transcript.
  Serialize the actual launch and native write with runtime cancellation.
  SQLite orders the durable markers and cannot make an OS write atomic
  with a cancellation transaction.
- Call `confirm_cleanup` only with evidence from verified containment
  for the exact operation and child token. A token records possible
  execution and cannot establish cleanup. Use deployment evidence to
  account for launches interrupted before they produced a PID.
- Call `finish` with a verified outcome and the final trusted Pi
  locator where needed. Cancellation and terminal publication compete
  on the same operation row. SQLite commits association changes,
  terminal metadata and slot retirement together. A verified veto or
  cancellation retains the prior association. For damaged transcript
  replacement, the registry checks the old directory ownership and
  uses fresh storage without reading the damaged transcript.
- On restart, `reconcile` keeps work blocked if cleanup remains
  unverified. If a durable dispatch marker could have affected the
  committed association, reconciliation also requires trusted
  `UnaffectedSessionEvidence` for that operation and generation.
  This proof may also establish that a failed or cancelled dispatch
  left a provisional session unused. A published uncertain terminal
  summary remains unchanged when later reconciliation clears the slot.
  `check_association` verifies an idle association without replaying
  work or selecting a replacement.

An interrupted replacement leaves the old association authoritative
until its candidate and terminal metadata both commit. The registry
preserves the prior transcript and any orphaned files or directories.
File inspection always follows an owned locator. It never searches for
a transcript to adopt. A successful replacement of unusable history
starts without that conversation's context, and the old history remains
outside the gateway's current association.

Registry calls are synchronous. Phase 2C must keep database and
filesystem work off the asyncio event loop and own the live operation
state and native attribution. Independent crash tests exercise SQLite
transaction boundaries. Synthetic cleanup attestations test the
registry contract, with containment and real Pi behavior still gated on
[deployment verification](session-lifecycle.md#verification-before-real-pi-traffic).
