# Adapter session registry

Phase 2B implements the local persistence boundary for the
[operation and session lifecycle](session-lifecycle.md). The adapter
listener continues to return `unavailable`. The registry can be used
independently of IPC, Telegram and native Pi subprocesses.

## Database and filesystem

Use an existing, canonical, adapter-owned private directory for
`storage.database_path`, separate from `pi.session_directory`. Use a
local filesystem with SQLite locking and directory sync support. The
database uses schema version 3 and the PiTGW SQLite application ID. Its
four tables hold opaque owner storage identities, the committed and
pending session slots, one durable operation slot per user, and the
latest terminal summary per user. Writes under `BEGIN IMMEDIATE`
recheck the operation and generation fence before applying changes.
Full transcript scans, fingerprinting and filesystem synchronization
run before the write transaction. Inside it, the registry checks the
captured rows and filesystem identities and stamps again. Each
operation checks registry identity and version. Opening an existing
registry also checks the schema and database integrity. Version 1
registries produce an error and are preserved for review.

An operation ID must differ from active and retained terminal IDs.
Once a terminal summary is superseded, UUIDv4 uniqueness is the
residual protection against reuse. Terminal retention remains one
summary per user.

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
entry lineage, including supported compaction, branch summaries and
branch-local context edit references. It accepts Pi's compaction
self-reference and separate root entries. The engineering bounds are
64 MiB total, 8 MiB per record, 100,000 transcript entries and 4,096
names in a provisional directory inventory. Content reconstruction
fields are validated against the tagged format. Provider-specific
message payloads and extension internals remain subject to profile
verification. The registry persists only metadata and fingerprints.
Promotion synchronizes the verified file and its directory before
publishing its association. [Tagged Pi 1.8.0 session manager](https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/session-manager.ts)

SQLite and Pi still open files by pathname. Descriptor checks and
private ancestry reduce replacement risk. They cannot exclude a
privileged or same-UID process that can change the path between system
calls. Application ownership scopes admitted operations and prevents
cross-user session selection through PiTGW. A shared Pi execution
identity cannot isolate mutually untrusted tenants. Qualify the
execution profile and filesystem before enabling real restores.

## Phase 2C supervisor contract

- Hold exclusive adapter service ownership for the lifetime of the
  service. Supply evidence of that ownership to `begin_restart` before
  serving mutations and enumerate `recovery_operations`. Independent
  database connections remain safe for concurrent transactions.
- Call `admit` with the authenticated route's asserted Telegram user,
  the typed operation and its expected generation. Keep the returned
  operation key. Its admission generation stays fixed even when a
  first prompt allocates a provisional association in the admission
  transaction.
- `begin_child` creates a claim. `launch_plan` atomically consumes it,
  commits the baseline and possible launch, and authorizes one concrete
  incarnation. Keep the plan context through startup and readiness.
  Bind the actual child through `confirm_started` using verified
  supervisor evidence. For a fresh replacement start in its candidate
  directory without a resume selector or a native `new_session` call.
  This applies to the first association and an eligible damaged session.
- Use the committed `NativeRequest` IDs on the child's native pipe.
  Bind each `NativeObservation` to the actual child, the matching
  request and its phase. Establish the cwd from verified launch and
  restore evidence. Pi 1.8.0's `get_state` reports the native session ID
  and file. Commit `mark_dispatch` before a native mutation. A healthy
  replacement records its success or veto using both the dispatch ID
  and a correlated replacement-state probe. Obtain a fresh terminal
  probe where required before shutdown. Serialize OS launch and native
  writes with runtime cancellation.
- The stored containment ID must address a durable, deployment-verifiable
  scope reserved for this exact incarnation before the external launch.
  The scope must account for all descendants and be discoverable or
  verifiably never created after restart, even before a PID is published.
  Issue cleanup evidence only after sealing the scope against further
  launch or execution and verifying that it is empty. Neither a claim,
  elapsed time, missing PID nor SQLite state establishes cleanup. The
  registry keeps capacity charged while containment is unresolved.
  The [Phase 2C.2 supervisor](process-supervisor.md) implements the delegated
  cgroups v2 boundary. Deployment qualification remains separate.
- `SupervisorEvidence` is an injected verifier for exclusive service
  ownership, concrete child registration, containment cleanup and
  unaffected-session receipts. Without a verifier, launch authorization
  and evidence-dependent operations fail closed. These contracts
  prevent accidental lifecycle confusion in trusted code. They provide
  no isolation from arbitrary code in the adapter process.
- Call `finish` with a verified outcome and a child-correlated terminal
  observation where required. Cancellation and terminal publication compete
  on the same operation row. SQLite commits association changes,
  terminal metadata and slot retirement together. A verified veto or
  cancellation retains the prior association. For damaged transcript
  replacement, the registry checks the old directory ownership and
  uses fresh storage without reading the damaged transcript.
- On restart, `reconcile` inspects prior launch storage only after
  containment cleanup. It compares transcript identity and SHA-256 or
  the provisional directory inventory against the committed baseline.
  A durable dispatch marker also requires an unaffected-session receipt
  scoped to the same child and association. An unresolved baseline or
  unexpected provisional file preserves the recovery block. A published
  uncertain terminal summary remains unchanged when later reconciliation
  clears the slot.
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
registry contract. Crash tests include a real SQLite hot-journal
rollback after process exit. Power-loss durability, Linux deployment
containment and real Pi behavior remain gated on
[deployment verification](session-lifecycle.md#verification-before-real-pi-traffic).
