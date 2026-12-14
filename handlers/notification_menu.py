import asyncio
import html
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
import psutil

import config
from database.connection import DB_PATH
from handlers.always_online import (
    get_always_online_telemetry,
    is_always_online_enabled,
    set_always_online_status,
)
from handlers.auto_react import get_auto_react_summary
from handlers.auto_reply import get_auto_reply_info, set_auto_reply_enabled
from handlers.contact_mutual import (
    get_meta as get_contact_meta,
    init_contact_mutual_db,
    set_meta as set_contact_meta,
)
from handlers.fake_action import get_active_sessions_snapshot
from handlers.live_bio import is_live_bio_enabled, set_live_bio_enabled
from handlers.tempmail import get_tempmail_summary
from handlers.status import START_TIME
from services import stat_db
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service
from services.stat_service import calculate_online_time, get_period_bounds
from services.prince_bridge import get_prince_bridge

logger = logging.getLogger("NotificationMenu")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

_telethon_client = None
_PROCESSED_CONFIRM_CBS: dict[str, float] = {}
_CONFIRM_CB_TTL_SEC = 600.0


def _claim_prince_callback(conf_id: str) -> bool:
    """Confirmation inline tugmasini qayta bosish (replay) dan himoyalaydi."""
    now = time.monotonic()
    expired = [k for k, ts in _PROCESSED_CONFIRM_CBS.items() if now - ts > _CONFIRM_CB_TTL_SEC]
    for k in expired:
        _PROCESSED_CONFIRM_CBS.pop(k, None)
    if conf_id in _PROCESSED_CONFIRM_CBS:
        return False
    _PROCESSED_CONFIRM_CBS[conf_id] = now
    return True


def _cmd_matches(msg: dict, commands: tuple[str, ...]) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    first = text.split()[0].split("@")[0].lower()
    return first in commands


def _format_money(amount: float) -> str:
    return f"{int(amount):,} so'm".replace(",", " ")


def _get_dashboard_url() -> str:
    url = str(getattr(config, "PRINCE_DASHBOARD_URL", "") or "").strip()
    if url.startswith("https://"):
        return url
    return ""


def _dashboard_webapp_button(label: str = "🖥 PRINCE AI Dashboard") -> dict | None:
    url = _get_dashboard_url()
    if not url:
        return None
    return {"text": label, "web_app": {"url": url}}


