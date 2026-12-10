from telethon import events
import config
from database.connection import get_db


def register_alerts_handlers(client):
    # 1. Kiruvchi barcha xabarlarni tekshirish (Monitoring)
    @client.on(events.NewMessage(incoming=True))
    async def incoming_alert_checker(event):
        # Shaxsiy xabarlarni o'zimizga qayta ogohlantirmaslik
        if event.is_private and event.chat_id == config.OWNER_ID:
            return

        text = event.raw_text.strip().lower()
        chat = await event.get_chat()
        chat_title = getattr(chat, "title", None) or getattr(chat, "first_name", "Noma'lum chat")
        sender = await event.get_sender()
        sender_name = getattr(sender, "first_name", "Foydalanuvchi")

        db = await get_db()
        async with db.execute(
            "SELECT id, chat_id, keyword FROM watched_targets WHERE user_id = ?",
            (config.OWNER_ID,),
        ) as cursor:
            targets = await cursor.fetchall()
        await db.close()

        should_alert = False
        matched_reason = ""

        for target in targets:
            w_chat_id = target["chat_id"]
            w_keyword = target["keyword"]

            # Agar chat ID bo'yicha kuzatuvda bo'lsa
            if w_chat_id and event.chat_id == w_chat_id:
                should_alert = True
                matched_reason = f"Kuzatuvdagi chat: **{chat_title}**"
                break

            # Agar kalit so'z bo'yicha kuzatuvda bo'lsa
            if w_keyword and w_keyword.lower() in text:
                should_alert = True
                matched_reason = f"Kalit so'z topildi: `{w_keyword}`"
                break

        if should_alert:
            alert_msg = (
                "🚨 **MUHIM XABAR BILDIRISHNOMASI!**\n\n"
                f"📌 Sabab: {matched_reason}\n"
                f"👤 Kimdan: **{sender_name}**\n"
                f"💬 Chat: **{chat_title}**\n\n"
                f"📝 Xabar:\n\"\"\"{event.raw_text[:400]}\"\"\""
            )
            # Saved Messages chatiga xabar yuborish
            await client.send_message(config.OWNER_ID, alert_msg)

    # 2. Kuzatuv buyruqlarini boshqarish (Outgoing)
    @client.on(events.NewMessage(outgoing=True))
    async def alerts_router(event):
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # Chatni kuzatuvga olish: /watch
        if text == "/watch":
            chat = await event.get_chat()
            chat_title = getattr(chat, "title", None) or getattr(chat, "first_name", "Shaxsiy chat")

            db = await get_db()
            await db.execute(
                "INSERT INTO watched_targets (user_id, chat_id, chat_title) VALUES (?, ?, ?)",
                (event.sender_id, event.chat_id, chat_title),
            )
            await db.commit()
            await db.close()

            await event.reply(f"🔔 **{chat_title}** muvaffaqiyatli kuzatuvga olindi!\nYangi xabarlar sizga yetkaziladi.")

        # Kalit so'zni kuzatuvga olish: /watch_word <so'z>
        elif text.startswith("/watch_word "):
            word = text[12:].strip()
            if not word:
                await event.reply("⚠️ Kalit so'zni kiriting.\nMasalan: `/watch_word imtihon`")
                return

            db = await get_db()
            await db.execute(
                "INSERT INTO watched_targets (user_id, keyword) VALUES (?, ?)",
                (event.sender_id, word),
            )
            await db.commit()
            await db.close()

            await event.reply(f"🔔 `{word}` kalit so'zi barcha chatlarda kuzatuvga olindi!")

        # Kuzatuvdagilar ro'yxati: /watched
        elif text == "/watched":
            db = await get_db()
            async with db.execute(
                "SELECT id, chat_title, keyword FROM watched_targets WHERE user_id = ?",
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply("📭 Hozircha kuzatuvga olingan chat yoki kalit so'zlar yo'q.")
                return

            resp = "🔔 **Faol kuzatuvlar ro'yxati:**\n\n"
            for row in rows:
                if row["chat_title"]:
                    resp += f"• `#{row['id']}` Chat: **{row['chat_title']}**\n"
                elif row["keyword"]:
                    resp += f"• `#{row['id']}` So'z: `{row['keyword']}`\n"

            resp += "\nO'chirish uchun: `/unwatch ID`"
            await event.reply(resp)

        # Kuzatuvdan chiqarish: /unwatch <ID>
        elif text.startswith("/unwatch "):
            arg = text[9:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ ID raqamini to'g'ri kiriting.\nMasalan: `/unwatch 1`")
                return

            target_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "DELETE FROM watched_targets WHERE id = ? AND user_id = ?",
                (target_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                await event.reply(f"🗑 `#{target_id}` raqamli kuzatuv o'chirildi.")
            else:
                await event.reply(f"❌ `#{target_id}` raqamli kuzatuv topilmadi.")