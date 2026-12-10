# Phase 2C.1 process containment research

**Approved containment direction.** Use one Linux cgroups v2 backend for
`pitgw-rpc` in the MVP. Create a dedicated domain leaf for each operation
and use atomic child placement, a pidfd for the direct child, and
`cgroup.kill` plus a verified empty scope for final cleanup. Keep systemd
optional as a deployment manager. Both systemd and direct execution
require an explicitly provisioned delegation and a qualified execution
profile. Refuse native work when the required guarantees are unavailable.

The containment design was researched against `76238a2` and reviewed at
`5a5be7b`. The launch component and control-plane profile below still
require approval. This research did not run Pi, Linux containment tests
or systemd operations, or change host configuration. The baseline has
no `docs/deployment.md`.
Deployment requirements were taken from the [architecture](architecture.md#13-deployment),
[security](security.md#20-deployment-hardening),
[configuration](configuration.md), and [Unix transport guide](unix-transport.md).

## Registry and lifecycle guarantees

The registry's [evidence models](../src/pitgw/sessions/models.py) and
[supervisor contract](session-registry.md#phase-2c-supervisor-contract)
define the boundary. The registry checks logical identity and persists
state. It does not derive evidence of process creation, migration, or
cleanup from its own rows.

| Boundary | Required supervisor behavior |
| --- | --- |
| Exclusive ownership and admission | Hold exclusive authority over the database and its containment subtree before `begin_restart` and through shutdown. Reserve the global child permit before authorizing a launch. The registry separately reserves one operation per user and checks the admission generation. |
| One-shot launch | `begin_child` creates an unconsumed claim. `launch_plan` consumes it and commits the filesystem baseline and possible child incarnation. The supervisor must use that authorization at most once and persist the actual kernel scope binding before spawning any external child. Serialize authorization, creation, and cancellation for the operation. |
| Durable containment identity | Bind the registry's containment ID to a uniquely named leaf under one verified deployment root. Persist enough evidence to find or rule out the scope after adapter death, including between authorization and PID publication. A PID or pidfd is not the durable lookup key. |
| Concrete child | Bind the operation, user, session generation, containment ID, and instance ID to the actual spawned process. `confirm_started` requires trusted supervisor evidence. Readiness is a later native RPC result. |
| Native correlation | Bind `NativeRequest` and observations to the concrete child's private pipes, request ID, and lifecycle phase. Persist `mark_dispatch` before writing a native mutation. Invalidate routing on failure or restart and reject late output or results from other incarnations. |
| Cleanup attestation | Seal the scope against new launches or ingress. Verify there are no live members in the entire scope and account for direct-child exit and reaping as applicable. A missing PID, a timeout, a successful signal, or an empty directory lookup cannot establish cleanup on its own. |
| Recovery and accounting | Restore outstanding child permits from durable unresolved operations before accepting native work. Retain the affected slot and permit when cleanup is unresolved. After cleanup, the registry checks the transcript baseline and independently requires a child- and association-bound unaffected-session receipt if dispatch was recorded. Never replay a mutation or treat cleanup as proof of rollback. |

The lifecycle permits a fresh child per operation, including replacements,
and distinguishes cancellation intent, native completion, child shutdown,
filesystem reconciliation, and terminal commit. A clean process exit is
one piece of evidence. A successfully reaped child with live descendants
does not satisfy containment. Neither an `abort` reply nor an
`agent_settled` event makes the scope safe to reuse. [Session lifecycle](session-lifecycle.md#dispatch-and-completion)
· [Pi 1.8.0 research](pi-rpc-research.md)

## Comparison of mechanisms

The guarantee column describes documented behavior. The suitability
column is a PiTGW engineering conclusion. Version floors below refer to
upstream features. Feature presence, permissions, and behavior on the
target host still need qualification.

| Candidate | Documented guarantee and minimum | Suitability for PiTGW |
| --- | --- | --- |
| POSIX process groups and sessions | `setsid` creates a new session and process group. `setpgid` can change group membership subject to its rules. A negative group target to `kill` signals the group's permitted members. Python 3.12 provides `start_new_session` and `process_group`. [setsid(2)][setsid] · [setpgid(2)][setpgid] · [kill(2)][kill] · [Python subprocess][py-subprocess] | Unprivileged on a normal Linux host, with or without systemd or LXC. A descendant can run in a different group or session. Group numbers are not durable instance identities and say nothing about untracked descendants. Useful for job-control hygiene only. |
| Linux pidfds | `pidfd_send_signal` targets a particular process identity (Linux 5.1). `CLONE_PIDFD` can return a pidfd at creation (5.2). `pidfd_open` is available from 5.3 and `waitid(P_PIDFD)` from 5.4. Waiting is limited to children. Python 3.12 exposes pidfd opening, signalling and waiting interfaces. [pidfd_open(2)][pidfd-open] · [pidfd_send_signal(2)][pidfd-signal] · [clone(2)][clone] · [wait(2)][wait] · [Python os][py-os] · [Python signal][py-signal] | Preferred for direct-child signalling and observation while the adapter lives, including PID reuse avoidance. Permissions and namespace visibility still apply. An unshared pidfd is lost at adapter death and tracks only one process. Never reconstruct a lost handle from a stored PID alone. |
| Linux child subreaper | `PR_SET_CHILD_SUBREAPER` makes the calling process the reparenting target for orphaned descendants when it is the nearest living subreaper. The attribute survives exec and is not inherited across fork. Available since Linux 3.4. [PR_SET_CHILD_SUBREAPER(2const)][subreaper] | Can improve orphan reaping while a supervisor lives. Does not stop children, give them a per-operation membership identity, or make a restarted supervisor the parent of earlier orphans. Leave it out of the MVP backend unless qualification shows a specific reaping need. |
| Delegated cgroups v2 | Children inherit membership unless explicitly placed elsewhere. Linux 5.7 introduced `CLONE_INTO_CGROUP` for direct placement into a v2 cgroup by fd. Non-threaded `cgroup.kill` is present in upstream 5.14 and targets the whole subtree, handling concurrent forks and migrations during the kill. Recursive `cgroup.events` `populated` reports live processes. [Kernel cgroup v2][cgroup] · [Linux v5.14 documentation][cg514] · [clone(2)][clone] | The required scope primitive. Process-group changes and reparenting do not change cgroup membership. Works with or without systemd where a delegated scope and permitted syscalls are available. Completeness depends on controlling migration and all launch paths. Emptiness is useful after sealing and proves no live members, not that every zombie was reaped. |
| systemd transient service per operation | The manager spawns the service into its unit. `KillMode=control-group` or `mixed` controls unit shutdown. `ExitType=cgroup`, available from systemd 250 if used, ties service activity to the presence of processes in the unit. Transient services can pass standard I/O via `systemd-run --pipe` (235). [systemd-run][sd-run] · [systemd.service][sd-service] · [systemd.kill][sd-kill] · [Manager D-Bus API][sd-bus] | Alternative for a systemd-only MVP. Requires preauthorized unit management or a qualified user manager and verification of unit identity, request completion, garbage collection, and restart evidence. The manager owns spawn and reaping. A CLI return or unit name alone provides insufficient proof. D-Bus environment or unit properties must not carry secrets. Leaves direct non-systemd deployments unsupported. |
| systemd transient scope per operation | A scope manages processes started externally. It does not fork processes, and the original parent normally reaps them. Scope creation uses the systemd manager API. [systemd.scope][sd-scope] · [systemd-run][sd-run] · [Manager D-Bus API][sd-bus] | A scope can group already contained or gated work. Launching Pi or a wrapper and attaching its observed PID afterward leaves a pre-attachment window. A scope name with no process is not proof that no workload escaped that window. Adds manager dependency without resolving the launch boundary by itself. |

The proposed upstream kernel floor is **Linux 5.14** for the selected
combination, with a maintained distribution kernel and a successful
capability check required. The core cgroup operations and the `pids`
controller are separate. Require a finite deployment task budget for
each operation, proposed via delegated `pids.max`, in addition to the
registry's global child limit. The task limit controls new process and
thread creation. It does not prevent administrative attachment or make
delegation available. [Kernel pids controller][pids] · [Kernel delegation][delegation]

## Recommended deployment

| Deployment | Prerequisites and compatibility |
| --- | --- |
| systemd-managed | Provision a stable delegated service or scope subtree, with the adapter in a supervisor leaf and operation leaves as siblings. Let the manager own the delegation boundary and the adapter own its descendants. The documented `Delegate=` option dates to systemd 218, with controller lists from 236. Use 236 as a reference floor for selective `pids` delegation and verify unified mode on the actual host. `DelegateSubgroup=` (254) is an optional placement aid. Qualify how an adapter process restart preserves the anchor and leaves. A launcher or delegated enclosing unit whose lifetime spans adapter restarts can provide a stable anchor. A service-wide stop remains a deployment action. [systemd delegation][sd-delegate] · [systemd resource controls][sd-resource] · [systemd kill policy][sd-kill] |
| Direct execution | The host administrator or existing launcher provisions an equivalent private delegated subtree and starts the adapter in its supervisor leaf or an authorized source cgroup. The anchor must remain discoverable across adapter interruption. Direct execution does not imply the ability to self-delegate an arbitrary cgroup from a login shell. No systemd D-Bus access is required by the backend. [Kernel delegation][delegation] |
| Unprivileged LXC | Conditional on host-provided v2 delegation down to the adapter's mapped UID and a namespace view that exposes the correct writable subtree to the supervisor. Verify the leaf is valid and test `clone3`, pidfd operations, `cgroup.kill`, event reads and the payload's restricted view under the real seccomp and LSM policy. Container root or a mounted cgroup filesystem does not imply any of those permissions. An LXC restart that replaces the delegation needs separate authoritative evidence. [LXC configuration manual][lxc-config] · [Cgroup namespaces][cg-namespaces] |

The adapter, Pi and the gateway retain the approved credential model.
Run normal operations without root, sudo, setuid helpers or privileged
service-manager calls. Deployment-time provisioning may need an
administrator. Give the gateway no containment authority or Pi
credentials. The supervised child receives only the adapter-approved
argv, cwd, environment and private standard I/O. It receives no
management descriptors, service lock, registry handle or gateway
credentials. Use a configured executable and exact session path, with
no shell interpretation in PiTGW's own launch. Treat raw output and
setup errors as sensitive. [PiTGW process security](security.md#12-subprocess-security)
· [Pi execution configuration](configuration.md#52-pi-execution-settings)

**Control-plane separation is required.** A plain same-UID delegation
can give Pi the adapter's migration authority within the subtree. At
minimum a qualified execution environment must prevent the payload and
its descendants from controlling the management subtree, accessing an
alternate writable cgroup view, or obtaining migration through an
external manager. The proposed reference uses an [enforcing SELinux policy](#control-plane-separation-recommendation).
A private mount view with cgroup controls masked or read-only can add
defense in depth. A cgroup namespace by itself changes visibility.
`nsdelegate` adds kernel delegation rules only when configured by the
host. Mount namespace setup also needs authority in its owning user
namespace. A deployment-provisioned view or an allowed, qualified user
namespace is required if the adapter cannot establish that view under
its normal identity. Keep the supervisor's delegated view writable,
with management mounts and descriptors confined to it. Verify the
reference profile with the actual UID, provider paths and launch restrictions before
qualifying any direct or LXC deployment. The existing
`ProtectControlGroups=true` example cannot be applied unchanged to
the cgroup supervisor if it makes the management subtree read-only.
The gateway can retain its separate protection. [Kernel delegation][delegation]
· [Cgroup namespaces][cg-namespaces] · [Mount namespaces][mount-namespaces]
· [User namespaces][user-namespaces] · [systemd exec][sd-exec]

This restricts access to the containment control plane. PiTGW's
shared-UID model remains for trusted execution profiles and authorized
users. A hostile same-UID principal or privileged administrator can
invalidate the trusted deployment boundary. Software that asks another
service to execute independently also requires profile review. Signals
within a cgroup cannot undo completed remote actions. [PiTGW isolation limits](security.md#131-isolation-limitations)
· [Approved extension trust](rpc-policy.md#trusted-execution-profile-and-runtime-gates)

### Launch boundary

Recommend a small audited, unprivileged native launch component invoked
inside the adapter. See the [launch component recommendation](#native-launch-component-recommendation)
for the language, interface and build. Use `clone3` with `CLONE_INTO_CGROUP` and
`CLONE_PIDFD` against the verified leaf fd. This creates the direct
child in the operation scope and gives the parent a stable handle
from creation. The current supported Python `subprocess` interface
does not expose these placement flags. Keep the child-side path to
fixed descriptor, environment and exec setup, with no Python
interpreter callbacks after clone and before exec. Avoid
`preexec_fn` in this threaded application. This adds a native build
and release surface for approval, with no new Python dependency.
Package and audit it explicitly if approved. [clone(2)][clone]
· [Python subprocess][py-subprocess]

A tested gated bootstrap using an existing runtime could be proposed
if a native shim is rejected. Before releasing Pi it would need to
prove that the bootstrap is inside the scope and can never execute
payload outside it. A bootstrap that lives outside the leaf must also
be accounted for after adapter death before PID publication. The
current contract cannot assume that a late PID attachment or a timeout
proves those properties. The systemd-service alternative avoids a
PiTGW-owned atomic launch shim by delegating spawn to the manager, at
the cost of dropping non-systemd compatibility and qualifying a
different recovery boundary. Neither is an automatic fallback.

## Proposed lifecycle and recovery

1. **Verify the deployment and take exclusive ownership.** Hold a
   non-inherited advisory lock on a verified protected file for the
   service lifetime. Use a trusted local filesystem. Anchor the
   cgroup v2 root by descriptor and bind it to a durable deployment
   identity and a verified kernel boot or hierarchy incarnation. Pin
   directory descriptors and verify their identity when reopening
   under the recorded namespace perspective. Device and inode values
   corroborate identity within the verified hierarchy. Keep the lock
   and runtime identity independent of the IPC listener. Rebuild
   global capacity charges and reconcile outstanding scopes before
   enabling native admission. [flock(2)][flock]
   · [Kernel cgroup namespace rules][cgroup]
2. **Reserve before launch.** Obtain the permit and consume the
   registry launch claim. Commit a reservation for a fresh leaf name
   derived from the containment UUID. Create the leaf exclusively under
   the verified parent and verify its domain topology, management
   permissions, and finite task budget. Commit the binding for that
   exact operation, instance, parent, and leaf before any clone. This
   commit arms the leaf for launch and does not depend on PID
   publication. Never reuse a leaf name or target unregistered siblings
   based on a name pattern. If creation was interrupted before the
   identity was committed, preserve any entry that cannot be safely
   attributed. The durable reservation and arming order can still prove
   that no clone was authorized.
3. **Launch atomically and register the child.** Pass the verified
   leaf fd to the shim. The direct child begins inside the leaf and
   waits at a one-shot exec gate under the startup deadline. Keep the
   only gate writer in the supervisor. Close inherited copies before
   the child waits so adapter death closes the gate. Verify the
   returned pidfd and scope binding, attach watchers and commit
   `confirm_started`. Apply or verify the
   qualified workload control-plane restrictions before allowing
   its executable to run. Close management fds and reset relevant
   signal dispositions and masks in the launch path. Gate EOF before
   release stops the gated child without running the workload.
   Neither gate release nor exit is a readiness signal. Keep the
   registry launch context through the correlated native preflight.
   Recovery must still inspect and clean the scope even if no pidfd
   or PID was ever received. [clone(2)][clone]
   · [pidfd_open(2)][pidfd-open] · [Python subprocess][py-subprocess]
4. **Shut down one operation.** Close launch and native admission
   for that incarnation. Use the approved native abort path during
   cancellation when applicable. Attempt orderly EOF with bounded
   stdout and stderr drain, then TERM the live direct child via its
   pidfd if needed. If the leaf still has live members, use the
   verified leaf's `cgroup.kill` for the hard stop. Reserve time
   within the one shutdown budget for final verification. A successful
   kill request is not completion. Require a fresh recursive
   `populated=0` on the sealed scope, plus direct-child wait/reap when
   the supervisor is the parent. Final output attribution and transcript
   reconciliation remain separate. [Kernel subtree kill and events][cgroup]
   · [pidfd_send_signal(2)][pidfd-signal] · [wait(2)][wait]
5. **Recover after adapter interruption.** After taking the exclusive
   lock, enumerate durable possible launches and any recorded scope
   bindings. Missing unarmed storage is safe only when durable launch
   ordering and exclusive ownership positively rule out clone. For
   an armed binding, verify the recorded leaf under the same trusted
   anchor. Seal it and perform the same bounded cleanup, using the
   verified scope directly if the pidfd was lost. Never signal old
   numeric PIDs, recreate a missing armed leaf, or substitute a new
   inode. A missing or replaced anchor or armed leaf without prior
   verified cleanup remains unresolved. A bona fide host reboot
   attestation could resolve old live-process accounting in a later
   approved recovery design. A changed container-visible boot value
   alone is insufficient. After adapter death the new adapter cannot
   reap the old adapter's child or recover its wait status merely
   by reopening a pidfd. Rely on a qualified namespace reaper for
   adopted processes and attest cessation of live execution using
   the verified scope. Do not infer native success from it.
   [wait(2)][wait] · [Kernel process membership and emptiness][cgroup]
6. **Commit cleanup, then remove the resource.** Use the dedicated
   supervisor verifier to commit cleanup evidence. Do not remove the
   leaf before that commit. Ensure a durable completed-scope record
   exists before the operation row can retire. Commit it with cleanup
   evidence, or use explicit recovery ordering that retains the
   active row until both writes complete. Keep it until the verified
   empty leaf has been removed or its removal reconciled. This covers
   interruption after cleanup commit but before removal. Remove only
   the leaf whose identity and ownership match that record. Unexpected
   subordinate directories or foreign scopes are deployment faults to
   preserve for review.
   A later sweep cannot use the presence of an empty directory to
   report a successful native outcome. SQLite stores only containment
   identifiers, phase and proof metadata, with bounded retention
   after reconciliation. [Kernel cgroup removal rules][cgroup]

If an operation expires with a live member, unreadable scope, uncertain
identity, failed reap while parent, or a call that cannot be confirmed
within budget, retain the permit and mark `cleanup_unverified`. A bounded
policy limits the supervisor's wait and response. Kernel I/O and exits
can exceed it. Do not mark a slow kernel operation as finished or permit
another launch from its scope. If an unknown scope cannot be attributed
to an operation, block new launches under that deployment root until
exclusive ownership and capacity accounting can be re-established.

### Conflicts, alternatives, and approval gates

- **Approved boundaries.** The delegated backend, Linux floor subject
  to qualification, finite task budget, optional systemd, restart
  identity, cleanup ordering, reaping and quarantine are approved.
  Direct and unprivileged LXC deployments remain capability-dependent.
- **Pending choices.** Approve the [C extension and packaging change](#native-launch-component-recommendation)
  and the [mandatory deployment policy](#control-plane-separation-recommendation).
  Using an external owner to preserve wait status after adapter death
  would change the approved architecture. Automatic recovery across a
  replaced hierarchy still requires durable manager or host evidence
  and is deferred.

## Native launch component recommendation

**Use a private C11 CPython extension.** Keep it in the adapter's
process so the adapter is the parent of the contained child. Use the
public CPython 3.12 Limited API and Linux UAPI headers, with libc as
the only additional native system interface. Keep the extension off
the gateway and static configuration-inspection paths. The current
Python `subprocess` API does not expose the required atomic placement.
[clone(2)][clone] · [Python subprocess][py-subprocess] · [CPython Stable ABI][py-abi]

| Alternative | Trade-off |
| --- | --- |
| C extension | Keeps one direct child, one pidfd owner and one wait path. Adds a small C memory-safety and post-clone review surface plus a native wheel build. Selected. |
| Standalone C executable | Avoids the Python ABI, but a normally spawned launcher adds a separate process outside the operation leaf. It needs its own crash accounting and a reliable handoff for gate, pidfd and wait status. Sending a pidfd does not transfer parenthood. Viable only with a revised ownership and recovery contract. [clone(2)][clone] · [wait(2)][wait] |
| Rust or generated bindings | Rust can improve memory safety in parent-side parsing. The raw syscall and post-clone code still need an unsafe-boundary audit. A Rust toolchain and a binding/build stack add upkeep for one private function. |
| Pure Python or `ctypes` | `Popen`, a later cgroup move, and a Python callback in the cloned child do not fit atomic placement and safe pre-exec constraints. Loading a separately built native shim with `ctypes` still needs binary packaging and a separately maintained FFI contract. [clone(2)][clone] · [Python subprocess][py-subprocess] · [pthread_atfork(3)][atfork] |

**Proposed interface and ownership.** One private call takes a pinned
operation leaf fd, a pinned deployment-qualified ELF entry point, a
verified working-directory fd, bounded argv and environment snapshots,
and the prepared stdio, gate and setup-error pipe ends. Python owns the
durable launch authorization, scope, I/O watchers, deadlines, and gate
release. The native call clones into the verified leaf with a new fd
table and obtains the pidfd at creation. Use `SIGCHLD` parentage. The
adapter owns the returned pidfd, uses it for signalling and readiness
to reap, and calls `waitid(P_PIDFD)` exactly once to consume exit status.
Require a compatible `SIGCHLD` disposition and exclude overlapping
generic waiters for this child. A numeric PID is only a live diagnostic
or corroborating observation under that handle. The extension neither
issues registry receipts nor owns restart recovery. [clone(2)][clone]
· [wait(2)][wait] · [Python os][py-os] · [Python signal][py-signal]

**Failure boundary.** Validate lengths, NULs, descriptor roles and
allocation arithmetic before cloning. Prepare native buffers and the
result holder before the call that can create a child. Avoid fallible
result assembly that could lose the pidfd after creation. Before exec,
run only a fixed, audited sequence of async-signal-safe operations and
reviewed Linux syscalls. This includes descriptor cleanup and remapping,
resetting signal state, the one-shot gate, and descriptor-based exec.
Block inherited signal handlers during setup. Do not call Python,
allocate, log, or perform arbitrary callbacks in the child. Keep only
intentional descriptors during setup and only stdio at exec. The
trusted ELF entry is eligible for descriptor-based exec with
close-on-exec. Handle script-based Pi installations behind that entry.
Report a fixed setup stage and errno on the private error pipe and exit
if setup fails. Expose sanitized diagnostics in Python. If launch or
handoff is uncertain, close the gate, retain the charge, and reconcile
the armed leaf and any obtained pidfd under the normal deadline. An
exec indication does not establish Pi readiness. [execveat(2)][execveat]
· [close_range(2)][close-range] · [pthread_atfork(3)][atfork]

**Build and distribution.** Keep uv for dependency management, locking
and the build frontend. Replace the pinned `uv_build` backend with a
pinned `setuptools.build_meta` backend when native implementation is
approved. Astral documents `uv_build` as pure-Python only. Use one
small conditional extension declaration in the existing `src` layout,
with build-only tooling and no new Python runtime dependency. A Linux
production build must fail if it cannot build the extension. Include
the C sources and necessary project headers in the sdist and document
the C compiler and target Linux UAPI headers. Source builds must never
fetch a precompiled helper. [uv build backend][uv-backend]
· [Setuptools extension guide][setuptools-extension]

Start with standard CPython 3.12–3.14 on Linux `x86_64` and `aarch64`
with glibc. Propose `cp312-abi3` wheels for both architectures, with
`manylinux_2_28` as the candidate libc baseline subject to artifact
audit and clean-install tests. ABI and libc tags do not establish
kernel or policy suitability. Defer free-threaded CPython, musl and
other production architectures until qualified. Keep pure-Python
development and configuration inspection available from source on
macOS. An unsupported adapter runtime must refuse real supervision
at startup with an actionable diagnostic. A Python-only development
artifact cannot serve as the production wheel. [CPython Stable ABI][py-abi]
· [Python 3.14 free threading][py-free-threaded] · [Wheel compatibility tags][wheel-tags]
· [PyPA manylinux][manylinux]

Before distribution, audit the C boundary and fd/signal ownership with
independent review, compiler warnings, static analysis and sanitizer
tests where compatible. Test malformed setup input, pre- and post-clone
failure, inherited fds and signals, early exit, lost return, cancellation,
and unique reaping under concurrent Python threads. Build release
wheels from the sdist with pinned toolchains and image digests, inspect
ELF dependencies and ABI tags, record provenance and an SBOM, and
smoke-test on each claimed architecture and Python version. A verified
binary and a qualified running deployment are separate gates.
[PyPA auditwheel][auditwheel]

## Control-plane separation recommendation

**Use administrator-installed, enforcing SELinux type enforcement for
the reference deployment.** Retain one dedicated Unix UID for the
adapter and Pi, with distinct mandatory supervisor and workload
domains. The gateway retains its separate UID and IPC authentication.
Root or a host administrator is needed to install policy, label assets
and provision delegation. Routine adapter and Pi execution uses the
ordinary configured UID with no ambient capabilities, setuid helper,
privileged broker, or runtime policy changes. Keep the policy, entry
point, launcher, installed adapter code, and supervisor startup inputs
outside the workload's write authority. The reference profile does not
require the adapter to create user or mount namespaces. [Linux LSM guide][lsm]
· [SELinux custom policies][selinux-guide]

| Approach | Fit with the approved registry and deployment contract |
| --- | --- |
| Private mount namespace | A read-only or masked cgroup view limits access through that view. It does not by itself control other views, peer process access, inherited fds or local service requests. Mount setup also needs authority in the owning user namespace and may be limited by host or LXC policy. Use as optional hardening after the enforcement boundary qualifies. [Mount namespaces][mount-namespaces] · [User namespaces][user-namespaces] · [setns(2)][setns] |
| SELinux type enforcement | The kernel checks the subject domain and object labels in addition to Unix permissions. Domains can differ with the same UID. Grant supervisor access to the delegated controls and deny workload management access across aliases. The effective policy, labels, transitions and indirect paths need qualification. Selected. [SELinux custom policies][selinux-guide] · [SELinux permissions][selinux-permissions] |
| Other mandatory controls | A separately reviewed AppArmor profile could be viable, with its own path, mount, process and IPC verification. It is not interchangeable with SELinux policy. Landlock alone at the Linux 5.14 floor does not provide the required filesystem, process and IPC mediation as a complete profile. [Linux LSM guide][lsm] · [Landlock kernel documentation][landlock] |
| Different Unix UIDs | Can separate cgroup DAC authority, but an unprivileged adapter cannot switch to an arbitrary Pi UID. Existing private directories and transcript checks require adapter ownership. A split needs an approved launcher/identity model and a new session ownership and credential-sharing contract. Do not loosen permissions to make it work. [setuid(2)][setuid] · [Registry filesystem checks](../src/pitgw/sessions/files.py) · [Registry security model](session-registry.md) |

**Enforced transition.** Start the adapter in the supervisor domain.
The gated native child runs only fixed trusted setup code in that
domain. Its first exec uses a deployment-controlled, immutably installed
ELF entry point with a dedicated label. The policy requires a transition
to the workload domain and denies execution of that entry in the
supervisor domain (`execute_no_trans`). A wrapper for a Node-based Pi
installation can invoke the fixed Pi runtime and script after entry
into the workload domain, preserving the argv contract, stdio and
direct-child identity. The deployment owns that entry point and any
wrapper. A generic script or service label alone is insufficient.
Qualify the actual transition with `no_new_privs` and `nosuid` settings.
Where required, permit the specific transition under the SELinux
`nnp_nosuid_transition` policy capability and applicable permissions.
Do not disable hardening to force a transition. [SELinux permissions][selinux-permissions]
· [SELinux transition rules][selinux-transitions] · [Kernel no-new-privileges documentation][nnp]
· [Pi execution settings](configuration.md#52-pi-execution-settings)

**Authority and storage.** Give the supervisor the narrowly delegated
cgroup authority and applicable access to signal and inspect its child.
Deny the workload and its descendants cgroup writes, migration and
management operations, authorization to enter the supervisor domain,
and interference with the adapter or other management processes.
Qualify object labels across actual mounts. Cover access to management
fds, process inspection or injection, privileged local manager IPC,
and brokered process creation. Permit only intentional child pipes and
required profile resources. Keep adapter registry and auxiliary files,
scope bindings, locks, IPC runtime paths and credentials in protected
locations distinct from writable Pi session and profile storage. Give
both domains the needed rights over the same adapter-owned transcripts
and private directories, preserving the existing UID, mode and exact
path checks. Verify labels on newly created and restored files. No
per-user OS isolation is implied. Provider credentials remain scoped to
Pi. Gateway credentials must stay inaccessible. An unconfined service
sharing that UID, an exposed manager, or untrusted policy changes
invalidate the deployment assumptions. [Kernel delegation][delegation]
· [SELinux custom policies][selinux-guide] · [SELinux permissions][selinux-permissions]
· [PiTGW isolation limits](security.md#131-isolation-limitations)

| Deployment | Proposed qualification boundary |
| --- | --- |
| Systemd | Provision the stable delegation and enter the supervisor domain through the approved unit or launcher. Verify actual enforcement even when `SELinuxContext=` is configured. Keep the supervisor's delegated subtree writable and its capability set unprivileged. The child's mandatory transition remains the same. [systemd execution controls][sd-exec] · [systemd delegation][sd-delegate] |
| Without systemd | A trusted, administrator-provisioned launcher or init enters the same supervisor domain and delegated anchor. Normal operation needs no service manager or privileged request. An ordinary shell with no configured transition and delegation cannot qualify. [Kernel delegation][delegation] · [SELinux custom policies][selinux-guide] |
| Unprivileged LXC | Requires host SELinux enforcement, policy and labels valid in the container, compatible LXC confinement and UID mapping, and permitted delegation, launch and wait operations. LXC's context setting alone does not establish the inner transition or cgroup authority. Qualify an actual host-managed profile before claiming support. Keep the container unprivileged and its security profiles enforced. When the necessary kernel interfaces cannot be permitted within a qualified policy, refuse the deployment. [LXC configuration manual][lxc-config] · [Linux LSM guide][lsm] |

**Fail closed.** Qualify the loaded policy and enforcing domains, the
entry and executable chain, the cgroup anchor, and the actual
namespace, seccomp and permission set before enabling real work. Use a
trusted synthetic probe through the same gate and entry point. Check
kernel-observed domain and membership tied to the concrete child,
without trusting a workload-reported label. Include positive controls
for adapter management and transcript restore, and negative controls
for workload management operations, including atomic placement outside
its own scope, indirect manager access, and access through alternate
visible paths. Use a disposable scope and require evidence the denial
exercise reached the intended policy boundary. The kernel applies
cgroup attachment restrictions to atomic placement. Qualify effective
policy under the deployed kernel. Require requalification after
policy, label, runtime or deployment changes. Bind restart evidence to
the qualified deployment profile in effect for the original scope. A
probe after restart only tests the current profile. A disabled or
permissive policy, missing transition, unavailable evidence, or failed check blocks
native admissions. If enforcement may have been lost during an active
or unreconciled operation, terminate the verified scope when possible
and preserve quarantine unless containment can still be established.
An empty leaf alone cannot repair a gap in enforcement. Static
configuration inspection remains available without executing anything.
These are planned checks. No systemd, direct or LXC profile has been
empirically qualified in this phase. [Linux process security attributes][proc-attr]
· [SELinux enforcing modes and policies][selinux-guide] · [Atomic placement rules][clone]

**Amendment requiring approval.** Make an enforcing, qualified
control-plane policy a Linux production prerequisite. Support direct
execution and unprivileged LXC only where that prerequisite and
delegation are available. Plain shared-UID DAC plus namespace masking
does not meet the approved guarantee. Making all SELinux-free hosts or
stock LXC environments production targets would require another
qualified profile or an explicit change to the launch and ownership
architecture. Keep Phase 2C.2 gated on approval of this reference
profile and the C extension packaging change.

## Specification amendments after approval

| Document | Amendment |
| --- | --- |
| [Architecture](architecture.md) and [MVP](mvp.md) | Define cgroups v2 as the single Linux production backend, atomic placement and the optional systemd provisioning role. Clarify the Linux architecture, Python ABI and approved deployment capability gates. Document the extension's build and supply-chain requirements. |
| [Security](security.md) and [configuration](configuration.md) | Define how administrators select the protected delegation, scope ownership, qualified mandatory policy and entry point, task limits and fail-closed start checks. Update service hardening guidance where it conflicts with a writable supervisor subtree. Keep inspection mode free of real launches and privileged setup. |
| [Lifecycle](session-lifecycle.md) and [registry guide](session-registry.md) | Define the durable binding and reap/empty evidence, timeout escalation, restart and removal order, and quarantine rules. Keep one-shot launch, admission generation, transcript fingerprints and native correlation semantics. |
| Future deployment guide | Document a validated systemd profile, direct provisioning and applicable LXC prerequisites. Include the service-wide stop boundary and operator handling of unresolved scopes. |

## Verification plan

Run these checks only in the implementation and deployment phases with
separate authorization. Use barriers, acknowledgements, controllable
monotonic clocks and bounded fixture deadlines. Use synthetic data,
credentials and subprocesses. No verified real-Pi or Linux claims
follow from the present research.

| Layer | Planned cases and pass conditions |
| --- | --- |
| Platform-independent units | Fake kernel/registry boundary tests for one-shot claim consumption, concrete-child and request correlation, stale receipts, active-slot and global permit accounting, immutable shutdown deadlines, simulated signal and journal failures, and output draining after invalidation. Exercise every durable transition and every restart decision, including scope mismatch and unknown ownership. A lost PID, spurious event, or successful kill with nonzero membership cannot attest cleanup. |
| Linux integration | In isolated delegated subtrees, use harmless synthetic children with barriers for normal EOF exit, direct PID wait, bounded descendants in separate sessions, cancellation with two sibling operations, TERM-resistant child and descendant, and bounded concurrent fork versus hard stop. Verify `populated=0` in the affected scope while the other operation remains live, reaping of direct children, and no leakage of lock, credentials or management fds. Inject interruption before leaf creation, before arming, immediately after atomic spawn before PID publication, before and after exec-gate release, during shutdown, and on both sides of cleanup commit and removal. Add stale name/identity, missing armed leaf, inaccessible scope, and unexpected-child cases. Simulate an unresolved kernel wait through the test boundary and require quarantine and retained capacity. |
| Deployment capability checks | Probe the running kernel, permitted atomic placement and pidfd calls, writable and non-threaded cgroup v2 controls, recursive event reads, finite task budget, stable delegated anchor, exclusive lock behavior, payload access restrictions, reaper behavior and restart semantics. Run separately for the supported systemd configuration, direct launcher, and any claimed LXC profile under its actual UID map, namespace and filters. Fail closed if capability probing or recovery evidence is incomplete. |
| Real Pi 1.8.0 qualification | After separate approval, run the exact pinned release with isolated sessions and synthetic prompts and tools. Exercise readiness, per-child correlation, cancellation during preflight and generation, late extension continuation after settlement, child/process-tree shutdown, exact restore and replacement vetoes. Use a harmless helper whose session differs from Pi's to check cleanup under both supported deployment paths. Check credential and FD separation, measure startup, transcript restoration, and extension initialization overhead, and confirm failure handling before enabling capabilities. |

[cgroup]: https://docs.kernel.org/admin-guide/cgroup-v2.html
[delegation]: https://docs.kernel.org/admin-guide/cgroup-v2.html#delegation
[pids]: https://docs.kernel.org/admin-guide/cgroup-v2.html#pid
[cg514]: https://github.com/torvalds/linux/blob/v5.14/Documentation/admin-guide/cgroup-v2.rst
[clone]: https://man7.org/linux/man-pages/man2/clone.2.html
[cg-namespaces]: https://man7.org/linux/man-pages/man7/cgroup_namespaces.7.html
[mount-namespaces]: https://man7.org/linux/man-pages/man7/mount_namespaces.7.html
[user-namespaces]: https://man7.org/linux/man-pages/man7/user_namespaces.7.html
[setsid]: https://man7.org/linux/man-pages/man2/setsid.2.html
[setpgid]: https://man7.org/linux/man-pages/man2/setpgid.2.html
[kill]: https://man7.org/linux/man-pages/man2/kill.2.html
[pidfd-open]: https://man7.org/linux/man-pages/man2/pidfd_open.2.html
[pidfd-signal]: https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html
[subreaper]: https://man7.org/linux/man-pages/man2/pr_set_child_subreaper.2const.html
[wait]: https://man7.org/linux/man-pages/man2/waitpid.2.html
[flock]: https://man7.org/linux/man-pages/man2/flock.2.html
[py-os]: https://docs.python.org/3.12/library/os.html#os.P_PIDFD
[py-signal]: https://docs.python.org/3.12/library/signal.html#signal.pidfd_send_signal
[py-subprocess]: https://docs.python.org/3.12/library/subprocess.html#subprocess.Popen
[sd-delegate]: https://systemd.io/CGROUP_DELEGATION/
[sd-resource]: https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html#Delegate=
[sd-exec]: https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#ProtectControlGroups=
[sd-run]: https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html
[sd-service]: https://www.freedesktop.org/software/systemd/man/261/systemd.service.html#ExitType=
[sd-scope]: https://www.freedesktop.org/software/systemd/man/latest/systemd.scope.html
[sd-kill]: https://www.freedesktop.org/software/systemd/man/262/systemd.kill.html#KillMode=
[sd-bus]: https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.systemd1.html
[lxc-config]: https://linuxcontainers.org/lxc/manpages/man5/lxc.container.conf.5.html
[atfork]: https://man7.org/linux/man-pages/man3/pthread_atfork.3.html
[execveat]: https://man7.org/linux/man-pages/man2/execveat.2.html
[close-range]: https://man7.org/linux/man-pages/man2/close_range.2.html
[py-abi]: https://docs.python.org/3.12/c-api/stable.html
[py-free-threaded]: https://docs.python.org/3.14/howto/free-threading-extensions.html
[uv-backend]: https://docs.astral.sh/uv/concepts/build-backend/
[setuptools-extension]: https://setuptools.pypa.io/en/stable/userguide/ext_modules.html
[wheel-tags]: https://packaging.python.org/en/latest/specifications/platform-compatibility-tags/
[manylinux]: https://github.com/pypa/manylinux
[auditwheel]: https://github.com/pypa/auditwheel
[lsm]: https://docs.kernel.org/admin-guide/LSM/index.html
[landlock]: https://docs.kernel.org/userspace-api/landlock.html
[selinux-guide]: https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html-single/using_selinux/index
[selinux-permissions]: https://github.com/SELinuxProject/selinux-notebook/blob/main/src/object_classes_permissions.md
[selinux-transitions]: https://github.com/SELinuxProject/selinux-notebook/blob/main/src/lsm_selinux.md
[nnp]: https://docs.kernel.org/userspace-api/no_new_privs.html
[setns]: https://www.man7.org/linux/man-pages/man2/setns.2.html
[setuid]: https://man7.org/linux/man-pages/man2/setuid.2.html
[proc-attr]: https://man7.org/linux/man-pages/man5/proc_pid_attr.5.html
