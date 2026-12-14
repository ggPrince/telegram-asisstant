import re
import asyncio
import logging
from collections import Counter
from telethon import events
from telethon.tl.types import User
import config
from services.key_manager import key_pool
from services.prince_bridge import get_prince_bridge
from services.text_utils import clean_telegram_markdown
from google import genai

logger = logging.getLogger("ChatStat")
OWNER_ID = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))

def make_progress_bar(pct_a: float, length: int = 10) -> str:
    filled = int(round((pct_a / 100.0) * length))
    filled = max(0, min(length, filled))
    return "█" * filled + "░" * (length - filled)

async def generate_chat_vibe(my_name: str, partner_name: str, sample_dialog: list) -> str:
    """PRINCE AI Core yoki rasmiy google-genai SDK orqali suhbat kayfiyatini tahlil qilish."""
    if not sample_dialog:
        return "Muloqot tahlili uchun matn yetarli emas."

    dialog_text = "\n".join(sample_dialog[:25])
    prompt = f"""Quyidagi ikki kishi ({my_name} va {partner_name}) o'rtasidagi Telegram suhbatidan parchalar berilgan. 
Ushbu muloqotning xarakteri va kayfiyatini o'zbek tilida 2-3 ta qisqa, qiziqarli va do'stona gap bilan tavsiflab ber (masalan: qanday mavzular ko'tarilgan, muloqot qanchalik yaqin, rasmiy yoki hazilomuz).

Suhbat:
{dialog_text}

Faqat xulosani yozing, ortiqcha kirish so'zlarsiz:"""

    if get_prince_bridge().is_ready:
        core_res = await get_prince_bridge().chat_quick(prompt)
        if core_res and core_res.get("reply"):
            return clean_telegram_markdown(str(core_res["reply"]).strip())

    for _ in range(max(1, len(key_pool.keys))):
        key = key_pool.get_key()
        if not key:
            break
        try:
            client = genai.Client(api_key=key)
            res = await asyncio.to_thread(
                client.models.generate_content,
                model="gemini-2.5-flash",
                contents=prompt,
            )
            if res and res.text:
                return clean_telegram_markdown(res.text.strip())
        except Exception as e:
            logger.debug(f"Chat vibe AI xatosi: {e}")
            continue

    return "Samimiy va faol muloqot."