async def _build_home_menu() -> tuple[str, dict]:
    """Boshqaruv panelining bosh sahifasi matni va inline tugmalari."""
    online_on = await is_always_online_enabled()
    online_tel = get_always_online_telemetry()
    ar_info = get_auto_reply_info()
    cw_enabled = (await get_contact_meta("enabled", "1")) == "1"
    lb_enabled = await is_live_bio_enabled()

    uptime_str = str(timedelta(seconds=int(time.time() - START_TIME)))
    client_ok = bool(_telethon_client and _telethon_client.is_connected())
    client_badge = "🟢 Online" if client_ok else "🟡 Qayta ulanmoqda..."

    if online_on:
        ago = online_tel["last_ping_ago_sec"]
        ping_note = f"{ago}s oldin" if ago is not None else "tayyorlanmoqda"
        online_line = f"🟢 <b>Always Online:</b> YOQIQ ✅ (<code>{ping_note}</code>)"
        online_btn = "🟢 Always Online: YOQIQ"
    else:
        online_line = "⚪️ <b>Always Online:</b> O'CHIQ"
        online_btn = "⚪️ Always Online: O'CHIQ"

    if ar_info["enabled"]:
        preview_msg = html.escape(ar_info["message"][:35])
        if len(ar_info["message"]) > 35:
            preview_msg += "..."
        ar_line = f'🟢 <b>Auto-Reply:</b> YOQIQ ✅ (<i>"{preview_msg}"</i>)'
        ar_btn = "🟢 Auto-Reply: YOQIQ"
    else:
        ar_line = "🔴 <b>Auto-Reply:</b> O'CHIQ"
        ar_btn = "🔴 Auto-Reply: O'CHIQ"

    cw_line = "🔔 <b>Kontakt kuzatuvi:</b> YOQIQ ✅" if cw_enabled else "🔕 <b>Kontakt kuzatuvi:</b> O'CHIQ"
    cw_btn = "🔔 Kontakt kuzatuvi: YOQIQ" if cw_enabled else "🔕 Kontakt kuzatuvi: O'CHIQ"

    lb_line = "🕒 <b>Live Bio (Soat):</b> YOQIQ ✅ (<code>| HH:MM</code>)" if lb_enabled else "🕒 <b>Live Bio (Soat):</b> O'CHIQ"
    lb_btn = "🕒 Live Bio (Soat): YOQIQ" if lb_enabled else "🕒 Live Bio (Soat): O'CHIQ"

    fake_active = get_active_sessions_snapshot()
    fake_cnt = len(fake_active)
    fake_line = f"🎭 <b>Fake Action:</b> <code>{fake_cnt} ta faol</code> 🔥" if fake_cnt else "🎭 <b>Fake Action:</b> Faol emas"
    fake_btn = f"🎭 Fake Action ({fake_cnt} ta faol)" if fake_cnt else "🎭 Fake Action"

    ar_sum = get_auto_react_summary()
    if ar_sum["global_enabled"]:
        react_line = f"❤️ <b>Avto-Reaksiya:</b> YOQIQ ✅ (<code>{ar_sum['active_rules']}</code> ta chat)"
        react_btn = f"❤️ Avto-Reaksiya ({ar_sum['active_rules']} ta)"
    else:
        react_line = f"🤍 <b>Avto-Reaksiya:</b> O'CHIQ (<code>{ar_sum['total_rules']}</code> ta chat)"
        react_btn = "🤍 Avto-Reaksiya: O'CHIQ"

    tm_sum = await get_tempmail_summary()
    if tm_sum["active"]:
        tm_line = f"📧 <b>TempMail:</b> <code>{html.escape(tm_sum['address'])}</code> ({tm_sum['remaining']})"
        tm_btn = f"📧 TempMail ({tm_sum['received_count']} xat)"
    else:
        tm_line = "📧 <b>TempMail:</b> Faol emas"
        tm_btn = "📧 TempMail (Yaratish)"

    now_str = datetime.now(TZ).strftime("%H:%M:%S")
    text = (
        "🎛 <b>USERBOT BOSHQARUV PANELI</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🤖 <b>User Client:</b> {client_badge}\n"
        f"⏱ <b>Uptime:</b> <code>{uptime_str}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{online_line}\n"
        f"{ar_line}\n"
        f"{cw_line}\n"
        f"{lb_line}\n"
        f"{fake_line}\n"
        f"{react_line}\n"
        f"{tm_line}\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🕒 <i>Yangilandi: {now_str}</i>"
    )

    rows = []
    dash_btn = _dashboard_webapp_button("🖥 PRINCE AI Dashboard (Mini App)")
    if dash_btn:
        rows.append([dash_btn])
    rows.extend(
        [
            [{"text": online_btn, "callback_data": "menu:toggle:online"}],
            [{"text": ar_btn, "callback_data": "menu:toggle:autoreply"}],
            [{"text": cw_btn, "callback_data": "menu:toggle:contactwatch"}],
            [{"text": lb_btn, "callback_data": "menu:toggle:livebio"}],
            [{"text": fake_btn, "callback_data": "fake:home"}],
            [{"text": react_btn, "callback_data": "ar:home"}],
            [{"text": tm_btn, "callback_data": "tm:home"}],
            [{"text": "🛡 PRINCE AI & Tasdiqlar", "callback_data": "menu:view:prince"}],
            [
                {"text": "📊 Bugungi Stat", "callback_data": "menu:view:stat"},
                {"text": "🎯 Vazifalar", "callback_data": "menu:view:tasks"},
            ],
            [
                {"text": "📚 Deadlinelar", "callback_data": "menu:view:deadlines"},
                {"text": "💰 Xarajatlar", "callback_data": "menu:view:expenses"},
            ],
            [
                {"text": "🖥 Server Holati", "callback_data": "menu:view:server"},
                {"text": "🔄 Yangilash", "callback_data": "menu:home"},
            ],
        ]
    )
    keyboard = {"inline_keyboard": rows}
    return text, keyboard


