import os
import re
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
import aiosqlite
from telethon import events, functions, types

import config

logger = logging.getLogger("CloudBackup")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
TZ = ZoneInfo(getattr(config, 'TIMEZONE', 'Asia/Tashkent'))
DB_PATH = os.path.join(config.DATA_DIR, "assistant.db")


async def init_backup_db():
    """Arxiv sozlamalari jadvalini yaratadi."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS backup_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            await db.commit()
    except Exception as e:
        logger.error(f"Backup DB initsializatsiya xatosi: {e}")


async def get_backup_channel():
    """Sozlangan arxiv kanalini qaytaradi."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("""
                CREATE TABLE IF NOT EXISTS backup_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            async with db.execute("SELECT value FROM backup_settings WHERE key = 'channel_peer'") as cur:
                row = await cur.fetchone()
                if row and row["value"]:
                    return row["value"]
    except Exception as e:
        logger.error(f"Backup channel o'qishda xatolik: {e}")
    return None


async def set_backup_channel(channel_str: str) -> bool:
    """Arxiv kanalini DB ga saqlaydi."""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS backup_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            await db.execute("INSERT OR REPLACE INTO backup_settings (key, value) VALUES ('channel_peer', ?)", (channel_str,))
            await db.commit()
            return True
    except Exception as e:
        logger.error(f"Backup channel saqlashda xatolik: {e}")
        return False


def parse_tag_and_note(text: str):
    """Matndan teglarni va qolgan izohni ajratadi."""
    text = (text or "").strip()
    if not text:
        return "#arxiv", ""

    tags = re.findall(r'#\w+', text)
    if tags:
        note = text
        for t in tags:
            note = note.replace(t, "")
        note = " ".join(note.split()).strip()
        return " ".join(tags), note

    parts = text.split(maxsplit=1)
    tag = f"#{parts[0]}"
    note = parts[1] if len(parts) > 1 else ""
    return tag, note


