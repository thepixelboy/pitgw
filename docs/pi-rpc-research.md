# Pi 1.8.0 RPC research

> Historical upstream research. The policy proposals below predate the
> simplified MVP. See [current policy](rpc-policy.md) for implemented scope.


Phase 1A, 2026-12-09. The compatibility target is the upstream
`@earendil-works/pi-coding-agent` 1.8.0 release, tag `v1.8.0`, resolved to
commit `867444aa64f64a5dd69efe74a620530fa5fd37ea`. The package manifest and
changelog agree on the version. All Pi evidence below is pinned to that
commit. **Documented** refers to upstream's published contract at that
revision. **Source** refers to conclusions from static inspection.
**Verify** items require a later, separately authorized runtime check. The
deployed executable and wrapper have yet to be verified against this release.
[Release][release] · [Package manifest][package] · [Changelog][changelog]

## Native wire protocol

| Topic | Documented behavior or source finding |
| --- | --- |
| Framing | **Documented:** UTF-8 JSON objects, one per LF-terminated record, with optional CR before LF. Unicode U+2028 and U+2029 inside JSON strings are data. **Source:** the decoder buffers split UTF-8 and processes a final nonempty fragment at EOF. Pi's input reader accumulates a line without an adapter-level size cap. PiTGW should require complete LF framing on output, enforce byte limits before decoding, and reject invalid UTF-8, duplicate keys and non-finite numbers. [RPC framing][rpc-framing] · [JSONL reader][jsonl] |
| Commands and responses | **Documented:** stdin command has `type`, optional string `id`, and the command-specific fields below. The stdout response has `type: "response"`, `command`, `success`, and, where applicable, `data` on success or an `error` string on failure. Absent fields can be omitted from JSON. A few success payloads can be `null`. **Source:** parsing mostly casts to a TypeScript union before dispatch. The union is not a runtime schema validator. [RPC protocol][rpc-doc] · [Wire types][rpc-types] · [Dispatcher][rpc-mode] |
| Correlation | **Documented:** Pi echoes the command ID and processes commands asynchronously. Session events generally lack that ID. `bash_execution_update` echoes its originating ID when supplied. UI IDs belong to a separate exchange. **Proposal:** use unique adapter-generated native IDs and check both ID and command against the pending request for the current child. Route uncorrelated events by child, session generation and adapter-owned operation. Treat stale responses or conflicting IDs as protocol anomalies. [Correlation][rpc-correlation] · [Dispatcher][rpc-mode] |
| Errors | **Documented:** syntax errors produce an uncorrelated response for `command: "parse"`. **Source:** unknown commands and handler exceptions can yield command failures, while malformed objects can fall outside the typed response path. After successful prompt preflight, later failures are not returned as a second prompt response. Provider errors can surface in messages and retry events. Never expose raw native error strings or stderr to Telegram. [Errors][rpc-errors] · [Dispatcher][rpc-mode] |
| Readiness | **Source:** startup constructs the runtime, checks model selection, binds extensions and then attaches the stdin reader. It emits no dedicated ready record. The tagged client waits briefly and checks for early exit. **Proposal:** await a bounded, correlated `get_state` success and confirm expected storage identity and acceptable lifecycle state. A model in that response does not establish that a provider request will succeed. Race the probe against process/pipe failure and the startup deadline. [CLI startup][main] · [RPC startup][rpc-mode] · [Client][client] |
| Versioning | **Source:** no handshake, protocol-version field or version-query command appears in the wire union or dispatch. The reviewed RPC docs give no independent compatibility guarantee across Pi releases. Transcript format version 3 and the MCP protocols mentioned in the changelog are separate. **Proposal:** pin the installed release and wrapper provenance out of band and version PiTGW's socket envelope independently. [RPC docs][rpc-doc] · [Wire types][rpc-types] · [Session manager][session-manager] · [Changelog][changelog] |

Drain both output streams concurrently. Separate transport readiness, command
acknowledgement and operation deadlines. Bound pending IDs, line lengths and
aggregates even when Pi streams many small records. On malformed output,
incomplete framing at EOF, or child exit, fail affected operations safely.
An operation with an uncertain outcome must never be replayed automatically.
[RPC framing][rpc-framing] · [RPC client exit handling][client]

## Command catalogue and proposed policy

The 33 commands below are the normal RPC union and dispatch cases. The
additional UI reply record bypasses normal dispatch. Parameters exclude the
common `type` and optional `id`. A question mark marks an optional field.
`Image[]` holds `{type: "image", data: base64 string, mimeType: string}`
objects. MVP text handling should reject attachments and unknown fields.
The first three columns describe Pi; the remaining columns are proposals
pending review. Every permitted action still needs authentication, ownership
checks, schema validation and resource limits.
[Tagged command reference][command-doc] · [Wire types][rpc-types] · [Dispatcher][rpc-mode] · [Message types][message-types]

