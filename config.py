import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# API ma'lumotlari
raw_api_id = os.getenv("API_ID") or os.getenv("TELEGRAM_API_ID") or os.getenv("TG_API_ID")
API_ID = int(raw_api_id) if raw_api_id and raw_api_id.strip().isdigit() else 0

API_HASH = (
    os.getenv("API_HASH")
    or os.getenv("TELEGRAM_API_HASH")
    or os.getenv("TG_API_HASH")
    or ""
).strip()

OWNER_ID = int(os.getenv("OWNER_ID") or os.getenv("ADMIN_USER_ID") or 0)
DATA_DIR = os.getenv("DATA_DIR", str(BASE_DIR / "data"))

# Aniq avtorizatsiyadan o'tgan data/assistant sessiyasi
SESSION_NAME = str(Path(DATA_DIR) / "assistant")

GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()
TIMEZONE = os.getenv("TIMEZONE", "Asia/Tashkent")

# Universal Notification Bot
NOTIFICATION_BOT_TOKEN = (os.getenv("NOTIFICATION_BOT_TOKEN") or "").strip()
NOTIFICATION_CHAT_ID = (os.getenv("NOTIFICATION_CHAT_ID") or "").strip()
# Voice moduli konfiguratsiyasi
VOICE_ENABLED = os.getenv("VOICE_ENABLED", "true").lower() in ("true", "1", "yes")
VOICE_TRIGGER_UZ = os.getenv("VOICE_TRIGGER_UZ", "Salom bot").strip()
VOICE_TRIGGER_RU = os.getenv("VOICE_TRIGGER_RU", "Привет бот").strip()
VOICE_TRIGGER_EN = os.getenv("VOICE_TRIGGER_EN", "Hello bot").strip()

raw_timeout = os.getenv("CONFIRMATION_TIMEOUT_SECONDS", "300")
CONFIRMATION_TIMEOUT_SECONDS = int(raw_timeout) if raw_timeout.isdigit() else 300

raw_rate_limit = os.getenv("VOICE_RATE_LIMIT_PER_MINUTE", "10")
VOICE_RATE_LIMIT_PER_MINUTE = int(raw_rate_limit) if raw_rate_limit.isdigit() else 10

# Media & YouTube Data API
YOUTUBE_API_KEY = (os.getenv("YOUTUBE_API_KEY") or "").strip()
MEDIA_PROXY_URL = (os.getenv("MEDIA_PROXY_URL") or "").strip()

# PRINCE AI Web Dashboard (Telegram Mini App HTTPS URL)
PRINCE_DASHBOARD_URL = (
    os.getenv("PRINCE_DASHBOARD_URL") or "https://telegram-assistant.tailfb19db.ts.net"
).strip()
