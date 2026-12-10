import asyncio
import html
import io
import logging
import os
import re
import tempfile
from typing import Optional

from mutagen.id3 import APIC, ID3, TIT2, TPE1
from mutagen.mp3 import MP3
from PIL import Image, ImageOps
from telethon import events
from telethon.tl.types import DocumentAttributeAudio

import config

logger = logging.getLogger("AudioTagger")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

MAX_AUDIO_BYTES = 200 * 1024 * 1024  # 200 MB
FFMPEG_TIMEOUT = 180.0

_SEP_RE = re.compile(r"\s+[-–—]\s+|\s*\|\s*")
_BAD_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def parse_tag_args(raw_args: str) -> tuple[Optional[str], Optional[str]]:
    """
    '/tag <Ijrochi> - <Qo'shiq nomi>' argumentlarini ajratadi.
    - 'Konsta - Bilmaydi' -> ('Konsta', 'Bilmaydi')
    - 'Konsta | Bilmaydi' -> ('Konsta', 'Bilmaydi')
    - 'Bilmaydi'          -> (None, 'Bilmaydi')
    - ''                  -> (None, None)
    """
    text = (raw_args or "").strip()
    if not text:
        return None, None

    # Birinchi qatorni olamiz (agar ko'p qatorli caption bo'lsa)
    first_line = text.splitlines()[0].strip()
    if not first_line:
        return None, None

    parts = _SEP_RE.split(first_line, maxsplit=1)
    if len(parts) == 2:
        artist = parts[0].strip() or None
        title = parts[1].strip() or None
        return artist, title
    return None, first_line


def build_output_filename(artist: str, title: str) -> str:
    """Xavfsiz MP3 fayl nomini tuzadi."""
    a = _BAD_FILENAME_RE.sub("", (artist or "").strip()).strip(". ")
    t = _BAD_FILENAME_RE.sub("", (title or "").strip()).strip(". ")
    if a and t:
        base = f"{a} - {t}"
    elif t:
        base = t
    elif a:
        base = a
    else:
        base = "audio"
    return f"{base[:120]}.mp3"


def prepare_cover_images(src_image_path: str, work_dir: str) -> tuple[bytes, str]:
    """
    Rasmni ID3 APIC (<=800x800 JPEG) va Telegram audio thumb (<=320x320 JPEG, <200KB)
    formatlariga tayyorlaydi.
    """
    with Image.open(src_image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (18, 18, 22))
            bg.paste(rgba, mask=rgba.split()[-1])
            rgb = bg
        else:
            rgb = img.convert("RGB")

        # 1) ID3 APIC uchun sifatli muqova (<= 800px)
        cover_img = rgb.copy()
        cover_img.thumbnail((800, 800), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        cover_img.save(buf, format="JPEG", quality=90, optimize=True)
        cover_bytes = buf.getvalue()

        # 2) Telegram audio thumb (<= 320px, < 200KB)
        thumb_img = rgb.copy()
        thumb_img.thumbnail((320, 320), Image.Resampling.LANCZOS)
        thumb_path = os.path.join(work_dir, "thumb.jpg")
        thumb_img.save(thumb_path, format="JPEG", quality=85, optimize=True)

    return cover_bytes, thumb_path


def apply_mp3_tags(
    mp3_path: str,
    artist: Optional[str] = None,
    title: Optional[str] = None,
    cover_bytes: Optional[bytes] = None,
    strip_cover: bool = False,
    fallback_artist: str = "",
    fallback_title: str = "",
) -> dict:
    """
    MP3 faylga ID3v2.3 teglarini (Ijrochi, Nomi, Muqova) yozadi yoki muqovani olib tashlaydi.
    """
    audio = MP3(mp3_path)
    if audio.tags is None:
        audio.add_tags()
    tags: ID3 = audio.tags

    existing_artist = str(tags.get("TPE1", "")).strip() or fallback_artist.strip()
    existing_title = str(tags.get("TIT2", "")).strip() or fallback_title.strip()

    final_artist = artist if artist is not None else existing_artist
    final_title = title if title is not None else existing_title

    if final_artist:
        tags.delall("TPE1")
        tags.add(TPE1(encoding=3, text=final_artist))
    if final_title:
        tags.delall("TIT2")
        tags.add(TIT2(encoding=3, text=final_title))

    if cover_bytes is not None:
        tags.delall("APIC")
        tags.delall("PIC")
        tags.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,
                desc="Cover",
                data=cover_bytes,
            )
        )
        has_cover = True
    elif strip_cover:
        tags.delall("APIC")
        tags.delall("PIC")
        has_cover = False
    else:
        has_cover = bool(tags.getall("APIC"))

    audio.save(v2_version=3)
    duration = int(round(getattr(audio.info, "length", 0) or 0))
    return {
        "artist": final_artist,
        "title": final_title,
        "duration": duration,
        "has_cover": has_cover,
    }


