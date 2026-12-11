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
account names resolved at startup. Both services must point to the same
socket and use separate databases. See the [systemd examples](../packaging/systemd)
and the [startup steps](deployment.md#configure-and-start-the-services).

## Telegram bot and authorized users

Follow the [Telegram setup procedure](deployment.md#telegram-bot-and-authorized-users)
to create the bot, look up numeric sender IDs and populate the allowlist.

PiTGW accepts messages only from allowlisted users in their private chat
with the bot. Group messages and bot accounts are ignored. An empty list
denies access to everyone. Use sender IDs from Telegram updates. Unix
accounts and Telegram usernames serve different purposes.

For the supplied units, store the token as a single line in the root-owned
file `/etc/pitgw/credentials/telegram-token` with mode `0600`. The gateway
unit loads it as the systemd credential `telegram-token`. Keep Pi provider
credentials in the adapter's own profile.

The gateway selects the token from an explicit `telegram.token_file`, the
`telegram-token` systemd credential, or `PITGW_TELEGRAM_TOKEN`, in that
order. A configured token file must be a private regular file readable by
the gateway. An invalid selected credential prevents startup. Local checks
validate the token's format. Telegram verifies the token at connection time.

## Pi Agent and model provider

Follow the [Pi binary installation](deployment.md#install-the-official-pi-agent-binary-on-linux-x64)
and [adapter identity setup](deployment.md#pi-agent-and-model-provider) for
a managed deployment. Set `pi.executable` to its absolute executable path or an
administrator-controlled wrapper that passes PiTGW's arguments through to
Pi. The supplied units protect home directories, so place the executable,
wrapper, and their runtime dependencies where the adapter can reach them.
The adapter needs access to its working directory and write access to its
session directory.

Configure the provider, model and authentication in Pi's profile under
the adapter account. The supplied adapter unit sets `HOME` to
`/var/lib/pitgw-rpc` and the example configuration passes it through to Pi.
Alternatively, an administrator can use `pi.args` with `--agent-dir` and an
absolute profile path. If your provider requires an environment variable,
set it for the adapter service and explicitly include its name in
`pi.inherit_environment`. Keep secrets out of command arguments and the
gateway configuration. Pi handles provider requests and authentication.

`pi.enable_tools` and `pi.enable_extensions` are booleans, both defaulting
to false. CLI equivalents are `--enable-tools`, `--disable-tools`,
`--enable-extensions` and `--disable-extensions`. Administrators can use
approved Pi arguments and profiles to select enabled capabilities. PiTGW
owns native RPC mode, session directory and exact session restoration.
Skills and prompt templates are disabled for the conversation profile.
Only `per_operation` is accepted for the process strategy.
See [the trust boundaries](security.md) before enabling tools or extensions.
