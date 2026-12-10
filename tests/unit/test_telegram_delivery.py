"""Ordered Telegram delivery and fallback after a definite formatting rejection."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from telegram import Message
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TimedOut

from pitgw import gateway
from pitgw.gateway import _deliver_answer

_MARKDOWN = "\n\n".join(f"**{letter * 2500}**" for letter in "abc")


@pytest.mark.asyncio
async def test_retries_only_the_rejected_chunk_in_plain_text() -> None:
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(
        side_effect=[
            None,
            BadRequest("Can't parse entities: invalid entity"),
            None,
            None,
        ]
    )

    await _deliver_answer(message, _MARKDOWN)

    calls = message.reply_text.await_args_list
    assert [call.args[0] for call in calls] == [
        "<b>" + "a" * 2500 + "</b>\n\n",
        "<b>" + "b" * 2500 + "</b>\n\n",
        "b" * 2500 + "\n\n",
        "<b>" + "c" * 2500 + "</b>",
    ]
    assert [call.kwargs["parse_mode"] for call in calls] == [
        ParseMode.HTML,
        ParseMode.HTML,
        None,
        ParseMode.HTML,
    ]
    assert all(call.kwargs["link_preview_options"].is_disabled for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimedOut(), BadRequest("Chat not found")])
async def test_partial_delivery_stops_on_other_errors(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(side_effect=[None, error])

    await _deliver_answer(message, _MARKDOWN)

    calls = message.reply_text.await_args_list
    assert [call.args[0] for call in calls] == [
        "<b>" + "a" * 2500 + "</b>\n\n",
        "<b>" + "b" * 2500 + "</b>\n\n",
    ]
    assert caplog.messages == ["Telegram reply delivery failed"]


@pytest.mark.asyncio
async def test_failed_plain_text_fallback_stops_delivery() -> None:
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(
        side_effect=[
            BadRequest("Can't parse entities: invalid entity"),
            TimedOut(),
        ]
    )

    await _deliver_answer(message, _MARKDOWN)

    calls = message.reply_text.await_args_list
    assert len(calls) == 2
    assert calls[-1].args[0] == "a" * 2500 + "\n\n"
    assert calls[-1].kwargs["parse_mode"] is None


@pytest.mark.asyncio
async def test_rate_limit_retries_only_the_rejected_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    sleep = AsyncMock()
    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(
        side_effect=[
            None,
            RetryAfter(timedelta(seconds=2)),
            None,
            None,
        ]
    )

    await _deliver_answer(message, _MARKDOWN)

    sleep.assert_awaited_once_with(2)
    assert [request.args[0][3] for request in message.reply_text.await_args_list] == [
        "a",
        "b",
        "b",
        "c",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("delays", "waits"),
    [
        ([1, 2, 3], [1, 2]),
        ([7, 4], [7]),
        ([11], []),
    ],
)
async def test_rate_limit_enforces_retry_and_wait_budgets(
    monkeypatch: pytest.MonkeyPatch, delays: list[int], waits: list[int]
) -> None:
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    sleep = AsyncMock()
    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(
        side_effect=[None, *(RetryAfter(timedelta(seconds=delay)) for delay in delays)]
    )

    await _deliver_answer(message, _MARKDOWN)

    assert sleep.await_args_list == [call(wait) for wait in waits]
    assert [request.args[0][3] for request in message.reply_text.await_args_list] == [
        "a",
        *["b"] * len(delays),
    ]


@pytest.mark.asyncio
async def test_rate_limit_on_plain_fallback_keeps_the_same_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    sleep = AsyncMock()
    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))
    message = MagicMock(spec=Message)
    message.reply_text = AsyncMock(
        side_effect=[
            BadRequest("Can't parse entities: invalid entity"),
            RetryAfter(timedelta(seconds=1)),
            None,
            None,
            None,
        ]
    )

    await _deliver_answer(message, _MARKDOWN)

    requests = message.reply_text.await_args_list
    assert requests[1] == requests[2]
    assert requests[2].kwargs["parse_mode"] is None
    sleep.assert_awaited_once_with(1)
