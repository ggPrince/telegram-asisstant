import os
import time
import json
import asyncio
import logging
from collections import deque
from telethon import events
from telethon.tl.types import User

import config
from database.connection import get_db
from services.ai_tools import find_chat
from services.gemini_agent import process_ai_query
from services.voice.audio_manager import handle_temp_voice
from services.voice.transcriber import transcribe_voice
from services.voice.trigger_detector import check_voice_trigger
from services.voice.intent_router import parse_voice_intent
from services.voice.confirmation_manager import (
    parse_confirmation_reply,
    create_pending_confirmation,
    get_active_confirmation,
    close_confirmation,
    execute_confirmed_action
)
from handlers.pomodoro import start_pomodoro, stop_pomodoro

logger = logging.getLogger("VoiceHandler")

OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
RATE_LIMIT_PER_MIN = getattr(config, "VOICE_RATE_LIMIT_PER_MINUTE", 10)
USER_TIMESTAMPS = deque()


def check_rate_limit() -> bool:
    """1 daqiqada belgilangan sondan ortiq ovozli so'rov yuborilmasligini nazorat qiladi."""
    now = time.time()
    while USER_TIMESTAMPS and now - USER_TIMESTAMPS[0] > 60:
        USER_TIMESTAMPS.popleft()

    if len(USER_TIMESTAMPS) >= RATE_LIMIT_PER_MIN:
        return False

    USER_TIMESTAMPS.append(now)
    return True


async def execute_send_message_with_countdown(
    client, status_msg, sender_id: int, chat_id: int,
    recipient_query: str, text_to_send: str, raw_recipient: str = None
):
    """
    5 soniyalik geri sanim (countdown) boshlaydi.
    Agar foydalanuvchi 5 soniya ichida 'To'xtat' yoki 'Yo'q' demasa,
    xabarni avtomatik tarzda Telegram orqali manzilga yuboradi.
    """
    recipient_query = recipient_query.strip()
    text_to_send = text_to_send.strip()

    # 1. Chat/Foydalanuvchini topish
    matches = await find_chat(client, recipient_query)
    if not matches and raw_recipient and raw_recipient != recipient_query:
        matches = await find_chat(client, raw_recipient)

    if not matches:
        if status_msg:
            await status_msg.edit(f"❌ '{recipient_query}' nomli foydalanuvchi yoki chat topilmadi.")
        return

    if len(matches) > 1:
        list_txt = f"⚠️ '{recipient_query}' bo'yicha bir nechta chat topildi, aniqlashtiring:\n\n"
        for m in matches[:5]:
            list_txt += f"• {m['name']} ({m['username']})\n"
        if status_msg:
            await status_msg.edit(list_txt)
        return

    target = matches[0]
    payload = {
        "recipient_id": target["id"],
        "recipient_name": target["name"],
        "message_text": text_to_send
    }

    # Tasdiqlash holatini bazada yaratish
    conf_id = await create_pending_confirmation(sender_id, chat_id, "MESSAGE_SEND", payload)

    is_cancelled = False
    for remaining in range(5, 0, -1):
        # Foydalanuvchi oraliqda bekor qildimi yoki tasdiqladimi?
        active = await get_active_confirmation(sender_id)
        if not active or active["id"] != conf_id:
            is_cancelled = True
            break

        countdown_text = (
            f"⏳ **{target['name']}ga xabar {remaining} soniyada yuboriladi:**\n\n"
            f"👤 **Qabul qiluvchi:** {target['name']} ({target['username']})\n"
            f"💬 **Xabar:**\n_{text_to_send}_\n\n"
            f"🛑 *Bekor qilish uchun 5 soniya ichida \"To'xtat\" yoki \"Yo'q\" deb yozing/ayting.*"
        )
        if status_msg:
            try:
                await status_msg.edit(countdown_text)
            except Exception:
                pass

        await asyncio.sleep(1)

    # Taymer tugagach yakuniy tekshiruv
    active = await get_active_confirmation(sender_id)
    if is_cancelled or not active or active["id"] != conf_id:
        if status_msg:
            try:
                await status_msg.edit(
                    f"❌ **Xabar yuborish bekor qilindi.**\n\n"
                    f"👤 Qabul qiluvchi: {target['name']}\n"
                    f"💬 Matn: _{text_to_send}_"
                )
            except Exception:
                pass
        return

    # 5 soniya tugadi va bekor qilinmadi -> XABARNI JO'NATAMIZ!
    try:
        await client.send_message(target["id"], text_to_send)
        await close_confirmation(conf_id, "CONFIRMED")
        if status_msg:
            await status_msg.edit(
                f"✅ **Xabar muvaffaqiyatli yuborildi!**\n\n"
                f"👤 **Qabul qiluvchi:** {target['name']} ({target['username']})\n"
                f"💬 **Xabar:** {text_to_send}"
            )
        logger.info(f"✅ Avto-yuborish muvaffaqiyatli bajarildi: {target['name']} ga '{text_to_send}'")
    except Exception as e:
        logger.error(f"Xabar avto-yuborishda xatolik: {e}")
        await close_confirmation(conf_id, "FAILED")
        if status_msg:
            await status_msg.edit(f"❌ Xabarni yuborishda xatolik yuz berdi: {str(e)}")