- **Core** permits the adapter's mapped MVP operation.
- **Internal** permits only an adapter-issued command or subprotocol reply.
- **Opt-in** requires an explicit custom-mode command allowance plus the stated mediation.
- **Mediated** permits a supported operation subject to the stated invariants.
- **Deny** gives the caller no command path in the proposed MVP. In unrestricted mode this needs explicit approval wherever it narrows the upstream surface.

| Command and purpose | Parameters | Pi effect / success data | Restricted | Custom | Unrestricted | Required mediation and security considerations |
| --- | --- | --- | --- | --- | --- | --- |
| `prompt` · submit input | `message: string`, `images?: Image[]`, `streamingBehavior?: "steer" or "followUp"` | Starts a run, queues work or lets a resource handle input. Returns `disposition: started, queued, or handled`. | Core | Core | Core | Reserve user's slot before dispatch. Text only, omit queue flag and enforce the approved prompt profile. |
| `steer` · inject input before the next model call | `message: string`, `images?: Image[]` | Queues steering or input hook handles it. Returns `disposition: queued or handled`. | Deny | Deny | Deny | Could queue work and transform input. Requires a scope change. |
| `follow_up` · inject input after current work | `message: string`, `images?: Image[]` | Queues follow-up or input hook handles it. Returns `disposition: queued or handled`. | Deny | Deny | Deny | Could queue work beyond the submitted prompt. Requires a scope change. |
| `abort` · cancel active agent work | None | Cancels retry/compaction/branch summary and signals agent abort, then waits for session idle. No data. | Core | Core | Core | Bind to user's active operation. Apply deadline and require reconciliation. Direct bash has separate cancellation. |
| `clear_queue` · discard pending input | None | Clears steering and follow-up queues and returns their text arrays. | Internal | Internal | Internal | Use for cancellation or recovery only. Discard returned text. Cannot retract already-delivered work. |
| `new_session` · replace conversation | `parentSession?: string` | Creates fresh session, which can record a parent path; returns `cancelled`. | Core | Core | Core | Idle only. Omit caller-supplied parent. Check veto and reconcile ownership before publishing new association. |
| `get_state` · inspect session | None | Returns model and thinking state, streaming/compacting flags, queue modes/count, session file/ID/name, auto-compaction flag and message count. | Core | Core | Core | Readiness and status. Expose a safe projection. Keep raw model metadata, path and routing information internal. |
| `get_messages` · read messages | None | Returns `messages` from current session projection. | Deny | Opt-in | Mediated | Same owner only. Bound output and filter sensitive blocks. No raw Telegram forwarding. |
| `set_model` · select model | `provider: string`, `modelId: string` | Changes selection and returns the model object. Can change provider, data destination and cost. | Deny | Opt-in | Mediated | Idle only. Constrain to administrator-approved destinations and redact model metadata. |
| `cycle_model` · select next model | None | Changes selection. Returns `{model, thinkingLevel, isScoped}` or `null`. | Deny | Opt-in | Mediated | Idle only. Allow only when the entire cycle stays within approved destinations. |
| `get_available_models` · inspect model catalogue | None | Returns `models` with configured metadata. | Deny | Opt-in | Mediated | Redact endpoints and provider internals. Bound list size. |
| `set_thinking_level` · set reasoning level | `level: off, minimal, low, medium, high, xhigh, or max` | Changes session reasoning selection. No data. | Deny | Opt-in | Mediated | Idle only. Validate target model support and execution budget. |
| `cycle_thinking_level` · select next supported level | None | Changes reasoning level. Returns `{level}` or `null`. | Deny | Opt-in | Mediated | Idle only. Bound cost and execution time. |
| `get_available_thinking_levels` · inspect supported levels | None | Returns `levels`. | Deny | Opt-in | Mediated | Bound result and keep it within the authorized session. |
| `set_steering_mode` · change steering delivery | `mode: "all" or "one-at-a-time"` | Changes queue consumption and writes Pi profile settings. No data. | Deny | Deny | Deny | Keep delivery policy administrator-owned and avoid writes to a shared profile. |
| `set_follow_up_mode` · change follow-up delivery | `mode: "all" or "one-at-a-time"` | Changes queue consumption and writes Pi profile settings. No data. | Deny | Deny | Deny | Same as steering mode. |
| `compact` · summarize context | `customInstructions?: string` | May call the model and append a summary. Returns summary, first retained entry, token estimates and optional usage/details. | Deny | Opt-in | Mediated | Count as an active operation. Bound instructions, execution and outputs; use its own acknowledgement and completion rules. |
| `set_auto_compaction` · configure compaction | `enabled: boolean` | Writes the profile's auto-compaction setting. No data. | Deny | Deny | Deny | Keep profile settings administrator-owned. Bound compaction independently. |
| `set_auto_retry` · configure retry | `enabled: boolean` | Writes the profile's automatic retry setting. No data. | Deny | Deny | Deny | Keep profile settings administrator-owned. Budget in-operation retry separately from adapter replay. |
| `abort_retry` · interrupt backoff | None | Aborts retry path. No data. | Internal | Internal | Mediated | Active owner only. Treat as a retry control, not proof of full cancellation. |
| `bash` · run a direct shell command | `command: string`, `excludeFromContext?: boolean` | Runs via Pi's shell path or extension hook. Can persist output and stream `bash_execution_update`. Returns output, exit code, cancellation/truncation flags and possibly spill path/error. | Deny | Deny pending decision | Deny pending decision | Direct host execution under Pi identity. Requires explicit approval of the settings example and security scope, a separate operation budget and demonstrated cleanup. No raw output or caller paths. |
| `abort_bash` · cancel direct shell work | None | Signals active direct bash. No data. | Deny | Internal if enabled | Internal if enabled | Correlate with tracked shell operation. Wait for its result or escalate. |
| `get_session_stats` · inspect token and cost usage | None | Returns counts, usage, cost, optional context usage and session metadata, including a file path when present. | Internal | Core | Core | Project only safe stats for the owner's status. Keep paths and sensitive metadata internal. |
| `export_html` · write transcript export | `outputPath?: string` | Writes potentially sensitive HTML to disk. Returns `path`. | Deny | Deny | Deny | A future mediated version would need a private adapter-chosen destination, limits and a disclosure policy. |
| `switch_session` · open a different session | `sessionPath: string` | Reads or opens a path, may change cwd and runtime, returns `cancelled`. | Internal | Internal | Mediated | Accept only an adapter-resolved owned handle when exposing this operation. Validate file identity, directory and recorded cwd. Reject raw paths in every mode. |
| `fork` · branch before a user message | `entryId: string` | Replaces current session with a derivative; returns `cancelled` and selected user `text` where present. | Deny | Opt-in | Mediated | Idle only, verify entry in owned session and handle veto. Commit a new association only after validation. |
| `clone` · branch at the current leaf | None | Replaces session with a copy through its current leaf. Returns `cancelled`; fails if there is no leaf. | Deny | Opt-in | Mediated | Same ownership and replacement rules as fork. Bound storage. |
| `get_fork_messages` · list fork points | None | Returns user text with `entryId`. | Deny | Opt-in | Mediated | Bound and filter transcript output. Entry IDs are scoped to the current session. |
| `get_entries` · read persisted entries | `since?: string` | Returns `{entries, leafId}` after a given entry or all entries; unknown cursor errors. | Deny | Opt-in | Mediated | Same owner only. May include inactive branches and extension data. Bound results and scope cursors to a session generation. |
| `get_tree` · read session tree | None | Returns `{tree, leafId}` with branch entries. | Deny | Opt-in | Mediated | Same owner and transcript controls. Bound node count and nesting depth. |
| `get_last_assistant_text` · read last assistant text | None | Returns `{text}`, possibly null. | Internal | Core | Core | Correlate with the current run. Never use as sole completion evidence because it can return earlier text. |
| `set_session_name` · rename current session | `name: string` | Trims name, rejects empty and persists display metadata. No data. | Deny | Opt-in | Mediated | Bound and sanitize names, require owning idle session. Never use a display name as an identifier or path. |
| `get_commands` · discover prompt-level commands | None | Returns names, descriptions, resource kinds and source metadata. | Internal | Opt-in | Mediated | Use diagnostically, redact paths and descriptions as needed. Discovery is a snapshot, not an authorization boundary. |
| `extension_ui_response` · resolve a pending UI dialog | Pi-issued `id: string` plus exactly one of `value: string`, `confirmed: boolean`, `cancelled: true` | Resolves matching pending dialog. Unknown IDs are ignored. No normal command response. | Internal | Internal | Internal | Correlate to child generation and method. MVP proposal is cancellation only, with bounded shutdown if the child cannot accept it. |

