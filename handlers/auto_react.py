import asyncio
import html
import logging
import random
import re
import time
from typing import Optional

import aiosqlite
from telethon import events
from telethon.errors import FloodWaitError, ReactionInvalidError
from telethon.tl import types
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetFullChatRequest, SendReactionRequest
from telethon.utils import get_peer_id

import config
from database.connection import DB_PATH
from services.notification_bot_router import notification_bot_router
from services.notification_service import Priority, notification_service

logger = logging.getLogger("AutoReact")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

# Standart Telegram bepul reaksiyalari to'plami
POPULAR_REACTIONS = ["❤️", "🔥", "👍", "👏", "🎉", "🤩", "😁", "💯", "👌", "⚡", "🙏", "😍"]

_client_ref = None
# In-memory kesh: chat_id (peer_id) -> {"emoji": str, "enabled": bool, "title": str, "username": str, "chat_type": str}
_rules_cache: dict[int, dict] = {}
_global_enabled: bool = True
_reacted_groups: dict[int, float] = {}  # grouped_id -> timestamp (albomga faqat 1 marta bosish uchun)


async def init_auto_react_db():
    """Avto-reaksiya qoidalari va global sozlama jadvallarini yaratadi va keshga yuklaydi."""
    global _global_enabled
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS auto_react_rules (
                chat_id INTEGER PRIMARY KEY,
                chat_title TEXT NOT NULL,
                chat_username TEXT DEFAULT '',
                chat_type TEXT DEFAULT 'channel',
                emoji TEXT NOT NULL,
                enabled INTEGER DEFAULT 1,
                reacted_count INTEGER DEFAULT 0
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS auto_react_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        await db.execute(
            "INSERT OR IGNORE INTO auto_react_meta (key, value) VALUES ('global_enabled', '1')"
        )
        await db.commit()
    await _reload_cache()


async def _reload_cache():
    global _global_enabled, _rules_cache
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT value FROM auto_react_meta WHERE key = 'global_enabled'"
            ) as cur:
                row = await cur.fetchone()
                _global_enabled = (row["value"] == "1") if row else True

            async with db.execute("SELECT * FROM auto_react_rules ORDER BY chat_title ASC") as cur:
                rows = await cur.fetchall()
            _rules_cache = {
                int(r["chat_id"]): {
                    "chat_id": int(r["chat_id"]),
                    "title": r["chat_title"],
                    "username": r["chat_username"] or "",
                    "chat_type": r["chat_type"] or "channel",
                    "emoji": r["emoji"],
                    "enabled": bool(r["enabled"]),
                    "reacted_count": int(r["reacted_count"] or 0),
                }
                for r in rows
            }
    except Exception as e:
        logger.warning(f"AutoReact cache reload xatosi: {e}")


def get_auto_react_summary() -> dict:
    active_rules = [r for r in _rules_cache.values() if r["enabled"]]
    return {
        "global_enabled": _global_enabled,
        "total_rules": len(_rules_cache),
        "active_rules": len(active_rules),
        "rules": list(_rules_cache.values()),
    }


async def set_global_auto_react(enabled: bool):
    global _global_enabled
    await init_auto_react_db()
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            "INSERT OR REPLACE INTO auto_react_meta (key, value) VALUES ('global_enabled', ?)",
            ("1" if enabled else "0",),
        )
        await db.commit()
    _global_enabled = bool(enabled)


async def save_auto_react_rule(
    chat_id: int, title: str, username: str, chat_type: str, emoji: str, enabled: bool = True
):
    await init_auto_react_db()
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            """
            INSERT INTO auto_react_rules (chat_id, chat_title, chat_username, chat_type, emoji, enabled)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                chat_title = excluded.chat_title,
                chat_username = excluded.chat_username,
                chat_type = excluded.chat_type,
                emoji = excluded.emoji,
                enabled = excluded.enabled
            """,
            (chat_id, title, username or "", chat_type, emoji, 1 if enabled else 0),
        )
        await db.commit()
    await _reload_cache()


