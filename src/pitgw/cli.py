"""Independent console entry points and local configuration inspection."""

import asyncio
import json
import logging
import os
import signal
import stat
import sys
from argparse import SUPPRESS, ArgumentParser, Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn

from pitgw.adapter import Adapter
from pitgw.config import ConfigError
from pitgw.config.credentials import select_credential
from pitgw.config.loading import effective_config, load_adapter, load_gateway
from pitgw.config.models import AdapterConfig
from pitgw.ipc.peer import PeerError
from pitgw.ipc.server import AdapterServer, ShutdownError
from pitgw.ipc.socket_path import SocketPathError
from pitgw.policy import Mode
from pitgw.sessions.files import absolute_path, directory
from pitgw.sessions.models import RegistryError
from pitgw.sessions.registry import exclusive_registry

_COMMON = {
    "--database": ("storage.database_path", str),
    "--log-level": ("logging.level", str),
}
_GATEWAY = {
    "--socket": ("rpc.socket_path", str),
    "--expected-adapter-user": ("rpc.expected_adapter_user", str),
    "--token-file": ("telegram.token_file", str),
    "--poll-timeout": ("telegram.poll_timeout_seconds", int),
    "--connect-timeout": ("rpc.connect_timeout_seconds", float),
    "--response-timeout": ("rpc.response_timeout_seconds", float),
    "--rate-limit-messages": ("limits.rate_limit_messages", int),
    "--rate-limit-window": ("limits.rate_limit_window_seconds", float),
    "--max-message-bytes": ("limits.max_message_bytes", int),
}
_ADAPTER = {
    "--socket": ("server.socket_path", str),
    "--socket-mode": ("server.socket_mode", str),
    "--socket-group": ("server.socket_group", str),
    "--max-connections": ("server.max_connections", int),
    "--max-inflight-requests": ("server.max_inflight_requests", int),
    "--max-write-buffer-bytes": ("server.max_write_buffer_bytes", int),
    "--handshake-timeout": ("server.handshake_timeout_seconds", float),
    "--pi-executable": ("pi.executable", str),
    "--process-strategy": ("pi.process_strategy", str),
    "--working-directory": ("pi.working_directory", str),
    "--session-directory": ("pi.session_directory", str),
    "--rpc-mode": ("security.rpc.mode", str),
    "--prompt-profile": ("security.prompt.profile", str),
    "--max-active-processes": ("limits.max_active_processes", int),
    "--max-request-bytes": ("limits.max_request_bytes", int),
    "--max-event-bytes": ("limits.max_event_bytes", int),
    "--max-operation-output-bytes": ("limits.max_operation_output_bytes", int),
    "--max-response-text-bytes": ("limits.max_response_text_bytes", int),
    "--max-ipc-frame-bytes": ("limits.max_ipc_frame_bytes", int),
    "--startup-timeout": ("limits.startup_timeout_seconds", float),
    "--response-timeout": ("limits.response_timeout_seconds", float),
    "--execution-timeout": ("limits.execution_timeout_seconds", float),
    "--cancel-timeout": ("limits.cancel_timeout_seconds", float),
    "--shutdown-timeout": ("limits.shutdown_timeout_seconds", float),
}
_GATEWAY_LISTS = (
    ("--allow-user", "--clear-allowed-users", "telegram.allowed_user_ids", int),
)
_ADAPTER_LISTS = (
    (
        "--allow-peer-user",
        "--clear-allowed-peer-users",
        "server.allowed_peer_users",
        str,
    ),
    ("--pi-arg", "--clear-pi-args", "pi.args", str),
    ("--inherit-env", "--clear-inherit-environment", "pi.inherit_environment", str),
    (
        "--allow-rpc-command",
        "--clear-additional-commands",
        "security.rpc.additional_commands",
        str,
    ),
)


def _number(kind: type[int] | type[float], value: str, setting: str) -> int | float:
    try:
        return kind(value)
    except (ValueError, OverflowError):
        raise ConfigError(f"{setting} requires a numeric value") from None


