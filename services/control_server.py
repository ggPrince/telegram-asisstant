"""
PRINCE AI <-> Telegram Userbot Internal Control Server (127.0.0.1:8105).
Protected by X-Service-Token (matches PRINCE_SERVICE_TOKEN).
Allows Web Dashboard to read/toggle userbot modules and allows Core Automation Engine
to deliver Telegram notifications cleanly via @PrinceNotification_bot.
"""
import hmac
import logging
import os
import time
from typing import Any

from aiohttp import web

from handlers.always_online import (
    get_always_online_telemetry,
    is_always_online_enabled,
    set_always_online_status,
)
from handlers.auto_react import get_auto_react_summary, set_global_auto_react
from handlers.auto_reply import get_auto_reply_info, set_auto_reply_enabled
from handlers.contact_mutual import (
    get_meta as get_contact_meta,
    init_contact_mutual_db,
    set_meta as set_contact_meta,
)
from handlers.fake_action import get_active_sessions_snapshot
from handlers.live_bio import is_live_bio_enabled, set_live_bio_enabled
from handlers.status import START_TIME
from handlers.tempmail import get_tempmail_summary
from services.notification_service import Priority, notification_service

logger = logging.getLogger("ControlServer")

_client_ref = None
_runner: web.AppRunner | None = None


def _expected_token() -> str:
    return os.getenv("PRINCE_SERVICE_TOKEN", "").strip()


def _authorized(request: web.Request) -> bool:
    expected = _expected_token()
    provided = request.headers.get("X-Service-Token", "").strip()
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided, expected)


async def collect_userbot_status() -> dict[str, Any]:
    online_on = await is_always_online_enabled()
    online_tel = get_always_online_telemetry()
    ar_info = get_auto_reply_info()
    cw_enabled = (await get_contact_meta("enabled", "1")) == "1"
    lb_enabled = await is_live_bio_enabled()
    react_sum = get_auto_react_summary()
    tm_sum = await get_tempmail_summary()
    fake_active = get_active_sessions_snapshot()

    return {
        "connected": bool(_client_ref and _client_ref.is_connected()),
        "uptime_seconds": int(time.time() - START_TIME),
        "modules": {
            "always_online": {
                "enabled": online_on,
                "last_ping_ago_sec": online_tel.get("last_ping_ago_sec"),
            },
            "auto_reply": {
                "enabled": bool(ar_info.get("enabled")),
                "message": str(ar_info.get("message", ""))[:120],
            },
            "live_bio": {"enabled": lb_enabled},
            "contact_watch": {"enabled": cw_enabled},
            "auto_react": {
                "enabled": bool(react_sum.get("global_enabled")),
                "active_rules": int(react_sum.get("active_rules", 0)),
                "total_rules": int(react_sum.get("total_rules", 0)),
            },
            "fake_action": {"active_count": len(fake_active)},
            "tempmail": {
                "active": bool(tm_sum.get("active")),
                "address": tm_sum.get("address") or "",
                "received_count": int(tm_sum.get("received_count", 0)),
            },
        },
    }


async def handle_status(request: web.Request) -> web.Response:
    if not _authorized(request):
        return web.json_response({"detail": "Unauthorized"}, status=401)
    data = await collect_userbot_status()
    return web.json_response(data)


async def handle_toggle(request: web.Request) -> web.Response:
    if not _authorized(request):
        return web.json_response({"detail": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"detail": "Invalid JSON"}, status=400)

    feature = str(body.get("feature", "")).strip()
    enabled = bool(body.get("enabled"))

    if feature == "always_online":
        await set_always_online_status(enabled)
    elif feature == "auto_reply":
        await set_auto_reply_enabled(enabled)
    elif feature == "live_bio":
        await set_live_bio_enabled(enabled)
    elif feature == "contact_watch":
        await init_contact_mutual_db()
        await set_contact_meta("enabled", "1" if enabled else "0")
    elif feature == "auto_react":
        await set_global_auto_react(enabled)
    else:
        return web.json_response({"detail": f"Unknown feature: {feature}"}, status=400)

    status_data = await collect_userbot_status()
    return web.json_response({"ok": True, "feature": feature, "enabled": enabled, "status": status_data})


async def handle_notify(request: web.Request) -> web.Response:
    if not _authorized(request):
        return web.json_response({"detail": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"detail": "Invalid JSON"}, status=400)

    title = str(body.get("title") or "PRINCE AI Xabarnoma")[:120]
    message = str(body.get("body") or body.get("message") or "").strip()
    event_type = str(body.get("event_type") or "prince_automation")[:40]
    prio_str = str(body.get("priority") or "NORMAL").upper()
    prio = Priority.HIGH if prio_str == "HIGH" else Priority.NORMAL

    if not message:
        return web.json_response({"detail": "Empty message"}, status=400)

    await notification_service.send_event(
        event_type=event_type,
        title=title,
        details={"Xabar": message[:900]},
        priority=prio,
    )
    return web.json_response({"ok": True})


def create_control_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/internal/status", handle_status)
    app.router.add_post("/internal/toggle", handle_toggle)
    app.router.add_post("/internal/notify", handle_notify)
    return app


async def start_control_server(client, host: str = "127.0.0.1", port: int = 8105) -> None:
    global _client_ref, _runner
    _client_ref = client
    if not _expected_token():
        logger.info("ControlServer o'tkazib yuborildi (PRINCE_SERVICE_TOKEN yo'q).")
        return
    try:
        app = create_control_app()
        _runner = web.AppRunner(app, access_log=None)
        await _runner.setup()
        site = web.TCPSite(_runner, host=host, port=port)
        await site.start()
        logger.info("PRINCE Internal Control Server tinglamoqda: http://%s:%d", host, port)
    except Exception as exc:
        logger.warning("ControlServer ishga tushmadi (%s:%d): %s", host, port, exc)
