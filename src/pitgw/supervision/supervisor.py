"""One child per launch plan. Blocking operations belong on bounded worker threads."""

import fcntl
import json
import math
import os
import select
import stat
import time
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import TIMEOUT_MAX, Lock, RLock

from pitgw.config.models import AdapterConfig
from pitgw.config.validation import inherited_environment
from pitgw.sessions.files import absolute_path, directory, identity
from pitgw.sessions.models import (
    ChildInstance,
    Containment,
    Identity,
    OperationKey,
    RegistryError,
)
from pitgw.sessions.registry import SessionRegistry
from pitgw.supervision.linux import ExitStatus, Linux, Process, SupervisionError


class _Lease:
    """Exclusive non-inherited lock beside the registry, with pinned inode identity."""

    def __init__(self, database_path: str):
        path = absolute_path(database_path)
        self.parent = path.parent
        self.name = f"{path.name}.supervisor.lock"
        self.fd = -1
        try:
            with directory(self.parent, private=True) as parent:
                self.parent_identity = identity(os.fstat(parent))
                self.fd = os.open(
                    self.name,
                    os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=parent,
                )
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.verify()
        except BaseException:
            self.close()
            raise

    def verify(self) -> None:
        if self.fd < 0:
            raise SupervisionError("exclusive supervisor ownership is unavailable")
        info = os.fstat(self.fd)
        with directory(self.parent, private=True) as parent:
            entry = os.stat(self.name, dir_fd=parent, follow_symlinks=False)
            if (
                identity(os.fstat(parent)) != self.parent_identity
                or identity(info) != identity(entry)
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
                or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise SupervisionError("exclusive supervisor lock identity changed")

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


@dataclass
class _Active:
    child: ChildInstance | None = None
    process: Process | None = None
    lock: Lock = field(default_factory=Lock)
    start_receipt: object | None = None
    clean_receipt: object | None = None
    stopped: bool = False
    discarded_output: bool = False


@dataclass(frozen=True)
class Shutdown:
    """Scope cleanup is committed. A restart may have lost direct-child exit status."""

    exit_status: ExitStatus | None
    discarded_output: bool


def _scope_name(child: ChildInstance) -> str:
    return f"operation-{child.containment_id}"


def _deadline(seconds: float) -> float:
    if not math.isfinite(seconds) or seconds <= 0:
        raise SupervisionError("supervision requires a finite positive deadline")
    return time.monotonic() + seconds


class Supervisor:
    """Owns the registry lease, live child handles, and containment evidence.

    The caller owns RPC, terminal decisions and the transport. Call the blocking
    methods from workers and relinquish access to borrowed pipes before shutdown.
    """

    def __init__(
        self,
        config: AdapterConfig,
        *,
        cgroup_root: str,
        supervisor_leaf: str,
        qualification: str,
        max_tasks: int,
    ) -> None:
        self.config = config
        self._active: dict[OperationKey, _Active] = {}
        self._guard = RLock()
        self._closing = False
        self._accepting = False
        self._lease: _Lease | None = None
        path = config.storage.database_path
        try:
            self._qualified = Linux(
                cgroup_root, supervisor_leaf, qualification, max_tasks
            )
            self._lease = _Lease(path)
        except BlockingIOError:
            raise SupervisionError(
                "the supervisor lock is held or unavailable"
            ) from None
        except OSError:
            raise SupervisionError(
                "deployment resources or supervisor lock unavailable"
            ) from None
        try:
            self.registry = SessionRegistry(
                path,
                config.pi.session_directory,
                config.pi.working_directory,
                supervisor=self,
            )
        except BaseException:
            self._lease.close()
            raise

    def _owned(self) -> _Lease:
        if self._lease is None:
            raise SupervisionError("exclusive supervisor ownership is unavailable")
        self._lease.verify()
        return self._lease

    def owns_adapter(self, receipt: object) -> bool:
        return receipt is self._owned()

    def child_started(self, child: ChildInstance, receipt: object) -> bool:
        return self._matches(child, receipt, "start_receipt")

    def containment_clean(self, child: ChildInstance, receipt: object) -> bool:
        return self._matches(child, receipt, "clean_receipt")

    def _matches(self, child: ChildInstance, receipt: object, field: str) -> bool:
        with self._guard:
            active = self._active.get(child.operation)
            return (
                receipt is not None
                and active is not None
                and active.child == child
                and getattr(active, field) is receipt
            )

    def session_unaffected(self, child: ChildInstance, receipt: object) -> bool:
        # Containment alone cannot establish what a dispatched native request did.
        return False

    def recover(self) -> None:
        """Reconcile the registry and durable scopes before accepting new launches."""
        with self._guard:
            if self._active or self._accepting or self._closing:
                raise SupervisionError("restart reconciliation is not available")
            self.registry.begin_restart(self._owned())
            known_operations: set[OperationKey] = set()
            for operation in self.registry.recovery_operations():
                known_operations.add(operation.key)
                try:
                    if operation.child is not None and not operation.cleanup_confirmed:
                        active = _Active(child=operation.child)
                        self._active[operation.key] = active
                        self._clean(
                            active,
                            _deadline(self.config.limits.shutdown_timeout_seconds),
                        )
                        del self._active[operation.key]
                    self.registry.reconcile(operation.key)
                except (SupervisionError, RegistryError, OSError):
                    if operation.key not in self._active:
                        raise
                    # The registry will retain the unresolved operation.
                    self.registry.reconcile(operation.key)
            pending = self.registry.scopes()
            for scope in pending:
                if scope.cleaned:
                    self._prune(scope)
                    self._active.pop(scope.child.operation, None)
                elif scope.child.operation not in known_operations:
                    raise SupervisionError(
                        "scope ledger contains an unattributed operation"
                    )
            if self._qualified.names() - {
                _scope_name(scope.child) for scope in self.registry.scopes()
            }:
                raise SupervisionError(
                    "delegation contains unattributed containment resources"
                )
            self._accepting = True

    @contextmanager
    def launch(
        self, key: OperationKey, environment: Mapping[str, str]
    ) -> Iterator[Process]:
        """Consume one registry claim, hand off borrowed streams, and fence startup."""
        deadline = _deadline(self.config.limits.startup_timeout_seconds)
        active = _Active()
        with self._guard:
            if not self._accepting or self._closing or key in self._active:
                raise SupervisionError("supervisor is not accepting this launch")
            if len(self._active) >= self.config.limits.max_active_processes:
                raise SupervisionError("no verified containment capacity is available")
            self._owned()
            self._active[key] = active
        try:
            with ExitStack() as plan_context, active.lock:
                self._qualified.qualify()
                claim = self.registry.begin_child(key)
                plan = plan_context.enter_context(self.registry.launch_plan(claim))
                active.child = plan.child
                path = absolute_path(self.config.pi.executable)
                argv = [
                    str(path),
                    *self.config.pi.args,
                    "--mode",
                    "rpc",
                    "--session-dir",
                    str(plan.directory),
                ]
                if plan.restore_path is not None:
                    argv.extend(("--session", str(plan.restore_path)))
                approved = inherited_environment(
                    self.config.pi.inherit_environment, environment
                )
                self._start(
                    active,
                    path,
                    plan.cwd,
                    plan.cwd_identity,
                    tuple(map(os.fsencode, argv)),
                    tuple(os.fsencode(f"{k}={v}") for k, v in approved.items()),
                    deadline,
                )
                process = active.process
                if process is None:
                    raise SupervisionError("launch did not return a child")
                preflight = plan_context.pop_all()
            with preflight:
                yield process
        except BaseException as error:
            if active.child is not None and not active.stopped:
                self.stop(key)
            else:
                with self._guard:
                    self._active.pop(key, None)
            if isinstance(error, (OSError, ValueError)):
                raise SupervisionError("trusted child setup failed") from None
            raise

    def _start(
        self,
        active: _Active,
        path: Path,
        cwd: Path,
        cwd_identity: Identity,
        argv: tuple[bytes, ...],
        environment: tuple[bytes, ...],
        deadline: float,
    ) -> None:
        child = active.child
        if child is None:
            raise SupervisionError("launch lacks an owned operation")
        profile = self._qualified.profile
        name = _scope_name(child)
        with profile.executable(path) as executable, directory(cwd) as working:
            if identity(os.fstat(working)) != cwd_identity:
                raise SupervisionError("working directory identity changed")
            if time.monotonic() >= deadline:
                raise SupervisionError("launch deadline expired before placement")
            reservation = self.registry.reserve_scope(child, self._qualified.anchor)
            leaf_identity = self._qualified.create(name)
            self.registry.arm_scope(reservation, leaf_identity)
            if not self.registry.placement_permitted(child):
                raise SupervisionError("placement was cancelled")
            if time.monotonic() >= deadline:
                raise SupervisionError("launch deadline expired before placement")
            process = active.process = Process()
            with self._qualified.leaf(name, leaf_identity) as leaf:
                process.spawn(
                    self._qualified.launcher,
                    profile,
                    leaf,
                    executable,
                    working,
                    argv,
                    environment,
                )
                process.ready(deadline)
                if self._qualified.members(leaf) != {process.pid} or process.pidfd < 0:
                    raise SupervisionError("gated child membership is inconsistent")
                profile.verify_child(process.pid)
                self._qualified.qualify()
                self.registry.verify_gated_storage(child)
                self._owned()
                active.start_receipt = object()
                try:
                    self.registry.confirm_started(child, active.start_receipt)
                finally:
                    active.start_receipt = None
                with self._guard, self.registry.child_release(child):
                    if self._closing:
                        raise SupervisionError("supervisor is shutting down")
                    process.release(deadline)
                process.exec_finished(deadline)

    def stop(self, key: OperationKey, *, seconds: float | None = None) -> Shutdown:
        """Seal and stop one operation. Raise while its cleanup remains unresolved."""
        deadline = _deadline(
            self.config.limits.shutdown_timeout_seconds if seconds is None else seconds
        )
        with self._guard:
            active = self._active.get(key)
        if active is None:
            raise SupervisionError("operation has no owned containment")
        remaining = max(0.0, deadline - time.monotonic())
        if not active.lock.acquire(timeout=min(TIMEOUT_MAX, remaining)):
            raise SupervisionError("startup still holds containment")
        try:
            result = self._clean(active, deadline)
            with self._guard:
                if self._active.get(key) is active:
                    del self._active[key]
            return result
        except (OSError, RegistryError):
            raise SupervisionError("operation containment remains unresolved") from None
        finally:
            active.lock.release()

    def _clean(self, active: _Active, deadline: float) -> Shutdown:
        child, process = active.child, active.process
        if child is None:
            raise SupervisionError("operation has no established launch identity")
        if active.stopped:
            return Shutdown(
                process.exit_status if process else None, active.discarded_output
            )
        self._owned()
        if process is not None:
            process.close_io("gate")
            process.close_io("stdin")
        scope = self.registry.scope(child)
        name = _scope_name(child)
        if scope is None or scope.leaf is None:
            if (process is not None and process.pid >= 0) or self._qualified.exists(
                name
            ):
                raise SupervisionError("unarmed scope could not be verified")
        elif not scope.cleaned:
            if json.loads(scope.anchor)[:5] != json.loads(self._qualified.anchor)[:5]:
                raise SupervisionError("recorded containment anchor changed")
            with self._qualified.leaf(name, scope.leaf) as leaf:
                self._shutdown_scope(leaf, active, deadline)
            if scope.anchor != self._qualified.anchor:
                raise SupervisionError(
                    "previous scope enforcement cannot be established"
                )
            self._qualified.qualify()
        if scope is None or not scope.cleaned:
            active.clean_receipt = object()
            try:
                self.registry.confirm_cleanup(child, active.clean_receipt)
            finally:
                active.clean_receipt = None
        if process is not None:
            process.close()
        scope = self.registry.scope(child)
        if scope is not None:
            self._prune(scope)
        active.stopped = True
        return Shutdown(
            process.exit_status if process else None, active.discarded_output
        )

    def _shutdown_scope(self, leaf: int, active: _Active, deadline: float) -> None:
        process = active.process
        start = time.monotonic()
        remaining = max(0.0, deadline - start)
        graceful = start + remaining / 3 if process is not None else start
        hard = start + remaining * (2 / 3) if process is not None else start
        sent_term = sent_kill = False
        while True:
            if process is not None:
                for fd in (process.stdout, process.stderr):
                    if fd >= 0:
                        try:
                            active.discarded_output |= bool(os.read(fd, 16384))
                        except BlockingIOError:
                            pass
                try:
                    reaped = process.pid < 0 or process.reap()
                except (OSError, SupervisionError):
                    # Preserve the uncertainty while still clearing the isolated scope.
                    reaped = False
            else:
                reaped = True
            populated = self._qualified.populated(leaf)
            if not populated and reaped:
                if process is not None:
                    # Check bytes buffered after the first drain.
                    for fd in (process.stdout, process.stderr):
                        if fd >= 0:
                            poll = select.poll()
                            poll.register(fd, select.POLLHUP)
                            if not any(
                                events & select.POLLHUP for _, events in poll.poll(0)
                            ):
                                raise SupervisionError(
                                    "child output writers remain unresolved"
                                )
                            try:
                                active.discarded_output |= bool(os.read(fd, 16384))
                            except BlockingIOError:
                                pass
                return
            now = time.monotonic()
            if now >= deadline:
                raise SupervisionError(
                    "shutdown deadline expired without cleanup evidence"
                )
            if process is not None and not reaped and not sent_term and now >= graceful:
                try:
                    process.terminate()
                except OSError:
                    hard = now
                sent_term = True
            if populated and not sent_kill and now >= hard:
                self._qualified.kill(leaf)
                sent_kill = True
            time.sleep(min(0.01, max(0.0, deadline - now)))

    def _prune(self, scope: Containment) -> None:
        if not scope.cleaned:
            raise SupervisionError("scope cleanup is not durably committed")
        name = _scope_name(scope.child)
        if self._qualified.exists(name):
            if scope.leaf is None or scope.anchor != self._qualified.anchor:
                raise SupervisionError("remaining scope ownership cannot be verified")
            self._qualified.remove(name, scope.leaf)
        elif json.loads(scope.anchor)[:5] != json.loads(self._qualified.anchor)[:5]:
            raise SupervisionError("scope disappearance cannot be attributed")
        self.registry.forget_scope(scope)

    def close(self, *, seconds: float | None = None) -> None:
        """Bound shutdown work and retain the lease while cleanup is unresolved."""
        deadline = _deadline(
            self.config.limits.shutdown_timeout_seconds if seconds is None else seconds
        )
        with self._guard:
            self._closing = True
            if self._lease is None:
                return
            keys = tuple(self._active)
        for key in keys:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                self.stop(key, seconds=left)
            except SupervisionError:
                continue
        with self._guard:
            if self._active:
                raise SupervisionError(
                    "shutdown incomplete; containment and ownership retained"
                )
            if self.registry.scopes() or self._qualified.names():
                raise SupervisionError("shutdown incomplete; scope records remain")
            self.registry.close()
            self._lease.close()
            self._lease = None
