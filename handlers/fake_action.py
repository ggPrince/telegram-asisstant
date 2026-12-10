import asyncio
import html
import logging
import re
import time
from typing import Optional

import aiosqlite
from telethon import events
from telethon.errors import (
    ChatWriteForbiddenError,
    FloodWaitError,
    InputUserDeactivatedError,
    PeerIdInvalidError,
    UserIsBlockedError,
)
from telethon.tl import types
from telethon.tl.functions.messages import SetTypingRequest

import config
from database.connection import DB_PATH
from services.notification_bot_router import notification_bot_router
from services.notification_service import Priority, notification_service

logger = logging.getLogger("FakeAction")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

PULSE_INTERVAL_SECONDS = 4.5
MAX_CONCURRENT_SESSIONS = 5
MIN_DURATION_SECONDS = 5
MAX_DURATION_SECONDS = 7 * 86400  # 7 kun

ACTION_META = {
    "typing": ("✍️ Yozmoqda", lambda: types.SendMessageTypingAction()),
    "voice": ("🎙 Ovoz yozmoqda", lambda: types.SendMessageRecordAudioAction()),
    "video": ("🎬 Video yozmoqda", lambda: types.SendMessageRecordVideoAction()),
    "round": ("⭕️ Krujok yozmoqda", lambda: types.SendMessageRecordRoundAction()),
    "photo": ("🖼 Rasm yubormoqda", lambda: types.SendMessageUploadPhotoAction(progress=50)),
    "sticker": ("🎭 Stiker tanlamoqda", lambda: types.SendMessageChooseStickerAction()),
    "game": ("🎮 O'yin o'ynamoqda", lambda: types.SendMessageGamePlayAction()),
}

ACTION_ALIASES = {
    "typing": "typing",
    "type": "typing",
    "text": "typing",
    "yoz": "typing",
    "yozmoqda": "typing",
    "voice": "voice",
    "audio": "voice",
    "ovoz": "voice",
    "mic": "voice",
    "video": "video",
    "vid": "video",
    "round": "round",
    "krujok": "round",
    "videonote": "round",
    "circle": "round",
    "photo": "photo",
    "rasm": "photo",
    "img": "photo",
    "sticker": "sticker",
    "stiker": "sticker",
    "game": "game",
    "oyin": "game",
    "play": "game",
}

DURATION_TOKEN_RE = re.compile(
    r"(\d+)\s*(daqiqa|daq|days|day|kun|soat|hours|hour|hrs|hr|mins|min|soniya|secs|sec|sek|d|k|h|m|s)?",
    re.IGNORECASE,
)

UNIT_MULTIPLIERS = {
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "k": 86400,
    "kun": 86400,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "soat": 3600,
    "m": 60,
    "min": 60,
    "mins": 60,
    "daq": 60,
    "daqiqa": 60,
    "s": 1,
    "sec": 1,
    "secs": 1,
    "sek": 1,
    "soniya": 1,
}

_client_ref = None
# target_id -> {"task": Task, "target_id": int, "name": str, "username": str, "action": str, "started_at": float, "ends_at": float, "pulses": int}
_active_sessions: dict[int, dict] = {}
_session_lock = asyncio.Lock()


def normalize_action(raw: str) -> Optional[str]:
    return ACTION_ALIASES.get((raw or "").strip().lower())


def parse_duration_seconds(raw: str) -> Optional[int]:
    """
    Moslashuvchan muddat parseri:
    '20', '45s', '10m', '30daq', '1h', '6soat', '1d', '1kun', '1h30m' -> soniya.
    """
    text = (raw or "").strip().lower()
    if not text:
        return None

    if text.isdigit():
        val = int(text)
        return max(MIN_DURATION_SECONDS, min(val, MAX_DURATION_SECONDS))

    # Bo'sh joylarsiz barcha tokenlar to'liq mos kelishini tekshirish
    compact = re.sub(r"\s+", "", text)
    pos = 0
    total = 0
    matched_any = False

    for m in DURATION_TOKEN_RE.finditer(compact):
        if m.start() != pos:
            return None
        num = int(m.group(1))
        unit = (m.group(2) or "s").lower()
        mult = UNIT_MULTIPLIERS.get(unit)
        if mult is None:
            return None
        total += num * mult
        pos = m.end()
        matched_any = True

    if not matched_any or pos != len(compact) or total <= 0:
        return None

    return max(MIN_DURATION_SECONDS, min(total, MAX_DURATION_SECONDS))


