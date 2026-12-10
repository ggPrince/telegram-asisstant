import os
import re
import uuid
import asyncio
import logging
import edge_tts
from telethon import events
import config

logger = logging.getLogger("TTSHandler")

VOICES = {
    "uz": "uz-UZ-MadinaNeural",
    "uz_m": "uz-UZ-SardorNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "en": "en-US-JennyNeural",
}

def detect_language(text: str) -> str:
    # Oddiy va ishonchli til detektori
    cyrillic_count = len(re.findall(r'[\u0400-\u04FF]', text))
    if cyrillic_count > len(text) * 0.3:
        return "ru"
    
    # O'zbekcha o'ziga xos so'zlar/harflar
    uz_markers = ["men", "sen", "u", "biz", "siz", "ular", "bo'ldi", "qildi", "kerak", "uchun", "bilan", "nima", "qanday", "salom", "rahmat", "o'", "g'"]
    lower_text = text.lower()
    for m in uz_markers:
        if m in lower_text:
            return "uz"
            
    return "uz" # Standart: O'zbek tili

def register_tts_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def tts_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        raw_text = (event.raw_text or "").strip()
        if not raw_text.startswith("/tts"):
            return

        args = raw_text[4:].strip()
        text_to_speak = ""
        voice = VOICES["uz"]

        # 1. Matn reply qilingan xabardan olinadimi yoki buyruqdanmi?
        if event.is_reply and not args:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                text_to_speak = reply_msg.raw_text.strip()
        elif args:
            # Til yoki ovoz prefiksi bormi? (masalan: /tts ru Salom yoki /tts m Salom)
            parts = args.split(maxsplit=1)
            first_word = parts[0].lower()
            if first_word in VOICES and len(parts) > 1:
                voice = VOICES[first_word]
                text_to_speak = parts[1].strip()
            elif first_word in ["m", "erkak", "sardor"] and len(parts) > 1:
                voice = VOICES["uz_m"]
                text_to_speak = parts[1].strip()
            else:
                text_to_speak = args

        if not text_to_speak and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                text_to_speak = reply_msg.raw_text.strip()

        if not text_to_speak:
            await event.reply(
                "🎙 **OVOZLI XABAR GENERATORI (TTS):**\n\n"
                "Ishlatish:\n"
                "• `/tts <matn>` — Matnni ovozli xabarga aylantirish\n"
                "• `/tts m <matn>` — Erkak kishi ovozida (Sardor)\n"
                "• `/tts ru <matn>` — Rus tilida (Svetlana)\n"
                "• `/tts en <matn>` — Ingliz tilida (Jenny)\n"
                "• Yoki istalgan matnli xabarga **Reply** qilib `/tts` yuboring."
            )
            return

        # Agar til ko'rsatilmagan bo'lsa, avtomatik aniqlash
        if voice == VOICES["uz"]:
            detected = detect_language(text_to_speak)
            voice = VOICES.get(detected, VOICES["uz"])

        status_msg = await event.reply("🎙 Ovoz generatsiya qilinmoqda...")

        temp_mp3 = f"/tmp/tts_{uuid.uuid4().hex[:8]}.mp3"
        temp_ogg = f"/tmp/tts_{uuid.uuid4().hex[:8]}.ogg"

        try:
            communicate = edge_tts.Communicate(text_to_speak, voice)
            await communicate.save(temp_mp3)

            # OGG Opus ga aylantirish (Telegram voice note sifatida mukammal ko'rinishi uchun)
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-i", temp_mp3,
                "-c:a", "libopus", "-b:a", "32k", "-vbr", "on", temp_ogg,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.wait()

            send_file_path = temp_ogg if os.path.exists(temp_ogg) and os.path.getsize(temp_ogg) > 0 else temp_mp3

            reply_target = event.reply_to_msg_id if event.is_reply else None
            await client.send_file(
                event.chat_id,
                send_file_path,
                voice_note=True,
                reply_to=reply_target
            )
            await status_msg.delete()
            # Asl buyruq xabarini ham o'chirish (agar xohlasa toza chiqishi uchun)
            try:
                await event.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"TTS xatolik: {e}")
            await status_msg.edit(f"⚠️ Ovoz generatsiya qilishda xatolik: {e}")
        finally:
            for p in [temp_mp3, temp_ogg]:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