def register_cloud_backup_handlers(client):
    """Cloud Backup handlerlarini ro'yxatdan o'tkazadi."""

    # 1. KANALNI SOZLASH BUYRUG'I (/setbackup)
    @client.on(events.NewMessage(pattern=r'^/setbackup(?:\s+(.*))?$'))
    async def set_backup_cmd(event):

        if event.sender_id != OWNER_ID and not event.out:
            return

        arg = (event.pattern_match.group(1) or "").strip()
        reply = await event.get_reply_message()

        # Agar hech qanday argument berilmagan va reply qilinmagan bo'lsa
        if not arg and not (reply and reply.fwd_from):
            current = await get_backup_channel()
            cur_text = f"`{current}`" if current else "Hali belgilanmagan ⚠️"
            help_text = (
                f"📂 **ARXIV KANALI SOZLAMASI:**\n\n"
                f"• Joriy kanal: {cur_text}\n\n"
                f"Kanalni ulash usullari:\n"
                f"1. `/setbackup t.me/+havola` (Yopiq kanal havolasi)\n"
                f"2. `/setbackup @kanal_username` (Ochiq kanal)\n"
                f"3. Kanaldan biror xabarni Saqlangan xabarlarga **forward** qilib, unga reply qilib `/setbackup` deb yozing\n"
                f"4. `/setbackup Kanal Nomi` (Dialoglaringiz ichidan qidiradi)"
            )
            await (event.edit(help_text) if event.out else event.reply(help_text))
            return

        status_msg = await (event.edit("🔍 Kanal tekshirilmoqda va ulanmoqda...") if event.out else event.reply("🔍 Kanal tekshirilmoqda va ulanmoqda..."))
        entity = None

        try:
            # 1-usul: Agar xabarga reply qilingan bo'lsa va u kanaldan forward bo'lsa
            if reply and reply.fwd_from:
                from_id = getattr(reply.fwd_from, 'from_id', None)
                if from_id:
                    try:
                        entity = await client.get_entity(from_id)
                        logger.info(f"Forward qilingan xabardan kanal aniqlandi: {entity.id}")
                    except Exception as fe:
                        logger.warning(f"Forward orqali aniqlashda xato: {fe}")

            # 2-usul: Yopiq kanal havolasi (t.me/+hash yoki t.me/joinchat/hash)
            if not entity and arg and ("+" in arg or "joinchat" in arg):
                match = re.search(r'(?:\+|\/joinchat\/)([a-zA-Z0-9_-]+)', arg)
                if match:
                    invite_hash = match.group(1)
                    logger.info(f"Invite hash tekshirilmoqda: {invite_hash}")
                    try:
                        res = await client(functions.messages.CheckChatInviteRequest(invite_hash))
                        if isinstance(res, types.ChatInviteAlready):
                            entity = res.chat
                        elif hasattr(res, 'chat'):
                            entity = res.chat
                        else:
                            imported = await client(functions.messages.ImportChatInviteRequest(invite_hash))
                            entity = imported.chats[0]
                    except Exception as ie:
                        logger.warning(f"CheckChatInviteRequest xatosi: {ie}")

            # 3-usul: Numeric ID (-100... yoki ...)
            if not entity and arg and (arg.startswith("-100") or arg.lstrip("-").isdigit()):
                try:
                    entity = await client.get_entity(int(arg))
                except Exception as ne:
                    logger.warning(f"Numeric ID xatosi: {ne}")

            # 4-usul: Ochiq username (@kanal yoki t.me/kanal)
            if not entity and arg and ("@" in arg or "t.me/" in arg):
                clean_name = arg.split("t.me/")[-1].replace("@", "").strip("/").strip()
                if clean_name and not clean_name.startswith("+"):
                    try:
                        entity = await client.get_entity(f"@{clean_name}")
                    except Exception as ue:
                        logger.warning(f"Username xatosi: {ue}")

            # 5-usul: Foydalanuvchining dialoglari ichidan qidirish
            if not entity and arg:
                clean_q = arg.lower().strip()
                async for dialog in client.iter_dialogs(limit=100):
                    if dialog.is_channel:
                        d_name = (dialog.name or "").lower()
                        if clean_q == d_name or clean_q in d_name:
                            entity = dialog.entity
                            break

            # Agar topilmasa
            if not entity:
                await status_msg.edit(
                    f"❌ Kanalni aniqlab bo'lmadi.\n\n"
                    f"💡 **Eng oson yo'li:**\n"
                    f"O'sha kanalingizdan birorta xabarni Saqlangan xabarlaringizga **forward** qiling va o'sha xabarga reply qilib `/setbackup` deb yuboring!"
                )
                return

            title = getattr(entity, 'title', 'Shaxsiy Kanal')
            # Channel ID ni -100 formatida saqlaymiz
            raw_id = entity.id
            channel_val = f"-100{raw_id}" if not str(raw_id).startswith("-100") else str(raw_id)
            await set_backup_channel(channel_val)

            await status_msg.edit(
                f"✅ **Arxiv kanali muvaffaqiyatli bog'landi!**\n\n"
                f"📢 **Kanal nomi:** {title}\n"
                f"🆔 **ID:** `{channel_val}`\n\n"
                f"Endi istalgan xabarga (fayl, rasm, matn, chek) reply qilib:\n"
                f"`/s #kitob` yoki `/s #chek 30000 som` deb yozsangiz, darhol ushbu kanalga arxivlanadi!"
            )
            logger.info(f"Arxiv kanali saqlandi: {title} ({channel_val})")

        except Exception as e:
            logger.error(f"Kanalni tekshirishda kutilmagan xatolik: {e}", exc_info=True)
            await status_msg.edit(f"❌ Xatolik yuz berdi: `{e}`")

    # 2. TEZKOR SAQLASH BUYRUQLARI (/s, /backup, /vault)
    @client.on(events.NewMessage(pattern=r'^/(?:s|backup|vault)(?:\s+(.*))?$'))
    async def cloud_backup_cmd(event):

        if event.sender_id != OWNER_ID and not event.out:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()

        # Kanal sozlamasini tekshirish buyrug'i
        if raw_args.lower() in ["channel", "kanal", "status"]:
            current = await get_backup_channel()
            cur_text = f"`{current}`" if current else "Hali belgilanmagan ⚠️"
            await (event.edit(f"📂 **Arxiv kanali:** {cur_text}\nO'zgartirish: `/setbackup @kanal`") if event.out else event.reply(f"📂 **Arxiv kanali:** {cur_text}"))
            return

        reply = await event.get_reply_message()
        if not reply:
            help_text = (
                "📂 **CLOUD ARXIV (SHAXSIY BULUT):**\n\n"
                "Fayl, rasm, to'lov cheki yoki xabarni kanalga saqlash uchun o'sha xabarga **reply** qiling:\n\n"
                "• `/s #kitob Python darsligi`\n"
                "• `/s #chek 35000 so'm kofe`\n"
                "• `/s #hujjat Pasport nusxasi`\n"
                "• `/s` (standart #arxiv tegi bilan saqlaydi)\n\n"
                "⚙️ Arxiv kanalini sozlash: `/setbackup <havola yoki reply>`"
            )
            await (event.edit(help_text) if event.out else event.reply(help_text))
            return

        # Kanal sozlanganligini tekshirish
        channel_peer = await get_backup_channel()
        if not channel_peer:
            await (event.edit(
                "⚠️ **Arxiv kanali hali ulanmagan!**\n\n"
                "Avval o'zingizga bitta shaxsiy yopiq kanal oching va uni tizimga ulang:\n"
                "`/setbackup <kanal_havolasi>`\n"
                "yoki kanaldan biror xabarni forward qilib `/setbackup` deb yozing."
            ) if event.out else event.reply(
                "⚠️ **Arxiv kanali hali ulanmagan!**\n\n`/setbackup` orqali ulang."
            ))
            return

        status_msg = await (event.edit("⏳ Arxivga yuborilmoqda...") if event.out else event.reply("⏳ Arxivga yuborilmoqda..."))

        try:
            target_entity = int(channel_peer) if (channel_peer.startswith("-") or channel_peer.isdigit()) else channel_peer
            dest_channel = await client.get_entity(target_entity)

            tags, note = parse_tag_and_note(raw_args)

            # Manba va jo'natuvchi ma'lumoti
            sender = await reply.get_sender()
            sender_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip() or "Noma'lum"
            sender_user = f"(@{sender.username})" if getattr(sender, 'username', None) else ""
            sender_full = f"{sender_name} {sender_user}".strip()

            origin_chat = await event.get_chat()
            origin_title = getattr(origin_chat, 'title', None) or "Shaxsiy chat"

            now_str = datetime.now(TZ).strftime("%d.%m.%Y, %H:%M")

            # Tavsif kartochkasi
            desc_lines = [
                f"🏷 **{tags}**",
            ]
            if note:
                desc_lines.append(f"📝 **Izoh:** {note}")
            desc_lines.append(f"👤 **Manba:** {sender_full} | {origin_title}")
            desc_lines.append(f"📅 **Vaqt:** `{now_str}`")
            caption_card = "\n".join(desc_lines)

            # Xabarni arxiv kanaliga forward qilish
            forwarded = await client.forward_messages(dest_channel, reply)

            # Forward qilingan xabar tagiga teglar va kartochkani jo'natish
            tag_msg = await client.send_message(
                dest_channel,
                caption_card,
                reply_to=forwarded.id if hasattr(forwarded, 'id') else None
            )

            link_info = ""
            if getattr(dest_channel, 'username', None):
                post_id = forwarded.id if hasattr(forwarded, 'id') else tag_msg.id
                link_info = f"\n🔗 [Kanalda ko'rish](https://t.me/{dest_channel.username}/{post_id})"

            note_text = f" — _{note}_" if note else ""
            success_text = f"✅ **Arxivlandi!** 🏷 `{tags}`{note_text}{link_info}"
            await status_msg.edit(success_text)
            logger.info(f"Fayl arxiv kanaliga saqlandi: {tags}")

        except Exception as e:
            logger.error(f"Arxivlashda xatolik: {e}", exc_info=True)
            await status_msg.edit(f"❌ Arxivlashda xatolik yuz berdi: `{e}`\n\nBotning kanalda yozish huquqi borligini tekshiring.")
