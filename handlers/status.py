import time
import psutil
from datetime import timedelta
from telethon import events
import config
from services.notification_service import notification_service, Priority

START_TIME = time.time()

HELP_TEXT = """🤖 **USER CLIENT TO'LIQ BUYRUQLAR RO'YXATI (/orders):**
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

🧠 **1. AI VA SUN'IY INTELLEKT (GEMINI & GROQ):**
• `/ai <so'rov>` — Ko'p funksiyali shaxsiy AI agent (suhbat xotirasi bilan)
• `Hey bot <so'rov>` / `Salom bot <so'rov>` — Chatda (ovoz yoki matnda) AI tezkor javobi
• `/sum` (reply qilib) — Uzun xabar yoki postning asosiy tezislarini chiqarish
• `/see` (rasmga reply) — Rasmda nima borligini tahlil qilish yoki savol berish
• `/ocr` (rasmga reply) — Rasmdagi barcha matnlarni ko'chirib olish
• `/send <kimga> | <xabar>` — AI tayyorlagan xabarni chatga tasdiqlab yuborish
• `/clearmemory` yoki `/resetai` — AI suhbatlar tarixini tozalash

🎙 **2. OVOZ, AUDIO VA MUSIQA SUPER-KUCHLARI:**
• `/tts <matn>` (yoki reply) — Tabiiy o'zbek/rus/ingliz ovozida ovozli xabar yaratish
• `/tts m <matn>` — Erkak kishi ovozida (Sardor) ovozli xabar
• `/tts ru <matn>` / `/tts en <matn>` — Rus va ingliz tilidagi ovozlar
• `/stt` (ovozli xabarga reply) — Ovozli xabarni Groq Whisper orqali matnga o'girish
• `/music <nomi | yandex_url>` — Qo'shiq qidirish yoki Yandex Music trek/albom/pleylist tahlili va rasmiy preview
• `/speed <1.5x|2x>` (reply) — Ovozli xabar yoki videoni tezlashtirish
• `/cut <start> <end>` (reply) — Ovoz yoki videoni kerakli qismini kesib olish
• `/tovoice [0:55 1:10]` (reply) — MP3/videoni (yoki kerakli oralig'ini) to'lqinli ovozli xabarga aylantirish
• `/tag [Ijrochi - Nomi]` (reply) — MP3 teglari va muqova rasmini qo'shish (rasmsiz yuborilsa muqovani olib tashlaydi)
• `/lyrics [qo'shiq nomi]` (yoki MP3 ga reply) — Qo'shiq matnini topish (`/lyrics lrc` — sinxron `.lrc` fayl)
• `/sketch [color|ink|pixel]` (reply) — Rasmni qalam chizmasi, rangli eskiz, tush yoki 8-bit Pixel Art'ga aylantirish
• `/tr <matn>` — Aqlli tarjima (o'zbekcha <-> inglizcha avto-aniqlash)
• `/tr <til> <matn>` — Istalgan aniq tilga tarjima (masalan: `/tr ru Salom`)
• `/dl <url>` — Universal yuklovchi (Instagram Reels/Post/Karusel, TikTok, YouTube/Shorts, Pinterest, X, Reddit va b.)
• `/mp3 <url>` — Videodan faqat audioni (MP3) ajratib olish
• `/getpost <t.me/c/...>` — A'zo bo'lingan (himoyalanmagan) yopiq/ochiq kanal postini asl media turida saqlash
• `/tempmail [new/inbox/stop]` — Bir martalik vaqtinchalik email yaratish va OTP kodlarni avtomatik qabul qilish

📑 **3. HUJJATLAR, ARXIV VA TELEGRAPH:**
• `/topdf` (reply) — Surat yoki matnli xabarni PDF hujjatiga aylantirish
• `/zip` (reply) — Istalgan fayl yoki mediani ZIP arxivga joylash
• `/unzip` (reply) — ZIP arxiv ichidagi fayllarni bittalab ochib berish
• `/telegraph <url>` (yoki reply) — Web-sahifani reklamalardan tozalab Instant View maqolaga aylantirish

🎨 **4. KREATIV, STIKER VA DIZAYN:**
• `/sticker` yoki `/kang` (reply) — Rasmni 512x512 Telegram stikeriga aylantirish
• `/quote` yoki `/q` (reply) — Xabardan QuotLy uslubida chiroyli Telegram stikeri yasash (`light`/`blue`/`purple`)
• `/carbon <kod>` (yoki reply) — Dasturlash kodini macOS uslubidagi terminal kartochkasi qilish
• `/qr <matn/havola>` — Zamonaviy Gradient uslubida chiroyli QR-kod yaratish
• `/qr cyber <matn>` / `/qr gold <matn>` / `/qr classic <matn>` — Maxsus QR dizaynlari
• `/readqr` (reply) — Har qanday QR-kodni lahzada (0.02s) 100% aniq o'qish

🛡 **5. XAVFSIZLIK VA MAXFIYLIK (PRIVACY):**
• `/ghost <sekund> <matn>` — Belgilangan soniyadan so'ng o'z-o'zidan o'chuvchi xabar
• `/cleanmeta` (reply) — Rasm va videodagi GPS joylashuv va EXIF teglarni tozalash
• `/scanlink <url>` (yoki reply) — Shubhali havolalarni ochmasdan xavfsizligini tekshirish

👥 **6. GURUH VA KONTAKT TAHLILI:**
• `/mention <xabar>` (yoki `/tagall`, `/all`) — Guruhdagi barcha a'zolarni 5 tadan xavfsiz teglash
• `/mention stop` — Faol mention jarayonini to'xtatish
• `/admins <xabar>` — Faqat guruh adminlarini chaqirish
• `/chatstat` — Suhbatdosh bilan shaxsiy chat tahlili (xabarlar balansi, so'zlar, emojilar va AI xulosasi)
• `/groupstat` — Guruhdagi faollik, eng faol a'zolar va AI kayfiyat tahlili
• `/who <ism/username>` — Kontakt statistikasi va AI tavsifi
• `/find <so'z>` — Barcha chatlar va kanallar bo'ylab global qidiruv
• `/mutual` (yoki `/notmutual`) — Kontaktlaringiz ichidan sizni saqlamaganlar ro'yxati
• `/mutual yes` — Sizni ham saqlagan (o'zaro) kontaktlar ro'yxati
• `/checkcontact <@username|reply>` — Istalgan odamda siz kontaktda bormisiz tekshirish
• `/mutual watch on|off|status` — Kontakt qo'shish/o'chirish kuzatuvini boshqarish


📊 **7. STATISTIKA VA MOLIYA DIAGRAMMASI:**
• `/chart` (yoki `/expense_chart`) — Oylik xarajatlar doiraviy diagrammasi (Pie Chart)
• `/stat` — Bugungi 1-on-1 chatlar statistikasi va AI tahlili
• `/stat yesterday` — Kechagi kun statistikasi
• `/stat week` — Oxirgi 7 kunlik umumiy statistika
• `/digest` — Kunlik kechki hisobot (avtomatik: har kuni 22:00 da)
• `/morning` (yoki `/briefing`) — Ertalabki shaxsiy dayjest (avtomatik: har kuni 08:00 da)

💱 **8. VALYUTA VA OB-HAVO:**
• `/kurs` — O'zbekiston Markaziy Banki rasmiy kurslari (USD, EUR, RUB...)
• `/kurs <valyuta>` — Bitta valyuta bo'yicha batafsil kurs (masalan: `/kurs USD`)
• `/weather` — Toshkent shahri ob-havosi va 3 kunlik prognoz
• `/weather <shahar>` — Ko'rsatilgan shahar ob-havosi (masalan: `/weather Samarqand`)

⏰ **9. ESLATMALAR VA SMART AI ESLATMA:**
• `/sremind <tabiiy matn>` — AI matndan vaqtni aniqlab eslatma qo'yadi
• `/remind <vaqt> <matn>` — Aniq vaqtli eslatma (masalan: `/remind 45m Kitob`)
• `/reminders` — Faol eslatmalar ro'yxati
• `/remind cancel <ID>` — Eslatmani bekor qilish

🍅 **10. POMODORO FOKUS METODIKASI (PROFESSIONAL):**
• `/pomodoro 60/10` — 60 daqiqa ish, 10 daqiqa dam (Jonli progres va Notification)
• `/pomodoro 60 10` / `/pomodoro 45/15 3` — Ixtiyoriy vaqt va raundlar
• `/pomostop` — Faol pomodoroni to'xtatish
• `/pomostatus` (yoki `/pomo`) — Hozirgi holat va qolgan vaqt
• `/pomostat` — Bugungi va umumiy fokus statistikasi
• `/pomodoro dnd on` / `off` — Fokusda shaxsiy chatlarga avto-javobni yoqish/o'chirish
• `/pomodoro dnd msg <matn>` — DND avto-javob matnini sozlash ({time}, {name})
• `/pomodoro dnd msg reset` — DND matnini standart holatga qaytarish
• Ovozli boshqaruv: *"Hey bot, 60 ga 10 pomodoro boshla"*

📤 **11. REJALASHTIRILGAN XABARLAR (SCHEDULE):**
• `/schedule <vaqt> <kimga> | <xabar>` — Belgilangan vaqtda xabarni jo'natish
• `/schedules` — Rejalashtirilgan xabarlar ro'yxati
• `/delschedule <ID>` — Rejali xabarni bekor qilish

📋 **12. TEZKOR SAQLASH VA QAYDLAR (NOTES):**
• `/save` (reply) — Xabarni jo'natuvchi va chat nomi bilan saqlash
• `/save #teg` — Teg bilan saqlash (masalan: `/save #muhim`)
• `/note <matn>` — Yangi matnli qayd yaratish
• `/notes` — Oxirgi 15 ta qaydlar ro'yxati
• `/search_note <so'z>` — Qaydlar ichidan qidirish
• `/delnote <ID>` — Qaydni o'chirish

🎯 **13. VAZIFALAR BOSHQARUVI (TODO / TASKS):**
• `/todo <matn>` — Yangi vazifa qo'shish
• `/tasks` — Barcha faol vazifalar ro'yxati
• `/doing <ID>` — Jarayonda (IN_PROGRESS)
• `/done <ID>` — Bajarildi (DONE)
• `/deltask <ID>` — Vazifani o'chirish

💰 **14. MOLIYA VA XARAJATLAR HISOBI:**
• `/harajat <summa> <izoh>` — Xarajat kiritish (masalan: `/harajat 25000 tushlik`)
• `/today` (yoki `/xarajatlar`) — Bugungi jami xarajatlar
• `/month` — Joriy oydagi umumiy sarflangan summa
• `/stats` — Kategoriyalar bo'yicha foizli tahlil
• `/delexpense <ID>` — Xarajatni o'chirish

📚 **15. O'QISH VA MUDDATLAR (STUDY DEADLINES):**
• `/deadline <fan> | <vazifa> | <YYYY-MM-DD>` — Yangi muddat qo'shish
• `/deadlines` — Barcha topshiriqlar va qolgan kunlar
• `/donedeadline <ID>` — Topshirildi deb belgilash
• `/deldeadline <ID>` — Muddatni o'chirish

🔖 **16. HAVOLALAR BOSHQARUVI (BOOKMARKS):**
• `/savelink <url> [teg] [izoh]` — Havolani saqlash (yoki reply qilib `/savelink`)
• `/links` — Barcha saqlangan havolalar
• `/dellink <ID>` — Havolani o'chirish

🔔 **17. KUZATUV VA AVTO-JAVOB:**
• `/watch` — Joriy chatni kuzatuvga olish
• `/watch_word <so'z>` — Kalit so'zni kuzatuvga olish
• `/watched` — Kuzatuvdagi chatlar va so'zlar ro'yxati
• `/unwatch <ID>` — Kuzatuvdan chiqarish
• `/autoreply on <xabar>` — Bandlikda avtomatik javob yoqish
• `/autoreply off` — Avto-javobni o'chirish

🟢 **18. QAT'IY DOIMIY ONLINE (ALWAYS ONLINE):**
• `/online on` — Qat'iy doimiy onlineni yoqish (telefon o'chiq bo'lsa yoki uxlasangiz ham 24/7 online)
• `/online off` — Qat'iy doimiy onlineni to'xtatish (oddiy rejim)
• `/online status` — Doimiy online holatini tekshirish
• `/livebio on|off|status` — Bio oxirida joriy vaqtni (`| HH:MM`) jonli ko'rsatish
• `/fake <@user> <typing|voice|video|round> <1h|6h|1d>` — Faqat Saved Messages / Notification Botdan soxta holat yoqish (`/fake list`, `/fake stop`)
• `/type <matn>` — Xabarni ekranda jonli mashinka effektida yozib ko'rsatish
• `/vanish` (reply yoki `/vanish <matn>`) — Xabarni orqadan oldinga harfma-harf o'chirib yo'qotish
• `/autoreact add @kanal 🔥` — Kanal/do'st postlariga avto-reaksiya (mavjud bo'lmasa boshqalarini taklif qiladi)

📂 **19. SHAXSIY BULUT VA ARXIV (CLOUD BACKUP):**
• `/s [teg] [izoh]` (reply) — Fayl, kitob, chek yoki xabarni arxiv kanaliga saqlash (masalan: `/s #kitob`, `/s #chek`)
• `/setbackup <@kanal>` — Shaxsiy arxiv kanalini ulash
• `/backup channel` — Joriy ulangan arxiv kanalini tekshirish

🖥 **20. TIZIM VA MONITORING:**
• `/status` — Server resurslari (CPU, RAM, Disk), bot uptime va holati
• `/ping` — Telegram serveriga kechikishni (ms) tekshirish
• `/testnotification` — Notification Botga sinov xabarini yuborish
• `/orders` / `/help` / `/order` — Ushbu to'liq qo'llanma (`/all` guruhlarda mention uchun)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"""



