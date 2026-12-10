import logging
from collections import Counter
from telethon import events
import config
from services.text_utils import clean_telegram_markdown

logger = logging.getLogger("GroupStat")

PROMPT_TEMPLATE = """Quyida Telegram guruhidagi oxirgi xabarlar berilgan. Guruhdagi muhitni o'zbek tilida qisqa, do'stona va qiziqarli tahlil qilib ber:
1. Asosiy muhokama qilingan mavzular (2-3 ta punkt)
2. Guruhning umumiy kayfiyati va muhiti (hazilomuz, jiddiy, bahs, do'stona va h.k.)

Xabarlar:
{messages_text}

Format:
📌 Asosiy mavzular:
...
🎭 Guruh kayfiyati:
...
"""

def register_group_stat_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def group_stat_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if text != "/groupstat":
            return

        if not event.is_group:
            await event.reply("⚠️ Ushbu buyruq faqat **guruh chatlarida** ishlaydi!")
            return

        status_msg = await event.reply("📊 Guruhdagi oxirgi xabarlar tahlil qilinmoqda...")

        try:
            senders_counter = Counter()
            sender_names = {}
            media_count = 0
            text_samples = []

            async for msg in client.iter_messages(event.chat_id, limit=80):
                if not msg:
                    continue
                s_id = msg.sender_id or 0
                senders_counter[s_id] += 1

                # Ismni saqlash
                if s_id not in sender_names:
                    sender = await msg.get_sender()
                    name = getattr(sender, "first_name", "") or getattr(sender, "title", "") or f"User_{s_id}"
                    sender_names[s_id] = name

                if msg.photo or msg.video or msg.voice or msg.audio or msg.file:
                    media_count += 1

                if msg.raw_text and len(msg.raw_text.strip()) > 3:
                    name = sender_names.get(s_id, "A'zo")
                    text_samples.append(f"{name}: {msg.raw_text.strip()[:100]}")

            # Top 5 faol a'zolar
            top_senders = senders_counter.most_common(5)
            top_str = ""
            medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
            for idx, (uid, cnt) in enumerate(top_senders):
                u_name = sender_names.get(uid, f"User {uid}")
                top_str += f"{medals[idx]} **{u_name}:** `{cnt} ta xabar`\n"

            # AI tahlili
            ai_analysis = ""
            if text_samples:
                from services.gemini_agent import ask_gemini_agent
                sample_text = "\n".join(text_samples[:35])
                prompt = PROMPT_TEMPLATE.format(messages_text=sample_text)
                try:
                    raw_res = await ask_gemini_agent(prompt)
                    ai_analysis = clean_telegram_markdown(raw_res)
                except Exception as ai_e:
                    logger.warning(f"GroupStat AI error: {ai_e}")
                    ai_analysis = "⚠️ AI tahlilini olishda xatolik yuz berdi."

            report = (
                f"👥 **GURUH FAOLLIGI VA TAHLILI (OXIRGI 80 XABAR):**\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📊 **Jami tahlil qilindi:** `80 ta xabar`\n"
                f"📎 **Media/Fayllar ulushi:** `{media_count} ta`\n\n"
                f"🏆 **ENG FAOL A'ZOLAR:**\n{top_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🤖 **AI TAHLILI VA KAYFIYAT:**\n\n{ai_analysis}"
            )

            await status_msg.edit(report)

        except Exception as e:
            logger.error(f"GroupStat xatolik: {e}")
            await status_msg.edit(f"⚠️ Guruh tahlilida xatolik: {e}")
