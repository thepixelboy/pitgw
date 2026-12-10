# Unix socket transport

On Linux, systemd starts the adapter listener with `pitgw-rpc --config PATH`.
The listener implements the [v1 IPC contract](protocol.md) and checks
Linux `SO_PEERCRED` before reading the handshake. The configured UID
allowlist authorizes the local connection. The gateway requires
`rpc.expected_adapter_user` and verifies the adapter's kernel-reported
UID before sending hello. Each identity check is mandatory and uses
Linux `SO_PEERCRED`. The request's Telegram user ID remains an assertion
by the authenticated gateway. The adapter exposes prompt, status,
cancellation and session replacement. Unsupported and disallowed
methods receive structured errors.

## Filesystem requirements

Use a local filesystem and a dedicated, existing socket directory owned
by the adapter service UID. Give the gateway directory traversal
permission and access to the socket through the configured group and
mode. The parent must exclude group and other write access. Ancestors
must be root- or adapter-owned and protected against modification.
Root-owned sticky ancestors such as a system temporary directory are
accepted above the dedicated socket parent. Use a canonical path without
symbolic links or parent traversal. The gateway checks that ancestry
and verifies the expected adapter owns the socket. It rechecks the
pathname after connecting, before negotiation. Keep both service
configurations protected. A matching UID authenticates an account and
provides no assurance about the executable or same-UID compromise.

A listener refuses every existing entry at the configured name,
including an apparently stale socket. There is no probe-and-unlink
sequence. After verifying that no service owns a stale entry, a
deployment administrator can remove it. The example unit lets systemd
remove the dedicated runtime directory between invocations. Bind is exclusive. The listener
applies and verifies permissions and any configured group before
listening. On Linux the adapter pins the socket inode after bind and
checks the current entry against it before cleanup. On development
platforms without an inode pin, cleanup checks the recorded device,
inode and change timestamp. Cleanup uses the original open directory
descriptor. If startup cannot establish ownership, it preserves the
entry and directs the operator to verify that no service owns it before
removal.

Unix pathname binding and identity-checked unlink are separate
filesystem operations. The protection relies on trusted root and
adapter-UID principals and administrator-controlled directory ancestry.
A privileged or same-UID process can still rename or replace entries
between system calls. Use separate gateway and adapter identities; the
gateway must have traversal access without parent-directory write
access. Startup performs bounded local filesystem work without retries.
A blocked filesystem syscall cannot be interrupted by an asyncio
deadline. Use a local runtime directory with predictable filesystem
behavior.

## Transport boundaries

Request handlers receive authenticated connection context and a
validated typed request. They run concurrently within connection
capacity, so status and cancellation can run while other handlers wait.
Read-only handler exceptions and explicit pre-admission failures can
return a generic protocol error. A timeout, malformed result, or
exception with uncertain mutation admission closes the connection.
Disconnect cancels connection-owned handlers, and draining handlers
retain their connection capacity until they finish. Shutdown closes the
listener and reports failure if tasks remain after the configured
grace period. Asyncio requires cooperative cancellation. Configure the
service supervisor to terminate an instance that stays alive after
reporting incomplete shutdown. The adapter supervises admitted operations
independently of the connection and request task.

Handlers may publish events after the transport enqueues their
successful admission. The transport validates complete event envelopes,
correlation and sequence, and closes the connection on malformed or
premature publication. Keep the matching connection, request, user and
operation identifiers on every event.

The outgoing byte budget includes the frame currently being written.
In-flight requests keep their slot until their response is written.
The server sends a capacity error where the write budget permits and
closes an overloaded connection when it cannot queue a reply. Partial
frames and writes have deadlines. The client also bounds its pending
requests, admission trackers and event inbox. A broken or closed
connection fails outstanding requests, leaving any remote outcome
uncertain. Reconnect is explicit and never resends a prior request.

The real-kernel credential tests run only on Linux. Tests on macOS use
real local sockets with explicitly supplied credential doubles. The CLI
has no credential substitution option. On Linux verify both directions
using separate service UIDs, the runtime directory's traversal and
group permissions, and denied peers that have filesystem access but
fail UID authorization. Verify the gateway sends zero bytes to a
wrong-UID listener. Include inode-pinned cleanup and the chosen service
supervisor in deployment validation. The transport hands typed requests
to the adapter and remains independent of Pi, SQLite and Telegram.
