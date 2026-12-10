import asyncio
import html
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiosqlite
from telethon import events
from telethon.errors import (
    FloodWaitError,
    PeerIdInvalidError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.contacts import (
    AddContactRequest,
    DeleteContactsRequest,
    GetContactsRequest,
)
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import User
from telethon.utils import get_input_user

import config
from database.connection import DB_PATH
from services.notification_service import Priority, notification_service

logger = logging.getLogger("ContactMutual")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))

# Fon kuzatuv oralig'i (sekund) — 5 daqiqa
WATCH_INTERVAL_SECONDS = 300

# /checkcontact va fon kuzatuvi bir vaqtda to'qnashmasligi uchun
_contact_lock = asyncio.Lock()
_temp_checking_ids: set[int] = set()


async def init_contact_mutual_db():
    """Kontakt mutual holati snapshotlari va kuzatuv sozlamalari jadvalini yaratish."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS contact_mutual_snapshots (
                user_id INTEGER PRIMARY KEY,
                display_name TEXT,
                username TEXT,
                is_mutual INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS contact_watcher_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        await db.execute(
            "INSERT OR IGNORE INTO contact_watcher_meta (key, value) VALUES ('enabled', '1')"
        )
        await db.execute(
            "INSERT OR IGNORE INTO contact_watcher_meta (key, value) VALUES ('initialized', '0')"
        )
        await db.commit()


async def get_meta(key: str, default: str = "") -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM contact_watcher_meta WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else default


async def set_meta(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO contact_watcher_meta (key, value) VALUES (?, ?)",
            (key, value),
        )
        await db.commit()


def format_display_name(user: User) -> str:
    full = f"{user.first_name or ''} {user.last_name or ''}".strip()
    if full:
        return full
    if user.username:
        return f"@{user.username}"
    return f"ID: {user.id}"


def format_user_html(user_id: int, name: str, username: str = "") -> str:
    safe_name = html.escape(name or f"ID: {user_id}")
    link = f'<a href="tg://user?id={user_id}">{safe_name}</a>'
    if username:
        safe_u = html.escape(username.lstrip("@"))
        return f"{link} (@{safe_u})"
    return f"{link} (<code>{user_id}</code>)"


async def fetch_current_contacts(client) -> dict[int, dict]:
    """Telegram serveridan barcha joriy kontaktlarni va ularning mutual holatini olish."""
    res = await client(GetContactsRequest(hash=0))
    if not hasattr(res, "contacts") or not hasattr(res, "users"):
        return {}

    users_map = {u.id: u for u in res.users if isinstance(u, User)}
    contacts_data: dict[int, dict] = {}

    for c in res.contacts:
        uid = c.user_id
        if uid in _temp_checking_ids:
            continue
        user = users_map.get(uid)
        if not user:
            continue
        if getattr(user, "bot", False) or getattr(user, "deleted", False) or getattr(user, "is_self", False):
            continue

        is_mutual = bool(getattr(c, "mutual", False))
        contacts_data[uid] = {
            "name": format_display_name(user),
            "username": user.username or "",
            "is_mutual": is_mutual,
        }

    return contacts_data


async def send_long_html(client, target_chat, status_msg, text: str):
    """4096 belgidan uzun HTML matnlarni xavfsiz qismlarga bo'lib yuborish."""
    max_len = 3850
    if len(text) <= max_len:
        if status_msg is not None:
            await status_msg.edit(text, parse_mode="html")
        else:
            await client.send_message(target_chat, text, parse_mode="html")
        return

    lines = text.split("\n")
    chunks = []
    current = []
    current_len = 0

    for line in lines:
        add_len = len(line) + 1
        if current and current_len + add_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += add_len

    if current:
        chunks.append("\n".join(current))

    for idx, chunk in enumerate(chunks):
        if idx == 0 and status_msg is not None:
            await status_msg.edit(chunk, parse_mode="html")
        else:
            await client.send_message(target_chat, chunk, parse_mode="html")
            await asyncio.sleep(0.4)


