# PiTGW

PiTGW (Pi Telegram Gateway) is a self-hosted gateway being developed to connect
Telegram to Pi Agent through Pi's native RPC interface.

Milestone 0 provides two command-line scaffolds. Each supports help and
version output. The gateway and RPC adapter will be implemented in later
milestones.

## Local development

Use Python 3.12 or later and uv. Linux is the production target. macOS can run
the scaffolds and development checks.

```sh
uv sync --locked
uv run --locked pitgw --help
uv run --locked pitgw --version
uv run --locked pitgw-rpc --help
uv run --locked pitgw-rpc --version
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for quality checks and dependency
maintenance. The [MVP specification](docs/mvp.md) describes the planned scope
and milestone sequence.

PiTGW is licensed under the [MIT License](LICENSE).