def _parse(
    parser: ArgumentParser, *, adapter: bool
) -> tuple[Namespace, dict[str, object]]:
    options = _COMMON | (_ADAPTER if adapter else _GATEWAY)
    lists = _ADAPTER_LISTS if adapter else _GATEWAY_LISTS
    for flag, (setting, _) in options.items():
        parser.add_argument(flag, dest=setting, default=SUPPRESS, metavar="VALUE")
    if adapter:
        for option in ("tools", "extensions"):
            group = parser.add_mutually_exclusive_group()
            group.add_argument(
                f"--enable-{option}",
                dest=f"pi.enable_{option}",
                action="store_true",
                default=SUPPRESS,
            )
            group.add_argument(
                f"--disable-{option}",
                dest=f"pi.enable_{option}",
                action="store_false",
                default=SUPPRESS,
            )
    for append, clear, setting, _ in lists:
        group = parser.add_mutually_exclusive_group()
        group.add_argument(append, dest=setting, action="append", default=SUPPRESS)
        group.add_argument(
            clear, dest=setting, action="store_const", const=[], default=SUPPRESS
        )
    parsed = parser.parse_args()
    raw = vars(parsed)
    values: dict[str, object] = {}
    for setting, kind in options.values():
        if setting in raw:
            values[setting] = (
                raw[setting] if kind is str else _number(kind, raw[setting], setting)
            )
    for _, _, setting, kind in lists:
        if setting in raw:
            values[setting] = (
                [_number(int, item, setting) for item in raw[setting]]
                if kind is int
                else raw[setting]
            )
    for setting in ("pi.enable_tools", "pi.enable_extensions"):
        if setting in raw:
            values[setting] = raw[setting]
    return parsed, values


def _run_cli(program: str, description: str, *, adapter: bool) -> None:
    parser = _SafeParser(prog=program, description=description, allow_abbrev=False)
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {version('pitgw')}"
    )
    parser.add_argument("--config", metavar="PATH")
    inspection = parser.add_mutually_exclusive_group()
    inspection.add_argument("--check-config", action="store_true")
    inspection.add_argument("--show-config", action="store_true")
    try:
        args, overrides = _parse(parser, adapter=adapter)
        if len(sys.argv) == 1:
            parser.print_help()
            return
        if adapter:
            config = load_adapter(args.config, overrides)
            if config.security.rpc.mode is Mode.UNRESTRICTED:
                print("warning: unrestricted RPC policy selected", file=sys.stderr)
            if not args.check_config and not args.show_config:
                _require_systemd(config.peer_uids)
                logging.basicConfig()
                logging.getLogger("pitgw").setLevel(config.logging.level)
                asyncio.run(_serve_adapter(config))
                return
            effective = effective_config(config)
        else:
            gateway = load_gateway(args.config, overrides)
            credential = select_credential(gateway.telegram.token_file, os.environ)
            if not args.check_config and not args.show_config:
                _require_systemd((gateway.adapter_uid,))
                from pitgw.gateway import run_gateway

                try:
                    run_gateway(gateway, credential)
                except RegistryError:
                    raise
                except Exception:
                    parser.exit(
                        2, f"{program}: Telegram polling could not run safely\n"
                    )
                return
            effective = effective_config(gateway, token_source=credential.source)
    except PeerError:
        parser.exit(2, f"{program}: Linux SO_PEERCRED is required\n")
    except RegistryError as error:
        parser.exit(2, f"{program}: {error}\n")
    except SocketPathError as error:
        parser.exit(2, f"{program}: {error}\n")
    except ShutdownError:
        parser.exit(2)
    except OSError:
        parser.exit(
            2, f"{program}: Unix socket listener could not start or shut down safely\n"
        )
    except ConfigError as error:
        parser.exit(2, f"{program}: configuration error: {error}\n")
    if args.show_config:
        print(json.dumps(effective, ensure_ascii=True, indent=2, allow_nan=False))


