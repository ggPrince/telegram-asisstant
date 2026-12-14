import os
import logging
from telethon import events
import config
from services.gemini_agent import process_ai_query
from services.ai_tools import find_chat
from services.prince_bridge import get_prince_bridge

_TELEGRAM_LOCAL_HINTS = (
    'chat', 'suhbat', 'oqilmagan', "o'qilmagan", 'saved', 'guruh', 'kanal',
    'xabar', 'yoz', 'yubor', 'dialog', 'kontakt', 'oxirgi',
)

logger = logging.getLogger("AIHandler")

# Xavfsizlik: faqat egasining ID raqamini aniqlash
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))


def register_ai_handlers(client):
    """
    AI Agent va xabar yuborish tasdiqlash handlerlarini ro'yxatdan o'tkazadi.
    """

    @client.on(events.NewMessage(pattern=r'^/ai(?:\s+(.*))?'))
    async def ai_command_handler(event):
        # Faqat siz yozganingizda (outgoing) yoki sizning ID raqamingizdan kelganda ishlaydi
        if event.sender_id != OWNER_ID and not event.out:
            return

        prompt = event.pattern_match.group(1)
        if not prompt:
            help_text = (
                "🤖 **Telegram AI Agent yordamchisi**\n\n"
                "Foydalanish: `/ai <savol yoki topshiriq>`\n\n"
                "Misollar:\n"
                "• `/ai Bahodir bilan oxirgi suhbatimni qisqartir`\n"
                "• `/ai o'qilmagan chatlarimni ko'rsat`\n"
                "• `/ai universitet haqidagi oxirgi xabarni top`\n"
                "• `/ai Saved Messages ichidan Python haqidagi narsalarni top`\n"
                "• `/ai Bahodirga 'Salom, qalaysan?' deb yoz`"
            )
            if event.out:
                await event.edit(help_text)
            else:
                await event.reply(help_text)
            return

        # Jarayon boshlanganini bildirish
        status_msg = None
        try:
            if event.out:
                status_msg = await event.edit("🧠 *AI Agent tahlil qilmoqda...*")
            else:
                status_msg = await event.reply("🧠 *AI Agent tahlil qilmoqda...*")
        except Exception:
            pass

        # Umumiy savollarni yagona PRINCE AI Core (5-qatlamli xotira + RAG) orqali bajarish,
        # Telegram chat vositalari talab qilinsa yoki Core o'chiq bo'lsa lokal gemini_agent ishlaydi.
        try:
            clean_prompt = prompt.strip()
            low_p = clean_prompt.lower()
            is_tg_local = any(k in low_p for k in _TELEGRAM_LOCAL_HINTS)
            response_text = None
            if not is_tg_local and get_prince_bridge().is_ready:
                core_res = await get_prince_bridge().chat_quick(clean_prompt)
                if core_res and core_res.get('content'):
                    prov = core_res.get('provider', 'prince-core')
                    response_text = f"{core_res['content']}\n\n_⚡ PRINCE AI Core ({prov})_"
            if not response_text:
                response_text = await process_ai_query(client, clean_prompt)
            
            # Natijani xabar qilish
            if status_msg:
                try:
                    await status_msg.edit(response_text)
                except Exception:
                    # Agar Telegram markdown formatida xatolik bersa, oddiy matn sifatida chiqarish
                    await status_msg.edit(response_text, parse_mode=None)
            else:
                await event.reply(response_text, parse_mode=None)

        except Exception as e:
            logger.error(f"Xatolik yuz berdi: {e}", exc_info=True)
            err_msg = f"⚠️ Xatolik yuz berdi: {str(e)}"
            if status_msg:
                await status_msg.edit(err_msg)
            else:
                await event.reply(err_msg)


    @client.on(events.NewMessage(pattern=r'^/send(?:\s+(.*))?'))
    async def send_confirmation_handler(event):
        """
        AI tayyorlagan xabarni xavfsiz tasdiqlash va jo'natish.
        Format: /send <odam_ismi_yoki_id> | <xabar>
        """
        if event.sender_id != OWNER_ID and not event.out:
            return

        raw_args = event.pattern_match.group(1)
        if not raw_args or "|" not in raw_args:
            msg = "⚠️ Noto'g'ri format! Foydalanish:\n`/send <odam> | <xabar>`"
            if event.out:
                await event.edit(msg)
            else:
                await event.reply(msg)
            return

        recipient_query, text_to_send = raw_args.split("|", 1)
        recipient_query = recipient_query.strip()
        text_to_send = text_to_send.strip()

        # Odamni qidirish
        matches = await find_chat(client, recipient_query)
        if not matches:
            res = f"❌ '{recipient_query}' nomli foydalanuvchi yoki chat topilmadi."
            if event.out:
                await event.edit(res)
            else:
                await event.reply(res)
            return

        if len(matches) > 1:
            res = f"⚠️ Bir nechta chat topildi, iltimos aniqroq yozing (username yoki to'liq ism):\n"
            for m in matches[:5]:
                res += f"• {m['name']} ({m['username']})\n"
            if event.out:
                await event.edit(res)
            else:
                await event.reply(res)
            return

        target = matches[0]
        try:
            # Xabarni jo'natish
            await client.send_message(target["id"], text_to_send)
            success_msg = f"✅ Xabar muvaffaqiyatli yuborildi!\n👤 **Qabul qiluvchi:** {target['name']}\n💬 **Matn:** {text_to_send}"
            if event.out:
                await event.edit(success_msg)
            else:
                await event.reply(success_msg)
        except Exception as e:
            logger.error(f"Xabar yuborishda xatolik: {e}")
            fail_msg = f"❌ Xabarni yuborib bo'lmadi: {str(e)}"
            if event.out:
                await event.edit(fail_msg)
            else:
                await event.reply(fail_msg)

    @client.on(events.NewMessage(pattern=r'^/(?:prince|p)(?:\s+(.*))?$'))
    async def prince_core_chat_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return
        q = (event.pattern_match.group(1) or '').strip()
        if not q:
            msg = "⚡ **PRINCE AI Core**\nFoydalanish: `/prince <savol>` — yagona shaxsiy xotira va hujjatlar bazasi bilan suhbat."
            await (event.edit(msg) if event.out else event.reply(msg))
            return
        status_msg = await (event.edit("⚡ *PRINCE AI Core o'ylamoqda...*") if event.out else event.reply("⚡ *PRINCE AI Core o'ylamoqda...*"))
        core_res = await get_prince_bridge().chat_quick(q)
        if core_res and core_res.get('content'):
            out = f"{core_res['content']}\n\n_⚡ PRINCE AI Core ({core_res.get('provider')}/{core_res.get('model')})_"
            try:
                await status_msg.edit(out)
            except Exception:
                await status_msg.edit(out, parse_mode=None)
        else:
            await status_msg.edit("⚠️ PRINCE AI Core bilan ulanib bo'lmadi. `/ai` orqali urinib ko'ring.")

    @client.on(events.NewMessage(pattern=r'^/(?:clearmemory|resetai)'))
    async def clear_memory_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return
        from services.ai_memory import clear_memory
        await clear_memory(OWNER_ID)
        msg = "🧠 **AI xotirasi muvaffaqiyatli tozalandi!**\nOldingi suhbatlar unutilib, yangi kontekst boshlandi."
        if event.out:
            await event.edit(msg)
        else:
            await event.reply(msg)
