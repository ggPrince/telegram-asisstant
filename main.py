import os
import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import TelegramClient, events
from telethon.tl.types import User

import config
from services.stat_db import init_stat_db, record_message, record_heartbeat
from services.stat_service import get_local_day_bounds
from services.notification_service import notification_service

# Barcha mavjud modullar
from handlers.ai import register_ai_handlers
from handlers.alerts import register_alerts_handlers
from handlers.antidelete import register_antidelete_handlers
from handlers.downloader import register_downloader_handlers
from handlers.text_ai import register_text_ai_handlers
from handlers.expenses import register_expenses_handlers
from handlers.links import register_links_handlers
from handlers.notes import register_notes_handlers
from handlers.reminders import register_reminders_handlers
from handlers.stat import register_stat_handlers
from handlers.status import register_status_handlers
from handlers.study import register_study_handlers
from handlers.tasks import register_tasks_handlers
from handlers.translator import register_translator_handlers
from handlers.voice import register_voice_handlers
from handlers.quick_save import register_quick_save_handlers
from handlers.currency import register_currency_handlers
from handlers.weather import register_weather_handlers
from handlers.auto_reply import register_auto_reply_handlers
from handlers.who import register_who_handlers
from handlers.smart_remind import register_smart_remind_handlers
from handlers.daily_digest import register_daily_digest_handlers
from handlers.schedule_msg import register_schedule_msg_handlers
from handlers.stt import register_stt_handlers
from handlers.summarizer import register_summarizer_handlers
from handlers.vision import register_vision_handlers
from handlers.expense_chart import register_expense_chart_handlers
from handlers.qr_tool import register_qr_tool_handlers
from handlers.global_search import register_global_search_handlers

# 12 ta yangi super-funksiya modullari
from handlers.tts_handler import register_tts_handlers
from handlers.media_tools import register_media_tools_handlers
from handlers.music_finder import register_music_handlers
from handlers.pdf_tool import register_pdf_handlers
from handlers.archiver import register_archiver_handlers
from handlers.telegraph_tool import register_telegraph_handlers
from handlers.sticker_maker import register_sticker_handlers
from handlers.quote_sticker import register_quote_handlers
from handlers.carbon_code import register_carbon_handlers
from handlers.ghost_msg import register_ghost_handlers
from handlers.clean_meta import register_clean_meta_handlers
from handlers.scan_link import register_scan_link_handlers
from handlers.group_stat import register_group_stat_handlers
from handlers.chat_stat import register_chat_stat_handlers
from handlers.pomodoro import register_pomodoro_handlers
from handlers.always_online import register_always_online_handlers
from handlers.live_bio import register_live_bio_handlers
from handlers.fake_action import register_fake_action_handlers
from handlers.typewriter import register_typewriter_handlers
from handlers.auto_react import register_auto_react_handlers
from handlers.voice_converter import register_voice_converter_handlers
from handlers.post_fetcher import register_post_fetcher_handlers
from handlers.tempmail import register_tempmail_handlers
from handlers.audio_tagger import register_audio_tagger_handlers
from handlers.lyrics_finder import register_lyrics_handlers
from handlers.image_sketch import register_image_sketch_handlers
from handlers.morning_briefing import register_morning_briefing_handlers
from handlers.cloud_backup import register_cloud_backup_handlers
from handlers.group_mention import register_group_mention_handlers
from handlers.contact_mutual import register_contact_mutual_handlers
from handlers.notification_menu import register_notification_menu_handlers
from handlers.rag_index import register_rag_index_handlers
from services.control_server import start_control_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger("Main")

SESSION = getattr(config, 'SESSION_NAME', getattr(config, 'SESSION_PATH', 'assistant'))
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

client = TelegramClient(
    SESSION,
    config.API_ID,
    config.API_HASH
)

async def catch_up_today_messages():
    logger.info("Bugungi xabarlar sinxronizatsiya qilinmoqda...")
    start_ts, end_ts, tz, _ = get_local_day_bounds()
    
    dialogs = await client.get_dialogs(limit=15)
    for dialog in dialogs:
        entity = dialog.entity
        if not isinstance(entity, User) or getattr(entity, 'bot', False) or entity.id == OWNER_ID:
            continue
        
        chat_name = dialog.name or "Foydalanuvchi"
        async for msg in client.iter_messages(entity, offset_date=datetime.fromtimestamp(end_ts, tz), limit=100):
            msg_ts = int(msg.date.timestamp())
            if msg_ts < start_ts:
                break
            record_message(
                message_id=msg.id,
                chat_id=dialog.id,
                sender_id=msg.sender_id or 0,
                chat_name=chat_name,
                is_outgoing=msg.out,
                timestamp=msg_ts
            )
    logger.info("Sinxronizatsiya yakunlandi.")

