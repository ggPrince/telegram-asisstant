import html
import logging
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qs, urlparse

from telethon import events
from telethon.errors import (
    ChannelPrivateError,
    ChatForwardsRestrictedError,
    FloodWaitError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

import config
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service

logger = logging.getLogger("PostFetcher")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

TG_LINK_RE = re.compile(
    r"https?://(?:t\.me|telegram\.me)/(?:c/\d+(?:/\d+)?/\d+|[A-Za-z][A-Za-z0-9_]{3,}(?:/\d+)?/\d+)(?:\?[^\s<>\"']*)?",
    re.IGNORECASE,
)

_client_ref = None


@dataclass
class ParsedTgPostLink:
    raw_url: str
    is_private: bool
    peer: int | str  # -100xxxxxxxxxx yoki username
    msg_id: int
    single_only: bool = False


def extract_tg_post_link(text: str) -> Optional[str]:
    if not text:
        return None
    m = TG_LINK_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,);!]>")


def parse_tg_post_link(url: str) -> Optional[ParsedTgPostLink]:
    """
    Telegram post havolasini tahlil qiladi:
      - https://t.me/c/1234567890/45          -> peer=-1001234567890, msg_id=45
      - https://t.me/c/1234567890/12/45       -> peer=-1001234567890, msg_id=45 (topic)
      - https://t.me/my_channel/45            -> peer="my_channel", msg_id=45
      - https://t.me/my_channel/12/45?single  -> peer="my_channel", msg_id=45, single_only=True
    """
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host not in ("t.me", "telegram.me", "www.t.me"):
        return None

    parts = [p for p in (parsed.path or "").split("/") if p]
    qs = parse_qs(parsed.query or "")
    single_only = "single" in qs or "single" in (parsed.query or "").lower().split("&")

    # Maxfiy kanal: /c/<chan_id>/<msg_id> yoki /c/<chan_id>/<topic_id>/<msg_id>
    if len(parts) in (3, 4) and parts[0].lower() == "c":
        if not parts[1].isdigit() or not parts[-1].isdigit():
            return None
        peer_id = int(f"-100{parts[1]}")
        return ParsedTgPostLink(
            raw_url=url.strip(),
            is_private=True,
            peer=peer_id,
            msg_id=int(parts[-1]),
            single_only=single_only,
        )

    # Ommaviy kanal: /<username>/<msg_id> yoki /<username>/<topic_id>/<msg_id>
    if len(parts) in (2, 3) and parts[0].lower() not in ("c", "s", "addstickers", "joinchat", "boost"):
        if not parts[-1].isdigit():
            return None
        return ParsedTgPostLink(
            raw_url=url.strip(),
            is_private=False,
            peer=parts[0],
            msg_id=int(parts[-1]),
            single_only=single_only,
        )

    return None


def _media_type_label(msg) -> str:
    if getattr(msg, "video_note", None):
        return "⭕️ Video xabar (krujok)"
    if getattr(msg, "voice", None):
        return "🎤 Ovozli xabar"
    if getattr(msg, "video", None):
        return "🎬 Video"
    if getattr(msg, "photo", None):
        return "🖼 Rasm"
    if getattr(msg, "audio", None):
        return "🎵 Audio"
    if getattr(msg, "sticker", None):
        return "🎭 Stiker"
    if getattr(msg, "gif", None):
        return "🎞 GIF"
    if getattr(msg, "document", None):
        return "📎 Fayl"
    return "💬 Matnli xabar"


