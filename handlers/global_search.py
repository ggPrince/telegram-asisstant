import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from telethon import events
from telethon.tl.types import User, Channel, Chat
import config

logger = logging.getLogger("GlobalSearchHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))


def register_global_search_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/find(?:\s+(.+))?$'))
    async def find_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        query = event.pattern_match.group(1)
        if not query or not query.strip():
            await event.edit(
                "🔍 **Telegram bo'ylab Global Qidiruv:**\n\n"
                "• Foydalanish: `/find <qidiruv so'zi>`\n"
                "• Misol: `/find hisobot` yoki `/find imtihon`\n"
                "Barcha chatlar, guruhlar va kanallardagi oxirgi mos xabarlarni topadi."
            )
            return

        query = query.strip()
        status_msg = await event.edit(f"🔍 *Barcha chatlar bo'ylab qidirilmoqda:* `{query}`...")

        try:
            results = []
            async for msg in client.iter_messages(None, search=query, limit=10):
                if not msg.text:
                    continue

                chat = await msg.get_chat()
                chat_title = "Noma'lum"
                if isinstance(chat, User):
                    chat_title = f"{chat.first_name or ''} {chat.last_name or ''}".strip() or "Shaxsiy"
                elif isinstance(chat, (Channel, Chat)):
                    chat_title = chat.title or "Guruh/Kanal"

                dt = msg.date.astimezone(TZ).strftime("%d.%m %H:%M")
                snippet = msg.text.replace("\n", " ").strip()
                if len(snippet) > 60:
                    snippet = snippet[:57] + "..."

                # Havola
                link = ""
                if getattr(chat, 'username', None):
                    link = f"https://t.me/{chat.username}/{msg.id}"

                results.append({
                    "title": chat_title,
                    "date": dt,
                    "snippet": snippet,
                    "link": link
                })

            if not results:
                await status_msg.edit(f"📭 `{query}` bo'yicha hech qanday xabar topilmadi.")
                return

            resp = f"🔍 **QIDIRUV NATIJALARI:** `{query}`\n━━━━━━━━━━━━━━━━━━━━\n\n"
            for i, r in enumerate(results, 1):
                link_part = f" [🔗 Xabarga o'tish]({r['link']})" if r["link"] else ""
                resp += f"**{i}.** 💬 **{r['title']}** (`{r['date']}`){link_part}\n"
                resp += f"   _{r['snippet']}_\n\n"

            await status_msg.edit(resp, link_preview=False)

        except Exception as e:
            logger.error(f"/find xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Qidiruvda xatolik yuz berdi: {str(e)}")