def format_duration_uz(seconds: int) -> str:
    secs = max(0, int(seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs_left = divmod(rem, 60)

    parts = []
    if days:
        parts.append(f"{days} kun")
    if hours:
        parts.append(f"{hours} soat")
    if mins:
        parts.append(f"{mins} daq")
    if secs_left and not days and not hours:
        parts.append(f"{secs_left} sek")
    return " ".join(parts) if parts else "0 sek"


async def init_fake_action_db():
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS fake_action_sessions (
                target_id INTEGER PRIMARY KEY,
                target_name TEXT NOT NULL,
                target_username TEXT DEFAULT '',
                action_key TEXT NOT NULL,
                started_at REAL NOT NULL,
                ends_at REAL NOT NULL
            )
            """
        )
        await db.commit()


async def _db_save_session(sess: dict):
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO fake_action_sessions
                (target_id, target_name, target_username, action_key, started_at, ends_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    sess["target_id"],
                    sess["name"],
                    sess.get("username", ""),
                    sess["action"],
                    sess["started_at"],
                    sess["ends_at"],
                ),
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"FakeAction DB save xatosi: {e}")


async def _db_delete_session(target_id: int):
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute("DELETE FROM fake_action_sessions WHERE target_id = ?", (target_id,))
            await db.commit()
    except Exception as e:
        logger.warning(f"FakeAction DB delete xatosi: {e}")


def get_active_sessions_snapshot() -> list[dict]:
    """Barcha faol sessiyalarning hozirgi ro'yxatini (qolgan vaqti bilan) qaytaradi."""
    now = time.time()
    out = []
    for tid, s in list(_active_sessions.items()):
        rem = max(0, int(s["ends_at"] - now))
        out.append(
            {
                "target_id": tid,
                "name": s["name"],
                "username": s.get("username", ""),
                "action": s["action"],
                "action_label": ACTION_META.get(s["action"], ("✍️ Yozmoqda", None))[0],
                "remaining_sec": rem,
                "remaining_str": format_duration_uz(rem),
                "pulses": s.get("pulses", 0),
            }
        )
    out.sort(key=lambda x: x["remaining_sec"], reverse=True)
    return out


async def resolve_fake_target(client, query: str) -> tuple[Optional[object], str]:
    """@username, t.me link, ID yoki suhbatdosh ismi bo'yicha nishon foydalanuvchini topadi."""
    if not client:
        return None, "User Client hali tayyor emas."

    raw = (query or "").strip()
    if not raw:
        return None, "Foydalanuvchi ko'rsatilmadi."

    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})$", raw, re.IGNORECASE)
    if m:
        raw = m.group(1)

    me = await client.get_me()
    entity = None

    # 1. Raqamli ID yoki @username
    if raw.lstrip("-").isdigit():
        try:
            entity = await client.get_entity(int(raw))
        except Exception:
            entity = None
    elif raw.startswith("@") or re.match(r"^[A-Za-z0-9_]{4,}$", raw):
        try:
            entity = await client.get_entity(raw)
        except Exception:
            entity = None

    # 2. Dialoglar orasidan ism/username bo'yicha qidirish
    if entity is None:
        q_low = raw.lstrip("@").lower()
        async for dlg in client.iter_dialogs(limit=120):
            ent = dlg.entity
            if not isinstance(ent, types.User) or getattr(ent, "bot", False) or ent.id == me.id:
                continue
            full = f"{ent.first_name or ''} {ent.last_name or ''}".strip().lower()
            uname = (ent.username or "").lower()
            if q_low == uname or q_low in full:
                entity = ent
                break

    if entity is None:
        return None, f"❌ `{raw}` nomli suhbatdosh topilmadi. `@username` yoki aniq ism yozing."

    if isinstance(entity, types.User):
        if entity.id == me.id or getattr(entity, "is_self", False):
            return None, "⚠️ O'zingizga (Saved Messages'ga) fake action yuborib bo'lmaydi."
        if getattr(entity, "bot", False):
            return None, "⚠️ Botlarga fake action yuborib bo'lmaydi."
        if getattr(entity, "deleted", False):
            return None, "⚠️ Bu akkaunt o'chirilgan (Deleted Account)."

    return entity, ""


