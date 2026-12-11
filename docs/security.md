# Security

Authorize numeric Telegram user IDs in private chats. An empty allowlist denies
all users. Separate Unix users keep the bot credential and gateway state away
from Pi. The adapter trusts the authenticated gateway's asserted Telegram ID.
A matching Linux UID authenticates an OS account. Keep both service accounts
dedicated and restrict access to their credentials and files.

Run with private state directories, a protected socket parent, and distinct
service identities. Do not log prompts, responses, raw RPC, credential values
or provider details. Launch Pi with a structured argument vector and an
explicit environment allowlist. Keep provider credentials in administrator-
managed Pi configuration and out of the gateway. Keep the bot token out of
Pi's inherited environment and process arguments.

The gateway validates Markdown image URLs as strings and sends eligible
HTTPS URLs as text parameters. Telegram handles image resolution and
fetching. Ordinary link previews stay disabled, including for photo
fallbacks.

Tools and extensions are disabled by default. When enabled they run with the
adapter UID and may access its workspace, transcripts and provider
credentials. They can alter prompts and produce external side effects.
Authorize users who share the operator's trust boundary. Per-user transcript
routing prevents accidental history disclosure through PiTGW, while a trusted
extension can access files available to the adapter UID. Systemd manages the
service lifecycle and resource limits. Do not allow workload code to escape
the unit or intentionally detach background work.

Bound IPC framing, in-flight work, process I/O, execution and Telegram input.
Reject unknown methods and validate operation and generation identifiers.
Never replay a prompt after interruption or delivery loss. Reserve the global
operation slot through process cleanup and session reconciliation.

Protected ancestry, rejection of links and inode checks reduce filesystem
replacement risk. Python and Pi ultimately use pathnames, and a process with
the adapter UID or a privileged actor can change state between observations.
Use local filesystems and protect the parent directories from other users.
