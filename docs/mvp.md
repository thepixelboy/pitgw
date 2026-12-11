# MVP

The functional MVP accepts text in private Telegram chats from explicitly
authorized users. It supports `/start`, `/help`, `/status`, `/cancel` and
`/new`. It submits text through the adapter to a fresh Pi process and
delivers a Markdown-formatted Telegram reply in one or more bounded messages.
Replies can include native photos from eligible HTTPS Markdown image URLs.
Each user has independent persistent history. The entire installation has one
active operation and no queue.

The initial supported deployment has two Python services, separate Unix
accounts, authenticated local IPC and systemd. Tools and extensions are
administrator opt-ins. The deployment targets trusted users and trusted
workload profiles.

Inbound attachments, interactive extension dialogs, direct native command
forwarding, streaming Telegram replies, automatic replay and historical
reply redelivery are outside the MVP. Linux/systemd and real Pi 1.8.0
qualification are required before production deployment.
