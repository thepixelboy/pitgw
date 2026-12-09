"""Finite RPC policy for the typed PiTGW v1 surface."""

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class Method(StrEnum):
    PROMPT = "prompt"
    NEW_SESSION = "new_session"
    STATUS = "status"
    CANCEL = "cancel"
    THINKING_LEVELS = "thinking_levels"


class Mode(StrEnum):
    RESTRICTED = "restricted"
    CUSTOM = "custom"
    UNRESTRICTED = "unrestricted"


class NativeClass(StrEnum):
    CORE = "core"
    INTERNAL = "internal"
    OPTIONAL = "optional"
    RESERVED = "reserved"
    DENIED = "denied"
    DEFERRED = "deferred"
    UNKNOWN = "unknown"


OPTIONAL_METHODS = MappingProxyType(
    {Method.THINKING_LEVELS: "get_available_thinking_levels"}
)

_NATIVE = MappingProxyType(
    {
        **dict.fromkeys(("prompt", "new_session"), NativeClass.CORE),
        **dict.fromkeys(
            (
                "abort",
                "clear_queue",
                "get_state",
                "abort_retry",
                "get_session_stats",
                "switch_session",
                "get_last_assistant_text",
                "get_commands",
                "extension_ui_response",
            ),
            NativeClass.INTERNAL,
        ),
        **dict.fromkeys(OPTIONAL_METHODS.values(), NativeClass.OPTIONAL),
        **dict.fromkeys(
            (
                "get_messages",
                "set_model",
                "cycle_model",
                "get_available_models",
                "set_thinking_level",
                "cycle_thinking_level",
                "compact",
                "fork",
                "clone",
                "get_fork_messages",
                "get_entries",
                "get_tree",
                "set_session_name",
            ),
            NativeClass.RESERVED,
        ),
        **dict.fromkeys(
            (
                "steer",
                "follow_up",
                "set_steering_mode",
                "set_follow_up_mode",
                "set_auto_compaction",
                "set_auto_retry",
                "export_html",
            ),
            NativeClass.DENIED,
        ),
        **dict.fromkeys(("bash", "abort_bash"), NativeClass.DEFERRED),
    }
)


def classify_native(name: str) -> NativeClass:
    """Classify a native command without authorizing direct dispatch."""
    return _NATIVE.get(name, NativeClass.UNKNOWN)


@dataclass(frozen=True)
class Policy:
    """Administrator policy over known typed methods."""

    mode: Mode = Mode.RESTRICTED
    additional_commands: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.mode, Mode):
            raise ValueError("unsupported RPC mode")
        if self.additional_commands and self.mode is not Mode.CUSTOM:
            raise ValueError("additional commands require custom mode")
        if len(set(self.additional_commands)) != len(self.additional_commands):
            raise ValueError("additional commands must be unique")
        if any(
            classify_native(name) is not NativeClass.OPTIONAL
            for name in self.additional_commands
        ):
            raise ValueError("additional commands must be supported opt-ins")

    def allows(self, method: str) -> bool:
        """Authorize a typed operation, never a native message."""
        try:
            typed_method = Method(method)
        except ValueError:
            return False
        optional = OPTIONAL_METHODS.get(typed_method)
        return (
            optional is None
            or self.mode is Mode.UNRESTRICTED
            or (self.mode is Mode.CUSTOM and optional in self.additional_commands)
        )