def _entity_display(entity) -> tuple[str, str]:
    if isinstance(entity, types.User) or hasattr(entity, "first_name"):
        name = f"{getattr(entity, 'first_name', '') or ''} {getattr(entity, 'last_name', '') or ''}".strip()
        uname = getattr(entity, "username", None) or ""
        if not name:
            name = f"@{uname}" if uname else f"ID:{getattr(entity, 'id', 0)}"
        return name, uname
    title = getattr(entity, "title", None) or f"Chat:{getattr(entity, 'id', 0)}"
    return title, (getattr(entity, "username", None) or "")


async def _fake_action_worker(client, target_id: int, action_key: str, ends_at: float, total_duration: float):
    """Belgilangan muddat tugaguncha har 4.5s da SetTypingRequest yuboruvchi fon sikli."""
    _, action_factory = ACTION_META[action_key]
    input_peer = None

    try:
        input_peer = await client.get_input_entity(target_id)
    except Exception as e:
        logger.warning(f"FakeAction peer resolve xatosi ({target_id}): {e}")
        _active_sessions.pop(target_id, None)
        await _db_delete_session(target_id)
        return

    stopped_by_error = None
    completed_naturally = False

    try:
        while time.time() < ends_at:
            remaining = ends_at - time.time()
            if remaining <= 0:
                break

            if client.is_connected():
                try:
                    await client(SetTypingRequest(peer=input_peer, action=action_factory()))
                    sess = _active_sessions.get(target_id)
                    if sess:
                        sess["pulses"] = sess.get("pulses", 0) + 1
                except FloodWaitError as fw:
                    logger.warning(f"FakeAction FloodWait ({target_id}): {fw.seconds}s kutilmoqda.")
                    await asyncio.sleep(min(fw.seconds + 2, max(1.0, ends_at - time.time())))
                    continue
                except (UserIsBlockedError, InputUserDeactivatedError, PeerIdInvalidError, ChatWriteForbiddenError) as perm_err:
                    stopped_by_error = type(perm_err).__name__
                    logger.warning(f"FakeAction to'xtatildi ({target_id}): {stopped_by_error}")
                    break
                except Exception as e:
                    logger.debug(f"FakeAction vaqtinchalik xato ({target_id}): {e}")

            await asyncio.sleep(min(PULSE_INTERVAL_SECONDS, max(0.5, ends_at - time.time())))

        if stopped_by_error is None and time.time() >= ends_at - 0.5:
            completed_naturally = True

    except asyncio.CancelledError:
        pass
    finally:
        # Indikatorni darhol tozalash
        if input_peer is not None and client.is_connected():
            try:
                await client(SetTypingRequest(peer=input_peer, action=types.SendMessageCancelAction()))
            except Exception:
                pass

        sess_info = _active_sessions.pop(target_id, None)
        await _db_delete_session(target_id)

        if sess_info and notification_service.is_configured():
            safe_name = html.escape(sess_info["name"])
            label = ACTION_META.get(action_key, ("✍️ Yozmoqda", None))[0]
            if stopped_by_error:
                await notification_service.send(
                    f"⚠️ <b>Fake Action to'xtatildi</b>\n\n"
                    f"👤 <b>Suhbatdosh:</b> {safe_name}\n"
                    f"🎭 <b>Holat:</b> {label}\n"
                    f"📌 <b>Sabab:</b> <code>{stopped_by_error}</code>",
                    priority=Priority.NORMAL,
                    parse_mode="HTML",
                )
            elif completed_naturally and total_duration >= 300:
                await notification_service.send(
                    f"✅ <b>Fake Action yakunlandi</b>\n\n"
                    f"👤 <b>Suhbatdosh:</b> {safe_name}\n"
                    f"🎭 <b>Holat:</b> {label}\n"
                    f"⏱ <b>Muddat:</b> <code>{format_duration_uz(int(total_duration))}</code>",
                    priority=Priority.LOW,
                    parse_mode="HTML",
                )


