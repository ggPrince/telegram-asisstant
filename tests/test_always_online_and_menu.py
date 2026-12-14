import asyncio
import tempfile
from unittest.mock import AsyncMock
import pytest

from handlers import always_online, auto_reply, notification_menu
from services.notification_bot_router import NotificationBotRouter


@pytest.mark.asyncio
async def test_always_online_db_lifecycle_and_ping(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_ao.db")
    monkeypatch.setattr(always_online, "DB_PATH", temp_db)

    fake_client = AsyncMock()
    fake_client.is_connected = lambda: True
    fake_client.get_me = AsyncMock(return_value=type("Me", (), {"id": 12345})())
    monkeypatch.setattr(always_online, "_client_ref", fake_client)

    await always_online.init_always_online_db()
    assert await always_online.is_always_online_enabled() is True

    await always_online.set_always_online_status(False)
    assert await always_online.is_always_online_enabled() is False

    await always_online.set_always_online_status(True)
    assert await always_online.is_always_online_enabled() is True
    assert fake_client.await_count >= 1
    tel = always_online.get_always_online_telemetry()
    assert tel["ping_count"] >= 1
    assert tel["last_error"] == ""


@pytest.mark.asyncio
async def test_auto_reply_persistence(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_ar.db")
    monkeypatch.setattr(auto_reply, "DB_PATH", temp_db)

    await auto_reply.set_auto_reply_enabled(True, "Hozir darsdaman")
    info = auto_reply.get_auto_reply_info()
    assert info["enabled"] is True
    assert info["message"] == "Hozir darsdaman"

    # Reset in-memory state and reload from SQLite
    auto_reply.auto_reply_state["enabled"] = False
    auto_reply.auto_reply_state["message"] = ""
    await auto_reply._init_and_load_auto_reply()

    reloaded = auto_reply.get_auto_reply_info()
    assert reloaded["enabled"] is True
    assert reloaded["message"] == "Hozir darsdaman"

    await auto_reply.set_auto_reply_enabled(False)
    assert auto_reply.get_auto_reply_info()["enabled"] is False


@pytest.mark.asyncio
async def test_notification_menu_views_and_toggles(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_menu.db")
    monkeypatch.setattr(always_online, "DB_PATH", temp_db)
    monkeypatch.setattr(auto_reply, "DB_PATH", temp_db)
    monkeypatch.setattr(notification_menu, "DB_PATH", temp_db)

    import handlers.contact_mutual as cm
    monkeypatch.setattr(cm, "DB_PATH", temp_db)

    # Create required tables in temp DB
    await always_online.init_always_online_db()
    await cm.init_contact_mutual_db()
    import aiosqlite
    async with aiosqlite.connect(temp_db) as db:
        await db.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, user_id INTEGER, task TEXT, status TEXT)")
        await db.execute("CREATE TABLE study_deadlines (id INTEGER PRIMARY KEY, user_id INTEGER, subject TEXT, title TEXT, deadline_date TEXT, is_done INTEGER)")
        await db.execute("CREATE TABLE expenses (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL, category TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
        await db.commit()

    text, kb = await notification_menu._build_home_menu()
    assert "USERBOT BOSHQARUV PANELI" in text
    assert len(kb["inline_keyboard"]) == 12
    assert any(b.get("web_app", {}).get("url", "").startswith("https://") for row in kb["inline_keyboard"] for b in row)
    assert any(b.get("callback_data") == "menu:view:prince" for row in kb["inline_keyboard"] for b in row)

    for builder in (
        notification_menu._build_tasks_view,
        notification_menu._build_deadlines_view,
        notification_menu._build_expenses_view,
        notification_menu._build_server_view,
        notification_menu._build_stat_view,
    ):
        v_text, v_kb = await builder()
        assert len(v_text) > 20
        assert len(v_text) <= 4096
        assert any(btn["callback_data"] == "menu:home" for row in v_kb["inline_keyboard"] for btn in row)


def test_menu_command_matcher():
    assert notification_menu._cmd_matches({"text": "/menu"}, ("/menu", "/panel"))
    assert notification_menu._cmd_matches({"text": "/menu@PrinceNotification_bot"}, ("/menu", "/panel"))
    assert not notification_menu._cmd_matches({"text": "/menuextra"}, ("/menu", "/panel"))
    assert not notification_menu._cmd_matches({"text": "salom"}, ("/menu", "/panel"))
