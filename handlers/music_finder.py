import html
import logging
import os
import tempfile
from telethon import events
from telethon.tl.types import DocumentAttributeAudio

import config
from services.yandex_music_service import (
    GEO_BLOCK_USER_MSG,
    YandexCollectionMeta,
    YandexGeoBlockedError,
    YandexTrackMeta,
    build_collection_card_html,
    build_track_card_html,
    download_preview_and_tag,
    extract_yandex_music_url,
    register_yandex_notification_bot_handlers,
    resolve_yandex_url,
)

logger = logging.getLogger("MusicFinder")

MUSIC_BOTS = ["lybot", "vkmusic_bot", "deezermusicbot"]


def _extract_telegram_preview_hint(msg) -> str:
    """Telegram xabarining o'ziga biriktirilgan web_preview title/description ma'lumotini o'qiydi."""
    media = getattr(msg, "media", None)
    wp = getattr(media, "webpage", None)
    if wp:
        title = getattr(wp, "title", None) or ""
        desc = getattr(wp, "description", None) or ""
        if title:
            return title
        if desc:
            return desc
    return ""


async def _handle_yandex_music_in_userbot(client, event, yandex_url: str, hint_text: str = ""):
    """User Client'da /music <yandex_url> so'rovini qonuniy Option A bilan bajaradi."""
    status_msg = await (
        event.edit("🎵 <b>Yandex Music havolasi tahlil qilinmoqda...</b>", parse_mode="html")
        if event.out
        else event.reply("🎵 <b>Yandex Music havolasi tahlil qilinmoqda...</b>", parse_mode="html")
    )

    reply_target = event.reply_to_msg_id if event.is_reply else None

    try:
        meta = await resolve_yandex_url(yandex_url, hint_text=hint_text)
        if meta is None:
            await status_msg.edit(
                "⚠️ <b>Yandex Music havolasini aniqlab bo'lmadi.</b>\n\n"
                "Havola to'g'ri va ommaviy ekanini tekshiring:\n"
                "<code>/music https://music.yandex.ru/album/.../track/...</code>",
                parse_mode="html",
            )
            return

        if isinstance(meta, YandexCollectionMeta):
            card = build_collection_card_html(meta)
            if meta.cover_url and len(card) <= 1000:
                try:
                    await client.send_file(
                        event.chat_id,
                        file=meta.cover_url,
                        caption=card,
                        parse_mode="html",
                        reply_to=reply_target,
                    )
                    await status_msg.delete()
                    return
                except Exception:
                    pass
            await status_msg.edit(card, parse_mode="html", link_preview=False)
            return

        # YandexTrackMeta
        with tempfile.TemporaryDirectory(prefix="ym_uc_") as work_dir:
            audio_path, cover_path = await download_preview_and_tag(meta, work_dir)
            has_preview = bool(audio_path and os.path.isfile(audio_path))
            card = build_track_card_html(meta, has_preview=has_preview)

            if has_preview:
                await status_msg.edit(
                    f"🎧 <b>{html.escape(meta.artists)} — {html.escape(meta.title)}</b> (rasmiy preview) yuklanmoqda...",
                    parse_mode="html",
                )
                attrs = [
                    DocumentAttributeAudio(
                        duration=30,
                        title=f"{meta.title} (Preview)",
                        performer=meta.artists,
                    )
                ]
                await client.send_file(
                    event.chat_id,
                    file=audio_path,
                    caption=card[:1024],
                    parse_mode="html",
                    thumb=cover_path if (cover_path and os.path.isfile(cover_path)) else None,
                    attributes=attrs,
                    reply_to=reply_target,
                )
                await status_msg.delete()
                return

            if cover_path and os.path.isfile(cover_path) and len(card) <= 1024:
                await client.send_file(
                    event.chat_id,
                    file=cover_path,
                    caption=card,
                    parse_mode="html",
                    reply_to=reply_target,
                )
                await status_msg.delete()
                return

            await status_msg.edit(card, parse_mode="html", link_preview=False)

    except YandexGeoBlockedError:
        await status_msg.edit(GEO_BLOCK_USER_MSG, parse_mode="html")
    except Exception as e:
        logger.error(f"Userbot Yandex Music xatosi: {e}", exc_info=True)
        await status_msg.edit(f"⚠️ Yandex Music tahlilida xatolik: <code>{html.escape(str(e)[:200])}</code>", parse_mode="html")


