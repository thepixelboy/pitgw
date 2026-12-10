"""Linux kernel and deployment checks for the single cgroups v2 backend."""

import errno
import hashlib
import json
import os
import platform
import re
import select
import signal
import stat
import struct
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast

from pitgw.sessions.files import absolute_path, directory, identity
from pitgw.sessions.models import Identity

_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,127}")
_HEX = re.compile(r"[a-f0-9]{64}")
_REPORT = struct.Struct("@ii")
_CONTROL_LIMIT = 65536
_DIR = os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class SupervisionError(RuntimeError):
    """Sanitized failure to establish launch or cleanup guarantees."""


class Launcher(Protocol):
    def is_cgroup(self, fd: int, /) -> bool: ...

    def spawn(
        self,
        fds: tuple[int, ...],
        argv: tuple[bytes, ...],
        environment: tuple[bytes, ...],
        profile: bytes,
        result: bytearray,
        /,
    ) -> None: ...


@dataclass(frozen=True)
class ExitStatus:
    code: int
    status: int


class _WaitResult(Protocol):
    @property
    def si_pid(self) -> int: ...

    @property
    def si_code(self) -> int: ...

    @property
    def si_status(self) -> int: ...


def _launcher() -> Launcher:
    release = re.match(r"^(\d+)\.(\d+)", platform.release())
    if (
        sys.platform != "linux"
        or platform.machine() not in ("x86_64", "aarch64")
        or release is None
        or (int(release[1]), int(release[2])) < (5, 14)
    ):
        raise SupervisionError(
            "process supervision requires supported Linux 5.14 or newer"
        )
    if os.getuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid():
        raise SupervisionError(
            "process supervision requires an unprivileged service identity"
        )
    if not all(hasattr(os, name) for name in ("waitid", "P_PIDFD")) or not hasattr(
        signal, "pidfd_send_signal"
    ):
        raise SupervisionError("the runtime lacks pidfd supervision support")
    try:
        return cast(Launcher, import_module("pitgw.supervision._launch"))
    except ImportError:
        raise SupervisionError("the native launcher could not be loaded") from None


def _safe_info(info: os.stat_result) -> bool:
    return info.st_uid == 0 and not info.st_mode & 0o022


def _file_stamp(info: os.stat_result) -> tuple[Identity, int, int, int]:
    return identity(info), info.st_ctime_ns, info.st_mtime_ns, info.st_size


@contextmanager
def _admin_file(path: Path) -> Iterator[int]:
    """Pin an administrator-owned file and require protected entire ancestry."""
    current = os.open("/", os.O_RDONLY | _DIR)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | _DIR, dir_fd=current)
            os.close(current)
            current = child
            if not _safe_info(os.fstat(current)):
                raise SupervisionError(
                    "deployment file ancestry is not administrator-protected"
                )
        fd = os.open(path.name, _READ, dir_fd=current)
        try:
            before = os.fstat(fd)
            if not _safe_info(before) or not stat.S_ISREG(before.st_mode):
                raise SupervisionError(
                    "deployment file is not an administrator-owned regular file"
                )
            yield fd
            if _file_stamp(os.fstat(fd)) != _file_stamp(before):
                raise SupervisionError("deployment file changed during verification")
        finally:
            os.close(fd)
    finally:
        os.close(current)


def _small_at(name: str, parent: int | None = None) -> bytes:
    fd = os.open(name, _READ, dir_fd=parent)
    try:
        return _bounded_read(fd, _CONTROL_LIMIT)
    finally:
        os.close(fd)


