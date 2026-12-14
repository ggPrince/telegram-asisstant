import os
import re
import asyncio
import logging
import aiosqlite
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from telethon import events
import config
from services.notification_service import notification_service, Priority
from services.prince_bridge import get_prince_bridge

logger = logging.getLogger("Reminders")
DB_PATH = os.path.join(config.DATA_DIR, "assistant.db")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))

async def reminder_worker():
    """Fonda har 15 soniyada vaqti kelgan eslatmalarni tekshiruvchi loop."""
    while True:
        try:
            now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row
                cursor = await db.execute(
                    "SELECT id, message, remind_at FROM reminders WHERE is_sent = 0 AND remind_at <= ?",
                    (now_str,)
                )
                due_reminders = await cursor.fetchall()

                for rem in due_reminders:
                    rem_id = rem["id"]
                    rem_text = rem["message"]
                    remind_at = rem["remind_at"]

                    event_key = f"rem:{rem_id}:{remind_at}"
                    details = {
                        "Vazifa": rem_text,
                        "Rejalashtirilgan vaqt": f"`{remind_at}`"
                    }

                    await notification_service.send_event(
                        event_type="reminder",
                        title="Eslatma vaqti keldi",
                        details=details,
                        priority=Priority.HIGH,
                        event_key=event_key
                    )

                    await db.execute("UPDATE reminders SET is_sent = 1, status = 'COMPLETED' WHERE id = ?", (rem_id,))
                    await db.commit()

        except Exception as e:
            logger.error(f"Reminder worker xatosi: {e}")

        await asyncio.sleep(15)