async def _convert_to_mp3_clean(src_path: str, dst_path: str) -> None:
    """MP3 bo'lmagan audio/videoni toza MP3 (320k, muqovasiz) formatiga o'giradi."""
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        src_path,
        "-vn",
        "-map",
        "0:a:0",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "320k",
        dst_path,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT)
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
        except Exception:
            pass
        raise RuntimeError("Audio konvertatsiya vaqti tugadi.") from exc

    if proc.returncode != 0 or not os.path.exists(dst_path):
        err = (stderr or b"").decode("utf-8", errors="ignore").strip()[:250]
        raise RuntimeError(f"FFmpeg xatosi: {err or 'konvertatsiya amalga oshmadi'}")


def _is_audio_message(msg) -> bool:
    if not msg or not msg.media:
        return False
    if getattr(msg, "audio", None) or getattr(msg, "voice", None):
        return True
    doc = getattr(msg, "document", None)
    if doc:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("audio/"):
            return True
    return False


def _has_image_attachment(msg) -> bool:
    if not msg:
        return False
    if getattr(msg, "photo", None):
        return True
    doc = getattr(msg, "document", None)
    if doc:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("image/"):
            return True
    return False


def _extract_telethon_audio_meta(msg) -> tuple[str, str]:
    doc = getattr(msg, "document", None)
    if not doc:
        return "", ""
    for attr in getattr(doc, "attributes", None) or []:
        if isinstance(attr, DocumentAttributeAudio):
            return (attr.performer or "").strip(), (attr.title or "").strip()
    return "", ""


