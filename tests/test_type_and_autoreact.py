import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from telethon.tl import types

from handlers import auto_react, typewriter


def test_typewriter_frames_short_medium_long():
    frames_short = typewriter.build_typewriter_frames("Salom, qalaysan?")
    assert len(frames_short) >= 3
    assert frames_short[0].endswith(typewriter.CURSOR)
    assert frames_short[-1] == "Salom, qalaysan?"

    long_txt = "Bu juda uzun matn " * 25
    frames_long = typewriter.build_typewriter_frames(long_txt)
    assert len(frames_long) <= typewriter.MAX_EDITS + 1
    assert frames_long[-1] == long_txt.strip()

    assert typewriter.build_typewriter_frames("") == []


def test_vanish_frames_and_regex():
    frames = typewriter.build_vanish_frames("Salom, qalaysan?")
    assert len(frames) >= 3
    assert frames[-1] == typewriter.CURSOR
    assert len(frames[0]) > len(frames[-1])
    assert typewriter.build_vanish_frames("") == []

    v_pat = re.compile(r"^/vanish(?:\s+([\s\S]+))?$")
    assert v_pat.match("/vanish")
    assert v_pat.match("/vanish Sirli xabar")
    assert not v_pat.match("/vanishing")


def test_type_and_autoreact_regex_anchors():
    t_pat = re.compile(r"^/type(?:\s+([\s\S]+))?$")
    assert t_pat.match("/type Salom")
    assert t_pat.match("/type")
    assert not t_pat.match("/typescript")

    ar_pat = re.compile(r"^/autoreact(?:\s+(.*))?$")
    assert ar_pat.match("/autoreact")
    assert ar_pat.match("/autoreact add @kanal 🔥")
    assert not ar_pat.match("/autoreaction")


@pytest.mark.asyncio
async def test_autoreact_rejects_disallowed_channel_emoji_and_suggests_alternatives(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_ar.db")
    monkeypatch.setattr(auto_react, "DB_PATH", temp_db)
    await auto_react.init_auto_react_db()

    # Mock channel that ONLY allows 🔥 and 👍
    channel = types.Channel(
        id=123456789,
        title="Test Channel",
        photo=types.ChatPhotoEmpty(),
        date=0,
        username="test_chan",
        broadcast=True,
    )
    full_resp = SimpleNamespace(
        full_chat=SimpleNamespace(
            available_reactions=types.ChatReactionsSome(
                reactions=[
                    types.ReactionEmoji(emoticon="🔥"),
                    types.ReactionEmoji(emoticon="👍"),
                ]
            )
        )
    )
    fake_client = AsyncMock(return_value=full_resp)

    # 1. Disallowed emoji ❤️ must be rejected with suggestions 🔥, 👍
    ok, msg, suggested = await auto_react.validate_and_add_rule(fake_client, channel, "❤️")
    assert ok is False
    assert "ruxsat yo'q" in msg
    assert suggested == ["🔥", "👍"]
    assert auto_react.get_auto_react_summary()["total_rules"] == 0

    # 2. Allowed emoji 🔥 must succeed and save to DB
    ok2, msg2, suggested2 = await auto_react.validate_and_add_rule(fake_client, channel, "🔥")
    assert ok2 is True
    assert suggested2 == []
    summary = auto_react.get_auto_react_summary()
    assert summary["total_rules"] == 1
    assert summary["active_rules"] == 1
    assert summary["rules"][0]["emoji"] == "🔥"
    from telethon.utils import get_peer_id
    expected_pid = get_peer_id(channel)
    assert summary["rules"][0]["chat_id"] == expected_pid

    # 3. Toggle & delete
    new_st = await auto_react.toggle_auto_react_rule(expected_pid)
    assert new_st is False
    assert await auto_react.delete_auto_react_rule(expected_pid) is True
    assert auto_react.get_auto_react_summary()["total_rules"] == 0
