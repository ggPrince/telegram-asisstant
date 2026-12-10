import os
import asyncio
import aiosqlite
from datetime import datetime
from telethon import events
from config import DATA_DIR
import config
from services.notification_service import notification_service, Priority

DB_PATH = os.path.join(DATA_DIR, "assistant.db")

def get_notification_bot_id() -> int:
    """Notification botning ID sini token orqali aniqlaydi."""
    token = getattr(config, 'NOTIFICATION_BOT_TOKEN', '')
    if token and ":" in token:
        prefix = token.split(":")[0]
        if prefix.isdigit():
            return int(prefix)
    return 0

NOTIF_BOT_ID = get_notification_bot_id()

async def init_cache_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS message_cache (
                message_id INTEGER,
                chat_id INTEGER,
                sender_id INTEGER,
                sender_name TEXT,
                sender_username TEXT,
                text TEXT,
                date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (message_id, chat_id)
            );
        """)
        # Eski bot keshlarini bazadan tozalash
        if NOTIF_BOT_ID:
            await db.execute("DELETE FROM message_cache WHERE sender_id = ? OR chat_id = ?", (NOTIF_BOT_ID, NOTIF_BOT_ID))
        await db.execute("DELETE FROM message_cache WHERE sender_username LIKE '%bot%'")
        await db.commit()

def register_antidelete_handlers(client):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(init_cache_db())
        else:
            loop.run_until_complete(init_cache_db())
    except Exception:
        pass

    @client.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
    async def cache_message(event):
        try:
            sender = await event.get_sender()
            if not sender:
                return

            # 1. Barcha botlarni mutlaqo keshlamaslik (Notification bot yoki boshqa botlar)
            if getattr(sender, 'bot', False):
                return
            
            sender_username = (sender.username or "").lower()
            if sender_username.endswith("bot"):
                return

            sender_id = sender.id
            chat_id = event.chat_id

            # 2. Notification bot yoki o'z shaxsiy xabarlarini keshlamaslik
            if NOTIF_BOT_ID and (sender_id == NOTIF_BOT_ID or chat_id == NOTIF_BOT_ID):
                return

            me = await client.get_me()
            if me and (sender_id == me.id or chat_id == me.id):
                return

            sender_name = f"{sender.first_name or ''} {sender.last_name or ''}".strip() or "Noma'lum"
            display_username = f"@{sender.username}" if sender.username else "Mavjud emas"
            text = event.raw_text or ("[Media / Rasm / Ovozli xabar]" if event.media else "[Bo'sh xabar]")

            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("""
                    INSERT OR REPLACE INTO message_cache 
                    (message_id, chat_id, sender_id, sender_name, sender_username, text, date)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (event.id, chat_id, sender_id, sender_name, display_username, text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                
                await db.execute("DELETE FROM message_cache WHERE date < datetime('now', '-7 days')")
                await db.commit()
        except Exception:
            pass

    @client.on(events.MessageDeleted)
    async def on_message_deleted(event):
        chat_id = event.chat_id
        # Agar o'chirilgan xabar Notification Bot chatida bo'lsa yoki Saqlangan xabarlar bo'lsa, e'tiborsiz qoldirish
        if NOTIF_BOT_ID and chat_id == NOTIF_BOT_ID:
            return

        try:
            me = await client.get_me()
            if me and chat_id == me.id:
                return
        except Exception:
            pass

        deleted_ids = event.deleted_ids

        async with aiosqlite.connect(DB_PATH) as db:
            for msg_id in deleted_ids:
                if chat_id:
                    cursor = await db.execute(
                        "SELECT sender_name, sender_username, sender_id, text, date FROM message_cache WHERE message_id = ? AND chat_id = ?",
                        (msg_id, chat_id)
                    )
                else:
                    cursor = await db.execute(
                        "SELECT sender_name, sender_username, sender_id, text, date FROM message_cache WHERE message_id = ?",
                        (msg_id,)
                    )
                
                row = await cursor.fetchone()
                if row:
                    sender_name, sender_username, sender_id, text, original_date = row
                    
                    # Botlarni e'tiborsiz qoldirish va keshdan o'chirib yuborish
                    u_lower = (sender_username or "").lower()
                    if (NOTIF_BOT_ID and (sender_id == NOTIF_BOT_ID or chat_id == NOTIF_BOT_ID)) or "bot" in u_lower:
                        await db.execute("DELETE FROM message_cache WHERE message_id = ?", (msg_id,))
                        await db.commit()
                        continue

                    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    # Yagona Notification Service orqali telefoningizga botdan xabar boradi
                    event_key = f"del:{chat_id}:{msg_id}"
                    details = {
                        "Suhbatdosh": f"{sender_name} ({sender_username})",
                        "User ID": f"`{sender_id}`",
                        "Yozilgan vaqti": f"`{original_date}`",
                        "O'chirilgan vaqti": f"`{now}`",
                        "Xabar matni": f"\n{text}"
                    }
                    await notification_service.send_event(
                        event_type="deleted_message",
                        title="O'chirilgan xabar aniqlandi",
                        details=details,
                        priority=Priority.NORMAL,
                        event_key=event_key
                    )
