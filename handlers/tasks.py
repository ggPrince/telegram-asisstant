from telethon import events
import config
from database.connection import get_db
from services.prince_bridge import get_prince_bridge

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

        # 1. Yangi vazifa qo'shish: /todo <matn>, /task add <matn>, /task <matn>
        if text.startswith("/todo ") or text.startswith("/task add ") or text.startswith("/task "):
            if text.startswith("/task add "):
                task_text = text[10:].strip()
            elif text.startswith("/task "):
                task_text = text[6:].strip()
            else:
                task_text = text[6:].strip()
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

            synced = await get_prince_bridge().create_task(task_text)
            sync_note = "\n🔗 *PRINCE Dashboard bilan sinxronlandi*" if synced else ""
            await event.reply(
                f"⏳ **Yangi vazifa saqlandi (ID: `#{task_id}`)**\n"
                f"📝 {task_text}\n"
                f"Holati: `TODO`{sync_note}"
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

            dash_tasks = await get_prince_bridge().list_tasks(status="todo") or []
            dash_only = [t for t in dash_tasks if t.get("source") == "dashboard"]
            if not rows and not dash_only:
                await event.reply("📭 Hozircha hech qanday vazifa yo'q.")
                return

            response = "🎯 **Vazifalar ro'yxati:**\n\n"
            for row in rows:
                icon = STATUS_ICONS.get(row["status"], "⏳")
                response += f"{icon} `#{row['id']}` [{row['status']}] {row['task']}\n"
            if dash_only:
                response += "\n🌐 **Dashboard vazifalari:**\n"
                for dt in dash_only[:10]:
                    response += f"• [{dt.get('priority', 'medium').upper()}] {dt.get('title', '')}\n"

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
            async with db.execute(
                "SELECT task FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            ) as c_sel:
                trow = await c_sel.fetchone()
            cursor = await db.execute(
                "UPDATE tasks SET status = 'IN_PROGRESS' WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            )
            await db.commit()
            updated = cursor.rowcount
            await db.close()

            if updated > 0:
                if trow and get_prince_bridge().is_ready:
                    try:
                        core_tasks = await get_prince_bridge().list_tasks() or []
                        for ct in core_tasks:
                            if ct.get("title") == trow["task"] and ct.get("status") != "in_progress":
                                await get_prince_bridge().update_task(ct["id"], status="in_progress")
                                break
                    except Exception:
                        pass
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
                try:
                    db2 = await get_db()
                    async with db2.execute("SELECT task FROM tasks WHERE id = ?", (task_id,)) as c2:
                        trow = await c2.fetchone()
                    await db2.close()
                    if trow and get_prince_bridge().is_ready:
                        core_tasks = await get_prince_bridge().list_tasks() or []
                        for ct in core_tasks:
                            if ct.get("title") == trow["task"] and ct.get("status") != "done":
                                await get_prince_bridge().update_task(ct["id"], status="done")
                                break
                except Exception:
                    pass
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
            async with db.execute(
                "SELECT task FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            ) as c_del:
                trow = await c_del.fetchone()
            cursor = await db.execute(
                "DELETE FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                synced_del = False
                if trow and get_prince_bridge().is_ready:
                    try:
                        core_tasks = await get_prince_bridge().list_tasks() or []
                        for ct in core_tasks:
                            if ct.get("title") == trow["task"]:
                                res = await get_prince_bridge().delete_task(ct["id"])
                                synced_del = res is not None
                                break
                    except Exception:
                        pass
                note_sync = "\n🔗 *PRINCE Dashboard'dan ham o'chirildi*" if synced_del else ""
                await event.reply(f"🗑 Vazifa `#{task_id}` butunlay o'chirildi.{note_sync}")
            else:
                await event.reply(f"❌ `#{task_id}` raqamli vazifa topilmadi.")