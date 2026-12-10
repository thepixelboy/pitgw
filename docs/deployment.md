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
finite stop deadlines. Keep a private state directory and let systemd
provision and remove the runtime socket directory. Use conservative unit
memory and task limits. No cgroup delegation, additional capabilities,
seccomp policy, or special AppArmor profile is required by PiTGW.

Unprivileged Proxmox LXC is a deployment target conditional on systemd
working with its normal container restrictions. Before use, qualify
ownership and peer UIDs, credential access, Pi startup/restoration,
cancellation, and unit-wide cleanup after a crash or stubborn child. Verify that a service
restart cannot admit work while a previous workload remains unresolved.
Run the same checks on Debian. Keep host security profiles enabled.
macOS fixture tests do not qualify either deployment.
