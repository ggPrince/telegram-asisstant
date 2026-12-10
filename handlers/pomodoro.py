import os
import re
import time
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from telethon import events
from telethon.tl.types import User

import config
from database.connection import get_db
from services.notification_service import notification_service, Priority

logger = logging.getLogger("PomodoroHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
USER_NAME = getattr(config, 'USER_NAME', 'Ibrohimjon')

try:
    TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))
except Exception:
    from datetime import timezone
    TZ = timezone(timedelta(hours=5))

# Global Pomodoro holati
pomodoro_state = {
    "active": False,
    "task": None,
    "user_id": 0,
    "chat_id": 0,
    "status_msg_id": None,
    "work_minutes": 25,
    "break_minutes": 5,
    "total_rounds": 4,
    "current_round": 1,
    "phase": "IDLE",  # "WORK" | "BREAK" | "IDLE"
    "phase_start_time": 0,
    "phase_end_time": 0,
    "dnd_enabled": True,
    "dnd_replied_to": set(),
    "completed_focus_sec": 0,
    "start_timestamp_str": "",
}


DEFAULT_DND_TEMPLATE = (
    "Assalomu alaykum! Hozir muhim ish ustida diqqat rejimdaman (Pomodoro 🍅).\n"
    "Soat {time} da tanaffusga chiqib, sizga albatta javob yozaman."
)

async def init_pomodoro_db():
    """Pomodoro statistikasi va sozlamalari uchun jadvallar yaratadi."""
    db = await get_db()
    await db.execute("""
        CREATE TABLE IF NOT EXISTS pomodoro_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            start_time TEXT,
            end_time TEXT,
            work_minutes INTEGER,
            break_minutes INTEGER,
            completed_rounds INTEGER,
            total_rounds INTEGER,
            total_focus_minutes INTEGER,
            status TEXT
        )
    """)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS pomodoro_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    await db.commit()
    await db.close()

async def get_dnd_template() -> str:
    """DB dan saqlangan DND shablonini oladi yoki standart shablonni qaytaradi."""
    try:
        db = await get_db()
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pomodoro_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        async with db.execute("SELECT value FROM pomodoro_settings WHERE key = 'dnd_message'") as cur:
            row = await cur.fetchone()
            if row and row["value"]:
                await db.close()
                return row["value"]
        await db.close()
    except Exception as e:
        logger.error(f"DND template o'qishda xatolik: {e}")
    return DEFAULT_DND_TEMPLATE

async def set_dnd_template(new_template: str) -> bool:
    """DB ga yangi DND shablonini saqlaydi."""
    try:
        db = await get_db()
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pomodoro_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute("INSERT OR REPLACE INTO pomodoro_settings (key, value) VALUES ('dnd_message', ?)", (new_template,))
        await db.commit()
        await db.close()
        return True
    except Exception as e:
        logger.error(f"DND template saqlashda xatolik: {e}")
        return False

async def reset_dnd_template() -> bool:
    """DND shablonini standart holatga qaytaradi."""
    try:
        db = await get_db()
        await db.execute("DELETE FROM pomodoro_settings WHERE key = 'dnd_message'")
        await db.commit()
        await db.close()
        return True
    except Exception as e:
        logger.error(f"DND template reset qilishda xatolik: {e}")
        return False



def make_progress_bar(elapsed_sec: int, total_sec: int, bar_len: int = 10) -> str:
    """Vizual progress bar yaratadi."""
    pct = min(1.0, max(0.0, elapsed_sec / total_sec)) if total_sec > 0 else 1.0
    filled = int(round(bar_len * pct))
    bar = "█" * filled + "░" * (bar_len - filled)
    el_min = elapsed_sec // 60
    tot_min = total_sec // 60
    return f"[{bar}] {el_min}/{tot_min} daq ({int(pct * 100)}%)"


