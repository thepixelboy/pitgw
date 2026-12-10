# Linux process supervisor

Phase 2C.2 implements the private launch and cleanup boundary before
the native Pi RPC client and operation coordinator. The IPC listener
continues to reject production operation methods. The supervisor is
invoked explicitly by its future caller. Configuration inspection
does not construct it or execute any workload.

## Ownership and lifecycle

`Supervisor` takes the validated adapter settings and administrator
provisioning inputs for the cgroup root, supervisor leaf, qualification
record, and finite per-operation task budget. It opens the registry under
an exclusive lock beside the database. Call `recover()` before
`launch()`. Launch and shutdown are blocking worker interfaces. The
future coordinator must keep them off the event loop, hold the launch
context through native preflight, and relinquish its borrowed pipe ends
before calling `stop()`. It must also treat unresolved cleanup as a
retained permit and stop accepting new work before supervisor shutdown.

The C11 Limited API extension receives eight borrowed descriptors,
bounded argv and environment snapshots, one validated AppArmor stack
name, and a preallocated result buffer for PID and pidfd. The process
object owns the pidfd and parent pipe ends. The child closes inherited
copies before the gate, applies a workload-only seccomp filter and adds
the AppArmor profile, and reports a fixed setup status. After the adapter
checks membership and the effective kernel confinement, an exact
registry fence serializes gate release against cancellation. The child
execs the pinned ELF descriptor. A trusted entry for a script-based Pi
installation must preserve this boundary, arguments, and direct-child
identity. Native readiness remains a later RPC check.

The registry stores the filesystem baseline and possible child before
the scope reservation. It stores the reservation before cgroup creation
and commits the leaf identity before clone. Restart can locate an armed
scope without a PID. A residual unarmed scope with an unverified inode
is preserved. A replaced or missing armed scope remains unresolved unless
cleanup was durably proved. The boot ID, cgroup namespace and pinned
anchor identity fence the hierarchy. Do not replace the anchor, lock,
policy revision or registry while operations are outstanding.

Shutdown seals the gate and input, drains bounded chunks, then uses
pidfd TERM and cgroup-wide KILL with a reserved verification window.
Require recursive `populated=0`, direct-child reaping when the adapter
is the parent, and no outstanding output pipe writers when those
descriptors remain available. Treat discarded output as lost attribution.
On restart a qualified namespace reaper owns adopted children. The
adapter never reconstructs a pidfd from an old numeric PID.

The cleanup attestation and scope removal marker commit together before
the verified empty leaf can be removed. Removal can be retried after
restart. An incomplete shutdown keeps ownership and the capacity charge.
A fixed deadline bounds waits and escalation, while a blocked kernel or
filesystem call can exceed that budget. Interrupted dispatch requires
independent session evidence. The supervisor never supplies an
unaffected-session receipt based on containment alone.

SQLite upgrades a verified version 2 registry to version 3 in one
additive transaction. It retains existing associations and transcripts.
Unknown versions and invalid schemas are rejected. The containment ledger
stores identities and cleanup state only.

## Reference enforcement and qualification

Linux 5.14 or newer is the architecture floor. Standard CPython
3.12–3.14 on Linux x86_64 and aarch64 are the production targets subject
to verification. The AppArmor and workload-only seccomp profile is the
first reference. SELinux remains a separate future qualification. A
regular install or a successful wheel import does not qualify production
traffic.

Administrators provision the dedicated adapter UID, protected storage,
stable v2 root and supervisor leaf, and enable the delegated `pids`
controller. Systemd is optional. Verify the same lineage across adapter
process restarts and the role of the namespace reaper. For unprivileged
LXC, verify mapped ownership, contained delegation, and policy stacking
without broadening the host profile.

The [AppArmor template](../packaging/apparmor/pitgw-workload.template)
is a deny-by-default starting point for offline synthetic qualification.
Render and review its paths and peer label for the deployment. Qualify
all actual Pi provider and local-tool access separately, including any
route to a process manager. The template permits offline paths and
does not install, edit, or load policy. The guard blocks workload
`clone3` and namespace creation and joining. Ordinary local descendants
must remain contained under the actual libc and Node runtime.

The administrator creates the qualification record only after
reviewing and testing the deployed effective policy and executable.
It is an administrator attestation as well as a set of runtime
expectations. Keep the approved policy revision fixed while scopes
are outstanding. Store the record outside writable workload paths in a
root-owned regular file with root-owned, protected ancestry. Provide
these exact JSON string fields.

| Field | Deployment value |
| --- | --- |
| `revision` | Unique name for the qualified policy revision |
| `boot`, `kernel` | Effective kernel boot UUID and release |
| `service_uid` | Decimal UID seen by the unprivileged adapter |
| `cgroup_root`, `supervisor_leaf` | Exact delegated path and supervisor leaf name |
| `supervisor`, `workload` | Exact effective AppArmor labels, including the reported enforcing mode for the workload |
| `stack` | Named workload profile to stack on the existing confinement |
| `executable_sha256` | Lowercase SHA-256 of the protected ELF entry |

Before launch, the supervisor checks the record and pinned kernel and
filesystem context. The gated child must have the verified effective
profile, no-new-privileges, and an additional inherited seccomp filter
before exec. Keeping the same record while changing policy is outside
this trusted deployment contract. A new record or current probe cannot
prove uninterrupted historical enforcement. When cleanup evidence
depends on the old enforcement, a changed or unverifiable profile
keeps the affected scope quarantined.

## Validation

The default suite includes injected kernel boundaries and real registry
transactions on macOS and Linux. The Linux native boundary test imports
the compiled module and checks invalid arguments without requiring
delegation. CI builds the extension with warnings-as-errors, runs
static analysis and includes an instrumented native smoke test.

The opt-in integration test requires an isolated, prequalified Linux
environment using only the synthetic ELF built from
`tests/fixtures/contained_workload.c`. Install that test binary and the
profile in a dedicated lab environment before running the test. Set
`PITGW_LINUX_SUPERVISION_TEST=1` and point
`PITGW_TEST_WORKLOAD`, `PITGW_TEST_CGROUP_ROOT`,
`PITGW_TEST_SUPERVISOR_LEAF`, and `PITGW_TEST_QUALIFICATION` at its
provisioned resources. Run `tests/integration/test_linux_supervision.py`
as the intended unprivileged synthetic service. Never point it at Pi
or at a live adapter's containment root.

Real Linux profile enforcement, startup and kill with descendant trees,
restart under the intended launchers, and the actual Proxmox and Pi
qualification remain deployment gates. See the [research test plan](process-containment-research.md#verification-plan).