async def start_fake_action(
    target_entity,
    action_key: str,
    duration_sec: int,
    started_at: Optional[float] = None,
    ends_at: Optional[float] = None,
) -> tuple[bool, str]:
    """Yangi fake action sessiyasini boshlaydi (yoki mavjudini yangilaydi)."""
    global _client_ref
    if _client_ref is None:
        return False, "User Client hali tayyor emas."

    if action_key not in ACTION_META:
        return False, "Noto'g'ri action turi."

    await init_fake_action_db()
    target_id = target_entity.id
    name, username = _entity_display(target_entity)

    async with _session_lock:
        if target_id not in _active_sessions and len(_active_sessions) >= MAX_CONCURRENT_SESSIONS:
            return (
                False,
                f"⚠️ Bir vaqtda ko'pi bilan <b>{MAX_CONCURRENT_SESSIONS} ta</b> faol Fake Action ishlaydi. "
                "Avval birortasini to'xtating.",
            )

        # Agar shu odam uchun eski sessiya bo'lsa to'xtatamiz
        old = _active_sessions.pop(target_id, None)
        if old and old.get("task") and not old["task"].done():
            old["task"].cancel()

        now = time.time()
        s_at = started_at or now
        e_at = ends_at or (now + duration_sec)
        if e_at <= now:
            return False, "Muddat allaqachon tugagan."

        task = asyncio.create_task(
            _fake_action_worker(_client_ref, target_id, action_key, e_at, e_at - s_at)
        )
        sess = {
            "task": task,
            "target_id": target_id,
            "name": name,
            "username": username,
            "action": action_key,
            "started_at": s_at,
            "ends_at": e_at,
            "pulses": 0,
        }
        _active_sessions[target_id] = sess
        await _db_save_session(sess)

    label = ACTION_META[action_key][0]
    uname_str = f" (@{html.escape(username)})" if username else ""
    return (
        True,
        f"🎭 <b>Fake Action boshlandi!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Suhbatdosh:</b> {html.escape(name)}{uname_str}\n"
        f"🎬 <b>Holat:</b> {label}\n"
        f"⏱ <b>Muddat:</b> <code>{format_duration_uz(int(e_at - time.time()))}</code>\n"
        f"🛡 <i>Uning chatiga hech qanday xabar yuborilmaydi — faqat holat ko'rinib turadi.</i>",
    )


async def stop_fake_action(target_id: int) -> tuple[bool, str]:
    async with _session_lock:
        sess = _active_sessions.get(target_id)
        if not sess:
            await _db_delete_session(target_id)
            return False, "Bu suhbatdosh uchun faol Fake Action topilmadi."
        name = sess["name"]
        task = sess.get("task")
        if task and not task.done():
            task.cancel()
    await asyncio.sleep(0.05)
    return True, f"🛑 <b>{html.escape(name)}</b> uchun Fake Action to'xtatildi."


async def stop_all_fake_actions() -> int:
    async with _session_lock:
        ids = list(_active_sessions.keys())
        for tid in ids:
            task = _active_sessions[tid].get("task")
            if task and not task.done():
                task.cancel()
    if ids:
        await asyncio.sleep(0.05)
    return len(ids)


async def _resume_persisted_sessions(client):
    """Servis qayta ishga tushganda muddati tugamagan uzoq sessiyalarni (1h/6h/1d) davom ettiradi."""
    await asyncio.sleep(4)
    await init_fake_action_db()
    now = time.time()
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM fake_action_sessions") as cur:
                rows = await cur.fetchall()

        resumed = 0
        for row in rows:
            tid = int(row["target_id"])
            ends_at = float(row["ends_at"])
            action_key = row["action_key"]
            if ends_at <= now + 5 or action_key not in ACTION_META:
                await _db_delete_session(tid)
                continue
            try:
                ent = await client.get_entity(tid)
                ok, _ = await start_fake_action(
                    ent,
                    action_key,
                    int(ends_at - now),
                    started_at=float(row["started_at"]),
                    ends_at=ends_at,
                )
                if ok:
                    resumed += 1
            except Exception as e:
                logger.warning(f"FakeAction resume xatosi ({tid}): {e}")
                await _db_delete_session(tid)

        if resumed:
            logger.info(f"FakeAction: {resumed} ta uzoq sessiya muvaffaqiyatli davom ettirildi.")
    except Exception as e:
        logger.warning(f"FakeAction resume init xatosi: {e}")


