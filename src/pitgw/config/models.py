"""Typed settings shared by configuration inspection and future services."""

from dataclasses import dataclass

from pitgw.policy import Policy


@dataclass(frozen=True)
class Telegram:
    token_file: str | None = None
    allowed_user_ids: tuple[int, ...] = ()
    poll_timeout_seconds: int = 30


@dataclass(frozen=True)
class RPCClient:
    socket_path: str
    expected_adapter_user: str
    connect_timeout_seconds: float = 5
    response_timeout_seconds: float = 10


@dataclass(frozen=True)
class Storage:
    database_path: str


@dataclass(frozen=True)
class Logging:
    level: str = "INFO"


@dataclass(frozen=True)
class GatewayLimits:
    rate_limit_messages: int = 10
    rate_limit_window_seconds: float = 60
    max_message_bytes: int = 16384


@dataclass(frozen=True)
class GatewayConfig:
    telegram: Telegram
    rpc: RPCClient
    storage: Storage
    limits: GatewayLimits
    logging: Logging
    adapter_uid: int


@dataclass(frozen=True)
class Server:
    socket_path: str
    socket_mode: str = "0660"
    socket_group: str | None = None
    allowed_peer_users: tuple[str, ...] = ()
    max_connections: int = 1
    max_inflight_requests: int = 32
    max_write_buffer_bytes: int = 262144
    handshake_timeout_seconds: float = 5


@dataclass(frozen=True)
class Pi:
    executable: str
    working_directory: str
    session_directory: str
    process_strategy: str = "per_operation"
    enable_tools: bool = False
    enable_extensions: bool = False
    args: tuple[str, ...] = ()
    inherit_environment: tuple[str, ...] = ()


@dataclass(frozen=True)
class RPCPolicy:
    mode: str = "restricted"
    additional_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class Prompt:
    profile: str = "conversation"


@dataclass(frozen=True)
class Security:
    rpc: Policy
    prompt: Prompt


@dataclass(frozen=True)
class AdapterLimits:
    max_active_processes: int = 1
    max_request_bytes: int = 65536
    max_event_bytes: int = 8388608
    max_operation_output_bytes: int = 16777216
    max_response_text_bytes: int = 32768
    max_ipc_frame_bytes: int = 65536
    startup_timeout_seconds: float = 30
    response_timeout_seconds: float = 10
    execution_timeout_seconds: float = 300
    cancel_timeout_seconds: float = 10
    shutdown_timeout_seconds: float = 10


@dataclass(frozen=True)
class AdapterConfig:
    server: Server
    pi: Pi
    security: Security
    storage: Storage
    limits: AdapterLimits
    logging: Logging
    peer_uids: tuple[int, ...]
    socket_gid: int | None
