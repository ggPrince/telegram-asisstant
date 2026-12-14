"""Phase 5 regression & migration tests for Telegram mybot -> PRINCE Core integration."""
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def test_no_deprecated_google_generativeai_imports_left():
    root = Path(__file__).resolve().parents[1]
    hits = []
    for py in root.rglob("*.py"):
        if ".git" in py.parts or ".pytest_cache" in py.parts or "venv" in py.parts:
            continue
        if py.name == "test_phase5_migration.py":
            continue
        txt = py.read_text(encoding="utf-8", errors="ignore")
        if "google.generativeai" in txt:
            hits.append(str(py.relative_to(root)))
    assert hits == [], f"Deprecated google.generativeai imports remain in: {hits}"
    assert not (root / "services" / "stat_service.py.bak").exists()


@pytest.mark.asyncio
async def test_chat_stat_vibe_prefers_prince_core(monkeypatch):
    from handlers import chat_stat

    fake_bridge = SimpleNamespace(
        is_ready=True,
        chat_quick=AsyncMock(return_value={"reply": "Do'stona va texnik suhbat."}),
    )
    monkeypatch.setattr(chat_stat, "get_prince_bridge", lambda: fake_bridge)
    vibe = await chat_stat.generate_chat_vibe("Siz", "Ali", ["Siz: Salom", "Ali: Yaxshi"])
    assert "Do'stona" in vibe
    fake_bridge.chat_quick.assert_awaited_once()


@pytest.mark.asyncio
async def test_gemini_agent_routes_general_queries_to_prince_core(monkeypatch):
    from services import gemini_agent

    fake_bridge = SimpleNamespace(
        is_ready=True,
        chat_quick=AsyncMock(return_value={"reply": "Vazifa yaratildi (Core)."}),
    )
    monkeypatch.setattr(gemini_agent, "get_prince_bridge", lambda: fake_bridge)
    ans = await gemini_agent.process_ai_query(None, "Bugungi vazifalarimni tartibla", source="voice")
    assert "Core" in ans
    fake_bridge.chat_quick.assert_awaited_once_with("Bugungi vazifalarimni tartibla")


@pytest.mark.asyncio
async def test_voice_confirmation_syncs_reminder_without_duplicate_local_send(tmp_path, monkeypatch):
    import aiosqlite
    from services.voice import confirmation_manager

    db_file = tmp_path / "test_voice.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """CREATE TABLE reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, chat_id INTEGER, message TEXT,
            remind_at TEXT, is_sent INTEGER, status TEXT, created_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE study_deadlines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, subject TEXT, title TEXT, deadline_date TEXT, is_done INTEGER DEFAULT 0
        )"""
    )
    conn.execute(
        """CREATE TABLE notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER, content TEXT
        )"""
    )
    conn.commit()
    conn.close()

    async def _fake_get_db():
        db = await aiosqlite.connect(db_file)
        db.row_factory = aiosqlite.Row
        return db

    fake_bridge = SimpleNamespace(
        is_ready=True,
        create_reminder=AsyncMock(return_value={"id": "rem-core-1", "status": "pending"}),
        create_task=AsyncMock(return_value={"id": "task-core-1"}),
        create_note=AsyncMock(return_value={"id": "note-core-1"}),
    )
    monkeypatch.setattr(confirmation_manager, "get_db", _fake_get_db)
    monkeypatch.setattr(confirmation_manager, "get_prince_bridge", lambda: fake_bridge)

    res_rem = await confirmation_manager.execute_confirmed_action(
        None, "REMINDER_CREATE", {"title": "Test dars", "date": "2027-01-10", "time": "09:00:00"}, 100
    )
    assert "Eslatma saqlandi" in res_rem
    fake_bridge.create_reminder.assert_awaited_once()

    # Verify SQLite marked is_sent=1 & status='SYNCED_CORE' so local loop will NOT double-send!
    chk = sqlite3.connect(db_file)
    row = chk.execute("SELECT is_sent, status FROM reminders LIMIT 1").fetchone()
    chk.close()
    assert row == (1, "SYNCED_CORE")

    # Deadline & Note voice confirmations also sync to Core
    res_dl = await confirmation_manager.execute_confirmed_action(
        None, "DEADLINE_CREATE", {"subject": "Fizika", "title": "Lab 1", "date": "2027-01-12"}, 100
    )
    assert "Deadline saqlandi" in res_dl
    fake_bridge.create_task.assert_awaited_once()

    res_note = await confirmation_manager.execute_confirmed_action(
        None, "NOTE_CREATE", {"title": "Ovozli qayd testi"}, 100
    )
    assert "Qayd saqlandi" in res_note
    fake_bridge.create_note.assert_awaited_once()


@pytest.mark.asyncio
async def test_study_deadline_helpers_sync_to_core(monkeypatch):
    from handlers import study

    fake_bridge = SimpleNamespace(
        is_ready=True,
        create_task=AsyncMock(return_value={"id": "t1"}),
        list_tasks=AsyncMock(return_value=[{"id": "t1", "title": "[Matematika] Nazorat"}]),
        update_task=AsyncMock(return_value={"id": "t1", "status": "done"}),
        delete_task=AsyncMock(return_value={"deleted": True}),
    )
    monkeypatch.setattr(study, "get_prince_bridge", lambda: fake_bridge)

    assert await study._sync_deadline_create("Matematika", "Nazorat", "2027-02-01") is True
    assert await study._sync_deadline_status("Matematika", "Nazorat", "done") is True
    assert await study._sync_deadline_status("Matematika", "Nazorat", "delete") is True
    fake_bridge.create_task.assert_awaited_once()
    fake_bridge.update_task.assert_awaited_once_with("t1", status="done")
    fake_bridge.delete_task.assert_awaited_once_with("t1")


def test_notification_menu_callback_replay_protection():
    from handlers import notification_menu

    notification_menu._PROCESSED_CONFIRM_CBS.clear()
    assert notification_menu._claim_prince_callback("conf-123") is True
    assert notification_menu._claim_prince_callback("conf-123") is False
    assert notification_menu._claim_prince_callback("conf-456") is True


@pytest.mark.asyncio
async def test_transcriber_uses_google_genai_sdk(tmp_path, monkeypatch):
    from services.voice import transcriber

    audio_file = tmp_path / "sample.ogg"
    audio_file.write_bytes(b"OggS" + b"\x00" * 32)

    captured = {}

    class _FakeModels:
        def generate_content(self, model, contents):
            captured["model"] = model
            captured["contents"] = contents
            return SimpleNamespace(text="Salom dunyo")

    class _FakeClient:
        def __init__(self, api_key):
            captured["api_key"] = api_key
            self.models = _FakeModels()

    monkeypatch.setattr(transcriber.genai, "Client", _FakeClient)
    monkeypatch.setattr(transcriber.key_pool, "keys", ["fake-key-1"])
    monkeypatch.setattr(transcriber.key_pool, "get_key", lambda: "fake-key-1")

    txt = await transcriber.transcribe_with_gemini(str(audio_file))
    assert txt == "Salom dunyo"
    assert captured["api_key"] == "fake-key-1"
    assert captured["model"] == "gemini-2.5-flash"
