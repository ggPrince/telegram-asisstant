import re
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from telethon import events
from telethon.tl.types import User
import config
from database.connection import get_db
from services.ai_tools import find_chat
from services.notification_service import notification_service, Priority

logger = logging.getLogger("ScheduleMsg")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))

CREATE_SCHEDULED_TABLE = """
CREATE TABLE IF NOT EXISTS scheduled_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    target TEXT NOT NULL,
    message TEXT NOT NULL,
    send_at TEXT NOT NULL,
    is_sent INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def parse_schedule_time(time_str: str) -> str:
    """Turli vaqt formatlarini YYYY-MM-DD HH:MM:00 formatiga o'tkazish."""
    now = datetime.now(TZ)
    time_str = time_str.strip().lower()

    # Nisbiy vaqt: 30m, 2h, 1d
    m_match = re.match(r'^(\d+)\s*m(?:in|inut)?$', time_str)
    if m_match:
        target = now + timedelta(minutes=int(m_match.group(1)))
        return target.strftime("%Y-%m-%d %H:%M:00")

    h_match = re.match(r'^(\d+)\s*h(?:our|soat)?$', time_str)
    if h_match:
        target = now + timedelta(hours=int(h_match.group(1)))
        return target.strftime("%Y-%m-%d %H:%M:00")

    # "ertaga HH:MM"
    if time_str.startswith("ertaga ") or time_str.startswith("tomorrow "):
        raw_hm = time_str.split(maxsplit=1)[1].strip()
        parts = raw_hm.split(":")
        target = (now + timedelta(days=1)).replace(hour=int(parts[0]), minute=int(parts[1]), second=0)
        return target.strftime("%Y-%m-%d %H:%M:00")

    # Aniq vaqt: HH:MM
    if ":" in time_str:
        parts = time_str.split(":")
        h, m = int(parts[0]), int(parts[1])
        target = now.replace(hour=h, minute=m, second=0)
        if target <= now:
            # Agar bu vaqt o'tib ketgan bo'lsa, ertaga uchun
            target += timedelta(days=1)
        return target.strftime("%Y-%m-%d %H:%M:00")

    return None


async def scheduled_messages_worker(client):
    """Orqa fonda har 15 soniyada rejalashtirilgan xabarlarni yuboruvchi loop."""
    while True:
        try:
            now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
            db = await get_db()
            async with db.execute(
                "SELECT id, target, message, send_at FROM scheduled_messages WHERE is_sent = 0 AND send_at <= ?",
                (now_str,)
            ) as cursor:
                due_msgs = await cursor.fetchall()

            for item in due_msgs:
                msg_id = item["id"]
                target_query = item["target"]
                text_to_send = item["message"]

                sent_ok = False
                chat_title = target_query

                # Xabar yuborish
                try:
                    if target_query in ["me", "self", "saqlangan"]:
                        await client.send_message("me", text_to_send)
                        sent_ok = True
                        chat_title = "Saved Messages"
                    else:
                        matches = await find_chat(client, target_query)
                        if matches:
                            target_chat = matches[0]
                            await client.send_message(target_chat["id"], text_to_send)
                            sent_ok = True
                            chat_title = target_chat["name"]
                        else:
                            # Username yoki ID sifatida urinib ko'rish
                            await client.send_message(target_query, text_to_send)
                            sent_ok = True
                except Exception as e:
                    logger.error(f"Rejali xabar yuborishda xatolik ({msg_id}): {e}")

                if sent_ok:
                    await db.execute("UPDATE scheduled_messages SET is_sent = 1 WHERE id = ?", (msg_id,))
                    await db.commit()
                    # Egaga bildirishnoma
                    await notification_service.send(
                        f"📤 **Rejalashtirilgan xabar yuborildi!**\n\n"
                        f"👤 Qabul qiluvchi: **{chat_title}**\n"
                        f"💬 Xabar: _{text_to_send}_",
                        priority=Priority.NORMAL
                    )

            await db.close()
        except Exception as e:
            logger.error(f"scheduled_messages_worker xatosi: {e}")

        await asyncio.sleep(15)