def register_reminders_handlers(client):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(reminder_worker())
        else:
            loop.run_until_complete(reminder_worker())
    except Exception:
        pass

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/remind(?:\s+(.*))?$'))
    async def add_reminder(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = event.pattern_match.group(1)
        if not text:
            await event.reply(
                "ℹ️ **Foydalanish namunalari:**\n"
                "• `/remind 45m Kitob o'qish`\n"
                "• `/remind 22:00 Kino ko'rish`\n"
                "• `/remind ertaga 09:00 Universitetga borish`\n"
                "• `/remind 15.09 14:00 Imtihon`\n"
                "• `/remind cancel 1` *(ro'yxatdagi 1-eslatmani bekor qilish)*"
            )
            return

        raw = text.strip()

        # Tartib raqami (1, 2, 3...) orqali bekor qilish
        if raw.lower().startswith("cancel "):
            parts = raw.split()
            if len(parts) == 2 and parts[1].isdigit():
                target_num = int(parts[1])
                async with aiosqlite.connect(DB_PATH) as db:
                    db.row_factory = aiosqlite.Row
                    cursor = await db.execute("SELECT id, message, remind_at FROM reminders WHERE is_sent = 0 ORDER BY remind_at ASC")
                    rows = await cursor.fetchall()

                    if not rows:
                        await event.reply("📭 Bekor qilish uchun faol eslatmalar yo'q.")
                        return

                    # 1. Ro'yxatdagi tartib raqami bo'yicha o'chirish (1..N)
                    if 1 <= target_num <= len(rows):
                        target_row = rows[target_num - 1]
                        rem_id = target_row["id"]
                        rem_msg = target_row["message"]
                        await db.execute("UPDATE reminders SET is_sent = 1, status = 'CANCELLED' WHERE id = ?", (rem_id,))
                        await db.commit()
                        await event.reply(f"✅ **{target_num}-eslatma** bekor qilindi:\n📝 *{rem_msg}*")
                        return

                    # 2. Agar foydalanuvchi to'g'ridan-to'g'ri DB ID sini yozgan bo'lsa
                    cursor2 = await db.execute("SELECT id, message FROM reminders WHERE id = ? AND is_sent = 0", (target_num,))
                    row2 = await cursor2.fetchone()
                    if row2:
                        await db.execute("UPDATE reminders SET is_sent = 1, status = 'CANCELLED' WHERE id = ?", (target_num,))
                        await db.commit()
                        await event.reply(f"✅ Eslatma bekor qilindi:\n📝 *{row2['message']}*")
                        return

                    await event.reply(f"⚠️ {target_num}-raqamli eslatma topilmadi. Faol eslatmalar soni: {len(rows)} ta.")
                    return

        now_dt = datetime.now(TZ)
        trigger_dt = None
        reminder_text = None

        rel_m = re.match(r'^(\d+)([mhd])\s+(.+)$', raw, re.IGNORECASE)
        ertaga_m = re.match(r'^(?:ertaga|tomorrow)\s+(\d{1,2}):(\d{2})\s+(.+)$', raw, re.IGNORECASE)
        date_m = re.match(r'^(\d{1,2})[\./-](\d{1,2})(?:[\./-](\d{4}))?\s+(\d{1,2}):(\d{2})\s+(.+)$', raw)
        iso_m = re.match(r'^(\d{4})[\./-](\d{1,2})[\./-](\d{1,2})\s+(\d{1,2}):(\d{2})\s+(.+)$', raw)
        time_m = re.match(r'^(\d{1,2}):(\d{2})\s+(.+)$', raw)

        if rel_m:
            amount, unit, reminder_text = rel_m.groups()
            amount = int(amount)
            unit = unit.lower()
            if unit == 'm':
                delta = timedelta(minutes=amount)
            elif unit == 'h':
                delta = timedelta(hours=amount)
            elif unit == 'd':
                delta = timedelta(days=amount)
            trigger_dt = now_dt + delta

        elif ertaga_m:
            h, m, reminder_text = ertaga_m.groups()
            h, m = int(h), int(m)
            if not (0 <= h <= 23 and 0 <= m <= 59):
                await event.reply("⚠️ Soat noto'g'ri (00:00 dan 23:59 gacha bo'lishi kerak).")
                return
            tomorrow = now_dt + timedelta(days=1)
            trigger_dt = tomorrow.replace(hour=h, minute=m, second=0, microsecond=0)

        elif date_m:
            d, mo, yr, h, m, reminder_text = date_m.groups()
            d, mo, h, m = int(d), int(mo), int(h), int(m)
            yr = int(yr) if yr else now_dt.year
            try:
                target_dt = now_dt.replace(year=yr, month=mo, day=d, hour=h, minute=m, second=0, microsecond=0)
                if not yr and target_dt < now_dt:
                    target_dt = target_dt.replace(year=yr + 1)
                if target_dt < now_dt:
                    await event.reply("⚠️ O'tib ketgan sana kiritildi!")
                    return
                trigger_dt = target_dt
            except ValueError:
                await event.reply("⚠️ Mavjud bo'lmagan sana kiritildi.")
                return

        elif iso_m:
            yr, mo, d, h, m, reminder_text = iso_m.groups()
            yr, mo, d, h, m = int(yr), int(mo), int(d), int(h), int(m)
            try:
                target_dt = now_dt.replace(year=yr, month=mo, day=d, hour=h, minute=m, second=0, microsecond=0)
                if target_dt < now_dt:
                    await event.reply("⚠️ O'tib ketgan sana kiritildi!")
                    return
                trigger_dt = target_dt
            except ValueError:
                await event.reply("⚠️ Mavjud bo'lmagan sana kiritildi.")
                return

        elif time_m:
            h, m, reminder_text = time_m.groups()
            h, m = int(h), int(m)
            if not (0 <= h <= 23 and 0 <= m <= 59):
                await event.reply("⚠️ Soat noto'g'ri (00:00 dan 23:59 gacha bo'lishi kerak).")
                return
            target_dt = now_dt.replace(hour=h, minute=m, second=0, microsecond=0)
            if target_dt <= now_dt:
                target_dt += timedelta(days=1)
            trigger_dt = target_dt

        else:
            await event.reply(
                "⚠️ Vaqt formati noto'g'ri.\n\n"
                "**To'g'ri namunalar:**\n"
                "• `/remind 45m Vazifa`\n"
                "• `/remind 22:00 Vazifa`\n"
                "• `/remind ertaga 09:30 Vazifa`\n"
                "• `/remind 15.09 18:00 Vazifa`"
            )
            return

        trigger_str = trigger_dt.strftime("%Y-%m-%d %H:%M:%S")
        created_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """INSERT INTO reminders (user_id, chat_id, message, remind_at, is_sent, status, created_at)
                   VALUES (?, ?, ?, ?, 0, 'PENDING', ?)""",
                (event.sender_id, event.chat_id, reminder_text, trigger_str, created_str)
            )
            await db.commit()

        synced = await get_prince_bridge().create_reminder(reminder_text, trigger_dt.isoformat())
        sync_note = "\n🔗 *PRINCE Dashboard taqvimiga qo'shildi*" if synced else ""
        await event.reply(f"⏰ **Eslatma saqlandi!**\n📅 **Vaqti:** `{trigger_str}`\n📝 **Vazifa:** {reminder_text}{sync_note}")

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/reminders$'))
    async def list_reminders(event):
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute("SELECT id, message, remind_at FROM reminders WHERE is_sent = 0 ORDER BY remind_at ASC LIMIT 15")
            rows = await cursor.fetchall()

        if not rows:
            await event.reply("📭 Faol eslatmalar mavjud emas.")
            return

        lines = ["⏰ **FAOL ESLATMALAR RO'YXATI:**\n"]
        for idx, r in enumerate(rows, start=1):
            time_str = r['remind_at'][:16]
            lines.append(f"{idx}. [{time_str}] {r['message']}")
        lines.append("\n💡 *Bekor qilish uchun:* `/remind cancel <tartib_raqam>`\n*Masalan:* `/remind cancel 1`")
        await event.reply("\n".join(lines))