def register_chat_stat_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def chat_stat_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if text not in ["/chatstat", "/chat_stat"]:
            return

        target_user = None
        is_group_context = False

        if event.is_private:
            chat = await event.get_chat()
            me = await client.get_me()
            if chat.id == me.id:
                await event.reply("⚠️ Ushbu buyruq boshqa suhbatdosh bilan bo'lgan **shaxsiy chatda** ishlatiladi!")
                return
            if getattr(chat, "bot", False):
                await event.reply("⚠️ Botlar bilan chat tahlili qilinmaydi.")
                return
            target_user = chat
        elif event.is_reply:
            reply_msg = await event.get_reply_message()
            target_user = await reply_msg.get_sender()
            is_group_context = True
        else:
            await event.reply(
                "💬 **CHAT STATISTIKASI (/chatstat):**\n\n"
                "Ishlatish:\n"
                "• Biror do'stingiz bilan **shaxsiy chatda** `/chatstat` deb yozing.\n"
                "• Yoki guruhda biror kishining xabariga **Reply** qilib `/chatstat` yuboring."
            )
            return

        if not target_user:
            await event.reply("⚠️ Suhbatdosh ma'lumotlarini aniqlab bo'lmadi.")
            return

        partner_name = f"{getattr(target_user, 'first_name', '') or ''} {getattr(target_user, 'last_name', '') or ''}".strip()
        if not partner_name:
            partner_name = getattr(target_user, 'username', '') or "Suhbatdosh"

        status_msg = await event.reply(f"📊 **{partner_name}** bilan bo'lgan chat tahlil qilinmoqda, kuting...")

        try:
            me = await client.get_me()
            my_id = me.id
            partner_id = target_user.id

            my_count = 0
            partner_count = 0
            my_words = 0
            partner_words = 0
            my_voice = 0
            partner_voice = 0
            my_media = 0
            partner_media = 0
            my_stickers = 0
            partner_stickers = 0

            emoji_counter = Counter()
            dialog_samples = []
            total_scanned = 0
            earliest_date = None

            # Oxirgi 300 ta xabarni skanerlash
            async for msg in client.iter_messages(event.chat_id, limit=300):
                if not msg:
                    continue

                total_scanned += 1
                earliest_date = msg.date

                s_id = msg.sender_id
                is_me = (s_id == my_id) or msg.out
                is_partner = (s_id == partner_id)

                # Agar guruhda bo'lsa, faqat ikkalamizning xabarlarimizni hisoblaymiz
                if is_group_context and not (is_me or is_partner):
                    continue

                # Matn va so'zlar
                raw = msg.raw_text or ""
                words = len(raw.split()) if raw else 0

                # Emojilar
                found_emojis = re.findall(r'[\U00010000-\U0010ffff]', raw)
                for em in found_emojis:
                    emoji_counter[em] += 1

                # Media turlari
                is_voice_msg = bool(msg.voice)
                is_sticker_msg = bool(msg.sticker)
                is_other_media = bool(msg.photo or msg.video or msg.audio or (msg.file and not is_voice_msg and not is_sticker_msg))

                if is_me:
                    my_count += 1
                    my_words += words
                    if is_voice_msg:
                        my_voice += 1
                    elif is_sticker_msg:
                        my_stickers += 1
                    elif is_other_media:
                        my_media += 1

                    if raw and len(raw) > 5 and len(dialog_samples) < 25:
                        dialog_samples.append(f"Siz: {raw[:80]}")

                elif is_partner or (not is_group_context and not is_me):
                    partner_count += 1
                    partner_words += words
                    if is_voice_msg:
                        partner_voice += 1
                    elif is_sticker_msg:
                        partner_stickers += 1
                    elif is_other_media:
                        partner_media += 1

                    if raw and len(raw) > 5 and len(dialog_samples) < 25:
                        dialog_samples.append(f"{partner_name}: {raw[:80]}")

            total_dialog_msgs = my_count + partner_count
            if total_dialog_msgs == 0:
                await status_msg.edit(f"⚠️ **{partner_name}** bilan xabarlar topilmadi.")
                return

            my_pct = round((my_count / total_dialog_msgs) * 100, 1)
            partner_pct = round((partner_count / total_dialog_msgs) * 100, 1)
            bar = make_progress_bar(my_pct, length=12)

            # Top 5 emojilar
            top_emojis_list = emoji_counter.most_common(5)
            emojis_str = " ".join(f"{e} `{c}`" for e, c in top_emojis_list) if top_emojis_list else "Ishlatilmagan"

            # AI tahlili
            ai_vibe = await generate_chat_vibe("Siz", partner_name, dialog_samples)

            date_str = earliest_date.strftime("%d.%m.%Y") if earliest_date else "Noma'lum"

            report = (
                f"💬 **CHAT STATISTIKASI VA TAHLILI:**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 **Suhbatdosh:** {partner_name}\n"
                f"📅 **Tahlil oralig'i:** `{date_str}` dan hozirgacha (`{total_dialog_msgs} ta` xabar)\n\n"
                f"⚖️ **FAOLIK BALANSI:**\n"
                f"Siz: `{my_pct}%`  [{bar}]  `{partner_pct}%` :{partner_name}\n\n"
                f"📝 **XABARLAR VA SO'ZLAR:**\n"
                f"• **Siz:** `{my_count} ta` xabar (`{my_words} ta` so'z)\n"
                f"• **{partner_name}:** `{partner_count} ta` xabar (`{partner_words} ta` so'z)\n\n"
                f"📎 **YUBORILGAN MEDIALAR:**\n"
                f"• 🎙 Ovozli: Siz: `{my_voice}` | {partner_name}: `{partner_voice}`\n"
                f"• 📸 Rasm/Video: Siz: `{my_media}` | {partner_name}: `{partner_media}`\n"
                f"• 🎭 Stikerlar: Siz: `{my_stickers}` | {partner_name}: `{partner_stickers}`\n\n"
                f"😀 **ENG KO'P ISHLATILGAN EMOJILAR:**\n"
                f"{emojis_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🤖 **AI XULOSASI (MULOQOT TABIATI):**\n"
                f"_{ai_vibe}_"
            )

            await status_msg.edit(report)

        except Exception as e:
            logger.error(f"ChatStat xatolik: {e}", exc_info=True)
            await status_msg.edit(f"⚠️ Xatolik yuz berdi: {e}")
