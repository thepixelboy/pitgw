"""Metadata and proof contracts for the session registry."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from pitgw.protocol.schema import Outcome, OutcomeReason, RecoveryReason, SessionState

type OperationKind = Literal["prompt", "new_session"]
type Identity = tuple[str, str]
type Rejection = Literal[
    "busy", "stale_session", "stale_operation", "recovery_required"
]


class RegistryError(RuntimeError):
    """Sanitized failure of the local persistence boundary."""


class RegistryBusy(RegistryError):
    """Another database connection holds the write lock."""


class Rejected(RegistryError):
    """The operation cannot proceed under the current registry state."""

    def __init__(self, code: Rejection) -> None:
        super().__init__(code)
        self.code = code


class UnsafeStorage(RegistryError):
    """Adapter storage or the approved working directory cannot be verified."""


class UnusableTranscript(RegistryError):
    """An owned transcript cannot be used for exact restoration."""


@dataclass(frozen=True)
class OperationKey:
    user_id: int
    operation_id: str
    admission_generation: str | None


@dataclass(frozen=True)
class ChildIntent:
    """Unconsumed claim. Only a committed launch plan authorizes execution."""

    operation: OperationKey
    generation: str


@dataclass(frozen=True)
class ChildInstance:
    """One incarnation inside a preassigned, durably discoverable containment scope."""

    operation: OperationKey
    session_generation: str
    containment_id: str
    instance_id: str


@dataclass(frozen=True)
class Containment:
    """Durable operation binding. An absent leaf denotes an unarmed reservation."""

    child: ChildInstance
    anchor: str
    leaf: Identity | None
    cleaned: bool


@dataclass(frozen=True)
class NativeRequest:
    child: ChildInstance
    request_id: str
    phase: Literal["preflight", "dispatch", "replacement", "terminal"]


class SupervisorEvidence(Protocol):
    """Verify deployment evidence on behalf of this trusted in-process boundary."""

    def owns_adapter(self, receipt: object) -> bool: ...

    def child_started(self, child: ChildInstance, receipt: object) -> bool: ...

    def containment_clean(self, child: ChildInstance, receipt: object) -> bool: ...

    def session_unaffected(self, child: ChildInstance, receipt: object) -> bool: ...


@dataclass(frozen=True)
class NativeSession:
    """Trusted supervisor observation after checking the child and native RPC route."""

    pi_id: str
    file_path: str
    cwd: str


@dataclass(frozen=True)
class NativeObservation:
    request: NativeRequest
    session: NativeSession


@dataclass(frozen=True)
class LaunchPlan:
    directory: Path
    cwd: Path
    restore_path: Path | None
    fresh_replacement: bool
    child: ChildInstance
    cwd_identity: Identity


@dataclass(frozen=True)
class Association:
    session_id: str
    generation: str
    state: SessionState
    pi_id: str | None


@dataclass(frozen=True)
class Operation:
    key: OperationKey
    kind: OperationKind
    origin_connection_id: str
    origin_id: int
    child: ChildInstance | None
    dispatched: bool
    cancelled: bool
    recovering: bool
    cleanup_confirmed: bool


@dataclass(frozen=True)
class Terminal:
    key: OperationKey
    origin_connection_id: str
    origin_id: int
    outcome: Outcome
    reason: OutcomeReason | None
    result_generation: str | None


@dataclass(frozen=True)
class Status:
    association: Association | None
    active: Operation | None
    last: Terminal | None
    recovery_reason: RecoveryReason | None
