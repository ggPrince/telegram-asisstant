import html
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from telethon import events

import config
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service
from services.tempmail_service import (
    TempMailAccount,
    TempMailError,
    TempMailMessage,
    format_email_alert_html,
    format_remaining,
    tempmail_manager,
)

logger = logging.getLogger("TempMailHandler")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
TZ = ZoneInfo("Asia/Tashkent")


def _main_panel_keyboard(has_active: bool) -> dict:
    if has_active:
        return {
            "inline_keyboard": [
                [
                    {"text": "📥 Xatlarni tekshirish", "callback_data": "tm:inbox"},
                    {"text": "⏳ +1 soat uzaytirish", "callback_data": "tm:extend"},
                ],
                [
                    {"text": "🔄 Yangi email olish", "callback_data": "tm:new"},
                    {"text": "🗑 O'chirish", "callback_data": "tm:stop"},
                ],
                [{"text": "⬅️ Bosh menyu", "callback_data": "menu:home"}],
            ]
        }
    return {
        "inline_keyboard": [
            [{"text": "✨ Yangi vaqtinchalik email yaratish", "callback_data": "tm:new"}],
            [{"text": "⬅️ Bosh menyu", "callback_data": "menu:home"}],
        ]
    }


async def build_tempmail_home_view() -> tuple[str, dict]:
    """TempMail bosh sahifasi (Notification Bot /menu va /tempmail uchun)."""
    acc = await tempmail_manager.get_active_account()
    if acc and time.time() < acc.expires_at:
        rem = format_remaining(acc.expires_at - time.time())
        text = (
            "📧 <b>VAQTINCHALIK EMAIL (TempMail)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✉️ <b>Faol manzil:</b>\n<code>{html.escape(acc.address)}</code>\n"
            f"<i>(Nusxalash uchun manzil ustiga bosing)</i>\n\n"
            f"⏳ <b>Qolgan vaqt:</b> <code>{rem}</code>\n"
            f"📬 <b>Kelgan xatlar:</b> <code>{acc.received_count}</code> ta\n"
            f"🔔 <b>Avto-kuzatuv:</b> YOQIQ ✅ (yangi xat va OTP kodlar avtomatik shu yerga keladi)\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>Maxsus nom bilan yaratish: <code>/tempmail new alisher</code></i>"
        )
        return text, _main_panel_keyboard(True)

    text = (
        "📧 <b>VAQTINCHALIK EMAIL (TempMail)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "⚪️ Hozircha faol vaqtinchalik email yo'q.\n\n"
        "Saytlarga asosiy pochtangizni bermasdan ro'yxatdan o'tish uchun yangi email yarating — "
        "unga kelgan barcha tasdiqlash kodlari (OTP) va xatlar avtomatik shu yerga yuboriladi.\n\n"
        "💡 <i>Buyruqlar: <code>/tempmail new</code> yoki <code>/tempmail new nomingiz</code></i>"
    )
    return text, _main_panel_keyboard(False)


async def _build_inbox_view() -> tuple[str, dict]:
    acc = await tempmail_manager.get_active_account()
    if not acc or time.time() >= acc.expires_at:
        return await build_tempmail_home_view()

    try:
        await tempmail_manager.poll_once(notify=False)
    except TempMailError as exc:
        logger.warning(f"TempMail manual poll xatosi: {exc}")

    msgs = await tempmail_manager.list_stored_messages(acc.account_id, limit=8)
    rem = format_remaining(acc.expires_at - time.time())

    if not msgs:
        text = (
            "📥 <b>TEMPMAIL POCHTA QUTISI</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📧 <code>{html.escape(acc.address)}</code>\n"
            f"⏳ Qolgan vaqt: <code>{rem}</code>\n\n"
            "📭 Hozircha yangi xat kelmagan.\n"
            "<i>Xat kelishi bilan bot avtomatik xabar beradi.</i>"
        )
        return text, _main_panel_keyboard(True)

    lines = [
        "📥 <b>TEMPMAIL POCHTA QUTISI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📧 <code>{html.escape(acc.address)}</code>  |  ⏳ <code>{rem}</code>",
        "",
    ]
    rows = []
    for idx, m in enumerate(msgs, start=1):
        t_str = datetime.fromtimestamp(m.received_at, TZ).strftime("%H:%M")
        otp_badge = f" | 🔑 <code>{html.escape(m.otp_codes[0])}</code>" if m.otp_codes else ""
        subj = html.escape(m.subject[:48])
        snd = html.escape(m.sender[:36])
        lines.append(f"<b>{idx}.</b> [{t_str}] <b>{subj}</b>{otp_badge}\n   └ <i>{snd}</i>")
        rows.append([{"text": f"📖 {idx}. {m.subject[:34]}", "callback_data": f"tm:read:{m.msg_id}"}])

    rows.append(
        [
            {"text": "🔄 Yangilash", "callback_data": "tm:inbox"},
            {"text": "⬅️ TempMail", "callback_data": "tm:home"},
        ]
    )
    return "\n".join(lines), {"inline_keyboard": rows}