The steering, follow-up, compaction and retry setters write global
`settings.json` in the selected agent directory. Separate session
directories alone still allow these settings to spill between sessions
sharing that profile. No policy should allow arbitrary new request types
in unrestricted mode. The proposed denials,
especially direct shell, export and queued input, need an explicit
reconciliation with the wording in the approved specifications.
[Tagged command reference][command-doc] · [Session implementation][agent-session] · [Settings persistence][settings-source]

## Asynchronous event catalogue

Table fields are in addition to `type`. Fields whose runtime value is
undefined can be absent on the wire. The catalogue comes from the core event
union, the session event union, the wire projection and the RPC dispatcher.
[JSON event guide][json-doc] · [Core events][core-types] · [Session events][agent-session] · [Projection][json-event] · [Dispatcher][rpc-mode]

| Event | Payload and use |
| --- | --- |
| `agent_start` | No payload. Low-level run began. |
| `agent_end` | `messages, willRetry`. Low-level run ended. May precede another low-level run. |
| `agent_settled` | `aborted`. Run settlement marker. Does not itself carry a success outcome or request ID. |
| `turn_start` | No payload. Start of one low-level turn. |
| `turn_end` | `message, toolResults`. End of one turn. |
| `message_start`, `message_end` | `message`. The latter carries finalized content. Validate role and keep only current-operation text approved for delivery. |
| `message_update` | `usage, assistantMessageEvent`. Nested types are `start`, `text_start`, `text_delta`, `text_end`, `thinking_start`, `thinking_delta`, `thinking_end`, `toolcall_start`, `toolcall_delta`, `toolcall_end`, `done`, `error`. Wire projection removes cumulative `partial` and adds tool ID/name on `toolcall_start`. The tagged JSON guide gives fields for each nested type. |
| `tool_execution_start` | `toolCallId, toolName, args`, optional `parentToolCallId`. |
| `tool_execution_update` | `toolCallId, toolName, args, partialResult`, optional `parentToolCallId`. |
| `tool_execution_end` | `toolCallId, toolName, result, isError`, optional `durationMs, parentToolCallId`. |
| `queue_update` | `steering, followUp` arrays containing pending text. Classify any unexpected pending input without relaying text. |
| `entry_appended` | `entry` from an extension. Can occur during session startup. |
| `session_info_changed` | `name`, omitted when undefined. |
| `thinking_level_changed` | `level`. |
| `compaction_start` | `reason` is manual, threshold or overflow. |
| `compaction_end` | `reason, aborted, willRetry`, optional `result, errorMessage`. |
| `auto_retry_start` | `attempt, maxAttempts, delayMs, errorMessage`. |
| `auto_retry_end` | `success, attempt`, optional `finalError`. |
| `summarization_retry_scheduled` | `attempt, maxAttempts, delayMs, errorMessage`. |
| `summarization_retry_attempt_start` | `source` is branchSummary or compaction, with compaction `reason` when applicable. |
| `summarization_retry_finished` | No additional fields. |
| `bash_execution_update` | `delta` plus originating command `id` when supplied. Chunks can exceed the final response's aggregate output. |
| `extension_error` | `extensionPath, event, error`. RPC-only diagnostics. |
| `extension_ui_request` | `id, method` plus method payload. RPC-only subprotocol described below. |

