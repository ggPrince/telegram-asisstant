from telethon import events
import config
from database.connection import get_db
from services.prince_bridge import get_prince_bridge


def register_notes_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def notes_router(event):
        # Faqat akkaunt egasining buyruqlarini qabul qilish
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # 1. Eslatma qo'shish: /note <matn>
        if text.startswith("/note "):
            content = text[6:].strip()
            if not content:
                await event.reply("⚠️ Eslatma matnini yozing.\nMasalan: `/note Ertaga soat 9:00 da dars`")
                return

            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO notes (user_id, content) VALUES (?, ?)",
                (event.sender_id, content),
            )
            await db.commit()
            note_id = cursor.lastrowid
            await db.close()

            synced = await get_prince_bridge().create_note(content)
            sync_note = "\n🔗 *PRINCE Dashboard bilan sinxronlandi*" if synced else ""
            await event.reply(f"✅ Eslatma saqlandi (ID: `#{note_id}`)\n📝 {content}{sync_note}")

        # 2. Barcha eslatmalarni ko'rish: /notes
        elif text == "/notes":
            db = await get_db()
            async with db.execute(
                "SELECT id, content, created_at FROM notes WHERE user_id = ? ORDER BY id DESC LIMIT 15",
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            core_notes = await get_prince_bridge().list_notes() or []
            dash_notes = [n for n in core_notes if "telegram" not in (n.get("tags") or [])]
            if not rows and not dash_notes:
                await event.reply("📭 Hozircha hech qanday eslatma yo'q.")
                return

            response = "📋 **Sizning eslatmalaringiz:**\n\n"
            for row in rows:
                response += f"• `#{row['id']}`: {row['content']}\n"
            if dash_notes:
                response += "\n🌐 **Dashboard qaydlari:**\n"
                for dn in dash_notes[:8]:
                    response += f"• {dn.get('title', '')}: {dn.get('content', '')[:120]}\n"
            response += "\nO'chirish uchun: `/delnote ID`"
            await event.reply(response)

        # 3. Eslatmalardan qidirish: /search_note <so'z>
        elif text.startswith("/search_note "):
            query = text[13:].strip()
            if not query:
                await event.reply("⚠️ Qidiruv so'zini kiriting.\nMasalan: `/search_note kitob`")
                return

            db = await get_db()
            async with db.execute(
                "SELECT id, content FROM notes WHERE user_id = ? AND content LIKE ? ORDER BY id DESC",
                (event.sender_id, f"%{query}%"),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply(f"🔍 `{query}` bo'yicha eslatma topilmadi.")
                return

            response = f"🔍 **Qidiruv natijalari (`{query}`):**\n\n"
            for row in rows:
                response += f"• `#{row['id']}`: {row['content']}\n"
            await event.reply(response)

        # 4. Eslatmani o'chirish: /delnote <ID>
        elif text.startswith("/delnote "):
            arg = text[9:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Eslatma raqamini (ID) to'g'ri ko'rsating.\nMasalan: `/delnote 1`")
                return

            note_id = int(arg)
            db = await get_db()
            async with db.execute(
                "SELECT content FROM notes WHERE id = ? AND user_id = ?",
                (note_id, event.sender_id),
            ) as c_sel:
                nrow = await c_sel.fetchone()
            cursor = await db.execute(
                "DELETE FROM notes WHERE id = ? AND user_id = ?",
                (note_id, event.sender_id),
            )
            await db.commit()
            deleted_count = cursor.rowcount
            await db.close()

            if deleted_count > 0:
                synced_del = False
                if nrow and get_prince_bridge().is_ready:
                    try:
                        core_notes = await get_prince_bridge().list_notes() or []
                        for cn in core_notes:
                            if cn.get("content") == nrow["content"]:
                                res = await get_prince_bridge().delete_note(cn["id"])
                                synced_del = res is not None
                                break
                    except Exception:
                        pass
                note_sync = "\n🔗 *PRINCE Dashboard'dan ham o'chirildi*" if synced_del else ""
                await event.reply(f"🗑 Eslatma `#{note_id}` o'chirildi.{note_sync}")
            else:
                await event.reply(f"❌ `#{note_id}` raqamli eslatma topilmadi.")