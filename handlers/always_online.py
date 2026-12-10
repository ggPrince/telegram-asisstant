import asyncio
import logging
import time
import aiosqlite
from telethon import events, functions, types
from telethon.errors import FloodWaitError
import config
from database.connection import DB_PATH

logger = logging.getLogger("AlwaysOnline")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

# Keepalive intervali (35s — Telegram ~300s offline taymeridan ancha tez)
KEEPALIVE_INTERVAL_SECONDS = 35
REACTIVE_COOLDOWN_SECONDS = 5.0

_client_ref = None
_me_id: int | None = None
_runtime_stats = {
    "last_ping_ts": 0.0,
    "last_error": "",
    "ping_count": 0,
    "reactive_rescues": 0,
    "last_reactive_ts": 0.0,
}


async def init_always_online_db():
    """Doimiy online sozlamalar jadvalini xavfsiz yaratadi."""
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS always_online_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            async with db.execute(
                "SELECT value FROM always_online_settings WHERE key = 'status'"
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    await db.execute(
                        "INSERT INTO always_online_settings (key, value) VALUES ('status', 'on')"
                    )
                    await db.commit()
    except Exception as e:
        logger.error(f"Always Online DB initsializatsiya xatosi: {e}")


async def is_always_online_enabled() -> bool:
    """Doimiy online yoqilgan yoki o'chirilganligini DB dan xavfsiz o'qiydi."""
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS always_online_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            async with db.execute(
                "SELECT value FROM always_online_settings WHERE key = 'status'"
            ) as cur:
                row = await cur.fetchone()
            if row:
                return row[0] == "on"
            return True
    except Exception as e:
        logger.warning(f"Always Online DB o'qish xatosi: {e}")
        return False


async def set_always_online_status(enabled: bool):
    """Doimiy online holatini DB ga yozadi va yoqilganda darhol Telegramga signal yuboradi."""
    val = "on" if enabled else "off"
    try:
        async with aiosqlite.connect(DB_PATH, timeout=15.0) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS always_online_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            await db.execute(
                """
                INSERT OR REPLACE INTO always_online_settings (key, value)
                VALUES ('status', ?)
                """,
                (val,),
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Always online sozlamasini saqlashda xatolik: {e}")

    if enabled:
        await ping_online_now(force=True)
    else:
        logger.info("Always Online rejimi o'chirildi.")


async def ping_online_now(force: bool = False) -> bool:
    """Telegram serveriga zudlik bilan UpdateStatusRequest(offline=False) yuboradi."""
    global _client_ref, _me_id
    if _client_ref is None:
        return False
    if not _client_ref.is_connected():
        _runtime_stats["last_error"] = "Telethon ulanmagan (reconnecting)"
        return False
    if not force:
        if not await is_always_online_enabled():
            return False

    try:
        if _me_id is None:
            me = await _client_ref.get_me()
            if me:
                _me_id = me.id
        await _client_ref(functions.account.UpdateStatusRequest(offline=False))
        _runtime_stats["last_ping_ts"] = time.time()
        _runtime_stats["ping_count"] += 1
        _runtime_stats["last_error"] = ""
        return True
    except FloodWaitError as fw:
        _runtime_stats["last_error"] = f"FloodWait: {fw.seconds}s"
        logger.warning(f"Always Online FloodWait: {fw.seconds}s")
        return False
    except Exception as e:
        _runtime_stats["last_error"] = str(e)[:120]
        logger.warning(f"Always Online yangilashda xatolik: {e}")
        return False


def get_always_online_telemetry() -> dict:
    """Boshqaruv paneli va /online status uchun jonli telemetriyani qaytaradi."""
    last_ts = _runtime_stats["last_ping_ts"]
    ago_sec = int(time.time() - last_ts) if last_ts > 0 else None
    return {
        "last_ping_ts": last_ts,
        "last_ping_ago_sec": ago_sec,
        "ping_count": _runtime_stats["ping_count"],
        "reactive_rescues": _runtime_stats["reactive_rescues"],
        "last_error": _runtime_stats["last_error"],
        "interval_sec": KEEPALIVE_INTERVAL_SECONDS,
    }


async def always_online_loop(client):
    """Telegramda foydalanuvchini uzluksiz online saqlab turuvchi fon sikli."""
    global _me_id
    logger.info(
        f"Always Online fon jarayoni ishga tushirildi (interval: {KEEPALIVE_INTERVAL_SECONDS}s)."
    )
    await init_always_online_db()

    try:
        me = await client.get_me()
        if me:
            _me_id = me.id
    except Exception:
        pass

    while True:
        sleep_for = KEEPALIVE_INTERVAL_SECONDS
        try:
            enabled = await is_always_online_enabled()
            if enabled:
                if client.is_connected():
                    try:
                        await client(functions.account.UpdateStatusRequest(offline=False))
                        _runtime_stats["last_ping_ts"] = time.time()
                        _runtime_stats["ping_count"] += 1
                        _runtime_stats["last_error"] = ""
                    except FloodWaitError as fw:
                        _runtime_stats["last_error"] = f"FloodWait: {fw.seconds}s"
                        logger.warning(f"Always Online FloodWait: {fw.seconds}s kutilmoqda")
                        sleep_for = max(KEEPALIVE_INTERVAL_SECONDS, fw.seconds + 5)
                else:
                    _runtime_stats["last_error"] = "Telegram ulanishi vaqtincha uzilgan"
        except Exception as e:
            _runtime_stats["last_error"] = str(e)[:120]
            logger.warning(f"Always Online sikl xatosi: {e}")

        await asyncio.sleep(sleep_for)


def register_always_online_handlers(client):
    """Doimiy online fon jarayoni, tezkor reaktiv himoya va /online buyrug'ini ulaydi."""
    global _client_ref
    _client_ref = client
    asyncio.create_task(always_online_loop(client))

    # Boshqa qurilma (telefon/kompyuter Telegram ilovasi yopilganda) offline=True yuborsa,
    # darhol qayta ONLINE holatga qaytaruvchi reaktiv kuzatuvchi
    @client.on(events.UserUpdate)
    async def reactive_online_guard(event):
        global _me_id
        try:
            if _me_id is None:
                me = await client.get_me()
                if me:
                    _me_id = me.id
            if _me_id is None or event.user_id != _me_id:
                return
            if isinstance(event.status, types.UserStatusOffline):
                now = time.time()
                if (now - _runtime_stats["last_reactive_ts"]) < REACTIVE_COOLDOWN_SECONDS:
                    return
                if not await is_always_online_enabled():
                    return
                _runtime_stats["last_reactive_ts"] = now
                await asyncio.sleep(1.5)
                ok = await ping_online_now(force=False)
                if ok:
                    _runtime_stats["reactive_rescues"] += 1
                    logger.info("AlwaysOnline: Boshqa qurilma offline qilgandan so'ng darhol Online tiklandi.")
        except Exception as e:
            logger.debug(f"Reactive online guard warning: {e}")

    @client.on(events.NewMessage(pattern=r"^/online(?:\s+(.*))?$"))
    async def online_cmd_handler(event):
        owner_id = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
        if event.sender_id != owner_id and not event.out:
            return

        arg = (event.pattern_match.group(1) or "").strip().lower()

        if arg in ["on", "yoq", "1", "start", "enable"]:
            await set_always_online_status(True)
            await event.reply(
                "🟢 **QAT'IY DOIMIY ONLINE REJIMI YOQILDI!**\n\n"
                "• Telegramdan chiqib ketsangiz ham (1.5 soniyada qayta tiklanadi);\n"
                "• Telefoningiz o'chiq bo'lsa ham;\n"
                "• Har 35 soniyada barqaror signal yuborilib, akkauntingiz **24/7 ONLINE** saqlanadi.\n\n"
                "To'xtatish uchun: `/online off`"
            )
        elif arg in ["off", "ochir", "0", "stop", "disable"]:
            await set_always_online_status(False)
            await event.reply(
                "⚪️ **Qat'iy doimiy online rejimi to'xtatildi.**\n\n"
                "Endi akkauntingiz Telegramning standart rejimida ishlaydi.\n\n"
                "Qayta yoqish uchun: `/online on`"
            )
        else:
            is_on = await is_always_online_enabled()
            tel = get_always_online_telemetry()
            status_badge = "🟢 YOQILGAN (24/7 ONLINE)" if is_on else "⚪️ O'CHIRILGAN (STANDART)"
            ago = tel["last_ping_ago_sec"]
            last_str = f"`{ago}s` oldin" if ago is not None else "Hali yuborilmagan"
            err_line = f"\n⚠️ **Oxirgi xato:** `{tel['last_error']}`" if tel["last_error"] else ""
            await event.reply(
                f"👤 **QAT'IY DOIMIY ONLINE STATUSI:**\n\n"
                f"• Joriy holat: **{status_badge}**\n"
                f"• Oxirgi signal: {last_str} (Jami: `{tel['ping_count']}`, Tiklashlar: `{tel['reactive_rescues']}`)"
                f"{err_line}\n\n"
                f"Buyruqlar:\n"
                f"• `/online on` — Doimiy onlineni yoqish\n"
                f"• `/online off` — Doimiy onlineni to'xtatish\n"
                f"• `/online status` — Holatni ko'rish"
            )