async def pomodoro_runner(client):
    """Pomodoro sikllarini boshqaruvchi asosiy asinxron jarayon."""
    global pomodoro_state
    user_id = pomodoro_state["user_id"]
    chat_id = pomodoro_state["chat_id"]
    work_sec = pomodoro_state["work_minutes"] * 60
    break_sec = pomodoro_state["break_minutes"] * 60
    total_rounds = pomodoro_state["total_rounds"]

    pomodoro_state["start_timestamp_str"] = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

    try:
        for round_idx in range(1, total_rounds + 1):
            if not pomodoro_state["active"]:
                break

            pomodoro_state["current_round"] = round_idx

            # -------------------------------------------------------------
            # 1. ISH BOSQICHI (WORK PHASE)
            # -------------------------------------------------------------
            pomodoro_state["phase"] = "WORK"
            pomodoro_state["phase_start_time"] = time.time()
            pomodoro_state["phase_end_time"] = time.time() + work_sec
            end_time_str = datetime.fromtimestamp(pomodoro_state["phase_end_time"], TZ).strftime("%H:%M")

            # Notification Bot signali
            await notification_service.send(
                f"🍅 **POMODORO BOSHLANDI! (Raund #{round_idx}/{total_rounds})**\n\n"
                f"📌 **Fokus vaqti:** `{pomodoro_state['work_minutes']} daqiqa`\n"
                f"⏰ **Tugash vaqti:** `{end_time_str}`\n\n"
                f"Barcha chalg'ituvchi narsalarni chetga surib, to'liq ishga kirishing!",
                priority=Priority.HIGH
            )

            # Ish vaqti davomida progress bar yangilash
            while pomodoro_state["active"] and time.time() < pomodoro_state["phase_end_time"]:
                elapsed = int(time.time() - pomodoro_state["phase_start_time"])
                remaining = max(0, int(pomodoro_state["phase_end_time"] - time.time()))
                rem_min = remaining // 60
                rem_sec = remaining % 60
                bar = make_progress_bar(elapsed, work_sec)

                dnd_badge = "🔕 *DND Avto-Javob: YOQILGAN*" if pomodoro_state["dnd_enabled"] else "🔔 *DND: O'chirilgan*"

                text = (
                    f"🍅 **POMODORO #{round_idx}/{total_rounds} — ISH VAQTI**\n\n"
                    f"{bar}\n"
                    f"⏳ **Qolgan vaqt:** `{rem_min:02d}:{rem_sec:02d}` (Tugash: `{end_time_str}`)\n"
                    f"{dnd_badge}\n\n"
                    f"🛑 *To'xtatish uchun:* `/pomostop`"
                )

                if pomodoro_state["status_msg_id"]:
                    try:
                        await client.edit_message(chat_id, pomodoro_state["status_msg_id"], text)
                    except Exception:
                        pass

                # Har 30 soniyada bir yangilash (Telegram Flood cheklovlaridan saqlanish uchun)
                await asyncio.sleep(min(30, remaining) if remaining > 0 else 1)

            if not pomodoro_state["active"]:
                break

            pomodoro_state["completed_focus_sec"] += work_sec

            # -------------------------------------------------------------
            # 2. DAM OLISH BOSQICHI (BREAK PHASE)
            # -------------------------------------------------------------
            is_last_round = (round_idx == total_rounds)
            if is_last_round:
                break

            pomodoro_state["phase"] = "BREAK"
            pomodoro_state["phase_start_time"] = time.time()
            pomodoro_state["phase_end_time"] = time.time() + break_sec
            break_end_time = datetime.fromtimestamp(pomodoro_state["phase_end_time"], TZ).strftime("%H:%M")

            # Notification Bot orqali ogohlantirish
            await notification_service.send(
                f"☕️ **ISH VAQTI TUGADI! (Raund #{round_idx} yakunlandi)**\n\n"
                f"🧘‍♂️ **Tanaffus vaqti:** `{pomodoro_state['break_minutes']} daqiqa`\n"
                f"⏰ **Tugash vaqti:** `{break_end_time}`\n\n"
                f"Ko'zingizni ekrandan uzing, suv iching, bir oz harakat qiling va dam oling!",
                priority=Priority.HIGH
            )

            while pomodoro_state["active"] and time.time() < pomodoro_state["phase_end_time"]:
                elapsed = int(time.time() - pomodoro_state["phase_start_time"])
                remaining = max(0, int(pomodoro_state["phase_end_time"] - time.time()))
                rem_min = remaining // 60
                rem_sec = remaining % 60
                bar = make_progress_bar(elapsed, break_sec)

                text = (
                    f"☕️ **POMODORO #{round_idx}/{total_rounds} — DAM OLISH VAQTI**\n\n"
                    f"{bar}\n"
                    f"⏳ **Qolgan tanaffus:** `{rem_min:02d}:{rem_sec:02d}` (Tugash: `{break_end_time}`)\n\n"
                    f"🛑 *To'xtatish uchun:* `/pomostop`"
                )

                if pomodoro_state["status_msg_id"]:
                    try:
                        await client.edit_message(chat_id, pomodoro_state["status_msg_id"], text)
                    except Exception:
                        pass

                await asyncio.sleep(min(30, remaining) if remaining > 0 else 1)

        # -------------------------------------------------------------
        # 3. YAKUNIY G'ALABA (ALL ROUNDS COMPLETED)
        # -------------------------------------------------------------
        if pomodoro_state["active"]:
            total_focus_min = pomodoro_state["completed_focus_sec"] // 60
            now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

            # Notification Bot xabari
            await notification_service.send(
                f"🎉 **TABRIKLAYMAN! BARCHA POMODORO RAUNDLARI YAKUNLANDI!**\n\n"
                f"🏆 **Bajarilgan raundlar:** `{total_rounds}/{total_rounds}`\n"
                f"⏱ **Toza fokus vaqti:** `{total_focus_min} daqiqa`\n\n"
                f"Siz bugun juda ajoyib intizom va mahsuldorlik ko'rsatdingiz!",
                priority=Priority.HIGH
            )

            # Saqlangan xabarlardagi xabarni yangilash
            if pomodoro_state["status_msg_id"]:
                try:
                    await client.edit_message(
                        chat_id, pomodoro_state["status_msg_id"],
                        f"🎉 **POMODORO MUVAFFAQIYATLI YAKUNLANDI!**\n\n"
                        f"🏆 **Bajarilgan raundlar:** `{total_rounds}/{total_rounds}`\n"
                        f"⏱ **Jami diqqat vaqti:** `{total_focus_min} daqiqa`\n"
                        f"📅 **Sana:** `{now_str[:16]}`\n\n"
                        f"Yangi seans boshlash: `/pomodoro`"
                    )
                except Exception:
                    pass

            # Bazaga yozish
            try:
                db = await get_db()
                await db.execute("""
                    INSERT INTO pomodoro_sessions 
                    (user_id, start_time, end_time, work_minutes, break_minutes, completed_rounds, total_rounds, total_focus_minutes, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED')
                """, (
                    user_id, pomodoro_state["start_timestamp_str"], now_str,
                    pomodoro_state["work_minutes"], pomodoro_state["break_minutes"],
                    total_rounds, total_rounds, total_focus_min
                ))
                await db.commit()
                await db.close()
            except Exception as e:
                logger.error(f"Pomodoro sessiyasini bazaga yozishda xatolik: {e}")

    except asyncio.CancelledError:
        logger.info("Pomodoro runner bekor qilindi.")
    except Exception as e:
        logger.error(f"Pomodoro runnerda kutilmagan xatolik: {e}", exc_info=True)
    finally:
        pomodoro_state["active"] = False
        pomodoro_state["phase"] = "IDLE"
        pomodoro_state["task"] = None