async def toggle_auto_react_rule(chat_id: int) -> Optional[bool]:
    await init_auto_react_db()
    rule = _rules_cache.get(chat_id)
    if not rule:
        return None
    new_val = not rule["enabled"]
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            "UPDATE auto_react_rules SET enabled = ? WHERE chat_id = ?",
            (1 if new_val else 0, chat_id),
        )
        await db.commit()
    await _reload_cache()
    return new_val


async def delete_auto_react_rule(chat_id: int) -> bool:
    await init_auto_react_db()
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        cur = await db.execute("DELETE FROM auto_react_rules WHERE chat_id = ?", (chat_id,))
        await db.commit()
        deleted = cur.rowcount > 0
    await _reload_cache()
    return deleted


async def _increment_reacted_count(chat_id: int):
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                "UPDATE auto_react_rules SET reacted_count = reacted_count + 1 WHERE chat_id = ?",
                (chat_id,),
            )
            await db.commit()
        if chat_id in _rules_cache:
            _rules_cache[chat_id]["reacted_count"] = _rules_cache[chat_id].get("reacted_count", 0) + 1
    except Exception:
        pass


async def get_chat_available_reactions(client, entity) -> tuple[str, list[str]]:
    """
    Kanal/guruh/chatda qaysi reaksiyalarga ruxsat berilganini tekshiradi.
    Returns:
      ("all", POPULAR_REACTIONS) — hamma standart reaksiyalar ochiq
      ("some", ["🔥", "👍", ...]) — faqat aniq ruxsat etilgan emojilar ro'yxati
      ("none", []) — reaksiyalar butunlay o'chirilgan
    """
    if isinstance(entity, types.User):
        return "all", list(POPULAR_REACTIONS)

    try:
        full_chat = None
        if isinstance(entity, types.Channel):
            full = await client(GetFullChannelRequest(entity))
            full_chat = getattr(full, "full_chat", None)
        elif isinstance(entity, types.Chat):
            full = await client(GetFullChatRequest(entity.id))
            full_chat = getattr(full, "full_chat", None)

        avail = getattr(full_chat, "available_reactions", None)
        if isinstance(avail, types.ChatReactionsNone):
            return "none", []
        if isinstance(avail, types.ChatReactionsSome):
            emojis = []
            for r in getattr(avail, "reactions", []) or []:
                if isinstance(r, types.ReactionEmoji) and getattr(r, "emoticon", None):
                    emojis.append(r.emoticon)
            return ("some", emojis) if emojis else ("none", [])
        if isinstance(avail, types.ChatReactionsAll):
            return "all", list(POPULAR_REACTIONS)
    except Exception as e:
        logger.debug(f"get_chat_available_reactions warning: {e}")

    return "all", list(POPULAR_REACTIONS)


def _entity_meta(entity) -> tuple[int, str, str, str]:
    peer_id = get_peer_id(entity)
    if isinstance(entity, types.User):
        title = f"{entity.first_name or ''} {entity.last_name or ''}".strip() or f"@{entity.username or peer_id}"
        return peer_id, title, (entity.username or ""), "user"
    title = getattr(entity, "title", None) or f"Chat {peer_id}"
    ctype = "channel" if getattr(entity, "broadcast", False) else "group"
    return peer_id, title, (getattr(entity, "username", None) or ""), ctype


async def resolve_target_chat(client, query: str):
    """@kanal, @username, t.me/... havola, ID yoki dialog nomi bo'yicha chat/kanal/user topadi."""
    if not client:
        return None
    raw = (query or "").strip()
    if not raw:
        return None
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})$", raw, re.IGNORECASE)
    if m:
        raw = m.group(1)

    if raw.lstrip("-").isdigit():
        try:
            return await client.get_entity(int(raw))
        except Exception:
            pass
    elif raw.startswith("@") or re.match(r"^[A-Za-z0-9_]{4,}$", raw):
        try:
            return await client.get_entity(raw)
        except Exception:
            pass

    q_low = raw.lstrip("@").lower()
    async for dlg in client.iter_dialogs(limit=150):
        ent = dlg.entity
        _, title, uname, _ = _entity_meta(ent)
        if q_low == uname.lower() or q_low in title.lower():
            return ent
    return None


