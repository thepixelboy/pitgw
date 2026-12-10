"""Synthetic supervisor receipts for persistence tests."""

from dataclasses import dataclass
from typing import Literal

from pitgw.sessions.models import ChildInstance, NativeObservation, NativeSession
from pitgw.sessions.registry import SessionRegistry


@dataclass(frozen=True)
class Receipt:
    kind: Literal["started", "cleaned", "unaffected"]
    child: ChildInstance


class SyntheticEvidence:
    def owns_adapter(self, receipt: object) -> bool:
        return receipt == "test-suite-exclusive-owner"

    def child_started(self, child: ChildInstance, receipt: object) -> bool:
        return receipt == Receipt("started", child)

    def containment_clean(self, child: ChildInstance, receipt: object) -> bool:
        return receipt == Receipt("cleaned", child)

    def session_unaffected(self, child: ChildInstance, receipt: object) -> bool:
        return receipt == Receipt("unaffected", child)


SUPERVISOR = SyntheticEvidence()
EXCLUSIVE = "test-suite-exclusive-owner"


def started(registry: SessionRegistry, child: ChildInstance) -> None:
    registry.confirm_started(child, Receipt("started", child))


def cleanup(registry: SessionRegistry, child: ChildInstance) -> None:
    registry.confirm_cleanup(child, Receipt("cleaned", child))


def preflight(
    registry: SessionRegistry,
    child: ChildInstance,
    native: NativeSession,
) -> None:
    request = registry.request_observation(child, "preflight")
    registry.record_preflight(NativeObservation(request, native))


def terminal(
    registry: SessionRegistry,
    child: ChildInstance,
    native: NativeSession,
) -> NativeObservation:
    return NativeObservation(registry.request_observation(child, "terminal"), native)
