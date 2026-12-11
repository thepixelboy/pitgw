"""Private Telegram polling and typed adapter requests."""

import asyncio
import logging
import time
from collections import defaultdict, deque
from datetime import timedelta
from typing import cast

from telegram import LinkPreviewOptions, Message, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from pitgw.config.credentials import Credential
from pitgw.config.models import GatewayConfig
from pitgw.conversation import GatewayCommand, InputError, classify_gateway_text
from pitgw.ipc.client import ClientCapacityError, ConnectionFailure, UnixClient
from pitgw.policy import Method
from pitgw.protocol.schema import Admission, StatusResult
from pitgw.sessions.database import Database
from pitgw.sessions.models import RegistryError
from pitgw.telegram_format import render_reply

_HELP = (
    "Send text to Pi. Use /status, /cancel or /new. "
    "/new starts a separate conversation and leaves the previous transcript on disk."
)
_UNCERTAIN = (
    "The connection was lost. Pi may have run the operation. "
    "Use /status before sending another prompt."
)
_RECOVERY = "This conversation needs recovery. Use /new to preserve it and start over."
_ERRORS = {
    "busy": "Pi is busy. Nothing was queued.",
    "stale_session": "The session changed. Check /status before submitting again.",
    "stale_operation": "That operation is no longer active.",
    "recovery_required": _RECOVERY,
}
_RETENTION = 7 * 86400
_LOG = logging.getLogger(__name__)
_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_RATE_RETRIES = 2
_RATE_WAIT_SECONDS = 10.0
_TYPING_INTERVAL = 4.0


class Gateway:
    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self.db = Database(config.storage.database_path, lambda: True)
        self.client: UnixClient | None = None
        self.deliveries: set[asyncio.Task[None]] = set()
        self.typing: tuple[str, asyncio.Task[None]] | None = None
        self.typing_retry_at = 0.0
        self.recent: dict[int, deque[float]] = defaultdict(deque)

    def fresh_update(self, update_id: int) -> bool:
        now = int(time.time())
        with self.db.transaction(write=True) as db:
            db.execute(
                "DELETE FROM telegram_updates WHERE seen < ?", (now - _RETENTION,)
            )
            return (
                db.execute(
                    "INSERT OR IGNORE INTO telegram_updates VALUES (?,?)",
                    (update_id, now),
                ).rowcount
                == 1
            )

    def over_limit(self, user: int) -> bool:
        now = time.monotonic()
        history = self.recent[user]
        while (
            history and history[0] <= now - self.config.limits.rate_limit_window_seconds
        ):
            history.popleft()
        if len(history) >= self.config.limits.rate_limit_messages:
            return True
        history.append(now)
        return False

    async def get_client(self) -> UnixClient:
        if self.client is None:
            self.client = await UnixClient.connect(
                self.config.rpc, expected_adapter_uid=self.config.adapter_uid
            )
        return self.client

    async def disconnect(self, client: UnixClient) -> None:
        if self.client is client:
            self.client = None
        await client.close()

    async def update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message, user = update.message, update.effective_user
        if (
            message is None
            or message.text is None
            or user is None
            or user.is_bot
            or message.chat.type != "private"
            or message.chat.id != user.id
            or user.id not in self.config.telegram.allowed_user_ids
        ):
            return
        try:
            content = classify_gateway_text(
                message.text,
                self.config.limits.max_message_bytes,
                bot_username=context.bot.username,
            )
        except InputError:
            await message.reply_text("Send ordinary text or use /help.")
            return
        if content in (GatewayCommand.HELP, GatewayCommand.START):
            await message.reply_text(_HELP)
            return
        client: UnixClient | None = None
        try:
            if not await asyncio.to_thread(self.fresh_update, update.update_id):
                return
            if not isinstance(content, GatewayCommand) or content is GatewayCommand.NEW:
                if self.over_limit(user.id):
                    await message.reply_text("Rate limit reached. Try again later.")
                    return
                if self.deliveries:
                    await message.reply_text(
                        "Pi or reply delivery is busy. Nothing was queued."
                    )
                    return
            client = await self.get_client()
            status_response = await client.request(user.id, Method.STATUS, {})
            if not status_response["ok"]:
                await message.reply_text("The adapter is unavailable.")
                return
            status = cast(StatusResult, status_response["result"])
            if content is GatewayCommand.STATUS:
                await message.reply_text(_status_text(status))
                return
            if content is GatewayCommand.CANCEL:
                active = status["active"]
                if active is None:
                    await message.reply_text("You have no active operation.")
                    return
                response = await client.request(
                    user.id,
                    Method.CANCEL,
                    {
                        "operation_id": active["operation_id"],
                        "session_generation": active["session_generation"],
                    },
                )
                if response["ok"]:
                    if (
                        self.typing is not None
                        and self.typing[0] == active["operation_id"]
                    ):
                        self.typing[1].cancel()
                    await message.reply_text(
                        "Cancellation requested. Wait for /status before retrying."
                    )
            elif content is GatewayCommand.NEW:
                response = await client.request(
                    user.id,
                    Method.NEW_SESSION,
                    {
                        "expected_generation": status["session_generation"],
                    },
                )
            else:
                response = await client.request(
                    user.id,
                    Method.PROMPT,
                    {
                        "expected_generation": status["session_generation"],
                        "text": content,
                    },
                )
            if not response["ok"]:
                await message.reply_text(
                    _ERRORS.get(
                        response["error"]["code"], "The adapter rejected the request."
                    )
                )
            elif content is not GatewayCommand.CANCEL:
                admission = cast(Admission, response["result"])
                task = asyncio.create_task(
                    self.deliver(
                        client,
                        message,
                        admission["operation_id"],
                        replaced=content is GatewayCommand.NEW,
                    )
                )
                self.deliveries.add(task)
                task.add_done_callback(self.deliveries.discard)
        except (OSError, ValueError, ClientCapacityError, RegistryError):
            if client is not None:
                await self.disconnect(client)
            await message.reply_text(_UNCERTAIN)

    async def deliver(
        self, client: UnixClient, message: Message, operation: str, *, replaced: bool
    ) -> None:
        typing = None
        if not replaced:
            typing = asyncio.create_task(self.refresh_typing(message))
            self.typing = (operation, typing)
        try:
            if typing is not None:
                # Start the first action even if completion is already buffered.
                await asyncio.sleep(0)
            while True:
                event = await client.next_event()
                if event["operation_id"] != operation:
                    raise ConnectionFailure("unexpected operation")
                if event["event"] == "operation_finished":
                    break
        except OSError:
            event = None
        finally:
            if typing is not None:
                self.typing = None
                if not typing.cancelling():
                    typing.cancel()
                await asyncio.gather(typing, return_exceptions=True)
        if event is None:
            await self.disconnect(client)
            text = _UNCERTAIN
        else:
            data = event["data"]
            if data["outcome"] == "succeeded" and not replaced:
                await _deliver_answer(message, data.get("text", ""))
                return
            if data["outcome"] == "succeeded":
                text = "New conversation started. Previous history was preserved."
            elif data["outcome"] == "cancelled":
                text = "Operation cancelled."
            else:
                text = (
                    "No response could be confirmed. Use /status before trying again."
                )
        try:
            await message.reply_text(text, link_preview_options=_NO_PREVIEW)
        except Exception:
            _LOG.warning("Telegram reply delivery failed")

    async def refresh_typing(self, message: Message) -> None:
        while True:
            delay = self.typing_retry_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            interval = _TYPING_INTERVAL
            try:
                await message.reply_chat_action(ChatAction.TYPING)
            except RetryAfter as error:
                interval = max(interval, _retry_seconds(error))
                self.typing_retry_at = time.monotonic() + interval
            except TelegramError:
                pass
            await asyncio.sleep(interval)

    async def shutdown(self, app: object) -> None:
        tasks = tuple(self.deliveries)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.client is not None:
            await self.disconnect(self.client)


