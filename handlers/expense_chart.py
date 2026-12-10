import os
import asyncio
import logging
from telethon import events
import config
from database.connection import get_db

logger = logging.getLogger("ExpenseChartHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))


def generate_chart_sync(data: list, output_path: str, month_name: str, total_sum: float):
    """Matplotlib orqali xarajatlar diagrammasini chizish."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    categories = [r["category"].title() for r in data]
    amounts = [r["total"] for r in data]

    fig, ax = plt.subplots(figsize=(8, 6), facecolor="#1e1e2e")
    ax.set_facecolor("#1e1e2e")

    colors = [
        "#89b4fa", "#f38ba8", "#a6e3a1", "#f9e2af",
        "#cba6f7", "#fab387", "#94e2d5", "#eba0ac"
    ]

    wedges, texts, autotexts = ax.pie(
        amounts,
        labels=categories,
        autopct="%1.1f%%",
        startangle=140,
        colors=colors[:len(categories)],
        textprops=dict(color="white", fontsize=11),
        wedgeprops=dict(width=0.6, edgecolor="#11111b", linewidth=2)
    )

    for autotext in autotexts:
        autotext.set_color("#11111b")
        autotext.set_fontweight("bold")

    formatted_total = f"{total_sum:,.0f}".replace(",", " ") + " so'm"
    ax.set_title(
        f"Xarajatlar Tahlili ({month_name})\nJami: {formatted_total}",
        color="white",
        fontsize=14,
        fontweight="bold",
        pad=20
    )

    plt.tight_layout()
    plt.savefig(output_path, dpi=150, facecolor=fig.get_facecolor(), edgecolor='none')
    plt.close()


def register_expense_chart_handlers(client):
    @client.on(events.NewMessage(outgoing=True, pattern=r'^/(?:chart|expense_chart)$'))
    async def chart_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        status_msg = await event.edit("📊 *Diagramma chizilmoqda, kuting...*")

        db = await get_db()
        async with db.execute(
            """
            SELECT category, SUM(amount) as total
            FROM expenses
            WHERE strftime('%Y-%m', created_at, 'localtime') = strftime('%Y-%m', 'now', 'localtime')
            GROUP BY category
            ORDER BY total DESC
            """
        ) as cursor:
            rows = await cursor.fetchall()

        if not rows:
            await db.close()
            await status_msg.edit("📭 Bu oyda hali hech qanday xarajat kiritilmagan. Diagramma chizish uchun avval `/harajat 20000 tushlik` deb yozing.")
            return

        total_sum = sum(r["total"] for r in rows)
        await db.close()

        output_png = f"/tmp/chart_{event.id}.png"
        try:
            await asyncio.to_thread(
                generate_chart_sync,
                rows,
                output_png,
                "Joriy oy",
                total_sum
            )

            if not os.path.exists(output_png):
                await status_msg.edit("⚠️ Diagramma rasmini yaratib bo'lmadi.")
                return

            formatted_total = f"{total_sum:,.0f}".replace(",", " ") + " so'm"
            caption = (
                f"📊 **JORIY OY XARAJATLAR DIAGRAMMASI**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"💰 Jami sarflangan: **{formatted_total}**\n"
                f"📌 Kategoriyalar soni: **{len(rows)} ta**"
            )

            await client.send_file(
                event.chat_id,
                file=output_png,
                caption=caption,
                reply_to=event.reply_to_msg_id if event.is_reply else None
            )
            await status_msg.delete()

        except Exception as e:
            logger.error(f"/chart xatosi: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Diagramma tuzishda xatolik: {str(e)}")
        finally:
            if os.path.exists(output_png):
                try:
                    os.remove(output_png)
                except Exception:
                    pass
