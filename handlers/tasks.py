from telethon import events
import config
from database.connection import get_db

STATUS_ICONS = {
    "TODO": "⏳",
    "IN_PROGRESS": "🔄",
    "DONE": "✅"
}


def register_tasks_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def tasks_router(event):
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # 1. Yangi vazifa qo'shish: /todo <matn>
        if text.startswith("/todo ") or text.startswith("/task add "):
            task_text = text[10:].strip() if text.startswith("/task add ") else text[6:].strip()
            if not task_text:
                await event.reply("⚠️ Vazifa matnini yozing.\nMasalan: `/todo Python o'rganish`")
                return

            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO tasks (user_id, task, status) VALUES (?, ?, 'TODO')",
                (event.sender_id, task_text),
            )
            await db.commit()
            task_id = cursor.lastrowid
            await db.close()

            await event.reply(
                f"⏳ **Yangi vazifa saqlandi (ID: `#{task_id}`)**\n"
                f"📝 {task_text}\n"
                f"Holati: `TODO`"
            )

        # 2. Barcha vazifalar ro'yxati: /tasks
        elif text == "/tasks":
            db = await get_db()
            async with db.execute(
                "SELECT id, task, status FROM tasks WHERE user_id = ? ORDER BY id DESC LIMIT 20",
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply("📭 Hozircha hech qanday vazifa yo'q.")
                return

            response = "🎯 **Vazifalar ro'yxati:**\n\n"
            for row in rows:
                icon = STATUS_ICONS.get(row["status"], "⏳")
                response += f"{icon} `#{row['id']}` [{row['status']}] {row['task']}\n"

            response += (
                "\nBoshlash: `/doing ID`\n"
                "Tugatish: `/done ID`\n"
                "O'chirish: `/delete_task ID`"
            )
            await event.reply(response)

        # 3. Jarayonga o'tkazish: /doing <ID>
        elif text.startswith("/doing "):
            arg = text[7:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Vazifa raqamini (ID) to'g'ri ko'rsating.\nMasalan: `/doing 1`")
                return

            task_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "UPDATE tasks SET status = 'IN_PROGRESS' WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            )
            await db.commit()
            updated = cursor.rowcount
            await db.close()

            if updated > 0:
                await event.reply(f"🔄 Vazifa `#{task_id}` holati **IN_PROGRESS** ga o'zgartirildi.")
            else:
                await event.reply(f"❌ `#{task_id}` raqamli vazifa topilmadi.")

        # 4. Tugallangan deb belgilash: /done <ID>
        elif text.startswith("/done "):
            arg = text[6:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Vazifa raqamini (ID) to'g'ri ko'rsating.\nMasalan: `/done 1`")
                return

            task_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "UPDATE tasks SET status = 'DONE' WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            )
            await db.commit()
            updated = cursor.rowcount
            await db.close()

            if updated > 0:
                await event.reply(f"✅ Vazifa `#{task_id}` bajarildi (**DONE**)!")
            else:
                await event.reply(f"❌ `#{task_id}` raqamli vazifa topilmadi.")

        # 5. Vazifani o'chirish: /delete_task <ID>
        elif text.startswith("/delete_task ") or text.startswith("/deltask "):
            arg = text[9:].strip() if text.startswith("/deltask ") else text[13:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Vazifa raqamini (ID) to'g'ri ko'rsating.\nMasalan: `/delete_task 1`")
                return

            task_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                await event.reply(f"🗑 Vazifa `#{task_id}` butunlay o'chirildi.")
            else:
                await event.reply(f"❌ `#{task_id}` raqamli vazifa topilmadi.")