async def sync_contacts_and_notify(client, notify: bool = True) -> dict:
    """
    Kontaktlarning mutual holatini bazadagi snapshot bilan solishtiradi.
    Faqat 1 -> 0 (sizni o'chirdi) va 0 -> 1 (sizni qo'shdi) o'zgarishlarida
    Notification Bot orqali xabar beradi. Profil rasmi/ismi/bio kuzatilmaydi.
    """
    async with _contact_lock:
        current = await fetch_current_contacts(client)
        now_str = datetime.now(TZ).strftime("%d.%m.%Y, %H:%M")

        initialized = await get_meta("initialized", "0")

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT user_id, display_name, username, is_mutual FROM contact_mutual_snapshots"
            ) as cursor:
                rows = await cursor.fetchall()

            prev_map = {row["user_id"]: dict(row) for row in rows}

            # Vaqtinchalik API uzilishidan himoya (agar oldin 10+ kontakt bo'lib, birdan 0 kelsa)
            if len(prev_map) >= 10 and len(current) == 0:
                logger.warning("ContactWatcher: API bo'sh ro'yxat qaytardi, sikl o'tkazib yuborildi.")
                return {"skipped": True, "added": [], "removed": [], "total": len(prev_map)}

            added_me = []
            removed_me = []

            if initialized != "1":
                # Birinchi marta ishga tushganda jim bazaga yozib qo'yish (spam qilmaslik)
                await db.execute("DELETE FROM contact_mutual_snapshots")
                for uid, info in current.items():
                    await db.execute(
                        """
                        INSERT INTO contact_mutual_snapshots (user_id, display_name, username, is_mutual, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (uid, info["name"], info["username"], 1 if info["is_mutual"] else 0, now_str),
                    )
                await db.execute(
                    "INSERT OR REPLACE INTO contact_watcher_meta (key, value) VALUES ('initialized', '1')"
                )
                await db.execute(
                    "INSERT OR REPLACE INTO contact_watcher_meta (key, value) VALUES ('last_check', ?)",
                    (now_str,),
                )
                await db.commit()
                mutual_cnt = sum(1 for v in current.values() if v["is_mutual"])
                logger.info(
                    f"ContactWatcher: Boshlang'ich snapshot saqlandi ({len(current)} ta kontakt, {mutual_cnt} ta o'zaro)."
                )
                return {
                    "initialized_now": True,
                    "added": [],
                    "removed": [],
                    "total": len(current),
                    "mutual": mutual_cnt,
                }

            # O'zgarishlarni aniqlash (faqat mutual_contact o'zgarishi!)
            for uid, info in current.items():
                curr_m = 1 if info["is_mutual"] else 0
                if uid in prev_map:
                    prev_m = int(prev_map[uid]["is_mutual"])
                    if prev_m == 1 and curr_m == 0:
                        removed_me.append((uid, info))
                    elif prev_m == 0 and curr_m == 1:
                        added_me.append((uid, info))

                # Snapshotni yangilash
                await db.execute(
                    """
                    INSERT OR REPLACE INTO contact_mutual_snapshots (user_id, display_name, username, is_mutual, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (uid, info["name"], info["username"], curr_m, now_str),
                )

            # Siz o'chirgan yoki profili o'chgan kontaktlarni bazadan jim olib tashlash
            stale_ids = [uid for uid in prev_map if uid not in current]
            for uid in stale_ids:
                await db.execute(
                    "DELETE FROM contact_mutual_snapshots WHERE user_id = ?", (uid,)
                )

            await db.execute(
                "INSERT OR REPLACE INTO contact_watcher_meta (key, value) VALUES ('last_check', ?)",
                (now_str,),
            )
            await db.commit()

    # Bildirishnomalarni yuborish (lock tashqarisida)
    if notify and notification_service.is_configured():
        minute_bucket = int(time.time() // 60)

        for uid, info in removed_me:
            uname_str = f"@{html.escape(info['username'])}" if info["username"] else "username yo'q"
            safe_name = html.escape(info["name"])
            msg = (
                "❌ <b>KONTAKT O'ZGARISHI (O'CHIRILDI)</b>\n\n"
                f"👤 <b>Foydalanuvchi:</b> <a href=\"tg://user?id={uid}\">{safe_name}</a>\n"
                f"🔗 <b>Username:</b> {uname_str}\n"
                f"🆔 <b>ID:</b> <code>{uid}</code>\n"
                "📌 <b>Holat:</b> Sizni o'z kontaktlaridan o'chirib tashladi.\n"
                f"⏰ <b>Vaqt:</b> <code>{now_str}</code>"
            )
            await notification_service.send(
                msg,
                priority=Priority.HIGH,
                parse_mode="HTML",
                event_key=f"cm_del_{uid}_{minute_bucket}",
            )
            await asyncio.sleep(0.5)

        for uid, info in added_me:
            uname_str = f"@{html.escape(info['username'])}" if info["username"] else "username yo'q"
            safe_name = html.escape(info["name"])
            msg = (
                "✅ <b>KONTAKT O'ZGARISHI (QO'SHILDI)</b>\n\n"
                f"👤 <b>Foydalanuvchi:</b> <a href=\"tg://user?id={uid}\">{safe_name}</a>\n"
                f"🔗 <b>Username:</b> {uname_str}\n"
                f"🆔 <b>ID:</b> <code>{uid}</code>\n"
                "📌 <b>Holat:</b> Sizni o'z kontaktlariga qo'shdi!\n"
                f"⏰ <b>Vaqt:</b> <code>{now_str}</code>"
            )
            await notification_service.send(
                msg,
                priority=Priority.HIGH,
                parse_mode="HTML",
                event_key=f"cm_add_{uid}_{minute_bucket}",
            )
            await asyncio.sleep(0.5)

    mutual_cnt = sum(1 for v in current.values() if v["is_mutual"])
    return {
        "initialized_now": False,
        "added": added_me,
        "removed": removed_me,
        "total": len(current),
        "mutual": mutual_cnt,
    }


async def contact_mutual_watcher_loop(client):
    """Har 5 daqiqada kontaktlarning mutual holatini tekshiruvchi fon jarayoni."""
    await asyncio.sleep(15)
    try:
        await init_contact_mutual_db()
    except Exception as e:
        logger.error(f"ContactMutual DB init xatosi: {e}")

    logger.info(
        f"Contact Mutual Watcher ishga tushirildi (interval: {WATCH_INTERVAL_SECONDS}s)."
    )

    while True:
        try:
            enabled = await get_meta("enabled", "1")
            if enabled == "1":
                res = await sync_contacts_and_notify(client, notify=True)
                if res.get("added") or res.get("removed"):
                    logger.info(
                        f"ContactWatcher o'zgarish topdi: +{len(res['added'])} qo'shildi, -{len(res['removed'])} o'chirildi."
                    )
        except FloodWaitError as fw:
            wait_sec = fw.seconds + 15
            logger.warning(f"ContactWatcher FloodWait: {wait_sec}s kutilmoqda.")
            await asyncio.sleep(wait_sec)
            continue
        except Exception as e:
            logger.error(f"ContactWatcher sikl xatosi: {e}", exc_info=True)

        await asyncio.sleep(WATCH_INTERVAL_SECONDS)


async def resolve_target_user(client, event, raw_arg: str, me_id: int):
    """Buyruq argumenti, reply yoki shaxsiy chatdan tekshiriladigan foydalanuvchini topadi."""
    if raw_arg:
        cleaned = raw_arg.strip()
        # t.me/username havolasini ajratib olish
        m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})$", cleaned, re.IGNORECASE)
        if m:
            cleaned = m.group(1)

        if cleaned.lstrip("-").isdigit():
            entity = await client.get_entity(int(cleaned))
        else:
            entity = await client.get_entity(cleaned)
        return entity

    if event.is_reply:
        reply = await event.get_reply_message()
        if reply:
            return await reply.get_sender()

    if event.is_private and event.chat_id != me_id:
        return await event.get_chat()

    return None


