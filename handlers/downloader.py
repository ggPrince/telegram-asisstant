import html
import logging

from telethon import events

import config
from services.media_downloader import (
    DownloadError,
    cleanup_stale_temp_dirs,
    download_manager,
    extract_url,
)
from services.media_downloader.telegram_uploader import (
    ThrottledProgress,
    upload_download_result,
)

logger = logging.getLogger("DownloaderHandler")


def register_downloader_handlers(client):
    # Eski uzilib qolgan vaqtinchalik papkalarni ishga tushishda tozalash
    cleanup_stale_temp_dirs()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/(dl|mp3)(?:\s+(.*))?$"))
    async def downloader_router(event):
        owner_id = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        cmd = (event.pattern_match.group(1) or "dl").lower()
        raw_arg = (event.pattern_match.group(2) or "").strip()
        is_audio = cmd == "mp3"

        url = extract_url(raw_arg)
        if not url and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                url = extract_url(reply_msg.raw_text)

        if not url:
            await event.edit(
                "⚠️ <b>To'g'ri havola ko'rsating!</b>\n\n"
                "• Universal yuklash (video/rasm/karusel): <code>/dl https://...</code>\n"
                "• Faqat audio (MP3): <code>/mp3 https://...</code>\n"
                "• Yoki havolali xabarga <b>Reply</b> qilib <code>/dl</code> yuboring.\n\n"
                "🌐 <i>Qo'llab-quvvatlanadi: Instagram (Reels/Post/Karusel), TikTok, YouTube/Shorts, "
                "Pinterest, X (Twitter), Reddit, Facebook, SoundCloud, Vimeo va boshqa ommaviy saytlar.</i>",
                parse_mode="html",
            )
            return

        mode_label = "Audio (MP3)" if is_audio else "Media"
        await event.edit(f"🔎 <b>{mode_label} havolasi tekshirilmoqda...</b>", parse_mode="html")
        progress = ThrottledProgress(event, min_interval=2.5)

        try:
            async with download_manager.download_session(
                raw_url=url,
                is_audio=is_audio,
                progress_cb=progress.update,
            ) as result:
                reply_target = event.reply_to_msg_id if event.is_reply else None
                await upload_download_result(
                    client=client,
                    chat_id=event.chat_id,
                    result=result,
                    progress=progress,
                    reply_to=reply_target,
                )

            try:
                await event.delete()
            except Exception:
                pass

        except DownloadError as de:
            await event.edit(de.user_message, parse_mode="html")
        except Exception as exc:
            logger.error(f"/dl kutilmagan xatosi: {exc}", exc_info=True)
            await event.edit(
                f"⚠️ Yuklashda xatolik yuz berdi: <code>{html.escape(str(exc)[:200])}</code>",
                parse_mode="html",
            )
