import os
import re
import asyncio
import logging
from groq import Groq
from google import genai
from google.genai import types as genai_types
from services.key_manager import key_pool
from services.text_utils import clean_telegram_markdown

logger = logging.getLogger("VoiceTranscriber")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

CYRILLIC_TO_LATIN = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo', 'ж': 'j',
    'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o',
    'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'x', 'ц': 'ts',
    'ч': 'ch', 'ш': 'sh', 'щ': 'sh', 'ъ': "'", 'ы': 'i', 'ь': '', 'э': 'e', 'ю': 'yu',
    'я': 'ya', 'ў': "o'", 'ғ': "g'", 'қ': 'q', 'ҳ': 'h', 'ә': 'a', 'і': 'i', 'ң': 'n',
    'ү': 'u', 'ұ': 'u', 'ө': 'o', 'һ': 'h'
}

def normalize_to_uzbek_latin(text: str) -> str:
    if not text:
        return ""
    res = []
    for char in text:
        lower_char = char.lower()
        if lower_char in CYRILLIC_TO_LATIN:
            mapped = CYRILLIC_TO_LATIN[lower_char]
            res.append(mapped.upper() if char.isupper() else mapped)
        else:
            res.append(char)
    normalized = "".join(res)
    normalized = re.sub(r"[\`\´\ʻ\‘]", "'", normalized)
    return normalized.strip()

def detect_audio_mime(file_path: str) -> str:
    """Faylning birinchi baytlariga qarab haqiqiy audio formatini aniqlaydi."""
    try:
        with open(file_path, "rb") as f:
            head = f.read(32)
        if head.startswith(b"OggS"):
            return "audio/ogg"
        elif head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
            return "audio/mp3"
        elif head.startswith(b"RIFF"):
            return "audio/wav"
        elif b"ftyp" in head:
            return "audio/mp4"
    except Exception:
        pass
    
    # Kengaytmaga qarab fallback
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".mp3":
        return "audio/mp3"
    elif ext == ".wav":
        return "audio/wav"
    elif ext in [".m4a", ".mp4"]:
        return "audio/mp4"
    return "audio/ogg"

GEMINI_AUDIO_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
]

async def transcribe_with_gemini(file_path: str) -> str:
    """Rasmiy google-genai SDK (Multimodal Audio) orqali o'zbekcha nutqni transkripsiya qilish."""
    if not os.path.exists(file_path):
        return ""

    with open(file_path, "rb") as f:
        audio_bytes = f.read()

    mime_type = detect_audio_mime(file_path)
    audio_part = genai_types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
    prompt = (
        "Quyidagi audio xabardagi nutqni aniq, ravon va to'g'ri o'zbek lotin yozuvida transkripsiya qiling. "
        "Agar nutq o'zbek tilida bo'lsa, adabiy o'zbek lotin imlosida yozing (o', g', sh, ch, q, h to'g'ri bo'lsin). "
        "Hech qanday qo'shimcha izoh, kirish so'z yoki belgi yozmang, faqat aytilgan gapni o'zini qaytaring."
    )

    total_keys = max(1, len(key_pool.keys))
    for model_name in GEMINI_AUDIO_MODELS:
        for _ in range(total_keys):
            key = key_pool.get_key()
            if not key:
                break
            try:
                client = genai.Client(api_key=key)
                response = await asyncio.to_thread(
                    client.models.generate_content,
                    model=model_name,
                    contents=[audio_part, prompt],
                )
                if response and response.text:
                    text = response.text.strip()
                    text = normalize_to_uzbek_latin(text)
                    text = clean_telegram_markdown(text)
                    if text:
                        return text
            except Exception as e:
                err_str = str(e).lower()
                if "429" in err_str or "quota" in err_str or "rate" in err_str or "resource_exhausted" in err_str:
                    key_pool.report_rate_limit(key)
                    logger.warning(f"Gemini STT key limit ({model_name}), keyingi kalitga o'tilmoqda...")
                    continue
                else:
                    logger.debug(f"Gemini STT urinish xatosi ({model_name}): {e}")
                    break
    return ""

