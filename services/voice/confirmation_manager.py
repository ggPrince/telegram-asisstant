import re
import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import aiosqlite
import config
from database.connection import get_db
from services.prince_bridge import get_prince_bridge

logger = logging.getLogger("ConfirmationManager")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))
TIMEOUT_SECONDS = getattr(config, "CONFIRMATION_TIMEOUT_SECONDS", 300)


def parse_confirmation_reply(text: str) -> bool | None:
    """
    Foydalanuvchi matnli javobining semantikasini aniqlaydi.
    Ha -> True, Yo'q -> False, Noaniq -> None
    """
    if not text:
        return None

    # 1. Apostroflarni standartlashtirish va kichik harflarga o'tkazish
    cleaned = re.sub(r"[ʻʼ'`‘]", "'", text.lower()).strip()

    # 2. So'zlarni ajratib olish (so'z ichidagi apostrof saqlanadi)
    tokens = re.findall(r"[a-zа-яё0-9']+", cleaned)
    if not tokens:
        return None

    first_word = tokens[0]
    full_cleaned = " ".join(tokens)

    # Ikkilanish yoki noaniq javoblar ("balki", "bilmadim", "keyin")
    hesitation_words = {"bilmadim", "balki", "keyin", "shubhali", "aniqmas"}
    if any(h in tokens for h in hesitation_words):
        return None

    affirmative_words = {
        "ha", "xa", "yes", "da", "да", "tasdiqlayman", "yubor", "jo'nat", 
        "jonat", "saqla", "yarat", "o'chir", "ochir", "albatta", "ok", "mayli"
    }
    negative_words = {
        "yo'q", "yoq", "no", "net", "нет", "bekor", "kerakmas", 
        "to'xtat", "rad", "otmena", "cancel"
    }

    if first_word in affirmative_words or full_cleaned in affirmative_words:
        return True
    if first_word in negative_words or full_cleaned in negative_words:
        return False

    return None


async def create_pending_confirmation(user_id: int, chat_id: int, action_type: str, payload: dict) -> int:
    """Yangi kutilayotgan tasdiqlash holatini bazaga yozadi."""
    now = datetime.now(TZ)
    expires_at = now + timedelta(seconds=TIMEOUT_SECONDS)

    expires_str = expires_at.strftime("%Y-%m-%d %H:%M:%S")
    created_str = now.strftime("%Y-%m-%d %H:%M:%S")
    payload_json = json.dumps(payload, ensure_ascii=False)

    db = await get_db()
    await db.execute(
        "UPDATE pending_confirmations SET status = 'CANCELLED' WHERE user_id = ? AND status = 'PENDING'",
        (user_id,)
    )
    cursor = await db.execute(
        """INSERT INTO pending_confirmations (user_id, chat_id, action_type, payload, status, created_at, expires_at)
           VALUES (?, ?, ?, ?, 'PENDING', ?, ?)""",
        (user_id, chat_id, action_type, payload_json, created_str, expires_str)
    )
    await db.commit()
    conf_id = cursor.lastrowid
    await db.close()
    return conf_id


async def get_active_confirmation(user_id: int) -> dict | None:
    """Foydalanuvchining ayni paytdagi faol tasdiqlash holatini oladi."""
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    db = await get_db()
    async with db.execute(
        """SELECT id, user_id, chat_id, action_type, payload, expires_at 
           FROM pending_confirmations 
           WHERE user_id = ? AND status = 'PENDING' AND expires_at > ?
           ORDER BY id DESC LIMIT 1""",
        (user_id, now_str)
    ) as cursor:
        row = await cursor.fetchone()

    await db.close()
    if not row:
        return None

    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "chat_id": row["chat_id"],
        "action_type": row["action_type"],
        "payload": json.loads(row["payload"]),
        "expires_at": row["expires_at"]
    }


async def close_confirmation(conf_id: int, status: str):
    """Holatni yopish (CONFIRMED, REJECTED, EXPIRED)."""
    db = await get_db()
    await db.execute("UPDATE pending_confirmations SET status = ? WHERE id = ?", (status, conf_id))
    await db.commit()
    await db.close()


