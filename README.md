# PiTGW (Pi Telegram Gateway)

[![CI on main](https://github.com/thepixelboy/pitgw/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/thepixelboy/pitgw/actions/workflows/ci.yml?query=branch%3Amain)
[![Latest release](https://img.shields.io/github/v/release/thepixelboy/pitgw)](https://github.com/thepixelboy/pitgw/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.12–3.14](https://img.shields.io/badge/Python-3.12%20%E2%80%93%203.14-blue)](docs/deployment.md#requirements-and-verification)

PiTGW is a self-hosted gateway that lets you use [Pi Agent](https://github.com/earendil-works/pi)
from a private Telegram chat. It is intended for operators who run Pi on a
Linux host and want to share access with a small group of trusted users.

![Mock Telegram chat showing the PiTGW Demo bot starting a new conversation and replying with a formatted explanation of encryption](docs/assets/pitgw-demo.webp)

*Illustrative Telegram conversation — not an actual screenshot.*

## Features

- Private Telegram conversations with Pi Agent, with an independent,
  persistent session for each authorized user.
- Commands to start a new session, check operation status, and request
  cancellation. Each installation handles one operation at a time.
- Typing indicators while Pi works, Markdown replies, and native Telegram
  photos for eligible HTTPS image URLs.
- Operator control of models, providers, and tools through Pi configuration.
- Managed installation, updates, and rollback, with automatic recovery
  when an update or rollback fails.

## Architecture

The Telegram gateway (`pitgw`) polls Telegram, authorizes users, and delivers
replies. The Pi RPC adapter (`pitgw-rpc`) manages sessions and supervises Pi
processes. The two services authenticate each other over a local Unix
socket. Pi Agent uses the operator's configured model and provider and
runs the tools the operator enables. See the [architecture guide](docs/architecture.md).

## Security

- Separate unprivileged Unix identities and authenticated Unix socket IPC.
- Authorization by numeric Telegram user ID, limited to private chats.
- systemd service isolation and resource limits.
- Tools and extensions disabled by default.
- Hash-pinned Python dependencies and bundle checksum verification for
  managed deployments.

PiTGW assumes trusted users and operator-approved tools. Conversations are
separate within PiTGW, but share the adapter's OS permissions. Telegram
handles bot messages, the configured model provider receives inference
input, and enabled tools can access resources available to the adapter.
PiTGW provides no general-purpose sandbox for untrusted users or arbitrary code.
See the [security model](docs/security.md) and [vulnerability reporting policy](SECURITY.md#reporting-a-vulnerability).

## Get started

You need Linux with systemd and cgroup v2, Python 3.12–3.14 (CPython) with
venv support, Pi Agent 1.8.0, and a Telegram bot token. The standalone
Pi Agent distribution requires neither Node.js nor npm.

1. **[Download the latest release](https://github.com/thepixelboy/pitgw/releases/latest)**,
   then verify and install the deployment bundle using the
   [deployment guide](docs/deployment.md#install-a-new-deployment).
2. [Set up the Telegram bot and numeric user allowlist](docs/configuration.md#telegram-bot-and-authorized-users)
   and [configure Pi's provider and model](docs/configuration.md#pi-agent-and-model-provider).
3. [Start and check both services](docs/deployment.md#start-and-check-both-services),
   then open a private chat with the bot.

## Documentation

- [Deployment and installation](docs/deployment.md) · [Configuration](docs/configuration.md)
- [Architecture](docs/architecture.md) · [Security model](docs/security.md)
- [Telegram commands](docs/mvp.md#telegram-commands)
- [Updates and rollback](docs/deployment.md#update-and-roll-back) · [Troubleshooting](docs/deployment.md#troubleshooting)

## Contributing and license

[Contributing guide](CONTRIBUTING.md) · [Security policy](SECURITY.md) · [MIT license](LICENSE)
