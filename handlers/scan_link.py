import re
import socket
import logging
import requests
from urllib.parse import urlparse
from telethon import events
import config

logger = logging.getLogger("ScanLink")

SUSPICIOUS_KEYWORDS = [
    "login", "verify", "secure", "update", "free-telegram", "telegram-gift",
    "premium-free", "airdrop", "claim", "wallet", "crypto", "bonus", "gift", "nitro"
]

SUSPICIOUS_TLDS = [".top", ".xyz", ".click", ".buzz", ".work", ".fit", ".gq", ".tk", ".ml", ".cf"]

def analyze_url(target_url: str) -> dict:
    if not target_url.startswith("http://") and not target_url.startswith("https://"):
        target_url = "https://" + target_url

    parsed = urlparse(target_url)
    domain = parsed.netloc.split(":")[0]

    # IP aniqlash
    ip_address = "Aniqlanmadi"
    try:
        ip_address = socket.gethostbyname(domain)
    except Exception:
        pass

    # Redirect zanjirini tekshirish
    hops = []
    final_url = target_url
    status_code = 0
    server_header = "Noma'lum"

    try:
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        })
        resp = session.get(target_url, allow_redirects=True, timeout=10, stream=True)
        status_code = resp.status_code
        final_url = resp.url
        server_header = resp.headers.get("Server", "Ko'rsatilmagan")

        if resp.history:
            for r in resp.history:
                hops.append(f"`{r.status_code}` ➡️ {r.url}")
        hops.append(f"`{resp.status_code}` ➡️ {resp.url}")
    except Exception as e:
        hops.append(f"Ulanishda xato: {e}")

    # Xavf baholash
    risks = []
    final_parsed = urlparse(final_url)
    final_domain = final_parsed.netloc.split(":")[0].lower()

    # 1. IP manzil orqali ochilishi
    if re.match(r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$', final_domain):
        risks.append("⚠️ Sayt domen o'rniga to'g'ridan-to'g'ri IP manzil orqali ishlamoqda")

    # 2. Shubhali TLD
    for tld in SUSPICIOUS_TLDS:
        if final_domain.endswith(tld):
            risks.append(f"⚠️ Shubhali domen zonasi ({tld})")
            break

    # 3. Phishing kalit so'zlar
    for kw in SUSPICIOUS_KEYWORDS:
        if kw in final_url.lower() and "telegram.org" not in final_domain and "t.me" not in final_domain:
            risks.append(f"⚠️ Fishing/Aldov kalit so'zi topildi: `{kw}`")
            break

    # 4. HTTPS protokoli
    is_ssl = final_url.startswith("https://")
    if not is_ssl:
        risks.append("⚠️ Sayt xavfsiz shifrlashdan (HTTPS/SSL) foydalanmaydi!")

    return {
        "original_url": target_url,
        "final_url": final_url,
        "domain": domain,
        "ip": ip_address,
        "hops": hops,
        "status_code": status_code,
        "server": server_header,
        "is_ssl": is_ssl,
        "risks": risks
    }

def register_scan_link_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def scan_link_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/scanlink"):
            return

        url = text[9:].strip()
        if not url and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                urls = re.findall(r'https?://[^\s<>"]+|www\.[^\s<>"]+', reply_msg.raw_text)
                if urls:
                    url = urls[0]

        if not url:
            await event.reply("🔍 **XAVFLI HAVOLALARNI TEKSHIRUVCHI (SCAN LINK):**\n\nIshlatish:\n• `/scanlink <havola>`\n• Yoki havolali xabarga **Reply** qilib `/scanlink` yuboring.")
            return

        status_msg = await event.reply("🔍 Havola tekshirilmoqda va yo'naltirishlar o'rganilmoqda...")

        try:
            import asyncio
            loop = asyncio.get_event_loop()
            res = await loop.run_in_executor(None, analyze_url, url)

            risk_icon = "🟢 XAVFSIZ" if not res["risks"] else "🔴 DIQQAT (SHUBHALI)"
            risks_text = "\n".join(f"• {r}" for r in res["risks"]) if res["risks"] else "• Hech qanday shubhali belgi aniqlanmadi."

            hops_formatted = "\n".join(res["hops"][:5])

            report = (
                f"🛡 **HAVOLA XAVFSIZLIK HISOBOTI:**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📌 **Holat:** {risk_icon}\n"
                f"🌐 **Domen:** `{res['domain']}`\n"
                f"📍 **Server IP:** `{res['ip']}`\n"
                f"🔒 **SSL (HTTPS):** {'✅ Bor' if res['is_ssl'] else '❌ Yo‘q'}\n"
                f"🖥 **Server dasturi:** `{res['server']}`\n"
                f"🎯 **Yakuniy manzil:** {res['final_url']}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔀 **Yo'naltirish zanjiri (Redirects):**\n{hops_formatted}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"⚠️ **Xavf belgilari:**\n{risks_text}"
            )

            await status_msg.edit(report)

        except Exception as e:
            logger.error(f"Scanlink xatolik: {e}")
            await status_msg.edit(f"⚠️ Havolani tekshirishda xatolik: {e}")
