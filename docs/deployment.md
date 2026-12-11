# Initial deployment

The [systemd examples](../packaging/systemd) assume Debian or another Linux
host with a working system service manager, CPython 3.12–3.14 and Pi 1.8.0.
Use the units as administrator-owned templates. Adapt installation paths
and create separate unprivileged gateway and adapter accounts. Make the
adapter's primary group the socket group and grant only the gateway
membership in that group. Install Pi and any trusted adapter wrapper
outside home directories because the example units protect home.

Provision the Telegram credential exclusively for the gateway. Set explicit
numeric Telegram user IDs. Provision a private Pi profile or approved
environment for the adapter and configure its provider independently.
Check both TOML files locally with each executable's `--check-config`.
The adapter unit points HOME to its private state directory for the Pi profile.
Configure writable Pi state only under directories owned by the adapter.
Never share a service identity or database between services.

Run under systemd with `KillMode=control-group`, final SIGKILL enabled and
finite stop deadlines. Keep `Delegate=no`. The adapter requires a
readable unified cgroup v2 view at `/sys/fs/cgroup` that matches
`/proc/self/cgroup` inside the container. Before opening the registry or
socket, it verifies that its dedicated service cgroup contains only
itself and has no subgroups. Keep unrelated processes and background
startup commands out of that unit. Keep a private state directory and
let systemd provision and remove the runtime socket directory. Use conservative unit
memory and task limits. No cgroup delegation, additional capabilities,
seccomp policy, or special AppArmor profile is required by PiTGW.

Unprivileged Proxmox LXC is a deployment target conditional on systemd
working with its normal container restrictions. Before use, qualify
ownership and peer UIDs, credential access, Pi startup/restoration,
cancellation, and unit-wide cleanup after a crash or stubborn child.
Use `systemctl show -p ControlGroup pitgw-rpc.service` to identify the
unit and inspect its membership during validation. Verify that a
restart cannot accept IPC while a previous workload remains. If the
adapter reports unverified membership or remaining processes, stop the
unit and inspect its cgroup before starting it again.
Run the same checks on Debian. Keep host security profiles enabled.
macOS fixture tests do not qualify either deployment.

## Upgrade an existing Debian 13 LXC installation

These commands assume both existing units use the virtual environment at
`/opt/pitgw`. Confirm with `systemctl cat pitgw.service pitgw-rpc.service`
and adapt the path if needed. Keep using the deployed units, TOML files,
service accounts, Pi wrapper, credentials and state paths. The bundle's
systemd and TOML files are reference material for manual installation.
This update needs no database migration. Confirm the virtual environment
contains only installed software. Keep a protected backup of the
configuration, credentials and both state directories before upgrading.

From the copied bundle inside the LXC, verify the checksums and prepare a
local wheelhouse while the services are still running. Use the same
supported Python minor version as the service. On Debian, the system
Python needs its venv support installed.

```sh
set -eu
sha256sum -c SHA256SUMS
bundle=$PWD
stage=$(mktemp -d)
python3 -m venv "$stage/check"
"$stage/check/bin/python" -m pip download --only-binary=:all: --require-hashes \
  --dest "$stage/wheels" -r "$bundle/requirements.lock.txt"
```

Wait until Pi is idle. In the same root shell, stop the gateway and then
the adapter. Keep the prior environment at a rollback path and install the
new bundle into a fresh environment at the original path. This build still
uses the development version, so identify it by the bundle's commit and
checksums.

