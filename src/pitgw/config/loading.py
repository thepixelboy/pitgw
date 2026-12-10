"""Load independently scoped TOML settings and explicit CLI overrides."""

import math
import os
import tomllib
from collections.abc import Mapping
from dataclasses import MISSING, asdict, fields, is_dataclass
from pathlib import Path
from typing import get_args, get_origin

from pitgw.config import ConfigError
from pitgw.config.credentials import TokenSource
from pitgw.config.models import (
    AdapterConfig,
    AdapterLimits,
    GatewayConfig,
    GatewayLimits,
    Logging,
    Pi,
    Prompt,
    RPCClient,
    RPCPolicy,
    Security,
    Server,
    Storage,
    Telegram,
)
from pitgw.config.validation import (
    check_path,
    resolve_group,
    resolve_peer,
    resolve_peers,
    validate_environment,
    validate_pi_args,
    validate_socket_mode,
)
from pitgw.ipc.socket_path import check_gateway_socket_path
from pitgw.policy import Mode, Policy

MAX_USER_ID = 9007199254740991
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _mapping(value: object, section: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ConfigError(f"{section} must be a table")
    return value


def _check_keys(values: Mapping[str, object], keys: set[str], section: str) -> None:
    if values.keys() - keys:
        raise ConfigError(f"{section} contains an unknown setting")


def _read(path: str | None) -> dict[str, object]:
    if path is None:
        return {}
    try:
        with Path(path).open("rb") as source:
            return tomllib.load(source)
    except (OSError, ValueError):
        raise ConfigError("config file cannot be read as TOML") from None


def _convert(value: object, expected: object, key: str) -> object:
    if expected is str or expected == (str | None):
        if not isinstance(value, str) or not value or "\0" in value:
            raise ConfigError(f"{key} must be a nonempty string without NUL")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ConfigError(f"{key} must contain valid Unicode") from None
        return value
    if expected is bool:
        if type(value) is not bool:
            raise ConfigError(f"{key} must be a boolean")
        return value
    if expected is int:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ConfigError(f"{key} must be a positive integer")
        return value
    if expected is float:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ConfigError(f"{key} must be a positive finite number")
        try:
            valid = math.isfinite(value) and value > 0
        except OverflowError:
            valid = False
        if not valid:
            raise ConfigError(f"{key} must be a positive finite number")
        return value
    if get_origin(expected) is tuple:
        if not isinstance(value, list):
            raise ConfigError(f"{key} must be an array")
        return tuple(_convert(item, get_args(expected)[0], key) for item in value)
    raise AssertionError("unrecognized setting annotation")


def _section[T](
    model: type[T],
    source: Mapping[str, object],
    overrides: dict[str, object],
    key: str,
) -> T:
    if not is_dataclass(model):
        raise AssertionError("expected a configuration dataclass")
    table = source
    for segment in key.split("."):
        table = _mapping(table.get(segment, {}), key)
    descriptors = fields(model)
    _check_keys(table, {item.name for item in descriptors}, key)
    resolved: dict[str, object] = {}
    for item in descriptors:
        dotted = f"{key}.{item.name}"
        if dotted in overrides:
            resolved[item.name] = _convert(overrides.pop(dotted), item.type, dotted)
        elif item.name in table:
            resolved[item.name] = _convert(table[item.name], item.type, dotted)
        elif item.default is MISSING:
            raise ConfigError(f"{dotted} is required")
    return model(**resolved)


def _logging(doc: Mapping[str, object], overrides: dict[str, object]) -> Logging:
    settings = _section(Logging, doc, overrides, "logging")
    if settings.level not in _LOG_LEVELS:
        raise ConfigError(
            "logging.level must be DEBUG, INFO, WARNING, ERROR or CRITICAL"
        )
    return settings


def _check_path_collision(
    socket_path: str, database_path: str, socket_key: str
) -> None:
    if os.path.realpath(socket_path) == os.path.realpath(database_path):
        raise ConfigError(f"{socket_key} and storage.database_path must be distinct")


def load_gateway(
    path: str | None = None, overrides: Mapping[str, object] | None = None
) -> GatewayConfig:
    """Load gateway settings. Resolve its credential separately at inspection."""
    doc = _read(path)
    values = {} if overrides is None else dict(overrides)
    _check_keys(doc, {"telegram", "rpc", "storage", "limits", "logging"}, "gateway")
    telegram = _section(Telegram, doc, values, "telegram")
    if any(user_id > MAX_USER_ID for user_id in telegram.allowed_user_ids):
        raise ConfigError(
            "telegram.allowed_user_ids exceeds the IPC user identifier range"
        )
    if len(set(telegram.allowed_user_ids)) != len(telegram.allowed_user_ids):
        raise ConfigError("telegram.allowed_user_ids values must be unique")
    rpc = _section(RPCClient, doc, values, "rpc")
    storage = _section(Storage, doc, values, "storage")
    limits = _section(GatewayLimits, doc, values, "limits")
    log = _logging(doc, values)
    _check_keys(values, set(), "CLI overrides")
    _check_path_collision(rpc.socket_path, storage.database_path, "rpc.socket_path")
    adapter_uid = resolve_peer(rpc.expected_adapter_user, "rpc.expected_adapter_user")
    try:
        check_gateway_socket_path(rpc.socket_path, adapter_uid)
    except OSError:
        raise ConfigError(
            "rpc.socket_path requires protected ancestry and an adapter-owned socket"
        ) from None
    check_path(storage.database_path, "storage.database_path", "database")
    return GatewayConfig(telegram, rpc, storage, limits, log, adapter_uid)


def load_adapter(
    path: str | None = None, overrides: Mapping[str, object] | None = None
) -> AdapterConfig:
    """Load and validate adapter settings without invoking Pi or reading its secrets."""
    doc = _read(path)
    values = {} if overrides is None else dict(overrides)
    _check_keys(
        doc, {"server", "pi", "security", "storage", "limits", "logging"}, "adapter"
    )
    _check_keys(
        _mapping(doc.get("security", {}), "security"), {"rpc", "prompt"}, "security"
    )
    server = _section(Server, doc, values, "server")
    pi = _section(Pi, doc, values, "pi")
    policy_settings = _section(RPCPolicy, doc, values, "security.rpc")
    prompt = _section(Prompt, doc, values, "security.prompt")
    storage = _section(Storage, doc, values, "storage")
    limits = _section(AdapterLimits, doc, values, "limits")
    log = _logging(doc, values)
    _check_keys(values, set(), "CLI overrides")
    if pi.process_strategy != "per_operation":
        raise ConfigError("pi.process_strategy must be per_operation")
    if prompt.profile != "conversation":
        raise ConfigError("security.prompt.profile must be conversation")
    if policy_settings.mode not in tuple(Mode):
        raise ConfigError(
            "security.rpc.mode must be restricted, custom or unrestricted"
        )
    try:
        policy = Policy(Mode(policy_settings.mode), policy_settings.additional_commands)
    except ValueError as error:
        raise ConfigError(f"security.rpc.additional_commands: {error}") from None
    if limits.max_event_bytes > limits.max_operation_output_bytes:
        raise ConfigError(
            "limits.max_event_bytes must not exceed max_operation_output_bytes"
        )
    if limits.max_ipc_frame_bytes < 4096:
        raise ConfigError("limits.max_ipc_frame_bytes must be at least 4096")
    if server.max_write_buffer_bytes <= limits.max_ipc_frame_bytes:
        raise ConfigError(
            "server.max_write_buffer_bytes must fit one IPC frame plus LF"
        )
    validate_socket_mode(server.socket_mode)
    validate_pi_args(pi.args)
    if limits.max_active_processes != 1:
        raise ConfigError("limits.max_active_processes must be 1")
    if not pi.enable_tools and {"--tools", "--exclude-tools"}.intersection(pi.args):
        raise ConfigError("Pi tool options require pi.enable_tools")
    if not pi.enable_extensions and "--extension" in pi.args:
        raise ConfigError("Pi extension options require pi.enable_extensions")
    if {"--skill", "--prompt-template"}.intersection(pi.args):
        raise ConfigError("Pi skills and prompt templates are disabled")

    validate_environment(pi.inherit_environment)
    peer_uids = resolve_peers(server.allowed_peer_users)
    socket_gid = resolve_group(server.socket_group)
    _check_path_collision(
        server.socket_path, storage.database_path, "server.socket_path"
    )
    check_path(server.socket_path, "server.socket_path", "server socket")
    check_path(pi.executable, "pi.executable", "executable")
    check_path(pi.working_directory, "pi.working_directory", "workspace")
    check_path(pi.session_directory, "pi.session_directory", "sessions")
    check_path(storage.database_path, "storage.database_path", "database")
    return AdapterConfig(
        server,
        pi,
        Security(policy, prompt),
        storage,
        limits,
        log,
        peer_uids,
        socket_gid,
    )


def effective_config(
    config: GatewayConfig | AdapterConfig, *, token_source: TokenSource | None = None
) -> dict[str, object]:
    """Project settings for inspection while omitting sensitive source details."""
    if isinstance(config, GatewayConfig):
        telegram = config.telegram
        return {
            "telegram": {
                "token_source": token_source,
                "allowed_user_ids": telegram.allowed_user_ids,
                "poll_timeout_seconds": telegram.poll_timeout_seconds,
            },
            "rpc": asdict(config.rpc),
            "storage": asdict(config.storage),
            "limits": asdict(config.limits),
            "logging": asdict(config.logging),
        }
    return {
        "server": asdict(config.server),
        "pi": {
            "executable": config.pi.executable,
            "working_directory": config.pi.working_directory,
            "session_directory": config.pi.session_directory,
            "process_strategy": config.pi.process_strategy,
            "enable_tools": config.pi.enable_tools,
            "enable_extensions": config.pi.enable_extensions,
            "args": ["<redacted>"] * len(config.pi.args),
            "inherit_environment": ["<redacted>"] * len(config.pi.inherit_environment),
        },
        "security": asdict(config.security),
        "storage": asdict(config.storage),
        "limits": asdict(config.limits),
        "logging": asdict(config.logging),
    }
