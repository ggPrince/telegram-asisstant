import logging
import aiohttp
from telethon import events
import config

logger = logging.getLogger("CurrencyHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

CBU_API = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/"

# Asosiy valyutalar
TOP_CURRENCIES = ["USD", "EUR", "RUB", "GBP", "KRW", "TRY", "CNY", "JPY"]

CURRENCY_FLAGS = {
    "USD": "🇺🇸", "EUR": "🇪🇺", "RUB": "🇷🇺", "GBP": "🇬🇧",
    "KRW": "🇰🇷", "TRY": "🇹🇷", "CNY": "🇨🇳", "JPY": "🇯🇵",
    "CHF": "🇨🇭", "CAD": "🇨🇦", "AED": "🇦🇪", "KZT": "🇰🇿",
}


def register_currency_handlers(client):
    @client.on(events.NewMessage(pattern=r'^/kurs(?:\s+(\w+))?$'))
    async def currency_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        target = event.pattern_match.group(1)
        target = target.upper().strip() if target else None

        status_msg = await (event.edit("💱 Kurslar yuklanmoqda...") if event.out else event.reply("💱 Kurslar yuklanmoqda..."))

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(CBU_API) as resp:
                    if resp.status != 200:
                        await status_msg.edit("⚠️ Markaziy Bank API javob bermadi.")
                        return
                    data = await resp.json()

            if not data:
                await status_msg.edit("⚠️ Valyuta ma'lumotlari topilmadi.")
                return

            # Valyutalar dict
            currencies = {}
            for item in data:
                code = item.get("Ccy", "")
                currencies[code] = {
                    "code": code,
                    "name_uz": item.get("CcyNm_UZ", code),
                    "rate": item.get("Rate", "0"),
                    "diff": item.get("Diff", "0"),
                    "date": item.get("Date", ""),
                }

            # Bitta valyuta so'ralganda
            if target:
                if target not in currencies:
                    await status_msg.edit(f"❌ `{target}` valyutasi topilmadi.\n\nMavjud valyutalar: {', '.join(sorted(currencies.keys()))}")
                    return

                c = currencies[target]
                flag = CURRENCY_FLAGS.get(target, "💵")
                diff = float(c["diff"])
                arrow = "📈" if diff > 0 else ("📉" if diff < 0 else "➡️")
                diff_str = f"+{diff}" if diff > 0 else str(diff)

                text = (
                    f"{flag} **{c['code']} — {c['name_uz']}**\n"
                    f"━━━━━━━━━━━━━━\n"
                    f"💰 **Kurs:** `{c['rate']}` so'm\n"
                    f"{arrow} **O'zgarish:** `{diff_str}` so'm\n"
                    f"📅 **Sana:** {c['date']}"
                )
                await status_msg.edit(text)
                return

            # Asosiy valyutalar ro'yxati
            text = "💱 **O'ZBEKISTON MARKAZIY BANKI KURSLARI**\n━━━━━━━━━━━━━━\n\n"
            for code in TOP_CURRENCIES:
                if code not in currencies:
                    continue
                c = currencies[code]
                flag = CURRENCY_FLAGS.get(code, "💵")
                diff = float(c["diff"])
                arrow = "↑" if diff > 0 else ("↓" if diff < 0 else "=")
                diff_str = f"+{diff}" if diff > 0 else str(diff)

                text += f"{flag} **{code}:** `{c['rate']}` so'm ({arrow} {diff_str})\n"

            text += f"\n📅 **Sana:** {currencies.get('USD', {}).get('date', '')}"
            text += "\n\nBatafsil: `/kurs USD`, `/kurs EUR` ..."
            await status_msg.edit(text)

        except Exception as e:
            logger.error(f"Valyuta kursi xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