```sh
rollback="/opt/pitgw.rollback-$(date +%Y%m%d%H%M%S)"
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

Wait for the configured adapter socket and check the adapter journal. Then
start the gateway with `systemctl start pitgw.service`. From an authorized
private chat, check `/status`, continue an existing conversation, and send a
test prompt that produces formatted text and a long fenced code block.
Confirm that chunks arrive in order and the journal has no delivery errors.

If the upgrade fails, stop both services, move the new environment aside,
and move `$rollback` back to `/opt/pitgw` before restarting the adapter and
gateway in that order. Keep the live databases and transcripts in place
during rollback. The feature and its rollback use the same schema.

## Install, update and roll back with the deployment scripts

Build a bundle from an approved commit with
`packaging/build-bundle.sh COMMIT`. It includes the three entry points,
their shared helper, the wheel and source distribution, the commit ID and
hash-pinned runtime requirements. Copy the full bundle to a root-owned
directory on the target. Copy as root without preserving source ownership.
Bundle files and subdirectories must be owned by root and writable only by
root. Obtain the bundle and its checksum manifest through a trusted channel,
then run `sha256sum -c SHA256SUMS` before invoking the scripts. The manifest
checks integrity, and the trusted channel establishes provenance.

On initial installation, run as root inside the Debian LXC. Install Python
3.12–3.14 with venv support and install Pi 1.8.0 first. Package staging
requires public PyPI access. The executable or exec-style wrapper belongs
outside home directories because the units set `ProtectHome=yes`.

```sh
bash ./install.sh "$PWD" /absolute/path/to/pi-wrapper
```

The installer creates the service accounts, groups, private directories,
virtual environment, configuration templates and systemd units. It refuses
an existing installation or conflicting accounts. It leaves the services
stopped and disabled so the administrator can finish the configuration.
If provisioning fails after creating accounts or directories, inspect those
paths before retrying. The installer leaves them in place for inspection.
Set the authorized numeric IDs in `/etc/pitgw/gateway.toml`, create the
root-owned private Telegram credential file
`/etc/pitgw/credentials/telegram-token` with mode 0600, and provision Pi's
provider credentials separately under the adapter account. Use a protected
editor to create the credential file and keep its value out of commands.
Then start the adapter, wait for its socket, and start the gateway. Enable
the services at boot if desired.

For the first upgrade of an older manual deployment, stop both services
cleanly during an idle maintenance window and supply the full installed
commit ID. The script refuses live adoption because older adapters have no
admission lock. This adopts the existing environment without reinstalling
service accounts or regenerating configuration.

```sh
bash ./update.sh "$PWD" --adopt-stopped FULL_PREVIOUS_COMMIT_ID
```

For subsequent upgrades, run the new bundle's update script. It stages
dependencies and validates a candidate environment before downtime. It
then acquires the exclusive maintenance lock. On versions with lock support,
a prompt or session reset holds a shared lock through completion and cleanup.
An active operation makes the update exit without stopping either service.
While maintenance holds the lock, new mutations are rejected. The adapter can
still serve status and negotiate IPC, and the script verifies it opened
the same lock file. This check needs the adapter identity to be able to
inspect its service process's descriptors through `/proc`. If local security
policy blocks that check, keep the policy enabled and stop both services
cleanly during an idle maintenance window before invoking the update.
Finish reading any reply already being delivered before updating.

For a managed installation running an adopted version that predates
maintenance locking, schedule an idle maintenance window. Wait for active
operations and Telegram reply delivery to finish before starting the update.
Ask authorized users to avoid prompts and session resets until both services
restart. The older adapter can accept work until shutdown, which may
interrupt an operation. Run the standard update command below. It stages
packages and checks compatibility before stopping both services itself.

```sh
bash ./update.sh "$PWD"
bash ./rollback.sh
```

Rollback selects the previous environment after checking IPC and database
schema compatibility. The scripts keep a single previous environment and
record full commit IDs. An occupied `/opt/pitgw.previous` must have a
PiTGW-managed marker matching its installed commit. The scripts refuse an
unmarked or mismatched directory before staging or stopping services. Keep
manual backups at a separate path. Updates and rollbacks retain the existing
service enablement, TOML files, credentials, databases, transcripts and Pi
wrapper. After a swap,
they authenticate the adapter over the actual socket before starting the
gateway. The gateway check observes systemd liveness and restart count
during startup. Verify Telegram delivery from an authorized private chat.
A failed update restores the previous environment and attempts to restart
it. If automatic recovery cannot finish, the script prints the directory
containing the recovery files. Keep those files for inspection.

The scripts automate the documented system unit and installation paths,
including the root-owned `/opt/pitgw` virtual environment and the two
`/etc/pitgw` TOML files. Existing service usernames, Pi settings and
storage paths come from the deployed units and configuration. Custom unit
command lines require the manual procedure above. Use automation exclusively
for concurrent lifecycle changes during the maintenance window. An abrupt
host loss or SIGKILL during a swap can require manual recovery from
`/opt/.pitgw-deploy.*` or `/opt/pitgw.previous`.
