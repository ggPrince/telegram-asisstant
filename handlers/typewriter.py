import asyncio
import logging
from telethon import events
from telethon.errors import FloodWaitError, MessageNotModifiedError

import config

logger = logging.getLogger("Typewriter")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

CURSOR = "▌"
MAX_EDITS = 24


def build_typewriter_frames(text: str, max_edits: int = MAX_EDITS) -> list[str]:
    """
    Telegram FloodWait'ga tushmasdan silliq 'jonli yozilish' kadrlarini yaratadi.
    Har bir oraliq kadr oxirida kursor (▌), oxirgi kadrda esa toza yakuniy matn bo'ladi.
    """
    clean = (text or "").strip()
    if not clean:
        return []

    n = len(clean)
    if n <= 3:
        return [clean]

    step = max(1, (n + max_edits - 2) // (max_edits - 1))
    if n <= 24:
        step = max(step, 2)
    elif n <= 80:
        step = max(step, 4)

    frames: list[str] = []
    pos = step
    while pos < n:
        frames.append(clean[:pos] + CURSOR)
        pos += step

    frames.append(clean)
    return frames


def build_vanish_frames(text: str, max_edits: int = 20) -> list[str]:
    """
    Matnni orqadan oldinga harfma-harf (yoki kichik qadamlar bilan) o'chirib
    boruvchi kadrlarni qaytaradi (so'ng xabar butunlay o'chiriladi).
    """
    clean = (text or "").strip()
    if not clean:
        return []

    n = len(clean)
    if n <= 2:
        return [CURSOR]

    step = max(1, (n + max_edits - 1) // max_edits)
    if n <= 24:
        step = max(step, 2)
    elif n <= 80:
        step = max(step, 4)

    frames: list[str] = []
    pos = n - step
    while pos > 0:
        frames.append(clean[:pos] + CURSOR)
        pos -= step

    frames.append(CURSOR)
    return frames


def register_typewriter_handlers(client):
    """Chatda matnni jonli mashinka effektida yozish (/type) va o'chirib yo'qotish (/vanish)."""

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/type(?:\s+([\s\S]+))?$"))
    async def typewriter_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        text = (event.pattern_match.group(1) or "").strip()
        if not text:
            await event.edit(
                "⌨️ **JONLI YOZILISH EFFEKTI (`/type`):**\n\n"
                "Foydalanish: `/type Salom, yaxshimisiz?`"
            )
            return

        if len(text) > 3500:
            await event.edit("⚠️ Matn juda uzun (3500 belgidan oshmasin).")
            return

        frames = build_typewriter_frames(text)
        delay = 0.18 if len(frames) <= 12 else 0.24

        for idx, frame in enumerate(frames):
            try:
                await event.edit(frame)
            except MessageNotModifiedError:
                pass
            except FloodWaitError as fw:
                logger.warning(f"/type FloodWait ({fw.seconds}s) — yakuniy matn qo'yilmoqda.")
                await asyncio.sleep(min(fw.seconds, 5))
                try:
                    await event.edit(text)
                except Exception:
                    pass
                return
            except Exception as e:
                logger.debug(f"/type edit warning: {e}")
                return

            if idx < len(frames) - 1:
                await asyncio.sleep(delay)

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/vanish(?:\s+([\s\S]+))?$"))
    async def vanish_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        arg_text = (event.pattern_match.group(1) or "").strip()

        # 1-usul: O'z xabaringizga reply qilib /vanish yozish
        if not arg_text:
            if not event.is_reply:
                await event.edit(
                    "💨 **XABARNI ASTA-SEKIN O'CHIRISH (`/vanish`):**\n\n"
                    "• O'z xabaringizga **Reply** qilib `/vanish` yozing — orqadan oldinga harfma-harf o'chib yo'qoladi.\n"
                    "• Yoki `/vanish <matn>` — matnni ko'rsatib, keyin o'chirib yo'qotadi."
                )
                return

            target_msg = await event.get_reply_message()
            if not target_msg:
                await event.edit("⚠️ Reply qilingan xabar topilmadi.")
                return
            if not target_msg.out:
                await event.edit("⚠️ Faqat **o'zingizning** xabarlaringizni `/vanish` bilan tahrirlab o'chirish mumkin.")
                return

            src_text = (target_msg.raw_text or "").strip()
            # /vanish buyrug'ining o'zini darhol o'chiramiz
            try:
                await event.delete()
            except Exception:
                pass

            if not src_text:
                try:
                    await target_msg.delete()
                except Exception:
                    pass
                return
        else:
            # 2-usul: /vanish <matn> — avval matnni ko'rsatib, keyin o'chirib yo'qotadi
            if len(arg_text) > 3500:
                await event.edit("⚠️ Matn juda uzun (3500 belgidan oshmasin).")
                return
            target_msg = event
            src_text = arg_text
            try:
                await target_msg.edit(src_text)
            except Exception:
                return
            await asyncio.sleep(1.5)

        frames = build_vanish_frames(src_text)
        delay = 0.18 if len(frames) <= 12 else 0.24

        for frame in frames:
            try:
                await target_msg.edit(frame)
            except MessageNotModifiedError:
                pass
            except FloodWaitError as fw:
                logger.warning(f"/vanish FloodWait ({fw.seconds}s) — xabar darhol o'chirilmoqda.")
                break
            except Exception:
                break
            await asyncio.sleep(delay)

        try:
            await target_msg.delete()
        except Exception:
            pass
