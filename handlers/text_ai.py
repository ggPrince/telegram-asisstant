import logging
from telethon import events
import config
from services.voice.trigger_detector import is_ai_trigger
from services.gemini_agent import process_ai_query
from services.prince_bridge import get_prince_bridge

_TG_HINTS = ('chat', 'suhbat', 'oqilmagan', "o'qilmagan", 'saved', 'guruh', 'kanal', 'xabar', 'yoz', 'yubor', 'dialog')

logger = logging.getLogger("TextAIHandler")

PROCESSED_MESSAGES = set()

def register_text_ai_handlers(client):
    """Barcha chatlarda o'ta tezkor 'Salom bot' triggeri."""

    @client.on(events.NewMessage(outgoing=True))
    async def handle_outgoing_text_trigger(event):
        if not event.raw_text or event.voice or event.audio:
            return

        if not event.out:
            return

        msg_id = (event.chat_id, event.id)
        if msg_id in PROCESSED_MESSAGES:
            return

        text = event.raw_text.strip()
        triggered, prompt = is_ai_trigger(text)
        if not triggered:
            return

        PROCESSED_MESSAGES.add(msg_id)
        if len(PROCESSED_MESSAGES) > 300:
            PROCESSED_MESSAGES.clear()

        # Bo'sh bo'lsa darhol qisqa javob
        if not prompt:
            await event.reply("Ha, eshitaman.")
            return

        logger.info(f"⚡️ [Text AI Trigger]: Chat ID: {event.chat_id} | Prompt: \"{prompt}\"")

        try:
            # "O'ylanmoqda" matni o'rniga tabiiy Telegram typing chiqarish (kechikishni yo'qotadi)
            async with client.action(event.chat_id, 'typing'):
                ai_reply = None
                if not any(k in prompt.lower() for k in _TG_HINTS) and get_prince_bridge().is_ready:
                    cres = await get_prince_bridge().chat_quick(prompt)
                    if cres and cres.get('content'):
                        ai_reply = cres['content']
                if not ai_reply:
                    ai_reply = await process_ai_query(client, prompt, source="text")
                await event.reply(ai_reply)
        except Exception as e:
            logger.error(f"Text AI xatosi: {e}", exc_info=True)
            await event.reply("⚠️ So'rovni qayta ishlashda xatolik yuz berdi.")