def _retry_seconds(error: RetryAfter) -> float:
    delay = error.retry_after
    return delay.total_seconds() if isinstance(delay, timedelta) else delay


async def _send_photo(message: Message, url: str, caption: str) -> None:
    # PTB's send_photo shortcut also treats strings as possible local paths.
    # Telegram method names are case-insensitive. Use a spelling without a PTB alias.
    await message.get_bot().do_api_request(
        "sendphoto",
        api_kwargs={
            "chat_id": message.chat_id,
            "photo": url,
            "caption": caption or None,
            "parse_mode": ParseMode.HTML,
            "message_thread_id": message.message_thread_id
            if message.is_topic_message
            else None,
            "business_connection_id": message.business_connection_id,
            "direct_messages_topic_id": (
                message.direct_messages_topic.topic_id
                if message.direct_messages_topic
                else None
            ),
        },
    )


async def _deliver_answer(message: Message, text: str) -> None:
    retries, wait_remaining = _RATE_RETRIES, _RATE_WAIT_SECONDS
    try:
        for chunk in render_reply(text):
            body = chunk.html
            photo = chunk.photo
            mode: ParseMode | None = ParseMode.HTML
            while True:
                try:
                    if photo is not None:
                        await _send_photo(message, photo, chunk.caption)
                    else:
                        await message.reply_text(
                            body,
                            parse_mode=mode,
                            link_preview_options=_NO_PREVIEW,
                        )
                    break
                except BadRequest as error:
                    if photo is not None:
                        # The Bot API rejected the photo, so its slot can carry a link.
                        photo = None
                    elif mode is not None and error.message.casefold().startswith(
                        "can't parse entities:"
                    ):
                        # Telegram explicitly rejected this chunk, so retry it as text.
                        body, mode = chunk.text, None
                    else:
                        raise
                except RetryAfter as error:
                    seconds = _retry_seconds(error)
                    if not retries or not 0 <= seconds <= wait_remaining:
                        raise
                    retries -= 1
                    wait_remaining -= seconds
                    await asyncio.sleep(seconds)
    except Exception:
        _LOG.warning("Telegram reply delivery failed")


def _status_text(status: StatusResult) -> str:
    if status["session_state"] == "recovery_required":
        return _RECOVERY
    if status["active"] is not None:
        return (
            "Cancellation is in progress."
            if status["state"] == "cancelling"
            else "Pi is working on your request."
        )
    return "You have no active operation. Earlier replies cannot be recovered here."


def run_gateway(config: GatewayConfig, credential: Credential) -> None:
    logging.basicConfig(level=config.logging.level)
    for name in ("telegram", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)
    gateway = Gateway(config)

    async def error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        _LOG.warning("Telegram update or polling failed")

    app = (
        Application.builder()
        .token(credential.value)
        .update_queue(asyncio.Queue(maxsize=64))
        .post_stop(gateway.shutdown)
        .build()
    )
    app.add_handler(MessageHandler(filters.TEXT, gateway.update))
    app.add_error_handler(error)
    app.run_polling(
        allowed_updates=["message"],
        timeout=config.telegram.poll_timeout_seconds,
        bootstrap_retries=0,
    )