async def start_pomodoro(client, sender_id: int, chat_id: int, work_min: int, break_min: int, rounds: int = 4, dnd: bool = True) -> str:
    """Yangi pomodoro seansini boshlaydi."""
    global pomodoro_state

    if pomodoro_state["active"]:
        return "⚠️ Hozirda faol Pomodoro seansi mavjud! To'xtatish uchun `/pomostop` deb yozing."

    await init_pomodoro_db()

    work_min = max(1, min(180, work_min))
    break_min = max(1, min(60, break_min))
    rounds = max(1, min(12, rounds))

    pomodoro_state["active"] = True
    pomodoro_state["user_id"] = sender_id
    pomodoro_state["chat_id"] = chat_id
    pomodoro_state["work_minutes"] = work_min
    pomodoro_state["break_minutes"] = break_min
    pomodoro_state["total_rounds"] = rounds
    pomodoro_state["current_round"] = 1
    pomodoro_state["phase"] = "WORK"
    pomodoro_state["dnd_enabled"] = dnd
    pomodoro_state["dnd_replied_to"] = set()
    pomodoro_state["completed_focus_sec"] = 0

    init_text = (
        f"🍅 **POMODORO TIZIMI ISHGA TUSHDI!**\n\n"
        f"⏱ **Fokus vaqti:** `{work_min} daqiqa`\n"
        f"☕️ **Tanaffus:** `{break_min} daqiqa`\n"
        f"🔄 **Raundlar soni:** `{rounds} ta`\n"
        f"🔕 **DND Fokus Avto-Javob:** `{'YOQILGAN' if dnd else 'O‘CHIRILGAN'}`\n\n"
        f"Taymer boshlanmoqda..."
    )

    status_msg = await client.send_message(chat_id, init_text)
    pomodoro_state["status_msg_id"] = status_msg.id

    # Asinxron jarayonni ishga tushirish
    pomodoro_state["task"] = asyncio.create_task(pomodoro_runner(client))
    return "OK"


