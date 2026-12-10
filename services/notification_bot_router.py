import asyncio
import json
import logging
from typing import Awaitable, Callable

import aiohttp
import config

logger = logging.getLogger("NotificationBotRouter")


class NotificationBotRouter:
    """
    Notification Bot (@PrinceNotification_bot) uchun yagona getUpdates poller va dispatcher.
    Barcha callback_query va kiruvchi xabarlarni bitta getUpdates oqimi orqali tarqatadi
    (Telegram Bot API 409 Conflict xatosini butunlay oldini oladi).
    """

    def __init__(self):
        self._callback_handlers: list[tuple[str, Callable[[dict], Awaitable[None]]]] = []
        self._message_handlers: list[tuple[str, Callable[[dict], bool], Callable[[dict], Awaitable[None]]]] = []
        self._task: asyncio.Task | None = None
        self._started: bool = False

    def _allowed_ids(self) -> set[str]:
        ids = set()
        notif_chat = str(getattr(config, "NOTIFICATION_CHAT_ID", "") or "").strip()
        owner_id = str(getattr(config, "OWNER_ID", "") or "").strip()
        if notif_chat:
            ids.add(notif_chat)
        if owner_id and owner_id != "0":
            ids.add(owner_id)
        return ids

    def is_authorized_update(self, chat_id, from_id=None) -> bool:
        allowed = self._allowed_ids()
        if not allowed:
            return False
        if chat_id is not None and str(chat_id) in allowed:
            return True
        if from_id is not None and str(from_id) in allowed:
            return True
        return False

    def register_callback(self, prefix: str, handler: Callable[[dict], Awaitable[None]]):
        """Callback data prefiksi bo'yicha handler ro'yxatdan o'tkazish."""
        # Dublikat registratsiyaning oldini olish
        for existing_prefix, existing_fn in self._callback_handlers:
            if existing_prefix == prefix and existing_fn is handler:
                return
        self._callback_handlers.append((prefix, handler))
        logger.debug(f"NotificationBotRouter: callback registered '{prefix}'")

    def register_message_handler(
        self,
        matcher: Callable[[dict], bool],
        handler: Callable[[dict], Awaitable[None]],
        name: str = "",
    ):
        """Kiruvchi xabarlar (masalan Yandex Music URL) uchun handler ro'yxatdan o'tkazish."""
        for existing_name, _, existing_fn in self._message_handlers:
            if existing_fn is handler and existing_name == name:
                return
        self._message_handlers.append((name or handler.__name__, matcher, handler))
        logger.debug(f"NotificationBotRouter: message handler registered '{name or handler.__name__}'")

    async def dispatch_update(self, update: dict):
        """Bitta Telegram update obyektini mos handlerga yo'naltirish (testlar uchun ham ochiq)."""
        if "callback_query" in update:
            cq = update["callback_query"]
            cq_data = cq.get("data", "") or ""
            chat_id = cq.get("message", {}).get("chat", {}).get("id")
            from_id = cq.get("from", {}).get("id")

            if not self.is_authorized_update(chat_id, from_id):
                logger.warning(f"Ruxsatsiz callback_query bloklandi: chat={chat_id}, from={from_id}")
                return

            for prefix, handler in self._callback_handlers:
                if cq_data.startswith(prefix):
                    asyncio.create_task(self._run_safe(handler, cq, f"callback:{prefix}"))
                    return

        elif "message" in update:
            msg = update["message"]
            chat_id = msg.get("chat", {}).get("id")
            from_id = msg.get("from", {}).get("id")

            if not self.is_authorized_update(chat_id, from_id):
                logger.warning(f"Ruxsatsiz Notification Bot xabari bloklandi: chat={chat_id}, from={from_id}")
                return

            for name, matcher, handler in self._message_handlers:
                try:
                    matched = matcher(msg)
                except Exception as me:
                    logger.warning(f"Matcher xatosi ({name}): {me}")
                    continue
                if matched:
                    asyncio.create_task(self._run_safe(handler, msg, f"message:{name}"))
                    return

    async def _run_safe(self, handler: Callable[[dict], Awaitable[None]], payload: dict, label: str):
        try:
            await handler(payload)
        except Exception as e:
            logger.error(f"NotificationBotRouter handler xatosi [{label}]: {e}", exc_info=True)

    async def _poll_loop(self):
        token = getattr(config, "NOTIFICATION_BOT_TOKEN", "")
        if not token:
            logger.warning("NotificationBotRouter ishga tushmadi: NOTIFICATION_BOT_TOKEN yo'q.")
            return

        logger.info("NotificationBotRouter ishga tushirildi (message + callback_query).")
        offset = 0
        allowed_updates = json.dumps(["message", "callback_query"])
        timeout_cfg = aiohttp.ClientTimeout(total=40.0)

        async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
            while True:
                try:
                    url = f"https://api.telegram.org/bot{token}/getUpdates"
                    params = {
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": allowed_updates,
                    }
                    async with session.get(url, params=params) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            for update in data.get("result", []):
                                offset = max(offset, update["update_id"] + 1)
                                await self.dispatch_update(update)
                        elif resp.status == 429:
                            try:
                                err_data = await resp.json()
                                retry_after = int(err_data.get("parameters", {}).get("retry_after", 5))
                            except Exception:
                                retry_after = 5
                            wait_s = min(max(retry_after + 1, 2), 60)
                            logger.warning(f"NotificationBotRouter 429 rate limit: {wait_s}s kutilmoqda.")
                            await asyncio.sleep(wait_s)
                        elif resp.status == 409:
                            logger.error("NotificationBotRouter 409 Conflict! Boshqa getUpdates jarayoni mavjud.")
                            await asyncio.sleep(8)
                        else:
                            body = await resp.text()
                            logger.warning(f"NotificationBotRouter HTTP {resp.status}: {body[:200]}")
                            await asyncio.sleep(4)
                except asyncio.CancelledError:
                    logger.info("NotificationBotRouter to'xtatildi.")
                    break
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    logger.warning(f"NotificationBotRouter polling xatosi: {e}")
                    await asyncio.sleep(4)

    def start(self):
        """Idempotent ishga tushirish — faqat 1 ta polling task yaratiladi."""
        if self._started and self._task and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._poll_loop())
            self._started = True
        except RuntimeError:
            logger.warning("NotificationBotRouter: faol event loop topilmadi.")


notification_bot_router = NotificationBotRouter()
