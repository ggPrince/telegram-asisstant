# Telegram AI Assistant & Userbot (`telegram-asisstant`)

Telethon asosida qurilgan ko'p funksiyali shaxsiy Telegram Userbot va `@PrinceNotification_bot` Boshqaruv Paneli.

## Asosiy Imkoniyatlar

### Stiker, Dizayn va Chat Effektlari
- **QuotLy+ Stiker (`/q`, `/quote`)** — Xabarlardan 512px WEBP stiker yasash (Apple iOS emojilar, Telegram Premium custom emojilar, profil status badge, rasm/video/stiker/ovoz preview, `dark`/`light`/`blue`/`purple` mavzulari, guruhlar va shaxsiy chatlarda hamma uchun ishlaydi).
- **Rasm Eskizi & Pixel Art (`/sketch`, `/pixel`)** — Qalam chizmasi, rangli eskiz, tush/komiks va 8-bit Pixel Art.
- **Carbon (`/carbon`)**, **QR Generator/Reader (`/qr`)**, **Telegraph (`/tg`)**, **Jonli Yozilish (`/type`, `/vanish`)**, **Arvoh Xabar (`/ghost`)**.

### Audio, Video va Media
- **Universal Yuklovchi (`/dl`, `/mp3`)** — Instagram, TikTok, YouTube/Shorts, Pinterest, X, Reddit va boshqalar (`yt-dlp` + `gallery-dl`).
- **Musiqa Qidiruv & Yandex Music** — Rasmiy katalog va audio previewlar.
- **Qo'shiq Matni (`/lyrics`, `/lyrics lrc`)** — `lrclib.net` va `lyrics.ovh` orqali matn va sinxron `.lrc` topish (MP3 ID3 tegidan avtomatik aniqlash bilan).
- **MP3 Teg Tahrirlagich (`/tag`)** — Ijrochi, qo'shiq nomi va muqova rasmini qo'shish/olib tashlash.
- **Ovozli Xabarga Aylantirish (`/tovoice [start] [end]`)** — Audio/videoni aniq vaqt oralig'ida kesib, haqiqiy Telegram waveform bilan voice note qilish.
- **Kanaldan Post Saqlash (`/getpost`)** — A'zo bo'lingan (himoyalanmagan) yopiq/ochiq kanallardan postlarni asl formatida Saved Messagesga saqlash.
- **TTS / STT** — Matnni ovozga, ovozli xabarni matnga aylantirish.

### Profil, Maxfiylik va Avtomatizatsiya
- **Notification Bot Boshqaruv Paneli (`/menu`)** — Always Online, Auto-Reply, Kontakt Kuzatuvi, Live Bio, Fake Action, Auto-React va TempMail'ni inline tugmalar bilan boshqarish.
- **Vaqtinchalik Email (`/tempmail`)** — Bir martalik email yaratish va kelgan OTP kodlar/xatlarni avtomatik Notification Botga yuborish.
- **Doim Online**, **Jonli Bio Soat (`| HH:MM`)**, **Fake Action (`/fake`)**, **Avto-Reaksiya (`/autoreact`)**, **AntiDelete**, **Kontakt O'zaro Kuzatuvi (`/mutual`, `/checkcontact`)**.
- **Metadata Tozalash (`clean_meta`)**, **Havola Xavfsizlik Skaneri (`scan_link`)**.

### AI va Shaxsiy Unumdorlik
- **Gemini AI Agent**, **Vision / OCR**, **Xulosa (`summarizer`)**, **Tarjimon (`/tr`)**.
- **Morning Briefing**, **Cloud Backup (`/s`)**, **Guruhda Chaqirish (`/mention`, `/admins`)**.
- **Vazifalar, Eslatmalar, Pomodoro, Xarajatlar & Grafik, O'qish Deadlinelari, Qaydlar, PDF/Zip Asboblar, Global Qidiruv, Ob-havo, Valyuta**.

## O'rnatish va Ishga Tushirish

```bash
git clone https://github.com/<username>/telegram-asisstant.git
cd telegram-asisstant
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# .env faylini o'z API_ID, API_HASH, BOT_TOKEN va kalitlaringiz bilan to'ldiring
python main.py
```

## Testlar

```bash
PYTHONPATH=. pytest -q tests/
```
