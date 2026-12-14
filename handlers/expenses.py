from telethon import events
import config
from database.connection import get_db
from services.prince_bridge import get_prince_bridge


def format_money(amount: float) -> str:
    """Raqamlarni chiroyli formatda ko'rsatish (masalan: 25 000 so'm)."""
    return f"{amount:,.0f}".replace(",", " ") + " so'm"


def register_expenses_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def expenses_router(event):
        if event.sender_id != config.OWNER_ID and config.OWNER_ID != 0:
            return

        text = event.raw_text.strip()

        # 1. Xarajat qo'shish: /addexpense <summa> <kategoriya/izoh>
        if text.startswith("/addexpense") or text.startswith("/harajat") or text.startswith("/expense") or text.startswith("/exp "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await event.reply(
                    "⚠️ Noto'g'ri format!\n"
                    "Masalan: `/addexpense 25000 tushlik`\n"
                    "yoki: `/addexpense 12000 yo'lkira`"
                )
                return

            raw_amount = parts[1].replace(",", "").replace(" ", "")
            try:
                amount = float(raw_amount)
                if amount <= 0:
                    raise ValueError
            except ValueError:
                await event.reply("⚠️ Xarajat summasi musbat raqam bo'lishi kerak!")
                return

            category = parts[2].strip()

            db = await get_db()
            cursor = await db.execute(
                "INSERT INTO expenses (user_id, amount, category) VALUES (?, ?, ?)",
                (event.sender_id, amount, category),
            )
            await db.commit()
            exp_id = cursor.lastrowid
            await db.close()

            synced = await get_prince_bridge().create_expense(amount, category)
            sync_note = "\n🔗 *PRINCE Dashboard bilan sinxronlandi*" if synced else ""
            await event.reply(
                f"💰 **Xarajat saqlandi (ID: `#{exp_id}`)**\n"
                f"Summa: **{format_money(amount)}**\n"
                f"Kategoriya: `{category}`{sync_note}"
            )

        # 2. Bugungi xarajatlar: /today
        elif text == "/today" or text == "/xarajatlar":
            db = await get_db()
            async with db.execute(
                """
                SELECT id, amount, category, time(created_at, 'localtime') as exp_time
                FROM expenses 
                WHERE user_id = ? AND date(created_at, 'localtime') = date('now', 'localtime')
                ORDER BY id DESC
                """,
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply("🟢 Bugun hali hech qanday xarajat kiritilmadi.")
                return

            total_today = sum(row["amount"] for row in rows)
            response = f"📅 **Bugungi xarajatlar:**\nJami: **{format_money(total_today)}**\n\n"
            for row in rows:
                response += f"• `#{row['id']}` [{row['exp_time']}] {row['category']}: {format_money(row['amount'])}\n"
            response += "\nO'chirish uchun: `/delexpense ID`"
            await event.reply(response)

        # 3. Joriy oydagi xarajatlar: /month
        elif text == "/month":
            db = await get_db()
            async with db.execute(
                """
                SELECT SUM(amount) as total_month, COUNT(id) as count
                FROM expenses 
                WHERE user_id = ? AND strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime')
                """,
                (event.sender_id,),
            ) as cursor:
                row = await cursor.fetchone()
            await db.close()

            total = row["total_month"] if row["total_month"] else 0
            count = row["count"] if row["count"] else 0

            response = (
                "📊 **Joriy oy hisoboti:**\n\n"
                f"• Umumiy sarflangan: **{format_money(total)}**\n"
                f"• Tranzaksiyalar soni: **{count} ta**\n\n"
                "Kategoriyalar tahlili uchun: `/stats`"
            )
            await event.reply(response)

        # 4. Kategoriya bo'yicha statistika: /stats
        elif text == "/stats":
            db = await get_db()
            async with db.execute(
                """
                SELECT category, SUM(amount) as total_cat, COUNT(id) as cnt
                FROM expenses
                WHERE user_id = ? AND strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime')
                GROUP BY category
                ORDER BY total_cat DESC
                """,
                (event.sender_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            await db.close()

            if not rows:
                await event.reply("📭 Bu oyda tahlil qilish uchun xarajatlar topilmadi.")
                return

            all_total = sum(row["total_cat"] for row in rows)
            response = f"📈 **Oylik xarajatlar statistikasi:**\nJami: **{format_money(all_total)}**\n\n"

            for row in rows:
                percentage = (row["total_cat"] / all_total) * 100
                response += (
                    f"▫️ **{row['category'].title()}**: {format_money(row['total_cat'])} "
                    f"({percentage:.1f}% | {row['cnt']} ta)\n"
                )
            await event.reply(response)

        # 5. Xarajatni o'chirish: /delexpense <ID>
        elif text.startswith("/delexpense "):
            arg = text[12:].strip()
            if not arg.isdigit():
                await event.reply("⚠️ Xarajat ID raqamini to'g'ri ko'rsating.\nMasalan: `/delexpense 1`")
                return

            exp_id = int(arg)
            db = await get_db()
            cursor = await db.execute(
                "DELETE FROM expenses WHERE id = ? AND user_id = ?",
                (exp_id, event.sender_id),
            )
            await db.commit()
            deleted = cursor.rowcount
            await db.close()

            if deleted > 0:
                await event.reply(f"🗑 `#{exp_id}` raqamli xarajat o'chirildi.")
            else:
                await event.reply(f"❌ `#{exp_id}` raqamli xarajat topilmadi.")