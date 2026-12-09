"""Conversation-profile input classification, independent of Telegram transport."""

from enum import StrEnum

WHITESPACE = (
    "\t\n\v\f\r \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


class InputError(ValueError):
    """Invalid conversation input, with diagnostics that omit the input."""


class GatewayCommand(StrEnum):
    START = "/start"
    HELP = "/help"
    NEW = "/new"
    STATUS = "/status"
    CANCEL = "/cancel"


def _first_content(text: str, max_bytes: int) -> str:
    if type(text) is not str:
        raise InputError("text must be a string")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise InputError("text contains invalid Unicode") from None
    if size > max_bytes:
        raise InputError("text exceeds its byte limit")
    content = text.lstrip(WHITESPACE)
    if not content:
        raise InputError("text is empty")
    return content[0]


def validate_prompt(text: str, max_bytes: int) -> str:
    """Validate a plain IPC prompt and return the original string unchanged."""
    if _first_content(text, max_bytes) == "/":
        raise InputError("leading slash input is unsupported")
    return text


def classify_gateway_text(
    text: str, max_bytes: int, *, bot_username: str | None = None
) -> GatewayCommand | str:
    """Recognize gateway commands only, otherwise return the original text."""
    if _first_content(text, max_bytes) != "/":
        return text
    command, separator, suffix = text.partition("@")
    if separator and (
        not suffix
        or not suffix.isascii()
        or bot_username is None
        or not bot_username.isascii()
        or suffix.lower() != bot_username.lower()
    ):
        raise InputError("leading slash input is unsupported")
    try:
        return GatewayCommand(command)
    except ValueError:
        raise InputError("leading slash input is unsupported") from None
