# Operation and session lifecycle

The adapter owns user associations, child supervision and the operation
slot. The gateway treats [IPC v1](protocol.md) admission, events and
status as authoritative. Pi 1.8.0 lifecycle signals and failure cases
are documented in the [tagged research](pi-rpc-research.md).
These are design rules with runtime verification gates.
The [session registry](session-registry.md) documents the Phase 2B
persistence implementation and the contract for process supervision.

## Operation state and child state

The operation state machine applies to each authorized numeric user.
`prompt` and `new_session` reserve the same slot. Status and cancellation
are controls and do not reserve a second slot. Store an admission and
its origin metadata before returning acceptance. Serialize reservation and
generation checks per user. Reject an occupied slot immediately without
queueing. Hold it through persistence reconciliation and termination.
Global child permits are separate and account for starting, running and
stopping children. Failed cleanup does not return the permit.

| State | Entry and responsibilities | Allowed next states |
| --- | --- | --- |
| `idle` | No operation admitted and no unresolved child, replacement or session issue. Validate request, policy, capacity and expected association before reservation. | `starting`, `recovery` on discovery of an inconsistency |
| `starting` | Slot reserved. Check ownership and exact restore plan, start a fresh child and probe it. For a prompt, validate native preflight and bind any early records to this admission. For replacement, prepare its intent before the first native session mutation. | `running`, `settling`, `cancelling`, `recovery`, `failed` |
| `running` | Native prompt reported `started` with attributable activity, or session mutation is in progress. One operation owns its child. | `settling`, `cancelling`, `recovery` |
| `settling` | Evidence is a terminal candidate. Drain and validate native evidence through child shutdown, then verify the resulting association and commit terminal metadata. | `idle`, `cancelling` before the terminal commit, `recovery`, `failed` |
| `cancelling` | Cancellation won the race with terminal commit. Close native admission, attempt timed native cancellation as applicable, and supervise shutdown. Suppress successful text delivery. | `idle`, `recovery`, `failed` |
| `recovery` | Child generation invalidated or association uncertain. Keep admission closed, prove cleanup and reconcile durable state. | `idle` after verification, `failed` if automatic reconciliation cannot proceed |
| `failed` | Ordinary admission remains closed because the session, configured profile or child cannot be used safely. A terminal summary can already exist. | `recovery` after a trusted change, or `starting` for eligible explicit transcript replacement |

A known pre-dispatch failure with no unresolved child or session issue may
settle as `failed` outcome and return to `idle`. State `failed`
represents an ongoing block, independent of the operation outcome.
Commit the terminal summary before retiring an operation. Retiring a
finished operation does not reopen admission while execution or cleanup
remains unresolved. When reconciliation leaves only verified owned
transcript damage, the adapter can report `failed` with no active
operation and admit the explicit replacement described below.
Read-only status never transitions an operation or starts a process.

Subprocess states are `stopped → starting → ready → stopping → reaped`.
A fault from an unreaped state enters stopping under supervision. If
termination cannot be confirmed, mark the child quarantined, retain its
permit and block affected admission. A fresh child gets a distinct
internal generation. Native IDs and output readers belong to that
generation. Invalidation fences delivery immediately. Continue bounded
drain and cleanup without treating later records as attributable outcomes
from a replacement child. Child generation changes even when the
durable session generation stays the same.

## Dispatch and completion

For each admitted native operation, install input/output watchers
before the first write. Start a child with the verified configuration
and correlate a bounded `get_state` probe. Validate expected session,
no pending queue and absence of unexpected activity. Readiness is a
startup condition. It gives no provider availability guarantee. Keep
separate startup, acknowledgement, execution, cancellation and shutdown
deadlines. The execution deadline begins at native dispatch, includes
in-run retries and compaction, and is never reset by activity. A response
can be a gateway admission while Pi is still in startup or preflight.

A prompt accepts exactly one `started` acknowledgement, attributable
run and message evidence, and a compatible `agent_settled`. Keep bounded
pre-acknowledgement records only when they can be classified in that
generation. `agent_end` is an intermediate milestone. A valid candidate
requires final assistant text from this operation, an outcome supported by
message and error evidence, coherent session identity, and no open
dialog, tool execution, pending queue, conflicting terminal evidence or
unattributed work. Pi's internally attributable retries and compaction may
continue within the same operation and time budget. Native `handled` with
unverifiable side effects and any `queued` disposition invalidate
attribution. Clean, correlated preflight rejection without any work is a
failure candidate.