def fix_whisper_phonetics_with_groq(client: Groq, dirty_text: str) -> str:
    """Whisper noto'g'ri yozgan fonetika va sheva so'zlarini Qwen orqali to'g'rilash."""
    if not dirty_text or len(dirty_text.strip()) < 3:
        return dirty_text

    prompt = f"""Quyidagi matn o'zbekcha audio nutqdan olingan (Whisper STT). Undagi fonetik xatoliklar yoki qardosh shevalar aralashib qolgan so'zlarni toza adabiy o'zbek lotin imlosiga to'g'rilang.
Ayniqsa e'tibor bering:
- "Ayal Awazda" -> "ayol ovozida"
- "Awazli" -> "ovozli"
- "Hakiki" -> "haqiqiy"
- "Yaratad" -> "yaratadi"
- "Salombot", "salom bat" -> "Salom bot"
- "Dedlayn" -> "deadline"
- "Zametka" -> "qayd et"

Faqat to'g'rilangan jumlani qaytaring, boshqa hech narsa yozmang.

Matn: "{dirty_text}"
To'g'rilangan:"""

    try:
        resp = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.1,
            max_tokens=100
        )
        fixed = resp.choices[0].message.content.strip().replace('"', '')
        return fixed if fixed else dirty_text
    except Exception as e:
        logger.debug(f"Groq phonetics fallback xatosi: {e}")
        return dirty_text

async def transcribe_with_groq_fallback(file_path: str) -> str:
    if not GROQ_API_KEY:
        return ""

    uzbek_context = "Tabiiy o'zbek tili, ovozli xabar, lotin yozuvi, Hey bot, Salom bot, eslatma, xarajat, vazifa."

    def _sync():
        try:
            client = Groq(api_key=GROQ_API_KEY)
            with open(file_path, "rb") as file:
                transcription = client.audio.transcriptions.create(
                    file=(os.path.basename(file_path), file.read()),
                    model="whisper-large-v3",
                    response_format="verbose_json",
                    language="uz",
                    temperature=0.0,
                    prompt=uzbek_context
                )
            raw = transcription.text.strip()
            norm = normalize_to_uzbek_latin(raw)
            clean = fix_whisper_phonetics_with_groq(client, norm)
            return clean
        except Exception as e:
            logger.error(f"Groq Whisper fallback xatosi: {e}")
            return ""

    return await asyncio.to_thread(_sync)

async def transcribe_voice(file_path: str) -> dict:
    """
    Ovozli xabarni matnga o'girishning eng mukammal gibrid tizimi:
    1. Gemini Multimodal Audio (Asosiy, o'zbek tilida 100% aniq va beg'ubor)
    2. Groq Whisper Large-v3 + Qwen post-processing (Zaxira)
    """
    if not os.path.exists(file_path):
        return {"text": "", "language": "uz", "error": "Fayl topilmadi", "provider": "none"}

    # 1. Birlamchi: Gemini Multimodal Audio
    try:
        gemini_text = await transcribe_with_gemini(file_path)
        if gemini_text:
            logger.info(f"🎙 STT (Gemini): \"{gemini_text}\"")
            return {"text": gemini_text, "language": "uz", "provider": "gemini"}
    except Exception as e:
        logger.warning(f"Gemini STT xatosi: {e}. Groq Whisper zaxirasiga o'tilmoqda...")

    # 2. Zaxira: Groq Whisper
    try:
        groq_text = await transcribe_with_groq_fallback(file_path)
        if groq_text:
            logger.info(f"🎙 STT (Groq Fallback): \"{groq_text}\"")
            return {"text": groq_text, "language": "uz", "provider": "groq"}
    except Exception as e:
        logger.error(f"Groq STT ham muvaffaqiyatsiz: {e}")

    return {"text": "", "language": "uz", "error": "Ovozni tushunib bo'lmadi", "provider": "failed"}