def register_activity_tracker(client):
    @client.on(events.NewMessage)
    async def incoming_outgoing_tracker(event):
        if not event.is_private:
            return

        chat = await event.get_chat()
        if not isinstance(chat, User) or getattr(chat, 'bot', False) or chat.id == OWNER_ID:
            return

        chat_name = f"{chat.first_name or ''} {chat.last_name or ''}".strip() or (chat.username or "Foydalanuvchi")
        msg_ts = int(event.message.date.timestamp())

        record_message(
            message_id=event.message.id,
            chat_id=chat.id,
            sender_id=event.sender_id or 0,
            chat_name=chat_name,
            is_outgoing=event.out,
            timestamp=msg_ts
        )

async def heartbeat_loop():
    while True:
        try:
            record_heartbeat(int(datetime.now().timestamp()))
        except Exception:
            pass
        await asyncio.sleep(180)

async def main():
    print("Ma'lumotlar bazasi tekshirilmoqda...")
    init_stat_db()

    # Startup Notification tekshiruvi
    if notification_service.is_configured():
        logger.info("Notification Service faollashtirildi.")
    else:
        logger.warning("OGOHLANTIRISH: NOTIFICATION_BOT_TOKEN yoki NOTIFICATION_CHAT_ID o'rnatilmagan.")

    print("Telegram tarmog'iga ulanmoqda...")
    await client.start()
    
    register_activity_tracker(client)
    register_status_handlers(client)
    register_stat_handlers(client)
    register_ai_handlers(client)
    register_tasks_handlers(client)
    register_notes_handlers(client)
    register_reminders_handlers(client)
    register_expenses_handlers(client)
    register_links_handlers(client)
    register_study_handlers(client)
    register_translator_handlers(client)
    register_alerts_handlers(client)
    register_antidelete_handlers(client)
    register_downloader_handlers(client)
    register_voice_handlers(client)
    register_quick_save_handlers(client)
    register_currency_handlers(client)
    register_weather_handlers(client)
    register_auto_reply_handlers(client)
    register_who_handlers(client)
    register_smart_remind_handlers(client)
    register_daily_digest_handlers(client)
    register_schedule_msg_handlers(client)
    register_stt_handlers(client)
    register_summarizer_handlers(client)
    register_vision_handlers(client)
    register_expense_chart_handlers(client)
    register_qr_tool_handlers(client)
    register_global_search_handlers(client)
    register_text_ai_handlers(client)
    
    # 12 ta yangi super-funksiyalarni ro'yxatdan o'tkazish
    register_tts_handlers(client)
    register_media_tools_handlers(client)
    register_music_handlers(client)
    register_pdf_handlers(client)
    register_archiver_handlers(client)
    register_telegraph_handlers(client)
    register_sticker_handlers(client)
    register_quote_handlers(client)
    register_carbon_handlers(client)
    register_ghost_handlers(client)
    register_clean_meta_handlers(client)
    register_scan_link_handlers(client)
    register_group_stat_handlers(client)
    register_chat_stat_handlers(client)
    register_pomodoro_handlers(client)
    register_always_online_handlers(client)
    register_live_bio_handlers(client)
    register_fake_action_handlers(client)
    register_typewriter_handlers(client)
    register_auto_react_handlers(client)
    register_voice_converter_handlers(client)
    register_post_fetcher_handlers(client)
    register_tempmail_handlers(client)
    register_audio_tagger_handlers(client)
    register_lyrics_handlers(client)
    register_image_sketch_handlers(client)
    register_morning_briefing_handlers(client)
    register_cloud_backup_handlers(client)
    register_group_mention_handlers(client)
    register_contact_mutual_handlers(client)
    register_notification_menu_handlers(client)
    register_rag_index_handlers(client)
    
    logger.info("Barcha yangi modullar (TTS, Media, Music, PDF, Zip, Telegraph, Sticker, Carbon, Ghost, CleanMeta, ScanLink, GroupStat, AlwaysOnline, MorningBriefing, CloudBackup, GroupMention, ContactMutual, NotificationMenu, QuoteSticker, LiveBio, FakeAction, Typewriter, AutoReact, VoiceConverter, PostFetcher, TempMail, AudioTagger, LyricsFinder, ImageSketch) muvaffaqiyatli ishga tushirildi!")


    try:
        await catch_up_today_messages()
    except Exception as e:
        logger.warning(f"Sinxronizatsiyada ogohlantirish: {e}")

    asyncio.create_task(heartbeat_loop())
    asyncio.create_task(start_control_server(client))

    print("User Client va Universal Notification tizimi to'liq ishga tushdi!")
    await client.run_until_disconnected()

if __name__ == "__main__":
    client.loop.run_until_complete(main())