async def validate_and_add_rule(client, entity, emoji: str) -> tuple[bool, str, list[str]]:
    """
    Kanal/chatda tanlangan reaksiya ruxsat etilganligini tekshiradi.
    Agar u kanalda bunday reaksiya bo'lmasa -> saqlamaydi va kanalda mavjud
    boshqa reaksiyalarni taklif qiladi!
    Returns: (ok, html_message, suggested_emojis)
    """
    peer_id, title, username, ctype = _entity_meta(entity)
    emoji = (emoji or "").strip()
    if not emoji:
        return False, "⚠️ Reaksiya emojisini ko'rsating (masalan: 🔥, ❤️, 👍).", []

    mode, allowed = await get_chat_available_reactions(client, entity)
    safe_title = html.escape(title)
    ref = f"@{html.escape(username)}" if username else f"<code>{peer_id}</code>"

    if mode == "none":
        return (
            False,
            f"🚫 <b>{safe_title}</b> ({ref}) da reaksiyalar butunlay o'chirilgan!",
            [],
        )

    if mode == "some" and emoji not in allowed:
        avail_str = " ".join(allowed[:16])
        cmd_ref = f"@{username}" if username else str(peer_id)
        return (
            False,
            f"⚠️ <b>{safe_title}</b> da {html.escape(emoji)} reaksiyasiga ruxsat yo'q!\n\n"
            f"✅ <b>Ushbu kanalda ruxsat etilgan reaksiyalar:</b>\n{avail_str}\n\n"
            f"💡 Boshqasini tanlang: <code>/autoreact add {html.escape(cmd_ref)} {allowed[0]}</code>",
            allowed[:16],
        )

    await save_auto_react_rule(peer_id, title, username, ctype, emoji, enabled=True)
    return (
        True,
        f"✅ <b>Avto-reaksiya saqlandi!</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Chat/Kanal:</b> {safe_title} ({ref})\n"
        f"❤️ <b>Reaksiya:</b> {html.escape(emoji)}\n"
        f"🔔 <i>Yangi post/xabar kelishi bilan avtomatik bosiladi.</i>",
        [],
    )


