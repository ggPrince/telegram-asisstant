import re
import json
import logging
import requests
from bs4 import BeautifulSoup
from telethon import events
import config

logger = logging.getLogger("TelegraphTool")

TELEGRAPH_TOKEN = None

def get_or_create_token():
    global TELEGRAPH_TOKEN
    if TELEGRAPH_TOKEN:
        return TELEGRAPH_TOKEN
    try:
        r = requests.get(
            "https://api.telegra.ph/createAccount",
            params={"short_name": "Assistant", "author_name": "Personal Assistant"},
            timeout=10
        )
        data = r.json()
        if data.get("ok"):
            TELEGRAPH_TOKEN = data["result"]["access_token"]
            return TELEGRAPH_TOKEN
    except Exception as e:
        logger.error(f"Telegraph token olishda xatolik: {e}")
    return None

def extract_article_content(url: str):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    resp = requests.get(url, headers=headers, timeout=15)
    resp.encoding = resp.apparent_encoding or "utf-8"
    
    soup = BeautifulSoup(resp.text, "html.parser")
    
    # Keraksiz teglar (reklama, skriptlar, navigatsiya)
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form", "button", "iframe"]):
        tag.decompose()

    # Sarlavha
    title = ""
    if soup.find("h1"):
        title = soup.find("h1").get_text().strip()
    elif soup.title:
        title = soup.title.get_text().strip()
    if not title:
        title = "Internet Maqolasi"
    title = title[:120]

    # Asosiy matn paragraflari
    paragraphs = []
    # Ko'pincha maqolalar article, main yoki .content ichida bo'ladi
    content_root = soup.find("article") or soup.find("main") or soup.body or soup

    for p in content_root.find_all(["p", "h2", "h3", "li"]):
        text = p.get_text().strip()
        if len(text) > 30: # Juda qisqa yoki menyu matnlarini chetlab o'tish
            paragraphs.append(text)

    if not paragraphs:
        # Butun matndan ajratish
        raw_lines = [line.strip() for line in soup.get_text().splitlines() if len(line.strip()) > 40]
        paragraphs = raw_lines[:25]

    return title, paragraphs[:40] # Maksimal 40 ta paragraf

def create_telegraph_page(title: str, paragraphs: list, original_url: str):
    token = get_or_create_token()
    if not token:
        raise Exception("Telegraph hisobi yaratilmadi.")

    nodes = [
        {"tag": "p", "children": [f"Manba: {original_url}"]},
        {"tag": "hr"}
    ]

    for p in paragraphs:
        nodes.append({"tag": "p", "children": [p]})

    nodes_json = json.dumps(nodes, ensure_ascii=False)

    resp = requests.post(
        "https://api.telegra.ph/createPage",
        data={
            "access_token": token,
            "title": title,
            "author_name": "Personal Assistant",
            "content": nodes_json,
            "return_content": "false"
        },
        timeout=15
    )
    res_data = resp.json()
    if res_data.get("ok"):
        return res_data["result"]["url"]
    else:
        raise Exception(res_data.get("error", "Noma'lum xatolik"))

def register_telegraph_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def telegraph_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/telegraph"):
            return

        url = text[10:].strip()
        if not url and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                urls = re.findall(r'https?://[^\s<>"]+|www\.[^\s<>"]+', reply_msg.raw_text)
                if urls:
                    url = urls[0]

        if not url:
            await event.reply(
                "📰 **TELEGRAPH INSTANT VIEW MAQOLA YASOVCHI:**\n\n"
                "Ishlatish:\n"
                "• `/telegraph <havola>`\n"
                "• Yoki havolali xabarga **Reply** qilib `/telegraph` yuboring.\n\n"
                "Bot maqolani barcha reklamalardan tozalab, Telegram ichida ochiluvchi chiroyli Telegra.ph sahifasiga aylantirib beradi."
            )
            return

        if not url.startswith("http"):
            url = f"https://{url}"

        status_msg = await event.reply("⏳ Maqola tozalanmoqda va Telegra.ph ga joylanmoqda...")

        try:
            # Asinxron emas, alohida threadda bajarish
            import asyncio
            loop = asyncio.get_event_loop()
            title, paragraphs = await loop.run_in_executor(None, extract_article_content, url)

            if not paragraphs:
                await status_msg.edit("⚠️ Ushbu sahifadan maqola matnini ajratib bo'lmadi.")
                return

            page_url = await loop.run_in_executor(None, create_telegraph_page, title, paragraphs, url)

            result_text = (
                f"📰 **INSTANT VIEW MAQOLA TAYYOR!**\n\n"
                f"📌 **Sarlavha:** {title}\n"
                f"⚡ **Telegram Ko'rinishi:** {page_url}\n"
                f"🔗 **Asl manba:** {url}"
            )
            await status_msg.edit(result_text)

        except Exception as e:
            logger.error(f"Telegraph xatolik: {e}")
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {e}")
