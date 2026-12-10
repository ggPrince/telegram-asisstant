import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from handlers import fake_action


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("20", 20),
        ("45s", 45),
        ("10m", 600),
        ("30daq", 1800),
        ("1h", 3600),
        ("6h", 21600),
        ("6soat", 21600),
        ("1d", 86400),
        ("1kun", 86400),
        ("1h30m", 5400),
        ("2kun", 172800),
        ("999d", fake_action.MAX_DURATION_SECONDS),
        ("1s", fake_action.MIN_DURATION_SECONDS),
    ],
)
def test_parse_duration_seconds(raw, expected):
    assert fake_action.parse_duration_seconds(raw) == expected


@pytest.mark.parametrize("bad", ["", "abc", "-5h", "10x", "soat"])
def test_parse_duration_invalid(bad):
    assert fake_action.parse_duration_seconds(bad) is None


def test_parse_fake_command_args():
    assert fake_action._parse_fake_command_args("")[0] == "help"
    assert fake_action._parse_fake_command_args("list")[0] == "list"
    assert fake_action._parse_fake_command_args("stop all")[:2] == ("stop", "all")
    assert fake_action._parse_fake_command_args("@ali voice 6h") == ("start", "@ali", 21600, "voice")
    assert fake_action._parse_fake_command_args("@ali round 1 kun") == ("start", "@ali", 86400, "round")
    assert fake_action._parse_fake_command_args("Jasur Karimov typing 1soat") == ("start", "Jasur Karimov", 3600, "typing")
    assert fake_action._parse_fake_command_args("@ali unknown 1h")[0] == "error"


@pytest.mark.asyncio
async def test_fake_action_start_list_stop_lifecycle(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_fake.db")
    monkeypatch.setattr(fake_action, "DB_PATH", temp_db)
    monkeypatch.setattr(fake_action, "PULSE_INTERVAL_SECONDS", 0.05)

    sent_actions = []

    async def fake_call(req):
        sent_actions.append(type(req.action).__name__)
        return True

    fake_client = AsyncMock(side_effect=fake_call)
    fake_client.is_connected = lambda: True
    fake_client.get_input_entity = AsyncMock(return_value="peer_999")
    monkeypatch.setattr(fake_action, "_client_ref", fake_client)

    target = SimpleNamespace(id=999, first_name="Ali", last_name="Valiyev", username="ali_v")
    ok, msg = await fake_action.start_fake_action(target, "voice", 3600)
    assert ok is True
    assert "Ovoz yozmoqda" in msg

    await asyncio.sleep(0.12)
    snap = fake_action.get_active_sessions_snapshot()
    assert len(snap) == 1
    assert snap[0]["target_id"] == 999
    assert "SendMessageRecordAudioAction" in sent_actions

    panel_text, panel_kb = await fake_action.build_fake_panel_view()
    assert "Ali Valiyev" in panel_text
    assert any(b["callback_data"] == "fake:stop:999" for r in panel_kb["inline_keyboard"] for b in r)

    stopped, _ = await fake_action.stop_fake_action(999)
    assert stopped is True
    await asyncio.sleep(0.05)
    assert len(fake_action.get_active_sessions_snapshot()) == 0
    assert "SendMessageCancelAction" in sent_actions


def test_fake_regex_anchor():
    pat = re.compile(r"^/fake(?:\s+(.*))?$")
    assert pat.match("/fake")
    assert pat.match("/fake @ali voice 1h")
    assert not pat.match("/fakeuser")