def build_rules_list_html() -> str:
    s = get_auto_react_summary()
    g_badge = "🟢 YOQIQ" if s["global_enabled"] else "🔴 O'CHIQ"
    lines = [
        f"❤️ <b>AVTO-REAKSIYA RO'YXATI</b> ({g_badge})",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not s["rules"]:
        lines.append("ℹ️ Hozircha birorta kanal yoki do'st ulanmagan.")
    else:
        for idx, r in enumerate(s["rules"], 1):
            st = "🟢" if r["enabled"] else "⚪️"
            uname = f" (@{html.escape(r['username'])})" if r["username"] else ""
            lines.append(
                f"{idx}. {st} <b>{html.escape(r['title'])}</b>{uname} — {html.escape(r['emoji'])} "
                f"(<code>{r['reacted_count']}</code> marta)"
            )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(
        "💡 <b>Buyruqlar:</b>\n"
        "• <code>/autoreact add @kanal 🔥</code>\n"
        "• <code>/autoreact del @kanal</code>\n"
        "• <code>/autoreact on</code> / <code>/autoreact off</code>"
    )
    return "\n".join(lines)


# --- NOTIFICATION BOT INTERACTIVE PANEL UI BUILDERS ---

async def build_autoreact_panel_view() -> tuple[str, dict]:
    await init_auto_react_db()
    s = get_auto_react_summary()
    g_on = s["global_enabled"]
    g_btn = "🟢 Global Avto-Reaksiya: YOQIQ" if g_on else "🔴 Global Avto-Reaksiya: O'CHIQ"

    lines = [
        "❤️ <b>AVTO-REAKSIYA BOSHQARUVI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"⚙️ <b>Umumiy holat:</b> {'🟢 YOQIQ' if g_on else '🔴 O‘CHIQ'}",
        f"📌 <b>Ulangan chatlar:</b> <code>{s['total_rules']}</code> ta (Faol: <code>{s['active_rules']}</code> ta)",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
    ]

    rows = [[{"text": g_btn, "callback_data": "ar:global"}]]

    if s["rules"]:
        for r in s["rules"][:12]:
            st = "🟢" if r["enabled"] else "⚪️"
            lines.append(
                f"• {st} <b>{html.escape(r['title'])}</b> — {html.escape(r['emoji'])} (<code>{r['reacted_count']}</code>)"
            )
            rows.append(
                [
                    {
                        "text": f"{st} {r['title'][:18]} ({r['emoji']})",
                        "callback_data": f"ar:tog:{r['chat_id']}",
                    },
                    {"text": "🎨", "callback_data": f"ar:pick:{r['chat_id']}"},
                    {"text": "🗑", "callback_data": f"ar:del:{r['chat_id']}"},
                ]
            )
    else:
        lines.append("ℹ️ Hali kanal yoki do'st qo'shilmagan.")

    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("💡 <i>Tezkor buyruq:</i> <code>/autoreact add @kanal 🔥</code>")

    rows.append([{"text": "➕ Kanal / Do'st qo'shish", "callback_data": "ar:new"}])
    rows.append(
        [
            {"text": "🔄 Yangilash", "callback_data": "ar:home"},
            {"text": "⬅️ Bosh menyu", "callback_data": "menu:home"},
        ]
    )
    return "\n".join(lines), {"inline_keyboard": rows}


async def _build_pick_chat_view() -> tuple[str, dict]:
    targets = []
    if _client_ref and _client_ref.is_connected():
        me = await _client_ref.get_me()
        try:
            async for dlg in _client_ref.iter_dialogs(limit=50):
                ent = dlg.entity
                if isinstance(ent, types.User) and (getattr(ent, "bot", False) or getattr(ent, "deleted", False) or ent.id == me.id):
                    continue
                pid, title, uname, ctype = _entity_meta(ent)
                icon = "📢" if ctype == "channel" else "👥" if ctype == "group" else "👤"
                targets.append((pid, f"{icon} {title[:22]}"))
                if len(targets) >= 10:
                    break
        except Exception as e:
            logger.debug(f"AutoReact pick chat error: {e}")

    text = (
        "📌 <b>KANAL YOKI DO'STNI TANLANG</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Ro'yxatdan tanlang (bot o'sha kanalda qaysi reaksiyalar borligini avtomatik tekshiradi) "
        "yoki qo'lda yozing:\n<code>/autoreact add @kanal 🔥</code>"
    )
    rows = []
    pair = []
    for pid, label in targets:
        pair.append({"text": label, "callback_data": f"ar:pick:{pid}"})
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([{"text": "⬅️ Orqaga", "callback_data": "ar:home"}])
    return text, {"inline_keyboard": rows}


async def _build_pick_emoji_view(chat_id: int) -> tuple[str, dict]:
    if not _client_ref:
        return "⚠️ User Client tayyor emas.", {"inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": "ar:home"}]]}

    try:
        entity = await _client_ref.get_entity(chat_id)
    except Exception:
        return "⚠️ Chat topilmadi.", {"inline_keyboard": [[{"text": "⬅️ Orqaga", "callback_data": "ar:home"}]]}

    pid, title, uname, _ = _entity_meta(entity)
    mode, allowed = await get_chat_available_reactions(entity=entity, client=_client_ref)

    if mode == "none" or not allowed:
        text = (
            f"🚫 <b>{html.escape(title)}</b> da reaksiyalar o'chirilgan!\n\n"
            "Boshqa kanal yoki chat tanlang."
        )
        return text, {"inline_keyboard": [[{"text": "⬅️ Boshqa chat tanlash", "callback_data": "ar:new"}]]}

    note = (
        "Bu kanalda faqat quyidagi reaksiyalarga ruxsat berilgan:"
        if mode == "some"
        else "Kerakli reaksiyani tanlang:"
    )
    text = (
        "❤️ <b>REAKSIYANI TANLANG</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Chat/Kanal:</b> {html.escape(title)}\n\n"
        f"{note}"
    )

    rows = []
    row = []
    for em in allowed[:16]:
        cb = f"ar:set:{pid}:{em}"
        if len(cb.encode("utf-8")) > 64:
            continue
        row.append({"text": em, "callback_data": cb})
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "⬅️ Orqaga", "callback_data": "ar:home"}])
    return text, {"inline_keyboard": rows}