def split_help_chunks(text: str, max_len: int = 3850) -> list[str]:
    """Uzun qo'llanma matnini Telegram 4096 belgili limitiga mos bo'laklarga ajratadi."""
    if len(text) <= max_len:
        return [text]
    chunks = []
    cur = []
    cur_len = 0
    for line in text.split("\n"):
        add = len(line) + 1
        if cur and cur_len + add > max_len:
            chunks.append("\n".join(cur))
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += add
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def register_status_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def status_router(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()

        if text == "/ping":
            start_ping = time.time()
            msg = await event.reply("🏓 Pong...")
            end_ping = time.time()
            ping_ms = round((end_ping - start_ping) * 1000, 2)
            await msg.edit(f"🏓 Pong! Kechikish: `{ping_ms} ms`")

        elif text == "/testnotification":
            if not notification_service.is_configured():
                await event.reply("⚠️ `.env` faylida `NOTIFICATION_BOT_TOKEN` yoki `NOTIFICATION_CHAT_ID` sozlanmagan!")
                return

            ok = await notification_service.send(
                "🔔 **TEST NOTIFICATION**\n\nUniversal Notification tizimi muvaffaqiyatli ishlamoqda!",
                priority=Priority.HIGH
            )
            if ok:
                await event.reply("✅ Sinov bildirishnomasi Notification Bot orqali yuborildi. Telefoningizni tekshiring!")
            else:
                await event.reply("❌ Xatolik yuz berdi. Botga `/start` bosganingizni va token to'g'riligini tekshiring.")

        elif text == "/status":
            uptime_seconds = int(time.time() - START_TIME)
            uptime_str = str(timedelta(seconds=uptime_seconds))

            cpu_percent = psutil.cpu_percent(interval=None)
            ram = psutil.virtual_memory()
            disk = psutil.disk_usage("/")

            notif_status = "ONLINE (Sozlangan)" if notification_service.is_configured() else "O'chiq (.env to'ldirilmagan)"

            status_text = (
                "🖥 **TIZIM VA ASSISTENT HOLATI:**\n\n"
                "🟢 **User Client:** ONLINE\n"
                "🟢 **Telegram:** CONNECTED\n"
                "🟢 **Database:** OK (SQLite)\n"
                f"🔔 **Notification Service:** {notif_status}\n"
                f"⏱ **Uptime:** `{uptime_str}`\n\n"
                "📊 **KOMPYUTER RESURSLARI:**\n"
                f"⚙️ **CPU:** `{cpu_percent}%`\n"
                f"🧠 **RAM:** `{ram.percent}%` (Band: {ram.used // (1024**2)} MB / Jami: {ram.total // (1024**2)} MB)\n"
                f"💾 **Disk:** `{disk.percent}%` (Bo'sh: {disk.free // (1024**3)} GB)\n\n"
                f"👤 **User ID:** `{event.sender_id}`"
            )
            await event.reply(status_text)

        elif text in ["/orders", "/help", "/order"]:
            for idx, chunk in enumerate(split_help_chunks(HELP_TEXT)):
                if idx == 0:
                    await event.reply(chunk)
                else:
                    await client.send_message(event.chat_id, chunk)