async def _build_prince_view() -> tuple[str, dict]:
    bridge = get_prince_bridge()
    if not bridge.is_ready:
        return (
            "🛡 <b>PRINCE AI CORE</b>\n━━━━━━━━━━━━━━━━━━━━━━━━\n⚪️ Bridge o'chirilgan (<code>PRINCE_BRIDGE_ENABLED=false</code>).",
            _detail_keyboard("menu:view:prince"),
        )
    ov = await bridge.get_overview()
    confs = await bridge.list_pending_confirmations() or []
    if not ov:
        return (
            "🛡 <b>PRINCE AI CORE</b>\n━━━━━━━━━━━━━━━━━━━━━━━━\n⚠️ Core API (<code>127.0.0.1:8100</code>) hozircha javob bermadi.",
            _detail_keyboard("menu:view:prince"),
        )
    ai_calls = (ov.get("ai_usage_30d") or {}).get("total_calls", 0)
    lines = [
        "🛡 <b>PRINCE AI EKOTIZIMI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"🟢 <b>Core API:</b> Online",
        f"🎯 <b>Ochiq vazifalar:</b> <code>{ov.get('open_tasks', 0)}</code>",
        f"⏰ <b>Faol eslatmalar:</b> <code>{ov.get('pending_reminders', 0)}</code>",
        f"💻 <b>Qurilmalar:</b> <code>{ov.get('devices_online', 0)}/{ov.get('devices_total', 0)}</code>",
        f"🤖 <b>AI so'rovlar (30k):</b> <code>{ai_calls}</code>",
        f"🔐 <b>Kutilayotgan tasdiqlar:</b> <code>{len(confs)}</code>",
    ]
    kb_rows = []
    if confs:
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
        for c in confs[:4]:
            cid = c["id"]
            lvl = c.get("risk_level", 2)
            summ = html.escape(str(c.get("human_summary", c.get("tool_name", "")))[:90])
            lines.append(f"• <b>[L{lvl}]</b> {summ}")
            if lvl < 3:
                kb_rows.append([
                    {"text": f"✅ Tasdiqlash ({cid[:6]})", "callback_data": f"menu:prince:approve:{cid}"},
                    {"text": f"❌ Rad ({cid[:6]})", "callback_data": f"menu:prince:reject:{cid}"},
                ])
            else:
                lines.append("  <i>🔒 LEVEL 3: PIN tasdiq Dashboard orqali bajariladi.</i>")
                kb_rows.append([{"text": f"❌ Rad etish ({cid[:6]})", "callback_data": f"menu:prince:reject:{cid}"}])
    dash_btn = _dashboard_webapp_button("🖥 Dashboardni ochish (Mini App)")
    if dash_btn:
        kb_rows.append([dash_btn])
    kb_rows.append([
        {"text": "🔄 Yangilash", "callback_data": "menu:view:prince"},
        {"text": "⬅️ Bosh menyu", "callback_data": "menu:home"},
    ])
    return "\n".join(lines), {"inline_keyboard": kb_rows}


def _detail_keyboard(refresh_cb: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "🔄 Yangilash", "callback_data": refresh_cb},
                {"text": "⬅️ Bosh menyu", "callback_data": "menu:home"},
            ]
        ]
    }