async def _execute_autoreact_text_cmd(raw_args: str, current_chat_entity=None) -> tuple[str, Optional[dict]]:
    """Ham Userbot, ham Notification Bot /autoreact buyruqlari uchun yagona mantiq."""
    await init_auto_react_db()
    text = (raw_args or "").strip()
    if not text or text.lower() in ("list", "status", "holat"):
        return build_rules_list_html(), None

    tokens = text.split()
    sub = tokens[0].lower()

    if sub in ("on", "yoq", "enable"):
        await set_global_auto_react(True)
        return "🟢 <b>Avto-reaksiya tizimi YOQILDI!</b>", None

    if sub in ("off", "ochir", "disable"):
        await set_global_auto_react(False)
        return "🔴 <b>Avto-reaksiya tizimi O'CHIRILDI.</b>", None

    if sub in ("del", "remove", "rm", "ochirish"):
        if len(tokens) >= 2:
            target_q = " ".join(tokens[1:]).strip()
            ent = await resolve_target_chat(_client_ref, target_q)
            cid = get_peer_id(ent) if ent else (int(target_q) if target_q.lstrip("-").isdigit() else None)
        elif current_chat_entity is not None:
            cid = get_peer_id(current_chat_entity)
        else:
            return "⚠️ O'chirish uchun kanal yoki chatni ko'rsating: <code>/autoreact del @kanal</code>", None

        if cid is None:
            return "⚠️ Chat topilmadi.", None
        ok = await delete_auto_react_rule(cid)
        return ("🗑 Avto-reaksiya ro'yxatdan o'chirildi." if ok else "ℹ️ Bu chat ro'yxatda yo'q."), None

    if sub == "add":
        if len(tokens) == 2 and current_chat_entity is not None:
            ent = current_chat_entity
            emoji = tokens[1]
        elif len(tokens) >= 3:
            emoji = tokens[-1]
            target_q = " ".join(tokens[1:-1]).strip()
            ent = await resolve_target_chat(_client_ref, target_q)
        else:
            return (
                "⚠️ Format: <code>/autoreact add @kanal 🔥</code>\n"
                "yoki kerakli chat ichida: <code>/autoreact add 🔥</code>",
                None,
            )

        if not ent:
            return "⚠️ Kanal yoki foydalanuvchi topilmadi. `@username` to'g'riligini tekshiring.", None

        ok, msg_html, suggested = await validate_and_add_rule(_client_ref, ent, emoji)
        kb = None
        if not ok and suggested:
            pid = get_peer_id(ent)
            rows, row = [], []
            for em in suggested[:12]:
                cb = f"ar:set:{pid}:{em}"
                if len(cb.encode("utf-8")) <= 64:
                    row.append({"text": em, "callback_data": cb})
                    if len(row) == 4:
                        rows.append(row)
                        row = []
            if row:
                rows.append(row)
            if rows:
                kb = {"inline_keyboard": rows}
        return msg_html, kb

    return build_rules_list_html(), None


