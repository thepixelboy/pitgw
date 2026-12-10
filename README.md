# PiTGW

PiTGW is a self-hosted Telegram gateway for Pi Agent. It uses two Python
services and isolated per-user Pi transcripts. Authorized users can send
prompts, check status, cancel a run or start a fresh conversation.
The adapter runs one operation at a time without a queue.

The initial deployment targets Linux under systemd and Pi 1.8.0.
See the [deployment guide](docs/deployment.md) and
[configuration reference](docs/configuration.md). Tools and extensions
require administrator opt-in.

Develop with `uv sync --locked` and `uv run pytest`. Tests use synthetic Pi
and Telegram fixtures. Linux peer credentials, systemd behavior and real Pi
deployment require separate qualification.

MIT licensed.
