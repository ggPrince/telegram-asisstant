# Ubuntu PC Security Alert (Telegram)

Ubuntu kompyuteriga kirilganda (`login`), ekran qulfdan ochilganda (`unlock`) yoki **noto'g'ri parol** kiritilganda (`sudo`, `su`, GDM ekran qulfi, SSH, Polkit) GStreamer orqali veb-kameradan 720p rasm olib, tizim ma'lumotlari bilan Telegram botga yuboruvchi xavfsizlik tizimi.

## Fayllar
- `telegram-security-alert.py` — veb-kameradan rasm olib Telegramga yuboruvchi skript.
- `telegram-security-monitor.py` — `/var/log/auth.log` ni real vaqtda kuzatuvchi fon monitori.
- `telegram-security-monitor.service` — `systemd --user` servisi.
- `.env.example` — kerakli token va chat ID namunasi.

## O'rnatish (Ubuntu / GNOME)

1. Skriptlar va servisni joylashtiring:
```bash
mkdir -p ~/.local/bin ~/.config/systemd/user
cp telegram-security-alert.py telegram-security-monitor.py ~/.local/bin/
chmod +x ~/.local/bin/telegram-security-alert.py ~/.local/bin/telegram-security-monitor.py
cp telegram-security-monitor.service ~/.config/systemd/user/
```

2. `/var/log/auth.log` va veb-kameraga ruxsat bering:
```bash
sudo usermod -aG adm,video "$USER"
```
*(Guruh o'zgarishi kuchga kirishi uchun tizimdan chiqib qayta kiring.)*

3. `.env` faylini yarating:
```bash
cp .env.example ~/.config/telegram-security-alert.env
chmod 600 ~/.config/telegram-security-alert.env
# ~/.config/telegram-security-alert.env ichiga TELEGRAM_BOT_TOKEN va TELEGRAM_CHAT_ID yozing
```

4. Servisni yoqing va sinab ko'ring:
```bash
systemctl --user daemon-reload
systemctl --user enable --now telegram-security-monitor.service
python3 ~/.local/bin/telegram-security-alert.py --event test
```