async def _on_new_email_arrived(acc: TempMailAccount, msg: TempMailMessage):
    """Yangi xat kelganda Notification Botga darhol ogohlantirish yuboradi."""
    chat_id = getattr(config, "NOTIFICATION_CHAT_ID", None) or OWNER_ID
    if not chat_id:
        return
    text = format_email_alert_html(msg, full=False)
    kb = {
        "inline_keyboard": [
            [
                {"text": "📖 To'liq o'qish", "callback_data": f"tm:read:{msg.msg_id}"},
                {"text": "📥 Pochta qutisi", "callback_data": "tm:inbox"},
            ],
            [{"text": "🗑 Emailni o'chirish", "callback_data": "tm:stop"}],
        ]
    }
    await notification_service.send_message_to_chat(
        chat_id, text, parse_mode="HTML", reply_markup=kb
    )


async def _on_mailbox_expired(acc: TempMailAccount):
    """Vaqtinchalik email muddati tugaganda xabar beradi."""
    chat_id = getattr(config, "NOTIFICATION_CHAT_ID", None) or OWNER_ID
    if not chat_id:
        return
    text = (
        "⏰ <b>TempMail muddati tugadi</b>\n"
        f"📧 <code>{html.escape(acc.address)}</code> o'chirildi (jami {acc.received_count} ta xat qabul qilindi)."
    )
    kb = {
        "inline_keyboard": [
            [{"text": "✨ Yangi email yaratish", "callback_data": "tm:new"}],
        ]
    }
    await notification_service.send_message_to_chat(
        chat_id, text, parse_mode="HTML", reply_markup=kb
    )


async def get_tempmail_summary() -> dict:
    """Notification Bot /menu bosh sahifasi uchun qisqa holat."""
    acc = await tempmail_manager.get_active_account()
    if acc and time.time() < acc.expires_at:
        return {
            "active": True,
            "address": acc.address,
            "remaining": format_remaining(acc.expires_at - time.time()),
            "received_count": acc.received_count,
        }
    return {"active": False, "address": "", "remaining": "", "received_count": 0}


async def _send_or_edit_bot(chat_id, msg_id, text: str, kb: dict):
    edited = await notification_service.edit_message_text(
        chat_id, msg_id, text, reply_markup=kb, parse_mode="HTML"
    )
    if not edited:
        await notification_service.send_message_to_chat(
            chat_id, text, parse_mode="HTML", reply_markup=kb
        )


def _is_tempmail_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].split("@")[0].lower()
    return cmd in ("/tempmail", "/tmail")


async def handle_notif_bot_tempmail_cmd(msg: dict):
    chat_id = (msg.get("chat") or {}).get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()
    parts = text.split()
    sub = parts[1].lower() if len(parts) >= 2 else ""

    if sub in ("new", "create", "yangi"):
        prefix = parts[2] if len(parts) >= 3 else None
        try:
            await tempmail_manager.create_new_mailbox(prefix=prefix)
            out_text, kb = await build_tempmail_home_view()
        except TempMailError as exc:
            out_text = f"❌ <b>TempMail xatosi:</b> {html.escape(str(exc))}"
            kb = _main_panel_keyboard(False)
        await notification_service.send_message_to_chat(
            chat_id, out_text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
        )
        return

    if sub in ("inbox", "check", "xatlar"):
        out_text, kb = await _build_inbox_view()
        await notification_service.send_message_to_chat(
            chat_id, out_text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
        )
        return

    if sub in ("extend", "+1h", "uzaytir"):
        acc = await tempmail_manager.extend_active_mailbox()
        if not acc:
            out_text = "ℹ️ Hozirda faol vaqtinchalik email yo'q."
            kb = _main_panel_keyboard(False)
        else:
            out_text, kb = await build_tempmail_home_view()
        await notification_service.send_message_to_chat(
            chat_id, out_text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
        )
        return

    if sub in ("stop", "del", "delete", "off"):
        stopped = await tempmail_manager.stop_active_mailbox(delete_remote=True)
        if stopped:
            out_text = f"🗑 <b>Vaqtinchalik email o'chirildi:</b> <code>{html.escape(stopped.address)}</code>"
        else:
            out_text = "ℹ️ Hozirda faol vaqtinchalik email yo'q."
        await notification_service.send_message_to_chat(
            chat_id,
            out_text,
            parse_mode="HTML",
            reply_markup=_main_panel_keyboard(False),
            reply_to_message_id=msg_id,
        )
        return

    out_text, kb = await build_tempmail_home_view()
    await notification_service.send_message_to_chat(
        chat_id, out_text, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
    )


