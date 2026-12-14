import re
import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
import aiohttp
from telethon import events
import aiosqlite
import config
from database.connection import get_db, DB_PATH
from services.notification_service import notification_service, Priority
from services.notification_bot_router import notification_bot_router
from services.prince_bridge import get_prince_bridge

logger = logging.getLogger("StudyDeadlines")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))


def _deadline_core_title(subject: str, title: str) -> str:
    return f"[{subject}] {title}"


async def _sync_deadline_create(subject: str, title: str, due_date: str) -> bool:
    if not get_prince_bridge().is_ready:
        return False
    res = await get_prince_bridge().create_task(
        title=_deadline_core_title(subject, title),
        priority="high",
        due_at=f"{due_date}T09:00:00+05:00",
    )
    return res is not None


async def _sync_deadline_status(subject: str, title: str, status: str) -> bool:
    if not get_prince_bridge().is_ready:
        return False
    expected = _deadline_core_title(subject, title)
    tasks = await get_prince_bridge().list_tasks() or []
    for ct in tasks:
        if ct.get("title") == expected:
            if status == "delete":
                return (await get_prince_bridge().delete_task(ct["id"])) is not None
            return (await get_prince_bridge().update_task(ct["id"], status=status)) is not None
    return False


async def init_study_db():
    """Deadlinelar va so'rovlar jadvalini yaratadi."""
    try:
        db = await get_db()
        await db.execute("""
            CREATE TABLE IF NOT EXISTS study_deadlines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                subject TEXT,
                title TEXT,
                deadline_date TEXT,
                is_done INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS deadline_alerts (
                deadline_id INTEGER,
                alert_date TEXT,
                PRIMARY KEY (deadline_id, alert_date)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS deadline_expired_prompts (
                deadline_id INTEGER PRIMARY KEY,
                prompted_at TEXT
            )
        """)
        await db.commit()
        await db.close()
    except Exception as e:
        logger.error(f"init_study_db xatosi: {e}")


