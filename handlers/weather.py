import logging
import aiohttp
from telethon import events
import config

logger = logging.getLogger("WeatherHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

WTTR_URL = "https://wttr.in/{city}?format=j1"
DEFAULT_CITY = "Tashkent"

WEATHER_ICONS = {
    "Sunny": "☀️", "Clear": "🌙", "Partly cloudy": "⛅",
    "Cloudy": "☁️", "Overcast": "☁️", "Mist": "🌫",
    "Fog": "🌫", "Light rain": "🌦", "Rain": "🌧",
    "Heavy rain": "🌧", "Thunderstorm": "⛈", "Snow": "🌨",
    "Light snow": "🌨", "Patchy rain possible": "🌦",
    "Moderate rain": "🌧", "Light drizzle": "🌦",
}


def get_icon(desc):
    for key, icon in WEATHER_ICONS.items():
        if key.lower() in desc.lower():
            return icon
    return "🌤"


def register_weather_handlers(client):
    @client.on(events.NewMessage(pattern=r'^/weather(?:\s+(.+))?$'))
    async def weather_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        city_arg = event.pattern_match.group(1)
        city = city_arg.strip() if city_arg else DEFAULT_CITY

        status_msg = await (event.edit(f"🌤 Ob-havo yuklanmoqda ({city})...") if event.out else event.reply(f"🌤 Ob-havo yuklanmoqda ({city})..."))

        try:
            url = WTTR_URL.format(city=city)
            headers = {"User-Agent": "curl/7.68.0"}
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        await status_msg.edit(f"⚠️ `{city}` uchun ob-havo ma'lumoti topilmadi.")
                        return
                    data = await resp.json(content_type=None)

            # Hozirgi ob-havo
            current = data.get("current_condition", [{}])[0]
            temp = current.get("temp_C", "?")
            feels = current.get("FeelsLikeC", "?")
            humidity = current.get("humidity", "?")
            wind = current.get("windspeedKmph", "?")
            desc_list = current.get("weatherDesc", [{}])
            desc = desc_list[0].get("value", "Noma'lum") if desc_list else "Noma'lum"
            icon = get_icon(desc)

            # Shahar nomi
            area = data.get("nearest_area", [{}])[0]
            area_name = area.get("areaName", [{}])[0].get("value", city) if area.get("areaName") else city
            country = area.get("country", [{}])[0].get("value", "") if area.get("country") else ""

            text = (
                f"{icon} **OB-HAVO: {area_name.upper()}, {country}**\n"
                f"━━━━━━━━━━━━━━\n\n"
                f"🌡 **Harorat:** `{temp}°C` (his etish: {feels}°C)\n"
                f"💨 **Shamol:** `{wind} km/s`\n"
                f"💧 **Namlik:** `{humidity}%`\n"
                f"🌤 **Holat:** {desc}\n\n"
                f"━━━━━━━━━━━━━━\n"
                f"📅 **3 KUNLIK PROGNOZ:**\n\n"
            )

            # 3 kunlik prognoz
            weather_list = data.get("weather", [])
            for day in weather_list[:3]:
                date = day.get("date", "")
                max_t = day.get("maxtempC", "?")
                min_t = day.get("mintempC", "?")
                hourly = day.get("hourly", [{}])
                mid_hour = hourly[4] if len(hourly) > 4 else hourly[0] if hourly else {}
                day_desc_list = mid_hour.get("weatherDesc", [{}])
                day_desc = day_desc_list[0].get("value", "") if day_desc_list else ""
                day_icon = get_icon(day_desc)

                text += f"{day_icon} **{date}:** {min_t}° — {max_t}°C | {day_desc}\n"

        except Exception as e:
            logger.error(f"Ob-havo xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Ob-havo ma'lumotini olishda xatolik: {str(e)}")
            return

        await status_msg.edit(text)