### Extension UI

**Documented:** `select` carries a title and options, `confirm` a title and
message, `input` a title and optional placeholder, and `editor` a title and
optional prefill. The first three accept optional timeout metadata. The
one-way methods are `notify` (message and optional severity), `setStatus`
(key/text), `setWidget` (key/lines/placement), `setTitle` (title) and
`set_editor_text` (text). A cancellation resolves confirm to false and other
dialogs to an absent value. The editor implementation has no timer.
[UI reference][ui-doc] · [Wire types][rpc-types] · [Implementation][rpc-mode]

**Source:** initial session binding completes before input listeners are
attached. An extension that waits for UI during initial startup can block
readiness even if the client writes a cancellation reply into the pipe.
Later session replacements rebind extensions; responses during hook execution
and shutdown still need deadlines. **Proposal:** decline interactive extension
UI without exposing requests to Telegram. Treat an unresolved startup dialog
as an incompatible profile or startup failure. Test prompt, session
replacement and startup separately. [RPC startup and UI handling][rpc-mode]

## Agent lifecycle and one-operation invariant

**Documented:** a normal `prompt` acknowledgement reports `started`,
`queued` or `handled`. A handled prompt does not promise a corresponding
run. `agent_end` marks one low-level run. Recovery and continuation can
follow it. `agent_settled` ends automatic continuation for that run and has
an abort indicator, not an outcome code.
[Prompt reference][command-doc] · [Run lifecycle][rpc-run] · [Wire events][json-doc]

**Source:** `prompt` dispatch starts asynchronously. A registered slash
command can execute before compaction and busy checks. Plain input goes
through hooks and preparation, and model/auth preflight can fail. The
`started` response is emitted before the first request but after preparation
that can include compaction and extension hooks. A slash handler exception
can emit `extension_error` and still lead to `handled`. Buffer and attribute
events from before acknowledgement, and do not equate any acknowledgement
with successful provider completion. The tagged TypeScript `promptAndWait`
helper starts collecting before submission but unconditionally waits for
settlement. Its source is not an authoritative example for `handled`.
[Dispatcher][rpc-mode] · [Prompt and start paths][agent-session] · [Client helper][client]

**Source:** native steering and follow-up queues can continue work within or
after a low-level run. Internal provider retry, overflow recovery and
compaction are additional continuations. Extensions can add queued work or
request continuation at `turn_end` and `agent_before_settle`. Work requested
during `agent_settled` is deferred until settled handlers finish and can start
new work after the wire settlement event. Session idle flags do not describe
every command or hook, including direct shell execution and pending UI.
[Extension boundaries][extensions] · [Agent session][agent-session] · [Core loop][agent-loop]