def register_voice_handlers(client):
    """
    Ovozli xabarlar va tasdiqlash ('Ha' / 'Yo'q') handlerlarini ro'yxatdan o'tkazadi.
    Saqlangan xabarlarda to'liq funksiyalar, shaxsiy chatlarda 'Salom bot' triggeri bilan ishlaydi.
    """

    # 1. FOYDALANUVCHINING MATNLI "HA" / "YO'Q" TASDIQLARINI TUTISH
    @client.on(events.NewMessage)
    async def confirmation_text_listener(event):
        me = await client.get_me()

        # Faqat Saqlangan xabarlar (Saved Messages) ichida ishlash
        if event.chat_id != me.id:
            return

        if event.sender_id != me.id and not event.out:
            return

        if not event.raw_text:
            return

        active_conf = await get_active_confirmation(event.sender_id)
        if not active_conf:
            return

        decision = parse_confirmation_reply(event.raw_text)
        if decision is None:
            return

        conf_id = active_conf["id"]
        action_type = active_conf["action_type"]
        payload = active_conf["payload"]

        if decision is True:
            if action_type == "MESSAGE_SEND":
                await close_confirmation(conf_id, "CONFIRMED")
                try:
                    await client.send_message(payload["recipient_id"], payload["message_text"])
                    await event.reply(
                        f"✅ **Xabar darhol yuborildi!**\n\n"
                        f"👤 **Qabul qiluvchi:** {payload.get('recipient_name')}\n"
                        f"💬 **Matn:** {payload.get('message_text')}"
                    )
                except Exception as e:
                    await event.reply(f"❌ Xatolik: {e}")
            else:
                status_msg = await event.reply("⚙️ *Bajarilmoqda...*")
                res_text = await execute_confirmed_action(client, action_type, payload, event.sender_id)
                await close_confirmation(conf_id, "CONFIRMED")
                await status_msg.edit(res_text)
        else:
            await close_confirmation(conf_id, "REJECTED")
            await event.reply("❌ **Amal bekor qilindi.**")

    # 2. OVOZLI BUYRUQLARNI QAYTA ISHLASH (Saqlangan xabarlar va Shaxsiy chatlar)
    @client.on(events.NewMessage)
    async def voice_command_listener(event):
        me = await client.get_me()

        is_saved = (event.chat_id == me.id)
        is_private = (event.is_private and event.chat_id != me.id and (event.out or event.sender_id == me.id))

        # Faqat Saqlangan xabarlar yoki shaxsiy chatlardagi o'zingiz yuborgan xabarlarni ko'rish
        if not is_saved and not is_private:
            return

        msg = event.message
        if not msg or not msg.media:
            return

        # Ovozli xabar (Voice note) yoki audio ekanligini tekshirish
        is_voice = bool(getattr(msg, 'voice', False))
        if not is_voice and getattr(msg, 'file', None):
            mime = getattr(msg.file, 'mime_type', '')
            if mime in ('audio/ogg', 'audio/oga', 'audio/mp3', 'audio/wav', 'audio/m4a'):
                is_voice = True

        if not is_voice:
            return

        # Rate limit tekshiruvi
        if not check_rate_limit():
            if is_saved:
                await event.reply("⏳ **Limit:** Juda ko'p ovozli so'rov yuborildi. Iltimos, bir ozdan so'ng qayta urining.")
            return

        status_msg = None
        if is_saved:
            try:
                status_msg = await event.reply("🎙 *Ovoz qabul qilindi, eshitilmoqda...*")
            except Exception:
                pass

        try:
            # Audio faylni yuklab olish va STT qilish
            async with handle_temp_voice(client, msg) as audio_path:
                trans_result = await transcribe_voice(audio_path)

            raw_text = trans_result.get("text", "").strip()
            if not raw_text:
                if status_msg:
                    await status_msg.edit("⚠️ Ovozli xabardagi gaplarni aniqlab bo'lmadi.")
                return

            # Trigger tekshiruvi
            is_triggered, clean_cmd, matched_trig = check_voice_trigger(raw_text)

            # -------------------------------------------------------------
            # SHAXSIY CHATLAR (1-ga-1 chatlar):
            # -------------------------------------------------------------
            if is_private:
                if not is_triggered:
                    # Trigger aytilmagan bo'lsa -> Bot mutlaqo jim turadi
                    logger.debug(f"Private chatda trigger yo'q ovozli xabar: '{raw_text}'")
                    return

                logger.info(f"🎯 Private chatda 'Salom bot' triggeri aniqlandi: '{clean_cmd}'")
                cmd_to_process = clean_cmd if clean_cmd else "Salom"

                try:
                    async with client.action(event.chat_id, 'typing'):
                        if not clean_cmd:
                            await event.reply("Assalomu alaykum! Qanday yordam bera olaman? 😊")
                            return

                        ai_reply = await process_ai_query(client, cmd_to_process, source="voice")
                        if isinstance(ai_reply, str) and ai_reply.startswith("__ACTION_SEND_MESSAGE__:"):
                            await event.reply("📤 Xabar yuborish amali xavfsizlik uchun faqat Saqlangan xabarlar orqali amalga oshiriladi.")
                            return
                        await event.reply(ai_reply)
                except Exception as ex:
                    logger.error(f"Private chatda AI javob berishda xatolik: {ex}")
                return

            # -------------------------------------------------------------
            # SAQLANGAN XABARLAR (Saved Messages):
            # -------------------------------------------------------------
            # Faol tasdiqlash bormi va foydalanuvchi ovozda "to'xtat/yo'q/ha" dedimi?
            active_conf = await get_active_confirmation(event.sender_id)
            if active_conf:
                decision = parse_confirmation_reply(raw_text)
                if decision is not None:
                    conf_id = active_conf["id"]
                    action_type = active_conf["action_type"]
                    payload = active_conf["payload"]
                    if decision is False:
                        await close_confirmation(conf_id, "REJECTED")
                        if status_msg:
                            await status_msg.edit("❌ **Amal bekor qilindi.**")
                        else:
                            await event.reply("❌ **Amal bekor qilindi.**")
                        return
                    elif decision is True:
                        await close_confirmation(conf_id, "CONFIRMED")
                        if action_type == "MESSAGE_SEND":
                            try:
                                await client.send_message(payload["recipient_id"], payload["message_text"])
                                success_text = (
                                    f"✅ **Xabar darhol yuborildi!**\n\n"
                                    f"👤 **Qabul qiluvchi:** {payload.get('recipient_name')}\n"
                                    f"💬 **Matn:** {payload.get('message_text')}"
                                )
                                if status_msg:
                                    await status_msg.edit(success_text)
                                else:
                                    await event.reply(success_text)
                            except Exception as ex:
                                if status_msg:
                                    await status_msg.edit(f"❌ Xatolik: {ex}")
                                else:
                                    await event.reply(f"❌ Xatolik: {ex}")
                        else:
                            res_text = await execute_confirmed_action(client, action_type, payload, event.sender_id)
                            if status_msg:
                                await status_msg.edit(res_text)
                            else:
                                await event.reply(res_text)
                        return

            # Saqlangan xabarlar chatida trigger aytilmasa ham to'g'ridan-to'g'ri buyruq sifatida ishlaydi
            cmd_to_process = clean_cmd if is_triggered else raw_text
            logger.info(f"🎙 [STT Matni]: \"{raw_text}\" | Trigger: {is_triggered}")
            logger.info(f"🎯 [Qayta ishlanadigan buyruq]: \"{cmd_to_process}\"")

            parsed = await parse_voice_intent(cmd_to_process)
            intent = parsed.get("intent", "AI_CHAT")
            data = parsed.get("data", {})
            logger.info(f"📌 [Aniqlangan Intent]: {intent} | Data: {data}")

            if status_msg:
                try:
                    await status_msg.edit(f"🗣 *\"`{raw_text}`\"*\n🧠 *Tahlil qilinmoqda...*")
                except Exception:
                    status_msg = None

            # -------------------------------------------------------------
            # INTENT: POMODORO BOSHLASH (POMODORO_START)
            # -------------------------------------------------------------
            if intent == "POMODORO_START":
                work_m = data.get("work", 25)
                break_m = data.get("break", 5)
                rounds = data.get("rounds", 4)
                await start_pomodoro(
                    client,
                    sender_id=event.sender_id,
                    chat_id=event.chat_id,
                    work_min=work_m,
                    break_min=break_m,
                    rounds=rounds
                )
                if status_msg:
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass
                return

            # -------------------------------------------------------------
            # INTENT: POMODORO TO'XTATISH (POMODORO_STOP)
            # -------------------------------------------------------------
            elif intent == "POMODORO_STOP":
                res = await stop_pomodoro(client)
                if status_msg:
                    await status_msg.edit(res)
                else:
                    await event.reply(res)
                return

            # -------------------------------------------------------------
            # INTENT 1: DEADLINE YARATISH (DEADLINE_CREATE)
            # -------------------------------------------------------------
            elif intent == "DEADLINE_CREATE":
                title = data.get("title") or "Topshiriq"
                subject = data.get("subject") or "Umumiy"
                date_val = data.get("date")

                payload = {"subject": subject, "title": title, "date": date_val}
                await create_pending_confirmation(event.sender_id, event.chat_id, "DEADLINE_CREATE", payload)

                prompt_text = (
                    f"📚 **Yangi deadline yaratilsinmi?**\n\n"
                    f"📖 **Fan:** {subject}\n"
                    f"📝 **Vazifa:** {title}\n"
                    f"📅 **Muddat:** `{date_val}`\n\n"
                    f"Tasdiqlash uchun: **Ha** yoki **Yo'q** deb javob bering."
                )
                await status_msg.edit(prompt_text)
                return

            # -------------------------------------------------------------
            # INTENT 2: DEADLINE O'CHIRISH (DEADLINE_DELETE)
            # -------------------------------------------------------------
            elif intent == "DEADLINE_DELETE":
                q = data.get("target_query", "").strip()
                db = await get_db()
                async with db.execute(
                    "SELECT id, subject, title, deadline_date FROM study_deadlines WHERE user_id = ? AND is_done = 0",
                    (event.sender_id,)
                ) as cursor:
                    rows = await cursor.fetchall()
                await db.close()

                matches = [r for r in rows if q.lower() in r["title"].lower() or q.lower() in r["subject"].lower()] if q else rows

                if not matches:
                    await status_msg.edit(f"❌ O'chirish uchun mos deadline topilmadi (`{q}`).")
                    return

                if len(matches) > 1:
                    list_txt = "⚠️ Bir nechta mos deadline topildi, qaysi birini o'chiray?\n\n"
                    for m in matches[:5]:
                        list_txt += f"• `#{m['id']}` **{m['subject']}** — {m['title']} (`{m['deadline_date']}`)\n"
                    list_txt += "\nIltimos, aniqroq ayting yoki `/deldeadline ID` buyrug'idan foydalaning."
                    await status_msg.edit(list_txt)
                    return

                target = matches[0]
                payload = {"target_id": target["id"]}
                await create_pending_confirmation(event.sender_id, event.chat_id, "DEADLINE_DELETE", payload)

                await status_msg.edit(
                    f"🗑 **Quyidagi deadline o'chirilsinmi?**\n\n"
                    f"📌 `#{target['id']}` **{target['subject']}** — {target['title']}\n"
                    f"📅 Muddat: `{target['deadline_date']}`\n\n"
                    f"Tasdiqlaysizmi? (**Ha** / **Yo'q**)"
                )
                return

            # -------------------------------------------------------------
            # INTENT 3: REMINDER YARATISH (REMINDER_CREATE)
            # -------------------------------------------------------------
            elif intent == "REMINDER_CREATE":
                title = data.get("title") or "Eslatma"
                date_val = data.get("date")
                time_val = data.get("time") or "20:00:00"

                payload = {"title": title, "date": date_val, "time": time_val}
                await create_pending_confirmation(event.sender_id, event.chat_id, "REMINDER_CREATE", payload)

                prompt_text = (
                    f"⏰ **Eslatma o'rnatilsinmi?**\n\n"
                    f"📝 **Vazifa:** {title}\n"
                    f"📅 **Vaqti:** `{date_val} {time_val}`\n\n"
                    f"Tasdiqlash uchun: **Ha** yoki **Yo'q** deb javob bering."
                )
                await status_msg.edit(prompt_text)
                return

            # -------------------------------------------------------------
            # INTENT 4: REMINDER O'CHIRISH (REMINDER_DELETE)
            # -------------------------------------------------------------
            elif intent == "REMINDER_DELETE":
                q = data.get("target_query", "").strip()
                db = await get_db()
                async with db.execute(
                    "SELECT id, message, remind_at FROM reminders WHERE user_id = ? AND is_sent = 0 ORDER BY remind_at ASC",
                    (event.sender_id,)
                ) as cursor:
                    rows = await cursor.fetchall()
                await db.close()

                matches = [r for r in rows if q.lower() in r["message"].lower()] if q else rows

                if not matches:
                    await status_msg.edit("❌ Bekor qilish uchun mos eslatma topilmadi.")
                    return

                if len(matches) > 1:
                    list_txt = "⚠️ Bir nechta eslatma topildi, qaysi birini bekor qilay?\n\n"
                    for idx, m in enumerate(matches[:5], 1):
                        list_txt += f"{idx}. [{m['remind_at'][:16]}] {m['message']}\n"
                    list_txt += "\nIltimos, aniqroq ayting yoki `/remind cancel ID` buyrug'idan foydalaning."
                    await status_msg.edit(list_txt)
                    return

                target = matches[0]
                payload = {"target_id": target["id"]}
                await create_pending_confirmation(event.sender_id, event.chat_id, "REMINDER_DELETE", payload)

                await status_msg.edit(
                    f"⏰ **Eslatma bekor qilinsinmi?**\n\n"
                    f"📝 **Vazifa:** {target['message']}\n"
                    f"📅 **Vaqti:** `{target['remind_at']}`\n\n"
                    f"Tasdiqlaysizmi? (**Ha** / **Yo'q**)"
                )
                return

            # -------------------------------------------------------------
            # INTENT 5: NOTE YARATISH (NOTE_CREATE)
            # -------------------------------------------------------------
            elif intent == "NOTE_CREATE":
                content = data.get("title") or cmd_to_process
                payload = {"title": content}
                await create_pending_confirmation(event.sender_id, event.chat_id, "NOTE_CREATE", payload)

                await status_msg.edit(
                    f"📝 **Quyidagi qayd saqlansinmi?**\n\n"
                    f"*{content}*\n\n"
                    f"Tasdiqlaysizmi? (**Ha** / **Yo'q**)"
                )
                return

            # -------------------------------------------------------------
            # INTENT 6: NOTE O'CHIRISH (NOTE_DELETE)
            # -------------------------------------------------------------
            elif intent == "NOTE_DELETE":
                q = data.get("target_query", "").strip()
                db = await get_db()
                async with db.execute(
                    "SELECT id, content FROM notes WHERE user_id = ? ORDER BY id DESC",
                    (event.sender_id,)
                ) as cursor:
                    rows = await cursor.fetchall()
                await db.close()

                matches = [r for r in rows if q.lower() in r["content"].lower()] if q else rows

                if not matches:
                    await status_msg.edit("❌ O'chirish uchun mos qayd topilmadi.")
                    return

                if len(matches) > 1:
                    list_txt = "⚠️ Bir nechta mos qayd topildi, qaysi birini o'chiray?\n\n"
                    for m in matches[:5]:
                        list_txt += f"• `#{m['id']}`: {m['content'][:60]}...\n"
                    list_txt += "\nIltimos, aniqroq ayting yoki `/delnote ID` qiling."
                    await status_msg.edit(list_txt)
                    return

                target = matches[0]
                payload = {"target_id": target["id"]}
                await create_pending_confirmation(event.sender_id, event.chat_id, "NOTE_DELETE", payload)

                await status_msg.edit(
                    f"🗑 **Qayd o'chirilsinmi?**\n\n"
                    f"📝 `#{target['id']}`: {target['content']}\n\n"
                    f"Tasdiqlaysizmi? (**Ha** / **Yo'q**)"
                )
                return

            # -------------------------------------------------------------
            # INTENT 7: TELEGRAM XABAR JO'NATISH (MESSAGE_SEND) -> 5s TAYMERLI AVTO-YUBORISH!
            # -------------------------------------------------------------
            elif intent == "MESSAGE_SEND":
                recipient_query = data.get("recipient", "").strip()
                raw_recipient = data.get("raw_recipient", "").strip()
                text_to_send = data.get("message_text", "").strip()

                if not recipient_query or not text_to_send:
                    await status_msg.edit("⚠️ Qabul qiluvchi yoki xabar matni aniqlanmadi.")
                    return

                await execute_send_message_with_countdown(
                    client, status_msg, event.sender_id, event.chat_id,
                    recipient_query, text_to_send, raw_recipient=raw_recipient
                )
                return

            # -------------------------------------------------------------
            # INTENT 8: UMUMIY AI SUHBAT
            # -------------------------------------------------------------
            else:
                ai_response = await process_ai_query(client, cmd_to_process, source="voice")
                if isinstance(ai_response, str) and ai_response.startswith("__ACTION_SEND_MESSAGE__:"):
                    try:
                        action_data = json.loads(ai_response.split("__ACTION_SEND_MESSAGE__:", 1)[1])
                        await execute_send_message_with_countdown(
                            client, status_msg, event.sender_id, event.chat_id,
                            action_data.get("recipient", ""), action_data.get("message_text", "")
                        )
                        return
                    except Exception as e:
                        logger.error(f"ACTION_SEND_MESSAGE xatosi: {e}")

                await status_msg.edit(ai_response)

        except Exception as e:
            logger.error(f"Voice xabarini qayta ishlashda xatolik: {e}", exc_info=True)
            if status_msg:
                await status_msg.edit(f"⚠️ Xatolik yuz berdi: {str(e)}")