async def _build_stat_view() -> tuple[str, dict]:
    start_ts, end_ts, tz, now_local, _, date_label = get_period_bounds("today")
    messages = stat_db.get_today_messages(start_ts, end_ts)

    if not messages:
        text = (
            f"📊 <b>BUGUNGI STATISTIKA ({date_label})</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "ℹ️ Bugun shaxsiy chatlarda hali xabar qayd etilmadi."
        )
        return text, _detail_keyboard("menu:view:stat")

    incoming = sum(1 for m in messages if not m["is_outgoing"])
    outgoing = sum(1 for m in messages if m["is_outgoing"])
    chat_counter = defaultdict(int)
    chat_names = {}
    for m in messages:
        cid = m["chat_id"]
        chat_counter[cid] += 1
        if m.get("chat_name") and cid not in chat_names:
            chat_names[cid] = m["chat_name"]

    top_cid = max(chat_counter, key=chat_counter.get)
    top_name = html.escape(chat_names.get(top_cid, f"ID: {top_cid}"))

    heartbeats = stat_db.get_today_heartbeats(start_ts, end_ts) + [m["timestamp"] for m in messages]
    online_sec = calculate_online_time(heartbeats)
    hrs, rem = divmod(online_sec, 3600)
    mins = rem // 60
    online_str = f"{hrs} soat {mins} daqiqa" if hrs else f"{mins} daqiqa"

    text = (
        f"📊 <b>BUGUNGI STATISTIKA ({date_label})</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📥 <b>Kiruvchi xabarlar:</b> <code>{incoming}</code>\n"
        f"📤 <b>Chiquvchi xabarlar:</b> <code>{outgoing}</code>\n"
        f"💬 <b>Jami xabarlar:</b> <code>{len(messages)}</code>\n"
        f"👥 <b>Faol chatlar:</b> <code>{len(chat_counter)}</code> ta\n"
        f"🏆 <b>Eng faol suhbatdosh:</b> {top_name} (<code>{chat_counter[top_cid]}</code> ta)\n"
        f"🟢 <b>Taxminiy faol vaqt:</b> <code>{online_str}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>To'liq AI tahlil uchun Userbotda /stat yozing.</i>"
    )
    return text, _detail_keyboard("menu:view:stat")


async def _build_tasks_view() -> tuple[str, dict]:
    uid = OWNER_ID
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        db.row_factory = aiosqlite.Row
        if uid:
            cur = await db.execute(
                "SELECT id, task, status FROM tasks WHERE user_id = ? AND status != 'DONE' ORDER BY id DESC LIMIT 15",
                (uid,),
            )
        else:
            cur = await db.execute(
                "SELECT id, task, status FROM tasks WHERE status != 'DONE' ORDER BY id DESC LIMIT 15"
            )
        rows = await cur.fetchall()

    icons = {"TODO": "⏳", "IN_PROGRESS": "🔄", "DONE": "✅"}
    if not rows:
        text = (
            "🎯 <b>FAOL VAZIFALAR (TASKS)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🎉 Barcha vazifalar bajarilgan yoki faol vazifa yo'q!"
        )
    else:
        lines = ["🎯 <b>FAOL VAZIFALAR (TASKS)</b>", "━━━━━━━━━━━━━━━━━━━━━━━━"]
        for r in rows:
            ic = icons.get(r["status"], "⏳")
            lines.append(f"{ic} <code>#{r['id']}</code> [{r['status']}] {html.escape(r['task'])}")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("<i>Yangi vazifa qo'shish: Userbotda /todo &lt;matn&gt;</i>")
        text = "\n".join(lines)

    return text, _detail_keyboard("menu:view:tasks")


