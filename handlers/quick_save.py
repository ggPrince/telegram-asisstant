from telethon import events
import config
from database.connection import get_db

OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))


def register_quick_save_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/save(?:\s+(.*))?'))
    async def save_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        reply = await event.get_reply_message()
        if not reply:
            await event.edit("⚠️ Saqlash uchun xabarga **reply** qiling.\nMasalan: xabarga javob berib `/save` yoki `/save #muhim`")
            return

        # Tag olish
        tag_arg = event.pattern_match.group(1)
        tag = tag_arg.strip() if tag_arg else ""

        # Saqlash uchun matn tayyorlash
        content_parts = []

        # Kimdan va qayerdan ma'lumoti
        sender = await reply.get_sender()
        sender_name = getattr(sender, 'first_name', '') or 'Noma\'lum'
        chat = await event.get_chat()
        chat_name = getattr(chat, 'title', None) or getattr(chat, 'first_name', 'Shaxsiy chat')

        if reply.text:
            content_parts.append(reply.text)
        elif reply.caption:
            content_parts.append(f"[Media] {reply.caption}")
        elif reply.media:
            content_parts.append("[Media fayl]")
        else:
            content_parts.append("[Bo'sh xabar]")

        # Metadata qo'shish
        meta = f"\n📎 Kimdan: {sender_name} | Chat: {chat_name}"
        if tag:
            meta += f" | Tag: {tag}"

        content = content_parts[0] + meta

        # Bazaga saqlash
        db = await get_db()
        cursor = await db.execute(
            "INSERT INTO notes (user_id, content) VALUES (?, ?)",
            (event.sender_id, content),
        )
        await db.commit()
        note_id = cursor.lastrowid
        await db.close()

        tag_info = f" | 🏷 `{tag}`" if tag else ""
        await event.edit(
            f"✅ Xabar saqlandi! (ID: `#{note_id}`){tag_info}\n"
            f"📝 {content_parts[0][:100]}{'...' if len(content_parts[0]) > 100 else ''}"
        )
