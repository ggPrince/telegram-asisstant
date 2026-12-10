import asyncio
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import aiosqlite
from telethon import events
from telethon.errors import FloodWaitError
from telethon.tl.functions.account import UpdateProfileRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import InputUserSelf

import config
from database.connection import DB_PATH

logger = logging.getLogger("LiveBio")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

TIME_SUFFIX_RE = re.compile(r"\s*\|\s*\d{2}:\d{2}\s*$")
POLL_INTERVAL_SECONDS = 15

_client_ref = None
_is_premium: bool | None = None
_last_written_bio: str | None = None
_last_error: str = ""
_bio_lock = asyncio.Lock()


async def init_live_bio_db():
    """Live Bio sozlamalari jadvalini yaratadi (standart holat: o'chiq)."""
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS live_bio_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            await db.execute(
                "INSERT OR IGNORE INTO live_bio_settings (key, value) VALUES ('enabled', '0')"
            )
            await db.execute(
                "INSERT OR IGNORE INTO live_bio_settings (key, value) VALUES ('base_bio', '')"
            )
            await db.commit()
    except Exception as e:
        logger.error(f"LiveBio DB init xatosi: {e}")


async def _get_setting(key: str, default: str = "") -> str:
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            async with db.execute(
                "SELECT value FROM live_bio_settings WHERE key = ?", (key,)
            ) as cur:
                row = await cur.fetchone()
                return row[0] if row and row[0] is not None else default
    except Exception:
        return default


async def _set_setting(key: str, value: str):
    async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS live_bio_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )
        await db.execute(
            "INSERT OR REPLACE INTO live_bio_settings (key, value) VALUES (?, ?)",
            (key, value),
        )
        await db.commit()


def strip_time_suffix(bio: str) -> str:
    """Bio oxiridagi eski '| HH:MM' qismini tozalaydi."""
    return TIME_SUFFIX_RE.sub("", (bio or "")).strip()


def format_live_bio(base_bio: str, time_str: str, max_len: int = 70) -> str:
    """Asl bio oxiriga '| HH:MM' qo'shadi va Telegram bio limitidan oshirmaydi."""
    clean_base = strip_time_suffix(base_bio)
    if not clean_base:
        return f"| {time_str}"[:max_len]

    suffix = f" | {time_str}"
    allowed = max_len - len(suffix)
    if allowed <= 0:
        return f"| {time_str}"[:max_len]

    if len(clean_base) > allowed:
        if allowed >= 4:
            clean_base = clean_base[: allowed - 1].rstrip() + "…"
        else:
            clean_base = clean_base[:allowed].rstrip()
    return f"{clean_base}{suffix}"


async def is_live_bio_enabled() -> bool:
    return (await _get_setting("enabled", "0")) == "1"


async def _get_max_bio_len(client) -> int:
    global _is_premium
    if _is_premium is None and client is not None:
        try:
            me = await client.get_me()
            _is_premium = bool(getattr(me, "premium", False))
        except Exception:
            _is_premium = False
    return 140 if _is_premium else 70


async def _fetch_current_telegram_bio(client) -> str:
    """Telegram serveridan joriy profil bio matnini o'qiydi."""
    full = await client(GetFullUserRequest(InputUserSelf()))
    full_user = getattr(full, "full_user", None)
    return (getattr(full_user, "about", None) or "").strip()


async def _apply_bio_to_telegram(client, new_about: str) -> bool:
    global _last_written_bio, _last_error
    if client is None or not client.is_connected():
        return False
    if _last_written_bio == new_about:
        return True
    try:
        await client(UpdateProfileRequest(about=new_about))
        _last_written_bio = new_about
        _last_error = ""
        return True
    except FloodWaitError as fw:
        _last_error = f"FloodWait: {fw.seconds}s"
        logger.warning(f"LiveBio FloodWait: {fw.seconds}s")
        raise
    except Exception as e:
        _last_error = str(e)[:120]
        logger.warning(f"LiveBio UpdateProfile xatosi: {e}")
        return False


