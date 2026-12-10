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