async def _build_deadlines_view() -> tuple[str, dict]:
    today = datetime.now(TZ).date()
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT id, subject, title, deadline_date FROM study_deadlines WHERE is_done = 0 ORDER BY deadline_date ASC LIMIT 15"
        )
        rows = await cur.fetchall()

    if not rows:
        text = (
            "📚 <b>O'QISH TOPSHIRIQLARI (DEADLINES)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🎉 Hozircha faol muddatlar yo'q!"
        )
    else:
        lines = ["📚 <b>O'QISH TOPSHIRIQLARI (DEADLINES)</b>", "━━━━━━━━━━━━━━━━━━━━━━━━"]
        for r in rows:
            try:
                d_date = datetime.strptime(r["deadline_date"], "%Y-%m-%d").date()
                diff = (d_date - today).days
                if diff < 0:
                    badge = f"⚠️ {abs(diff)} kun o'tgan"
                elif diff == 0:
                    badge = "🚨 BUGUN!"
                elif diff == 1:
                    badge = "⏳ Ertaga!"
                else:
                    badge = f"{diff} kun qoldi"
            except Exception:
                badge = r["deadline_date"]
            lines.append(
                f"• <code>#{r['id']}</code> <b>{html.escape(r['subject'])}:</b> "
                f"{html.escape(r['title'])} (<code>{badge}</code>)"
            )
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
        text = "\n".join(lines)

    return text, _detail_keyboard("menu:view:deadlines")


