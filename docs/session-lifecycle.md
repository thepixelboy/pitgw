# Sessions and operation lifecycle

SQLite schema v4 maps each Telegram user ID to an opaque generation directory
and optionally an exact native transcript name and ID. Directory and file
identities are checked during restoration. A new association is provisional
until Pi has saved a valid transcript. Paths and session selection are
adapter-owned. Creating a replacement uses a fresh directory, then switches
the association in a single transaction. Earlier transcripts and orphan
evidence remain on disk.

Status and cancellation remain available during an active prompt. The brief
SQLite association switch in `/new` runs atomically.
Admission reserves the global slot. The adapter validates storage and
commits an interruption marker before starting Pi. It checks a correlated
`get_state` before dispatch. Prompt acknowledgement confirms only that
generation started. Success requires settlement, acceptable final native
state, stream closure and child cleanup, then verified persistence. The
association remains pinned to the original generation throughout. Recovery
markers survive adapter interruption. Interrupted prompts are never replayed.

An assistant error can end one attempt while Pi continues with its own
retry. The adapter waits for settlement within the original execution
deadline and uses the final assistant outcome. A settled provider failure
with verified final state and clean shutdown leaves the interruption
marker and transcript evidence in place. A later successful attempt can
complete normally after transcript verification.

Cancellation is owner- and generation-bound. It can stop admission before
launch or request Pi's native abort during execution. Keep stdin open
until correlated abort acknowledgement and any required settlement arrive
or the cancellation deadline expires. If cancellation cannot be established,
report uncertainty. Process exit and signal delivery alone
are insufficient cleanup evidence. When group cleanup cannot be verified,
the adapter exits unsuccessfully and systemd owns exceptional unit cleanup.
Operations are never re-admitted in that adapter instance. The next
instance checks its systemd unit for leftover processes before opening IPC.

Missing, damaged or interrupted owned transcripts are preserved. An
explicit `/new` can replace the association once execution is no longer
active and the directory ownership is still verifiable. It does not open
the damaged transcript and does not restore prior conversational context.
Unsafe storage or a missing owned directory requires operator inspection.
A database from the archived architecture is preserved and rejected. Start
a new registry and fresh session root to qualify the MVP.

Lost response delivery is independent of execution. A disconnect can leave
an operation running. Status shows current state and whether a session needs
recovery. Response text and terminal summaries are not persisted for
redelivery. When metadata is unavailable the gateway describes the outcome
as unknown and tells the user to check status before trying again.
