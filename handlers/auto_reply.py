import asyncio
import logging
import aiosqlite
from telethon import events
from telethon.tl.types import User
import config
from database.connection import DB_PATH

logger = logging.getLogger("AutoReplyHandler")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
DEFAULT_AUTO_REPLY_MSG = "Hozir bandman, keyinroq yozaman."

# Xotirada va DB da saqlanadigan holat
auto_reply_state = {
    "enabled": False,
    "message": DEFAULT_AUTO_REPLY_MSG,
    "replied_to": set(),  # Har bir odamga faqat 1 marta javob
}


async def _init_and_load_auto_reply():
    """Auto-reply sozlamalarini SQLite bazadan yuklaydi."""
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_reply_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            await db.commit()
            async with db.execute("SELECT key, value FROM auto_reply_settings") as cur:
                rows = await cur.fetchall()
            for k, v in rows:
                if k == "enabled":
                    auto_reply_state["enabled"] = (v == "1")
                elif k == "message" and v:
                    auto_reply_state["message"] = v
    except Exception as e:
        logger.warning(f"Auto-Reply DB yuklash xatosi: {e}")


async def _save_auto_reply_to_db(enabled: bool, message: str):
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_reply_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            await db.execute(
                "INSERT OR REPLACE INTO auto_reply_settings (key, value) VALUES ('enabled', ?)",
                ("1" if enabled else "0",),
            )
            await db.execute(
                "INSERT OR REPLACE INTO auto_reply_settings (key, value) VALUES ('message', ?)",
                (message or DEFAULT_AUTO_REPLY_MSG,),
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"Auto-Reply DB saqlash xatosi: {e}")


def get_auto_reply_info() -> dict:
    """Notification Bot boshqaruv paneli uchun joriy holatni qaytaradi."""
    return {
        "enabled": bool(auto_reply_state["enabled"]),
        "message": auto_reply_state["message"] or DEFAULT_AUTO_REPLY_MSG,
        "replied_count": len(auto_reply_state["replied_to"]),
    }


async def set_auto_reply_enabled(enabled: bool, message: str = None):
    """Auto-reply holatini dasturiy ravishda (masalan Notification Bot /menu dan) yoqadi/o'chiradi."""
    if message is not None and message.strip():
        auto_reply_state["message"] = message.strip()
    elif not auto_reply_state["message"]:
        auto_reply_state["message"] = DEFAULT_AUTO_REPLY_MSG

    auto_reply_state["enabled"] = bool(enabled)
    auto_reply_state["replied_to"].clear()
    await _save_auto_reply_to_db(auto_reply_state["enabled"], auto_reply_state["message"])


def register_auto_reply_handlers(client):
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_init_and_load_auto_reply())
    except RuntimeError:
        pass

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/autoreply(?:\s+(.+))?$"))
    async def autoreply_command(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        args = event.pattern_match.group(1)
        if not args:
            status = "🟢 YOQILGAN" if auto_reply_state["enabled"] else "🔴 O'CHIRILGAN"
            msg_text = auto_reply_state["message"] or DEFAULT_AUTO_REPLY_MSG
            replied_count = len(auto_reply_state["replied_to"])
            await event.edit(
                f"🔒 **Auto-Reply holati:** {status}\n"
                f"💬 **Xabar:** {msg_text}\n"
                f"📊 **Javob berilgan:** {replied_count} kishi\n\n"
                f"Yoqish: `/autoreply on <xabar matni>`\n"
                f"O'chirish: `/autoreply off`\n"
                f"Hisoblagichni tozalash: `/autoreply reset`"
            )
            return

        args_stripped = args.strip()

        if args_stripped.lower() == "off":
            await set_auto_reply_enabled(False)
            await event.edit("🔴 Auto-Reply **o'chirildi**.")
            return

        if args_stripped.lower() == "reset":
            auto_reply_state["replied_to"].clear()
            await event.edit("🔄 Auto-Reply hisoblagichi tozalandi. Endi yana barcha odamlarga javob yuboriladi.")
            return

        if args_stripped.lower().startswith("on"):
            message_text = args_stripped[2:].strip()
            if not message_text:
                message_text = auto_reply_state["message"] or DEFAULT_AUTO_REPLY_MSG

            await set_auto_reply_enabled(True, message_text)
            await event.edit(
                f"🟢 Auto-Reply **yoqildi!**\n\n"
                f"💬 Xabar: _{message_text}_\n\n"
                f"Kiruvchi shaxsiy xabarlarga avtomatik javob yuboriladi.\n"
                f"O'chirish: `/autoreply off`"
            )
            return

        await event.edit("⚠️ Noto'g'ri format.\n`/autoreply on <xabar>` yoki `/autoreply off`")

    @client.on(events.NewMessage(incoming=True))
    async def autoreply_incoming(event):
        if not auto_reply_state["enabled"]:
            return

        if not event.is_private:
            return

        chat = await event.get_chat()
        if not isinstance(chat, User) or getattr(chat, "bot", False):
            return

        if chat.id == OWNER_ID:
            return

        if chat.id in auto_reply_state["replied_to"]:
            return

        auto_reply_state["replied_to"].add(chat.id)
        try:
            await event.reply(auto_reply_state["message"] or DEFAULT_AUTO_REPLY_MSG)
            logger.info(f"Auto-reply yuborildi: {chat.id}")
        except Exception as e:
            logger.error(f"Auto-reply xatosi: {e}")