async def stop_pomodoro(client) -> str:
    """Faol pomodoroni to'xtatadi va qilingan ishni bazaga saqlaydi."""
    global pomodoro_state

    if not pomodoro_state["active"]:
        return "ℹ️ Ayni paytda faol Pomodoro seansi yo'q."

    pomodoro_state["active"] = False
    task = pomodoro_state["task"]
    if task and not task.done():
        task.cancel()

    user_id = pomodoro_state["user_id"]
    completed_min = pomodoro_state["completed_focus_sec"] // 60
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

    # Bazaga yozish
    try:
        db = await get_db()
        await db.execute("""
            INSERT INTO pomodoro_sessions 
            (user_id, start_time, end_time, work_minutes, break_minutes, completed_rounds, total_rounds, total_focus_minutes, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'CANCELLED')
        """, (
            user_id, pomodoro_state["start_timestamp_str"], now_str,
            pomodoro_state["work_minutes"], pomodoro_state["break_minutes"],
            pomodoro_state["current_round"] - 1, pomodoro_state["total_rounds"], completed_min
        ))
        await db.commit()
        await db.close()
    except Exception:
        pass

    # Xabarni tahrirlash
    if pomodoro_state["status_msg_id"] and pomodoro_state["chat_id"]:
        try:
            await client.edit_message(
                pomodoro_state["chat_id"], pomodoro_state["status_msg_id"],
                f"🛑 **POMODORO SEANSI TO'XTATILDI.**\n\n"
                f"⏱ Bajarilgan toza fokus: `{completed_min} daqiqa`\n"
                f"Qayta boshlash: `/pomodoro`"
            )
        except Exception:
            pass

    pomodoro_state["phase"] = "IDLE"
    pomodoro_state["task"] = None
    return f"🛑 Pomodoro to'xtatildi. Bajarilgan fokus: **{completed_min} daqiqa**."


