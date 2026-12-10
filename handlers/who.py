import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import events
from telethon.tl.types import User
import config
from services.key_manager import key_pool
import aiohttp
import json

logger = logging.getLogger("WhoHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))


def register_who_handlers(client):
    @client.on(events.NewMessage(pattern=r'^/who(?:\s+(.+))?$'))
    async def who_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        query = event.pattern_match.group(1)
        if not query:
            await (event.edit("⚠️ Kontakt ismini yozing.\nMasalan: `/who Bahodir`") if event.out else event.reply("⚠️ Kontakt ismini yozing."))
            return

        query = query.strip()
        status_msg = await (event.edit(f"🔍 `{query}` qidirilmoqda...") if event.out else event.reply(f"🔍 `{query}` qidirilmoqda..."))

        try:
            # Kontaktni topish
            target = None
            async for dialog in client.iter_dialogs():
                entity = dialog.entity
                if not isinstance(entity, User) or getattr(entity, 'bot', False):
                    continue

                full_name = f"{entity.first_name or ''} {entity.last_name or ''}".strip().lower()
                username = (entity.username or "").lower()

                if query.lower() in full_name or query.lower() == username or query.lower() == f"@{username}":
                    target = dialog
                    break

            if not target:
                await status_msg.edit(f"❌ `{query}` nomli kontakt topilmadi.")
                return

            entity = target.entity
            name = f"{entity.first_name or ''} {entity.last_name or ''}".strip()
            uname = f"@{entity.username}" if entity.username else "username yo'q"

            # Statistika yig'ish
            total = 0
            incoming = 0
            outgoing = 0
            first_msg_date = None
            last_msg_date = None
            hourly = {}

            async for msg in client.iter_messages(entity, limit=500):
                total += 1
                if msg.out:
                    outgoing += 1
                else:
                    incoming += 1

                dt = msg.date.astimezone(TZ)
                hour = dt.hour
                hourly[hour] = hourly.get(hour, 0) + 1

                if first_msg_date is None or msg.date < first_msg_date:
                    first_msg_date = msg.date
                if last_msg_date is None or msg.date > last_msg_date:
                    last_msg_date = msg.date

            # Eng faol soat
            top_hour = max(hourly, key=hourly.get) if hourly else 0
            top_hour_text = f"{top_hour:02d}:00–{(top_hour+1)%24:02d}:00"

            # Oxirgi suhbat qancha vaqt oldin
            now = datetime.now(TZ)
            if last_msg_date:
                last_local = last_msg_date.astimezone(TZ)
                diff = now - last_local
                if diff.days == 0:
                    ago = "Bugun"
                elif diff.days == 1:
                    ago = "Kecha"
                elif diff.days < 7:
                    ago = f"{diff.days} kun oldin"
                elif diff.days < 30:
                    ago = f"{diff.days // 7} hafta oldin"
                else:
                    ago = f"{diff.days // 30} oy oldin"
                last_date_str = last_local.strftime("%d.%m.%Y %H:%M")
            else:
                ago = "Noma'lum"
                last_date_str = "—"

            first_date_str = first_msg_date.astimezone(TZ).strftime("%d.%m.%Y") if first_msg_date else "—"

            # AI xulosa
            ai_summary = ""
            gemini_key = key_pool.get_key()
            if gemini_key and total > 0:
                try:
                    stats_text = (
                        f"Kontakt: {name}. Jami xabarlar: {total} (kiruvchi: {incoming}, chiquvchi: {outgoing}). "
                        f"Birinchi xabar: {first_date_str}. Oxirgi xabar: {last_date_str} ({ago}). "
                        f"Eng faol soat: {top_hour_text}."
                    )
                    prompt = (
                        f"Quyidagi Telegram kontakt statistikasiga asoslanib, 1-2 gapda qisqacha tavsif yozib bering "
                        f"(do'stona uslubda, o'zbek tilida). Yangi ma'lumot to'qimang:\n{stats_text}"
                    )
                    payload = {"contents": [{"parts": [{"text": prompt}]}]}
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent?key={gemini_key}"
                        async with session.post(endpoint, json=payload) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                ai_summary = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                except Exception as e:
                    logger.warning(f"AI xulosa xatosi: {e}")

            text = (
                f"👤 **KONTAKT: {name}**\n"
                f"━━━━━━━━━━━━━━\n"
                f"📛 **Ism:** {name}\n"
                f"🔗 **Username:** {uname}\n"
                f"🆔 **ID:** `{entity.id}`\n"
                f"━━━━━━━━━━━━━━\n"
                f"💬 **Jami xabarlar:** {total} (oxirgi 500 tadan)\n"
                f"📥 Kiruvchi: {incoming} | 📤 Chiquvchi: {outgoing}\n"
                f"📅 **Birinchi xabar:** {first_date_str}\n"
                f"🕐 **Oxirgi xabar:** {last_date_str} ({ago})\n"
                f"⏰ **Eng faol vaqt:** {top_hour_text}\n"
            )

            if ai_summary:
                text += f"━━━━━━━━━━━━━━\n🧠 **AI xulosa:** {ai_summary}"

            await status_msg.edit(text)

        except Exception as e:
            logger.error(f"/who xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik: {str(e)}")