async def handle_tempmail_callback(cq: dict):
    cq_id = cq.get("id")
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    msg_id = msg.get("message_id")

    try:
        if data == "tm:home":
            await notification_service.answer_callback_query(cq_id)
            text, kb = await build_tempmail_home_view()
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        if data == "tm:new":
            await notification_service.answer_callback_query(cq_id, text="⏳ Yangi email yaratilmoqda...")
            try:
                await tempmail_manager.create_new_mailbox()
                text, kb = await build_tempmail_home_view()
            except TempMailError as exc:
                text = f"❌ <b>TempMail xatosi:</b> {html.escape(str(exc))}"
                kb = _main_panel_keyboard(False)
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        if data == "tm:inbox":
            await notification_service.answer_callback_query(cq_id, text="📥 Tekshirilmoqda...")
            text, kb = await _build_inbox_view()
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        if data == "tm:extend":
            acc = await tempmail_manager.extend_active_mailbox()
            if acc:
                await notification_service.answer_callback_query(cq_id, text="⏳ +1 soat uzaytirildi!")
            else:
                await notification_service.answer_callback_query(cq_id, text="Faol email yo'q")
            text, kb = await build_tempmail_home_view()
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        if data == "tm:stop":
            stopped = await tempmail_manager.stop_active_mailbox(delete_remote=True)
            toast = "🗑 Email o'chirildi" if stopped else "Faol email yo'q"
            await notification_service.answer_callback_query(cq_id, text=toast)
            text, kb = await build_tempmail_home_view()
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        if data.startswith("tm:read:"):
            target_id = data.split("tm:read:", 1)[1].strip()
            stored = await tempmail_manager.get_stored_message(target_id)
            if not stored:
                await notification_service.answer_callback_query(cq_id, text="❌ Xat topilmadi")
                return
            await notification_service.answer_callback_query(cq_id)
            text = format_email_alert_html(stored, full=True)
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "📥 Pochta qutisi", "callback_data": "tm:inbox"},
                        {"text": "⬅️ TempMail", "callback_data": "tm:home"},
                    ]
                ]
            }
            await _send_or_edit_bot(chat_id, msg_id, text, kb)
            return

        await notification_service.answer_callback_query(cq_id)
    except Exception as exc:
        logger.error(f"TempMail callback xatosi ({data}): {exc}", exc_info=True)
        await notification_service.answer_callback_query(cq_id, text="⚠️ Xatolik yuz berdi")