async def get_pomodoro_stats(user_id: int) -> str:
    """Bugungi va umumiy pomodoro statistikasini chiqaradi."""
    await init_pomodoro_db()
    today_str = datetime.now(TZ).strftime("%Y-%m-%d")
    db = await get_db()

    # Bugungi statistika
    async with db.execute("""
        SELECT COUNT(*) as cnt, COALESCE(SUM(total_focus_minutes), 0) as total_mins
        FROM pomodoro_sessions
        WHERE user_id = ? AND start_time LIKE ?
    """, (user_id, f"{today_str}%")) as cur:
        today_row = await cur.fetchone()

    # Barcha vaqt bo'yicha
    async with db.execute("""
        SELECT COUNT(*) as cnt, COALESCE(SUM(total_focus_minutes), 0) as total_mins
        FROM pomodoro_sessions
        WHERE user_id = ?
    """, (user_id,)) as cur:
        all_row = await cur.fetchone()

    await db.close()

    today_cnt = today_row["cnt"] if today_row else 0
    today_mins = today_row["total_mins"] if today_row else 0
    today_hours = round(today_mins / 60, 1)

    all_cnt = all_row["cnt"] if all_row else 0
    all_mins = all_row["total_mins"] if all_row else 0
    all_hours = round(all_mins / 60, 1)

    return (
        f"📊 **POMODORO FOKUS STATISTIKASI:**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📅 **Bugun ({today_str}):**\n"
        f"• Seanslar soni: **{today_cnt} ta**\n"
        f"• Jami fokus vaqti: **{today_mins} daqiqa** (~{today_hours} soat)\n\n"
        f"🏆 **Barcha vaqtlar bo'yicha:**\n"
        f"• Jami seanslar: **{all_cnt} ta**\n"
        f"• Umumiy diqqat: **{all_mins} daqiqa** (~{all_hours} soat)\n\n"
        f"Yangi fokus seansi: `/pomodoro 60/10`"
    )


