import re
from telethon import events
import config
from database.connection import get_db

URL_REGEX = r"(https?://[^\s]+)"


def register_links_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def links_router(event):
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # 1. Havolani saqlash: /savelink <havola> [kategoriya] [izoh] yoki Reply orqali
        if text.startswith("/savelink"):
            parts = text.split(maxsplit=2)
            url = ""
            tag = "umumiy"
            desc = ""

            # Agar xabarga Reply qilingan bo'lsa
            if event.is_reply:
                reply_msg = await event.get_reply_message()
                match = re.search(URL_REGEX, reply_msg.raw_text if reply_msg else "")
                if match:
                    url = match.group(1)
                    if len(parts) >= 2:
                        tag = parts[1].lower()
                    if len(parts) >= 3:
                        desc = parts[2]
            else:
                if len(parts) >= 2 and (parts[1].startswith("http://") or parts[1].startswith("https://")):
                    url = parts[1]
                    if len(parts) >= 3:
                        rest = parts[2].split(maxsplit=1)
                        tag = rest[0].lower()
                        desc = rest[1] if len(rest) > 1 else ""

            if not url:
                await event.reply(
                    "⚠️ **Noto'g'ri format!**\n"
                    "• Ishlatish: `/savelink https://sayt.com python Foydali qo'llanma`\n"
                    "• Yoki havolali xabarga `Reply` qilib `/savelink dars` deb yuboring."
                )
                return

            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO saved_links (user_id, url, tag, description) VALUES (?, ?, ?, ?)",
                (event.sender_id, url, tag, desc),
            )
            await db.commit()
            link_id = cursor.lastrowid
            await db.close()

            resp = (
                f"🔖 **Havola saqlandi (ID: `#{link_id}`)**\n"
                f"🏷 Kategoriya: `#{tag}`\n"
                f"🔗 URL: {url}"
            )
            if desc:
                resp += f"\n📝 Izoh: {desc}"

            await event.reply(resp)

        # 2. Havolalar ro'yxati: /links yoki /links <kategoriya>
        elif text.startswith("/links"):
            parts = text.split(maxsplit=1)
            target_tag = parts[1].lower() if len(parts) > 1 else None

            db = await get_db()
            if target_tag:
                query = "SELECT id, url, tag, description FROM saved_links WHERE user_id = ? AND tag = ? ORDER BY id DESC LIMIT 15"
                params = (event.sender_id, target_tag)
            else:
                query = "SELECT id, url, tag, description FROM saved_links WHERE user_id = ? ORDER BY id DESC LIMIT 15"
                params = (event.sender_id,)

            async with db.execute(query, params) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                msg = f"📭 `#{target_tag}` toifasida havolalar topilmadi." if target_tag else "📭 Hozircha saqlangan havolalar yo'q."
                await event.reply(msg)
                return

            title_header = f"🔖 **Saqlangan havolalar (`#{target_tag}`):**\n\n" if target_tag else "🔖 **Barcha saqlangan havolalar:**\n\n"
            resp = title_header
            for row in rows:
                desc_str = f" — _{row['description']}_" if row["description"] else ""
                resp += f"• `#{row['id']}` [#{row['tag']}] {row['url']}{desc_str}\n"

            resp += "\nO'chirish uchun: `/dellink ID`"
            await event.reply(resp)

        # 3. Havolani o'chirish: /dellink <ID>
        elif text.startswith("/dellink "):
            arg = text[9:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Havola ID raqamini to'g'ri kiriting.\nMasalan: `/dellink 1`")
                return

            link_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "DELETE FROM saved_links WHERE id = ? AND user_id = ?",
                (link_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                await event.reply(f"🗑 `#{link_id}` raqamli havola o'chirildi.")
            else:
                await event.reply(f"❌ `#{link_id}` raqamli havola topilmadi.")