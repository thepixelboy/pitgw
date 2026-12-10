"""Protected descriptor-relative storage and read-only Pi transcript checks."""

import hashlib
import os
import re
import stat
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from pitgw.protocol.framing import ProtocolError, decode_frame
from pitgw.sessions.models import Identity, UnsafeStorage, UnusableTranscript

MAX_TRANSCRIPT_BYTES = 64 * 1024 * 1024
MAX_RECORD_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 100_000

_DIR = os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_PI_ID = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")
_ENTRY_ID = re.compile(r"[0-9a-f]{8}(?:-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})?")
_BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,239}\.jsonl")
_RECORD_TYPES = frozenset(
    {
        "message",
        "thinking_level_change",
        "model_change",
        "usage",
        "compaction",
        "branch_summary",
        "custom",
        "custom_message",
        "context_edit",
        "label",
        "session_info",
    }
)


MAX_DIRECTORY_ENTRIES = 4096
EMPTY_NAMESPACE = hashlib.sha256().hexdigest()

type Stamp = tuple[str, str, int, int, int, int, int, int]


def stamp(info: os.stat_result) -> Stamp:
    return (
        *identity(info),
        info.st_uid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@dataclass(frozen=True)
class FileEvidence:
    stamp: Stamp
    digest: str

    @property
    def identity(self) -> Identity:
        return self.stamp[:2]


def namespace(parent: int, *, exclude: str | None = None) -> str:
    """Fingerprint a bounded directory inventory. Never select its entries."""
    entries: list[tuple[bytes, Identity]] = []
    try:
        # Use an independent directory offset.
        fd = os.open(".", _DIR | os.O_RDONLY, dir_fd=parent)
        try:
            with os.scandir(fd) as listing:
                for entry in listing:
                    if entry.name == exclude:
                        continue
                    if len(entries) >= MAX_DIRECTORY_ENTRIES:
                        raise UnsafeStorage(
                            "session directory exceeds inspection budget"
                        )
                    entries.append(
                        (
                            os.fsencode(entry.name),
                            identity(entry.stat(follow_symlinks=False)),
                        )
                    )
        finally:
            os.close(fd)
    except OSError:
        raise UnsafeStorage("cannot inspect session directory") from None
    digest = hashlib.sha256()
    for name, metadata in sorted(entries):
        digest.update(name + b"\0" + repr(metadata).encode("ascii") + b"\0")
    return digest.hexdigest()


def identity(info: os.stat_result) -> Identity:
    """Represent device and inode without SQLite signed-integer truncation."""
    return str(info.st_dev), str(info.st_ino)


def absolute_path(raw: str) -> Path:
    path = Path(raw)
    if (
        not path.is_absolute()
        or path.as_posix() != raw
        or ".." in path.parts
        or "\0" in raw
    ):
        raise UnsafeStorage("storage requires a canonical absolute path")
    return path


def entry_stat(parent: int, name: str) -> os.stat_result:
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _protected(info: os.stat_result, *, private: bool = False) -> bool:
    mode = stat.S_IMODE(info.st_mode)
    return info.st_uid == os.geteuid() and (mode & (0o077 if private else 0o022)) == 0


@contextmanager
def directory(path: Path, *, private: bool = False) -> Iterator[int]:
    """Walk canonical ancestry without following links."""
    flags = _DIR | os.O_RDONLY
    fd = -1
    try:
        try:
            fd = os.open("/", flags)
            parts = path.parts[1:]
            for index, name in enumerate(parts):
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                info = os.fstat(fd)
                sticky = (
                    index < len(parts) - 1
                    and info.st_uid == 0
                    and info.st_mode & stat.S_ISVTX
                )
                if info.st_uid not in (0, os.geteuid()) or (
                    info.st_mode & 0o022 and not sticky
                ):
                    raise UnsafeStorage("directory ancestry is not protected")
            if private and not _protected(os.fstat(fd), private=True):
                raise UnsafeStorage("storage directory must be private to the adapter")
        except OSError:
            raise UnsafeStorage("cannot open protected directory") from None
        yield fd
    finally:
        if fd >= 0:
            os.close(fd)


@contextmanager
def owned_directory(parent: int, name: str, expected: Identity) -> Iterator[int]:
    """Pin one registry-owned directory and check its existing identity."""
    try:
        fd = os.open(name, _DIR | os.O_RDONLY, dir_fd=parent)
    except OSError:
        raise UnsafeStorage("owned session directory is unavailable") from None
    try:
        if not _protected(os.fstat(fd), private=True):
            raise UnsafeStorage("owned session directory has unsafe permissions")
        verify_entry(parent, name, expected, fd)
        yield fd
        verify_entry(parent, name, expected, fd)
    finally:
        os.close(fd)


def create_directory(parent: int, name: str) -> Identity:
    """Allocate fresh storage exclusively, leaving uncertain artifacts in place."""
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
        info = entry_stat(parent, name)
        if not stat.S_ISDIR(info.st_mode) or not _protected(info, private=True):
            raise UnsafeStorage("fresh session directory is unsafe")
        os.fsync(parent)
    except OSError:
        raise UnsafeStorage("cannot allocate protected session directory") from None
    return identity(info)


def directory_empty(fd: int) -> bool:
    """Check for existing evidence without selecting or adopting an entry."""
    try:
        with os.scandir(fd) as entries:
            return next(entries, None) is None
    except OSError:
        raise UnsafeStorage("cannot inspect protected storage directory") from None


def verify_entry(parent: int, name: str, expected: Identity, fd: int) -> None:
    try:
        if identity(os.fstat(fd)) == expected == identity(entry_stat(parent, name)):
            return
    except OSError:
        pass
    raise UnsafeStorage("storage object identity changed")


def native_basename(parent: Path, path: str, pi_id: str) -> str:
    """Accept a native observation only in the adapter-selected directory."""
    if not _PI_ID.fullmatch(pi_id):
        raise UnusableTranscript("invalid native session identifier")
    try:
        target = absolute_path(path)
    except UnsafeStorage:
        raise UnusableTranscript("invalid native session locator") from None
    if target.parent != parent or not _BASENAME.fullmatch(target.name):
        raise UnusableTranscript("native session locator leaves owned storage")
    return target.name


def require_absent(parent: int, name: str) -> None:
    try:
        entry_stat(parent, name)
    except FileNotFoundError:
        return
    except OSError:
        pass
    raise UnusableTranscript("fresh transcript locator is not absent")


def _regular(info: os.stat_result) -> bool:
    # Pi may inherit a readable file mode inside the private directory.
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and _protected(info)


def _record(
    file: BinaryIO,
    remaining: int,
    update: Callable[[bytes], None],
) -> tuple[dict[str, object] | None, int]:
    line = file.readline(min(MAX_RECORD_BYTES + 2, remaining + 1))
    if not line:
        return None, 0
    if len(line) > remaining:
        raise UnusableTranscript("transcript exceeds the inspection budget")
    update(line)
    try:
        return decode_frame(line, MAX_RECORD_BYTES), len(line)
    except ProtocolError:
        raise UnusableTranscript("invalid transcript record") from None


def _inspect(file: BinaryIO, pi_id: str, cwd: Path) -> str:
    digest = hashlib.sha256()
    header, consumed = _record(file, MAX_TRANSCRIPT_BYTES, digest.update)
    if (
        header is None
        or header.get("type") != "session"
        or type(header.get("version")) is not int
        or header.get("version") != 3
        or header.get("id") != pi_id
        or header.get("cwd") != str(cwd)
        or not isinstance(header.get("timestamp"), str)
        or "parentSession" in header
    ):
        raise UnusableTranscript("invalid transcript header or session identity")
    ids: set[str] = set()
    children: dict[str | None, list[str]] = defaultdict(list)
    editable: set[str] = set()
    references: list[tuple[str, str]] = []
    conversation = False
    while True:
        record, size = _record(file, MAX_TRANSCRIPT_BYTES - consumed, digest.update)
        if record is None:
            break
        consumed += size
        kind, rid, parent = record.get("type"), record.get("id"), record.get("parentId")
        if (
            len(ids) >= MAX_RECORDS
            or not isinstance(kind, str)
            or kind not in _RECORD_TYPES
            or not isinstance(rid, str)
            or not _ENTRY_ID.fullmatch(rid)
            or rid in ids
            or "parentId" not in record
            or (
                parent is not None
                and (not isinstance(parent, str) or parent not in ids)
            )
            or not isinstance(record.get("timestamp"), str)
        ):
            raise UnusableTranscript("invalid transcript entry or lineage")
        children[parent].append(rid)
        _context_reference(record, kind, rid, ids, editable, references)
        ids.add(rid)
        if kind == "message":
            message = record.get("message")
            if not isinstance(message, dict) or not isinstance(
                message.get("role"), str
            ):
                raise UnusableTranscript("invalid transcript message envelope")
            if message["role"] in ("user", "assistant", "toolResult"):
                if not isinstance(message.get("content"), (str, list)):
                    raise UnusableTranscript("invalid transcript conversation envelope")
                editable.add(rid)
                conversation |= message["role"] != "toolResult"
        elif kind == "custom_message":
            editable.add(rid)
    if not conversation:
        raise UnusableTranscript("transcript has no durable conversation")
    _validate_branches(children, references)
    return digest.hexdigest()


def _context_reference(
    record: dict[str, object],
    kind: str,
    rid: str,
    earlier: set[str],
    editable: set[str],
    references: list[tuple[str, str]],
) -> None:
    match kind:
        case "compaction":
            target = record.get("firstKeptEntryId")
            tokens = record.get("tokensBefore")
            if (
                not isinstance(record.get("summary"), str)
                or type(tokens) not in (int, float)
                or not isinstance(target, str)
                or target != rid
                and target not in earlier
                or (
                    "systemMessage" in record
                    and not isinstance(record["systemMessage"], dict)
                )
            ):
                raise UnusableTranscript("invalid transcript compaction")
            if target != rid:
                references.append((rid, target))
        case "context_edit":
            target = record.get("targetId")
            replacement = record.get("replacement")
            if (
                not isinstance(target, str)
                or target not in editable
                or "replacement" not in record
                or (
                    replacement is not None
                    and (
                        not isinstance(replacement, dict)
                        or not isinstance(replacement.get("content"), (str, list))
                    )
                )
            ):
                raise UnusableTranscript("invalid transcript context edit")
            references.append((rid, target))
        case "branch_summary":
            source = record.get("fromId")
            if (
                not isinstance(source, str)
                or source != "root"
                and source not in earlier
                or not isinstance(record.get("summary"), str)
            ):
                raise UnusableTranscript("invalid transcript branch summary")
        case "model_change":
            if not all(
                isinstance(record.get(key), str) for key in ("provider", "modelId")
            ):
                raise UnusableTranscript("invalid transcript model change")
        case "thinking_level_change":
            if not isinstance(record.get("thinkingLevel"), str):
                raise UnusableTranscript("invalid transcript thinking level")
        case "custom_message":
            if (
                not isinstance(record.get("customType"), str)
                or not isinstance(record.get("content"), (str, list))
                or type(record.get("display")) is not bool
            ):
                raise UnusableTranscript("invalid transcript custom message")


def _validate_branches(
    children: dict[str | None, list[str]], references: list[tuple[str, str]]
) -> None:
    if not references:
        return
    # Index subtree intervals once. Following a parent chain for every
    # reference would make an adversarial deep transcript quadratic.
    stack = [(root, False) for root in reversed(children[None])]
    starts: dict[str, int] = {}
    ends: dict[str, int] = {}
    while stack:
        node, closing = stack.pop()
        if closing:
            ends[node] = len(starts)
        else:
            starts[node] = len(starts)
            stack.append((node, True))
            stack.extend((child, False) for child in reversed(children.get(node, [])))
    if any(
        not starts[target] <= starts[node] < ends[target] for node, target in references
    ):
        raise UnusableTranscript("transcript reference leaves its branch")


@contextmanager
def transcript(
    parent: int,
    name: str,
    pi_id: str,
    cwd: Path,
    expected: Identity | None,
    *,
    durable: bool = False,
) -> Iterator[FileEvidence]:
    """Inspect an exact Pi transcript and keep its inode pinned during handoff."""
    try:
        before = entry_stat(parent, name)
        if not _regular(before) or not 0 < before.st_size <= MAX_TRANSCRIPT_BYTES:
            raise UnusableTranscript("transcript has unsafe type, mode or size")
        fd = os.open(name, _FILE, dir_fd=parent)
    except OSError:
        raise UnusableTranscript("owned transcript is unavailable") from None
    try:
        opened = os.fstat(fd)
        actual = identity(opened)
        if (
            not _regular(opened)
            or actual != identity(before)
            or expected not in (None, actual)
        ):
            raise UnusableTranscript("transcript identity changed")
        try:
            with os.fdopen(os.dup(fd), "rb") as stream:
                digest = _inspect(stream, pi_id, cwd)
            after = os.fstat(fd)
            if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
            ):
                raise UnusableTranscript("transcript changed during inspection")
            verify_entry(parent, name, actual, fd)
            if durable:
                os.fsync(fd)
                os.fsync(parent)
        except (OSError, UnsafeStorage):
            raise UnusableTranscript("cannot verify transcript identity") from None
        yield FileEvidence(stamp(opened), digest)
        try:
            verify_entry(parent, name, actual, fd)
            after = os.fstat(fd)
            if not _regular(after) or (
                opened.st_size,
                opened.st_mtime_ns,
                opened.st_ctime_ns,
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise UnusableTranscript("transcript permissions or links changed")
        except (OSError, UnsafeStorage):
            raise UnusableTranscript(
                "transcript identity changed during handoff"
            ) from None
    finally:
        os.close(fd)
