"""Global single-operation adapter behind the authenticated transport."""

import asyncio
import fcntl
import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from pitgw import native
from pitgw.config.models import AdapterConfig
from pitgw.ipc.server import ConnectionContext, HandlerResult
from pitgw.protocol.schema import (
    Admission,
    Event,
    FinishedData,
    Origin,
    Request,
    StatusResult,
)
from pitgw.sessions.models import RegistryError, UnusableTranscript
from pitgw.sessions.registry import Session, Sessions

_LOG = logging.getLogger(__name__)


@dataclass
class Active:
    user: int
    origin: Origin
    cancel: asyncio.Event
    prompt: bool


class Adapter:
    def __init__(
        self, config: AdapterConfig, maintenance_fd: int | None = None
    ) -> None:
        self.config = config
        self.maintenance_fd = maintenance_fd
        self.sessions = Sessions(
            config.storage.database_path,
            config.pi.session_directory,
            config.pi.working_directory,
        )
        self.active: Active | None = None
        self.task: asyncio.Task[None] | None = None
        self.stopping = False
        self.fatal = asyncio.Event()

    def status(self, user: int, session: Session | None) -> StatusResult:
        result: StatusResult = {
            "state": "idle",
            "session_state": None,
            "session_generation": None,
            "recovery_reason": None,
            "active": None,
            "last": None,
        }
        active = self.active
        if session is not None:
            result["session_generation"] = session.generation
            result["session_state"] = "persisted" if session.filename else "provisional"
        if active is not None and active.user == user:
            result["state"] = "cancelling" if active.cancel.is_set() else "running"
            result["active"] = active.origin
        elif session is not None and session.interrupted:
            result["state"] = "failed"
            result["session_state"] = "recovery_required"
            result["recovery_reason"] = "transcript_unusable"
        return result

    async def handle(
        self,
        context: ConnectionContext,
        request: Request,
        emit: Callable[[Event], None],
    ) -> HandlerResult:
        user = request["user_id"]
        if request["method"] == "thinking_levels":
            return {"code": "forbidden"}
        if self.stopping or self.fatal.is_set():
            return {"code": "unavailable"}
        if request["method"] == "cancel":
            active = self.active
            params = request["params"]
            if (
                active is None
                or not active.prompt
                or active.user != user
                or params["operation_id"] != active.origin["operation_id"]
                or params["session_generation"] != active.origin["session_generation"]
            ):
                return {"code": "stale_operation"}
            active.cancel.set()
            return {**params, "state": "cancelling"}
        if request["method"] == "status":
            return self.status(user, self.sessions.get(user))
        if self.active is not None:
            return {"code": "busy"}
        session = self.sessions.get(user)
        expected = request["params"]["expected_generation"]
        if expected != (session.generation if session else None):
            return {"code": "stale_session"}
        if (
            request["method"] == "prompt"
            and session is not None
            and session.interrupted
        ):
            return {"code": "recovery_required"}
        admission: Admission = {
            "operation_id": str(uuid4()),
            "session_generation": expected,
            "state": "starting",
        }
        origin: Origin = {
            "operation_id": admission["operation_id"],
            "session_generation": expected,
            "origin_connection_id": context.connection_id,
            "origin_id": request["id"],
        }
        text = request["params"]["text"] if request["method"] == "prompt" else None
        operation = Active(user, origin, asyncio.Event(), text is not None)
        if self.maintenance_fd is not None:
            try:
                fcntl.flock(self.maintenance_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"code": "unavailable"}
            except OSError:
                self.fatal.set()
                return {"code": "unavailable"}
        self.active = operation
        self.task = asyncio.create_task(self.execute(operation, session, text, emit))
        return admission

    async def execute(
        self,
        active: Active,
        session: Session | None,
        text: str | None,
        emit: Callable[[Event], None],
    ) -> None:
        result = native.Run("failed", "preflight_rejected")
        stage: native.FailureStage = "session_prepare"
        try:
            if active.cancel.is_set():
                result = native.Run("cancelled", "cancel_requested")
            elif text is None:
                session = await asyncio.to_thread(self.sessions.replace, active.user)
                result = native.Run("succeeded", None)
            else:
                if session is None:
                    session = await asyncio.to_thread(
                        self.sessions.replace, active.user
                    )
                await asyncio.to_thread(self.sessions.verify, session)
                await asyncio.to_thread(self.sessions.begin, active.user, session)
                stage = "preflight"
                result = await native.run(
                    self.config, self.sessions, session, text, active.cancel
                )
                stage = "transcript"
                if result.locator is not None:
                    try:
                        await asyncio.to_thread(
                            self.sessions.finish, active.user, session, *result.locator
                        )
                    except UnusableTranscript:
                        if result.outcome != "cancelled":
                            raise
                        await asyncio.to_thread(
                            self.sessions.clear_intent, active.user, session
                        )
                elif result.outcome == "cancelled":
                    await asyncio.to_thread(
                        self.sessions.clear_intent, active.user, session
                    )
        except native.CleanupError:
            self.fatal.set()
            result = native.Run(
                "uncertain",
                "cleanup_unverified",
                stage="cleanup",
                detail="process_group_unverified",
            )
        except UnusableTranscript:
            detail: native.FailureDetail = "transcript_rejected"
            if session is not None:
                try:
                    await asyncio.to_thread(
                        self.sessions.mark_unusable, active.user, session
                    )
                except Exception:
                    self.fatal.set()
                    detail = "transcript_recovery_failed"
            result = native.Run(
                "uncertain",
                "session_inconsistent",
                stage=stage,
                detail=detail,
            )
        except RegistryError:
            result = native.Run(
                "uncertain",
                "session_inconsistent",
                stage=stage,
                detail="registry_error",
            )
        except OSError:
            result = native.Run(
                "failed", "startup_failed", stage=stage, detail="io_error"
            )
        except Exception:
            self.fatal.set()
            result = native.Run(stage=stage, detail="internal_error")
        finally:
            if result.stage is not None:
                _LOG.warning(
                    "adapter_operation_failed operation=%s stage=%s outcome=%s "
                    "reason=%s detail=%s",
                    "prompt" if active.prompt else "new_session",
                    result.stage,
                    result.outcome,
                    result.reason,
                    result.detail,
                )
            data: FinishedData = {
                "outcome": result.outcome,
                "reason": result.reason,
                "result_generation": session.generation if session else None,
            }
            if result.text is not None:
                data["text"] = result.text
            self.active = None
            if self.maintenance_fd is not None and not self.fatal.is_set():
                try:
                    fcntl.flock(self.maintenance_fd, fcntl.LOCK_UN)
                except OSError:
                    self.fatal.set()
            emit(
                {
                    "type": "event",
                    "v": 1,
                    "connection_id": active.origin["origin_connection_id"],
                    "user_id": active.user,
                    "request_id": active.origin["origin_id"],
                    "seq": 1,
                    "operation_id": active.origin["operation_id"],
                    "session_generation": active.origin["session_generation"],
                    "event": "operation_finished",
                    "data": data,
                }
            )

    async def close(self) -> None:
        self.stopping = True
        if self.active is not None and self.task is not None:
            self.active.cancel.set()
            async with asyncio.timeout(
                self.config.limits.cancel_timeout_seconds
                + 3 * self.config.limits.shutdown_timeout_seconds
            ):
                await asyncio.shield(self.task)