def register_audio_tagger_handlers(client):
    """MP3 ijrochi, nomi va muqova rasmini tahrirlash (/tag) handleri."""

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/tag(?:\s+([\s\S]*))?$"))
    async def tag_audio_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()
        if raw_args.lower() in ("help", "?") or not event.is_reply:
            await event.edit(
                "🏷 <b>MP3 TEG VA MUQOVA TAHRIRLAGICH (<code>/tag</code>):</b>\n\n"
                "MP3 yoki audio xabarga <b>reply</b> qilib yuboring:\n"
                "• <b>Rasm biriktirib</b> + <code>/tag Ijrochi - Qo'shiq nomi</code> → Ijrochi, nom va <b>yangi muqova rasmini</b> qo'shadi\n"
                "• <b>Rasm biriktirib</b> + <code>/tag</code> → Faqat <b>yangi muqova rasmini</b> qo'shadi\n"
                "• <b>Rasmsiz</b> <code>/tag Ijrochi - Qo'shiq nomi</code> → Nomini yangilaydi va <b>eski muqova rasmini olib tashlaydi</b>\n"
                "• <b>Rasmsiz</b> <code>/tag</code> → Mavjud muqova rasmini butunlay <b>olib tashlaydi</b>",
                parse_mode="html",
            )
            return

        reply_msg = await event.get_reply_message()
        if not _is_audio_message(reply_msg):
            await event.edit(
                "⚠️ <b>Iltimos, MP3 yoki audio xabarga reply qiling!</b>\n"
                "<i>Muqova qo'shish uchun rasm biriktirib, izohiga <code>/tag Ijrochi - Nomi</code> yozing.</i>",
                parse_mode="html",
            )
            return

        doc = getattr(reply_msg, "document", None)
        if doc and getattr(doc, "size", 0) and doc.size > MAX_AUDIO_BYTES:
            await event.edit("❌ Audio fayl hajmi juda katta (maks. 200 MB).", parse_mode="html")
            return

        parsed_artist, parsed_title = parse_tag_args(raw_args)
        has_new_photo = _has_image_attachment(event)
        # Foydalanuvchi talabi: agar rasm biriktirilmagan bo'lsa -> rasmini olib tashlash!
        strip_cover = not has_new_photo

        try:
            await event.edit("⏳ <i>Audio tahrirlanmoqda...</i>", parse_mode="html")
        except Exception:
            pass

        try:
            with tempfile.TemporaryDirectory(prefix="audiotag_") as tmpdir:
                src_audio = await client.download_media(reply_msg, file=os.path.join(tmpdir, "src_audio"))
                if not src_audio or not os.path.exists(src_audio):
                    await event.edit("❌ Audio faylni yuklab bo'lmadi.", parse_mode="html")
                    return

                # MP3 ekanligini tekshirish, bo'lmasa MP3 ga o'girish
                ext = os.path.splitext(src_audio)[1].lower()
                mime = (getattr(doc, "mime_type", "") or "").lower() if doc else ""
                is_mp3 = ext == ".mp3" or mime in ("audio/mpeg", "audio/mp3")

                work_mp3 = os.path.join(tmpdir, "work.mp3")
                if is_mp3:
                    os.replace(src_audio, work_mp3)
                else:
                    await _convert_to_mp3_clean(src_audio, work_mp3)

                cover_bytes = None
                thumb_path = None
                if has_new_photo:
                    src_img = await client.download_media(event, file=os.path.join(tmpdir, "cover_src"))
                    if not src_img or not os.path.exists(src_img):
                        await event.edit("❌ Biriktirilgan rasmni yuklab bo'lmadi.", parse_mode="html")
                        return
                    cover_bytes, thumb_path = await asyncio.to_thread(
                        prepare_cover_images, src_img, tmpdir
                    )

                fb_artist, fb_title = _extract_telethon_audio_meta(reply_msg)
                meta = await asyncio.to_thread(
                    apply_mp3_tags,
                    work_mp3,
                    parsed_artist,
                    parsed_title,
                    cover_bytes,
                    strip_cover,
                    fb_artist,
                    fb_title,
                )

                out_name = build_output_filename(meta["artist"], meta["title"])
                out_path = os.path.join(tmpdir, out_name)
                os.replace(work_mp3, out_path)

                attrs = [
                    DocumentAttributeAudio(
                        duration=meta["duration"],
                        title=meta["title"] or None,
                        performer=meta["artist"] or None,
                    )
                ]

                cover_status = "🖼 Yangi muqova qo'shildi" if meta["has_cover"] else "🧹 Muqova rasmi olib tashlandi"
                caption = (
                    f"🎵 <b>{html.escape(meta['artist'] or 'Noma’lum')}</b> — "
                    f"<b>{html.escape(meta['title'] or 'Nomsiz')}</b>\n"
                    f"<i>{cover_status}</i>"
                )

                await client.send_file(
                    event.chat_id,
                    out_path,
                    caption=caption,
                    parse_mode="html",
                    thumb=thumb_path if meta["has_cover"] else None,
                    attributes=attrs,
                    force_document=False,
                    reply_to=reply_msg.id,
                )

            try:
                await event.delete()
            except Exception:
                pass
        except Exception as exc:
            logger.error(f"Audio tagger xatosi: {exc}", exc_info=True)
            try:
                await event.edit(
                    f"❌ <b>Audio tahrirlashda xatolik:</b> <code>{html.escape(str(exc)[:220])}</code>",
                    parse_mode="html",
                )
            except Exception:
                pass
