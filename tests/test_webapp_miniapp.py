"""Tests for @PrinceNotification_bot Dashboard Telegram Mini App & /internal/verify-webapp."""
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer
import pytest

import config
from handlers import notification_menu
from services import control_server

FAKE_BOT_TOKEN = "123456789:AAFakeNotifBotTokenForMiniAppUnitTest"


def _sign_init_data(token: str, user_id: int, *, auth_date: int | None = None) -> str:
    ts = int(time.time()) if auth_date is None else int(auth_date)
    fields = {
        "auth_date": str(ts),
        "user": json.dumps({"id": user_id, "first_name": "Prince", "username": "ggPrince"}, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(fields)


@pytest.mark.asyncio
async def test_control_server_verify_webapp_endpoint(monkeypatch):
    monkeypatch.setenv("PRINCE_SERVICE_TOKEN", "psvc_test_control_tok")
    monkeypatch.setattr(config, "NOTIFICATION_BOT_TOKEN", FAKE_BOT_TOKEN)

    app = control_server.create_control_app()
    async with TestClient(TestServer(app)) as client:
        # Missing service token -> 401
        r0 = await client.post("/internal/verify-webapp", json={"init_data": "abc"})
        assert r0.status == 401

        # Valid signed initData -> 200
        good = _sign_init_data(FAKE_BOT_TOKEN, 555666777)
        r1 = await client.post(
            "/internal/verify-webapp",
            headers={"X-Service-Token": "psvc_test_control_tok"},
            json={"init_data": good},
        )
        assert r1.status == 200
        data = await r1.json()
        assert data["valid"] is True and data["telegram_id"] == 555666777

        # Expired initData -> 401
        expired = _sign_init_data(FAKE_BOT_TOKEN, 555666777, auth_date=int(time.time()) - 900)
        r2 = await client.post(
            "/internal/verify-webapp",
            headers={"X-Service-Token": "psvc_test_control_tok"},
            json={"init_data": expired},
        )
        assert r2.status == 401


@pytest.mark.asyncio
async def test_dashboard_and_start_commands_include_webapp_button(monkeypatch):
    monkeypatch.setattr(config, "PRINCE_DASHBOARD_URL", "https://telegram-assistant.tailfb19db.ts.net")
    sent = []

    async def fake_send(chat_id, text, **kwargs):
        sent.append((chat_id, text, kwargs.get("reply_markup")))
        return True

    monkeypatch.setattr(notification_menu.notification_service, "send_message_to_chat", fake_send)

    await notification_menu.handle_dashboard_command({"chat": {"id": 999}, "message_id": 1})
    await notification_menu.handle_start_help_command({"chat": {"id": 999}, "message_id": 2})

    assert len(sent) == 2
    for _, _, kb in sent:
        buttons = [b for row in kb["inline_keyboard"] for b in row]
        assert any(
            b.get("web_app", {}).get("url") == "https://telegram-assistant.tailfb19db.ts.net"
            for b in buttons
        )
