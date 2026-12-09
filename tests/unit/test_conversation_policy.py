"""Authorization-independent policy and precise Unicode conversation rules."""

import re
from pathlib import Path

import pytest

from pitgw.conversation import (
    GatewayCommand,
    InputError,
    classify_gateway_text,
    validate_prompt,
)
from pitgw.policy import Method, Mode, NativeClass, Policy, classify_native


@pytest.mark.parametrize(
    "text", [" Explain /tmp and café\n", "／new", "\u200b/unknown", "a\0b"]
)
def test_accept_preserves_original_text(text: str) -> None:
    assert validate_prompt(text, len(text.encode())) is text
    assert classify_gateway_text(text, len(text.encode())) is text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\v\u3000",
        "\u00a0/skill:sample",
        "//text",
        " /new",
        "/new\n",
        "/NEW",
        "/new other",
        "/new@elsewhere",
        "/new@ßbot",
        "\ud800",
    ],
)
def test_rejects_invalid_conversation_text(text: str) -> None:
    with pytest.raises(InputError):
        validate_prompt(text, 100)
    with pytest.raises(InputError):
        classify_gateway_text(text, 100, bot_username="ThisBot")


@pytest.mark.parametrize("command", list(GatewayCommand))
def test_gateway_only_commands(command: GatewayCommand) -> None:
    assert classify_gateway_text(command.value, 64) is command
    assert (
        classify_gateway_text(f"{command}@tHISbOT", 64, bot_username="ThisBot")
        is command
    )
    with pytest.raises(InputError):
        validate_prompt(command.value, 64)
    with pytest.raises(InputError):
        classify_gateway_text(command.value, len(command) - 1)


def test_bytes_and_fixed_whitespace() -> None:
    with pytest.raises(InputError):
        validate_prompt("é", 1)
    assert validate_prompt("\x1c/new", 8) == "\x1c/new"
    with pytest.raises(InputError):
        validate_prompt("\u0085", 2)


@pytest.mark.parametrize("mode", list(Mode))
def test_modes_only_authorize_typed_methods(mode: Mode) -> None:
    policy = Policy(mode)
    assert all(
        policy.allows(method) for method in set(Method) - {Method.THINKING_LEVELS}
    )
    assert policy.allows("thinking_levels") is (mode is Mode.UNRESTRICTED)
    for name in (
        "get_state",
        "get_available_thinking_levels",
        "steer",
        "bash",
        "raw",
        "fork",
    ):
        assert not policy.allows(name)


@pytest.mark.parametrize(
    "mode,names",
    [
        (Mode.RESTRICTED, ("get_available_thinking_levels",)),
        (Mode.UNRESTRICTED, ("get_available_thinking_levels",)),
        (Mode.CUSTOM, ("get_available_thinking_levels",) * 2),
        (Mode.CUSTOM, ("get_state",)),
        (Mode.CUSTOM, ("fork",)),
        (Mode.CUSTOM, ("steer",)),
        (Mode.CUSTOM, ("bash",)),
        (Mode.CUSTOM, ("unknown",)),
    ],
)
def test_no_custom_policy_bypasses(mode: Mode, names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        Policy(mode, names)


def test_native_catalogue_matches_policy_matrix() -> None:
    policy = Policy(Mode.CUSTOM, ("get_available_thinking_levels",))
    assert policy.allows(Method.THINKING_LEVELS)
    text = (Path(__file__).resolve().parents[2] / "docs/rpc-policy.md").read_text(
        encoding="utf-8"
    )
    rows = re.findall(r"^\| `([a-z_]+)` · (.*)$", text, re.M)
    assert len(rows) == 34
    for name, row in rows:
        mode = row.split(" | ")[4]
        expected = {"Core": "core", "Opt-in": "optional"}.get(mode, mode.lower())
        assert classify_native(name) is NativeClass(expected)
    assert classify_native("raw") is NativeClass.UNKNOWN