async def get_recent_private_targets(limit: int = 8) -> list[dict]:
    """Notification Bot /menu tanlash oynasi uchun oxirgi shaxsiy suhbatdoshlarni qaytaradi."""
    if not _client_ref or not _client_ref.is_connected():
        return []
    me = await _client_ref.get_me()
    targets = []
    try:
        async for dlg in _client_ref.iter_dialogs(limit=40):
            ent = dlg.entity
            if not isinstance(ent, types.User):
                continue
            if getattr(ent, "bot", False) or getattr(ent, "deleted", False) or ent.id == me.id:
                continue
            name, uname = _entity_display(ent)
            targets.append({"id": ent.id, "name": name[:28], "username": uname})
            if len(targets) >= limit:
                break
    except Exception as e:
        logger.debug(f"get_recent_private_targets error: {e}")
    return targets


def _parse_fake_command_args(raw_args: str) -> tuple[str, Optional[str], Optional[int], Optional[str]]:
    """
    '/fake <target> <action> <duration>' argumentlarini tahlil qiladi.
    Shuningdek '/fake list', '/fake stop [target|all]' ni ham taniydi.
    Returns: (mode, target_or_err, duration_or_none, action_key_or_none)
    """
    text = (raw_args or "").strip()
    if not text:
        return "help", None, None, None

    tokens = text.split()
    first_low = tokens[0].lower()

    if first_low in ("list", "status", "active", "holat"):
        return "list", None, None, None

    if first_low in ("stop", "cancel", "off", "toxtat", "to'xtat"):
        arg = " ".join(tokens[1:]).strip() if len(tokens) > 1 else "all"
        return "stop", arg, None, None

    if len(tokens) < 3:
        return "error", "Format: <code>/fake @username voice 1h</code> (kamida 3 ta qism kerak)", None, None

    # Oxirgi token (yoki oxirgi 2 token: '6 soat', '1 kun') -> muddat
    duration_sec = parse_duration_seconds(tokens[-1])
    rest = tokens[:-1]

    if duration_sec is None and len(tokens) >= 4:
        duration_sec = parse_duration_seconds(f"{tokens[-2]} {tokens[-1]}")
        if duration_sec is not None:
            rest = tokens[:-2]

    if duration_sec is None or len(rest) < 2:
        return (
            "error",
            "⚠️ Muddat noto'g'ri! Namuna: <code>30s</code>, <code>15m</code>, <code>1h</code>, <code>6h</code>, <code>1d</code>, <code>1kun</code>",
            None,
            None,
        )

    action_key = normalize_action(rest[-1])
    if not action_key:
        return (
            "error",
            "⚠️ Noto'g'ri tur! Mavjud turlar: <code>typing</code>, <code>voice</code>, <code>video</code>, <code>round</code>, <code>photo</code>, <code>sticker</code>, <code>game</code>",
            None,
            None,
        )

    target_query = " ".join(rest[:-1]).strip()
    if not target_query:
        return "error", "⚠️ Suhbatdosh (@username, ID yoki ism) ko'rsatilmadi.", None, None

    return "start", target_query, duration_sec, action_key


def build_fake_help_html() -> str:
    return (
        "🎭 <b>FAKE ACTION (SOXTA YOZMOQDA / OVOZ)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<b>Buyruq formati</b> (faqat Saved Messages yoki Notification Botda):\n"
        "• <code>/fake @username typing 1h</code>\n"
        "• <code>/fake @username voice 6h</code>\n"
        "• <code>/fake @username round 1d</code>\n"
        "• <code>/fake Jasur video 30m</code>\n\n"
        "🎬 <b>Turlar:</b> <code>typing</code>, <code>voice</code>, <code>video</code>, "
        "<code>round</code>, <code>photo</code>, <code>sticker</code>, <code>game</code>\n"
        "⏱ <b>Muddatlar:</b> <code>30s</code>, <code>15m</code>, <code>1h</code>, <code>6h</code>, "
        "<code>12h</code>, <code>1d</code> (<code>1kun</code>, <code>6soat</code> — 7 kungacha)\n\n"
        "📋 <b>Boshqarish:</b>\n"
        "• <code>/fake list</code> — Faol sessiyalar\n"
        "• <code>/fake stop all</code> (yoki <code>/fake stop @username</code>) — To'xtatish\n"
        "• Yoki Notification Botda <code>/menu</code> → <b>🎭 Fake Action</b> tugmasi!"
    )


