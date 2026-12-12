# PiTGW

PiTGW (Pi Telegram Gateway) lets you use [Pi Agent](https://github.com/earendil-works/pi)
from a private Telegram chat. Run it on a Linux host so you and other trusted
users can send prompts to Pi and read its replies from Telegram.

Each authorized user has a persistent conversation. You can check status,
request cancellation, or start a fresh conversation. The gateway shows a
typing indicator while Pi works and renders Markdown replies, with native
Telegram photos for eligible image URLs. One operation runs at a time across
the installation.

PiTGW runs as two services under separate Unix accounts. The gateway polls
Telegram and handles chat authorization and replies. The adapter runs Pi
and manages session associations. Pi selects the model and provider and runs
any tools the operator enables. See [architecture](docs/architecture.md) and
the [security model](docs/security.md) for the trust boundaries.

## Get started

You need Linux with systemd and cgroup v2, Python 3.12–3.14 (CPython),
Pi Agent 1.8.0, and a Telegram bot token. The standalone Pi Agent
distribution requires neither Node.js nor npm.

1. Follow the [deployment guide](docs/deployment.md#install-a-new-deployment).
2. Set up the [Telegram bot and user allowlist](docs/configuration.md#telegram-bot-and-authorized-users)
   and [Pi's provider and model](docs/configuration.md#pi-agent-and-model-provider).
3. Use the [Telegram command reference](docs/mvp.md#telegram-commands) to start
   a conversation.

The deployment guide covers [platform verification](docs/deployment.md#requirements-and-verification),
[updates and rollback](docs/deployment.md#update-and-roll-back) and
[troubleshooting](docs/deployment.md#troubleshooting). See
[Contributing](CONTRIBUTING.md) for development and tests.

[MIT license](LICENSE).
