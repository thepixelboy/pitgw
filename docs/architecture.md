# Architecture

PiTGW runs as two Python services on a Linux host under systemd. A prompt
travels from Telegram to the gateway, over a local Unix socket to the
adapter, and into Pi Agent. The reply returns along the same path.

| Component | Responsibility |
| --- | --- |
| Telegram | Delivers private bot messages, displays replies and typing indicators, and fetches eligible photo URLs. |
| PiTGW gateway (`pitgw`) | Polls Telegram, checks the sender's numeric ID, translates supported commands, and delivers formatted replies. |
| PiTGW adapter (`pitgw-rpc`) | Owns operation admission, starts and supervises Pi, and associates each authorized user with their transcript. |
| Pi Agent | Uses its configured model and provider, writes transcripts, and invokes administrator-enabled tools and extensions. |
| Model provider and external tools | The provider handles inference. Enabled tools or extensions may access local resources or contact other services under the adapter's permissions. |

The gateway and adapter run as separate unprivileged Unix users. A shared
IPC group grants access to the socket, and each endpoint checks its peer's
Linux UID with `SO_PEERCRED` before exchanging application data. See
[the protocol](protocol.md) and the [security model](security.md).

## Telegram replies

The gateway sends `sendChatAction` with `typing` as soon as the adapter
admits a prompt, then refreshes it about every four seconds while awaiting
the result. It stops on accepted cancellation, completion, failure,
disconnection or shutdown. The indicator applies only to admitted prompts.

Typing is best effort. Telegram can clear the indicator when a bot message
arrives, and the last action expires after at most five seconds. A fast
reply may arrive before the indicator is visible. Reply delivery proceeds
independently of typing failures. Telegram's `retry_after` can delay later
typing actions, including the first action for another prompt.
See [Telegram's `sendChatAction` documentation](https://core.telegram.org/bots/api#sendchataction).

The gateway renders assistant Markdown as escaped Telegram HTML, accepts
HTTP(S) links and disables link previews. It sends up to five Markdown
images as native photos in reply order. An eligible URL uses HTTPS and has
no embedded credentials. Telegram fetches the image URL directly and applies
its own image limits. When present, alt text supplies a caption of up to
1,024 UTF-16 units. Eligible images beyond the photo limit become links.
See [Telegram's `sendPhoto` documentation](https://core.telegram.org/bots/api#sendphoto).

The gateway retains at most 48 KiB of text and markup during rendering and
budgets at most 48 KiB for the rendered reply. Text, photos and the reserved
truncation notice share the 12-message limit. A photo and its text fallback
share one message slot. The byte budget reserves enough for either form.
A text message carries at most 4,096 UTF-16 units of visible text and 32 KiB
of HTML before parsing. The IPC response limit bounds Markdown input.

Splits prefer paragraph, line or word boundaries within Unicode extended
grapheme boundaries. A cluster too large for a message splits at a code
point. Fenced code keeps its whitespace and line endings as parsed. Visible
separators outside the code protect edge whitespace from Telegram's
message trimming. Telegram may still normalize characters such as tabs.

An explicit Telegram photo rejection replaces the photo with a text link.
An explicit formatting rejection retries that text message as plain text.
Text and photo delivery share a budget of two rate-limit retries and ten
seconds of waiting per reply. Other delivery failures stop the reply,
including an ambiguous photo timeout.

## Operation lifecycle

The adapter reserves one slot for the entire installation. Busy requests are
rejected immediately. Each accepted prompt starts a fresh Pi 1.8.0 process
using native JSON Lines RPC on stdin and stdout. Pi writes the transcript.
SQLite stores only the owned transcript locator, its identities, the
generation and an interruption marker. The gateway separately records
recent Telegram update IDs before submitting operations or rejecting
them for a busy adapter or rate limit. Managed deployments use a shared
admission lock for prompts and session resets. Deployment scripts acquire
it exclusively to quiesce admission before stopping the services.

On normal completion the adapter verifies native settlement and the end of
the RPC stream, reaps the process, checks its process group, and verifies the
transcript before returning text. Cancellation waits for abort evidence
before closing stdin, subject to the cancellation deadline. A bounded signal escalation targets the process group. If cleanup
cannot be established, the adapter stops admitting work and exits so systemd
can clean the service control group. Systemd owns the unit-wide resource
bounds and the stop and restart boundary. Before serving IPC, each
adapter instance verifies it is the only process in its service cgroup.

Process groups cover the trusted workload's ordinary children. Administrator-
approved Pi tools and extensions must not detach background work. This
architecture assumes trusted workloads and does not provide per-user OS
isolation. Real Pi and the target systemd host require qualification before
production. See [the deployment guide](deployment.md).