async def deadline_worker():
    """Fonda deadlinelarni tekshirib, yaqinlashayotgan yoki muddati tugagan topshiriqlarni ogohlantiruvchi loop."""
    await init_study_db()

    while True:
        try:
            now_dt = datetime.now(TZ)
            # Faqat 08:00 dan 22:00 gacha faol ogohlantiradi
            if 8 <= now_dt.hour <= 22:
                today = now_dt.date()
                today_str = today.isoformat()

                db = await get_db()
                db.row_factory = aiosqlite.Row

                cursor = await db.execute("""
                    SELECT id, user_id, subject, title, deadline_date
                    FROM study_deadlines
                    WHERE is_done = 0
                """)
                rows = await cursor.fetchall()

                for row in rows:
                    d_id = row["id"]
                    subject = row["subject"]
                    title = row["title"]
                    d_date_str = row["deadline_date"]

                    try:
                        target_date = datetime.strptime(d_date_str, "%Y-%m-%d").date()
                    except ValueError:
                        continue

                    days_left = (target_date - today).days

                    # 1. MUDDATI O'TGAN DEADLINE (target_date < today)
                    # Foydalanuvchi so'raganidek: Notification bot orqali "O'chirishni xohlaysizmi?" deb 2 ta inline tugma (Ha/Yo'q) yuborish
                    if days_left < 0:
                        chk = await db.execute(
                            "SELECT 1 FROM deadline_expired_prompts WHERE deadline_id = ?",
                            (d_id,)
                        )
                        already_prompted = await chk.fetchone()

                        if not already_prompted:
                            keyboard = [
                                [
                                    {"text": "✅ Ha (O'chirish)", "callback_data": f"del_dl_{d_id}"},
                                    {"text": "❌ Yo'q (Qoldirish)", "callback_data": f"keep_dl_{d_id}"}
                                ]
                            ]
                            prompt_text = (
                                f"🚨 **DEADLINE MUDDATI TUGADI!**\n\n"
                                f"📚 **Fan:** {subject}\n"
                                f"📝 **Topshiriq:** {title}\n"
                                f"📅 **Belgilangan muddat:** `{d_date_str}`\n\n"
                                f"Deadline muddati tugadi, uni ro'yxatdan o'chirishni xohlaysizmi?"
                            )
                            res = await notification_service.send_with_inline_keyboard(
                                prompt_text,
                                keyboard,
                                priority=Priority.HIGH
                            )
                            if res:
                                await db.execute(
                                    "INSERT OR REPLACE INTO deadline_expired_prompts (deadline_id, prompted_at) VALUES (?, ?)",
                                    (d_id, today_str)
                                )
                                await db.commit()
                                logger.info(f"Muddati o'tgan deadline bo'yicha tasdiq tugmalari yuborildi: #{d_id}")

                    # 2. YAQINLASHAYOTGAN DEADLINE (0 dan 5 kungacha qolgan)
                    elif 0 <= days_left <= 5:
                        chk = await db.execute(
                            "SELECT 1 FROM deadline_alerts WHERE deadline_id = ? AND alert_date = ?",
                            (d_id, today_str)
                        )
                        already_sent = await chk.fetchone()

                        if not already_sent:
                            if days_left == 0:
                                alert_title = "🚨 BUGUN OXIRGI MUDDAT (DEADLINE)!"
                                remain_text = "Bugun topshirish shart!"
                                prio = Priority.HIGH
                            elif days_left == 1:
                                alert_title = "⚠️ DEADLINE: ERTAGA!"
                                remain_text = "Topshirishga 1 kun qoldi"
                                prio = Priority.HIGH
                            else:
                                alert_title = f"⏳ DEADLINE YAQLASHMOQDA ({days_left} KUN)"
                                remain_text = f"Topshirishga {days_left} kun qoldi"
                                prio = Priority.NORMAL

                            details = {
                                "Fan": subject,
                                "Vazifa": title,
                                "Muddati": f"`{d_date_str}`",
                                "Qolgan vaqt": remain_text,
                                "Topshirilsa": f"`/donedeadline {d_id}`"
                            }

                            event_key = f"deadline:{d_id}:{today_str}"
                            await notification_service.send_event(
                                event_type="study_deadline",
                                title=alert_title,
                                details=details,
                                priority=prio,
                                event_key=event_key
                            )

                            await db.execute(
                                "INSERT OR IGNORE INTO deadline_alerts (deadline_id, alert_date) VALUES (?, ?)",
                                (d_id, today_str)
                            )
                            await db.commit()

                await db.close()

        except Exception as e:
            logger.error(f"Deadline worker xatosi: {e}")

        # Har 15 daqiqada tekshirib turadi
        await asyncio.sleep(900)


async def _handle_delete_deadline_callback(cq: dict):
    """Notification Bot 'Ha, o'chirish' (del_dl_<id>) inline tugmasi."""
    cq_id = cq["id"]
    cq_data = cq.get("data", "")
    msg = cq.get("message", {})
    msg_id = msg.get("message_id")
    chat_id = msg.get("chat", {}).get("id")

    dl_id_str = cq_data.replace("del_dl_", "")
    if not dl_id_str.isdigit():
        return

    dl_id = int(dl_id_str)
    subject = "Topshiriq"
    title = ""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT subject, title FROM study_deadlines WHERE id = ?", (dl_id,)
            ) as cur:
                r = await cur.fetchone()
                if r:
                    subject = r["subject"]
                    title = r["title"]

            await db.execute("DELETE FROM study_deadlines WHERE id = ?", (dl_id,))
            await db.commit()
    except Exception as dberr:
        logger.error(f"Deadline delete error: {dberr}")

    if title:
        try:
            await _sync_deadline_status(subject, title, "delete")
        except Exception:
            pass

    await notification_service.answer_callback_query(
        cq_id, text="Topshiriq muvaffaqiyatli o'chirildi! ✅"
    )

    if chat_id and msg_id:
        edit_text = (
            f"🗑 **DEADLINE RO'YXATDAN O'CHIRILDI!**\n\n"
            f"📚 **Fan:** {subject}\n"
            f"📝 **Topshiriq:** {title}\n\n"
            f"✅ Ushbu topshiriq faol deadlinelar ro'yxatidan muvaffaqiyatli o'chirildi."
        )
        await notification_service.edit_message_text(chat_id, msg_id, edit_text)
    logger.info(f"Deadline #{dl_id} inline tugma orqali o'chirildi.")


