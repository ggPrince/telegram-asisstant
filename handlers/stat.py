import logging
from telethon import events
import config
from services import stat_service

logger = logging.getLogger("StatHandler")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

def register_stat_handlers(client):
    # Regex faqat /stat yoki /stat <parametr> ni tutadi. /status ga xalaqit bermaydi!
    @client.on(events.NewMessage(pattern=r'^/stat(?:\s+(\w+))?$'))
    async def stat_command(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        param = event.pattern_match.group(1)
        period = (param.lower().strip() if param else "today")

        if period not in ["today", "yesterday", "week"]:
            help_text = (
                "⚠️ **Noto'g'ri buyruq formati!**\n\n"
                "Foydalanish:\n"
                "• `/stat` — bugungi statistika\n"
                "• `/stat yesterday` — kechagi kun statistikasi\n"
                "• `/stat week` — oxirgi 7 kunlik statistika"
            )
            if event.out:
                await event.edit(help_text)
            else:
                await event.reply(help_text)
            return

        labels = {
            "today": "Bugungi",
            "yesterday": "Kechagi",
            "week": "Haftalik"
        }

        status_msg = None
        try:
            msg_text = f"📊 *{labels[period]} statistika hisoblanmoqda, iltimos kuting...*"
            if event.out:
                status_msg = await event.edit(msg_text)
            else:
                status_msg = await event.reply(msg_text)
        except Exception:
            pass

        try:
            report, status = await stat_service.get_statistics_report(period=period)
            
            if status == "empty":
                empty_msg = (
                    f"📊 **{labels[period].upper()} TELEGRAM STATISTIKA**\n\n"
                    f"Ushbu davrda shaxsiy chatlarda aktivlik qayd etilmadi."
                )
                if status_msg:
                    await status_msg.edit(empty_msg)
                else:
                    await event.reply(empty_msg)
                return

            if status_msg:
                await status_msg.edit(report)
            else:
                await event.reply(report)

        except Exception as e:
            logger.error(f"/stat xatosi: {e}", exc_info=True)
            err_text = f"⚠️ Statistikani hisoblashda xatolik yuz berdi: {str(e)}"
            if status_msg:
                await status_msg.edit(err_text)
            else:
                await event.reply(err_text)
