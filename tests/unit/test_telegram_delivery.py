"""Ordered Telegram delivery and fallback after a definite formatting rejection."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from telegram import Bot, Message
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter, TimedOut
from telegram.request import BaseRequest

from pitgw import gateway
from pitgw.gateway import _deliver_answer

_MARKDOWN = "\n\n".join(f"**{letter * 2500}**" for letter in "abc")
_IMAGE_URL = "https://example.org/view.jpg?a=1&b=2"
_IMAGE = f"![View & details]({_IMAGE_URL})"
_TELEGRAM_MESSAGE = {"message_id": 1, "date": 1, "chat": {"id": 10, "type": "private"}}


@pytest.fixture
def telegram_reply() -> tuple[Message, AsyncMock]:
    post = AsyncMock(return_value=_TELEGRAM_MESSAGE)
    request = MagicMock(spec=BaseRequest, post=post)
    bot = Bot("123:synthetic", request=request)
    return Message.de_json(dict(_TELEGRAM_MESSAGE), bot), post


@pytest.mark.asyncio
async def test_mixed_reply_sends_native_photo_in_order_without_file_parsing(
    telegram_reply: tuple[Message, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    from telegram._utils import files

    local_file = MagicMock(side_effect=AssertionError("Unexpected local file check"))
    monkeypatch.setattr(files, "is_local_file", local_file)
    message, post = telegram_reply
    await _deliver_answer(
        message, f"**before**\n\n{_IMAGE}\n\n[after](https://example.org)"
    )

    requests = [item.kwargs for item in post.await_args_list]
    assert [item["url"].rsplit("/", 1)[-1] for item in requests] == [
        "sendMessage",
        "sendphoto",
        "sendMessage",
    ]
    before, photo, after = [item["request_data"] for item in requests]
    assert before.parameters["text"].strip() == "<b>before</b>"
    assert after.parameters["text"].strip() == '<a href="https://example.org">after</a>'
    assert photo.parameters == {
        "chat_id": 10,
        "photo": _IMAGE_URL,
        "caption": "View &amp; details",
        "parse_mode": ParseMode.HTML,
    }
    assert not photo.contains_files
    local_file.assert_not_called()
    assert before.parameters["link_preview_options"] == {"is_disabled": True}
    assert after.parameters["link_preview_options"] == {"is_disabled": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("reject_markup", [False, True])
async def test_photo_rejection_falls_back_to_one_link_message(
    telegram_reply: tuple[Message, AsyncMock], reject_markup: bool
) -> None:
    message, post = telegram_reply
    post.side_effect = [
        BadRequest("Wrong type of the web page content"),
        *(
            [BadRequest("Can't parse entities: invalid entity")]
            if reject_markup
            else []
        ),
        _TELEGRAM_MESSAGE,
        _TELEGRAM_MESSAGE,
    ]

    await _deliver_answer(message, f"{_IMAGE}\n\nAfter")

    requests = [item.kwargs for item in post.await_args_list]
    assert [item["url"].rsplit("/", 1)[-1] for item in requests] == [
        "sendphoto",
        *(["sendMessage"] if reject_markup else []),
        "sendMessage",
        "sendMessage",
    ]
    fallback = requests[-2]["request_data"].parameters
    if reject_markup:
        assert fallback["text"] == f"View & details\n{_IMAGE_URL}"
        assert "parse_mode" not in fallback
    else:
        assert 'href="https://example.org/view.jpg?a=1&amp;b=2"' in fallback["text"]
    assert fallback["link_preview_options"] == {"is_disabled": True}
    assert requests[-1]["request_data"].parameters["text"].strip() == "After"


@pytest.mark.asyncio
async def test_ambiguous_photo_failure_stops_reply_without_retry_or_fallback(
    telegram_reply: tuple[Message, AsyncMock], caplog: pytest.LogCaptureFixture
) -> None:
    message, post = telegram_reply
    post.side_effect = [_TELEGRAM_MESSAGE, TimedOut(_IMAGE_URL)]

    await _deliver_answer(message, f"Before\n\n{_IMAGE}\n\nAfter")

    assert [item.kwargs["url"].rsplit("/", 1)[-1] for item in post.await_args_list] == [
        "sendMessage",
        "sendphoto",
    ]
    assert caplog.messages == ["Telegram reply delivery failed"]


@pytest.mark.asyncio
async def test_photo_and_text_share_flood_control_budget(
    telegram_reply: tuple[Message, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    sleep = AsyncMock()
    monkeypatch.setattr(gateway, "asyncio", SimpleNamespace(sleep=sleep))
    message, post = telegram_reply
    post.side_effect = [
        RetryAfter(2),
        _TELEGRAM_MESSAGE,
        RetryAfter(3),
        _TELEGRAM_MESSAGE,
        RetryAfter(4),
    ]

    await _deliver_answer(message, f"{_IMAGE}\n\nMiddle\n\n{_IMAGE}\n\nAfter")

    requests = [item.kwargs for item in post.await_args_list]
    assert [item["url"].rsplit("/", 1)[-1] for item in requests] == [
        "sendphoto",
        "sendphoto",
        "sendMessage",
        "sendMessage",
        "sendphoto",
    ]
    assert (
        requests[0]["request_data"].parameters == requests[1]["request_data"].parameters
    )
    assert sleep.await_args_list == [call(2), call(3)]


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
