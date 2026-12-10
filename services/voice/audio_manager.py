import os
import tempfile
import logging
from contextlib import asynccontextmanager

logger = logging.getLogger("VoiceAudioManager")

@asynccontextmanager
async def handle_temp_voice(client, message):
    """
    Ovozli xabarni vaqtinchalik (.ogg) faylga yuklaydi va ish tugagach 
    (hatto xato bo'lsa ham) uni xavfsiz o'chiradi.
    """
    temp_path = None
    try:
        # Vaqtinchalik fayl nomini olish
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tf:
            temp_path = tf.name

        # Telegramdan ovozni yuklab olish
        await client.download_media(message, file=temp_path)
        yield temp_path

    except Exception as e:
        logger.error(f"Audio yuklab olishda xatolik: {e}")
        raise e

    finally:
        # Faylni diskdan o'chirish (tozalash kafolati)
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception as e:
                logger.warning(f"Vaqtinchalik audio faylni o'chirishda xato: {e}")
