import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import events
import config
from database.connection import get_db
from services.notification_service import notification_service, Priority
from services import stat_db

logger = logging.getLogger("DailyDigest")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))

DIGEST_HOUR = 22
DIGEST_MINUTE = 0


async def generate_digest_text(client) -> str:
    now = datetime.now(TZ)
    date_str = now.strftime("%d.%m.%Y")

    # 1. Bugungi xabarlar statistikasi
    today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    today_end = int(now.replace(hour=23, minute=59, second=59, microsecond=999999).timestamp())
    messages = stat_db.get_today_messages(today_start, today_end)

    incoming = sum(1 for m in messages if not m["is_outgoing"])
    outgoing = sum(1 for m in messages if m["is_outgoing"])
    total = len(messages)

    # 2. Bajarilmagan vazifalar
    db = await get_db()
    async with db.execute(
        "SELECT id, task, status FROM tasks WHERE status != 'DONE' ORDER BY id ASC LIMIT 5"
    ) as cursor:
        pending_tasks = await cursor.fetchall()

    # 3. Kutilayotgan eslatmalar
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    async with db.execute(
        "SELECT id, message, remind_at FROM reminders WHERE is_sent = 0 AND remind_at >= ? ORDER BY remind_at ASC LIMIT 5",
        (now_str,)
    ) as cursor:
        upcoming_reminders = await cursor.fetchall()

    # 4. Yaqin o'qish muddatlari
    async with db.execute(
        "SELECT id, subject, title, deadline_date FROM study_deadlines WHERE is_done = 0 ORDER BY deadline_date ASC LIMIT 3"
    ) as cursor:
        deadlines = await cursor.fetchall()

    await db.close()

    lines = [
        f"🌙 **KUNLIK HISOBOT (DAILY DIGEST)**",
        f"📅 **Sana:** `{date_str}` | `{now.strftime('%H:%M')}`",
        "━━━━━━━━━━━━━━━━━━━━",
        f"📊 **BUGUNGI MULOQOT:**",
        f"• 📥 Kiruvchi: {incoming}",
        f"• 📤 Chiquvchi: {outgoing}",
        f"• 💬 Jami: {total} ta xabar",
        "━━━━━━━━━━━━━━━━━━━━"
    ]

    # Vazifalar bloki
    if pending_tasks:
        lines.append("⏳ **Ochiq qolgan vazifalar:**")
        for t in pending_tasks:
            lines.append(f"• `#{t['id']}` [{t['status']}] {t['task']}")
    else:
        lines.append("✅ **Barcha vazifalar bajarilgan!**")

    lines.append("━━━━━━━━━━━━━━━━━━━━")

    # Eslatmalar bloki
    if upcoming_reminders:
        lines.append("⏰ **Yaqinlashayotgan eslatmalar:**")
        for r in upcoming_reminders:
            lines.append(f"• `{r['remind_at'][11:16]}` {r['message']}")
    else:
        lines.append("📭 Kutilayotgan eslatmalar yo'q.")

    # Deadline bloki
    if deadlines:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append("📚 **O'qish muddatlari (Deadlines):**")
        for d in deadlines:
            lines.append(f"• **{d['subject']}**: {d['title']} (`{d['deadline_date']}`)")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append("✨ _Xayrli tun! Yangi kunga omad!_")

    return "\n".join(lines)


async def daily_digest_scheduler(client):
    """Har kuni soat 22:00 da avtomatik yuboruvchi background worker."""
    last_sent_date = None

    while True:
        try:
            now = datetime.now(TZ)
            current_date = now.strftime("%Y-%m-%d")

            # 22:00 bo'lganda va bugun hali yuborilmagan bo'lsa
            if now.hour == DIGEST_HOUR and now.minute == DIGEST_MINUTE and last_sent_date != current_date:
                digest_text = await generate_digest_text(client)
                await notification_service.send(digest_text, priority=Priority.NORMAL)
                last_sent_date = current_date
                logger.info(f"Daily digest yuborildi: {current_date}")

        except Exception as e:
            logger.error(f"Daily digest scheduler xatosi: {e}")

        await asyncio.sleep(30)


def register_daily_digest_handlers(client):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(daily_digest_scheduler(client))
    except Exception as e:
        logger.warning(f"Scheduler boshlashda ogohlantirish: {e}")

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/digest$'))
    async def manual_digest(event):
        """Istalgan vaqtda qo'lda hisobot olish buyrug'i."""
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        status_msg = await event.edit("🌙 Kunlik hisobot tayyorlanmoqda...")
        digest_text = await generate_digest_text(client)
        await status_msg.edit(digest_text)