**Proposed adapter behavior:**

1. Own a per-user operation slot across submission, acknowledgement and
   settlement or confirmed termination. Reserve it before native I/O and
   bind it to a child generation, including during startup. Reject a second
   user operation immediately. Keep status and cancellation available to the
   authorized owner. Do not rely on a polling observation of `isStreaming`.
2. Restrict ordinary prompts to text with no queue flag and forbid direct
   steering/follow-up. Treat `queued` or an unexpected queue as a profile or
   protocol violation. Derive a final result from the current run's validated
   messages, errors and settlement together. Treat an unattributable
   `handled` result or a spontaneous run as a separate outcome, with no
   assumption of successful prompt processing. A trusted, validated extension
   profile is a prerequisite if native lifecycle events are used for routing.
3. When cancelling, close admission, clear allowed native queues before
   abort where applicable, and correlate the abort response with settlement,
   the current operation and child health. Clearing is not atomic with
   dequeue or future extension activity. `abort` requests cancellation and
   waits for session idle, while `abort_retry` and `abort_bash` cover narrower
   paths. `abort` alone does not clear native queues. During asynchronous
   input or auth preflight, the active-run abort flag may not be set yet.
   An abort success can therefore precede a later start from that preflight.
   Keep the operation reserved and terminate the child if it cannot be
   shown to have settled by the deadline. Cancellation cannot reverse completed side effects.
4. On EOF, process exit, broken pipe or unconfirmed timeout, invalidate the
   child generation and fail pending commands. Classify uncertain work as
   interrupted with unknown outcome. Reopen only an owned session after
   reconciliation and do not reissue the interrupted prompt. Distinguish
   upstream in-operation retries from adapter replay. Agree on any tighter
   provider retry or extension continuation constraints before implementation.

[Abort and queues][command-doc] · [Abort and settlement source][agent-session] · [RPC process and shutdown][rpc-mode] · [Upstream exit tests, source only][exit-tests]

## Session management

- **Documented:** Pi persists tree-shaped JSONL sessions by default and restores
  the active branch. `--no-session` is ephemeral. `--session-dir` overrides
  `PI_CODING_AGENT_SESSION_DIR` and the `sessionDir` setting. Default storage
  derives from the agent directory and cwd. `--agent-dir` selects Pi
  configuration and affects default storage. Set an explicit adapter-managed
  session directory for each user. Opening an explicit file without an
  override does not make its parent the destination for new/forked sessions
  in this release. [CLI sessions][cli-sessions] · [Sessions][sessions] · [Format][session-format] · [1.8.0 changelog][changelog]
- **Documented:** `--session <path|id>` opens a path or full/partial ID;
  `--session-id <id>` opens an exact current-directory ID or creates it if
  missing. IDs use letters, digits, dot, underscore and hyphen and start/end
  alphanumeric. `--continue` selects the most recent session, `--resume`
  opens a selector, `--fork` derives a session and `--name` sets its display
  name. **Source:** ID discovery can fall back to prefix and other-project
  matches; the latter can enter a confirmation flow before the RPC loop.
  An explicit path may select a stored cwd. Reserve session and mode flags
  for the adapter. Do not use global or prefix lookup, implicit most-recent
  selection, or interactive startup as restoration. [CLI sessions][cli-sessions] · [CLI resolution][main]
- **Source:** a generated session ID and file path may exist in memory before
  a transcript is written. First persistence is lazy until a user or assistant
  message, with exclusive file creation. Opening an absent explicit path can
  create a new logical session at that path. An empty existing file can be
  initialized, and opening an older session can write a format migration.
  `get_state` alone cannot distinguish a durable transcript from a planned
  filename. Propose a separate provisional state for unused sessions and
  verified ID/path/cwd for durable sessions. A missing or mismatched durable
  transcript should surface as a recovery error. [Session manager][session-manager]
- **Documented and source:** `new_session` may record a `parentSession`
  backlink but creates fresh context. `switch_session` opens an explicit
  path and can change cwd. `fork(entryId)` branches before a selected user
  entry and can return its text. `clone` branches through the current leaf.
  Both replace the current runtime. Entries have their own IDs and parent
  links; they are not session IDs. There is no native tree-navigation command
  in the tagged RPC union; extension command context can navigate or change
  sessions. [Command reference][command-doc] · [Session format][session-format] · [Session runtime][session-runtime] · [RPC binding][rpc-mode]
