"""The production handlers with a synthetic bot and a real local Pi fixture process."""

import asyncio
import os
import shlex
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram import Bot, Update
from telegram.ext import ContextTypes

from pitgw.adapter import Adapter
from pitgw.config.models import (
    AdapterConfig,
    GatewayConfig,
    GatewayLimits,
    RPCClient,
    Storage,
    Telegram,
)
from pitgw.gateway import Gateway
from pitgw.ipc.server import AdapterServer
from pitgw.policy import Method
from pitgw.protocol.schema import Admission, CancelParams, StatusResult
from tests.integration.test_ipc_transport import accepted, connect_client
from tests.integration.test_ipc_transport import config as config

_SIMULATOR = Path(__file__).parents[1] / "fixtures" / "pi_rpc_simulator.py"


@pytest.fixture
def workspace() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        yield Path(name).resolve()


def workload(root: Path, scenario: str) -> str:
    path = root / "synthetic-pi"
    command = shlex.join(
        (
            sys.executable,
            str(_SIMULATOR),
            "--scenario",
            scenario,
            "--ready-marker",
            str(root / "active-cancel-ready"),
        )
    )
    path.write_text(f'#!/bin/sh\numask 077\nexec {command} "$@"\n', encoding="utf-8")
    path.chmod(0o700)
    return str(path)


@pytest.mark.asyncio
async def test_gateway_prompt_delivery_restore_and_replacement(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "early-events"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    bot_db = workspace / "gateway.db"
    gateway = Gateway(
        GatewayConfig(
            Telegram(allowed_user_ids=(10, 11)),
            RPCClient(config.server.socket_path, "synthetic"),
            Storage(str(bot_db)),
            GatewayLimits(),
            config.logging,
            os.geteuid(),
        )
    )
    bot = MagicMock(spec=Bot)
    bot.send_message = AsyncMock()
    ctx = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx.bot.username = "test_bot"

    def update(number: int, user: int, text: str) -> Update:
        return Update.de_json(
            {
                "update_id": number,
                "message": {
                    "message_id": number,
                    "date": 1,
                    "chat": {"id": user, "type": "private"},
                    "from": {"id": user, "is_bot": False, "first_name": "Synthetic"},
                    "text": text,
                },
            },
            bot,
        )

    async def send(number: int, user: int, text: str) -> None:
        await gateway.update(update(number, user, text), ctx)
        async with asyncio.timeout(5):
            await asyncio.gather(*tuple(gateway.deliveries))

    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        gateway.client = await connect_client(config)
        try:
            await send(1, 999, "unauthorized")
            assert not bot.send_message.await_count
            await send(2, 10, "Synthetic prompt")
            assert bot.send_message.call_args.kwargs["text"] == "Synthetic answer."
            first = adapter.sessions.get(10)
            assert first is not None and first.filename is not None
            previous = transcripts / first.generation / first.filename
            assert len(previous.read_text().splitlines()) == 2
            await send(2, 10, "Duplicate")
            assert len(previous.read_text().splitlines()) == 2
            await send(3, 10, "Restore exact transcript")
            assert len(previous.read_text().splitlines()) == 3
            await send(4, 11, "Separate history")
            other = adapter.sessions.get(11)
            assert other is not None and other.generation != first.generation
            assert len(previous.read_text().splitlines()) == 3
            previous.write_text("invalid history")
            await send(5, 10, "/new@test_bot")
            assert "New conversation" in bot.send_message.call_args.kwargs["text"]
            assert previous.read_text() == "invalid history"
            for db in (bot_db, Path(config.storage.database_path)):
                assert b"Synthetic answer" not in db.read_bytes()
                assert b"Synthetic prompt" not in db.read_bytes()
        finally:
            await gateway.shutdown(None)
            await adapter.close()


@pytest.mark.asyncio
async def test_busy_and_cancellation_are_global_but_routed_by_owner(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "active-cancel"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                while not (workspace / "active-cancel-ready").exists():
                    await asyncio.sleep(0.01)
            busy = await client.request(
                11,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert not busy["ok"] and busy["error"]["code"] == "busy"
            params: CancelParams = {
                "operation_id": cast(Admission, response["result"])["operation_id"],
                "session_generation": None,
            }
            denied = await client.request(11, Method.CANCEL, params)
            assert not denied["ok"] and denied["error"]["code"] == "stale_operation"
            assert (await client.request(10, Method.CANCEL, params))["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "cancelled"
            assert not adapter.fatal.is_set()
        await adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["post-settlement", "malformed", "handled", "process-exit"]
)
async def test_uncertain_work_is_preserved_and_never_resubmitted(
    config: AdapterConfig, workspace: Path, scenario: str
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, scenario),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": None,
                },
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "uncertain"
            assert "text" not in event["data"]
    await adapter.close()

    restarted = Adapter(config)
    previous = restarted.sessions.get(10)
    assert previous is not None and previous.interrupted
    folder = transcripts / previous.generation
    evidence = {item.name: item.read_bytes() for item in folder.iterdir()}
    async with AdapterServer(config, restarted.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            status = await client.request(10, Method.STATUS, {})
            assert status["ok"]
            result = cast(StatusResult, status["result"])
            assert result["session_state"] == "recovery_required"
            retry = await client.request(
                10,
                Method.PROMPT,
                {
                    "text": "synthetic",
                    "expected_generation": previous.generation,
                },
            )
            assert not retry["ok"] and retry["error"]["code"] == "recovery_required"
            replacement = await client.request(
                10,
                Method.NEW_SESSION,
                {
                    "expected_generation": previous.generation,
                },
            )
            assert replacement["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "succeeded"
            assert event["data"]["result_generation"] != previous.generation
    await restarted.close()
    assert {item.name: item.read_bytes() for item in folder.iterdir()} == evidence


@pytest.mark.asyncio
async def test_stalled_subprocess_shutdown_escalates(
    config: AdapterConfig, workspace: Path
) -> None:
    transcripts = workspace / "transcripts"
    transcripts.mkdir(mode=0o700)
    config = replace(
        config,
        pi=replace(
            config.pi,
            executable=workload(workspace, "stalled-shutdown"),
            working_directory=str(workspace),
            session_directory=str(transcripts),
        ),
        limits=replace(config.limits, shutdown_timeout_seconds=0.15),
    )
    adapter = Adapter(config)
    async with AdapterServer(config, adapter.handle, peer_reader=accepted):
        async with await connect_client(config) as client:
            response = await client.request(
                10, Method.PROMPT, {"text": "synthetic", "expected_generation": None}
            )
            assert response["ok"]
            async with asyncio.timeout(5):
                event = await client.next_event()
            assert event["event"] == "operation_finished"
            assert event["data"]["outcome"] == "interrupted"
            assert event["data"]["reason"] == "deadline_exceeded"
            assert not adapter.fatal.is_set()
            session = adapter.sessions.get(10)
            assert session is not None and session.interrupted
    await adapter.close()
