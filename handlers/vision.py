import os
import base64
import logging
import aiohttp
from telethon import events
import config
from services.key_manager import key_pool
from services.text_utils import clean_telegram_markdown

logger = logging.getLogger("VisionHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

VISION_MODELS = [
    "gemini-flash-latest",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
]


async def analyze_image_with_gemini(image_bytes: bytes, prompt: str, mime_type: str = "image/jpeg") -> str:
    b64_data = base64.b64encode(image_bytes).decode('utf-8')

    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": b64_data
                        }
                    },
                    {
                        "text": prompt
                    }
                ]
            }
        ]
    }

    keys_count = len(key_pool.keys) if key_pool.keys else 1
    attempts = max(3, keys_count)

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        for _ in range(attempts):
            api_key = key_pool.get_key()
            if not api_key:
                break

            for model in VISION_MODELS:
                endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                try:
                    async with session.post(endpoint, json=payload) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            candidates = data.get("candidates", [])
                            if candidates:
                                raw_text = candidates[0]["content"]["parts"][0]["text"].strip()
                                return clean_telegram_markdown(raw_text)
                        elif resp.status == 429:
                            key_pool.report_rate_limit(api_key, cooldown_seconds=60)
                            break  # bu kalit limitda, darhol keyingi kalitga o'tish
                        else:
                            continue
                except Exception as exc:
                    logger.warning(f"Vision aloqa xatosi ({model}): {exc}")
                    continue

    return "⚠️ Sun'iy intellekt serverlari band. Iltimos, birozdan so'ng qayta urining."


def register_vision_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/(?:see|ocr)(?:\s+(.*))?$'))
    async def vision_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        cmd = event.raw_text.split()[0].lower()
        is_ocr = cmd == "/ocr"
        custom_query = event.pattern_match.group(1)
        custom_query = custom_query.strip() if custom_query else ""

        if not event.is_reply:
            await event.edit(
                "📸 **Vision AI (Rasm tahlili):**\n\n"
                "• Rasmga yoki hujjatga **Reply (Javob)** qilib yozing:\n"
                "  - `/ocr` — Rasmdagi barcha yozuvlarni toza matn qilib olish\n"
                "  - `/see` — Rasmda nima borligini batafsil tushunish\n"
                "  - `/see Bu qanday meva?` — Rasm bo'yicha aniq savol berish"
            )
            return

        reply_msg = await event.get_reply_message()
        if not (reply_msg.photo or (reply_msg.document and getattr(reply_msg.file, 'mime_type', '').startswith('image/'))):
            await event.edit("⚠️ Javob berilgan xabar rasm emas!")
            return

        status_msg = await event.edit("📸 *Rasm tahlil qilinmoqda...*")

        temp_path = f"/tmp/vis_{reply_msg.id}.jpg"
        try:
            await reply_msg.download_media(file=temp_path)
            if not os.path.exists(temp_path):
                await status_msg.edit("⚠️ Rasmni yuklab olib bo'lmadi.")
                return

            with open(temp_path, "rb") as f:
                img_bytes = f.read()

            if is_ocr:
                prompt = (
                    "Ushbu rasmdagi barcha matnlarni to'liq, imlo qoidalariga amal qilgan holda ajratib bering. "
                    "Matnni o'zbek lotin imlosida aniq va chiroyli formatda yozing. Ortiqcha izoh yozmang."
                )
                header = "📝 **RASMDAGI MATN (OCR):**"
            else:
                if custom_query:
                    prompt = f"Rasmga qarab quyidagi savolga o'zbek tilida aniq, ravon va batafsil javob bering: {custom_query}"
                    header = f"🔍 **SAVOL JAVOBI:** `{custom_query}`"
                else:
                    prompt = (
                        "Ushbu rasmda nima tasvirlanganini, asosiy obyektlar va tafsilotlarni o'zbek tilida "
                        "chiroyli va batafsil tahlil qilib bering."
                    )
                    header = "📸 **RASM TAHLILI (VISION AI):**"

            answer = await analyze_image_with_gemini(img_bytes, prompt)
            clean_answer = clean_telegram_markdown(answer)

            resp = (
                f"{header}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{clean_answer}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👁 _Gemini Vision AI orqali tahlil qilindi_"
            )
            await status_msg.edit(resp)

        except Exception as e:
            logger.error(f"/see xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