Pi 1.8.0 exposes no barrier covering all deferred extension work after
`agent_settled`. Therefore v1 uses a fresh child per admitted native
operation, including session replacement. For a candidate, stop native
admission, request orderly EOF shutdown, drain until the child exits
and is reaped, and verify cleanup and storage before publishing the
outcome or releasing the slot. There is no reuse or timing-only quiet
window. A later run or queue entry, unexplained session change,
truncated stdout, unsafe child exit or unverified shutdown invalidates
the candidate. Session replacement similarly requires the correlated
native result, expected post-replacement state and verified cleanup.
Presence of an idle-looking `get_state` response, `abort` success or
child exit alone is insufficient. Startup hooks and extensions must
already qualify under the [conversation profile](rpc-policy.md).

The process boundary prevents later reuse of that child for a different
operation. It cannot retroactively prevent side effects during shutdown
or prove that a detached process or external tool actually stopped.
Check cleanup using the verified deployment mechanism and fail closed
when it cannot establish that the covered processes stopped. The MVP
`per_operation` strategy leaves no idle child between admissions. Startup,
execution, cancellation and shutdown deadlines cover all child phases, so
there is no independent idle timeout. Process supervision manages launch,
termination and cleanup evidence separately from session ownership and IPC.
Keep the MVP implementation specific to `per_operation`.

`persistent` is reserved for a future design and fails MVP configuration
validation. Reuse would require demonstrated lifecycle attribution,
extension quiescence, cancellation, session ownership and independent
process and descendant cleanup while retaining all existing invariants.

## Cancellation, timeouts and outcomes

A cancellation wins when its compare-and-set moves the active
`operation_id` and admission generation to `cancelling` before terminal
commit. Status can still read state. A cancellation before native
dispatch stops dispatch and supervises any starting child. After dispatch,
send native `clear_queue` when an unexpected queue is known and supported,
then `abort` within the cancellation deadline. Validate correlation and
check attributable abort evidence. Clearing and aborting cannot undo
work already delivered. During asynchronous preflight an idle-looking
abort response may precede a later start. In that case do not release
the slot or report confirmed cancellation from the acknowledgement.

After an attributable abort candidate, require the same verified
shutdown and session reconciliation used for completion. If stdin is already closed, record the cancellation request and continue
shutdown without issuing a native write. If completion or cancellation is
ambiguous or times out, invalidate the child
generation, close stdin, and use bounded process termination. The
shutdown budget covers graceful EOF and configured escalation to TERM
and then KILL, with a final reap and containment check. Use a single
shutdown budget across escalation stages. The normal cancellation
budget precedes that budget and never restarts it. In direct and systemd
deployments, terminate only the affected child's verified containment
group. A service-wide stop is a deployment operation. If containment
cannot be established, leave admission blocked and require intervention.
Never infer rollback of completed tool actions.

The protocol uses these finite outcomes and reasons. A reason is null
only for success. Only a successful prompt delivers text.

| Outcome | Meaning | Allowed reasons |
| --- | --- | --- |
| `succeeded` | Attributable successful completion and recovered or committed session, proved through the normal exit boundary. | null |
| `failed` | Known startup, native preflight or operation failure, known veto or exceeded output budget with safe termination and reconciliation. | `startup_failed`, `preflight_rejected`, `native_failure`, `session_vetoed`, `output_limit` |
| `cancelled` | Cancellation won before dispatch, dispatched work has attributable abort evidence plus verified shutdown and reconciliation, or an explicit fresh replacement was discarded before commit with cleanup and no unresolved execution verified. | `cancel_requested` |
| `interrupted` | Supervision ended the operation or detected child exit without a valid completion candidate, and termination and session identity are verified. No answer is available. Prior side effects may remain. | `process_exit`, `deadline_exceeded`, `adapter_restart` |
| `uncertain` | Execution, attribution, descendant cleanup or session integrity cannot be established. Never deliver a candidate answer. | `protocol_violation`, `completion_unverified`, `cancellation_unverified`, `cleanup_unverified`, `session_inconsistent`, `replacement_unverified`, `adapter_restart` |

If a cancelled or timed-out operation has ambiguous side effects or
completion evidence, use `uncertain` when the required recovery checks
cannot establish the outcome. Never replay a prompt after interruption,
adapter restart or loss of acknowledgement.

## Owned storage and persistence

Generate opaque adapter session IDs and generation UUIDs, distinct
from Pi's session ID, file name and entry IDs. Map each user to a
protected adapter-created directory under `pi.session_directory`, keyed
by an opaque storage identity. Launch Pi with that absolute directory.
Store only association and bounded lifecycle metadata in SQLite. An
association records owner, adapter session ID, generation, Pi ID and
relative transcript name when known, expected cwd and verified object
identity for persisted storage. Pi alone stores the transcript. Retain
metadata for the current association and any transition intent, and keep
previous transcripts on successful replacement. These files are never
selected by a caller or by scanning for the newest session.