async def execute_confirmed_action(client, action_type: str, payload: dict, user_id: int) -> str:
    """
    Foydalanuvchi tasdiqlaganidan so'ng tegishli servisni bajaradi.
    """
    db = await get_db()

    try:
        # 1. DEADLINE YARATISH
        if action_type == "DEADLINE_CREATE":
            subject = payload.get("subject") or "Umumiy"
            title = payload.get("title") or "Topshiriq"
            date_str = payload.get("date")

            cursor = await db.execute(
                "INSERT INTO study_deadlines (user_id, subject, title, deadline_date) VALUES (?, ?, ?, ?)",
                (user_id, subject, title, date_str)
            )
            await db.commit()
            d_id = cursor.lastrowid
            if get_prince_bridge().is_ready:
                await get_prince_bridge().create_task(
                    title=f"[{subject}] {title}",
                    priority="high",
                    due_at=f"{date_str}T09:00:00+05:00" if date_str else None,
                )
            return f"✅ **Deadline saqlandi!** (ID: `#{d_id}`)\n📖 Fan: **{subject}**\n📝 Vazifa: {title}\n📅 Muddat: `{date_str}`"

        # 2. DEADLINE O'CHIRISH
        elif action_type == "DEADLINE_DELETE":
            target_id = payload.get("target_id")
            if target_id:
                async with db.execute(
                    "SELECT subject, title FROM study_deadlines WHERE id = ? AND user_id = ?",
                    (target_id, user_id),
                ) as c_sel:
                    drow = await c_sel.fetchone()
                cursor = await db.execute(
                    "DELETE FROM study_deadlines WHERE id = ? AND user_id = ?",
                    (target_id, user_id)
                )
                await db.commit()
                if cursor.rowcount > 0:
                    if drow and get_prince_bridge().is_ready:
                        expected = f"[{drow['subject']}] {drow['title']}"
                        for ct in (await get_prince_bridge().list_tasks() or []):
                            if ct.get("title") == expected:
                                await get_prince_bridge().delete_task(ct["id"])
                                break
                    return f"🗑 Deadline `#{target_id}` butunlay o'chirildi."
            return "❌ O'chirish uchun deadline topilmadi."

        # 3. REMINDER YARATISH (Core reminder_worker dublikat himoyasi bilan)
        elif action_type == "REMINDER_CREATE":
            msg_text = payload.get("title") or "Eslatma"
            date_str = payload.get("date")
            time_str = payload.get("time") or "09:00:00"
            trigger_str = f"{date_str} {time_str}"
            now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
            iso_str = f"{date_str}T{time_str}+05:00"

            synced = await get_prince_bridge().create_reminder(msg_text, iso_str, channel="both")
            local_sent = 1 if synced else 0
            local_status = "SYNCED_CORE" if synced else "PENDING"

            cursor = await db.execute(
                """INSERT INTO reminders (user_id, chat_id, message, remind_at, is_sent, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user_id, user_id, msg_text, trigger_str, local_sent, local_status, now_str)
            )
            await db.commit()
            rem_id = cursor.lastrowid
            return f"⏰ **Eslatma saqlandi!** (ID: `#{rem_id}`)\n📅 Vaqti: `{trigger_str}`\n📝 Vazifa: {msg_text}"

        # 4. REMINDER O'CHIRISH
        elif action_type == "REMINDER_DELETE":
            target_id = payload.get("target_id")
            if target_id:
                async with db.execute(
                    "SELECT message FROM reminders WHERE id = ? AND user_id = ?",
                    (target_id, user_id),
                ) as c_sel:
                    rrow = await c_sel.fetchone()
                cursor = await db.execute(
                    "UPDATE reminders SET is_sent = 1, status = 'CANCELLED' WHERE id = ? AND user_id = ?",
                    (target_id, user_id)
                )
                await db.commit()
                if cursor.rowcount > 0:
                    if rrow and get_prince_bridge().is_ready:
                        for cr in (await get_prince_bridge().list_reminders(status="pending") or []):
                            if cr.get("message") == rrow["message"]:
                                await get_prince_bridge().update_reminder(cr["id"], status="cancelled")
                                break
                    return f"✅ Eslatma `#{target_id}` bekor qilindi."
            return "❌ Bekor qilish uchun eslatma topilmadi."

        # 5. NOTE YARATISH
        elif action_type == "NOTE_CREATE":
            content = payload.get("title") or ""
            cursor = await db.execute(
                "INSERT INTO notes (user_id, content) VALUES (?, ?)",
                (user_id, content)
            )
            await db.commit()
            note_id = cursor.lastrowid
            if get_prince_bridge().is_ready:
                await get_prince_bridge().create_note(content, tags=["telegram", "voice"])
            return f"✅ **Qayd saqlandi!** (ID: `#{note_id}`)\n📝 {content}"

        # 6. NOTE O'CHIRISH
        elif action_type == "NOTE_DELETE":
            target_id = payload.get("target_id")
            if target_id:
                async with db.execute(
                    "SELECT content FROM notes WHERE id = ? AND user_id = ?",
                    (target_id, user_id),
                ) as c_sel:
                    nrow = await c_sel.fetchone()
                cursor = await db.execute(
                    "DELETE FROM notes WHERE id = ? AND user_id = ?",
                    (target_id, user_id)
                )
                await db.commit()
                if cursor.rowcount > 0:
                    if nrow and get_prince_bridge().is_ready:
                        for cn in (await get_prince_bridge().list_notes() or []):
                            if cn.get("content") == nrow["content"]:
                                await get_prince_bridge().delete_note(cn["id"])
                                break
                    return f"🗑 Qayd `#{target_id}` o'chirildi."
            return "❌ O'chirish uchun qayd topilmadi."

        # 7. TELEGRAM XABAR YUBORISH
        elif action_type == "MESSAGE_SEND":
            target_chat_id = payload.get("recipient_id")
            text_to_send = payload.get("message_text")
            recipient_name = payload.get("recipient_name", "Foydalanuvchi")

            if not target_chat_id or not text_to_send:
                return "❌ Xabar yuborish parametrlarida kamchilik bor."

            await client.send_message(target_chat_id, text_to_send)
            return f"✅ **Xabar yuborildi!**\n👤 Qabul qiluvchi: **{recipient_name}**\n💬 Matn: {text_to_send}"

        return "⚠️ Noma'lum amal turi."

    except Exception as e:
        logger.error(f"Tasdiqlangan amalni bajarishda xatolik: {e}", exc_info=True)
        return f"⚠️ Amalni bajarishda xatolik yuz berdi: {str(e)}"

    finally:
        await db.close()
