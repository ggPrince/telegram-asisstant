import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
import aiohttp
from telethon import events

import config
from database.connection import get_db
from services.notification_service import notification_service, Priority

logger = logging.getLogger("MorningBriefing")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
USER_NAME = getattr(config, 'USER_NAME', 'Ibrohimjon')
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))

BRIEFING_HOUR = 8
BRIEFING_MINUTE = 0

WEATHER_ICONS = {
    "Sunny": "☀️", "Clear": "☀️", "Partly cloudy": "⛅",
    "Cloudy": "☁️", "Overcast": "☁️", "Mist": "🌫",
    "Fog": "🌫", "Light rain": "🌦", "Rain": "🌧",
    "Heavy rain": "🌧", "Thunderstorm": "⛈", "Snow": "🌨",
}


def get_weather_icon(desc: str) -> str:
    for key, icon in WEATHER_ICONS.items():
        if key.lower() in desc.lower():
            return icon
    return "🌤"


async def get_tashkent_weather() -> str:
    """Toshkent shahri uchun qisqa ob-havo xulosasi."""
    url = "https://wttr.in/Tashkent?format=j1"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    curr = data.get("current_condition", [{}])[0]
                    temp = curr.get("temp_C", "?")
                    feels = curr.get("FeelsLikeC", temp)
                    desc = curr.get("weatherDesc", [{}])[0].get("value", "Ochiq havo")
                    icon = get_weather_icon(desc)

                    # Bugungi prognoz
                    today_w = data.get("weather", [{}])[0]
                    max_t = today_w.get("maxtempC", "?")
                    min_t = today_w.get("mintempC", "?")

                    return (
                        f"• Harorat: **{temp}°C** (Tuyulishi: {feels}°C)\n"
                        f"• Holat: {icon} {desc}\n"
                        f"• Kunduzgi oraliq: **{min_t}°C ... {max_t}°C**"
                    )
    except Exception as e:
        logger.warning(f"Weather error: {e}")
    return "• Ob-havo ma'lumotini yuklab bo'lmadi."


async def get_top_currencies() -> str:
    """Markaziy Bankdan USD, EUR, RUB kurslarini oladi."""
    url = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    res_map = {item.get("Ccy"): item for item in data if item.get("Ccy") in ["USD", "EUR", "RUB"]}

                    lines = []
                    flags = {"USD": "🇺🇸", "EUR": "🇪🇺", "RUB": "🇷🇺"}
                    for ccy in ["USD", "EUR", "RUB"]:
                        if ccy in res_map:
                            item = res_map[ccy]
                            rate = float(item.get("Rate", 0))
                            diff = float(item.get("Diff", 0))
                            sign = f"+{diff:g}" if diff > 0 else f"{diff:g}" if diff < 0 else "0"
                            lines.append(f"• {flags.get(ccy, '💱')} **{ccy}:** `{rate:,.2f} so'm` ({sign})")
                    if lines:
                        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"Currency error: {e}")
    return "• Valyuta kurslarini yuklab bo'lmadi."


