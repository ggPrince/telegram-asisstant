import os
import re
import asyncio
import logging
import aiohttp
from groq import Groq
import config
from services.key_manager import key_pool

logger = logging.getLogger("GeminiAI")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

GROQ_TRANSLATE_MODELS = [
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
    "qwen/qwen3.6-27b",
]

PRIMARY_MODELS = [
    "gemini-3.6-flash",
    "gemini-flash-latest",
    "gemini-3.7-flash",
]

LANGUAGE_MAP = {
    "uz": "O'zbek tili",
    "en": "Ingliz tili (English)",
    "ru": "Rus tili (Русский)",
    "ko": "Koreys tili (한국어)",
    "tr": "Turk tili (Türkçe)",
    "de": "Nemis tili (Deutsch)",
    "ar": "Arab tili (العربية)",
    "zh": "Xitoy tili (中文)",
    "fr": "Fransuz tili (Français)",
    "es": "Ispan tili (Español)",
    "ja": "Yapon tili (日本語)",
    "it": "Italyan tili (Italiano)",
    "kk": "Qozoq tili",
    "tg": "Tojik tili",
}


async def translate_with_groq(text: str, target_lang_name: str) -> str:
    """O'ta tezkor Groq Qwen/GPT-OSS orqali tarjima (0.2s)."""
    if not GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY topilmadi")

    system_prompt = (
        f"Siz professional, mukammal va adabiy tarjimonsiz. "
        f"Berilgan matnni {target_lang_name}ga tabiiy, aniq va ravon tarjima qiling. "
        "Matnning ma'nosi, uslubi va ohangini to'liq saqlang. "
        "Hech qanday tushuntirish, izoh, kirish yoki xotima so'zlari yozmang — "
        "FAQAT tarjima qilingan tayyor matnni qaytaring."
    )

    def _sync_call(model_name: str):
        client = Groq(api_key=GROQ_API_KEY)
        resp = client.chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Matn:\n\"\"\"{text}\"\"\""}
            ],
            temperature=0.1,
            max_tokens=1500
        )
        return resp.choices[0].message.content.strip()

    for model in GROQ_TRANSLATE_MODELS:
        try:
            result = await asyncio.to_thread(_sync_call, model)
            if result:
                return result
        except Exception as e:
            logger.warning(f"Groq tarjima xatosi ({model}): {e}")
            continue

    raise RuntimeError("Barcha Groq modellari band.")


async def translate_with_gemini(text: str, target_lang_name: str) -> str:
    """Zaxira sifatida Gemini kalitlar rotatsiyasi bilan tarjima."""
    prompt = (
        f"Matnni {target_lang_name}ga aniq va tabiiy tarjima qiling. "
        "Hech qanday izoh qo'shmang — FAQAT tayyor matnni qaytaring:\n\n"
        f"\"\"\"{text}\"\"\""
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}]
    }

    keys_count = len(key_pool.keys) if key_pool.keys else 1
    attempts = max(3, keys_count)

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        for _ in range(attempts):
            api_key = key_pool.get_key()
            if not api_key:
                break

            for model in PRIMARY_MODELS:
                endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                try:
                    async with session.post(endpoint, json=payload) as response:
                        if response.status == 200:
                            data = await response.json()
                            candidates = data.get("candidates", [])
                            if candidates:
                                return candidates[0]["content"]["parts"][0]["text"].strip()
                        elif response.status == 429:
                            key_pool.report_rate_limit(api_key, cooldown_seconds=60)
                            break  # bu kalit limitda, keyingisiga o'tish
                        else:
                            continue
                except Exception as exc:
                    logger.warning(f"Gemini aloqa xatosi ({model}): {exc}")
                    continue

    raise RuntimeError("Gemini serverlari ham band.")


async def translate_text(text: str, target_code: str) -> str:
    """Gibrid tarjima: Avval tezkor Groq, so'ngra ko'p kalitli Gemini."""
    target_lang_name = LANGUAGE_MAP.get(target_code.lower(), target_code)

    # 1. Asosiy: Groq (0.2s tezlik, limitlarsiz)
    try:
        return await translate_with_groq(text, target_lang_name)
    except Exception as e:
        logger.info(f"Groq ishlamadi ({e}), Gemini zaxirasiga o'tilmoqda...")

    # 2. Zaxira: Gemini (6 ta kalit rotatsiyasi)
    try:
        return await translate_with_gemini(text, target_lang_name)
    except Exception as e:
        logger.error(f"Gibrid tarjima xatosi: {e}")
        return f"⚠️ Tarjima qilishda xatolik yuz berdi: {str(e)}"


async def ask_gemini(prompt: str, context: str = None) -> str:
    """Umumiy so'rovlar uchun yordamchi funksiya."""
    return await translate_text(prompt, "uz")