| Persistence state | Contract |
| --- | --- |
| `provisional` | An allocated session has no verified durable transcript. A reported file path or enabled persistence is insufficient. Record whether native conversational work may have been dispatched before allowing any re-materialization. |
| `persisted` | Verify a present nonempty regular file with supported header/records, expected Pi ID, owner, protected path, approved cwd and stable object identity. Require Pi's state to agree. Preserve the association generation when promoting or restoring it. |
| `recovery_required` | The historical association or pending replacement cannot be verified. Preserve evidence and keep ordinary admission closed. No inferred new conversation or implicit fallback. |

A genuinely unused provisional session can be re-materialized after
verified child cleanup, a matching baseline directory inventory and
proof that no conversation was dispatched.
Bind its exact adapter association and verify Pi's new locator before
use. An absent transcript after possibly dispatched input is ambiguous
and enters `recovery_required`. An interrupted write that leaves a
partial, empty or conflicting transcript also requires recovery.
A previously persisted file that is missing, empty, malformed, symlinked,
replaced, or mismatched never becomes a new session automatically.

For a fresh association, start Pi without a resume selector in
adapter-managed storage and verify the resulting locator. For verified
durable history, pass `--session` with the exact absolute path derived
from owned storage and `--session-dir` with the user's directory.
Reject prefix lookup, most-recent selection, interactive selectors and
fallback creation. Validate source identity and cwd before starting and
after readiness. A provisionally unused association may have a missing
file by design. Where a new native locator is necessary in that case,
update it atomically under the same adapter generation before dispatch.
For an expected durable session, a path missing at any observation is a
failure even if Pi reports a new file under that name later.

Resolve each path relative to the anchored storage directory. Reject
escape, symbolic links in any traversed component, ambiguous relative
components, non-regular files, multiple hard links and unexpected
ownership or mode. Verify opened descriptor metadata and path object
identity before and after the handoff, using stable device and inode
identity for an existing file. Check record framing and supported
transcript identity in a bounded streaming validation. Validate the cwd
itself and compare its identity and recorded path to the configured
approved directory. Use descriptor-relative and no-follow filesystem
operations where supported. Pi consumes a pathname, so adapter validation
alone cannot close a race against a process with write access to the
same directory. Require protected directories and a trusted execution
profile. If that deployment cannot establish pathname safety, keep
restoration disabled. A trusted storage backup or migration that changes
object identity requires operator reconciliation.

## Recovery classification and explicit replacement

Expose one recovery reason in status. If several apply, use the first
applicable row. Re-evaluate the reason whenever evidence changes.

| Status reason | Evidence and admission |
| --- | --- |
| `cleanup_unverified` | Previous process cleanup, descendant cleanup or cessation of prior execution remains unresolved. Block all mutation. |
| `ownership_unverified` | The adapter cannot verify the user association or its protected storage ownership. Block all mutation. |
| `interrupted_reconciling` | An interrupted operation or replacement is reconcilable but checks are pending. Block mutation during checks. If the committed session verifies, return to idle and restore it exactly on a later request. Never replay the operation. |
| `transcript_unusable` | An owned transcript is missing, corrupt or inconsistent. Cleanup is confirmed, ownership is verified independently of the transcript, and there is no active operation or unresolved execution. Block prompts and allow only an explicit, generation-matched `new_session`. |

Return a null reason when no row applies, including failures limited to
an unavailable execution profile. In the eligible case, report
`session_state: "recovery_required"`, `state: "failed"` and
`active: null`. A prompt receives `recovery_required`. If the gateway
shows the recoverable option, tell the user that `/new` starts with
empty context and leaves prior transcript and evidence in storage.
That conversation cannot be resumed through the gateway after explicit
abandonment. Explain when process cleanup or ownership blocks replacement.
No separate administrative recovery subsystem is needed in the MVP.

Recheck the reason and expected generation atomically with reservation.
Create and record a fresh, empty adapter-owned session directory under
the user's protected storage, distinct from the damaged transcript's
directory. Start the qualified profile with this directory as its
`--session-dir` and no restore selector or parent reference. Use the
verified fresh launch as the replacement. Do not call native
`new_session` on the damaged session or open, resolve through, trust,
repair, rename or delete its transcript for replacement. Check the
reported new locator against the fresh directory. After verified child
shutdown, commit the new association with a new generation and the
appropriate persistence state. Record any new storage locator from the
adapter's intent, never from caller input.

