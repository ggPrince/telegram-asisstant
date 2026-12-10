#!/usr/bin/env python3
"""
Ubuntu Login / Unlock / Failed Password -> Telegram Notifications Bot Alert
Captures a 720p webcam frame via GStreamer and sends photo + system metadata via Telegram Bot API.
Credentials are loaded from /home/saranbet/.gemini/config/plugins/telegram/.env (never hardcoded).
"""
import argparse
import datetime
import html
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

ENV_PATHS = [
    os.path.expanduser("~/.gemini/config/plugins/telegram/.env"),
    os.path.expanduser("~/.config/telegram-security-alert.env"),
]

EVENT_META = {
    "login": ("🟢", "TIZIMGA KIRILDI (LOGIN)"),
    "unlock": ("🔓", "EKRAN QULFDAN OCHILDI (UNLOCK)"),
    "failed_password": ("🚨", "NOTO‘G‘RI PAROL KIRITILDI!"),
    "test": ("🔔", "TEST XABARNOMA (XAVFSIZLIK TIZIMI)"),
}


def load_env() -> None:
    for path in ENV_PATHS:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k = k.strip()
                            v = v.strip().strip("'\"")
                            if k and k not in os.environ:
                                os.environ[k] = v
                return
            except OSError:
                pass


def run_cmd(cmd: list[str], timeout: int = 4) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.stdout.strip()
    except Exception:
        return ""


def get_wifi_ssid() -> str:
    out = run_cmd(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active"], timeout=3)
    for line in out.splitlines():
        if line.endswith(":802-11-wireless"):
            return line.rsplit(":", 1)[0]
        if line.endswith(":802-3-ethernet"):
            return f"Ethernet ({line.rsplit(':', 1)[0]})"
    return "Ulanmagan"


def get_local_ip() -> str:
    out = run_cmd(["ip", "-4", "route", "get", "1.1.1.1"], timeout=2)
    parts = out.split()
    if "src" in parts:
        idx = parts.index("src")
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return "Noma'lum"


def get_public_ip() -> str:
    try:
        req = urllib.request.Request("https://api.ipify.org", headers={"User-Agent": "curl/8"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            ip = resp.read().decode("utf-8", errors="ignore").strip()
            if ip and len(ip) <= 45:
                return ip
    except Exception:
        pass
    return "Noma'lum"


def get_battery_info() -> str:
    try:
        with open("/sys/class/power_supply/BAT0/capacity", "r", encoding="utf-8") as f:
            cap = f.read().strip()
        with open("/sys/class/power_supply/BAT0/status", "r", encoding="utf-8") as f:
            st = f.read().strip()
        return f"{cap}% ({st})"
    except OSError:
        return "Noma'lum"


def get_os_pretty_name() -> str:
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.platform()


def capture_webcam_photo(device: str = "/dev/video0") -> str | None:
    if not os.path.exists(device):
        return None

    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    out_path = os.path.join(runtime_dir, f"tg_sec_{os.getpid()}_{int(time.time())}.jpg")

    pipelines = [
        # Fast native 720p MJPEG (15 warmup frames for auto-exposure)
        [
            "timeout", "-k", "2", "7",
            "gst-launch-1.0", "-q",
            "v4l2src", f"device={device}", "num-buffers=15",
            "!", "image/jpeg,width=1280,height=720",
            "!", "multifilesink", f"location={out_path}",
        ],
        # Fallback: generic v4l2src -> jpegenc
        [
            "timeout", "-k", "2", "7",
            "gst-launch-1.0", "-q",
            "v4l2src", f"device={device}", "num-buffers=12",
            "!", "videoconvert",
            "!", "jpegenc", "quality=85",
            "!", "multifilesink", f"location={out_path}",
        ],
    ]

    for cmd in pipelines:
        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            if res.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 1024:
                os.chmod(out_path, 0o600)
                return out_path
        except Exception:
            pass
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass

    return None


def send_telegram_photo(token: str, chat_id: str, photo_path: str, caption: str) -> dict:
    boundary = f"----AntigravityBoundary{uuid.uuid4().hex}"
    with open(photo_path, "rb") as f:
        photo_bytes = f.read()

    parts = []
    for name, val in [("chat_id", chat_id), ("parse_mode", "HTML"), ("caption", caption)]:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )

    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="photo"; filename="capture.jpg"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8")
        + photo_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_telegram_message(token: str, chat_id: str, text: str) -> dict:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def build_caption(event: str, detail: str, has_photo: bool, extra_note: str = "") -> str:
    icon, title = EVENT_META.get(event, ("🔔", event.upper()))
    now_str = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S (%Z)")
    hostname = html.escape(socket.gethostname())
    user = html.escape(os.environ.get("USER", "unknown"))
    os_name = html.escape(get_os_pretty_name())
    wifi = html.escape(get_wifi_ssid())
    local_ip = html.escape(get_local_ip())
    pub_ip = html.escape(get_public_ip())
    battery = html.escape(get_battery_info())

    lines = [
        f"{icon} <b>{title}</b>",
        "",
        f"🕒 <b>Vaqt:</b> <code>{html.escape(now_str)}</code>",
        f"💻 <b>Qurilma:</b> <code>{hostname}</code> ({os_name})",
        f"👤 <b>Foydalanuvchi:</b> <code>{user}</code>",
        f"📶 <b>Tarmoq:</b> <code>{wifi}</code>",
        f"🌐 <b>IP:</b> <code>{local_ip}</code> | <code>{pub_ip}</code>",
        f"🔋 <b>Batareya:</b> <code>{battery}</code>",
    ]
    if detail:
        lines.append(f"📌 <b>Manba:</b> <code>{html.escape(detail)}</code>")
    if extra_note:
        lines.append(f"⚠️ <b>Izoh:</b> {html.escape(extra_note)}")
    if not has_photo:
        lines.append("📷 <i>Kamera band yoki ruxsatsiz — faqat matn yuborildi.</i>")

    return "\n".join(lines)[:1020]


def main() -> int:
    parser = argparse.ArgumentParser(description="Send Ubuntu security alert with webcam photo to Telegram")
    parser.add_argument("--event", choices=["login", "unlock", "failed_password", "test"], default="test")
    parser.add_argument("--detail", default="")
    parser.add_argument("--note", default="")
    parser.add_argument("--no-photo", action="store_true")
    parser.add_argument("--retries", type=int, default=6)
    args = parser.parse_args()

    load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("ERROR: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing", file=sys.stderr)
        return 1

    photo_path = None if args.no_photo else capture_webcam_photo()
    retry_delays = [2, 4, 6, 8, 10, 15]

    try:
        last_err = None
        attempts = max(1, args.retries)
        for attempt in range(attempts):
            caption = build_caption(args.event, args.detail, has_photo=bool(photo_path), extra_note=args.note)
            try:
                if photo_path:
                    res = send_telegram_photo(token, chat_id, photo_path, caption)
                else:
                    res = send_telegram_message(token, chat_id, caption)
                if res.get("ok"):
                    msg_id = res.get("result", {}).get("message_id")
                    print(f"OK event={args.event} photo={bool(photo_path)} message_id={msg_id}")
                    return 0
                last_err = res.get("description", "unknown telegram error")
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code}"
                if e.code == 429:
                    time.sleep(5)
                    continue
            except Exception as e:
                last_err = str(e)

            if attempt + 1 < attempts:
                delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                time.sleep(delay)

        print(f"FAILED event={args.event}: {last_err}", file=sys.stderr)
        return 1
    finally:
        if photo_path and os.path.exists(photo_path):
            try:
                os.remove(photo_path)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