- **Source:** `session_before_switch` can veto new or resume, and
  `session_before_fork` can veto fork and clone. Success with
  `data.cancelled: true` is a veto. Session replacement can abort work,
  invoke outgoing `session_shutdown`, rebuild the runtime and invoke incoming
  `session_start`. The native call and PiTGW's persistent association cannot
  be assumed to be transactional. Recheck the new state and publish the
  association only after verifying ownership and actual replacement.
  Test a crash between replacement, first file write and association update.
  [Session runtime][session-runtime] · [Extensions][extensions]

Unmediated `switch_session` and startup selectors can select foreign storage,
and `new_session` can accept a caller-chosen parent path. `fork` and
`clone` can change the live session without updating the adapter association.
`export_html` can copy sensitive history out of the managed directory.
Transcript reads, entry cursors and uncorrelated events must stay bound to the
owned generation. Resolve owned handles under protected roots, validate
regular files, stable identity, ownership and cwd, and test path replacement.
These controls protect adapter routing. Pi tools and extensions running under
a shared OS identity can have broader file access.
[Session runtime][session-runtime] · [Session manager][session-manager] · [Pi security guidance][pi-security]

## Prompt interpretation

| Input or capability | Pi 1.8.0 evidence | Proposed boundary |
| --- | --- | --- |
| Registered extension command | **Source:** a leading slash is checked against the extension registry before input handlers and busy logic. The command context can switch, create or fork sessions, navigate the tree and reload resources. [Prompt source][agent-session] · [RPC binding][rpc-mode] | Avoid exposing it in MVP. The direct RPC allowlist cannot block it once `prompt` is authorized. |
| Extension input hook | **Source:** receives source `rpc` and can transform or consume ordinary input before expansion. [Prompt source][agent-session] · [Extensions][extensions] | A leading-slash check helps with direct dispatch but cannot control an installed hook or later tool behavior. Qualify allowed extensions as part of deployment. |
| Skill invocation | **Source:** `/skill:name` loads a discovered skill's contents and prepends its context to the effective prompt; unknown names pass through. The native expansion checks the resource list directly. The skill-command discoverability setting is insufficient evidence of suppression. [Prompt source][agent-session] · [Skills][skills] · [Settings][settings] | Test `--no-skills` and explicit skill paths. Require deliberate administrator approval for loaded resources. |
| Prompt template | **Source:** a matching leading slash token expands template content and arguments after input hooks and skill handling. Template and extension-command parsing differ around whitespace. [Template source][templates] · [Prompt templates][template-doc] | Test resource disabling and ordinary input unchanged. Do not use `get_commands` as a stable allowlist. |
| Built-in slash or shell shorthand | **Documented:** terminal-only built-ins do not run through RPC prompt text. **Source:** RPC calls the session prompt method, which has no terminal `!` dispatch. A configured extension or hook can interpret similar text and an ordinary model prompt can request tool use. [RPC commands][command-doc] · [Terminal commands][slash] · [Prompt source][agent-session] | Keep PiTGW's Telegram commands explicit. Confirm unknown slash text, exclamation marks and Unicode survive as intended in the chosen profile. |
| Direct shell vs agent tools | **Documented and source:** `bash` is its own native command with shell side effects. An enabled agent shell tool, Codemode or other tools/extensions may execute actions through a normal prompt even when direct `bash` is denied. [RPC commands][command-doc] · [CLI tools][cli-tools] · [Pi security guidance][pi-security] | Apply tool and OS permissions independently. Keep the gateway's command allowlist distinct from the administrator's Pi tool configuration. |

The SDK has an internal option to skip extension-command dispatch and
skill/template expansion, but RPC `prompt` does not expose it. It would also
leave extension input hooks active. Pi provides separate resource flags
`--no-extensions`, `--no-skills` and `--no-prompt-templates`. Their explicit
load flags can still take effect. Special built-ins and replacement
extensions must be checked in the chosen profile. The flags change the
loaded deployment and should be administrator-controlled. **Proposed
decision:** choose an explicit conversational profile, qualify its
extensions and resource sources, and define how to handle unsupported
leading-slash messages. If full literal preservation is required even with
arbitrary extensions enabled, the reviewed RPC surface offers no enforced
literal-input switch. That is a blocker for that combination of requirements.
[CLI resources][cli-resources] · [Prompt source][agent-session] · [RPC prompt handler][rpc-mode]

## Execution environment and Linux supervision

- **Documented and source:** the npm package declares Node.js `>=22.19.0`.
  Pi documents `PI_CODING_AGENT_DIR`, `PI_CODING_AGENT_SESSION_DIR`,
  `PI_PACKAGE_DIR` and `PI_OFFLINE`. There is no universal provider secret
  or single required environment for every installation. A wrapper with an
  environment-based shebang may need `PATH`; default home lookup, temp
  storage, config, provider credentials, proxy/CA setup and extensions can
  add requirements. Test the minimal profile with deployment-provided
  paths instead of embedding defaults. `PI_OFFLINE` covers automatic Pi
  network activity, and is not an OS network isolation guarantee.
  [Package manifest][package] · [Environment variables][environment] · [Configuration][configuration] · [CLI startup][main]
