# Deployment

Use the deployment bundle to install PiTGW and manage updates and rollback
on a Linux host. The scripts use the paths and units in the
[systemd examples](../packaging/systemd).

## Requirements and verification

- Linux with a working systemd system manager and unified cgroup v2.
  Debian 13 is the reference deployment. An unprivileged Linux container
  also needs a working system manager and a readable cgroup view that
  matches the adapter's own membership.
- CPython 3.12–3.14 with venv support. On Debian, install `python3-venv`
  for the system Python and `ca-certificates` for HTTPS. The Pi download
  example uses `curl`. Use `uv` on the build machine if building a bundle
  from source.
- [Pi Agent 1.8.0](https://github.com/earendil-works/pi/releases/tag/v1.8.0)
  installed separately, with a working provider and model for the adapter
  account. The Pi executable or an executable wrapper must be accessible
  under the unit's `ProtectHome=yes` setting. Place it and its runtime
  dependencies outside protected home directories.
- Outbound access to Telegram from the gateway and to any network
  endpoints required by the configured Pi provider or enabled tools.
  Managed install and update stage hash-pinned wheels from public PyPI.
  Provisioning and deployment changes require an administrator. The
  services run as separate unprivileged accounts.
- A [Telegram bot token and numeric user allowlist](#telegram-bot-and-authorized-users).

The repository's CI matrix runs tests on Linux x86-64 and
ARM64 with Python 3.12, 3.13 and 3.14. Automated coverage uses a simulated
Pi subprocess and mocked calls through the locked Telegram client
(`python-telegram-bot` 22.8). Earlier live validation on Debian
13 in a Linux container covered adoption, upgrade, rollback, Telegram
replies and session persistence. A clean install was validated on Debian 13
in an unprivileged Proxmox LXC with `nesting=1`, Python 3.13.5, systemd 257
and the standalone Pi 1.8.0 Linux x64 binary. This covered Telegram replies,
conversation continuity, automatic service startup and session persistence
across a full container reboot. Qualify your own host with the actual Pi
executable, provider and Telegram bot.

Pre-release live validation also covered managed updates, manual rollback,
automatic recovery after an injected startup failure, and preservation of
service state, credentials and persistent data. It exercised Telegram
conversation continuity and new sessions with a live Pi Agent, external
model provider and MCP integration. The revised provider failure
diagnostics and native retry handling were validated with automated RPC
tests. The live fault injection covered deployment startup and recovery.

### Check systemd and cgroup v2

Run these checks as root inside the target Linux host or guest. On Debian,
install venv support before checking `ensurepip`. Include the command-line
HTTPS client and CA certificates if following the download example below.

```sh
apt-get update && apt-get install python3-venv curl ca-certificates
```

```sh
(
  set -eu
  test "$(ps -p 1 -o comm=)" = systemd
  test -d /run/systemd/system
  systemctl show -p Version --value
  test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
  test -r /sys/fs/cgroup/cgroup.controllers
  membership=$(cat /proc/self/cgroup)
  case "$membership" in
    0::/*) ;;
    *) printf '%s\n' 'Expected unified cgroup membership' >&2; exit 1 ;;
  esac
  cgroup="/sys/fs/cgroup${membership#0::}"
  test -r "$cgroup/cgroup.procs"
  test -r "$cgroup/cgroup.stat"
  python3 -I -m ensurepip --version
)
```

These checks use the shell's cgroup view. Startup of the supplied units
also exercises systemd filesystem isolation and credential loading, and
the adapter checks its own service cgroup before opening the socket.
In the validated Proxmox LXC, systemd credential loading failed with
nesting disabled and succeeded with `nesting=1`. Treat that setting as part
of the validated configuration and check credential loading on other
hosts or container configurations. Keep the host and container security
profiles in place. See [host qualification](#qualify-the-host).

### Install the official Pi Agent binary on Linux x64

On Debian amd64 (`uname -m` reports `x86_64`), use the standalone
`pi-linux-x64.tar.gz` from the official Pi Agent 1.8.0 release. The
executable embeds the Bun runtime and needs no separate Node.js installation
for this setup. Keep the executable and the archive's adjacent runtime
assets together. Download both files from the same pinned upstream release.
[Pi Agent 1.8.0 assets](https://github.com/earendil-works/pi/releases/expanded_assets/v1.8.0) ·
[Pinned build configuration](https://raw.githubusercontent.com/earendil-works/pi/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/package.json)

Run as root inside the target. The example uses a new root-owned directory
outside protected home directories and outside PiTGW's installation path.
Verify the archive against the upstream manifest before extracting it.

```sh
(
  set -eu
  umask 022
  test "$(uname -m)" = x86_64
  pi_stage=$(mktemp -d)
  trap 'rm -rf -- "$pi_stage"' EXIT
  cd "$pi_stage"
  pi_release=https://github.com/earendil-works/pi/releases/download/v1.8.0
  curl -fsSLO "$pi_release/pi-linux-x64.tar.gz"
  curl -fsSLO "$pi_release/SHA256SUMS"
  grep -E '^[0-9a-f]{64}  pi-linux-x64\.tar\.gz$' SHA256SUMS |
    sha256sum --strict -c -
  mkdir -m 0755 /opt/pi-1.8.0
  tar --extract --gzip --file pi-linux-x64.tar.gz \
    --directory /opt/pi-1.8.0 --strip-components=1 \
    --no-same-owner --no-same-permissions
  /opt/pi-1.8.0/pi --version
)
```

Confirm the reported version is `1.8.0` before passing the executable to
the installer. Configure provider credentials after the installer creates
the adapter account.

## Install a new deployment

Obtain the deployment bundle for the revision you intend to install. To
build it from the source checkout, use `bash packaging/build-bundle.sh COMMIT`
with the intended commit. The resulting directory contains the wheel,
source distribution, hash-pinned runtime requirements, deployment scripts
and their checksum manifest. Open `docs/deployment.md` in the bundle for
the complete installation procedure. The source distribution includes the
other repository guides.

Obtain the bundle and its checksum manifest through a trusted channel.
Copy the entire directory as root without preserving source ownership.
For example, stage it at `/root/pitgw-bundle` inside the target. The bundle
directory, its `docs`, `packaging` and `packaging/systemd` directories,
`SHA256SUMS`, and all manifest-listed files must be owned by UID 0 inside
the guest and have group and other write bits clear. The required entries
must be real directories or regular files, as appropriate.

The installer checks every ancestor of the resolved bundle path, up to
`/`. Each ancestor must be root-owned and protected against group and
other writes, with an exception for root-owned sticky ancestors such as
`/tmp`. A root-owned bundle under a regular user's home directory fails
the ancestor check. Inspect the chain with `namei -l "$(pwd -P)"` from
the copied bundle directory.

Run the following as root from the bundle directory. Use the actual path
to Pi or its trusted wrapper if you installed it somewhere else.

```sh
sha256sum --strict -c SHA256SUMS &&
  bash ./install.sh "$PWD" /opt/pi-1.8.0/pi
```

The installer provisions the Unix accounts, groups, private state
directories, configuration templates, virtual environment and systemd
units. The services start out stopped and disabled. On a provisioning
failure, inspect any new accounts and paths before retrying. For an
existing installation, follow [the update procedure](#update-and-roll-back).

### Configure and start the services

Managed installs store the two TOML files in `/etc/pitgw` and the virtual
environment in `/opt/pitgw`. Configure Telegram and Pi while both services
are stopped, then start the adapter first.

#### Telegram bot and authorized users

1. In Telegram, open the official `@BotFather` chat and send `/newbot`.
   Follow the prompts and keep the resulting token private.
   [Telegram bot setup](https://core.telegram.org/bots/tutorial#obtain-your-bot-token)
2. As root, create a private token file. This command fails if the file
   already exists. Use a protected local editor to save just the token
   on one line. Keep it out of command arguments, browser history and
   copied output.

   ```sh
   (umask 077; set -C; : > /etc/pitgw/credentials/telegram-token)
   stat -c '%U %a' /etc/pitgw/credentials/telegram-token
   ```

   Confirm the output is `root 600`. The shipped gateway unit loads this
   file as the systemd credential `telegram-token`.
3. Before starting PiTGW, ask one intended user to send a unique setup
   message in a private chat with the bot, such as `/pitgw_id_example_71`.
   Pick a different marker for each lookup and set `marker` to that exact
   message in the snippet below. Use only one polling client at a time.
   The bot must have no active webhook.
   [Telegram `getUpdates`](https://core.telegram.org/bots/api#getupdates)

   Run this lookup as root on the target. It reads the token from the
   protected file and sends the request directly to Telegram over TLS.
   Its output contains only the matching numeric sender ID or a sanitized
   diagnostic.

   ```sh
   python3 -I - <<'PY'
   import json
   import re
   import ssl
   from contextlib import closing
   from http.client import HTTPException, HTTPSConnection
   from pathlib import Path

   marker = "/pitgw_id_example_71"
   try:
       path = Path("/etc/pitgw/credentials/telegram-token")
       token = path.read_text(encoding="ascii").removesuffix("\n")
       if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
           raise SystemExit("Check the bot token file format.")
       tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
       tls.load_default_certs()
       with closing(
           HTTPSConnection("api.telegram.org", timeout=10, context=tls)
       ) as client:
           client.request(
               "POST",
               f"/bot{token}/getUpdates",
               body='{"allowed_updates":["message"],"timeout":0}',
               headers={"Content-Type": "application/json"},
           )
           response = client.getresponse()
           if response.status != 200:
               raise SystemExit(f"Telegram getUpdates failed (HTTP {response.status}).")
           payload = json.load(response)
   except (HTTPException, OSError, ValueError):
       raise SystemExit("Could not read the token or retrieve Telegram updates.") from None

   if not isinstance(payload, dict) or not payload.get("ok"):
       raise SystemExit("Telegram rejected getUpdates.")
   sender_ids = set()
   for update in payload["result"]:
       message = update.get("message", {})
       sender = message.get("from", {})
       user_id = sender.get("id")
       if (
           message.get("text") == marker
           and message.get("chat", {}).get("type") == "private"
           and not sender.get("is_bot")
           and type(user_id) is int
       ):
           sender_ids.add(user_id)
   if len(sender_ids) != 1:
       raise SystemExit("Expected one private sender. Check the marker and try again.")
   print(sender_ids.pop())
   PY
   ```
   For HTTP 401, check the bot token. For HTTP 409, check for another
   poller or an active webhook. The lookup sends no offset to Telegram,
   so setup messages remain pending. A slash-prefixed marker is
   handled as a command-shaped message when the gateway starts.
4. Repeat for each trusted user, then edit the existing `[telegram]`
   section in `/etc/pitgw/gateway.toml`. Replace the illustrative ID with
   the numeric IDs collected above.

   ```toml
   [telegram]
   allowed_user_ids = [123456789]
   ```

An empty list denies access. PiTGW accepts messages from allowlisted users
in their private chat with the bot and ignores group messages and bot
accounts. Keep Pi provider credentials in the adapter's profile.

#### Pi Agent and model provider

Use the adapter account to set up and test Pi after provisioning. For a
managed install using the release-binary path above, the following opens
Pi in a terminal under the adapter's UID and primary group, using its
service home and work directory. Substitute the configured executable,
profile and work directory if customized. The command keeps this test
conversation in memory and disables tools and extensions.

```sh
runuser --pty -u pitgw-adapter -g pitgw-ipc -- \
  env -i HOME=/var/lib/pitgw-rpc PATH=/usr/local/bin:/usr/bin:/bin \
  TERM="${TERM:-xterm}" /bin/sh -c '
    umask 077
    cd /var/lib/pitgw-rpc/work || exit 1
    exec /opt/pi-1.8.0/pi --no-session --no-tools --no-extensions \
      --no-mcp --no-skills --no-prompt-templates
  '
```

In Pi's terminal, use `/login` for providers with interactive
authentication. Pi stores the result in the private `auth.json` in
its agent directory, which defaults to `/var/lib/pitgw-rpc/.pi/agent`
for the supplied unit. Use Pi's model picker to find the intended provider
and exact model ID. Exit Pi, then set `defaultProvider` and `defaultModel`
in the same profile's `settings.json`, preserving other settings. Use a
model the provider account can access and pay for if it is billed. Keep
the profile readable by the adapter and private to that account.

Run the same interactive command again from the adapter's work directory.
Check the model Pi selects on startup and send a simple test prompt
before switching models. This verifies the saved defaults with the
adapter identity. A successful prompt after manually switching models
only verifies the newly selected model.
[Pi's provider guide](https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/providers.md) ·
[Pi's settings reference](https://github.com/earendil-works/pi/blob/867444aa64f64a5dd69efe74a620530fa5fd37ea/packages/coding-agent/docs/settings.md#model-and-thinking)

If your provider uses environment-based authentication, provision it
privately for the adapter service and include the variable names in
`pi.inherit_environment`. The command above uses the profile-based
login. If you set an absolute `--agent-dir` in `pi.args`, use the same
option in the interactive test. Verify the provider again through
Telegram after startup to exercise the actual service environment.

#### Start and check both services

1. Run `systemctl start pitgw-rpc.service` as root. Check that the adapter
   stays active and that the configured socket exists. The adapter opens
   `/run/pitgw-rpc/rpc.sock` under the supplied unit.
2. With the adapter running, check the gateway configuration as root
   using the protected source token file. This flag applies only to the
   check. The installed gateway unit uses the systemd credential.

   ```sh
   /opt/pitgw/bin/pitgw --config /etc/pitgw/gateway.toml --check-config \
     --token-file /etc/pitgw/credentials/telegram-token &&
     systemctl start pitgw.service
   ```

   Local configuration checks cover account names, paths and credential
   format. Systemd creates the adapter's runtime directory on startup.
   A standalone adapter check with `pitgw-rpc --check-config` also needs
   that directory and the service's filesystem and group permissions.
3. From an authorized private chat, send `/start`, then send a simple
   prompt and check the reply. Try a follow-up that uses the conversation
   context. As a separate check, verify that an unlisted user receives no
   response. When ready, you can enable both units with
   `systemctl enable pitgw-rpc.service pitgw.service`.

## Update and roll back

Back up your configuration, credentials and both state directories before
maintenance. Use the same trusted bundle and checksum verification
procedure as for [installation](#install-a-new-deployment). Finish any
reply already being delivered before maintenance.

### Update a managed installation

From the new bundle directory, run as root:

```sh
bash ./update.sh "$PWD"
```

The script stages dependencies and checks installation compatibility
before downtime. It then acquires the exclusive maintenance lock. On
versions with lock support, a prompt or session reset holds a shared lock
through completion and cleanup. An active operation makes the update
exit before stopping either service. While maintenance holds the lock,
the adapter rejects new prompts and session resets. The script verifies
that the running adapter opened the same lock file. This requires the
adapter identity to be able to inspect its service process's descriptors
through `/proc`. If local security policy blocks this check, keep the
policy enabled and stop both services cleanly during an idle maintenance
window before updating. Start the intended services yourself after the
update if you stopped them for maintenance.

For a managed installation running an adopted version that predates
maintenance locking, schedule an idle maintenance window. Wait for active
operations and Telegram reply delivery to finish before starting the update.
Ask authorized users to avoid prompts and session resets until maintenance
is complete. The older adapter can accept work until shutdown, which may
interrupt an operation. The same update command stages packages and checks
compatibility before stopping both services itself.

### Adopt an older manual deployment

For the first upgrade of an older manual installation using the managed
paths and units, stop both services cleanly during an idle maintenance
window and supply the full installed commit ID. Adoption records the
existing environment and keeps its service accounts and configuration.

```sh
bash ./update.sh "$PWD" --adopt-stopped FULL_PREVIOUS_COMMIT_ID
```

Both units stay stopped after adoption. Follow [Start and check both
services](#start-and-check-both-services) when you are ready to start
them.

### Roll back a managed installation

From the verified bundle directory, run as root:

```sh
bash ./rollback.sh
```

Rollback selects the previous environment after checking IPC and database
schema compatibility. If the running version predates maintenance locking,
stop both units cleanly in an idle maintenance window before invoking
rollback. When updating again after rollback, follow the applicable
[standard update procedure](#update-a-managed-installation).

The scripts retain a single previous environment and record full commit
IDs. An occupied `/opt/pitgw.previous` must carry a managed rollback
marker matching its commit. Use a separate path for manual backups.
Updates and rollbacks retain TOML files, credentials, databases,
transcripts and the Pi wrapper.

The scripts record both units' runtime activity under the maintenance lock
just before stopping them. Only units that were active restart after the
swap. For example, an adapter-only installation keeps its gateway stopped.
Boot enablement is independent. A stopped enabled unit stays stopped and
enabled, and a running disabled unit restarts and stays disabled. The
scripts reject transitional states, pending service jobs, and a running
gateway with a stopped adapter. Wait for the units to settle before
retrying, and avoid changing service state during maintenance.

When restoring an active adapter, the scripts authenticate a connection
to its actual socket and check that the same systemd invocation remains
active through startup. For versions with maintenance locking, the same
invocation must also hold the adapter's lock file descriptor. If the
gateway was active, it starts after those checks and is checked for
liveness and unexpected restarts. When both units are
running, verify reply delivery and conversation persistence from an
authorized private chat. Automatic recovery after a failed swap uses the
same runtime snapshot when restoring the original environment. Before
swapping back, it checks that both services have stopped, including any
unit left in a failed state and any processes in descendant cgroups.
If recovery fails, keep the reported recovery directory for inspection.
After abrupt host loss or SIGKILL during a swap, inspect `/opt/.pitgw-deploy.*` and
`/opt/pitgw.previous` before retrying.

When rolling back to a version that predates maintenance locking, a
startup failure leaves that version installed. The legacy adapter may
already have admitted work by the time a startup check fails.

## Manual update for an existing installation

Use this procedure if your existing units use custom command lines.
The example assumes both units use the virtual environment at
`/opt/pitgw`. Confirm with `systemctl cat pitgw.service pitgw-rpc.service`
and adapt the path if needed. Keep the existing units, service accounts,
TOML files, Pi wrapper, credentials and state paths. Verify that the
current and target revisions use compatible IPC and database schemas
before reusing live state.

From the copied bundle directory, run as root. Verify the checksums and
stage packages using the same supported Python minor version as the services:

```sh
set -eu
sha256sum --strict -c SHA256SUMS
bundle=$PWD
stage=$(mktemp -d)
python3 -m venv "$stage/check"
"$stage/check/bin/python" -m pip download --only-binary=:all: --require-hashes \
  --dest "$stage/wheels" -r "$bundle/requirements.lock.txt"
```

Wait until Pi is idle and reply delivery has finished. In the same root
shell, preserve the old environment and install the new one at the path
used by the units:

```sh
rollback="/opt/pitgw.rollback-$(date +%Y%m%d-%H%M%S)"
test ! -e "$rollback"
systemctl stop pitgw.service
systemctl stop pitgw-rpc.service
mv /opt/pitgw "$rollback"
python3 -m venv /opt/pitgw
/opt/pitgw/bin/python -m pip install --no-index --find-links "$stage/wheels" \
  --require-hashes -r "$bundle/requirements.lock.txt"
/opt/pitgw/bin/python -m pip install --no-index --no-deps "$bundle"/pitgw-*.whl
/opt/pitgw/bin/python -m pip check
systemctl start pitgw-rpc.service
```

Wait for the configured adapter socket and check the adapter journal. Start
the gateway with `systemctl start pitgw.service`. Verify `/status`, an
existing conversation, and a formatted reply from an authorized private
chat. To roll back, stop the gateway and then the adapter, move the new
environment aside, and move `$rollback` back to `/opt/pitgw`. Start the
adapter first, wait for the socket, then start the gateway. Keep the live
databases and transcripts in place.

## Systemd deployment requirements

For custom deployments, use the [systemd examples](../packaging/systemd) as
administrator-owned templates. Create separate unprivileged accounts and
grant the gateway access to the adapter's socket group. Keep private
state and separate databases. Use `KillMode=control-group`, final SIGKILL
enabled, finite stop deadlines, `Delegate=no`, and unit memory and task
limits. Let systemd provision and remove the runtime socket directory.
Keep existing host and container security profiles enabled.

The adapter requires a readable unified cgroup v2 view at
`/sys/fs/cgroup` that matches `/proc/self/cgroup`. Before opening the
registry or socket, it verifies that its service cgroup contains only
itself and has no subgroups. Keep unrelated processes and background
startup commands outside that unit.

## Qualify the host

After both units start, confirm Telegram polling and a reply from real Pi.
Exercise cancellation, session restoration after restart, and reply loss
without prompt replay. Qualify Linux peer authentication, unit resource
limits, and descendant cleanup after a crash or stubborn child on the
target host. Use `systemctl show -p ControlGroup pitgw-rpc.service` to
locate the adapter's group. If systemd reports a mount namespace or
credential setup error, inspect the journals with the supplied unit
settings intact before treating the host as qualified.

## Troubleshooting

Start with the state and recent journal entries for the two units. Use
an account with permission to read the service journals.

```sh
systemctl status pitgw-rpc.service pitgw.service
journalctl -u pitgw-rpc.service -u pitgw.service -n 100 --no-pager
```

- **The bot is silent.** Check that the gateway is active, the chat is
  private, and the sender's numeric ID is allowlisted. Verify the gateway
  credential and outbound Telegram access. Use one poller per bot token
  and remove any webhook before using PiTGW polling.
- **The adapter is unavailable.** Check the adapter journal first. Verify
  that both TOML files use the same socket path and that the configured
  account names match the units. For a cgroup membership or cleanup
  error, identify the group with
  `systemctl show -p ControlGroup pitgw-rpc.service`. Stop the unit and
  inspect its cgroup before starting it again.
- **Pi starts but a prompt fails.** Filter the adapter journal for
  `adapter_operation_failed` and read its `stage`, `outcome`, `reason`
  and `detail` fields. A `provider_billing` detail can indicate HTTP 402.
  Check credits and access for Pi's persisted default provider and model.
  For `provider_auth`, check authentication under the adapter identity.
  For rate limits, timeouts or provider availability errors, check the
  provider's status and account limits. `provider_unknown` means the
  error did not match a known category. These categories are diagnostic
  hints. Share the structured line and versions, and keep raw RPC output,
  stderr, credentials and transcripts private.
- **The adapter reports a spawn, RPC or transcript failure.** For
  `stage=spawn`, check the configured executable, working directory and
  adapter access. For `unexpected_rpc`, `invalid_frame` or
  `unexpected_eof`, check the Pi version and launch settings. For
  `transcript_rejected` or `locator_changed`, check the adapter's configured
  working and session directories and their permissions. Keep the affected
  transcript in place for recovery.
- **Pi is busy or a result is uncertain.** Check `/status`. Only the
  user who started a prompt can request its cancellation. Wait for the
  operation to settle before sending another prompt. If `/status`
  reports that your conversation needs recovery, `/new` starts a fresh
  conversation while preserving the previous transcript.
- **An update or rollback stops early.** Read the script's diagnostic
  and the unit journals. For a busy adapter, retry in an idle window.
  Keep any recovery directory reported by the script.
