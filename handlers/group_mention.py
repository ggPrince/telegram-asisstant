import asyncio
import logging
from telethon import events
from telethon.errors import ChannelPrivateError, ChatWriteForbiddenError
from telethon.tl.types import ChannelParticipantsAdmins, User

import config

logger = logging.getLogger("GroupMention")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

# Faol mention jarayonlarini saqlash: {chat_id: bool}
active_mentions = {}


def register_group_mention_handlers(client):
    """Guruh a'zolarini ommaviy mention (/mention, /tagall, /admins) qilish handlerlari."""

    @client.on(events.NewMessage(pattern=r'^/(?:mention|tagall|all)(?:\s+(.*))?$'))
    async def group_mention_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        if not event.is_group:
            await (event.edit("⚠️ Ushbu buyruq faqat **guruhlarda** ishlaydi!") if event.out else event.reply("⚠️ Ushbu buyruq faqat **guruhlarda** ishlaydi!"))
            return

        chat_id = event.chat_id
        raw_args = (event.pattern_match.group(1) or "").strip()

        # Jarayonni to'xtatish buyrug'i
        if raw_args.lower() in ["stop", "to'xtat", "toxtat", "cancel"]:
            if chat_id in active_mentions and active_mentions[chat_id]:
                active_mentions[chat_id] = False
                await (event.edit("🛑 **Mention jarayoni to'xtatilmoqda...**") if event.out else event.reply("🛑 **Mention jarayoni to'xtatilmoqda...**"))
            else:
                await (event.edit("ℹ️ Ayni vaqtda faol mention jarayoni yo'q.") if event.out else event.reply("ℹ️ Ayni vaqtda faol mention jarayoni yo'q."))
            return

        # Agar bu guruhda allaqachon jarayon ketayotgan bo'lsa
        if active_mentions.get(chat_id, False):
            await (event.edit("⚠️ Bu guruhda allaqachon mention jarayoni ketmoqda!\nTo'xtatish uchun: `/mention stop`") if event.out else event.reply("⚠️ Bu guruhda allaqachon mention jarayoni ketmoqda!"))
            return

        status_msg = await (event.edit("⏳ Guruh a'zolari ro'yxati olinmoqda...") if event.out else event.reply("⏳ Guruh a'zolari ro'yxati olinmoqda..."))

        try:
            me = await client.get_me()
            participants = []

            async for user in client.iter_participants(chat_id):
                # Botlarni, o'chirilgan profillarni va o'zimizni hisobga olmaslik
                if getattr(user, 'bot', False) or getattr(user, 'deleted', False) or user.id == me.id:
                    continue
                participants.append(user)

            if not participants:
                await status_msg.edit("ℹ️ Guruhda belgilanadigan a'zolar topilmadi.")
                return

            total_count = len(participants)
            await status_msg.edit(f"📢 **Mention boshlanmoqda...**\n👥 Jami a'zolar: **{total_count} ta**\n🛑 To'xtatish uchun: `/mention stop`")
            await asyncio.sleep(1.5)

            # Agar biror xabarga reply qilingan bo'lsa, o'sha xabarga javoban mention qilish
            reply_to_id = event.reply_to_msg_id if event.is_reply else None

            active_mentions[chat_id] = True
            batch_size = 5
            sent_count = 0

            header_text = f"💬 **{raw_args}**\n\n" if raw_args else ""

            for i in range(0, total_count, batch_size):
                if not active_mentions.get(chat_id, False):
                    await client.send_message(chat_id, f"🛑 Mention to'xtatildi. Jami **{sent_count}/{total_count}** ta a'zo belgilandi.", reply_to=reply_to_id)
                    break

                batch = participants[i:i + batch_size]
                mentions = []
                for user in batch:
                    # Agar username bo'lsa @username, bo'lmasa markdown havola
                    first_name = (user.first_name or "A'zo").replace("[", "").replace("]", "")
                    if user.username:
                        mentions.append(f"@{user.username}")
                    else:
                        mentions.append(f"[{first_name}](tg://user?id={user.id})")

                mention_line = " • ".join(mentions)
                msg_body = (
                    f"📢 **DIQQAT HAMMAGA!**\n"
                    f"{header_text}"
                    f"👤 {mention_line}"
                )

                try:
                    await client.send_message(chat_id, msg_body, reply_to=reply_to_id)
                    sent_count += len(batch)
                except (ChannelPrivateError, ChatWriteForbiddenError) as perm_err:
                    logger.warning(f"Mention to'xtatildi (ruxsat yo'q): {perm_err}")
                    active_mentions[chat_id] = False
                    break
                except Exception as send_err:
                    logger.warning(f"Mention xabarini yuborishda xatolik: {send_err}")

                # Telegram spam-blokini oldini olish uchun 2 soniya tanaffus
                await asyncio.sleep(2.0)

            if active_mentions.get(chat_id, False):
                await client.send_message(
                    chat_id,
                    f"✅ **Barcha a'zolar muvaffaqiyatli belgilandi!**\nJami: **{sent_count} ta** a'zo.",
                    reply_to=reply_to_id
                )

        except Exception as e:
            logger.error(f"Mention jarayonida xatolik: {e}", exc_info=True)
            await status_msg.edit(f"❌ Xatolik yuz berdi: `{e}`")
        finally:
            active_mentions[chat_id] = False

    # 2. FAQAT ADMINLARNI MENTION QILISH (/admins)
    @client.on(events.NewMessage(pattern=r'^/admins(?:\s+(.*))?$'))
    async def group_admins_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        if not event.is_group:
            await (event.edit("⚠️ Ushbu buyruq faqat **guruhlarda** ishlaydi!") if event.out else event.reply("⚠️ Ushbu buyruq faqat **guruhlarda** ishlaydi!"))
            return

        chat_id = event.chat_id
        raw_args = (event.pattern_match.group(1) or "").strip()
        status_msg = await (event.edit("🔍 Guruh adminlari chaqirilmoqda...") if event.out else event.reply("🔍 Guruh adminlari chaqirilmoqda..."))

        try:
            me = await client.get_me()
            admins = []

            async for user in client.iter_participants(chat_id, filter=ChannelParticipantsAdmins):
                if getattr(user, 'bot', False) or getattr(user, 'deleted', False) or user.id == me.id:
                    continue
                admins.append(user)

            if not admins:
                await status_msg.edit("ℹ️ Guruhda adminlar topilmadi.")
                return

            mentions = []
            for user in admins:
                first_name = (user.first_name or "Admin").replace("[", "").replace("]", "")
                if user.username:
                    mentions.append(f"@{user.username}")
                else:
                    mentions.append(f"[{first_name}](tg://user?id={user.id})")

            header_text = f"💬 **{raw_args}**\n\n" if raw_args else ""
            mention_line = " • ".join(mentions)

            reply_to_id = event.reply_to_msg_id if event.is_reply else None
            msg_body = (
                f"🛡 **DIQQAT, GURUH ADMINLARI!**\n"
                f"{header_text}"
                f"👑 {mention_line}"
            )

            await status_msg.delete()
            await client.send_message(chat_id, msg_body, reply_to=reply_to_id)
            logger.info(f"Adminlar mention qilindi: {len(admins)} ta admin")

        except Exception as e:
            logger.error(f"Admins mention xatosi: {e}")
            await status_msg.edit(f"❌ Xatolik yuz berdi: `{e}`")