- **Documented and source:** Pi can resolve credentials from its agent
  profile and provider-specific mechanisms. Pi's bundled RPC client spawns
  with broad inherited environment plus overrides; PiTGW should construct
  its own allowlist. Separate service identities and files. If using
  systemd credentials, an administrator wrapper can explicitly read the
  adapter unit's protected credential files from its credential directory.
  Determine whether downstream tools inherit each allowed variable or can
  read the same files. No credentials in argv, effective configuration or
  diagnostics. [Auth storage][auth-storage] · [Client spawn][client] · [Systemd credentials][systemd-exec]
- **Proposal for wrappers:** use an administrator-controlled absolute
  executable with structured arguments and a documented cwd. Prefer an
  exec-style wrapper so PID and signal handling stay predictable. Ensure
  the wrapper preserves stdin/stdout pipes, routes diagnostics to stderr,
  does not prompt, and cannot override reserved mode or session selection
  unexpectedly. Validate the real deployment separately. Source shows an
  output guard directs ordinary process stdout writes to stderr in RPC
  mode. Wrapper output, native writes or externally inherited descriptors
  still need testing. Drain bounded stdout and stderr independently.
  [CLI startup][main] · [Output guard][output-guard] · [RPC shutdown][rpc-mode]
- **Documented and source:** EOF, SIGTERM and SIGHUP initiate orderly shutdown.
  Repeated signals can force exit. The SIGTERM code path skips the final stdout
  flush; forced termination cannot be relied on for a terminal record or
  persistence. Pi explicitly tracks shell groups for cleanup. Linux process
  groups cover member processes, and do not establish whole-tree containment
  when descendants use separate groups. A systemd unit cgroup can cover
  service stop; stopping the whole unit is different from cancelling one
  user's child. Verify independent containment, bounded escalation and child
  reaping for both systemd and direct execution before making cleanup claims.
  [Shutdown contract][rpc-doc] · [Shutdown source][rpc-mode] · [Shell cleanup][shell] · [Linux kill(2)][linux-kill] · [systemd.kill][systemd-kill]

## Review decisions and potential blockers