def register_music_handlers(client):
    # Notification Bot uchun Yandex Music URL handlerini ro'yxatdan o'tkazish
    register_yandex_notification_bot_handlers()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/music(?:\s+(.*))?$"))
    async def music_cmd_handler(event):
        owner_id = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()

        # 1. Yandex Music URL tekshiruvi (argumentda yoki reply xabarda)
        yandex_url = extract_yandex_music_url(raw_args)
        hint_text = ""
        if yandex_url:
            hint_text = raw_args.replace(yandex_url, "").strip() or _extract_telegram_preview_hint(event.message)
        elif event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                yandex_url = extract_yandex_music_url(reply_msg.raw_text)
                if yandex_url:
                    hint_text = reply_msg.raw_text.replace(yandex_url, "").strip() or _extract_telegram_preview_hint(reply_msg)

        if yandex_url:
            await _handle_yandex_music_in_userbot(client, event, yandex_url, hint_text=hint_text)
            return

        # 2. Oddiy matnli musiqa qidiruvi (mavjud funksiya to'liq saqlanadi)
        query = ""
        track_index = 0

        parts = raw_args.split(maxsplit=1)
        if parts and parts[0].isdigit() and len(parts) > 1:
            track_index = max(0, int(parts[0]) - 1)
            query = parts[1].strip()
        else:
            query = raw_args

        if not query and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                query = reply_msg.raw_text.strip()

        if not query:
            await event.reply(
                "🎵 **MUSIQA QIDIRUVCHI VA YANDEX MUSIC:**\n\n"
                "Ishlatish:\n"
                "• `/music <yandex_music_havola>` — Yandex Music trek/albom/pleylist tahlili, muqova, rasmiy preview va platformalar\n"
                "• `/music <qo'shiq yoki ijrochi nomi>` — Eng mos birinchi qo'shiqni qidirish\n"
                "• `/music 2 <qo'shiq nomi>` — Qidiruvdagi 2-chi variantni yuborish\n"
                "• Yoki havola/nom yozilgan xabarga **Reply** qilib `/music` yuboring.\n\n"
                "💡 Yandex Music havolasini to'g'ridan-to'g'ri **Notification Bot**ga yuborsangiz ham avtomatik ishlaydi!"
            )
            return

        status_msg = await event.reply(f"🔎 **'{query}'** qidirilmoqda...")

        found_results = []
        for bot_name in MUSIC_BOTS:
            try:
                results = await client.inline_query(bot_name, query)
                if results and len(results) > 0:
                    found_results = results
                    break
            except Exception as e:
                logger.warning(f"Music search @{bot_name} error: {e}")

        if not found_results:
            await status_msg.edit(f"⚠️ **'{query}'** bo'yicha hech qanday musiqa topilmadi.")
            return

        target_index = min(track_index, len(found_results) - 1)
        target_result = found_results[target_index]
        title = getattr(target_result, "title", "Musiqa")
        artist = getattr(target_result, "description", "")

        await status_msg.edit(f"🎧 **{title}** ({artist}) chatga yuklanmoqda...")

        try:
            reply_target = event.reply_to_msg_id if event.is_reply else None
            await target_result.click(
                event.chat_id,
                reply_to=reply_target,
            )
            await status_msg.delete()
            try:
                await event.delete()
            except Exception:
                pass
        except Exception as e:
            logger.error(f"Music send error: {e}")
            await status_msg.edit(f"⚠️ Musiqani yuborishda xatolik: {e}")