def register_tempmail_handlers(client):
    """Userbot va Notification Bot uchun /tempmail handlerlarini ro'yxatdan o'tkazadi."""
    tempmail_manager.set_callbacks(
        on_new_message=_on_new_email_arrived,
        on_expired=_on_mailbox_expired,
    )
    tempmail_manager.ensure_poller_running()

    notification_bot_router.register_message_handler(
        matcher=_is_tempmail_bot_cmd,
        handler=handle_notif_bot_tempmail_cmd,
        name="notif_bot_tempmail_cmd",
    )
    notification_bot_router.register_callback("tm:", handle_tempmail_callback)
    notification_bot_router.start()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/(?:tempmail|tmail)(?:\s+(.*))?$"))
    async def userbot_tempmail_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()
        parts = raw_args.split()
        sub = parts[0].lower() if parts else ""

        me = await client.get_me()
        is_saved = event.chat_id == me.id

        async def _reply_private(html_text: str):
            if is_saved:
                await event.edit(html_text, parse_mode="html")
            else:
                try:
                    await event.delete()
                except Exception:
                    pass
                await client.send_message("me", html_text, parse_mode="html")

        if sub in ("help", "?"):
            await _reply_private(
                "📧 <b>VAQTINCHALIK EMAIL (<code>/tempmail</code>):</b>\n\n"
                "• <code>/tempmail</code> — faol emailni ko'rish (yo'q bo'lsa yangisini yaratish)\n"
                "• <code>/tempmail new [nom]</code> — yangi vaqtinchalik email olish\n"
                "• <code>/tempmail inbox</code> — kelgan xatlarni tekshirish\n"
                "• <code>/tempmail read 1</code> — 1-xatni to'liq o'qish\n"
                "• <code>/tempmail extend</code> — muddatni +1 soatga uzaytirish\n"
                "• <code>/tempmail stop</code> — emailni o'chirish va kuzatuvni to'xtatish\n\n"
                "🔔 <i>Barcha yangi xatlar va OTP kodlar avtomatik Notification Botga yuboriladi.</i>"
            )
            return

        if sub in ("stop", "del", "delete", "off"):
            stopped = await tempmail_manager.stop_active_mailbox(delete_remote=True)
            if stopped:
                await _reply_private(
                    f"🗑 <b>Vaqtinchalik email o'chirildi:</b> <code>{html.escape(stopped.address)}</code>"
                )
            else:
                await _reply_private("ℹ️ Hozirda faol vaqtinchalik email yo'q.")
            return

        if sub in ("extend", "+1h", "uzaytir"):
            acc = await tempmail_manager.extend_active_mailbox()
            if not acc:
                await _reply_private("ℹ️ Faol vaqtinchalik email yo'q. Yaratish: <code>/tempmail new</code>")
                return
            rem = format_remaining(acc.expires_at - time.time())
            await _reply_private(
                f"⏳ <b>TempMail muddati uzaytirildi!</b>\n"
                f"📧 <code>{html.escape(acc.address)}</code>\n"
                f"⏱ Qolgan vaqt: <code>{rem}</code>"
            )
            return

        if sub in ("inbox", "check", "xatlar"):
            acc = await tempmail_manager.get_active_account()
            if not acc or time.time() >= acc.expires_at:
                await _reply_private("ℹ️ Faol vaqtinchalik email yo'q. Yaratish: <code>/tempmail new</code>")
                return
            try:
                await tempmail_manager.poll_once(notify=False)
            except TempMailError as exc:
                await _reply_private(f"❌ <b>Tekshirishda xatolik:</b> {html.escape(str(exc))}")
                return
            msgs = await tempmail_manager.list_stored_messages(acc.account_id, limit=10)
            if not msgs:
                await _reply_private(
                    f"📭 <b>Xatlar yo'q</b> (<code>{html.escape(acc.address)}</code>)\n"
                    f"<i>Yangi xat kelishi bilan Notification Botga avtomatik yuboriladi.</i>"
                )
                return
            lines = [f"📥 <b>TEMPMAIL XATLARI</b> (<code>{html.escape(acc.address)}</code>)\n"]
            for idx, m in enumerate(msgs, start=1):
                t_str = datetime.fromtimestamp(m.received_at, TZ).strftime("%H:%M")
                otp_str = f" | 🔑 <code>{html.escape(m.otp_codes[0])}</code>" if m.otp_codes else ""
                lines.append(
                    f"<b>{idx}.</b> [{t_str}] <b>{html.escape(m.subject[:60])}</b>{otp_str}\n"
                    f"   └ <i>{html.escape(m.sender[:50])}</i>"
                )
            lines.append("\n💡 <i>O'qish: <code>/tempmail read 1</code></i>")
            await _reply_private("\n".join(lines))
            return

        if sub == "read":
            acc = await tempmail_manager.get_active_account()
            if not acc:
                await _reply_private("ℹ️ Faol vaqtinchalik email yo'q.")
                return
            idx_num = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 1
            msgs = await tempmail_manager.list_stored_messages(acc.account_id, limit=15)
            if not msgs or idx_num < 1 or idx_num > len(msgs):
                await _reply_private(f"❌ #{idx_num} raqamli xat topilmadi (jami {len(msgs)} ta).")
                return
            await _reply_private(format_email_alert_html(msgs[idx_num - 1], full=True))
            return

        # Default: `/tempmail` (mavjudini ko'rsatish yoki yangi yaratish) yoki `/tempmail new [prefix]`
        if sub in ("new", "create", "yangi"):
            prefix = parts[1] if len(parts) >= 2 else None
            force_new = True
        elif sub and sub not in ("status",):
            # Masalan: `/tempmail alisher` -> prefiks bilan yangi yaratish
            prefix = sub
            force_new = True
        else:
            prefix = None
            force_new = False

        acc = None if force_new else await tempmail_manager.get_active_account()
        if not acc or time.time() >= acc.expires_at:
            if is_saved:
                await event.edit("⏳ <i>Vaqtinchalik email yaratilmoqda...</i>", parse_mode="html")
            try:
                acc = await tempmail_manager.create_new_mailbox(prefix=prefix)
            except TempMailError as exc:
                await _reply_private(f"❌ <b>TempMail xatosi:</b> {html.escape(str(exc))}")
                return

        rem = format_remaining(acc.expires_at - time.time())
        await _reply_private(
            "📧 <b>VAQTINCHALIK EMAIL TAYYOR!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✉️ <b>Manzil:</b> <code>{html.escape(acc.address)}</code>\n"
            f"⏳ <b>Amal qilish muddati:</b> <code>{rem}</code>\n"
            f"📬 <b>Kelgan xatlar:</b> <code>{acc.received_count}</code> ta\n"
            "🔔 <b>Avto-yuborish:</b> YOQIQ ✅\n\n"
            "<i>Ushbu manzilga kelgan tasdiqlash kodlari (OTP) va xatlar avtomatik Notification Botga keladi.</i>\n"
            "💡 <i>Yangi olish: <code>/tempmail new</code> | Tekshirish: <code>/tempmail inbox</code> | O'chirish: <code>/tempmail stop</code></i>"
        )
