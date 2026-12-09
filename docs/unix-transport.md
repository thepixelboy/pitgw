# Unix socket transport

On Linux, start the Phase 2A listener with `pitgw-rpc --config PATH`.
The listener implements the [v1 IPC contract](protocol.md) and checks
Linux `SO_PEERCRED` before reading the handshake. The configured UID
allowlist authorizes the local connection. The request's Telegram user
ID remains an assertion by that gateway. Supported and enabled methods
return `unavailable` until application handlers exist. Unsupported and
disallowed methods receive the protocol's existing errors.

## Filesystem requirements

Use a local filesystem and a dedicated, existing socket directory owned
by the adapter service UID. Give the gateway directory traversal
permission and access to the socket through the configured group and
mode. The parent must exclude group and other write access. Ancestors
must be root- or adapter-owned and protected against modification.
Root-owned sticky ancestors such as a system temporary directory are
accepted above the dedicated socket parent. Use a canonical path without
symbolic links or parent traversal.

A listener refuses every existing entry at the configured name,
including an apparently stale socket. There is no probe-and-unlink
sequence. After verifying that no service owns a stale entry, a
deployment administrator can remove it. Bind is exclusive. The listener
applies and verifies permissions and any configured group before
listening. During shutdown it removes the socket only if its device,
inode and change timestamp still match the entry recorded at startup.
Cleanup uses the original open directory descriptor.

Unix pathname binding and identity-checked unlink are separate
filesystem operations. The protection relies on trusted root and
adapter-UID principals and administrator-controlled directory ancestry.
A privileged or same-UID process can still rename or replace entries
between system calls. Use separate gateway and adapter identities; the
gateway must have traversal access without parent-directory write
access. Startup performs bounded local filesystem work without retries.
A blocked filesystem syscall cannot be interrupted by an asyncio
deadline. Use a local runtime directory with predictable filesystem
behavior. Each service needs its own protected deployment configuration.

## Transport boundaries

Request handlers receive authenticated connection context and a
validated typed request. They run concurrently within connection
capacity, so status and cancellation can run while other handlers wait.
Normal handler exceptions map to a generic protocol error. A handler
timeout or a malformed handler result closes the connection when safe
admission cannot be established. Handler tasks must be cooperative with
cancellation. A later phase must supervise committed operations outside
the request task lifetime and keep them independent of disconnects.
Handlers may publish an event after returning a successful admission
and must supply the matching connection, request, user and operation
identifiers. The transport validates their correlation and sequences.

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
has no credential substitution option. Linux deployment checks must
still verify separate service identities, directory and group
permissions, and the final service deployment. No Pi process, session
database, or Telegram integration is started by Phase 2A.