async def set_live_bio_enabled(enabled: bool) -> dict:
    """
    Live Bio rejimini yoqadi yoki o'chiradi.
    - Yoqilganda: joriy Telegram biosini o'qib bazaga saqlaydi va darhol '| HH:MM' qo'shadi.
    - O'chirilganda: saqlangan asl bioni darhol tiklaydi.
    """
    global _client_ref, _last_written_bio
    await init_live_bio_db()

    async with _bio_lock:
        if enabled:
            if _client_ref and _client_ref.is_connected():
                try:
                    current_tg_bio = await _fetch_current_telegram_bio(_client_ref)
                    base_bio = strip_time_suffix(current_tg_bio)
                    await _set_setting("base_bio", base_bio)
                except Exception as e:
                    logger.warning(f"LiveBio joriy bioni o'qishda xato: {e}")
                    base_bio = await _get_setting("base_bio", "")
            else:
                base_bio = await _get_setting("base_bio", "")

            await _set_setting("enabled", "1")
            _last_written_bio = None

            if _client_ref and _client_ref.is_connected():
                max_len = await _get_max_bio_len(_client_ref)
                now_str = datetime.now(TZ).strftime("%H:%M")
                formatted = format_live_bio(base_bio, now_str, max_len=max_len)
                try:
                    await _apply_bio_to_telegram(_client_ref, formatted)
                except FloodWaitError:
                    pass
            return {"enabled": True, "base_bio": base_bio}
        else:
            await _set_setting("enabled", "0")
            base_bio = await _get_setting("base_bio", "")
            _last_written_bio = None
            if _client_ref and _client_ref.is_connected():
                try:
                    await _apply_bio_to_telegram(_client_ref, base_bio)
                except FloodWaitError:
                    pass
            return {"enabled": False, "base_bio": base_bio}


async def get_live_bio_info() -> dict:
    enabled = await is_live_bio_enabled()
    base_bio = await _get_setting("base_bio", "")
    return {
        "enabled": enabled,
        "base_bio": base_bio,
        "last_error": _last_error,
    }


async def live_bio_loop(client):
    """Har daqiqa o'zgarganda biodagi '| HH:MM' vaqtini yangilab turuvchi fon jarayoni."""
    await asyncio.sleep(5)
    await init_live_bio_db()
    logger.info("Live Bio (Soat) fon jarayoni ishga tushirildi.")

    while True:
        sleep_for = POLL_INTERVAL_SECONDS
        try:
            if await is_live_bio_enabled() and client.is_connected():
                async with _bio_lock:
                    if await is_live_bio_enabled():
                        base_bio = await _get_setting("base_bio", "")
                        max_len = await _get_max_bio_len(client)
                        now_str = datetime.now(TZ).strftime("%H:%M")
                        target_bio = format_live_bio(base_bio, now_str, max_len=max_len)
                        if _last_written_bio != target_bio:
                            await _apply_bio_to_telegram(client, target_bio)
        except FloodWaitError as fw:
            sleep_for = max(POLL_INTERVAL_SECONDS, fw.seconds + 5)
        except Exception as e:
            logger.warning(f"LiveBio sikl xatosi: {e}")

        await asyncio.sleep(sleep_for)


def register_live_bio_handlers(client):
    """Live Bio fon jarayoni va /livebio buyrug'ini ulaydi."""
    global _client_ref
    _client_ref = client
    asyncio.create_task(live_bio_loop(client))

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/livebio(?:\s+(.*))?$"))
    async def live_bio_cmd_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        arg = (event.pattern_match.group(1) or "").strip().lower()

        if arg in ["on", "yoq", "1", "start", "enable"]:
            res = await set_live_bio_enabled(True)
            now_str = datetime.now(TZ).strftime("%H:%M")
            preview = format_live_bio(res["base_bio"], now_str, max_len=await _get_max_bio_len(client))
            await event.edit(
                "🕒 **JONLI BIO (SOAT) YOQILDI!**\n\n"
                f"📝 **Joriy ko'rinishi:** `{preview}`\n\n"
                "• Har daqiqada Toshkent vaqti avtomatik yangilanib turadi.\n"
                "• O'chirish (asl bioni qaytarish): `/livebio off`"
            )
        elif arg in ["off", "ochir", "0", "stop", "disable"]:
            res = await set_live_bio_enabled(False)
            restored = res["base_bio"] or "(bo'sh bio)"
            await event.edit(
                "⚪️ **Jonli Bio (Soat) o'chirildi.**\n\n"
                f"📝 **Asl bio tiklandi:** `{restored}`"
            )
        else:
            info = await get_live_bio_info()
            badge = "🟢 YOQIQ" if info["enabled"] else "⚪️ O'CHIQ"
            now_str = datetime.now(TZ).strftime("%H:%M")
            sample = format_live_bio(info["base_bio"], now_str)
            await event.edit(
                f"🕒 **JONLI BIO (SOAT) HOLATI:** {badge}\n\n"
                f"📝 **Asl bio:** `{info['base_bio'] or '(bo‘sh)'}`\n"
                f"👁 **Ko'rinish namunasi:** `{sample}`\n\n"
                "Buyruqlar:\n"
                "• `/livebio on` — Yoqish\n"
                "• `/livebio off` — O'chirish va asl bioni qaytarish"
            )