## Atomic updates and restart recovery

For all `new_session` paths, preserve the old owned association until commit. The adapter
records a replacement intent with that association, expected generation
and new adapter session ID. For an eligible damaged session, the intent also records the new directory. If a valid owned session exists, restore it as
appropriate and use native `new_session` without `parentSession`, then
verify the reported fresh session identity. With no existing session, a
verified fresh launch can allocate the first association. A native
`cancelled: true` is a veto. Correlate the result and the post-replacement
probe to the same child and verify that the child still reports its
preflight locator. A provisionally relaunched child can have a different
locator from the prior provisional association. Retain the old association
if it still verifies and produce `failed/session_vetoed`. An inconsistent
veto enters recovery. Never promote a reported filename without file evidence.

For explicit replacement of a damaged transcript, cancellation before
commit suppresses publication of the fresh association and shuts down
any candidate child within the normal budgets. Keep the prior association
in `recovery_required` and preserve candidate files. Report cancellation
only if cleanup and absence of unresolved execution can be verified.
Otherwise report uncertainty and block admission. If commit won the
race, the new generation remains authoritative and cancellation is stale.

Commit the new association, its persistence state, operation summary,
and intent removal together in a durable SQLite transaction conditional
on the prior generation. During a prompt, commit any attachment of the
first association and the pre-dispatch uncertainty marker before writing
native input. On settlement, atomically promote a verified first
transcript and publish the terminal summary. Keep filesystem state
separate from the atomic database update. A crash can leave a newly
created but uncommitted file. Retain it for recovery without selecting it
automatically. Never copy transcript contents into SQLite.

Before yielding authorization to start an external child, consume its
one-shot claim and commit the possible launch, concrete incarnation,
durable containment identity and bounded filesystem baseline. Record the
directory and transcript identities and SHA-256 of verified transcript
bytes. For provisional storage record the expected directory inventory
and absent locator. Use the fresh directory for an explicit replacement
of damaged history. Keep lengthy inspection, fingerprinting and file
synchronization outside the write transaction, then recheck the
association, operation fence and inspected filesystem metadata before
committing. See the [supervisor boundary](session-registry.md#phase-2c-supervisor-contract).

On restart, invalidate all prior memory-only child generations. Before
admitting work, hold exclusive adapter ownership and reconcile durable
nonterminal operations and replacement intents. Prove cleanup of any
possible launch through its durable containment identity, including when
no process ID was published. Inspect the final filesystem state after
cleanup. Require the current transcript and directory evidence to
match the baseline, and independently reconcile any uncertain dispatch.
An absent dispatch marker and a structurally valid transcript cannot
establish that startup left the prior session unchanged. Matching
fingerprints establish equality at the observation points and leave
intervening writes and external side effects unknown.
The prior association remains authoritative if replacement never committed.
Use it only if it can be verified and no uncertain mutation could have
affected it. Otherwise mark `recovery_required`. A replacement committed
with its terminal metadata remains authoritative, even if the gateway
missed its event. For an uncommitted explicit replacement of a damaged
transcript, reconcile the intent and candidate child without opening the
damaged transcript. Keep the old association in `recovery_required`
and preserve candidate files without adopting them. Missing, changed
or contradictory baseline evidence keeps the attempt unresolved.
The user can explicitly request replacement again only after
the previous attempt is reconciled. If ownership, cleanup or execution
remains unresolved, keep mutation blocked. Orphan transcript retention
policy remains for later review. The gateway uses IPC status and never
resends the interrupted request.

The supervisor records the scope binding before atomic placement
and commits cleanup and the scope-removal marker together. It reserves
global capacity until cleanup is verified. For the worker and evidence
interfaces see the [process supervisor](process-supervisor.md#ownership-and-lifecycle).

## Verification before real Pi traffic

Use a simulated child to test admission/cancellation races, stale
generations, retry and late-event ordering, output budgets, shutdown
deadlines, lost connections and each crash boundary around dispatch,
replacement, promotion and terminal commit. On isolated Linux with
verified Pi 1.8.0, reproduce readiness and authentication preflight,
native vetoes, lazy file creation and exact restore, post-settlement
extension work, late UI, and bounded cancellation and cleanup with
harmless descendants under both systemd and direct execution. Check
session pathname safety and use two synthetic users to prove correct
routing. Test explicit replacement without opening the damaged transcript,
blocked cleanup and ownership cases, and cancellation and restart on both
sides of replacement commit. During deployment validation measure startup,
transcript restoration and extension initialization overhead, then assess
the engineering limits. No claims of runtime verification follow from
these design rules.