async def generate_morning_briefing_text() -> str:
    """Ertalabki to'liq shaxsiy dayjest matnini yaratadi."""
    now = datetime.now(TZ)
    hafta_kunlari = {
        0: "Dushanba", 1: "Seshanba", 2: "Chorshanba",
        3: "Payshanba", 4: "Juma", 5: "Shanba", 6: "Yakshanba"
    }
    kuni = hafta_kunlari.get(now.weekday(), "")
    sana_str = now.strftime("%d-%m-%Y")
    vaqt_str = now.strftime("%H:%M")

    # 1. Ob-havo va Valyuta
    weather_text = await get_tashkent_weather()
    currency_text = await get_top_currencies()

    # 2. Vazifalar va Deadlinelar bazadan tekshirish
    pending_tasks = []
    deadlines = []
    try:
        db = await get_db()
        # Vazifalar
        async with db.execute(
            "SELECT id, task, status FROM tasks WHERE status != 'DONE' ORDER BY id ASC LIMIT 5"
        ) as cursor:
            pending_tasks = await cursor.fetchall()

        # Deadlinelar
        async with db.execute(
            "SELECT id, subject, title, deadline_date FROM study_deadlines WHERE is_done = 0 ORDER BY deadline_date ASC LIMIT 5"
        ) as cursor:
            deadlines = await cursor.fetchall()
        await db.close()
    except Exception as e:
        logger.error(f"Briefing DB query error: {e}")

    # Vazifalar qismi: agar bo'lmasa qat'iy "• Hozircha yo'q"
    task_lines = []
    if pending_tasks:
        for t in pending_tasks:
            status_icon = "⏳" if t["status"] == "IN_PROGRESS" else "📌"
            task_lines.append(f"• {status_icon} `#{t['id']}` {t['task']}")
    else:
        task_lines.append("• Hozircha yo'q")

    # Deadline qismi: agar bo'lmasa qat'iy "• Hozircha yo'q"
    deadline_lines = []
    if deadlines:
        for d in deadlines:
            try:
                d_date = datetime.strptime(d["deadline_date"], "%Y-%m-%d").date()
                diff_days = (d_date - now.date()).days
                diff_str = "Bugun!" if diff_days == 0 else f"{diff_days} kun qoldi" if diff_days > 0 else "Muddati o'tgan!"
            except Exception:
                diff_str = d["deadline_date"]
            deadline_lines.append(f"• 📚 **{d['subject']}:** {d['title']} (`{diff_str}`)")
    else:
        deadline_lines.append("• Hozircha yo'q")

    briefing = (
        f"🌅 **XAYRLI TONG, {USER_NAME.upper()}!**\n"
        f"📅 **Bugun:** {kuni}, `{sana_str}` | `{vaqt_str}`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🌤 **OB-HAVO (Toshkent):**\n"
        f"{weather_text}\n\n"
        f"💱 **VALYUTA KURSLARI (MB):**\n"
        f"{currency_text}\n\n"
        f"🎯 **BUGUNGI VAZIFALAR (TASKS):**\n"
        f"{chr(10).join(task_lines)}\n\n"
        f"📚 **O'QISH VA TOPSHIRIQLAR (DEADLINES):**\n"
        f"{chr(10).join(deadline_lines)}\n\n"
        f"🍅 **KUN TARTIBI:**\n"
        f"• Fokus bilan ishlash uchun: `/pomodoro 60/10`\n"
        f"• Yangi vazifa qo'shish: `/todo <matn>`\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"✨ _Kuningiz unumli, xotirjam va barakali o'tsin!_"
    )
    return briefing


async def morning_briefing_scheduler(client):
    """Har kuni soat 08:00 da avtomatik ravishda Notification Bot orqali jo'natuvchi fon jarayoni."""
    logger.info("Morning Briefing scheduler ishga tushirildi (08:00 Tashkent).")
    last_sent_date = None

    while True:
        try:
            now = datetime.now(TZ)
            current_date = now.strftime("%Y-%m-%d")

            if now.hour == BRIEFING_HOUR and now.minute == BRIEFING_MINUTE and last_sent_date != current_date:
                briefing_text = await generate_morning_briefing_text()
                await notification_service.send(briefing_text, priority=Priority.HIGH)
                last_sent_date = current_date
                logger.info(f"Morning briefing yuborildi: {current_date}")

        except Exception as e:
            logger.error(f"Morning briefing scheduler xatosi: {e}")

        await asyncio.sleep(30)


def register_morning_briefing_handlers(client):
    """Morning briefing listener va fon jarayonini ro'yxatdan o'tkazadi."""
    asyncio.create_task(morning_briefing_scheduler(client))

    @client.on(events.NewMessage(pattern=r'^/(?:morning|briefing|tong)$'))
    async def manual_briefing_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        status_msg = await (event.edit("🌅 Ertalabki dayjest tayyorlanmoqda...") if event.out else event.reply("🌅 Ertalabki dayjest tayyorlanmoqda..."))
        text = await generate_morning_briefing_text()
        await status_msg.edit(text)
