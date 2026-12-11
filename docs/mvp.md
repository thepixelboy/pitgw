# Using PiTGW

Open a private chat with the bot using an [authorized Telegram account](configuration.md#telegram-bot-and-authorized-users).
Send ordinary text to prompt Pi. The next prompt continues your current
conversation, including after a PiTGW restart. The installation runs one
operation at a time. If Pi or reply delivery is busy, wait and submit a new
request when it is idle.

## Telegram commands

| Command | What it does |
| --- | --- |
| `/start`, `/help` | Show the bot's usage instructions. |
| `/status` | Check your active operation or whether your conversation needs recovery. |
| `/cancel` | Request cancellation of your active prompt. Check `/status` before sending another prompt. |
| `/new` | Start a new conversation and preserve the previous transcript on the host. Use this when `/status` reports that your conversation needs recovery. |

## Replies

PiTGW shows a best-effort typing indicator after a prompt is accepted.
Replies support Markdown formatting and links, with previews disabled.
Eligible HTTPS Markdown images can appear as native Telegram photos. Long
replies arrive in ordered chunks and may be truncated at the delivery limit.
See [Telegram reply behavior](architecture.md#telegram-replies) for limits
and fallback behavior.

If the bot reports an uncertain outcome, check `/status` before deciding
whether to send a new prompt. A run may have completed even when its reply
could not be delivered. See [troubleshooting](deployment.md#troubleshooting).

## Scope

Inbound attachments, interactive extension dialogs, direct native command
forwarding, streaming Telegram replies, automatic replay and historical
reply redelivery are outside the current scope. See the [security model](security.md)
for the intended audience and trust boundaries.
