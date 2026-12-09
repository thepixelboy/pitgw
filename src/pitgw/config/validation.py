"""Local deployment prerequisite checks and the Pi 1.8.0 argument grammar."""

import grp
import os
import pwd
import re
import stat
from collections.abc import Mapping
from pathlib import Path

from pitgw.config import ConfigError

_VALUE_FLAGS = frozenset(
    {"--agent-dir", "--tools", "--exclude-tools", "--system-prompt"}
)
_REPEATABLE = frozenset(
    {
        "--extension",
        "--skill",
        "--prompt-template",
        "--append-system-prompt",
    }
)
_SWITCHES = frozenset(
    {
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-context-files",
        "--no-tools",
        "--no-builtin-tools",
        "--no-mcp",
        "--offline",
        "--approve",
        "--no-approve",
    }
)
_ENV_DISALLOWED = frozenset({"PI_CODING_AGENT_SESSION_DIR", "PITGW_TELEGRAM_TOKEN"})


def validate_pi_args(args: tuple[str, ...]) -> None:
    """Validate extra options without building an executable command."""
    seen: set[str] = set()
    tokens = iter(args)
    for option in tokens:
        if option not in _VALUE_FLAGS | _REPEATABLE | _SWITCHES:
            raise ConfigError("pi.args contains an unsupported or reserved option")
        if option in seen and option not in _REPEATABLE:
            raise ConfigError("pi.args repeats a nonrepeatable option")
        seen.add(option)
        if option not in _SWITCHES:
            value = next(tokens, "")
            if not value or value.startswith(("-", "@")) or "\0" in value:
                raise ConfigError(f"pi.args requires a separate value for {option}")
            if option == "--agent-dir" and not Path(value).is_absolute():
                raise ConfigError("pi.args --agent-dir must be absolute")
    if {"--approve", "--no-approve"} <= seen or (
        "--no-tools" in seen
        and seen & {"--tools", "--exclude-tools", "--no-builtin-tools"}
    ):
        raise ConfigError("pi.args contains conflicting options")


def validate_environment(names: tuple[str, ...]) -> None:
    """Reject invalid, repeated and reserved inherited environment names."""
    if len(set(names)) != len(names):
        raise ConfigError("pi.inherit_environment names must be unique")
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in names):
        raise ConfigError("pi.inherit_environment requires ASCII variable names")
    if _ENV_DISALLOWED.intersection(names):
        raise ConfigError("pi.inherit_environment contains a reserved variable")


def inherited_environment(
    names: tuple[str, ...], source: Mapping[str, str]
) -> dict[str, str]:
    """Build the allowlisted environment without modifying the parent environment."""
    validate_environment(names)
    return {name: source[name] for name in names if name in source}


def resolve_peer(name: str, setting: str) -> int:
    """Resolve an exact account name without echoing the supplied value."""
    if not name or name.isdigit() or "\0" in name or any(c.isspace() for c in name):
        raise ConfigError(f"{setting} requires exact account names")
    try:
        return pwd.getpwnam(name).pw_uid
    except (KeyError, OSError, UnicodeError):
        raise ConfigError(f"{setting} contains an unresolved account") from None


def resolve_peers(names: tuple[str, ...]) -> tuple[int, ...]:
    """Resolve exact account names and reject aliases of the same UID."""
    uids: list[int] = []
    for name in names:
        uid = resolve_peer(name, "server.allowed_peer_users")
        if uid in uids:
            raise ConfigError("server.allowed_peer_users contains a duplicate UID")
        uids.append(uid)
    return tuple(uids)


def resolve_group(name: str | None) -> int | None:
    """Resolve the socket group and verify the service can assign it."""
    if name is None:
        return None
    try:
        gid = grp.getgrnam(name).gr_gid
    except (KeyError, OSError, UnicodeError):
        raise ConfigError("server.socket_group is not a known group") from None
    if gid not in {os.getegid(), *os.getgroups()}:
        raise ConfigError(
            "server.socket_group is not available to the service identity"
        )
    return gid


def validate_socket_mode(mode: str) -> None:
    """Require a private Unix socket permission mode."""
    if not re.fullmatch(r"0[0-7]{3}", mode) or int(mode, 8) & 0o007:
        raise ConfigError(
            "server.socket_mode must be octal without other-user permissions"
        )


def check_path(path: str, setting: str, kind: str) -> None:
    """Inspect prerequisites without creating files or connecting to a socket."""
    target = Path(path)
    try:
        if kind in {"executable", "workspace", "sessions"} and not target.is_absolute():
            raise ConfigError(f"{setting} must be absolute")
        if kind == "executable":
            if not target.is_file() or not os.access(target, os.X_OK):
                raise ConfigError(f"{setting} must be an executable file")
        elif kind in {"workspace", "sessions"}:
            access = os.X_OK | (os.W_OK if kind == "sessions" else 0)
            if not target.is_dir() or not os.access(target, access):
                raise ConfigError(f"{setting} must be an accessible directory")
        else:
            if not target.parent.is_dir() or not os.access(
                target.parent, os.W_OK | os.X_OK
            ):
                raise ConfigError(f"{setting} requires an accessible parent directory")
            try:
                mode = target.lstat().st_mode
            except FileNotFoundError:
                return
            if kind == "database":
                if not stat.S_ISREG(mode) or not os.access(target, os.R_OK | os.W_OK):
                    raise ConfigError(f"{setting} must name a writable regular file")
            elif not stat.S_ISSOCK(mode):
                raise ConfigError(f"{setting} must name a socket or an unused path")
    except (OSError, ValueError) as error:
        if isinstance(error, ConfigError):
            raise
        raise ConfigError(f"{setting} cannot be checked") from None
