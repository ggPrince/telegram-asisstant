import os
import asyncio
import logging
from telethon import events
from groq import Groq
import config
from services.key_manager import key_pool
from services.prince_bridge import get_prince_bridge
from services.text_utils import clean_telegram_markdown
import aiohttp

logger = logging.getLogger("SummarizerHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()


async def generate_summary(text: str) -> str:
    prompt = (
        "Quyidagi matnni diqqat bilan o'rganib chiqib, uning eng muhim 3-5 ta asosiy fikrini (tezisini) ajrating. "
        "Xulosani o'zbek tilida, lo'nda, ravon va chiroyli emojili punktlar bilan yozing. "
        "Ortiqcha gap yoki kirish so'zlar yozmang — FAQAT xulosaning o'zini bering:\n\n"
        f"Matn:\n\"\"\"{text[:4000]}\"\"\""
    )

    # 0. Yagona PRINCE AI Core Router orqali sinash
    if get_prince_bridge().is_ready:
        core_res = await get_prince_bridge().chat_quick(prompt)
        if core_res and core_res.get('content'):
            return core_res['content'].strip()

    # 1. Groq orqali sinash
    if GROQ_API_KEY:
        def _call_groq():
            client = Groq(api_key=GROQ_API_KEY)
            resp = client.chat.completions.create(
                model="qwen/qwen3.8-27b",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=600
            )
            return resp.choices[0].message.content.strip()

        try:
            return await asyncio.to_thread(_call_groq)
        except Exception as e:
            logger.warning(f"Groq summarizer xatosi: {e}")

    # 2. Gemini fallback
    api_key = key_pool.get_key()
    if api_key:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent?key={api_key}"
        payload = {"contents": [{"parts": [{"text": prompt}]}]}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                async with session.post(endpoint, json=payload) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as e:
            logger.warning(f"Gemini summarizer xatosi: {e}")

    return "⚠️ Xulosa tayyorlashda sun'iy intellekt xizmati javob bermadi."


def register_summarizer_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/(?:sum|summary)(?:\s+(.*))?$'))
    async def sum_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_text = event.pattern_match.group(1)
        raw_text = raw_text.strip() if raw_text else ""
        text_to_summarize = ""

        if event.is_reply:
            reply_msg = await event.get_reply_message()
            text_to_summarize = (reply_msg.raw_text or reply_msg.message or reply_msg.text or "").strip() if reply_msg else ""
        elif raw_text:
            text_to_summarize = raw_text

        if not text_to_summarize:
            await event.edit(
                "📄 **Matnni qisqartirish (AI Summarizer):**\n\n"
                "• Xabarga yoki postga **Reply (Javob)** qilib `/sum` deb yozing.\n"
                "• Yoki: `/sum <uzun matn>`"
            )
            return

        if len(text_to_summarize) < 40:
            await event.edit("⚠️ Xulosa qilish uchun matn juda qisqa (kamida 40 ta harf bo'lishi kerak).")
            return

        status_msg = await event.edit("📄 *AI matnni o'qib chiqmoqda va asosiy fikrlarni ajratmoqda...*")

        try:
            summary = await generate_summary(text_to_summarize)
            summary = clean_telegram_markdown(summary)
            resp = (
                f"📄 **MATN XULOSASI (SUMMARY):**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{summary}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"💡 _Matn hajmi: {len(text_to_summarize)} belgidan qisqartirildi_"
            )
            await status_msg.edit(resp)
        except Exception as e:
            logger.error(f"/sum xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
