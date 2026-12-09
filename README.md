# PiTGW

PiTGW (Pi Telegram Gateway) is a self-hosted gateway being developed to connect
Telegram to Pi Agent through Pi's native RPC interface.

Both commands support local configuration validation and sanitized inspection.
Use the separate settings in [the configuration specification](docs/configuration.md).
`--check-config` and `--show-config` run without starting Pi or connecting
to Telegram. On Linux, `pitgw-rpc --config PATH` starts the authenticated
local listener. Adapter operations return `unavailable` until their
application handlers are implemented. See the [socket deployment guide](docs/unix-transport.md).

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
