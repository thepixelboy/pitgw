# RPC policy and conversation profile

## Policy scope

`restricted` is the default and exposes the core typed operations.
`custom` adds explicitly configured, supported capabilities. Unrestricted
exposes all PiTGW-supported capabilities through their defined handlers
and produces a startup warning. The current [v1 IPC registry](protocol.md)
contains four core methods and one optional read, `thinking_levels`.
Additional permissions have no effect on the Telegram command set.

Every mode enforces peer authentication, authorized routing, strict schemas,
resource limits, credential protection, per-user ownership, caller-independent
session paths and adapter-owned lifecycle. Every mode excludes queued
prompts, direct steering and follow-up, arbitrary or unknown native
commands, and modification of shared Pi profile settings. Shell-free
launch applies to PiTGW's own process creation. Administrator-approved Pi
extensions and tools, including MCP and Code Mode, can have separate shell
or process capabilities. Direct native bash RPC remains deferred beyond the
MVP pending demonstrated containment, cancellation and cleanup.

## Native command matrix

The native names, parameters and effects come from the tagged 1.8.0
[catalogue](pi-rpc-research.md#command-catalogue-and-proposed-policy).
Parameters omit the common `type` and optional native `id`. Mode columns
describe Phase 1B policy. The final column retains the conditions from the
research recommendations, including constraints on future capabilities.

- **Core** is reachable through a defined typed method.
- **Internal** is issued only by an adapter implementation path. Internal
  permissions cannot be enabled through custom configuration.
- **Opt-in** requires the supported native name in
  `security.rpc.additional_commands`. **Supported** makes the same defined
  handler available in unrestricted mode.
- **Reserved** retains the research classification for possible optional
  mediation. It has no v1 caller method and is rejected in configuration
  and at runtime. Supporting it requires a protocol and policy review.
- **Denied** is intentionally excluded from the caller surface. **Deferred**
  marks direct shell RPC and its control command for a post-MVP review.

Native dispatch is a finite mapping from validated operations to explicitly
constructed payloads. Validate native response types, correlate ID and
command inside the current child, and accept only allowlisted event shapes
with attributable lifecycle evidence. Scope native identifiers and all
projections to the owning session and child generation. Session selectors,
native IDs, error strings, model endpoints, transcript entries and tool
payloads remain inside the adapter. The one optional v1 method exposes
only a verified array of reasoning levels. Review the v1 optional scope
before implementation. The research's remaining optional candidates
stay reserved until their caller need and schemas are approved.

| Native RPC and purpose | Native parameters | Pi effect / success data | Restricted | Custom | Unrestricted | Adapter mediation |
| --- | --- | --- | --- | --- | --- | --- |
| `prompt` · submit input | `message: string`, `images?: Image[]`, `streamingBehavior?: "steer" or "followUp"` | Starts or queues a run, or lets a resource handle input. Returns disposition started, queued or handled. | Core | Core | Core | Text through conversation profile only. Reserve the slot before dispatch and omit images and queue flags. |
| `steer` · inject input before the next model call | `message: string`, `images?: Image[]` | Queues steering or input hook handles it. Returns `disposition: queued or handled`. | Denied | Denied | Denied | Reject in every mode. Steering queues and transforms input. |
| `follow_up` · inject input after current work | `message: string`, `images?: Image[]` | Queues follow-up or input hook handles it. Returns `disposition: queued or handled`. | Denied | Denied | Denied | Reject in every mode. Follow-up queues additional work. |
| `abort` · cancel active agent work | None | Cancels retry/compaction/branch summary and signals agent abort, then waits for session idle. No data. | Internal | Internal | Internal | Only through the timed cancellation path. Match the user's operation and current child. |
| `clear_queue` · discard pending input | None | Clears steering and follow-up queues and returns their text arrays. | Internal | Internal | Internal | Cancellation or recovery of an unexpected native queue. Discard returned queue contents. |
| `new_session` · replace conversation | `parentSession?: string` | Creates fresh session, which can record a parent path; returns `cancelled`. | Core | Core | Core | Typed replacement at the owner boundary. For a healthy session, omit parentSession and validate any veto. For an eligible damaged transcript, start a fresh child in separate storage without a native replacement call against the old session. Atomically publish the new association. |
| `get_state` · inspect session | None | Returns model and thinking state, streaming/compacting flags, queue modes/count, session file/ID/name, auto-compaction flag and message count. | Internal | Internal | Internal | Readiness and reconciliation probes. Status is an adapter snapshot. |
| `get_messages` · read messages | None | Returns `messages` from current session projection. | Denied | Reserved | Reserved | Same owner only. Bound output and filter sensitive blocks. No raw Telegram forwarding. |
| `set_model` · select model | `provider: string`, `modelId: string` | Changes selection and returns the model object. Can change provider, data destination and cost. | Denied | Reserved | Reserved | Idle only. Constrain to administrator-approved destinations and redact model metadata. |
| `cycle_model` · select next model | None | Changes selection. Returns `{model, thinkingLevel, isScoped}` or `null`. | Denied | Reserved | Reserved | Idle only. Allow only when the entire cycle stays within approved destinations. |
| `get_available_models` · inspect model catalogue | None | Returns `models` with configured metadata. | Denied | Reserved | Reserved | Redact endpoints and provider internals. Bound list size. |
| `set_thinking_level` · set reasoning level | `level: off, minimal, low, medium, high, xhigh, or max` | Changes session reasoning selection. No data. | Denied | Reserved | Reserved | Idle only. Validate target model support and execution budget. |
| `cycle_thinking_level` · select next supported level | None | Changes reasoning level. Returns `{level}` or `null`. | Denied | Reserved | Reserved | Idle only. Bound cost and execution time. |
| `get_available_thinking_levels` · inspect supported levels | None | Returns `levels`. | Denied | Opt-in | Supported | Cache only the validated enum array for the verified model and session generation, without starting Pi for a read. |
| `set_steering_mode` · change steering delivery | `mode: "all" or "one-at-a-time"` | Changes queue consumption and writes Pi profile settings. No data. | Denied | Denied | Denied | Reject changes to shared Pi profile settings. |
| `set_follow_up_mode` · change follow-up delivery | `mode: "all" or "one-at-a-time"` | Changes queue consumption and writes Pi profile settings. No data. | Denied | Denied | Denied | Reject changes to shared Pi profile settings. |
| `compact` · summarize context | `customInstructions?: string` | May call the model and append a summary. Returns summary, first retained entry, token estimates and optional usage/details. | Denied | Reserved | Reserved | Count as an active operation. Bound instructions, execution and outputs; use its own acknowledgement and completion rules. |
| `set_auto_compaction` · configure compaction | `enabled: boolean` | Writes the profile's auto-compaction setting. No data. | Denied | Denied | Denied | Reject writes to shared Pi profile settings. Budget any administrator-enabled compaction. |
| `set_auto_retry` · configure retry | `enabled: boolean` | Writes the profile's automatic retry setting. No data. | Denied | Denied | Denied | Reject writes to shared Pi profile settings. Budget retries within the operation. |
| `abort_retry` · interrupt backoff | None | Aborts retry path. No data. | Internal | Internal | Internal | Only if needed by verified cancellation. The native response cannot establish full cancellation. |
| `bash` · run a direct shell command | `command: string`, `excludeFromContext?: boolean` | Runs via Pi's shell path or extension hook. Can persist output and stream `bash_execution_update`. Returns output, exit code, cancellation/truncation flags and possibly spill path/error. | Deferred | Deferred | Deferred | Future host execution capability. Requires containment and cleanup evidence, a separate review and explicit typed mediation. |
| `abort_bash` · cancel direct shell work | None | Signals active direct bash. No data. | Deferred | Deferred | Deferred | Future native shell control tied to a tracked owner operation and bounded descendant cleanup. |
| `get_session_stats` · inspect token and cost usage | None | Returns counts, usage, cost, optional context usage and session metadata, including a file path when present. | Internal | Internal | Internal | Optional corroboration for safe status, subject to feature verification. Redact all native metadata. |
| `export_html` · write transcript export | `outputPath?: string` | Writes potentially sensitive HTML to disk. Returns `path`. | Denied | Denied | Denied | Deny transcript export in v1. A later design needs an adapter-owned destination and disclosure policy. |
| `switch_session` · open a different session | `sessionPath: string` | Reads or opens a path, may change cwd and runtime, returns `cancelled`. | Internal | Internal | Internal | Exact owned path only if internal switching is later enabled. v1 restoration starts Pi on an exact validated file. |
| `fork` · branch before a user message | `entryId: string` | Replaces current session with a derivative; returns `cancelled` and selected user `text` where present. | Denied | Reserved | Reserved | Idle only, verify entry in owned session and handle veto. Commit a new association only after validation. |
| `clone` · branch at the current leaf | None | Replaces session with a copy through its current leaf. Returns `cancelled`; fails if there is no leaf. | Denied | Reserved | Reserved | Same ownership and replacement rules as fork. Bound storage. |
| `get_fork_messages` · list fork points | None | Returns user text with `entryId`. | Denied | Reserved | Reserved | Bound and filter transcript output. Entry IDs are scoped to the current session. |
| `get_entries` · read persisted entries | `since?: string` | Returns `{entries, leafId}` after a given entry or all entries; unknown cursor errors. | Denied | Reserved | Reserved | Same owner only. May include inactive branches and extension data. Bound results and scope cursors to a session generation. |
| `get_tree` · read session tree | None | Returns `{tree, leafId}` with branch entries. | Denied | Reserved | Reserved | Same owner and transcript controls. Bound node count and nesting depth. |
| `get_last_assistant_text` · read last assistant text | None | Returns `{text}`, possibly null. | Internal | Internal | Internal | Never substitute historical text for current-operation final-message evidence. No v1 caller projection. |
| `set_session_name` · rename current session | `name: string` | Trims name, rejects empty and persists display metadata. No data. | Denied | Reserved | Reserved | Bound and sanitize names, require owning idle session. Never use a display name as an identifier or path. |
| `get_commands` · discover prompt-level commands | None | Returns names, descriptions, resource kinds and source metadata. | Internal | Internal | Internal | Diagnostics only if verified. Discovery is a snapshot and cannot authorize prompt syntax. |
| `extension_ui_response` · resolve a pending UI dialog | Pi-issued `id: string` plus exactly one of `value: string`, `confirmed: boolean`, `cancelled: true` | Resolves matching pending dialog. Unknown IDs are ignored. No normal command response. | Internal | Internal | Internal | Answer only a known pending dialog in the current child with cancellation. Bound all waits and reject unsolicited UI on the gateway socket. |

## Deterministic conversation input

The adapter setting is `security.prompt.profile = "conversation"`. It is
independent of `security.rpc.mode`. The deferred `native` profile is
invalid configuration in the MVP.

After private-chat and numeric-user authorization, classify the original
Telegram text at the gateway. The adapter repeats the plain-text check
for every `prompt` IPC request. All comparisons use Unicode scalar
values. Reject invalid Unicode and empty text or text consisting entirely
of the following fixed Unicode whitespace set:
U+0009–U+000D, U+0020, U+0085, U+00A0, U+1680, U+2000–U+200A,
U+2028–U+2029, U+202F, U+205F and U+3000.

1. Recognize gateway commands only when the entire message is one of
   `/start`, `/help`, `/new`, `/status`, or `/cancel`. The gateway also
   accepts exactly that command followed directly by `@` and its own
   Telegram bot username. Compare the bot username ASCII
   case-insensitively and the command spelling case-sensitively. Any
   arguments, surrounding whitespace, extra tokens or another bot
   suffix invalidate the command. Gateway commands map to gateway
   behavior or typed IPC methods.
2. For all other text, skip the fixed whitespace set for classification
   only. Reject if the first remaining character is ASCII slash
   U+002F. This covers unknown gateway commands, native extension and
   template names, skill syntax, repeated slashes, and paths starting
   with slash. Tell users that leading-slash input is unsupported.
   Gateway command tokens sent to the adapter as a `prompt` also fail.
3. Otherwise enforce the original UTF-8 byte limit and pass the original
   accepted text to Pi. Do not trim, normalize, case-fold, replace line
   endings, strip format characters or rewrite lookalikes. A slash inside
   a sentence, a Unicode slash lookalike or a slash following a non-whitespace
   format character is ordinary input under this rule.

| Original text (escapes shown) | Result |
| --- | --- |
| `/new` or `/new@ThisBot` for the local bot | Gateway session replacement |
| ` /new`, `/new\n`, `/new other` or `/unknown` | Rejected command |
| `\u00a0/skill:sample` or `//text` | Rejected leading slash |
| `\u200b/unknown` or `／new` (U+FF0F) | Accepted unchanged |
| ` Explain /tmp and café\n` | Accepted unchanged |
| `\t\u3000` | Rejected empty input |

Reject over-limit gateway commands before execution as well. Text errors
must not echo the original input. The gateway may label these errors in
its replies, while the adapter's protocol uses `invalid_request`.

## Trusted execution profile and runtime gates

Conversation filtering blocks direct dispatch of slash-prefixed input
through Pi's native prompt parser. Pi extension input hooks can still
transform, consume or reinterpret otherwise accepted text. Enabled tools
and extension code can read or change resources with the Pi service's OS
permissions. They can also start work after `agent_settled`, change session
state, or block on UI. PiTGW can police adapter routing and reject invalid
evidence. It cannot provide OS isolation for same-identity Pi processes
or prove the behavior of arbitrary installed extensions from wire records.

Administrators approve the installed Pi 1.8.0 build, wrapper, extension and
tool set, project configuration and resource sources together. Use a
profile shown to preserve owned-session semantics, avoid independent
unattributable work and complete headless operations with bounded
shutdown. MCP and Code Mode may be present when that profile is verified.
PiTGW never silently disables administrator tools or rewrites Pi's
configuration. A profile change requires restart and requalification.
Unknown interactive requests or autonomous work invalidate attribution
as described in [session lifecycle](session-lifecycle.md).

| Real capability | Evidence required before enablement |
| --- | --- |
| Start, probe and run prompts | Confirm exact 1.8.0 and wrapper behavior, clean framed streams, categorized input preservation, no implicit queue, ordered lifecycle and terminal evidence, and no autonomous replacement in the approved profile. Include status, retry, compaction, UI and post-settlement hooks. |
| Cancel and shut down | Test startup and prompt preflight, active work, late settle, UI waits, flush behavior, stuck processes and isolated child/descendant cleanup on Linux. |
| Create, promote and restore sessions | Verify exact selectors, no silent fallback, lazy creation, stable identity, ownership, vetoes and replacement crash windows with two users. |
| Optional `thinking_levels` | Verify tagged response schema, omission and malformed variants, model change invalidation and safe cached projection in each policy mode. |
| Any further mediation | Require approval of the typed schema and command-specific tests. Direct shell additionally needs independent process containment and cleanup evidence. |

Use deterministic subprocess simulators for automated dispatch, malformed
input, races, limits and failure cases. Keep real capability enablement
behind applicable runtime verification. Phase 1A supplies static
[upstream evidence and a test plan](pi-rpc-research.md).