async def _handle_keep_deadline_callback(cq: dict):
    """Notification Bot 'Yo'q, qoldirish' (keep_dl_<id>) inline tugmasi."""
    cq_id = cq["id"]
    cq_data = cq.get("data", "")
    msg = cq.get("message", {})
    msg_id = msg.get("message_id")
    chat_id = msg.get("chat", {}).get("id")

    dl_id_str = cq_data.replace("keep_dl_", "")
    subject = "Topshiriq"
    title = ""
    if dl_id_str.isdigit():
        dl_id = int(dl_id_str)
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    "SELECT subject, title FROM study_deadlines WHERE id = ?", (dl_id,)
                ) as cur:
                    r = await cur.fetchone()
                    if r:
                        subject = r["subject"]
                        title = r["title"]
        except Exception:
            pass

        await notification_service.answer_callback_query(
            cq_id, text="Topshiriq ro'yxatda qoldirildi. ℹ️"
        )

        if chat_id and msg_id:
            edit_text = (
                f"📚 **DEADLINE RO'YXATDA QOLDIRILDI:**\n\n"
                f"📚 **Fan:** {subject}\n"
                f"📝 **Topshiriq:** {title}\n\n"
                f"ℹ️ Ushbu topshiriq faol deadlinelar ro'yxatida saqlab qolindi."
            )
            await notification_service.edit_message_text(chat_id, msg_id, edit_text)
        logger.info(f"Deadline #{dl_id} inline tugma orqali saqlab qolindi.")