async def fetch_and_deliver_post(
    client,
    raw_url: str,
    dest_chat="me",
) -> tuple[bool, str]:
    """
    Siz a'zo bo'lgan va kontent saqlashga ruxsat berilgan (noforwards=False)
    yopiq/ochiq kanallardan postni asl media turini saqlagan holda (video -> video,
    video xabar -> krujok, ovoz -> ovozli xabar, albom -> albom) sizga yuboradi.

    Telegram 'Restrict saving content' (noforwards=True) cheklovini qat'iyan hurmat qiladi
    va hech qachon chetlab o'tmaydi.
    """
    parsed = parse_tg_post_link(raw_url)
    if not parsed:
        return (
            False,
            "⚠️ <b>Telegram post havolasi noto'g'ri!</b>\n\n"
            "Namuna:\n"
            "• Yopiq kanal: <code>https://t.me/c/1234567890/45</code>\n"
            "• Ochiq kanal: <code>https://t.me/kanal_nomi/45</code>",
        )

    try:
        entity = await client.get_entity(parsed.peer)
    except ChannelPrivateError:
        return (
            False,
            "🔒 Bu yopiq kanalga siz a'zo emassiz yoki kirish huquqi yo'q.",
        )
    except (UsernameNotOccupiedError, UsernameInvalidError, ValueError):
        return (
            False,
            "❌ Kanal topilmadi. Agar bu yopiq kanal bo'lsa, akkauntingiz ushbu kanalga a'zo ekanini tekshiring.",
        )

    # 1. Kanal darajasida 'Restrict saving content' (noforwards) tekshiruvi
    if getattr(entity, "noforwards", False):
        title = html.escape(getattr(entity, "title", None) or str(parsed.peer))
        return (
            False,
            f"🔒 <b>{title}</b> kanalida «Kontentni saqlashni cheklash» (<code>noforwards</code>) yoqilgan.\n\n"
            "Telegram kontent-himoya cheklovlarini chetlab o'tish mumkin emas — "
            "faqat saqlashga ruxsat berilgan kanallardan post olish mumkin.",
        )

    msg = await client.get_messages(entity, ids=parsed.msg_id)
    if not msg:
        return False, "❌ Ko'rsatilgan post topilmadi yoki o'chirilgan."

    # 2. Xabar darajasida noforwards / ephemeral (view-once) tekshiruvi
    if getattr(msg, "noforwards", False):
        return (
            False,
            "🔒 Ushbu xabar himoyalangan (<code>noforwards</code>) — kontent-himoya cheklovi tufayli nusxalab bo'lmaydi.",
        )
    if getattr(msg, "media", None) and getattr(msg.media, "ttl_seconds", None):
        return (
            False,
            "🔒 Vaqtinchalik (view-once) media saqlanmaydi.",
        )

    # 3. Albom (grouped_id) tekshiruvi
    album_msgs = [msg]
    grouped_id = getattr(msg, "grouped_id", None)
    if grouped_id and not parsed.single_only:
        candidate_ids = list(range(max(1, parsed.msg_id - 10), parsed.msg_id + 11))
        fetched = await client.get_messages(entity, ids=candidate_ids)
        group_items = [
            m
            for m in (fetched or [])
            if m is not None
            and getattr(m, "grouped_id", None) == grouped_id
            and not getattr(m, "noforwards", False)
            and getattr(m, "media", None) is not None
        ]
        if len(group_items) > 1:
            group_items.sort(key=lambda m: m.id)
            album_msgs = group_items

    # 4. Asl media turini 100% saqlagan holda yuborish (Telegram server-side copy)
    try:
        if len(album_msgs) > 1:
            files = [m.media for m in album_msgs]
            captions = [m.text or "" for m in album_msgs]
            await client.send_file(dest_chat, file=files, caption=captions)
            kind_desc = f"📦 Media albom ({len(album_msgs)} ta fayl)"
        else:
            # Telethon send_message(dest, msg) video_note (krujok), voice, video, photo,
            # sticker va barcha formatlashni 100% asl ko'rinishida yuboradi!
            await client.send_message(dest_chat, msg)
            kind_desc = _media_type_label(msg)

        title = html.escape(getattr(entity, "title", None) or str(parsed.peer))
        dest_note = "Saved Messages'ga" if dest_chat == "me" else "shu chatga"
        return (
            True,
            f"✅ <b>Post saqlandi ({dest_note})!</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📢 <b>Manba:</b> {title}\n"
            f"📌 <b>Turi:</b> {kind_desc}",
        )
    except ChatForwardsRestrictedError:
        return (
            False,
            "🔒 Telegram bu kanaldan kontent nusxalashga ruxsat bermadi (<code>ChatForwardsRestricted</code>).",
        )
    except FloodWaitError as fw:
        return False, f"⏳ Telegram cheklovi (FloodWait): <code>{fw.seconds}</code> soniyadan keyin urinib ko'ring."


