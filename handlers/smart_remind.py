import re
import json
import logging
import aiohttp
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import events
import config
from services.key_manager import key_pool
from database.connection import get_db

logger = logging.getLogger("SmartRemindHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))


def register_smart_remind_handlers(client):

    @client.on(events.NewMessage(outgoing=True, pattern=r'^/(?:smartremind|sremind)(?:\s+(.+))?$'))
    async def smart_remind_cmd(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        prompt = event.pattern_match.group(1)
        if not prompt or not prompt.strip():
            await event.edit(
                "⏰ **Smart Eslatma (AI orqali):**\n\n"
                "Foydalanish: `/sremind <istalgan tabiiy tildagi eslatma>`\n\n"
                "Misollar:\n"
                "• `/sremind Ertaga ertalab 8:30 da imtihon bor`\n"
                "• `/sremind Bugun kechqurun soat 20:00 da dori ichish kerak`\n"
                "• `/sremind 2 soatdan keyin kitobni qaytarish`\n"
                "• `/sremind Dushanba kuni 15:00 da yig'ilish`"
            )
            return

        prompt = prompt.strip()
        status_msg = await event.edit("🧠 *AI eslatma vaqtini tahlil qilmoqda...*")

        gemini_key = key_pool.get_key()
        if not gemini_key:
            await status_msg.edit("⚠️ Gemini API kaliti topilmadi.")
            return

        now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S (%A)")

        system_instruction = (
            f"Hozirgi sana va vaqt (Toshkent vaqti): {now_str}.\n"
            "Foydalanuvchining o'zbek tilidagi tabiiy eslatma so'rovidan aniq sana-vaqt (YYYY-MM-DD HH:MM:00) "
            "va vazifa matnini ajratib oling.\n"
            "Natijani FAQAT quyidagi JSON formatida qaytaring, hech qanday qo'shimcha matn yoki izoh yozmang:\n"
            '{"datetime": "YYYY-MM-DD HH:MM:00", "task": "vazifa matni"}\n'
            "Agar foydalanuvchi soatni aniq aytmasa, mantiqiy vaqt tanlang (masalan, ertalab: 09:00, kechqurun: 19:00, tushdan keyin: 14:00)."
        )

        user_content = f"Eslatma so'rovi: {prompt}"

        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": f"{system_instruction}\n\n{user_content}"}
                    ]
                }
            ]
        }

        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-3.6-flash:generateContent?key={gemini_key}"
        )

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                async with session.post(endpoint, json=payload) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    else:
                        await status_msg.edit(f"⚠️ AI xizmati javob bermadi ({resp.status}).")
                        return

            # JSON qidirish
            json_match = re.search(r'\{.*\}', raw_text, re.DOTALL)
            if not json_match:
                await status_msg.edit(f"⚠️ AI vaqtni aniqlay olmadi: {raw_text[:100]}")
                return

            parsed = json.loads(json_match.group(0))
            remind_at = parsed.get("datetime", "").strip()
            task_text = parsed.get("task", prompt).strip()

            # Sanani validatsiya qilish
            try:
                target_dt = datetime.strptime(remind_at, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                # Agar soniya kiritilmagan bo'lsa
                target_dt = datetime.strptime(remind_at, "%Y-%m-%d %H:%M")
                remind_at = target_dt.strftime("%Y-%m-%d %H:%M:00")

            # Bazaga yozish
            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO reminders (user_id, message, remind_at, is_sent) VALUES (?, ?, ?, 0)",
                (event.sender_id, task_text, remind_at),
            )
            await db.commit()
            rem_id = cursor.lastrowid
            await db.close()

            await status_msg.edit(
                f"✅ **Smart Eslatma saqlandi! (ID: `#{rem_id}`)**\n"
                f"━━━━━━━━━━━━━━\n"
                f"📝 **Vazifa:** {task_text}\n"
                f"⏰ **Vaqti:** `{remind_at}`\n\n"
                f"🔔 Vaqti kelganda Notification Bot orqali telefoningizga yuboriladi."
            )

        except Exception as e:
            logger.error(f"SmartRemind xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