async def handle_notif_bot_autoreact_cmd(msg: dict):
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()
    if not chat_id:
        return
    parts = text.split(maxsplit=1)
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    reply_html, kb = await _execute_autoreact_text_cmd(raw_args)
    if kb is None:
        kb = {"inline_keyboard": [[{"text": "❤️ Avto-Reaksiya Paneli", "callback_data": "ar:home"}]]}
    await notification_service.send_message_to_chat(
        chat_id, reply_html, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
    )


async def handle_autoreact_callback(cq: dict):
    cq_id = cq["id"]
    cq_data = cq.get("data", "")
    msg = cq.get("message", {})
    msg_id = msg.get("message_id")
    chat_id = msg.get("chat", {}).get("id")

    toast = None
    text, kb = None, None
    try:
        parts = cq_data.split(":", 3)
        sub = parts[1] if len(parts) > 1 else "home"

        if sub == "home":
            text, kb = await build_autoreact_panel_view()
        elif sub == "global":
            await set_global_auto_react(not _global_enabled)
            toast = "🟢 Avto-Reaksiya YOQILDI" if _global_enabled else "🔴 Avto-Reaksiya O'CHIRILDI"
            text, kb = await build_autoreact_panel_view()
        elif sub == "new":
            text, kb = await _build_pick_chat_view()
        elif sub == "pick" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
            text, kb = await _build_pick_emoji_view(int(parts[2]))
        elif sub == "set" and len(parts) >= 4 and parts[2].lstrip("-").isdigit():
            pid = int(parts[2])
            emoji = parts[3]
            ent = await _client_ref.get_entity(pid) if _client_ref else None
            if ent:
                ok, _, _ = await validate_and_add_rule(_client_ref, ent, emoji)
                toast = f"✅ {emoji} saqlandi!" if ok else "⚠️ Bu reaksiya ruxsat etilmagan"
            text, kb = await build_autoreact_panel_view()
        elif sub == "tog" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
            new_st = await toggle_auto_react_rule(int(parts[2]))
            toast = "🟢 Yoqildi" if new_st else "⚪️ To'xtatildi"
            text, kb = await build_autoreact_panel_view()
        elif sub == "del" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
            await delete_auto_react_rule(int(parts[2]))
            toast = "🗑 O'chirildi"
            text, kb = await build_autoreact_panel_view()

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
        logger.error(f"AutoReact callback xatosi ({cq_data}): {e}", exc_info=True)
        await notification_service.answer_callback_query(cq_id, text="⚠️ Xatolik yuz berdi")


def _is_autoreact_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    return text.split()[0].split("@")[0].lower() == "/autoreact"


