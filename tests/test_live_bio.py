import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from handlers import live_bio


def test_strip_and_format_live_bio():
    assert live_bio.strip_time_suffix("Python Dev | 07:05") == "Python Dev"
    assert live_bio.strip_time_suffix("Python Dev | 07:05 | 07:06") == "Python Dev | 07:05"
    assert live_bio.format_live_bio("Python Dev", "07:10") == "Python Dev | 07:10"
    assert live_bio.format_live_bio("", "07:10") == "| 07:10"

    # 70-character standard Telegram bio limit must never be exceeded
    long_bio = "A" * 80
    out = live_bio.format_live_bio(long_bio, "07:10", max_len=70)
    assert len(out) <= 70
    assert out.endswith(" | 07:10")


@pytest.mark.asyncio
async def test_live_bio_enable_preserves_and_restores_bio(monkeypatch, tmp_path):
    temp_db = str(tmp_path / "test_lb.db")
    monkeypatch.setattr(live_bio, "DB_PATH", temp_db)
    monkeypatch.setattr(live_bio, "_last_written_bio", None)
    monkeypatch.setattr(live_bio, "_is_premium", False)

    calls = []

    async def fake_call(req):
        calls.append(req)
        if type(req).__name__ == "GetFullUserRequest":
            return SimpleNamespace(full_user=SimpleNamespace(about="Backend Engineer"))
        return True

    fake_client = AsyncMock(side_effect=fake_call)
    fake_client.is_connected = lambda: True
    monkeypatch.setattr(live_bio, "_client_ref", fake_client)

    res_on = await live_bio.set_live_bio_enabled(True)
    assert res_on["enabled"] is True
    assert res_on["base_bio"] == "Backend Engineer"

    update_reqs = [c for c in calls if type(c).__name__ == "UpdateProfileRequest"]
    assert len(update_reqs) == 1
    assert re.match(r"^Backend Engineer \| \d{2}:\d{2}$", update_reqs[0].about)

    res_off = await live_bio.set_live_bio_enabled(False)
    assert res_off["enabled"] is False
    update_reqs2 = [c for c in calls if type(c).__name__ == "UpdateProfileRequest"]
    assert len(update_reqs2) == 2
    assert update_reqs2[1].about == "Backend Engineer"


def test_live_bio_regex():
    pat = re.compile(r"^/livebio(?:\s+(.*))?$")
    assert pat.match("/livebio")
    assert pat.match("/livebio on")
    assert pat.match("/livebio off")
    assert not pat.match("/livebiox")