def register_contact_mutual_handlers(client):
    """Kontakt o'zaro tekshiruvi (/mutual, /notmutual, /checkcontact) va kuzatuv handlerlari."""
    asyncio.create_task(contact_mutual_watcher_loop(client))

    # 1. /mutual va /notmutual
    @client.on(events.NewMessage(pattern=r"^/(?:mutual|notmutual)(?:\s+(.*))?$"))
    async def mutual_contacts_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        await init_contact_mutual_db()
        me = await client.get_me()
        is_saved = event.chat_id == me.id

        raw_args = (event.pattern_match.group(1) or "").strip().lower()
        parts = raw_args.split() if raw_args else []

        # Agar begona chat yoki guruhda yozilsa, shaxsiy kontaktlar ro'yxati oshkor bo'lmasligi uchun
        # buyruqni o'chirib, natijani Saved Messages'ga yuboramiz
        if not is_saved and event.out:
            try:
                await event.delete()
            except Exception:
                pass
            target_chat = "me"
            status_msg = await client.send_message(
                target_chat, "⏳ <b>Kontaktlar tekshirilmoqda...</b>", parse_mode="html"
            )
        else:
            target_chat = event.chat_id
            status_msg = await (
                event.edit("⏳ <b>Kontaktlar tekshirilmoqda...</b>", parse_mode="html")
                if event.out
                else event.reply("⏳ <b>Kontaktlar tekshirilmoqda...</b>", parse_mode="html")
            )

        try:
            # Kuzatuv boshqaruvi: /mutual watch on | off | status
            if parts and parts[0] == "watch":
                sub = parts[1] if len(parts) > 1 else "status"
                if sub in ["on", "yoq", "enable", "1"]:
                    await set_meta("enabled", "1")
                    await status_msg.edit(
                        "🔔 <b>Kontakt o'zgarishi kuzatuvi YOQILDI!</b>\n\n"
                        "Endi kontaktlaringizdagi kimdir sizni kontaktidan o'chirsa yoki yangidan qo'shsa, "
                        "<b>Notification Bot</b> orqali xabar keladi.",
                        parse_mode="html",
                    )
                    return
                elif sub in ["off", "ochir", "disable", "0"]:
                    await set_meta("enabled", "0")
                    await status_msg.edit(
                        "🔕 <b>Kontakt o'zgarishi kuzatuvi O'CHIRILDI.</b>\n\n"
                        "Qayta yoqish uchun: <code>/mutual watch on</code>",
                        parse_mode="html",
                    )
                    return
                else:
                    enabled = await get_meta("enabled", "1")
                    last_check = await get_meta("last_check", "Hali tekshirilmagan")
                    async with aiosqlite.connect(DB_PATH) as db:
                        async with db.execute(
                            "SELECT COUNT(*), SUM(CASE WHEN is_mutual = 1 THEN 1 ELSE 0 END) FROM contact_mutual_snapshots"
                        ) as cur:
                            row = await cur.fetchone()
                            cnt_total = row[0] or 0
                            cnt_mutual = row[1] or 0
                    state_str = "YOQIQ ✅" if enabled == "1" else "O'CHIQ ❌"
                    await status_msg.edit(
                        "🔔 <b>KONTAKT KUZATUVI HOLATI</b>\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"• <b>Holat:</b> {state_str}\n"
                        f"• <b>Interval:</b> Har {WATCH_INTERVAL_SECONDS // 60} daqiqada\n"
                        f"• <b>Kuzatilayotgan kontaktlar:</b> <code>{cnt_total}</code> ta (O'zaro: <code>{cnt_mutual}</code> ta)\n"
                        f"• <b>Oxirgi tekshiruv:</b> <code>{html.escape(last_check)}</code>\n\n"
                        "⚙️ Boshqarish: <code>/mutual watch on</code> | <code>/mutual watch off</code> | <code>/mutual scan</code>",
                        parse_mode="html",
                    )
                    return

            # Darhol tekshiruv: /mutual scan
            if parts and parts[0] == "scan":
                res = await sync_contacts_and_notify(client, notify=True)
                added = res.get("added", [])
                removed = res.get("removed", [])
                if res.get("initialized_now"):
                    msg = (
                        "✅ <b>Boshlang'ich kontaktlar bazasi shakllantirildi!</b>\n\n"
                        f"👥 Jami kontaktlar: <code>{res['total']}</code> ta\n"
                        f"✅ O'zaro kontaktlar: <code>{res['mutual']}</code> ta\n\n"
                        "Bundan keyingi barcha o'zgarishlar <b>Notification Bot</b>ga yuboriladi."
                    )
                elif not added and not removed:
                    msg = (
                        "✅ <b>Tekshiruv yakunlandi — o'zgarish yo'q!</b>\n\n"
                        f"👥 Jami: <code>{res['total']}</code> ta | ✅ O'zaro: <code>{res['mutual']}</code> ta"
                    )
                else:
                    lines = ["🔔 <b>O'ZGARISHLAR ANIQLANDI!</b>\n"]
                    if added:
                        lines.append(f"✅ <b>Sizni qo'shganlar ({len(added)} ta):</b>")
                        for uid, info in added:
                            lines.append(f"• {format_user_html(uid, info['name'], info['username'])}")
                        lines.append("")
                    if removed:
                        lines.append(f"❌ <b>Sizni o'chirganlar ({len(removed)} ta):</b>")
                        for uid, info in removed:
                            lines.append(f"• {format_user_html(uid, info['name'], info['username'])}")
                    msg = "\n".join(lines)
                await send_long_html(client, target_chat, status_msg, msg)
                return

            # Kontaktlar ro'yxatini olish
            async with _contact_lock:
                contacts = await fetch_current_contacts(client)

            enabled = await get_meta("enabled", "1")
            watch_badge = "YOQIQ ✅" if enabled == "1" else "O'CHIQ ❌"

            mutual_list = sorted(
                [(uid, info) for uid, info in contacts.items() if info["is_mutual"]],
                key=lambda x: x[1]["name"].lower(),
            )
            non_mutual_list = sorted(
                [(uid, info) for uid, info in contacts.items() if not info["is_mutual"]],
                key=lambda x: x[1]["name"].lower(),
            )

            total = len(contacts)
            show_mutual_only = bool(parts and parts[0] in ["yes", "ok", "ha", "mutual", "all"])

            header = (
                "👥 <b>KONTAKTLAR O'ZARO HOLATI</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 <b>Jami kontaktlar:</b> <code>{total}</code> ta\n"
                f"✅ <b>Sizni ham qo'shgan:</b> <code>{len(mutual_list)}</code> ta\n"
                f"❌ <b>Sizni qo'shmagan:</b> <code>{len(non_mutual_list)}</code> ta\n"
                f"🔔 <b>Avto-kuzatuv:</b> {watch_badge}\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            )

            if show_mutual_only:
                if not mutual_list:
                    body = "ℹ️ Hozircha o'zaro kontaktlar topilmadi."
                else:
                    lines = [f"✅ <b>SIZNI HAM KONTAKTIGA QO'SHGANLAR ({len(mutual_list)} ta):</b>\n"]
                    for idx, (uid, info) in enumerate(mutual_list, 1):
                        lines.append(f"{idx}. {format_user_html(uid, info['name'], info['username'])}")
                    body = "\n".join(lines)
            else:
                if not non_mutual_list:
                    body = "🎉 <b>Ajoyib!</b> Barcha kontaktlaringiz sizni ham o'z kontaktlariga qo'shgan."
                else:
                    lines = [f"❌ <b>SIZNI KONTAKTIGA QO'SHMAGANLAR ({len(non_mutual_list)} ta):</b>\n"]
                    for idx, (uid, info) in enumerate(non_mutual_list, 1):
                        lines.append(f"{idx}. {format_user_html(uid, info['name'], info['username'])}")
                    body = "\n".join(lines)

            footer = (
                "\n\n💡 <i>Qo'shimcha buyruqlar:</i>\n"
                "• <code>/mutual yes</code> — sizni qo'shganlar ro'yxati\n"
                "• <code>/checkcontact @username</code> — kontaktda yo'q odamni tekshirish\n"
                "• <code>/mutual watch status</code> — kuzatuv holati"
            )

            await send_long_html(client, target_chat, status_msg, header + body + footer)

            if not is_saved and notification_service.is_configured():
                await notification_service.send(
                    "📋 <b>/mutual</b> natijasi maxfiylik uchun <b>Saved Messages</b> bo'limiga yuborildi.",
                    priority=Priority.LOW,
                    parse_mode="HTML",
                )

        except FloodWaitError as fw:
            await status_msg.edit(
                f"⏳ Telegram cheklovi (FloodWait): <code>{fw.seconds}</code> soniyadan keyin urinib ko'ring.",
                parse_mode="html",
            )
        except Exception as e:
            logger.error(f"/mutual xatosi: {e}", exc_info=True)
            await status_msg.edit(f"❌ Xatolik yuz berdi: <code>{html.escape(str(e))}</code>", parse_mode="html")

    # 2. /checkcontact [@username | user_id | reply | shaxsiy chat]
    @client.on(events.NewMessage(pattern=r"^/(?:checkcontact|checkc)(?:\s+(.*))?$"))
    async def check_contact_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        me = await client.get_me()
        is_saved = event.chat_id == me.id
        raw_arg = (event.pattern_match.group(1) or "").strip()

        # Maxfiylik rejimi: agar guruhda yoki birovning shaxsiy chatida yozilsa,
        # buyruqni darhol o'chirib natijani Saved Messages + Notification Botga yuboramiz
        stealth_mode = (not is_saved) and event.out

        try:
            target = await resolve_target_user(client, event, raw_arg, me.id)
        except (UsernameNotOccupiedError, UsernameInvalidError):
            target = None
            err_text = f"❌ <code>{html.escape(raw_arg)}</code> nomli foydalanuvchi topilmadi."
            if stealth_mode:
                try:
                    await event.delete()
                except Exception:
                    pass
                await client.send_message("me", err_text, parse_mode="html")
            else:
                await (event.edit(err_text, parse_mode="html") if event.out else event.reply(err_text, parse_mode="html"))
            return
        except (ValueError, PeerIdInvalidError) as e:
            err_text = (
                f"❌ Foydalanuvchini topib bo'lmadi: <code>{html.escape(raw_arg)}</code>\n"
                "💡 <i>Maslahat: @username yozing yoki uning xabariga reply qiling.</i>"
            )
            if stealth_mode:
                try:
                    await event.delete()
                except Exception:
                    pass
                await client.send_message("me", err_text, parse_mode="html")
            else:
                await (event.edit(err_text, parse_mode="html") if event.out else event.reply(err_text, parse_mode="html"))
            return

        if target is None:
            usage_text = (
                "🔍 <b>KONTAKT TEKSHIRUVI (/checkcontact)</b>\n\n"
                "Istalgan odam sizni Telegram kontaktiga qo'shganmi-yo'qmi tekshirish:\n"
                "• <code>/checkcontact @username</code>\n"
                "• Xabarga <b>reply</b> qilib <code>/checkcontact</code> yozing\n"
                "• Birov bilan shaxsiy chatda <code>/checkcontact</code> yozing\n\n"
                "🛡 <i>Guruh yoki shaxsiy chatda yozsangiz, buyruq darhol o'chirilib, javob faqat sizga (Saved Messages va Notification Botga) keladi!</i>"
            )
            if stealth_mode:
                try:
                    await event.delete()
                except Exception:
                    pass
                await client.send_message("me", usage_text, parse_mode="html")
            else:
                await (event.edit(usage_text, parse_mode="html") if event.out else event.reply(usage_text, parse_mode="html"))
            return

        if stealth_mode:
            try:
                await event.delete()
            except Exception:
                pass
            status_msg = await client.send_message(
                "me", "🔍 <b>Foydalanuvchi tekshirilmoqda...</b>", parse_mode="html"
            )
        else:
            status_msg = await (
                event.edit("🔍 <b>Foydalanuvchi tekshirilmoqda...</b>", parse_mode="html")
                if event.out
                else event.reply("🔍 <b>Foydalanuvchi tekshirilmoqda...</b>", parse_mode="html")
            )

        if not isinstance(target, User):
            await status_msg.edit("⚠️ Bu kanal yoki guruh — faqat oddiy foydalanuvchilarni tekshirish mumkin.", parse_mode="html")
            return
        if getattr(target, "is_self", False) or target.id == me.id:
            await status_msg.edit("⚠️ O'zingizni tekshirib bo'lmaydi.", parse_mode="html")
            return
        if getattr(target, "bot", False):
            await status_msg.edit("⚠️ Botlarda kontaktlar ro'yxati bo'lmaydi.", parse_mode="html")
            return
        if getattr(target, "deleted", False):
            await status_msg.edit("⚠️ Bu hisob o'chirilgan (Deleted Account).", parse_mode="html")
            return

        try:
            async with _contact_lock:
                input_peer = await client.get_input_entity(target)
                input_user = get_input_user(input_peer)
                # Serverdan eng yangi User obyektini olish (keshga ishonmasdan)
                fresh_users = await client(GetUsersRequest(id=[input_user]))
                fresh_user = fresh_users[0] if fresh_users else target

                already_in_my_contacts = bool(getattr(fresh_user, "contact", False))
                used_temp_trick = False

                if already_in_my_contacts:
                    is_mutual = bool(getattr(fresh_user, "mutual_contact", False))
                else:
                    used_temp_trick = True
                    _temp_checking_ids.add(fresh_user.id)
                    try:
                        add_res = await client(
                            AddContactRequest(
                                id=input_user,
                                first_name=(fresh_user.first_name or "Check")[:64],
                                last_name=(fresh_user.last_name or "")[:64],
                                phone="",
                                add_phone_privacy_exception=False,
                            )
                        )
                        # To'liq (min=False) User obyektini serverdan bevosita olish
                        refetched = await client(GetUsersRequest(id=[input_user]))
                        updated_user = refetched[0] if refetched else None
                        if updated_user is None:
                            for u in getattr(add_res, "users", []):
                                if isinstance(u, User) and u.id == fresh_user.id and not getattr(u, "min", False):
                                    updated_user = u
                                    break
                        if updated_user is None:
                            updated_user = fresh_user

                        is_mutual = bool(getattr(updated_user, "mutual_contact", False))
                    finally:
                        # Vaqtinchalik qo'shilgan kontaktni darhol o'chirish
                        try:
                            await client(DeleteContactsRequest(id=[input_user]))
                        except Exception as del_err:
                            logger.warning(f"Vaqtinchalik kontaktni o'chirishda 1-xato: {del_err}")
                            await asyncio.sleep(1.0)
                            try:
                                await client(DeleteContactsRequest(id=[input_user]))
                            except Exception as del_err2:
                                logger.error(f"Vaqtinchalik kontaktni o'chirishda qayta xato: {del_err2}")
                        finally:
                            _temp_checking_ids.discard(fresh_user.id)

            name = format_display_name(fresh_user)
            uname_str = f"@{html.escape(fresh_user.username)}" if fresh_user.username else "username yo'q"
            safe_name = html.escape(name)
            now_str = datetime.now(TZ).strftime("%d.%m.%Y, %H:%M")

            my_status = "Ha ✅" if already_in_my_contacts else "Yo'q ❌"
            if is_mutual:
                verdict = "✅ <b>HA — SIZNI KONTAKTIGA QO'SHGAN!</b>"
            else:
                verdict = "❌ <b>YO'Q — SIZNI KONTAKTIGA QO'SHMAGAN.</b>"

            note = (
                "\n🧹 <i>Vaqtinchalik tekshiruv bajarildi va kontaktlar ro'yxatingizdan darhol tozalandi.</i>"
                if used_temp_trick
                else ""
            )

            result_text = (
                "🔍 <b>KONTAKT TEKSHIRUVI NATIJASI</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 <b>Foydalanuvchi:</b> <a href=\"tg://user?id={fresh_user.id}\">{safe_name}</a>\n"
                f"🔗 <b>Username:</b> {uname_str}\n"
                f"🆔 <b>ID:</b> <code>{fresh_user.id}</code>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📒 <b>Sizning kontaktlaringizda:</b> {my_status}\n"
                f"📌 <b>Uning kontaktlarida siz:</b>\n{verdict}\n"
                f"⏰ <b>Vaqt:</b> <code>{now_str}</code>"
                f"{note}"
            )

            await status_msg.edit(result_text, parse_mode="html")

            # Agar yashirin rejimda (boshqa chatdan) tekshirilgan bo'lsa,
            # foydalanuvchi darhol ko'rishi uchun Notification Botga ham yuboramiz
            if stealth_mode and notification_service.is_configured():
                await notification_service.send(
                    result_text,
                    priority=Priority.NORMAL,
                    parse_mode="HTML",
                )

        except FloodWaitError as fw:
            await status_msg.edit(
                f"⏳ Telegram cheklovi (FloodWait): <code>{fw.seconds}</code> soniyadan keyin urinib ko'ring.",
                parse_mode="html",
            )
        except Exception as e:
            logger.error(f"/checkcontact xatosi: {e}", exc_info=True)
            await status_msg.edit(
                f"❌ Tekshirishda xatolik yuz berdi: <code>{html.escape(str(e))}</code>",
                parse_mode="html",
            )