def register_auto_react_handlers(client):
    """Avto-Reaksiya listener, /autoreact buyrug'i va Notification Bot boshqaruvini ulaydi."""
    global _client_ref
    _client_ref = client

    asyncio.create_task(init_auto_react_db())

    notification_bot_router.register_message_handler(
        matcher=_is_autoreact_bot_cmd,
        handler=handle_notif_bot_autoreact_cmd,
        name="notif_bot_autoreact_cmd",
    )
    notification_bot_router.register_callback("ar:", handle_autoreact_callback)
    notification_bot_router.start()

    # 1. Userbot /autoreact buyrug'i
    @client.on(events.NewMessage(outgoing=True, pattern=r"^/autoreact(?:\s+(.*))?$"))
    async def userbot_autoreact_cmd(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return
        raw_args = (event.pattern_match.group(1) or "").strip()
        me = await client.get_me()
        cur_ent = None if event.chat_id == me.id else await event.get_chat()

        # Maxfiylik: boshqa chatda yozilganda buyruqni o'chirib, javobni Saved Messages'ga berish
        if event.chat_id != me.id:
            try:
                await event.delete()
            except Exception:
                pass
            reply_html, _ = await _execute_autoreact_text_cmd(raw_args, current_chat_entity=cur_ent)
            await client.send_message("me", reply_html, parse_mode="html")
            return

        reply_html, _ = await _execute_autoreact_text_cmd(raw_args, current_chat_entity=None)
        await event.edit(reply_html, parse_mode="html")

    # 2. Yangi post / xabar kelganda avtomatik reaksiya bosish
    @client.on(events.NewMessage)
    async def auto_react_listener(event):
        if not _global_enabled:
            return

        cid = event.chat_id
        rule = _rules_cache.get(cid)
        if not rule or not rule.get("enabled"):
            return

        # Shaxsiy chatda o'z xabarlarimizga emas, faqat suhbatdosh xabariga bosamiz
        if event.is_private and event.out:
            return

        # Albom (media group) postiga faqat 1 marta reaksiya bosish
        gid = getattr(event.message, "grouped_id", None)
        if gid:
            now = time.time()
            # Eski yozuvlarni tozalash
            for k in [k for k, ts in _reacted_groups.items() if now - ts > 60]:
                _reacted_groups.pop(k, None)
            if gid in _reacted_groups:
                return
            _reacted_groups[gid] = now

        emoji = rule["emoji"]
        await asyncio.sleep(random.uniform(1.5, 3.0))

        try:
            input_peer = await client.get_input_entity(cid)
            await client(
                SendReactionRequest(
                    peer=input_peer,
                    msg_id=event.id,
                    reaction=[types.ReactionEmoji(emoticon=emoji)],
                )
            )
            await _increment_reacted_count(cid)
        except ReactionInvalidError:
            # Kanal admini ushbu reaksiyani keyinroq o'chirib qo'ygan bo'lsa —
            # kanalda qolgan ruxsat etilgan reaksiyalarni Notification Bot orqali taklif qilamiz!
            logger.warning(f"AutoReact ReactionInvalidError: {rule['title']} da {emoji} ruxsat etilmagan.")
            try:
                ent = await client.get_entity(cid)
                mode, allowed = await get_chat_available_reactions(client, ent)
                await toggle_auto_react_rule(cid)  # Xato takrorlanmasligi uchun pauza
                if notification_service.is_configured():
                    rows, row = [], []
                    for em in allowed[:12]:
                        cb = f"ar:set:{cid}:{em}"
                        if len(cb.encode("utf-8")) <= 64:
                            row.append({"text": em, "callback_data": cb})
                            if len(row) == 4:
                                rows.append(row)
                                row = []
                    if row:
                        rows.append(row)
                    kb = {"inline_keyboard": rows} if rows else None
                    avail_text = " ".join(allowed[:12]) if allowed else "Reaksiyalar o'chirilgan"
                    msg_text = (
                        f"⚠️ <b>Avto-reaksiya pauza qilindi</b>\n\n"
                        f"📌 <b>Kanal:</b> {html.escape(rule['title'])}\n"
                        f"❌ <b>Sabab:</b> {html.escape(emoji)} reaksiyasi bu kanalda endi mavjud emas.\n\n"
                        f"✅ <b>Mavjud reaksiyalar (tanlang):</b> {avail_text}"
                    )
                    await notification_service.send_message_to_chat(
                        config.NOTIFICATION_CHAT_ID,
                        msg_text,
                        parse_mode="HTML",
                        reply_markup=kb,
                    )
            except Exception as inner_e:
                logger.debug(f"AutoReact fallback notify error: {inner_e}")
        except FloodWaitError as fw:
            logger.warning(f"AutoReact FloodWait ({cid}): {fw.seconds}s")
            await asyncio.sleep(min(fw.seconds + 1, 30))
        except Exception as e:
            logger.debug(f"AutoReact send warning ({cid}): {e}")