def build_active_list_html() -> str:
    sessions = get_active_sessions_snapshot()
    if not sessions:
        return "🎭 <b>FAOL FAKE ACTIONLAR</b>\n━━━━━━━━━━━━━━━━━━━━━━━━\nℹ️ Hozircha faol sessiya yo'q."

    lines = [f"🎭 <b>FAOL FAKE ACTIONLAR ({len(sessions)}/{MAX_CONCURRENT_SESSIONS})</b>", "━━━━━━━━━━━━━━━━━━━━━━━━"]
    for idx, s in enumerate(sessions, 1):
        uname = f" (@{html.escape(s['username'])})" if s["username"] else ""
        lines.append(
            f"{idx}. <b>{html.escape(s['name'])}</b>{uname}\n"
            f"   └ {s['action_label']} | ⏳ <code>{s['remaining_str']}</code> qoldi"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("🛑 To'xtatish: <code>/fake stop all</code>")
    return "\n".join(lines)


async def execute_fake_command(raw_args: str) -> str:
    """Ham Saved Messages, ham Notification Bot /fake buyrug'i uchun yagona ijrochi."""
    mode, val, duration_sec, action_key = _parse_fake_command_args(raw_args)

    if mode == "help":
        return build_fake_help_html()
    if mode == "error":
        return val
    if mode == "list":
        return build_active_list_html()

    if mode == "stop":
        target_arg = (val or "all").strip().lower()
        if target_arg in ("all", "hamma", "hammasi", "*"):
            cnt = await stop_all_fake_actions()
            return (
                f"🛑 Jami <b>{cnt} ta</b> faol Fake Action to'xtatildi."
                if cnt
                else "ℹ️ Hozircha to'xtatiladigan faol sessiya yo'q."
            )
        ent, err = await resolve_fake_target(_client_ref, val)
        if not ent:
            # ID orqali to'g'ridan-to'g'ri faol sessiyadan qidirish
            if val.lstrip("-").isdigit():
                _, msg = await stop_fake_action(int(val))
                return msg
            return err
        _, msg = await stop_fake_action(ent.id)
        return msg

    # mode == "start"
    ent, err = await resolve_fake_target(_client_ref, val)
    if not ent:
        return err
    _, msg = await start_fake_action(ent, action_key, duration_sec)
    return msg


# --- NOTIFICATION BOT INTERACTIVE PANEL UI BUILDERS ---

async def build_fake_panel_view() -> tuple[str, dict]:
    """Notification Bot /menu -> 🎭 Fake Action boshqaruv oynasi."""
    sessions = get_active_sessions_snapshot()
    lines = [
        "🎭 <b>FAKE ACTION BOSHQARUVI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    rows = []

    if sessions:
        for s in sessions:
            uname = f" (@{html.escape(s['username'])})" if s["username"] else ""
            lines.append(
                f"• <b>{html.escape(s['name'])}</b>{uname}\n"
                f"  └ {s['action_label']} | ⏳ <code>{s['remaining_str']}</code>"
            )
            rows.append(
                [
                    {
                        "text": f"🛑 To'xtatish: {s['name'][:22]}",
                        "callback_data": f"fake:stop:{s['target_id']}",
                    }
                ]
            )
        if len(sessions) > 1:
            rows.append([{"text": "🛑 Hammasini to'xtatish", "callback_data": "fake:stop:all"}])
    else:
        lines.append("ℹ️ Hozircha faol Fake Action yo'q.")

    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("💡 <i>Tezkor buyruq:</i> <code>/fake @username voice 6h</code>")

    rows.append([{"text": "➕ Yangi boshlash (Kontakt tanlash)", "callback_data": "fake:new"}])
    rows.append(
        [
            {"text": "🔄 Yangilash", "callback_data": "fake:home"},
            {"text": "⬅️ Bosh menyu", "callback_data": "menu:home"},
        ]
    )
    return "\n".join(lines), {"inline_keyboard": rows}


async def _build_pick_contact_view() -> tuple[str, dict]:
    targets = await get_recent_private_targets(limit=8)
    lines = [
        "👤 <b>SUHBATDOSHNI TANLANG</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        "Oxirgi shaxsiy chatlaringizdan birini bosing yoki to'g'ridan-to'g'ri yozing:\n"
        "<code>/fake @username voice 6h</code>",
    ]
    rows = []
    pair = []
    for t in targets:
        label = t["name"]
        pair.append({"text": f"👤 {label}", "callback_data": f"fake:pick:{t['id']}"})
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([{"text": "⬅️ Orqaga", "callback_data": "fake:home"}])
    return "\n".join(lines), {"inline_keyboard": rows}


async def _build_pick_action_view(user_id: int) -> tuple[str, dict]:
    name = f"ID: {user_id}"
    try:
        if _client_ref:
            ent = await _client_ref.get_entity(user_id)
            name, _ = _entity_display(ent)
    except Exception:
        pass

    text = (
        "🎬 <b>HOLAT TURINI TANLANG</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Suhbatdosh:</b> {html.escape(name)}\n\n"
        "Qaysi indikator ko'rinib tursin?"
    )
    rows = [
        [
            {"text": "✍️ Yozmoqda", "callback_data": f"fake:act:{user_id}:typing"},
            {"text": "🎙 Ovoz yozmoqda", "callback_data": f"fake:act:{user_id}:voice"},
        ],
        [
            {"text": "🎬 Video yozmoqda", "callback_data": f"fake:act:{user_id}:video"},
            {"text": "⭕️ Krujok yozmoqda", "callback_data": f"fake:act:{user_id}:round"},
        ],
        [
            {"text": "🎭 Stiker tanlamoqda", "callback_data": f"fake:act:{user_id}:sticker"},
            {"text": "🎮 O'yin o'ynamoqda", "callback_data": f"fake:act:{user_id}:game"},
        ],
        [{"text": "⬅️ Orqaga", "callback_data": "fake:new"}],
    ]
    return text, {"inline_keyboard": rows}


async def _build_pick_duration_view(user_id: int, action_key: str) -> tuple[str, dict]:
    name = f"ID: {user_id}"
    try:
        if _client_ref:
            ent = await _client_ref.get_entity(user_id)
            name, _ = _entity_display(ent)
    except Exception:
        pass
    label = ACTION_META.get(action_key, ("✍️ Yozmoqda", None))[0]

    text = (
        "⏱ <b>MUDDATNI TANLANG</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>Suhbatdosh:</b> {html.escape(name)}\n"
        f"🎬 <b>Holat:</b> {label}\n\n"
        "Qancha vaqt davom etsin?"
    )
    rows = [
        [
            {"text": "10 daqiqa", "callback_data": f"fake:go:{user_id}:{action_key}:600"},
            {"text": "30 daqiqa", "callback_data": f"fake:go:{user_id}:{action_key}:1800"},
        ],
        [
            {"text": "1 soat", "callback_data": f"fake:go:{user_id}:{action_key}:3600"},
            {"text": "3 soat", "callback_data": f"fake:go:{user_id}:{action_key}:10800"},
        ],
        [
            {"text": "6 soat", "callback_data": f"fake:go:{user_id}:{action_key}:21600"},
            {"text": "12 soat", "callback_data": f"fake:go:{user_id}:{action_key}:43200"},
        ],
        [
            {"text": "1 kun (24s)", "callback_data": f"fake:go:{user_id}:{action_key}:86400"},
            {"text": "2 kun (48s)", "callback_data": f"fake:go:{user_id}:{action_key}:172800"},
        ],
        [{"text": "⬅️ Orqaga", "callback_data": f"fake:pick:{user_id}"}],
    ]
    return text, {"inline_keyboard": rows}


async def handle_notif_bot_fake_command(msg: dict):
    """Notification Botda yozilgan /fake buyrug'ini qayta ishlaydi."""
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()
    if not chat_id:
        return
    parts = text.split(maxsplit=1)
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    reply_html = await execute_fake_command(raw_args)
    kb = {"inline_keyboard": [[{"text": "🎭 Fake Action Paneli", "callback_data": "fake:home"}]]}
    await notification_service.send_message_to_chat(
        chat_id, reply_html, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
    )


async def handle_fake_callback(cq: dict):
    """Notification Botdagi `fake:*` inline tugmalarini boshqaradi."""
    cq_id = cq["id"]
    cq_data = cq.get("data", "")
    msg = cq.get("message", {})
    msg_id = msg.get("message_id")
    chat_id = msg.get("chat", {}).get("id")

    toast = None
    text, kb = None, None

    try:
        parts = cq_data.split(":")
        sub = parts[1] if len(parts) > 1 else "home"

        if sub == "home":
            text, kb = await build_fake_panel_view()
        elif sub == "new":
            text, kb = await _build_pick_contact_view()
        elif sub == "pick" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
            text, kb = await _build_pick_action_view(int(parts[2]))
        elif sub == "act" and len(parts) >= 4 and parts[2].lstrip("-").isdigit():
            text, kb = await _build_pick_duration_view(int(parts[2]), parts[3])
        elif sub == "go" and len(parts) >= 5 and parts[2].lstrip("-").isdigit() and parts[4].isdigit():
            uid = int(parts[2])
            act = parts[3]
            secs = int(parts[4])
            ent = await _client_ref.get_entity(uid) if _client_ref else None
            if ent:
                ok, res_msg = await start_fake_action(ent, act, secs)
                toast = "🎭 Boshlandi!" if ok else "⚠️ Boshlab bo'lmadi"
            else:
                toast = "⚠️ Foydalanuvchi topilmadi"
            text, kb = await build_fake_panel_view()
        elif sub == "stop" and len(parts) >= 3:
            if parts[2] == "all":
                cnt = await stop_all_fake_actions()
                toast = f"🛑 {cnt} ta sessiya to'xtatildi"
            elif parts[2].lstrip("-").isdigit():
                ok, _ = await stop_fake_action(int(parts[2]))
                toast = "🛑 To'xtatildi" if ok else "ℹ️ Sessiya topilmadi"
            text, kb = await build_fake_panel_view()

        await notification_service.answer_callback_query(cq_id, text=toast)
        if chat_id and msg_id and text:
            edited = await notification_service.edit_message_text(
                chat_id, msg_id, text, reply_markup=kb, parse_mode="HTML"
            )
            if not edited:
                await notification_service.send_message_to_chat(
                    chat_id, text, parse_mode="HTML", reply_markup=kb
                )
    except Exception as e:
        logger.error(f"FakeAction callback xatosi ({cq_data}): {e}", exc_info=True)
        await notification_service.answer_callback_query(cq_id, text="⚠️ Xatolik yuz berdi")


def _is_fake_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].split("@")[0].lower()
    return cmd == "/fake"


def register_fake_action_handlers(client):
    """Fake Action (Saved Messages + Notification Bot) handlerlari va resume jarayonini ulaydi."""
    global _client_ref
    _client_ref = client

    asyncio.create_task(_resume_persisted_sessions(client))

    # Notification Bot buyrug'i va inline callback'lari
    notification_bot_router.register_message_handler(
        matcher=_is_fake_bot_cmd,
        handler=handle_notif_bot_fake_command,
        name="notif_bot_fake_cmd",
    )
    notification_bot_router.register_callback("fake:", handle_fake_callback)
    notification_bot_router.start()

    # Userbot — FAQAT Saved Messages ichida ishlaydi (begona chatda yozilsa darhol o'chiriladi!)
    @client.on(events.NewMessage(outgoing=True, pattern=r"^/fake(?:\s+(.*))?$"))
    async def userbot_fake_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        me = await client.get_me()
        if event.chat_id != me.id:
            try:
                await event.delete()
            except Exception:
                pass
            await client.send_message(
                "me",
                "🛡 <b>Xavfsizlik eslatmasi:</b> <code>/fake</code> buyrug'i boshqaning chatida emas, "
                "faqat <b>Saved Messages</b> yoki <b>Notification Bot</b> ichida ishlatiladi!\n\n"
                "Namuna: <code>/fake @username voice 1h</code>",
                parse_mode="html",
            )
            return

        raw_args = (event.pattern_match.group(1) or "").strip()
        await event.edit("⏳ <i>Tekshirilmoqda...</i>", parse_mode="html")
        resp_html = await execute_fake_command(raw_args)
        await event.edit(resp_html, parse_mode="html")
