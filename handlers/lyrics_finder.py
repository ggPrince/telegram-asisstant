import asyncio
import html
import logging
import os
import re
import tempfile
from typing import Optional

from mutagen import File as MutagenFile
from telethon import events
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeFilename

import config
from services.lyrics_service import (
    LyricsResult,
    clean_music_query,
    is_generic_name,
    lyrics_service,
    parse_artist_title,
    split_lyrics_chunks,
)
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service

logger = logging.getLogger("LyricsFinder")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))


def _extract_audio_hints_from_msg(msg) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Telethon xabaridan yuklab olmasdan (artist, title, filename) ajratib oladi."""
    doc = getattr(msg, "document", None)
    if not doc:
        return None, None, None

    artist = None
    title = None
    filename = None
    for attr in getattr(doc, "attributes", None) or []:
        if isinstance(attr, DocumentAttributeAudio):
            if attr.performer:
                artist = attr.performer.strip()
            if attr.title:
                title = attr.title.strip()
        elif isinstance(attr, DocumentAttributeFilename):
            if attr.file_name:
                filename = attr.file_name.strip()
    return artist, title, filename


def _read_mutagen_tags(path: str) -> tuple[Optional[str], Optional[str]]:
    try:
        audio = MutagenFile(path, easy=True)
        if not audio or not audio.tags:
            return None, None
        artist_vals = audio.tags.get("artist") or audio.tags.get("albumartist") or []
        title_vals = audio.tags.get("title") or []
        artist = str(artist_vals[0]).strip() if artist_vals else None
        title = str(title_vals[0]).strip() if title_vals else None
        return artist, title
    except Exception:
        return None, None


def _is_audio_msg(msg) -> bool:
    if not msg or not msg.media:
        return False
    if getattr(msg, "audio", None):
        return True
    doc = getattr(msg, "document", None)
    if doc:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("audio/"):
            return True
    return False


def _format_header(res: LyricsResult) -> str:
    lines = [
        f"🎵 <b>{html.escape(res.artist)} — {html.escape(res.title)}</b>",
    ]
    meta_parts = []
    if res.album:
        meta_parts.append(f"💿 {html.escape(res.album[:60])}")
    if res.duration > 0:
        m, s = divmod(res.duration, 60)
        meta_parts.append(f"⏱ {m}:{s:02d}")
    meta_parts.append(f"🔎 {html.escape(res.source)}")
    lines.append("<i>" + "  |  ".join(meta_parts) + "</i>")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def _safe_lrc_filename(artist: str, title: str) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", f"{artist} - {title}").strip(". ")
    return f"{(base or 'lyrics')[:100]}.lrc"


def _is_lyrics_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].split("@")[0].lower()
    return cmd in ("/lyrics", "/lyric")


async def handle_notif_bot_lyrics(msg: dict):
    chat_id = (msg.get("chat") or {}).get("id")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()
    parts = text.split(maxsplit=1)
    query = parts[1].strip() if len(parts) > 1 else ""

    if not query:
        await notification_service.send_message_to_chat(
            chat_id,
            "🎵 <b>QO'SHIQ MATNI (<code>/lyrics</code>):</b>\n\n"
            "Qo'shiq nomini yozing:\n"
            "• <code>/lyrics Konsta - Bilmaydi</code>\n"
            "• <code>/lyrics Adele Hello</code>\n\n"
            "💡 <i>Userbotda MP3 faylga reply qilib <code>/lyrics</code> yozsangiz, nomini ID3 tegidan o'zi o'qib topadi!</i>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        return

    res = await lyrics_service.search(query=query)
    if not res:
        await notification_service.send_message_to_chat(
            chat_id,
            f"😔 <b>Matn topilmadi:</b> <code>{html.escape(query[:120])}</code>\n"
            "<i>Maslahat: «Ijrochi - Qo'shiq nomi» ko'rinishida sinab ko'ring.</i>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        return

    chunks = split_lyrics_chunks(_format_header(res), res.plain_lyrics)
    for idx, ch in enumerate(chunks):
        await notification_service.send_message_to_chat(
            chat_id,
            ch,
            parse_mode="HTML",
            reply_to_message_id=msg_id if idx == 0 else None,
        )


def register_lyrics_handlers(client):
    """Qo'shiq matnini topish (/lyrics) — Userbot va Notification Bot uchun."""

    notification_bot_router.register_message_handler(
        matcher=_is_lyrics_bot_cmd,
        handler=handle_notif_bot_lyrics,
        name="notif_bot_lyrics_cmd",
    )
    notification_bot_router.start()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/lyrics?(?:\s+([\s\S]*))?$"))
    async def userbot_lyrics_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()
        want_lrc = False
        if raw_args.lower() == "lrc":
            want_lrc = True
            raw_args = ""
        elif raw_args.lower().startswith("lrc "):
            want_lrc = True
            raw_args = raw_args[4:].strip()

        if raw_args.lower() in ("help", "?"):
            await event.edit(
                "🎵 <b>QO'SHIQ MATNI TOPUVCHI (<code>/lyrics</code>):</b>\n\n"
                "• <code>/lyrics Konsta - Bilmaydi</code> — nomi bo'yicha topish\n"
                "• <b>MP3 faylga reply</b> + <code>/lyrics</code> — qo'shiq ID3 tegidan avtomatik o'qib topish\n"
                "• <code>/lyrics lrc Konsta - Bilmaydi</code> — vaqt belgilari bor <code>.lrc</code> fayl olish",
                parse_mode="html",
            )
            return

        artist: Optional[str] = None
        title: Optional[str] = None
        query: Optional[str] = raw_args or None

        if not query and event.is_reply:
            reply_msg = await event.get_reply_message()
            if _is_audio_msg(reply_msg):
                await event.edit("🔎 <i>MP3 teglaridan qo'shiq aniqlanmoqda...</i>", parse_mode="html")
                artist, title, filename = _extract_audio_hints_from_msg(reply_msg)

                # Agar Telegram metadatasida ijrochi/nom bo'lmasa, fayldan ID3 o'qish
                if (not artist or is_generic_name(artist)) and (not title or is_generic_name(title)):
                    doc = getattr(reply_msg, "document", None)
                    size = getattr(doc, "size", 0) if doc else 0
                    if size and size <= 40 * 1024 * 1024:
                        try:
                            with tempfile.TemporaryDirectory(prefix="lyricstag_") as tmpdir:
                                path = await client.download_media(reply_msg, file=os.path.join(tmpdir, "track.mp3"))
                                if path and os.path.exists(path):
                                    m_art, m_tit = await asyncio.to_thread(_read_mutagen_tags, path)
                                    artist = artist or m_art
                                    title = title or m_tit
                        except Exception as exc:
                            logger.debug(f"ID3 o'qishda xatolik: {exc}")

                if not artist and not title and filename:
                    cleaned_fn = clean_music_query(filename)
                    if not is_generic_name(cleaned_fn):
                        pa, pt = parse_artist_title(cleaned_fn)
                        if pa and pt:
                            artist, title = pa, pt
                        else:
                            query = cleaned_fn
            elif reply_msg and reply_msg.raw_text:
                query = reply_msg.raw_text.splitlines()[0].strip()[:120]

        if not query and not artist and not title:
            await event.edit(
                "🎵 <b>QO'SHIQ MATNI (<code>/lyrics</code>):</b>\n\n"
                "Qo'shiq nomini yozing yoki MP3 faylga <b>reply</b> qiling:\n"
                "• <code>/lyrics Konsta - Bilmaydi</code>\n"
                "• <code>/lyrics lrc Adele - Hello</code> (sinxron <code>.lrc</code> fayl)",
                parse_mode="html",
            )
            return

        search_label = query or " - ".join(x for x in (artist, title) if x)
        await event.edit(
            f"🔎 <i>Qo'shiq matni qidirilmoqda:</i> <b>{html.escape(search_label[:90])}</b>...",
            parse_mode="html",
        )

        res = await lyrics_service.search(query=query, artist=artist, title=title)
        if not res:
            await event.edit(
                f"😔 <b>Qo'shiq matni topilmadi:</b> <code>{html.escape(search_label[:120])}</code>\n"
                "<i>Maslahat: <code>/lyrics Ijrochi - Qo'shiq nomi</code> shaklida yozib ko'ring.</i>",
                parse_mode="html",
            )
            return

        if want_lrc and res.synced_lyrics:
            with tempfile.TemporaryDirectory(prefix="lrc_") as tmpdir:
                lrc_path = os.path.join(tmpdir, _safe_lrc_filename(res.artist, res.title))
                with open(lrc_path, "w", encoding="utf-8") as f:
                    f.write(res.synced_lyrics)
                await client.send_file(
                    event.chat_id,
                    lrc_path,
                    caption=_format_header(res) + "\n🎼 <i>Sinxron LRC subtitr fayli</i>",
                    parse_mode="html",
                    reply_to=event.reply_to_msg_id,
                )
            try:
                await event.delete()
            except Exception:
                pass
            return

        chunks = split_lyrics_chunks(_format_header(res), res.plain_lyrics)
        await event.edit(chunks[0], parse_mode="html")
        for extra in chunks[1:]:
            await client.send_message(event.chat_id, extra, parse_mode="html")