def _require_systemd(peer_uids: tuple[int, ...]) -> None:
    if sys.platform != "linux" or not os.environ.get("INVOCATION_ID"):
        raise ConfigError("service execution requires Linux under systemd")
    uid = os.geteuid()
    if uid == 0 or 0 in peer_uids or uid in peer_uids:
        raise ConfigError("services require separate unprivileged Unix users")


def _verify_adapter_unit(membership: Path, hierarchy: Path) -> None:
    """Check that the current process is alone in its nondelegated systemd unit."""
    try:
        entries = membership.read_text(encoding="utf-8").splitlines()
        if len(entries) != 1 or not entries[0].startswith("0::/"):
            raise ConfigError("adapter requires a visible unified systemd cgroup")
        unit = Path(entries[0][3:])
        if ".." in unit.parts or not unit.name.endswith(".service"):
            raise ConfigError("adapter requires a dedicated systemd service cgroup")
        group = hierarchy.joinpath(*unit.parts[1:])
        counts = (group / "cgroup.stat").read_text(encoding="ascii").splitlines()
        descendants = [
            line.split()[1:]
            for line in counts
            if line.split()[:1] == ["nr_descendants"]
        ]
        with (group / "cgroup.procs").open("rb") as members:
            # One PID and its trailing LF easily fit in this read.
            alone = members.read(64) == f"{os.getpid()}\n".encode("ascii")
    except (OSError, UnicodeError):
        raise ConfigError("adapter cannot verify systemd cgroup membership") from None
    if descendants != [["0"]] or not alone:
        raise ConfigError(
            "adapter cannot start: systemd unit has other processes or subgroups"
        )


@contextmanager
def _maintenance_lock(raw: str | None) -> Iterator[int | None]:
    if raw is None:
        yield None
        return
    path = absolute_path(raw)
    with directory(path.parent) as parent:
        if os.fstat(parent).st_uid != 0:
            raise ConfigError("maintenance lock directory must be owned by root")
        try:
            fd = os.open(
                path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent
            )
        except OSError:
            raise ConfigError("maintenance lock cannot be opened") from None
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o640
            ):
                raise ConfigError(
                    "maintenance lock must be a protected root-owned file"
                )
            yield fd
        finally:
            os.close(fd)


async def _serve_adapter(config: AdapterConfig) -> None:
    _verify_adapter_unit(Path("/proc/self/cgroup"), Path("/sys/fs/cgroup"))
    loop = asyncio.get_running_loop()
    owner = asyncio.current_task()
    if owner is None:
        raise RuntimeError("expected an asyncio task")
    stopping = False

    def request_shutdown() -> None:
        nonlocal stopping
        if not stopping:
            stopping = True
            owner.cancel()

    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, request_shutdown)
    try:
        with (
            exclusive_registry(config.storage.database_path),
            _maintenance_lock(os.environ.get("PITGW_MAINTENANCE_LOCK")) as maintenance,
        ):
            adapter = Adapter(config, maintenance)
            try:
                async with AdapterServer(config, adapter.handle) as server:
                    listener = asyncio.create_task(server.serve())
                    fatal = asyncio.create_task(adapter.fatal.wait())
                    try:
                        await asyncio.wait(
                            (listener, fatal), return_when=asyncio.FIRST_COMPLETED
                        )
                        if fatal.done():
                            raise ShutdownError(
                                "Pi cleanup requires a systemd service restart"
                            )
                        await listener
                    finally:
                        listener.cancel()
                        fatal.cancel()
                        await asyncio.gather(listener, fatal, return_exceptions=True)
            finally:
                await adapter.close()
    except asyncio.CancelledError:
        pass
    except ShutdownError as error:
        print(f"pitgw-rpc: {error}", file=sys.stderr, flush=True)
        raise
    finally:
        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(signum)


class _SafeParser(ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse can embed a supplied value in errors about malformed switches.
        super().error("invalid command-line options (see --help)")


def gateway_main() -> None:
    """Run the Telegram gateway."""
    _run_cli("pitgw", "PiTGW Telegram gateway.", adapter=False)


def rpc_main() -> None:
    """Run the RPC adapter."""
    _run_cli("pitgw-rpc", "PiTGW RPC adapter.", adapter=True)