def register_schedule_msg_handlers(client):
    # DB jadvalini yaratish
    async def _init_table():
        try:
            db = await get_db()
            await db.execute(CREATE_SCHEDULED_TABLE)
            await db.commit()
            await db.close()
        except Exception:
            pass

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(_init_table())
            asyncio.create_task(scheduled_messages_worker(client))
    except Exception:
        pass

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/schedule(?:\s+(.*))?$'))
    async def schedule_cmd(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw = event.pattern_match.group(1)
        if not raw or "|" not in raw:
            await event.edit(
                "📤 **Rejalashtirilgan xabar yuborish:**\n\n"
                "Format: `/schedule <vaqt> <kimga> | <xabar>`\n\n"
                "Misollar:\n"
                "• `/schedule 30m Bahodir | Salom, qachon ko'rishamiz?`\n"
                "• `/schedule 18:30 @username | Hisobot tayyor!`\n"
                "• `/schedule ertaga 09:00 me | O'zimga eslatma`\n\n"
                "Barcha rejalar: `/schedules`\n"
                "Bekor qilish: `/delschedule ID`"
            )
            return

        left_part, text_to_send = raw.split("|", 1)
        left_part = left_part.strip()
        text_to_send = text_to_send.strip()

        # Vaqt va Qabul qiluvchini ajratish
        # Masalan: "30m Bahodir" yoki "ertaga 09:00 @user"
        tokens = left_part.split()
        if len(tokens) < 2:
            await event.edit("⚠️ Vaqt va qabul qiluvchini kiriting!\n`/schedule 30m Bahodir | Matn`")
            return

        if tokens[0].lower() in ["ertaga", "tomorrow"] and len(tokens) >= 3:
            time_part = f"{tokens[0]} {tokens[1]}"
            target_part = " ".join(tokens[2:])
        else:
            time_part = tokens[0]
            target_part = " ".join(tokens[1:])

        send_at = parse_schedule_time(time_part)
        if not send_at:
            await event.edit(f"⚠️ Vaqt formati noto'g'ri: `{time_part}`\nMasalan: `20m`, `2h`, `18:00`, `ertaga 09:00`")
            return

        # DBga saqlash
        db = await get_db()
        cursor = await db.execute(
            "INSERT INTO scheduled_messages (user_id, target, message, send_at) VALUES (?, ?, ?, ?)",
            (event.sender_id, target_part, text_to_send, send_at),
        )
        await db.commit()
        schedule_id = cursor.lastrowid
        await db.close()

        await event.edit(
            f"✅ **Xabar rejalashtirildi! (ID: `#{schedule_id}`)**\n"
            f"━━━━━━━━━━━━━━\n"
            f"👤 **Qabul qiluvchi:** {target_part}\n"
            f"⏰ **Yuborilish vaqti:** `{send_at}`\n"
            f"💬 **Xabar:** _{text_to_send}_\n\n"
            f"Bekor qilish uchun: `/delschedule {schedule_id}`"
        )

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/schedules$'))
    async def list_schedules_cmd(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        db = await get_db()
        async with db.execute(
            "SELECT id, target, message, send_at FROM scheduled_messages WHERE is_sent = 0 ORDER BY send_at ASC"
        ) as cursor:
            rows = await cursor.fetchall()
        await db.close()

        if not rows:
            await event.edit("📭 Kutilayotgan rejalashtirilgan xabarlar yo'q.")
            return

        resp = "📤 **Rejalashtirilgan xabarlar ro'yxati:**\n━━━━━━━━━━━━━━\n\n"
        for r in rows:
            resp += f"• `#{r['id']}` ⏰ `{r['send_at'][11:16]}` ({r['send_at'][:10]})\n"
            resp += f"  Kimga: **{r['target']}**\n"
            resp += f"  Matn: _{r['message'][:50]}_\n\n"

        resp += "Bekor qilish: `/delschedule ID`"
        await event.edit(resp)

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/delschedule(?:\s+(\d+))?$'))
    async def del_schedule_cmd(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        arg = event.pattern_match.group(1)
        if not arg:
            await event.edit("⚠️ ID raqamini kiriting: `/delschedule 1`")
            return

        s_id = int(arg)
        db = await get_db()
        cursor = await db.execute("DELETE FROM scheduled_messages WHERE id = ?", (s_id,))
        await db.commit()
        deleted = cursor.rowcount
        await db.close()

        if deleted > 0:
            await event.edit(f"🗑 Rejalashtirilgan xabar `#{s_id}` o'chirildi.")
        else:
            await event.edit(f"❌ `#{s_id}` raqamli reja topilmadi.")
