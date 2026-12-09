"""Gateway-only token selection with no network validation or fallback on errors."""

import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from pitgw.config import ConfigError

_MAX_TOKEN_BYTES = 4096
_TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")


class TokenSource(StrEnum):
    FILE = "file"
    SYSTEMD = "systemd"
    ENVIRONMENT = "environment"


@dataclass(frozen=True)
class Credential:
    source: TokenSource
    value: str = field(repr=False)


def _token_file(path: Path, *, optional: bool) -> str | None:
    try:
        # Nonblocking and no-follow prevent a credential path from opening a FIFO
        # indefinitely or selecting a different file through a final symlink.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        if optional:
            return None
        raise ConfigError("telegram token file is missing") from None
    except (OSError, ValueError):
        raise ConfigError("telegram token file cannot be opened safely") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ConfigError("telegram token file must be regular and private")
        raw = bytearray()
        while len(raw) <= _MAX_TOKEN_BYTES:
            chunk = os.read(fd, _MAX_TOKEN_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) > _MAX_TOKEN_BYTES:
            raise ConfigError("telegram token file exceeds its byte limit")
        text = raw.decode("utf-8")
        token = text[:-2] if text.endswith("\r\n") else text.removesuffix("\n")
    except (OSError, UnicodeError):
        raise ConfigError("telegram token file cannot be read") from None
    finally:
        os.close(fd)
    return token


def _validated(source: TokenSource, token: str) -> Credential:
    # Bot API tokens are URL path components. The client verifies authenticity
    # during network initialization, which configuration inspection never calls.
    if len(token) > _MAX_TOKEN_BYTES or not _TOKEN_PATTERN.fullmatch(token):
        raise ConfigError("telegram token must match digits:URL-safe-secret syntax")
    return Credential(source, token)


def select_credential(token_file: str | None, environ: Mapping[str, str]) -> Credential:
    """Resolve and validate the first configured or discovered token source."""
    if token_file is not None:
        token = _token_file(Path(token_file), optional=False)
        if token is None:
            raise ConfigError("telegram token file is missing")
        return _validated(TokenSource.FILE, token)
    if "CREDENTIALS_DIRECTORY" in environ:
        directory = Path(environ["CREDENTIALS_DIRECTORY"])
        if not directory.is_absolute() or "\0" in str(directory):
            raise ConfigError("CREDENTIALS_DIRECTORY must be an absolute directory")
        try:
            if not directory.is_dir():
                raise ConfigError("CREDENTIALS_DIRECTORY does not name a directory")
        except OSError:
            raise ConfigError("CREDENTIALS_DIRECTORY cannot be checked") from None
        token = _token_file(directory / "telegram-token", optional=True)
        if token is not None:
            return _validated(TokenSource.SYSTEMD, token)
    if "PITGW_TELEGRAM_TOKEN" in environ:
        return _validated(TokenSource.ENVIRONMENT, environ["PITGW_TELEGRAM_TOKEN"])
    raise ConfigError("telegram token requires a protected file or credential source")
