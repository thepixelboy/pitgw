"""Exercise typing through the gateway's admitted-operation lifecycle."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from telegram import Message
from telegram.constants import ChatAction
from telegram.error import RetryAfter, TimedOut

from pitgw import gateway
from pitgw.config.models import (
    GatewayConfig,
    GatewayLimits,
    Logging,
    RPCClient,
    Storage,
    Telegram,
)
from pitgw.gateway import Gateway
from pitgw.ipc.client import ConnectionFailure, UnixClient
from pitgw.policy import Method


@pytest.fixture
def service(tmp_path: Path) -> Gateway:
    return Gateway(
        GatewayConfig(
            Telegram(allowed_user_ids=(10,)),
            RPCClient(str(tmp_path / "rpc"), "synthetic"),
            Storage(str(tmp_path / "telegram.db")),
            GatewayLimits(),
            Logging(),
            os.getuid(),
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["succeeded", "failed", "cancelled", "lost", "stop"])
async def test_typing_ends_with_the_operation(
    service: Gateway, ending: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gateway, "_TYPING_INTERVAL", 0.01)
    message = MagicMock(spec=Message)
    refreshed = asyncio.Event()

    # Also exercise a failed first action followed by a normal refresh.
    async def send_typing(action: str) -> None:
        if message.reply_chat_action.await_count == 1:
            raise TimedOut()
        refreshed.set()
        await asyncio.Event().wait()

    message.reply_chat_action.side_effect = send_typing
    client = MagicMock(spec=UnixClient)
    service.client = client
    result: asyncio.Future[dict[str, object]] = (
        asyncio.get_running_loop().create_future()
    )

    async def next_event() -> dict[str, object]:
        return await result

    client.next_event.side_effect = next_event
    delivery = asyncio.create_task(
        service.deliver(client, message, "op", replaced=False)
    )
    service.deliveries.add(delivery)
    try:
        async with asyncio.timeout(2):
            await refreshed.wait()
            assert message.reply_chat_action.await_args_list == [
                call(ChatAction.TYPING),
                call(ChatAction.TYPING),
            ]
            assert service.typing is not None
            typing_task = service.typing[1]

            typing_stopped_at_reply = []

            def reply(*args: object, **kwargs: object) -> None:
                typing_stopped_at_reply.append(typing_task.done())

            message.reply_text.side_effect = reply
            if ending == "stop":
                await service.shutdown(None)
                assert delivery.cancelled()
                message.reply_text.assert_not_awaited()
            else:
                if ending == "lost":
                    result.set_exception(ConnectionFailure("synthetic disconnect"))
                else:
                    result.set_result(
                        {
                            "event": "operation_finished",
                            "operation_id": "op",
                            "data": {"outcome": ending, "text": "answer"},
                        }
                    )
                await delivery
                message.reply_text.assert_awaited_once()
                assert typing_stopped_at_reply == [True]
        assert typing_task.done()
        assert service.typing is None
        assert message.reply_chat_action.await_count == 2
    finally:
        await service.shutdown(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_cancel_stops_typing_only_when_accepted(
    service: Gateway, accepted: bool
) -> None:
    client = MagicMock(spec=UnixClient)
    service.client = client
    active = {"operation_id": "op", "session_generation": None}
    client.request.side_effect = [
        {"ok": True, "result": {"session_generation": None}},
        {"ok": True, "result": {"operation_id": "op"}},
        {"ok": True, "result": {"active": active}},
        {"ok": True, "result": {}}
        if accepted
        else {"ok": False, "error": {"code": "stale_operation"}},
    ]
    client.next_event.side_effect = asyncio.Event().wait
    user = SimpleNamespace(id=10, is_bot=False)
    message = MagicMock(spec=Message)
    message.chat = SimpleNamespace(id=10, type="private")
    message.text = "prompt"
    started = asyncio.Event()
    message.reply_chat_action.side_effect = lambda _: started.set()
    update = MagicMock(message=message, effective_user=user, update_id=1)
    context = MagicMock()
    context.bot.username = "test_bot"
    try:
        await service.update(update, context)
        async with asyncio.timeout(2):
            await started.wait()
        message.text = "/cancel"
        update.update_id = 2
        await service.update(update, context)
        assert service.typing is not None
        assert bool(service.typing[1].cancelling()) is accepted
        assert client.request.await_args == call(10, Method.CANCEL, active)
        assert len(service.deliveries) == 1
    finally:
        await service.shutdown(None)


@pytest.mark.asyncio
async def test_typing_flood_delay_survives_the_end_of_a_prompt(
    service: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    monotonic = MagicMock(side_effect=[10.0, 10.0, 12.0])
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(gateway, "time", SimpleNamespace(monotonic=monotonic))
    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))
    first = MagicMock(spec=Message)
    first.reply_chat_action.side_effect = RetryAfter(12)
    with pytest.raises(asyncio.CancelledError):
        await service.refresh_typing(first)
    first.reply_chat_action.assert_awaited_once_with(ChatAction.TYPING)

    second = MagicMock(spec=Message)
    with pytest.raises(asyncio.CancelledError):
        await service.refresh_typing(second)
    second.reply_chat_action.assert_not_awaited()
    assert sleep.await_args_list == [call(12), call(10)]
