import gzip
from pathlib import Path
import sqlite3
import time

import pytest

from scripts.backup_mybot import hot_backup_sqlite, prune_activity_db, prune_old_backups
from services.voice.confirmation_manager import parse_confirmation_reply
from services.voice.transcriber import GEMINI_AUDIO_MODELS


def test_transcriber_has_no_deprecated_models():
    assert "gemini-1.5-flash" not in GEMINI_AUDIO_MODELS
    assert "gemini-2.5-flash" in GEMINI_AUDIO_MODELS
    src = Path("services/voice/transcriber.py").read_text(encoding="utf-8")
    assert "qwen-2.5-32b" not in src


def test_quote_sticker_catches_guest_send_forbidden():
    src = Path("handlers/quote_sticker.py").read_text(encoding="utf-8")
    assert "ChatGuestSendForbiddenError" in src


def test_group_mention_breaks_on_channel_private():
    src = Path("handlers/group_mention.py").read_text(encoding="utf-8")
    assert "ChannelPrivateError" in src


def test_confirmation_reply_parser():
    assert parse_confirmation_reply("Ha, yubor") is True
    assert parse_confirmation_reply("yo'q, bekor qil") is False
    assert parse_confirmation_reply("balki keyin") is None


def test_hot_backup_and_activity_pruning(tmp_path):
    src_db = tmp_path / "assistant.db"
    con = sqlite3.connect(src_db)
    con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, content TEXT)")
    con.execute("INSERT INTO notes (content) VALUES ('prince ai test')")
    con.commit()
    con.close()

    bak_dir = tmp_path / "backups"
    dst_gz = bak_dir / "assistant_20261214_000001.db.gz"
    size = hot_backup_sqlite(src_db, dst_gz)
    assert size > 20
    assert (dst_gz.stat().st_mode & 0o777) == 0o600

    # Verify restored SQLite integrity
    restored = tmp_path / "restored.db"
    with gzip.open(dst_gz, "rb") as f_in:
        restored.write_bytes(f_in.read())
    rcon = sqlite3.connect(restored)
    assert rcon.execute("SELECT content FROM notes").fetchone()[0] == "prince ai test"
    rcon.close()

    # Retention test
    for i in range(5):
        (bak_dir / f"assistant_2026120{i}_000000.db.gz").write_bytes(b"x")
    removed = prune_old_backups(bak_dir, keep_last=3)
    assert removed == 3
    assert len(list(bak_dir.glob("assistant_*.db.gz"))) == 3

    # Activity DB 90-day pruning
    act_db = tmp_path / "activity.db"
    acon = sqlite3.connect(act_db)
    acon.execute("CREATE TABLE online_heartbeats (id INTEGER PRIMARY KEY, timestamp INTEGER)")
    acon.execute("CREATE TABLE message_activity (id INTEGER PRIMARY KEY, timestamp INTEGER)")
    now = int(time.time())
    old_ts = now - 100 * 86400
    acon.execute("INSERT INTO online_heartbeats (timestamp) VALUES (?), (?)", (old_ts, now))
    acon.execute("INSERT INTO message_activity (timestamp) VALUES (?), (?)", (old_ts, now))
    acon.commit()
    acon.close()

    res = prune_activity_db(act_db, retention_days=90)
    assert res == {"heartbeats_deleted": 1, "messages_deleted": 1}


def test_requirements_contains_core_runtime_packages():
    req = Path("requirements.txt").read_text(encoding="utf-8").lower()
    for pkg in ("groq", "edge-tts", "beautifulsoup4", "emoji", "fonttools", "numpy", "matplotlib"):
        assert pkg in req, f"{pkg} missing from requirements.txt"
