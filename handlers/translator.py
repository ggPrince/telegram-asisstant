import re
import logging
from telethon import events
import config
from services.gemini_ai import translate_text, LANGUAGE_MAP

logger = logging.getLogger("TranslatorHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))


def detect_target_language(text: str) -> str:
    """Agar til ko'rsatilmagan bo'lsa, oqilona yo'nalishni aniqlash."""
    # Kirill harflari yoki o'zbekcha maxsus belgilar/so'zlar bo'lsa -> Ingliz tiliga
    has_cyrillic = bool(re.search(r'[\u0400-\u04FF]', text))
    has_uzbek_specifics = bool(re.search(
        r"\b(salom|qalay|rahmat|yaxshi|ha|yo'q|men|sen|biz|uchun|bilan|emas|deb|qilish|kerak|bugun|ertaga)\b|[oOgG]['ʻ`‘]",
        text, re.IGNORECASE
    ))
    if has_cyrillic or has_uzbek_specifics:
        return "en"
    # Aks holda (inglizcha yoki boshqa lotincha) -> O'zbek tiliga
    return "uz"


def register_translator_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/(?:tr|translate)(?:\s+(.*))?$'))
    async def translator_router(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = event.pattern_match.group(1)
        raw_args = raw_args.strip() if raw_args else ""

        target_lang_code = None
        content_to_translate = ""

        # 1. Reply holati
        if event.is_reply:
            reply_msg = await event.get_reply_message()
            reply_text = (reply_msg.raw_text or reply_msg.message or "").strip() if reply_msg else ""
            if not reply_text:
                await event.edit("⚠️ Javob berilgan xabarda matn topilmadi.")
                return

            content_to_translate = reply_text

            # Agar buyruqda til berilgan bo'lsa: masalan /tr ru
            if raw_args:
                first_token = raw_args.split()[0].lower()
                if first_token in LANGUAGE_MAP:
                    target_lang_code = first_token
                else:
                    target_lang_code = detect_target_language(content_to_translate)
            else:
                target_lang_code = detect_target_language(content_to_translate)

        # 2. To'g'ridan-to'g'ri matn berilgan holat
        else:
            if not raw_args:
                await event.edit(
                    "🌐 **Aqlli Tarjimon:**\n\n"
                    "• **Avtomatik tarjima:** `/tr Salom, bugun qayerga boramiz?` → *Inglizchaga*\n"
                    "• **Inglizchadan:** `/tr Hello, how are you today?` → *O'zbekchaga*\n"
                    "• **Aniq tilga:** `/tr ru Salom` (ruscha) | `/tr ko Salom` (koreyscha) | `/tr tr Salom` (turkcha)\n"
                    "• **Reply orqali:** Xabarga reply qilib `/tr` yoki `/tr ru` yozing."
                )
                return

            tokens = raw_args.split(maxsplit=1)
            first_token = tokens[0].lower()

            # Birinchi so'z til kodi bo'lsa (masalan /tr ru Salom)
            if first_token in LANGUAGE_MAP and len(tokens) > 1:
                target_lang_code = first_token
                content_to_translate = tokens[1].strip()
            # Birinchi so'z til kodi emas, balki oddiy matn bo'lsa (masalan /tr Salom do'stim)
            else:
                content_to_translate = raw_args
                target_lang_code = detect_target_language(content_to_translate)

        if not content_to_translate:
            await event.edit("⚠️ Tarjima qilish uchun matn kiritilmadi.")
            return

        target_name = LANGUAGE_MAP.get(target_lang_code, target_lang_code.upper())
        status_msg = await event.edit(f"🌐 *Tarjima qilinmoqda ({target_name})...*")

        try:
            translated = await translate_text(content_to_translate, target_lang_code)

            result_msg = (
                f"🌐 **Tarjima ({target_name}):**\n\n"
                f"{translated}"
            )

            if len(result_msg) > 4000:
                result_msg = result_msg[:3990] + "\n\n...[Tarjima qisqartirildi]"

            await status_msg.edit(result_msg)

        except Exception as e:
            logger.error(f"Tarjima xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Tarjimada xatolik yuz berdi: {str(e)}")
