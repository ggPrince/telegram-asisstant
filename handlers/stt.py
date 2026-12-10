import os
import logging
from telethon import events
import config
from services.voice.transcriber import transcribe_voice

logger = logging.getLogger("STTHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))


def register_stt_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/stt$'))
    async def stt_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        if not event.is_reply:
            await event.edit("⚠️ Ovozli xabarga (Voice yoki Audio) **Reply (Javob)** qilib `/stt` deb yozing.")
            return

        reply_msg = await event.get_reply_message()
        if not (reply_msg.voice or reply_msg.audio or (reply_msg.file and reply_msg.file.mime_type and "audio" in reply_msg.file.mime_type)):
            await event.edit("⚠️ Javob berilgan xabar ovozli xabar yoki audio fayl emas!")
            return

        status_msg = await event.edit("🎙 *Ovozli xabar yuklab olinmoqda va tahlil qilinmoqda...*")

        temp_path = f"/tmp/stt_{reply_msg.id}.ogg"
        try:
            # Faylni yuklab olish
            await reply_msg.download_media(file=temp_path)

            if not os.path.exists(temp_path):
                await status_msg.edit("⚠️ Ovozli xabarni yuklab olib bo'lmadi.")
                return

            await status_msg.edit("🎙 *Ovozli xabar matnga o'girilmoqda...*")
            res = await transcribe_voice(temp_path)
            text = res.get("text", "").strip()

            if not text:
                await status_msg.edit("⚠️ Ovozli xabardagi nutqni aniqlab bo'lmadi (bo'sh yoki tushunarsiz).")
                return

            resp_text = f"**Voice to Text:**\n{text}"
            await status_msg.edit(resp_text)

        except Exception as e:
            logger.error(f"/stt xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