async def _build_expenses_view() -> tuple[str, dict]:
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        db.row_factory = aiosqlite.Row
        if OWNER_ID:
            cur_today = await db.execute(
                """
                SELECT id, amount, category, time(created_at, 'localtime') as exp_time
                FROM expenses
                WHERE user_id = ? AND date(created_at, 'localtime') = date('now', 'localtime')
                ORDER BY id DESC LIMIT 12
                """,
                (OWNER_ID,),
            )
            cur_month = await db.execute(
                """
                SELECT COALESCE(SUM(amount), 0) as total_m, COUNT(id) as cnt_m
                FROM expenses
                WHERE user_id = ? AND strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime')
                """,
                (OWNER_ID,),
            )
        else:
            cur_today = await db.execute(
                """
                SELECT id, amount, category, time(created_at, 'localtime') as exp_time
                FROM expenses
                WHERE date(created_at, 'localtime') = date('now', 'localtime')
                ORDER BY id DESC LIMIT 12
                """
            )
            cur_month = await db.execute(
                """
                SELECT COALESCE(SUM(amount), 0) as total_m, COUNT(id) as cnt_m
                FROM expenses
                WHERE strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime')
                """
            )
        today_rows = await cur_today.fetchall()
        month_row = await cur_month.fetchone()

    total_today = sum(float(r["amount"]) for r in today_rows)
    total_month = float(month_row["total_m"] or 0)
    cnt_month = int(month_row["cnt_m"] or 0)

    lines = [
        "💰 <b>XARAJATLAR HISOBOTI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📅 <b>Bugungi jami:</b> <code>{_format_money(total_today)}</code>",
        f"📆 <b>Joriy oy jami:</b> <code>{_format_money(total_month)}</code> ({cnt_month} ta)",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if not today_rows:
        lines.append("🟢 Bugun hali xarajat kiritilmadi.")
    else:
        for r in today_rows:
            lines.append(
                f"• <code>[{r['exp_time']}]</code> {html.escape(r['category'])}: "
                f"<b>{_format_money(float(r['amount']))}</b>"
            )
    text = "\n".join(lines)
    return text, _detail_keyboard("menu:view:expenses")


async def _build_server_view() -> tuple[str, dict]:
    uptime_str = str(timedelta(seconds=int(time.time() - START_TIME)))
    cpu = psutil.cpu_percent(interval=None)
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    client_ok = bool(_telethon_client and _telethon_client.is_connected())

    online_on = await is_always_online_enabled()
    tel = get_always_online_telemetry()
    ago = tel["last_ping_ago_sec"]
    ping_str = f"{ago}s oldin" if ago is not None else "Hali yuborilmagan"
    err_str = f"\n⚠️ <b>Oxirgi xato:</b> <code>{html.escape(tel['last_error'])}</code>" if tel["last_error"] else ""

    online_word = "YOQIQ" if online_on else "O'CHIQ"

    text = (
        "🖥 <b>SERVER VA TIZIM HOLATI</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🟢 <b>User Client (Telethon):</b> {'CONNECTED ✅' if client_ok else 'RECONNECTING ⚠️'}\n"
        f"🔔 <b>Notification Bot:</b> ONLINE ✅\n"
        f"⏱ <b>Uptime:</b> <code>{uptime_str}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚙️ <b>CPU:</b> <code>{cpu}%</code>\n"
        f"🧠 <b>RAM:</b> <code>{ram.percent}%</code> ({ram.used // (1024**2)} / {ram.total // (1024**2)} MB)\n"
        f"💾 <b>Disk:</b> <code>{disk.percent}%</code> (Bo'sh: {disk.free // (1024**3)} GB)\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🟢 <b>Always Online:</b> {online_word}\n"
        f"📡 <b>Oxirgi ping:</b> <code>{ping_str}</code> | Jami: <code>{tel['ping_count']}</code> | "
        f"Tiklashlar: <code>{tel['reactive_rescues']}</code>"
        f"{err_str}"
    )
    return text, _detail_keyboard("menu:view:server")


async def handle_menu_command(msg: dict):
    """Notification Botga /menu yuborilganda Boshqaruv Panelini ochadi."""
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    if not chat_id:
        return
    text, kb = await _build_home_menu()
    await notification_service.send_message_to_chat(
        chat_id, text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
    )


async def handle_dashboard_command(msg: dict):
    """Notification Botda /dashboard yoki /app yuborilganda Mini App tugmasini yuboradi."""
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    if not chat_id:
        return
    dash_btn = _dashboard_webapp_button("🖥 PRINCE AI Dashboardni ochish")
    if not dash_btn:
        await notification_service.send_message_to_chat(
            chat_id,
            "⚠️ <code>PRINCE_DASHBOARD_URL</code> HTTPS manzili sozlanmagan.",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        return
    text = (
        "🖥 <b>PRINCE AI — Telegram Mini App</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Quyidagi tugmani bosib shaxsiy <b>PRINCE AI Dashboard</b> ni to'g'ridan-to'g'ri Telegram ichida oching.\n\n"
        "🔐 <i>Avto-kirish Telegram HMAC-SHA256 imzosi orqali faqat sizning akkauntingiz uchun himoyalangan.</i>\n"
        "📡 <i>Eslatma: Dashboard xavfsizlik uchun faqat Tailscale tarmog'ida ochiladi — telefoningizda Tailscale yoqiq bo'lsin.</i>"
    )
    kb = {
        "inline_keyboard": [
            [dash_btn],
            [{"text": "🎛 Userbot Menyusi", "callback_data": "menu:home"}],
        ]
    }
    await notification_service.send_message_to_chat(
        chat_id, text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
    )


async def handle_start_help_command(msg: dict):
    """Notification Botda /start va /help xabari (Mini App va boshqaruv paneli tugmalari bilan)."""
    chat_id = msg.get("chat", {}).get("id")
    if not chat_id:
        return
    help_msg = (
        "🔔 <b>Notification Bot faol!</b>\n\n"
        "• 🖥 <b>/dashboard</b> — PRINCE AI Web Dashboard (Telegram Mini App)\n"
        "• 🎛 <b>/menu</b> — Userbot Boshqaruv Paneli (Always Online, Auto-Reply, Live Bio, Kontakt kuzatuvi, Fake Action, Avto-Reaksiya, Statistika, Vazifalar, Xarajatlar)\n"
        "• 🎭 <b>/fake</b> — Masofadan soxta <i>yozmoqda/ovoz/krujok</i> boshqaruvi\n"
        "• ❤️ <b>/autoreact</b> — Kanallar va do'stlarga avto-reaksiya boshqaruvi\n"
        "• 🎵 <b>Yandex Music:</b> Istalgan <code>music.yandex.ru / .uz</code> havolasini yuborsangiz trek ma'lumoti, muqova, rasmiy preview va platforma havolalarini qaytaraman.\n"
        "• 🗑 AntiDelete, Deadlinelar va Kontakt o'zgarishi bildirishnomalari ham shu yerga keladi."
    )
    rows = []
    dash_btn = _dashboard_webapp_button("🖥 PRINCE AI Dashboard (Mini App)")
    if dash_btn:
        rows.append([dash_btn])
    rows.append([{"text": "🎛 Boshqaruv Panelini ochish", "callback_data": "menu:home"}])
    kb = {"inline_keyboard": rows}
    await notification_service.send_message_to_chat(
        chat_id, help_msg, parse_mode="HTML", reply_markup=kb
    )


async def handle_menu_callback(cq: dict):
    """Boshqaruv panelidagi barcha `menu:*` inline tugmalarini qayta ishlaydi."""
    cq_id = cq["id"]
    cq_data = cq.get("data", "")
    msg = cq.get("message", {})
    msg_id = msg.get("message_id")
    chat_id = msg.get("chat", {}).get("id")

    toast = None
    text, kb = None, None

    try:
        if cq_data == "menu:home":
            text, kb = await _build_home_menu()
            toast = "Yangilandi 🔄"

        elif cq_data == "menu:toggle:online":
            curr = await is_always_online_enabled()
            new_state = not curr
            await set_always_online_status(new_state)
            text, kb = await _build_home_menu()
            toast = "🟢 Always Online YOQILDI" if new_state else "⚪️ Always Online O'CHIRILDI"

        elif cq_data == "menu:toggle:autoreply":
            curr = get_auto_reply_info()["enabled"]
            new_state = not curr
            await set_auto_reply_enabled(new_state)
            text, kb = await _build_home_menu()
            toast = "🟢 Auto-Reply YOQILDI" if new_state else "🔴 Auto-Reply O'CHIRILDI"

        elif cq_data == "menu:toggle:contactwatch":
            await init_contact_mutual_db()
            curr = (await get_contact_meta("enabled", "1")) == "1"
            new_state = not curr
            await set_contact_meta("enabled", "1" if new_state else "0")
            text, kb = await _build_home_menu()
            toast = "🔔 Kontakt kuzatuvi YOQILDI" if new_state else "🔕 Kontakt kuzatuvi O'CHIRILDI"

        elif cq_data == "menu:toggle:livebio":
            curr = await is_live_bio_enabled()
            new_state = not curr
            await set_live_bio_enabled(new_state)
            text, kb = await _build_home_menu()
            toast = "🕒 Live Bio (Soat) YOQILDI" if new_state else "⚪️ Live Bio (Soat) O'CHIRILDI"

        elif cq_data == "menu:view:stat":
            text, kb = await _build_stat_view()
        elif cq_data == "menu:view:tasks":
            text, kb = await _build_tasks_view()
        elif cq_data == "menu:view:deadlines":
            text, kb = await _build_deadlines_view()
        elif cq_data == "menu:view:expenses":
            text, kb = await _build_expenses_view()
        elif cq_data == "menu:view:server":
            text, kb = await _build_server_view()
        elif cq_data == "menu:view:prince":
            text, kb = await _build_prince_view()
        elif cq_data.startswith("menu:prince:approve:"):
            cid = cq_data.split("menu:prince:approve:", 1)[1]
            if not _claim_prince_callback(cid):
                toast = "⏳ Bu tasdiqlash allaqachon qayta ishlangan"
            else:
                res = await get_prince_bridge().approve_confirmation(cid)
                toast = "✅ Amal tasdiqlandi va bajarildi" if res else "⚠️ Tasdiqlab bo'lmadi (PIN kerak yoki muddati o'tgan)"
            text, kb = await _build_prince_view()
        elif cq_data.startswith("menu:prince:reject:"):
            cid = cq_data.split("menu:prince:reject:", 1)[1]
            if not _claim_prince_callback(cid):
                toast = "⏳ Bu tasdiqlash allaqachon qayta ishlangan"
            else:
                res = await get_prince_bridge().reject_confirmation(cid)
                toast = "❌ Amal rad etildi" if res else "⚠️ Rad etib bo'lmadi"
            text, kb = await _build_prince_view()
        else:
            toast = "Noma'lum tugma"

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
        logger.error(f"NotificationMenu callback xatosi ({cq_data}): {e}", exc_info=True)
        await notification_service.answer_callback_query(cq_id, text="⚠️ Xatolik yuz berdi")


async def _sync_bot_commands():
    """@PrinceNotification_bot buyruqlari va doimiy Dashboard Mini App Menu Button'ini sozlaydi."""
    token = getattr(config, "NOTIFICATION_BOT_TOKEN", "")
    if not token:
        return
    cmd_url = f"https://api.telegram.org/bot{token}/setMyCommands"
    payload = {
        "commands": [
            {"command": "dashboard", "description": "PRINCE AI Web Dashboard (Mini App)"},
            {"command": "menu", "description": "Userbot Boshqaruv Paneli"},
            {"command": "fake", "description": "Fake Action (yozmoqda/ovoz) boshqaruvi"},
            {"command": "autoreact", "description": "Avto-reaksiya (kanallar/do'stlar)"},
            {"command": "tempmail", "description": "Vaqtinchalik email va OTP qabul qilish"},
            {"command": "getpost", "description": "Kanal postini Saved Messagesga saqlash"},
            {"command": "lyrics", "description": "Qo'shiq matnini (lyrics) topish"},
            {"command": "sketch", "description": "Rasmni qalam chizmasi / Pixel Art qilish"},
            {"command": "help", "description": "Bot imkoniyatlari haqida"},
        ]
    }
    dash_url = _get_dashboard_url()
    chat_id_raw = str(getattr(config, "NOTIFICATION_CHAT_ID", "") or OWNER_ID or "").strip()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
            await s.post(cmd_url, json=payload)
            if dash_url:
                menu_url = f"https://api.telegram.org/bot{token}/setChatMenuButton"
                menu_payload: dict = {
                    "menu_button": {
                        "type": "web_app",
                        "text": "Dashboard",
                        "web_app": {"url": dash_url},
                    }
                }
                if chat_id_raw.lstrip("-").isdigit():
                    menu_payload["chat_id"] = int(chat_id_raw)
                await s.post(menu_url, json=menu_payload)
    except Exception:
        pass


def register_notification_menu_handlers(client):
    """Notification Bot /menu, /dashboard va /start handlerlarini ro'yxatdan o'tkazadi."""
    global _telethon_client
    _telethon_client = client

    notification_bot_router.register_message_handler(
        matcher=lambda m: _cmd_matches(m, ("/dashboard", "/app", "/web")),
        handler=handle_dashboard_command,
        name="notif_bot_dashboard",
    )
    notification_bot_router.register_message_handler(
        matcher=lambda m: _cmd_matches(m, ("/menu", "/panel", "/control")),
        handler=handle_menu_command,
        name="notif_bot_menu",
    )
    notification_bot_router.register_message_handler(
        matcher=lambda m: _cmd_matches(m, ("/start", "/help")),
        handler=handle_start_help_command,
        name="notif_bot_start_help",
    )
    notification_bot_router.register_callback("menu:", handle_menu_callback)
    notification_bot_router.start()
    try:
        asyncio.get_running_loop().create_task(_sync_bot_commands())
    except RuntimeError:
        pass
