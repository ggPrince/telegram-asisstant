import os
import json
import time
import logging
import asyncio
from enum import Enum
import aiohttp
import config

logger = logging.getLogger("NotificationService")

BOT_API_MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB Telegram Bot API limiti


class Priority(Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class UniversalNotificationService:
    def __init__(self):
        self.bot_token = getattr(config, 'NOTIFICATION_BOT_TOKEN', '')
        self.chat_id = getattr(config, 'NOTIFICATION_CHAT_ID', '')
        self._recent_events = {}  # {event_key: timestamp} - dublikatlarni oldini olish
        self._dedup_ttl = 300     # 5 daqiqa ichida bir xil kalitli xabar qayta yuborilmaydi
        self._session = None

    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=10.0)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def _is_duplicate(self, event_key: str) -> bool:
        if not event_key:
            return False
        now = time.time()
        # Eski keshlarni tozalash
        self._recent_events = {k: v for k, v in self._recent_events.items() if now - v < self._dedup_ttl}
        if event_key in self._recent_events:
            return True
        self._recent_events[event_key] = now
        return False

    async def send(
        self,
        text: str,
        priority: Priority = Priority.NORMAL,
        parse_mode: str = "Markdown",
        event_key: str = None
    ) -> bool:
        """Barcha modullar uchun umumiy xabar yuborish metodi."""
        if not self.is_configured():
            logger.debug("Notification yuborilmadi: NOTIFICATION_BOT_TOKEN yoki NOTIFICATION_CHAT_ID yo'q.")
            return False

        if event_key and self._is_duplicate(event_key):
            logger.debug(f"Dublikat notification bloklandi: {event_key}")
            return False

        disable_notification = (priority == Priority.LOW)

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_notification": disable_notification
        }

        try:
            session = await self._get_session()
            for attempt in range(2):
                async with session.post(url, json=payload) as resp:
                    if resp.status == 200:
                        logger.info(f"Notification yuborildi [Priority: {priority.value}]")
                        return True
                    elif resp.status == 429 and attempt == 0:
                        try:
                            err_json = await resp.json()
                            retry_after = int(err_json.get("parameters", {}).get("retry_after", 3))
                        except Exception:
                            retry_after = 3
                        await asyncio.sleep(min(max(retry_after + 0.5, 1.0), 15.0))
                        continue
                    elif resp.status == 400 and payload.get("parse_mode"):
                        # Format buzilgan bo'lsa, parse_mode siz oddiy matn qilib qayta yuborish
                        payload.pop("parse_mode", None)
                        async with session.post(url, json=payload) as fallback_resp:
                            if fallback_resp.status == 200:
                                logger.info(f"Notification oddiy matn (fallback) sifatida yuborildi [Priority: {priority.value}]")
                                return True
                            err_body = await fallback_resp.text()
                            logger.warning(f"Telegram Bot API fallback xatosi ({fallback_resp.status}): {err_body}")
                            return False
                    else:
                        err_body = await resp.text()
                        logger.warning(f"Telegram Bot API xatosi ({resp.status}): {err_body}")
                        return False
            return False
        except asyncio.TimeoutError:
            logger.warning("Notification yuborishda timeout yuz berdi (10s).")
            return False
        except Exception as e:
            logger.error(f"Notification Service kutilmagan xatolik: {e}")
            return False

    async def send_message_to_chat(
        self,
        chat_id,
        text: str,
        parse_mode: str = "HTML",
        reply_markup: dict = None,
        disable_web_page_preview: bool = False,
        reply_to_message_id: int = None,
    ) -> dict:
        """Aniq chatga xabar yuborib, Telegram response result obyektini qaytaradi."""
        if not self.bot_token:
            return {}

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text[:4096],
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id

        try:
            session = await self._get_session()
            async with session.post(url, json=payload) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("result", {})
                elif resp.status == 400:
                    err_txt = await resp.text()
                    retry_payload = dict(payload)
                    if "message to be replied not found" in err_txt.lower() or "reply" in err_txt.lower():
                        retry_payload.pop("reply_to_message_id", None)
                    else:
                        retry_payload.pop("parse_mode", None)
                    async with session.post(url, json=retry_payload) as fb:
                        if fb.status == 200:
                            data = await fb.json()
                            return data.get("result", {})
                        # Agar ham reply, ham parse_mode muammo bo'lsa ikkalasini ham olib tashlab yuborish
                        retry_payload.pop("parse_mode", None)
                        retry_payload.pop("reply_to_message_id", None)
                        async with session.post(url, json=retry_payload) as fb2:
                            if fb2.status == 200:
                                return (await fb2.json()).get("result", {})
                            logger.warning(f"send_message_to_chat fallback xato: {await fb2.text()}")
                else:
                    logger.warning(f"send_message_to_chat xato ({resp.status}): {await resp.text()}")
        except Exception as e:
            logger.error(f"send_message_to_chat exception: {e}")
        return {}

    async def send_chat_action(self, chat_id, action: str = "typing") -> bool:
        """Bot chatida 'typing' / 'upload_audio' / 'upload_photo' statusini ko'rsatadi."""
        if not self.bot_token:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendChatAction"
        try:
            session = await self._get_session()
            async with session.post(url, json={"chat_id": chat_id, "action": action}) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def delete_message(self, chat_id, message_id: int) -> bool:
        """Notification Bot xabarini o'chirish."""
        if not self.bot_token or not message_id:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/deleteMessage"
        try:
            session = await self._get_session()
            async with session.post(url, json={"chat_id": chat_id, "message_id": message_id}) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def send_photo(
        self,
        chat_id,
        photo: str,
        caption: str = "",
        parse_mode: str = "HTML",
        reply_markup: dict = None,
        reply_to_message_id: int = None,
    ) -> dict:
        """Rasm yuborish (URL yoki lokal fayl yo'li)."""
        if not self.bot_token or not photo:
            return {}

        url = f"https://api.telegram.org/bot{self.bot_token}/sendPhoto"
        is_local = os.path.isfile(photo)
        upload_timeout = aiohttp.ClientTimeout(total=60.0)

        try:
            async with aiohttp.ClientSession(timeout=upload_timeout) as session:
                if is_local:
                    with open(photo, "rb") as f:
                        file_bytes = f.read()
                    form = aiohttp.FormData()
                    form.add_field("chat_id", str(chat_id))
                    form.add_field("photo", file_bytes, filename=os.path.basename(photo))
                    if caption:
                        form.add_field("caption", caption[:1024])
                    if parse_mode:
                        form.add_field("parse_mode", parse_mode)
                    if reply_markup is not None:
                        form.add_field("reply_markup", json.dumps(reply_markup))
                    if reply_to_message_id is not None:
                        form.add_field("reply_to_message_id", str(reply_to_message_id))
                    async with session.post(url, data=form) as resp:
                        if resp.status == 200:
                            return (await resp.json()).get("result", {})
                        logger.warning(f"send_photo (local) error ({resp.status}): {await resp.text()}")
                else:
                    payload = {
                        "chat_id": chat_id,
                        "photo": photo,
                        "caption": caption[:1024] if caption else "",
                    }
                    if parse_mode:
                        payload["parse_mode"] = parse_mode
                    if reply_markup is not None:
                        payload["reply_markup"] = reply_markup
                    if reply_to_message_id is not None:
                        payload["reply_to_message_id"] = reply_to_message_id
                    async with session.post(url, json=payload) as resp:
                        if resp.status == 200:
                            return (await resp.json()).get("result", {})
                        logger.warning(f"send_photo (url) error ({resp.status}): {await resp.text()}")
        except Exception as e:
            logger.error(f"send_photo exception: {e}")
        return {}

    async def send_audio(
        self,
        chat_id,
        audio_path: str,
        caption: str = "",
        title: str = None,
        performer: str = None,
        duration: int = None,
        thumbnail_path: str = None,
        parse_mode: str = "HTML",
        reply_markup: dict = None,
        reply_to_message_id: int = None,
    ) -> dict:
        """Lokal audio faylni Telegram Bot API (50 MB limiti doirasida) orqali yuborish."""
        if not self.bot_token or not audio_path or not os.path.isfile(audio_path):
            return {}

        size = os.path.getsize(audio_path)
        if size > BOT_API_MAX_UPLOAD_BYTES:
            logger.warning(f"send_audio: fayl Bot API limitidan katta ({size} bytes)")
            return {}

        url = f"https://api.telegram.org/bot{self.bot_token}/sendAudio"
        upload_timeout = aiohttp.ClientTimeout(total=120.0)

        try:
            with open(audio_path, "rb") as af:
                audio_bytes = af.read()
            thumb_bytes = None
            if thumbnail_path and os.path.isfile(thumbnail_path):
                with open(thumbnail_path, "rb") as tf:
                    thumb_bytes = tf.read()

            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            form.add_field(
                "audio",
                audio_bytes,
                filename=os.path.basename(audio_path),
                content_type="audio/mpeg",
            )
            if caption:
                form.add_field("caption", caption[:1024])
            if parse_mode:
                form.add_field("parse_mode", parse_mode)
            if title:
                form.add_field("title", str(title)[:128])
            if performer:
                form.add_field("performer", str(performer)[:128])
            if duration and int(duration) > 0:
                form.add_field("duration", str(int(duration)))
            if thumb_bytes:
                form.add_field(
                    "thumbnail",
                    thumb_bytes,
                    filename="cover.jpg",
                    content_type="image/jpeg",
                )
            if reply_markup is not None:
                form.add_field("reply_markup", json.dumps(reply_markup))
            if reply_to_message_id is not None:
                form.add_field("reply_to_message_id", str(reply_to_message_id))

            async with aiohttp.ClientSession(timeout=upload_timeout) as session:
                async with session.post(url, data=form) as resp:
                    if resp.status == 200:
                        return (await resp.json()).get("result", {})
                    logger.warning(f"send_audio error ({resp.status}): {await resp.text()}")
        except Exception as e:
            logger.error(f"send_audio exception: {e}")
        return {}

    async def send_with_inline_keyboard(
        self,
        text: str,
        inline_keyboard: list,
        priority: Priority = Priority.HIGH,
        parse_mode: str = "Markdown"
    ) -> dict:
        """Inline tugmalar bilan xabar yuborish (masalan: Ha/Yo'q)."""
        if not self.is_configured():
            return {}

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_notification": (priority == Priority.LOW),
            "reply_markup": {
                "inline_keyboard": inline_keyboard
            }
        }

        try:
            session = await self._get_session()
            async with session.post(url, json=payload) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    logger.info("Inline tugmali notification yuborildi.")
                    return data.get("result", {})
                elif resp.status == 400 and payload.get("parse_mode"):
                    payload.pop("parse_mode", None)
                    async with session.post(url, json=payload) as fallback_resp:
                        if fallback_resp.status == 200:
                            data = await fallback_resp.json()
                            return data.get("result", {})
                        err = await fallback_resp.text()
                        logger.warning(f"send_with_inline_keyboard fallback error: {err}")
                else:
                    err = await resp.text()
                    logger.warning(f"send_with_inline_keyboard error: {err}")
        except Exception as e:
            logger.error(f"send_with_inline_keyboard exception: {e}")
        return {}

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict = None,
        parse_mode: str = "Markdown"
    ) -> bool:
        """Notification bot xabarini tahrirlash (tugmalarni yangilash yoki olib tashlash)."""
        if not self.is_configured():
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/editMessageText"
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        try:
            session = await self._get_session()
            async with session.post(url, json=payload) as resp:
                if resp.status == 200:
                    return True
                elif resp.status == 400:
                    err_txt = await resp.text()
                    if "message is not modified" in err_txt.lower():
                        return True
                    if payload.get("parse_mode"):
                        payload.pop("parse_mode", None)
                        async with session.post(url, json=payload) as fb_resp:
                            if fb_resp.status == 200:
                                return True
                            fb_txt = await fb_resp.text()
                            return "message is not modified" in fb_txt.lower()
        except Exception as e:
            logger.error(f"edit_message_text xatosi: {e}")
        return False

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str = None,
        show_alert: bool = False
    ) -> bool:
        """Inline tugma bosilganda Telegramga tasdiq (toast/alert) yuborish."""
        if not self.is_configured():
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
        payload = {
            "callback_query_id": callback_query_id,
            "show_alert": show_alert
        }
        if text:
            payload["text"] = text

        try:
            session = await self._get_session()
            async with session.post(url, json=payload) as resp:
                return resp.status == 200
        except Exception as e:
            logger.error(f"answer_callback_query xatosi: {e}")
        return False

    async def send_urgent(self, title: str, message: str, event_key: str = None) -> bool:
        """Shoshilinch / Kritik bildirishnomalar."""
        text = f"🚨 **{title.upper()}**\n\n{message}"
        return await self.send(text, priority=Priority.URGENT, event_key=event_key)

    async def send_event(
        self,
        event_type: str,
        title: str,
        details: dict,
        priority: Priority = Priority.NORMAL,
        event_key: str = None
    ) -> bool:
        """Tizimli hodisalar uchun formatlangan shablon."""
        icons = {
            "deleted_message": "🗑",
            "edited_message": "✏️",
            "reminder": "⏰",
            "deadline": "📅",
            "security": "🔐",
            "ai_alert": "🤖",
            "system": "⚙️"
        }
        icon = icons.get(event_type, "🔔")

        lines = [f"{icon} **{title.upper()}**\n"]
        for key, value in details.items():
            lines.append(f"**{key}:** {value}")

        message_text = "\n".join(lines)
        return await self.send(message_text, priority=priority, event_key=event_key)


# Global singleton ob'ekt
notification_service = UniversalNotificationService()
