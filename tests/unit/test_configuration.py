"""Configuration precedence, validation, local-only inspection and credentials."""

import json
import os
import pwd
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pitgw.cli import gateway_main, rpc_main
from pitgw.config import ConfigError
from pitgw.config.credentials import TokenSource, select_credential
from pitgw.config.loading import load_adapter, load_gateway
from pitgw.config.validation import (
    inherited_environment,
    resolve_peers,
    validate_pi_args,
)


def write_config(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture()
def gateway_toml(tmp_path: Path) -> str:
    return write_config(
        tmp_path / "gateway.toml",
        f"""
[telegram]
allowed_user_ids = [2, 3]
poll_timeout_seconds = 42
[rpc]
socket_path = {json.dumps(str(tmp_path.resolve() / "sock"))}
expected_adapter_user = {json.dumps(pwd.getpwuid(os.geteuid()).pw_name)}
[storage]
database_path = {json.dumps(str(tmp_path / "gw.sqlite3"))}
""",
    )


@pytest.fixture()
def adapter_toml(tmp_path: Path) -> str:
    return write_config(
        tmp_path / "rpc.toml",
        f"""
[server]
socket_path = {json.dumps(str(tmp_path / "sock"))}
[storage]
database_path = {json.dumps(str(tmp_path / "rpc.sqlite3"))}
[pi]
executable = {json.dumps(sys.executable)}
session_directory = {json.dumps(str(tmp_path))}
working_directory = {json.dumps(str(tmp_path))}
args = ["--system-prompt", "dummy-argument-that-must-be-hidden"]
inherit_environment = ["DUMMY_PROVIDER_SECRET"]
""",
    )


def test_gateway_precedence_and_independent_schema(gateway_toml: str) -> None:
    config = load_gateway(
        gateway_toml,
        {"telegram.allowed_user_ids": [7], "telegram.poll_timeout_seconds": 9},
    )
    assert config.telegram.allowed_user_ids == (7,)
    assert config.telegram.poll_timeout_seconds == 9
    assert config.rpc.connect_timeout_seconds == 5
    assert config.adapter_uid == os.geteuid()
    assert not Path(config.storage.database_path).exists()
    with pytest.raises(ConfigError, match="adapter contains an unknown setting"):
        load_adapter(gateway_toml)


@pytest.mark.parametrize(
    "extra,expected",
    [
        (["--allow-user", "8", "--allow-user", "9"], [8, 9]),
        (["--clear-allowed-users"], []),
        ([], [2, 3]),
    ],
)
def test_gateway_cli_list_semantics(
    gateway_toml: str,
    extra: list[str],
    expected: list[int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PITGW_TELEGRAM_TOKEN", "123:synthetic-token-not-for-output")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(
        "sys.argv", ["pitgw", "--config", gateway_toml, "--show-config", *extra]
    )
    gateway_main()
    output = capsys.readouterr()
    assert "synthetic-token" not in output.out + output.err
    settings = json.loads(output.out)
    assert settings["telegram"]["allowed_user_ids"] == expected
    assert settings["telegram"]["token_source"] == "environment"
    assert (
        settings["rpc"]["expected_adapter_user"] == pwd.getpwuid(os.geteuid()).pw_name
    )
    assert "adapter_uid" not in output.out + output.err


def test_invalid_cli_and_argv_values_are_redacted(
    gateway_toml: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for extras in (
        ["--allow-user", "7", "--clear-allowed-users"],
        ["--poll-timeout", "private-value"],
        ["--check-config=private-value"],
        ["--token-file=/private-value", "--bogus=private-value"],
    ):
        monkeypatch.setattr("sys.argv", ["pitgw", "--config", gateway_toml, *extras])
        with pytest.raises(SystemExit) as exc:
            gateway_main()
        assert exc.value.code == 2
        output = capsys.readouterr()
        assert "private-value" not in output.out + output.err


@pytest.mark.parametrize(
    "override",
    [
        {"telegram.allowed_user_ids": [True]},
        {"telegram.allowed_user_ids": [1, 1]},
        {"telegram.allowed_user_ids": [9007199254740992]},
        {"telegram.poll_timeout_seconds": 1.5},
        {"limits.max_message_bytes": 0},
        {"rpc.connect_timeout_seconds": float("inf")},
        {"rpc.response_timeout_seconds": True},
        {"storage.database_path": "\0secret"},
        {"logging.level": "trace"},
    ],
)
def test_gateway_rejects_bad_config(
    gateway_toml: str, override: dict[str, object]
) -> None:
    with pytest.raises(ConfigError):
        load_gateway(gateway_toml, override)


def test_toml_errors_dont_disclose_input(tmp_path: Path) -> None:
    for content in (
        '[telegram]\nprivate_key = "private-value"',
        'secret = "private-value',
    ):
        config = write_config(tmp_path / "bad.toml", content)
        with pytest.raises(ConfigError) as err:
            load_gateway(config)
        assert "private" not in str(err.value)


@pytest.mark.parametrize(
    "override,setting",
    [
        ({"pi.process_strategy": "persistent"}, "pi.process_strategy"),
        ({"security.prompt.profile": "native"}, "security.prompt.profile"),
        ({"security.rpc.mode": "unsafe"}, "security.rpc.mode"),
        (
            {
                "security.rpc.mode": "custom",
                "security.rpc.additional_commands": ["bash"],
            },
            "security.rpc.additional_commands",
        ),
        ({"limits.max_ipc_frame_bytes": 4095}, "limits.max_ipc_frame_bytes"),
        ({"limits.max_operation_output_bytes": 10}, "limits.max_event_bytes"),
        ({"server.max_write_buffer_bytes": 65536}, "server.max_write_buffer_bytes"),
        ({"server.socket_mode": "0777"}, "server.socket_mode"),
        ({"server.allowed_peer_users": ["123"]}, "server.allowed_peer_users"),
        ({"pi.executable": "pi"}, "pi.executable"),
    ],
)
def test_adapter_validates_constraints(
    adapter_toml: str, override: dict[str, object], setting: str
) -> None:
    with pytest.raises(ConfigError, match=setting):
        load_adapter(adapter_toml, override)


def test_removed_idle_timeout_and_config_scope(adapter_toml: str) -> None:
    with Path(adapter_toml).open("a", encoding="utf-8") as stream:
        stream.write("\n[limits]\nidle_timeout_seconds = 3\n")
    with pytest.raises(ConfigError, match="unknown setting"):
        load_adapter(adapter_toml)
    with pytest.raises(ConfigError, match="unknown setting"):
        load_gateway(adapter_toml)


def test_adapter_check_and_show_config_no_process(
    adapter_toml: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DUMMY_PROVIDER_SECRET", "hidden-in-environment")
    args = ["pitgw-rpc", "--config", adapter_toml, "--rpc-mode", "unrestricted"]
    monkeypatch.setattr("sys.argv", [*args, "--check-config"])
    rpc_main()
    captured = capsys.readouterr()
    assert not captured.out and "unrestricted" in captured.err
    monkeypatch.setattr("sys.argv", [*args, "--show-config"])
    rpc_main()
    shown = capsys.readouterr().out
    for secret in (
        "dummy-argument-that-must-be-hidden",
        "DUMMY_PROVIDER_SECRET",
        "hidden-in-environment",
    ):
        assert secret not in shown
    config = json.loads(shown)
    assert config["security"]["rpc"]["mode"] == "unrestricted"
    assert config["security"]["prompt"]["profile"] == "conversation"
    assert config["pi"]["args"] == ["<redacted>"] * 2


def test_adapter_cli_replaces_and_clears_lists(
    adapter_toml: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "pitgw-rpc",
            "--config",
            adapter_toml,
            "--pi-arg=--offline",
            "--clear-inherit-environment",
            "--clear-allowed-peer-users",
            "--clear-additional-commands",
            "--show-config",
        ],
    )
    rpc_main()
    output = json.loads(capsys.readouterr().out)
    assert output["pi"]["args"] == ["<redacted>"]
    assert output["pi"]["inherit_environment"] == []
    assert output["server"]["allowed_peer_users"] == []
    assert output["security"]["rpc"]["additional_commands"] == []


@pytest.mark.parametrize(
    "args",
    [
        ("--mode=rpc",),
        ("--session", "/a"),
        ("-c",),
        ("--", "x"),
        ("@notes",),
        ("--api-key", "fake-secret"),
        ("--extension",),
        ("--tools", "--offline"),
        ("--agent-dir", "./profile"),
        ("--offline", "--offline"),
        ("--approve", "--no-approve"),
        ("--no-tools", "--tools", "read"),
    ],
)
def test_reserved_or_conflicting_pi_args(args: tuple[str, ...]) -> None:
    with pytest.raises(ConfigError) as err:
        validate_pi_args(args)
    assert "fake-secret" not in str(err.value)


def test_pi_args_and_environment_allowlist() -> None:
    validate_pi_args(("--no-extensions", "--extension", "one", "--extension", "two"))
    assert inherited_environment(
        ("PATH", "MISSING"), {"PATH": "/bin", "OTHER": "x"}
    ) == {"PATH": "/bin"}
    for names in (
        ("PATH", "PATH"),
        ("PITGW_TELEGRAM_TOKEN",),
        ("PI_CODING_AGENT_SESSION_DIR",),
        ("not-valid",),
        ("KEY",),
        ("A=B",),
    ):
        with pytest.raises(ConfigError):
            inherited_environment(names, {})


def test_peer_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup(name: str) -> SimpleNamespace:
        if name == "missing":
            raise KeyError(name)
        return SimpleNamespace(pw_uid=42)

    monkeypatch.setattr(pwd, "getpwnam", lookup)
    assert resolve_peers(("gateway",)) == (42,)
    for names in (("gateway", "alias"), ("missing",), ("bad name",), ("",), ("1",)):
        with pytest.raises(ConfigError):
            resolve_peers(names)


def protected_token(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


def test_token_precedence_and_failure(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit"
    systemd = tmp_path / "telegram-token"
    fallback = "123:env-synthetic"
    environ = {"CREDENTIALS_DIRECTORY": str(tmp_path), "PITGW_TELEGRAM_TOKEN": fallback}
    assert select_credential(None, environ).source is TokenSource.ENVIRONMENT
    protected_token(systemd, "123:systemd-synthetic\r\n")
    assert select_credential(None, environ).value == "123:systemd-synthetic"
    protected_token(explicit, "123:explicit-synthetic\n")
    selected = select_credential(str(explicit), environ)
    assert (
        selected.source is TokenSource.FILE
        and selected.value == "123:explicit-synthetic"
    )
    assert selected.value not in repr(selected)
    explicit.chmod(0o644)
    with pytest.raises(ConfigError, match="private"):
        select_credential(str(explicit), environ)
    with pytest.raises(ConfigError, match="missing"):
        select_credential(str(tmp_path / "absent"), environ)
    protected_token(systemd, "")
    with pytest.raises(ConfigError, match="syntax"):
        select_credential(None, environ)
    with pytest.raises(ConfigError, match="requires"):
        select_credential(None, {})


def test_credential_symlink_directory_and_fifo_fail_closed(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    protected_token(actual, "synthetic")
    symlink = tmp_path / "link"
    symlink.symlink_to(actual)
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    for path in (symlink, tmp_path, fifo):
        with pytest.raises(ConfigError):
            select_credential(str(path), {})


def test_selected_credential_file_failure_does_not_fall_back(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="CREDENTIALS_DIRECTORY"):
        select_credential(
            None,
            {
                "CREDENTIALS_DIRECTORY": str(tmp_path / "nonexistent"),
                "PITGW_TELEGRAM_TOKEN": "synthetic",
            },
        )
    oversized = tmp_path / "oversized"
    protected_token(oversized, "x" * 4097)
    with pytest.raises(ConfigError, match="byte limit"):
        select_credential(str(oversized), {})
    oversized.write_bytes(b"\xff")
    with pytest.raises(ConfigError, match="cannot be read"):
        select_credential(str(oversized), {})


def test_cli_checks_wrapper_without_executing_it(
    adapter_toml: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "called"
    wrapper = tmp_path / "synthetic-wrapper"
    wrapper.write_text(f'#!/bin/sh\ntouch "{marker}"\n', encoding="utf-8")
    wrapper.chmod(0o700)
    monkeypatch.setattr(
        "sys.argv",
        [
            "pitgw-rpc",
            "--config",
            adapter_toml,
            "--pi-executable",
            str(wrapper),
            "--check-config",
        ],
    )
    rpc_main()
    assert not marker.exists()


def test_runtime_free_storage_prerequisites(adapter_toml: str, tmp_path: Path) -> None:
    link = tmp_path / "linked-db"
    link.symlink_to(tmp_path / "dummy")
    with pytest.raises(ConfigError, match="writable regular file"):
        load_adapter(adapter_toml, {"storage.database_path": str(link)})
    with pytest.raises(ConfigError, match="must be distinct"):
        load_adapter(adapter_toml, {"storage.database_path": str(tmp_path / "sock")})
    with pytest.raises(ConfigError, match="accessible directory"):
        load_adapter(adapter_toml, {"pi.session_directory": str(tmp_path / "missing")})


def test_effective_values_are_validated_after_precedence(gateway_toml: str) -> None:
    config = Path(gateway_toml)
    content = config.read_text(encoding="utf-8").replace(
        "poll_timeout_seconds = 42",
        'poll_timeout_seconds = "invalid"',
    )
    config.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="telegram.poll_timeout_seconds"):
        load_gateway(gateway_toml)
    assert (
        load_gateway(
            gateway_toml, {"telegram.poll_timeout_seconds": 9}
        ).telegram.poll_timeout_seconds
        == 9
    )
    with pytest.raises(ConfigError, match="unknown setting"):
        load_gateway(gateway_toml, {"telegram.poll_timeout_seconds": 9, "pi.args": []})


@pytest.mark.parametrize(
    "token",
    [
        "printable-arbitrary-secret",
        "bot:synthetic",
        ":synthetic",
        "12:",
        "１２:synthetic",
        "12:secret/fragment",
        "12:secret?query",
        "12:secret:extra",
        "12:secret with spaces",
        "12:secret\n",
        "12:secret\r",
        "12:secret.ending",
    ],
)
def test_token_syntax_rejects_and_redacts(token: str) -> None:
    with pytest.raises(ConfigError, match="syntax") as exc:
        select_credential(None, {"PITGW_TELEGRAM_TOKEN": token})
    assert token not in str(exc.value)


def test_token_syntax_has_no_undocumented_length_assumption() -> None:
    for token in ("1:A", "123456789012345:_synthetic-Token09"):
        assert select_credential(None, {"PITGW_TELEGRAM_TOKEN": token}).value == token


def test_invalid_higher_priority_token_does_not_fall_back(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit"
    systemd = tmp_path / "telegram-token"
    environment = {
        "CREDENTIALS_DIRECTORY": str(tmp_path),
        "PITGW_TELEGRAM_TOKEN": "123:synthetic-env",
    }
    protected_token(explicit, "wrong-explicit-secret")
    protected_token(systemd, "123:synthetic-systemd\n")
    with pytest.raises(ConfigError, match="syntax") as exc:
        select_credential(str(explicit), environment)
    assert "wrong-explicit-secret" not in str(exc.value)
    protected_token(systemd, "123:secret\r")
    with pytest.raises(ConfigError, match="syntax"):
        select_credential(None, environment)


@pytest.mark.parametrize("aliases", ["identical", "parent-traversal", "symlink-parent"])
def test_gateway_rejects_resolved_socket_database_collision(
    gateway_toml: str, tmp_path: Path, aliases: str
) -> None:
    socket = tmp_path / "sock"
    if aliases == "parent-traversal":
        child = tmp_path / "existing"
        child.mkdir()
        database = child / ".." / socket.name
    elif aliases == "symlink-parent":
        alternate = tmp_path / "alternate"
        alternate.symlink_to(tmp_path, target_is_directory=True)
        database = alternate / socket.name
    else:
        database = socket
    assert not socket.exists() and not database.exists()
    with pytest.raises(
        ConfigError, match=r"rpc\.socket_path and storage\.database_path"
    ):
        load_gateway(gateway_toml, {"storage.database_path": str(database)})
    assert not socket.exists()


def test_expected_adapter_user_is_required_and_cli_overrides_toml(
    gateway_toml: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = Path(gateway_toml).read_text()
    missing = "\n".join(
        line
        for line in config.splitlines()
        if not line.startswith("expected_adapter_user")
    )
    path = write_config(tmp_path / "missing.toml", missing)
    with pytest.raises(ConfigError, match=r"rpc\.expected_adapter_user is required"):
        load_gateway(path)
    unknown = "synthetic-unknown-adapter-name"
    invalid_toml = write_config(
        tmp_path / "invalid.toml",
        config.replace("[rpc]", f'[rpc]\nother = "{unknown}"'),
    )
    with pytest.raises(ConfigError, match="rpc contains an unknown setting"):
        load_gateway(invalid_toml)
    with pytest.raises(ConfigError, match="unresolved account") as exc:
        load_gateway(gateway_toml, {"rpc.expected_adapter_user": unknown})
    assert unknown not in str(exc.value)

    configured = config.replace(
        next(
            line
            for line in config.splitlines()
            if line.startswith("expected_adapter_user")
        ),
        f'expected_adapter_user = "{unknown}"',
    )
    path = write_config(tmp_path / "override.toml", configured)
    real = pwd.getpwuid(os.geteuid()).pw_name
    monkeypatch.setenv("PITGW_TELEGRAM_TOKEN", "123:synthetic-token-not-for-output")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(
        "sys.argv",
        [
            "pitgw",
            "--config",
            path,
            "--expected-adapter-user",
            real,
            "--show-config",
        ],
    )
    gateway_main()
    output = capsys.readouterr()
    assert json.loads(output.out)["rpc"]["expected_adapter_user"] == real
    assert unknown not in output.out + output.err
    assert "synthetic-token" not in output.out + output.err


@pytest.mark.parametrize("value", ["123", " spaced", True, "", "\0"])
def test_adapter_identity_forms_are_rejected(
    gateway_toml: str,
    value: object,
) -> None:
    with pytest.raises(ConfigError, match="rpc.expected_adapter_user"):
        load_gateway(gateway_toml, {"rpc.expected_adapter_user": value})


def test_gateway_inspection_rejects_unsafe_socket_ancestry(
    gateway_toml: str,
    tmp_path: Path,
) -> None:
    parent = tmp_path.resolve() / "writable"
    parent.mkdir()
    parent.chmod(0o770)
    with pytest.raises(
        ConfigError, match="rpc.socket_path requires protected ancestry"
    ):
        load_gateway(gateway_toml, {"rpc.socket_path": str(parent / "rpc")})


def test_pi_tools_extensions_and_global_operation_defaults(adapter_toml: str) -> None:
    config = load_adapter(adapter_toml)
    assert not config.pi.enable_tools and not config.pi.enable_extensions
    assert config.limits.max_active_processes == 1
    for overrides in (
        {"pi.enable_tools": 1},
        {"pi.args": ["--tools", "read"]},
        {"pi.args": ["--extension", "admin-extension"]},
        {"limits.max_active_processes": 2},
    ):
        with pytest.raises(ConfigError):
            load_adapter(adapter_toml, overrides)
    config = load_adapter(
        adapter_toml,
        {
            "pi.enable_tools": True,
            "pi.enable_extensions": True,
            "pi.args": ["--tools", "read", "--extension", "admin-extension"],
        },
    )
    assert config.pi.enable_tools and config.pi.enable_extensions