| Priority | Specification question | Proposed resolution |
| --- | --- | --- |
| High | `AGENTS.md` and security §9.4 allow the supported unrestricted surface. Security §13 and MVP FR-008 require session ownership and prohibit queued prompts. | Approve the mandatory mediation and explicit denials in the matrix or revise the advertised meaning of unrestricted. Keep proposed policy separate until approved. |
| High | Architecture §§8–10 and MVP FR-003/008 assume one owned session and predictable ordinary input. Native extension commands can replace sessions and extensions can defer new work after settlement. | Define an acceptable extension/resource profile and literal-input behavior. Keep the unrestricted RPC policy independent from the profile. Require evidence that the chosen profile supports safe lifecycle attribution. |
| High | Configuration §5.3 illustrates custom `bash`, and the launch requirements forbid shell execution on the PiTGW side. Native `bash` delegates shell execution to Pi. | Clarify the launch rule and whether direct shell RPC belongs in custom or unrestricted MVP. Leave the existing example unchanged pending that review. |
| High | MVP FR-006/007 and `/new) require reliable restoration. A successful response or reported filename need not imply a durable file, and hooks can veto replacement. | Approve provisional versus durable state semantics, exact owned restoration and crash reconciliation. |
| Medium | Security §16 describes a configurable operations-per-user limit. MVP FR-008 and the accepted review fix it at one. Security §7 and configuration §5.1 also differ in identity terminology. | Preserve one as an invariant. Define peer authorization inputs separately from deployment UIDs, GIDs and service settings. |
| Medium | There is no native handshake and some extension profiles can block startup or settle ambiguously. | Adopt a release-pinned readiness probe, controlled profile and explicit unsupported-state behavior. Establish the initial Linux runtime and wrapper evidence before protocol assumptions become implementation dependencies. |

## Proposed empirical verification plan

Run only after separate authorization. Use a disposable Linux workspace,
fresh agent and per-user session directories, synthetic fixtures, no real
Telegram connection, no production credentials, and no outbound access.
For model work, use a test-only loopback provider or upstream-compatible
fixture that can produce deterministic events. Use the same versioned entry
point as the planned deployment and capture the version and wrapper digest.
The tagged upstream tests are useful read-only evidence and were not run here.
[Tagged JSONL tests][jsonl-tests] · [Prompt-response tests][prompt-tests] · [RPC exit tests][exit-tests]

| Test | Expected evidence |
| --- | --- |
| Wire and readiness | Compare exact request/response/event keys using raw captured bytes. Exercise Unicode separators, split UTF-8, CRLF, final LF/EOF behavior, malformed JSON, unknown commands and synthetic invalid records in a simulated peer. Probe immediate, delayed and failed startup, absent model and a stalled startup hook. Verify stderr separation, timeouts and strict adapter parsing. |
| Correlation and normal completion | Run concurrent read-only probes and a deterministic prompt. Check matching IDs and command values, early events, acknowledgement disposition, final assistant role/content, and settlement. Discard stale generations and reject unmatched or malformed replies safely. |
| Retry, busy and extension work | Force retry, overflow/compaction and multiple low-level runs. Verify a second gateway prompt is rejected before native dispatch and use separate lab probes to observe native queue semantics. Test an extension handled result, extension errors, action at `agent_before_settle`, and work deferred from a settled hook. Confirm no channel response is attributed to the wrong operation. |
| Cancellation and exit | Cancel during input preflight, a slow turn, retry backoff, compaction and pending UI. Compare abort with queue cleared versus intact for synthetic input. Kill or close the child at different stages, including with buffered output. Record cancellation outcome, child exit and replay-free recovery. |
| Extension UI | Load a synthetic extension with select, confirm, input and editor requests plus one-way notifications. Test matching and stale IDs, explicit rejection, no response, startup versus replacement, and unsupported methods. Observe whether deadlines and termination are required. |
| Sessions and ownership | Use two isolated users. Observe fresh session ID/path before the first write and after it; compare exact restoration, missing file, empty file, malformed file and wrong cwd. Exercise owned branch/fork/clone, switch/new vetoes and crash windows. Use synthetic paths to test rejection of cross-owner identifiers and file references in every policy mode. |
| Prompt interpretation | Use inert extension markers, a temporary skill and a template. Compare literal text across loaded and disabled resources, including tabs/whitespace, case, slash prefixes and exclamation marks. Test input hooks on ordinary text, explicit resource load overrides, and discovered command changes after reload. Demonstrate the distinction between denied direct shell RPC and a permitted inert tool invocation without granting real shell access. |
| Deployment and cleanup | Use only synthetic credential files and a minimal environment. Test direct execution and systemd with fixed trusted wrappers, child output isolation, separate identities, interrupted startup, stop timeouts and harmless descendants in separate process groups. Confirm cancelling one user leaves the other unaffected and verify the host's supported cgroup and credential mechanisms. |
| Policy and schema | Enumerate all known commands and UI methods against each approved policy, with malformed fields and unexpected events exercised via a simulated peer. Verify bounds on message bytes, aggregate output, pending requests and concurrent child count. |

Before Phase 1B, review the matrix, settle the prompt profile and unrestricted
semantics, and agree which compatibility experiments are required before
design or before enabling a real Pi backend. Phase 1A established static
evidence only. No Pi executable, upstream test or downloaded upstream code
was run.

[release]: https://github.com/earendil-works/pi/releases/tag/v1.8.0
[package]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/package.json
[changelog]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/CHANGELOG.md#180---2026-12-03
[rpc-doc]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md
[rpc-framing]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md#framing
[rpc-correlation]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md#correlate-commands-and-responses
[rpc-run]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md#run-lifecycle
[rpc-errors]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc.md#errors
[command-doc]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc-commands.md
[json-doc]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/json.md
[message-types]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/message-types.md
[ui-doc]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/rpc-extension-ui.md
[cli-sessions]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/cli.md#sessions
[cli-tools]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/cli.md#tools
[cli-resources]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/cli.md#resources
[sessions]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/sessions.md
[session-format]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/session-format.md
[extensions]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/extensions.md
[skills]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/skills.md
[settings]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/settings.md
[template-doc]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/prompt-templates.md
[slash]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/slash-commands.md
[environment]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/environment-variables.md
[configuration]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/configuration.md
[pi-security]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/security.md
[jsonl]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/jsonl.ts
[rpc-types]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/rpc-types.ts
[rpc-mode]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/rpc-mode.ts
[client]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/rpc/rpc-client.ts
[json-event]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/modes/json-event.ts
[main]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/main.ts
[agent-session]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/agent-session.ts
[session-manager]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/session-manager.ts
[session-runtime]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/agent-session-runtime.ts
[settings-source]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/settings-manager.ts
[templates]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/prompt-templates.ts
[core-types]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/agent/src/types.ts#L528
[agent-loop]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/agent/src/agent-loop.ts
[auth-storage]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/auth-storage.ts
[output-guard]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/core/output-guard.ts
[shell]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/src/utils/shell.ts
[jsonl-tests]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/test/rpc-jsonl.test.ts
[prompt-tests]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/test/rpc-prompt-response-semantics.test.ts
[exit-tests]: https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/test/rpc-client-process-exit.test.ts
[systemd-exec]: https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#Credentials
[systemd-kill]: https://www.freedesktop.org/software/systemd/man/262/systemd.kill.html
[linux-kill]: https://man7.org/linux/man-pages/man2/kill.2.html