def register_pomodoro_handlers(client):
    """Pomodoro komandalari va DND listenerini ro'yxatdan o'tkazadi."""

    # 1. ASOSIY /pomodoro KOMANDASI
    @client.on(events.NewMessage(pattern=r'^/pomodoro(?:\s+(.*))?$'))
    async def pomodoro_cmd_handler(event):

        if event.sender_id != OWNER_ID and not event.out:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()

        # Stop buyrug'i
        if raw_args.lower() in ["stop", "cancel", "to'xtat", "toxtat"]:
            res = await stop_pomodoro(client)
            await event.reply(res)
            return

        # Stat buyrug'i
        if raw_args.lower() in ["stat", "stats", "statistika"]:
            res = await get_pomodoro_stats(event.sender_id)
            await event.reply(res)
            return

        # DND sozlamasi
        if raw_args.lower().startswith("dnd"):
            sub = raw_args[3:].strip()
            # 1. /pomodoro dnd msg ...
            if sub.lower().startswith("msg") or sub.lower().startswith("message"):
                msg_body = sub[3:].strip() if sub.lower().startswith("msg") else sub[7:].strip()
                if not msg_body:
                    current_tmpl = await get_dnd_template()
                    help_dnd = (
                        f"📝 **Hozirgi Pomodoro DND avto-javob matni:**\n\n"
                        f"\"{current_tmpl}\"\n\n"
                        f"⚙️ **O'zgartirish uchun:**\n"
                        f"`/pomodoro dnd msg <yangi matn>`\n\n"
                        f"🔄 **Standart holatga qaytarish:**\n"
                        f"`/pomodoro dnd msg reset`\n\n"
                        f"💡 _Foydali teglar:_ `{{time}}` (tugash vaqti), `{{name}}` (suhbatdosh ismi)"
                    )
                    await event.reply(help_dnd)
                    return
                
                if msg_body.lower() in ["reset", "standart", "default"]:
                    await reset_dnd_template()
                    await event.reply(
                        f"✅ **Pomodoro DND matni standart holatga qaytarildi:**\n\n"
                        f"\"{DEFAULT_DND_TEMPLATE}\""
                    )
                    return

                await set_dnd_template(msg_body)
                await event.reply(
                    f"✅ **Pomodoro DND avto-javob matni muvaffaqiyatli saqlandi!**\n\n"
                    f"📌 **Yangi shablon:**\n\"{msg_body}\"\n\n"
                    f"💡 _Fokus vaqtida shaxsiyga yozgan barcha suhbatdoshlarga ushbu matn avtomatik yuboriladi._"
                )
                return

            # 2. /pomodoro dnd on / off
            if sub.lower() in ["off", "ochir", "yoq", "0", "false"]:
                pomodoro_state["dnd_enabled"] = False
                await event.reply("🔕 Pomodoro DND avto-javobi **o'chirildi**.")
            elif sub.lower() in ["on", "yoqish", "ishla", "1", "true"]:
                pomodoro_state["dnd_enabled"] = True
                await event.reply("🔔 Pomodoro DND avto-javobi **yoqildi**.")
            else:
                current_tmpl = await get_dnd_template()
                dnd_status_str = "YOQILGAN 🔔" if pomodoro_state["dnd_enabled"] else "O'CHIRILGAN 🔕"
                await event.reply(
                    f"🔕 **Pomodoro DND (Do Not Disturb) Sozlamalari:**\n\n"
                    f"• Holat: **{dnd_status_str}**\n"
                    f"• Hozirgi javob matni:\n\"{current_tmpl}\"\n\n"
                    f"Buyruqlar:\n"
                    f"• `/pomodoro dnd on` — Avto-javobni yoqish\n"
                    f"• `/pomodoro dnd off` — Avto-javobni o'chirish\n"
                    f"• `/pomodoro dnd msg <matn>` — Javob matnini o'zgartirish\n"
                    f"• `/pomodoro dnd msg reset` — Standart matnga qaytarish"
                )
            return

        # Parametrlarni ajratib olish (standart: 25 ish, 5 dam, 4 raund)
        work_m = 25
        break_m = 5
        rounds = 4

        if raw_args:
            # Format 1: 60/10 yoki 60/10 4
            m1 = re.match(r'^(\d{1,3})\s*[\/]\s*(\d{1,3})(?:\s+(\d{1,2}))?', raw_args)
            # Format 2: 60 10 yoki 60 10 4
            m2 = re.match(r'^(\d{1,3})\s+(\d{1,3})(?:\s+(\d{1,2}))?', raw_args)

            if m1:
                work_m = int(m1.group(1))
                break_m = int(m1.group(2))
                if m1.group(3):
                    rounds = int(m1.group(3))
            elif m2:
                work_m = int(m2.group(1))
                break_m = int(m2.group(2))
                if m2.group(3):
                    rounds = int(m2.group(3))
            elif raw_args.isdigit():
                work_m = int(raw_args)
                break_m = max(1, work_m // 5)
            else:
                help_text = (
                    "🍅 **POMODORO METODIKASI (Professional Tizim):**\n\n"
                    "Foydalanish:\n"
                    "• `/pomodoro 60/10` — 60 daqiqa ish, 10 daqiqa dam (4 raund)\n"
                    "• `/pomodoro 60 10` — 60 daqiqa ish, 10 daqiqa dam\n"
                    "• `/pomodoro 45/15 3` — 45 daqiqa ish, 15 daqiqa dam, 3 ta raund\n"
                    "• `/pomodoro` — Standart rejim (25/5, 4 raund)\n"
                    "• `/pomostop` — Faol pomodoroni to'xtatish\n"
                    "• `/pomostatus` — Hozirgi holat va qolgan vaqt\n"
                    "• `/pomostat` — Fokus vaqti statistikasi\n"
                    "• `/pomodoro dnd on` / `off` — DND avto-javobini yoqish/o'chirish\n"
                    "• `/pomodoro dnd msg <matn>` — DND avto-javob matnini sozlash\n"
                    "• `/pomodoro dnd msg reset` — DND matnini standartga qaytarish"
                )
                await event.reply(help_text)
                return

        # Pomodoro boshlash
        await start_pomodoro(
            client,
            sender_id=event.sender_id,
            chat_id=event.chat_id,
            work_min=work_m,
            break_min=break_m,
            rounds=rounds,
            dnd=pomodoro_state["dnd_enabled"]
        )

    # 2. /pomostop KOMANDASI
    @client.on(events.NewMessage(pattern=r'^/pomostop(?:\s+(.*))?$'))
    async def pomostop_cmd_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return
        res = await stop_pomodoro(client)
        await event.reply(res)

    # 3. /pomostatus YOKI /pomo KOMANDASI
    @client.on(events.NewMessage(pattern=r'^/(?:pomostatus|pomo)$'))
    async def pomostatus_cmd_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return
        if not pomodoro_state["active"]:
            await event.reply("ℹ️ Hozirda faol Pomodoro seansi yo'q.\nBoshlash uchun: `/pomodoro 60/10`")
            return

        rem_sec = max(0, int(pomodoro_state["phase_end_time"] - time.time()))
        rem_min = rem_sec // 60
        sec = rem_sec % 60
        phase_label = "Fokus (Ish vaqti) 🍅" if pomodoro_state["phase"] == "WORK" else "Tanaffus (Dam olish) ☕️"
        end_time_str = datetime.fromtimestamp(pomodoro_state["phase_end_time"], TZ).strftime("%H:%M")

        await event.reply(
            f"🍅 **Joriy Pomodoro Holati:**\n\n"
            f"📌 Bosqich: **{phase_label}**\n"
            f"🔄 Raund: **#{pomodoro_state['current_round']}/{pomodoro_state['total_rounds']}**\n"
            f"⏳ Qolgan vaqt: `{rem_min:02d}:{sec:02d}` (Tugash: `{end_time_str}`)\n"
            f"🔕 DND Avto-Javob: `{'YOQILGAN' if pomodoro_state['dnd_enabled'] else 'O‘CHIRILGAN'}`\n\n"
            f"To'xtatish uchun: `/pomostop`"
        )

    # 4. /pomostat KOMANDASI
    @client.on(events.NewMessage(pattern=r'^/pomostat$'))
    async def pomostat_cmd_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return
        res = await get_pomodoro_stats(event.sender_id)
        await event.reply(res)

    # 5. /pomodnd TO'G'RIDAN-TO'G'RI KOMANDASI
    @client.on(events.NewMessage(pattern=r'^/pomodnd(?:\s+(.*))?$'))
    async def pomodnd_cmd_handler(event):

        if event.sender_id != OWNER_ID and not event.out:
            return
        raw_args = (event.pattern_match.group(1) or "").strip()
        # Proxy to pomodoro dnd logic
        event.pattern_match = re.match(r'^/pomodoro\s+(.*)', f"/pomodoro dnd {raw_args}")
        await pomodoro_cmd_handler(event)

    # 6. DND AVTO-JAVOB LISTENERI (Faqat Ish vaqtida, shaxsiy chatlarda)
    @client.on(events.NewMessage(incoming=True))
    async def pomodoro_dnd_listener(event):
        if not pomodoro_state["active"] or pomodoro_state["phase"] != "WORK" or not pomodoro_state["dnd_enabled"]:
            return

        if not event.is_private:
            return

        chat = await event.get_chat()
        if not isinstance(chat, User) or getattr(chat, 'bot', False) or chat.id == OWNER_ID:
            return

        # Har bir odamga faqat 1 marta avto-javob
        if chat.id in pomodoro_state["dnd_replied_to"]:
            return

        pomodoro_state["dnd_replied_to"].add(chat.id)
        end_dt = datetime.fromtimestamp(pomodoro_state["phase_end_time"], TZ).strftime("%H:%M")
        first_name = (chat.first_name or "").strip() or "Do'stim"

        tmpl = await get_dnd_template()
        reply_text = (
            tmpl.replace("{time}", end_dt)
                .replace("{end_time}", end_dt)
                .replace("{name}", first_name)
        )

        try:
            await event.reply(reply_text)
            logger.info(f"Pomodoro DND avto-javobi yuborildi: {chat.id}")
        except Exception as e:
            logger.error(f"Pomodoro DND xatosi: {e}")