def register_study_handlers(client):
    notification_bot_router.register_callback("del_dl_", _handle_delete_deadline_callback)
    notification_bot_router.register_callback("keep_dl_", _handle_keep_deadline_callback)
    notification_bot_router.start()

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(deadline_worker())
        else:
            loop.run_until_complete(deadline_worker())
    except Exception as e:
        logger.error(f"Study handlers initsializatsiya xatosi: {e}")

    @client.on(events.NewMessage(outgoing=True))
    async def study_router(event):
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # 1. Deadline qo'shish: /deadline YYYY-MM-DD <Fan> - <Topshiriq>
        if text.startswith("/deadline "):
            content = text[10:].strip()
            match = re.match(r"^(\d{4}-\d{2}-\d{2})\s+([^-]+)-\s*(.+)$", content)

            if not match:
                await event.reply(
                    "⚠️ Noto'g'ri format!\n"
                    "Namuna: `/deadline 2026-09-25 Iqtisodiyot - Oraliq nazorat topshirig'i`"
                )
                return

            due_date, subject, task_title = match.groups()
            subject = subject.strip()
            task_title = task_title.strip()

            try:
                datetime.strptime(due_date, "%Y-%m-%d")
            except ValueError:
                await event.reply("⚠️ Sana noto'g'ri kiritildi! Yil-Oy-Kun formatida bo'lsin: `2026-09-25`")
                return

            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO study_deadlines (user_id, subject, title, deadline_date) VALUES (?, ?, ?, ?)",
                (event.sender_id, subject, task_title, due_date),
            )
            await db.commit()
            d_id = cursor.lastrowid
            await db.close()

            synced = await _sync_deadline_create(subject, task_title, due_date)
            sync_note = "\n🔗 *PRINCE Dashboard taqvimiga qo'shildi*" if synced else ""
            await event.reply(
                f"📚 **Yangi deadline saqlandi (ID: `#{d_id}`)**\n\n"
                f"📖 Fan: **{subject}**\n"
                f"📝 Vazifa: {task_title}\n"
                f"📅 Muddat: `{due_date}`{sync_note}"
            )

        # 2. Barcha deadlinelar: /deadlines
        elif text == "/deadlines":
            today = datetime.now(TZ).date()
            db = await get_db()
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT id, subject, title, deadline_date, is_done
                FROM study_deadlines
                WHERE user_id = ? AND is_done = 0
                ORDER BY deadline_date ASC
                """,
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply("🎉 Hozircha kutilayotgan topshiriqlar yoki muddatlar yo'q!")
                return

            resp = "📚 **O'qish topshiriqlari va muddatlari (Deadlines):**\n\n"
            for row in rows:
                try:
                    target_date = datetime.strptime(row['deadline_date'], "%Y-%m-%d").date()
                    diff = (target_date - today).days
                    if diff < 0:
                        status_str = f"⚠️ Muddati o'tgan ({abs(diff)} kun avval)"
                    elif diff == 0:
                        status_str = "🚨 BUGUN!"
                    elif diff == 1:
                        status_str = "⏳ Ertaga!"
                    else:
                        status_str = f"⏳ {diff} kun qoldi"
                except Exception:
                    status_str = ""

                resp += (
                    f"📌 `#{row['id']}` **{row['subject']}**\n"
                    f"   └ Vazifa: {row['title']}\n"
                    f"   └ Muddat: `{row['deadline_date']}` ({status_str})\n\n"
                )

            resp += "Bajarilgan deb belgilash: `/donedeadline ID`\nO'chirish: `/deldeadline ID`"
            await event.reply(resp)

        # 3. Bajarilgan deb belgilash: /donedeadline <ID>
        elif text.startswith("/donedeadline "):
            arg = text[14:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ ID raqamini to'g'ri kiriting.\nMasalan: `/donedeadline 1`")
                return

            d_id = int(arg)
            db = await get_db()
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT subject, title FROM study_deadlines WHERE id = ? AND user_id = ?",
                (d_id, event.sender_id),
            ) as c_sel:
                drow = await c_sel.fetchone()
            cursor = await db.execute(
                "UPDATE study_deadlines SET is_done = 1 WHERE id = ? AND user_id = ?",
                (d_id, event.sender_id),
            )
            await db.commit()
            updated = cursor.rowcount
            await db.close()

            if updated > 0:
                if drow:
                    try:
                        await _sync_deadline_status(drow["subject"], drow["title"], "done")
                    except Exception:
                        pass
                await event.reply(f"✅ Topshiriq `#{d_id}` muvaffaqiyatli topshirildi deb belgilandi!")
            else:
                await event.reply(f"❌ `#{d_id}` raqamli faol topshiriq topilmadi.")

        # 4. O'chirish: /deldeadline <ID>
        elif text.startswith("/deldeadline "):
            arg = text[13:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ ID raqamini to'g'ri kiriting.\nMasalan: `/deldeadline 1`")
                return

            d_id = int(arg)
            db = await get_db()
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT subject, title FROM study_deadlines WHERE id = ? AND user_id = ?",
                (d_id, event.sender_id),
            ) as c_sel:
                drow = await c_sel.fetchone()
            cursor = await db.execute(
                "DELETE FROM study_deadlines WHERE id = ? AND user_id = ?",
                (d_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                if drow:
                    try:
                        await _sync_deadline_status(drow["subject"], drow["title"], "delete")
                    except Exception:
                        pass
                await event.reply(f"🗑 `#{d_id}` raqamli topshiriq o'chirildi.")
            else:
                await event.reply(f"❌ `#{d_id}` raqamli topshiriq topilmadi.")
