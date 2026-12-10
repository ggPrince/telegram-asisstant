import asyncio
import logging
from telethon import events
import config

logger = logging.getLogger("GhostMsg")

async def self_destruct(msg, seconds: int):
    try:
        await asyncio.sleep(seconds)
        await msg.delete()
    except Exception as e:
        logger.warning(f"Ghost xabarni o'chirishda xatolik: {e}")

def register_ghost_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def ghost_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/ghost"):
            return

        parts = text[6:].strip().split(maxsplit=1)
        if len(parts) < 2:
            await event.reply(
                "⏳ **O'Z-O'ZINI O'CHIRUVCHI XABARLAR (GHOST):**\n\n"
                "Ishlatish:\n"
                "• `/ghost <sekund> <matn>`\n"
                "Masalan: `/ghost 15 Bu maxfiy xabar 15 soniyada o'chadi!`"
            )
            return

        sec_str, message_text = parts[0], parts[1]
        try:
            seconds = int(sec_str)
            if seconds < 1 or seconds > 86400: # 1 sekunddan 24 soatgacha
                await event.reply("⚠️ Sekund 1 dan 86400 gacha bo'lishi kerak.")
                return
        except ValueError:
            await event.reply("⚠️ Noto'g'ri vaqt kiritildi! Masalan: `/ghost 10 Salom`")
            return

        # Asl buyruq xabarini o'chirish
        chat_id = event.chat_id
        reply_to = event.reply_to_msg_id if event.is_reply else None
        try:
            await event.delete()
        except Exception:
            pass

        # Taymerli yangi xabarni yuborish
        sent_msg = await client.send_message(
            chat_id,
            f"{message_text}\n\n_⏳ Ushbu xabar {seconds} soniyadan keyin avtomatik o'chadi..._",
            reply_to=reply_to
        )

        # Orqa fonda o'chirish vazifasini ishga tushirish
        asyncio.create_task(self_destruct(sent_msg, seconds))
