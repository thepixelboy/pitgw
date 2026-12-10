# Configuration

Each service reads its own TOML. CLI overrides TOML, followed by secure
defaults. Unknown settings and invalid values fail closed. Use `--help` for
CLI options, `--check-config` for local validation and `--show-config` for
redacted inspection. Repeat an explicit list flag to replace the TOML list.
Use the corresponding `--clear-…` flag to supply an empty list.

| Section | Key configuration |
| --- | --- |
| Gateway `telegram` | `allowed_user_ids` defaults to empty. Optional `token_file` and `poll_timeout_seconds`. |
| Gateway `rpc` | Required `socket_path` and `expected_adapter_user`. Optional connect and response deadlines. |
| Adapter `server` | Required `socket_path`. Configure `allowed_peer_users`, `socket_group` and socket permissions. Connection and frame limits apply. |
| Adapter `pi` | Required absolute `executable`, `working_directory` and `session_directory`. Optional `args` and `inherit_environment`. |
| Both `storage` | Required `database_path`. Use a separate private database for each service. |
| Both `limits` and `logging` | Set input, output, timeout and rate bounds as applicable. The adapter accepts only one active process. |

The expected adapter user and allowed gateway peers are exact local Unix
account names resolved at startup. They are separate from Telegram IDs.
Runtime execution needs Linux under systemd. Configuration inspection works
without making network requests.

`pi.enable_tools` and `pi.enable_extensions` are booleans, both defaulting
to false. CLI equivalents are `--enable-tools`, `--disable-tools`,
`--enable-extensions` and `--disable-extensions`. Administrators can use
approved Pi arguments and profiles to select enabled capabilities. PiTGW
owns native RPC mode, session directory and exact session restoration.
Skills and prompt templates are disabled for the conversation profile.
Only `per_operation` is accepted for the process strategy.

Token precedence is explicit private file, systemd credential
`telegram-token`, then `PITGW_TELEGRAM_TOKEN`. An invalid selected credential
fails closed. Local syntax validation cannot establish Telegram authenticity.
Provider-specific configuration belongs to Pi. See the [systemd
examples](../packaging/systemd) for concrete configurations.