async def handle_notif_bot_getpost(msg: dict):
    """Notification Botda /getpost <t.me_link> yuborilganda postni Saved Messages'ga saqlaydi."""
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not _client_ref:
        return

    url = extract_tg_post_link(text)
    if not url:
        await notification_service.send_message_to_chat(
            chat_id,
            "📥 <b>KANALDAN POST SAQLASH (`/getpost`):</b>\n\n"
            "Siz a'zo bo'lgan yopiq yoki ochiq kanal post havolasini yuboring:\n"
            "<code>/getpost https://t.me/c/1234567890/45</code>\n\n"
            "• Video → video, krujok → video xabar, ovoz → ovozli xabar ko'rinishida <b>Saved Messages</b>ga saqlanadi.\n"
            "• <i>Eslatma: «Kontentni saqlashni cheklash» yoqilgan kanallar chetlab o'tilmaydi.</i>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        return

    ok, resp_html = await fetch_and_deliver_post(_client_ref, url, dest_chat="me")
    await notification_service.send_message_to_chat(
        chat_id, resp_html, parse_mode="HTML", reply_to_message_id=msg_id
    )


def _is_getpost_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].split("@")[0].lower()
    return cmd in ("/getpost", "/getmedia", "/copy")


def register_post_fetcher_handlers(client):
    """Yopiq va ochiq kanallardan ruxsat etilgan postlarni (/getpost) saqlash handleri."""
    global _client_ref
    _client_ref = client

    notification_bot_router.register_message_handler(
        matcher=_is_getpost_bot_cmd,
        handler=handle_notif_bot_getpost,
        name="notif_bot_getpost_cmd",
    )
    notification_bot_router.start()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/(?:getpost|getmedia|copy)(?:\s+(.*))?$"))
    async def userbot_getpost_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()
        url = extract_tg_post_link(raw_args)
        if not url and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                url = extract_tg_post_link(reply_msg.raw_text)

        if not url:
            await event.edit(
                "📥 <b>KANALDAN POST SAQLASH (<code>/getpost</code>):</b>\n\n"
                "Siz a'zo bo'lgan yopiq yoki ochiq kanal post havolasini yuboring:\n"
                "• <code>/getpost https://t.me/c/1234567890/45</code>\n"
                "• <code>/getpost https://t.me/kanal_nomi/45</code>\n\n"
                "Video → video, krujok → video xabar, ovoz → ovozli xabar, albom → albom ko'rinishida yuboriladi.\n"
                "🔒 <i>Eslatma: «Kontentni saqlashni cheklash» (noforwards) yoqilgan kanallar chetlab o'tilmaydi.</i>",
                parse_mode="html",
            )
            return

        me = await client.get_me()
        is_saved = event.chat_id == me.id

        if not is_saved:
            try:
                await event.delete()
            except Exception:
                pass
            status_msg = await client.send_message("me", "⏳ <i>Post olinmoqda...</i>", parse_mode="html")
            dest = "me"
        else:
            status_msg = await event.edit("⏳ <i>Post olinmoqda...</i>", parse_mode="html")
            dest = event.chat_id

        ok, resp_html = await fetch_and_deliver_post(client, url, dest_chat=dest)
        await status_msg.edit(resp_html, parse_mode="html")