def _bounded_read(fd: int, limit: int) -> bytes:
    data = bytearray()
    while len(data) <= limit:
        chunk = os.read(fd, min(8192, limit + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise SupervisionError("kernel or deployment record exceeds its limit")


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


@dataclass(frozen=True)
class Profile:
    """Host approval bound to the boot, exact binary and effective policy."""

    revision: str
    boot: str
    kernel: str
    supervisor: str
    workload: str
    stack: str
    executable_sha256: str
    service_uid: str
    cgroup_root: str
    supervisor_leaf: str

    @classmethod
    def read(cls, path: Path) -> "Profile":
        try:
            with _admin_file(path) as fd:
                values = json.loads(_bounded_read(fd, 8192), object_pairs_hook=_pairs)
            if (
                type(values) is not dict
                or set(values) != set(cls.__annotations__)
                or any(
                    type(value) is not str
                    or not 1 <= len(value) <= 1024
                    or not value.isascii()
                    or not value.isprintable()
                    for value in values.values()
                )
            ):
                raise ValueError
            profile = cls(**values)
            if (
                not _TOKEN.fullmatch(profile.revision)
                or not _TOKEN.fullmatch(profile.stack)
                or not _HEX.fullmatch(profile.executable_sha256)
                or not profile.workload.endswith(" (enforce)")
                or profile.workload == profile.supervisor
            ):
                raise ValueError
            return profile
        except (OSError, ValueError, RecursionError):
            raise SupervisionError(
                "deployment qualification record unavailable or invalid"
            ) from None

    def verify_supervisor(self) -> None:
        if (
            str(os.geteuid()) != self.service_uid
            or _small_at("/proc/sys/kernel/random/boot_id").strip()
            != self.boot.encode()
            or platform.release() != self.kernel
            or _small_at("/proc/self/attr/apparmor/current").rstrip(b"\n\0")
            != self.supervisor.encode()
        ):
            raise SupervisionError("effective supervisor identity or kernel changed")

    @contextmanager
    def executable(self, path: Path) -> Iterator[int]:
        with _admin_file(path) as fd:
            info = os.fstat(fd)
            if (
                not 4 <= info.st_size <= 256 * 1024 * 1024
                or os.pread(fd, 4, 0) != b"\x7fELF"
            ):
                raise SupervisionError(
                    "workload entry must be a qualified ELF executable"
                )
            digest = hashlib.sha256()
            offset = 0
            while offset < info.st_size:
                block = os.pread(fd, min(info.st_size - offset, 1024 * 1024), offset)
                if not block:
                    raise SupervisionError("workload executable changed")
                digest.update(block)
                offset += len(block)
            if (
                digest.hexdigest() != self.executable_sha256
                or os.fstat(fd).st_ctime_ns != info.st_ctime_ns
            ):
                raise SupervisionError(
                    "workload executable does not match qualification"
                )
            yield fd

    def verify_child(self, pid: int) -> None:
        base = f"/proc/{pid}"
        status = _small_at(f"{base}/status").splitlines()
        supervisor_status = _small_at("/proc/self/status").splitlines()
        filters = b"Seccomp_filters:\t"
        counts = [
            [line[len(filters) :] for line in raw if line.startswith(filters)]
            for raw in (status, supervisor_status)
        ]
        if (
            _small_at(f"{base}/attr/apparmor/current").rstrip(b"\n\0")
            != self.workload.encode()
            or b"PPid:\t" + str(os.getpid()).encode() not in status
            or b"NoNewPrivs:\t1" not in status
            or b"Seccomp:\t2" not in status
            or any(len(field) != 1 or not field[0].isdigit() for field in counts)
            or int(counts[0][0]) <= int(counts[1][0])
        ):
            raise SupervisionError("gated workload confinement could not be verified")


class Linux:
    """Pinned deployment configuration. Created explicitly on the production path."""

    def __init__(
        self, root: str, supervisor_leaf: str, qualification: str, max_tasks: int
    ):
        self.launcher = _launcher()
        self.path = absolute_path(root)
        self.qualification = absolute_path(qualification)
        if (
            not _TOKEN.fullmatch(supervisor_leaf)
            or supervisor_leaf in (".", "..")
            or supervisor_leaf.startswith("operation-")
            or type(max_tasks) is not int
            or not 1 <= max_tasks <= 2**31 - 1
        ):
            raise SupervisionError("invalid delegated supervisor leaf or task budget")
        self.supervisor_leaf = supervisor_leaf
        self.max_tasks = max_tasks
        self.profile = Profile.read(self.qualification)
        self.profile.verify_supervisor()
        if (
            self.profile.cgroup_root != str(self.path)
            or self.profile.supervisor_leaf != supervisor_leaf
        ):
            raise SupervisionError("delegation does not match the qualified profile")
        self.anchor_identity: Identity | None = None
        self.namespace = identity(os.stat("/proc/self/ns/cgroup"))
        with self.root() as fd:
            self.anchor_identity = identity(os.fstat(fd))
            parent = os.open(supervisor_leaf, os.O_RDONLY | _DIR, dir_fd=fd)
            try:
                if (
                    _small_at("cgroup.type", fd) != b"domain\n"
                    or b"pids" not in _small_at("cgroup.subtree_control", fd).split()
                    or str(os.getpid()).encode()
                    not in _small_at("cgroup.procs", parent).split()
                ):
                    raise SupervisionError(
                        "delegation does not contain the configured supervisor"
                    )
            finally:
                os.close(parent)
        self.anchor = json.dumps(
            (
                self.profile.boot,
                self.namespace,
                str(self.path),
                self.anchor_identity,
                self.supervisor_leaf,
                self.profile.revision,
                self.profile.kernel,
                self.profile.supervisor,
                self.profile.workload,
                self.profile.stack,
                self.profile.executable_sha256,
            )
        )

    def qualify(self) -> None:
        if Profile.read(self.qualification) != self.profile:
            raise SupervisionError("deployment qualification changed")
        self.profile.verify_supervisor()

    @contextmanager
    def root(self) -> Iterator[int]:
        with directory(self.path) as fd:
            if (
                not self.launcher.is_cgroup(fd)
                or identity(os.stat("/proc/self/ns/cgroup")) != self.namespace
                or (
                    self.anchor_identity is not None
                    and identity(os.fstat(fd)) != self.anchor_identity
                )
            ):
                raise SupervisionError("containment anchor identity changed")
            yield fd

    def names(self) -> set[str]:
        with self.root() as fd:
            with os.scandir(fd) as entries:
                return {
                    entry.name
                    for entry in entries
                    if entry.is_dir(follow_symlinks=False)
                } - {self.supervisor_leaf}

    def create(self, name: str) -> Identity:
        with self.root() as root:
            os.mkdir(name, dir_fd=root)
            with self.leaf(name, None) as fd:
                if _small_at("cgroup.type", fd) != b"domain\n" or self.populated(fd):
                    raise SupervisionError("new containment leaf is inconsistent")
                self._write(fd, "pids.max", str(self.max_tasks).encode())
                if _small_at("pids.max", fd).strip() != str(self.max_tasks).encode():
                    raise SupervisionError("finite task budget could not be verified")
                kill = os.open("cgroup.kill", os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(kill)
                return identity(os.fstat(fd))

    @contextmanager
    def leaf(self, name: str, expected: Identity | None) -> Iterator[int]:
        with self.root() as base:
            fd = os.open(name, os.O_RDONLY | _DIR, dir_fd=base)
            try:
                if not self.launcher.is_cgroup(fd) or (
                    expected is not None and identity(os.fstat(fd)) != expected
                ):
                    raise SupervisionError("containment leaf identity changed")
                yield fd
            finally:
                os.close(fd)

    def exists(self, name: str) -> bool:
        with self.root() as fd:
            try:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            return True

    @staticmethod
    def populated(fd: int) -> bool:
        fields = [
            line
            for line in _small_at("cgroup.events", fd).splitlines()
            if line.split()[:1] == [b"populated"]
        ]
        if fields == [b"populated 0"]:
            return False
        if fields == [b"populated 1"]:
            return True
        raise SupervisionError("invalid containment population evidence")

    @staticmethod
    def members(fd: int) -> set[int]:
        raw = _small_at("cgroup.procs", fd).split()
        if any(
            value[:1] == b"0" or not value.isdigit() or len(value) > 10 for value in raw
        ):
            raise SupervisionError("invalid containment membership evidence")
        return {int(value) for value in raw}

    @staticmethod
    def _write(fd: int, name: str, value: bytes) -> None:
        control = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            if os.write(control, value) != len(value):
                raise SupervisionError("incomplete cgroup control write")
        finally:
            os.close(control)

    def kill(self, fd: int) -> None:
        self._write(fd, "cgroup.kill", b"1")

    def remove(self, name: str, expected: Identity) -> None:
        with self.root() as root, self.leaf(name, expected) as leaf:
            if self.populated(leaf):
                raise SupervisionError("refusing to remove a populated scope")
            if identity(os.stat(name, dir_fd=root, follow_symlinks=False)) != expected:
                raise SupervisionError("scope replacement discovered before removal")
            os.rmdir(name, dir_fd=root)


class Process:
    """Owns the parent pipe ends and pidfd. Stdio users borrow descriptors."""

    def __init__(self) -> None:
        self.pid = -1
        self.pidfd = -1
        self.stdin = -1
        self.stdout = -1
        self.stderr = -1
        self.report = -1
        self.gate = -1
        self.exit_status: ExitStatus | None = None

    def close_io(self, name: str) -> None:
        fd = cast(int, getattr(self, name))
        if fd >= 0:
            setattr(self, name, -1)
            os.close(fd)

    def close(self) -> None:
        for name in ("gate", "stdin", "stdout", "stderr", "report", "pidfd"):
            self.close_io(name)

    def spawn(
        self,
        launcher: Launcher,
        profile: Profile,
        cgroup: int,
        executable: int,
        cwd: int,
        argv: tuple[bytes, ...],
        environment: tuple[bytes, ...],
    ) -> None:
        result = bytearray(_REPORT.pack(-1, -1))
        child_ends: list[int] = []
        try:
            for name in ("stdin", "stdout", "stderr", "gate", "report"):
                read_end, write_end = os.pipe()
                parent_writes = name in ("stdin", "gate")
                setattr(self, name, write_end if parent_writes else read_end)
                child_ends.append(read_end if parent_writes else write_end)
                os.set_blocking(getattr(self, name), False)
            stdin, stdout, stderr, gate, report = child_ends
            launcher.spawn(
                (stdin, stdout, stderr, executable, gate, report, cwd, cgroup),
                argv,
                environment,
                profile.stack.encode(),
                result,
            )
        finally:
            self.pid, self.pidfd = _REPORT.unpack(result)
            for fd in child_ends:
                os.close(fd)

    def _record(self, deadline: float) -> bytes:
        poll = select.poll()
        poll.register(self.report, select.POLLIN)
        remaining = deadline - time.monotonic()
        timeout = max(1, int(min(remaining, 2147483.64) * 1000))
        if remaining <= 0 or not poll.poll(timeout):
            raise SupervisionError("gated launch deadline expired")
        return os.read(self.report, _REPORT.size)

    def ready(self, deadline: float) -> None:
        if self._record(deadline) != _REPORT.pack(0, 0):
            raise SupervisionError("gated child could not establish trusted setup")

    def release(self, deadline: float) -> None:
        if time.monotonic() >= deadline or os.write(self.gate, b"G") != 1:
            raise SupervisionError("gated launch deadline expired")
        self.close_io("gate")

    def exec_finished(self, deadline: float) -> None:
        if self._record(deadline):
            raise SupervisionError("workload exec failed")
        self.close_io("report")

    def reap(self) -> bool:
        if self.exit_status is None and self.pidfd >= 0:
            wait = cast(
                Callable[[int, int, int], _WaitResult | None], getattr(os, "waitid")
            )
            result = wait(getattr(os, "P_PIDFD"), self.pidfd, os.WEXITED | os.WNOHANG)
            if result is not None:
                if result.si_pid != self.pid:
                    raise SupervisionError(
                        "direct child wait identity was inconsistent"
                    )
                self.exit_status = ExitStatus(result.si_code, result.si_status)
        return self.exit_status is not None

    def terminate(self) -> None:
        if self.pidfd < 0 or self.exit_status is not None:
            return
        try:
            send = cast(
                Callable[[int, int], None], getattr(signal, "pidfd_send_signal")
            )
            send(self.pidfd, signal.SIGTERM)
        except OSError as error:
            if error.errno != errno.ESRCH:
                raise
