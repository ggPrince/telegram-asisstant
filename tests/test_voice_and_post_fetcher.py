import asyncio
import os
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from handlers import post_fetcher, voice_converter


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0:55", 55.0),
        ("1:10", 70.0),
        ("00:01:10", 70.0),
        ("1:02:03", 3723.0),
        ("45", 45.0),
        ("0:55.5", 55.5),
    ],
)
def test_parse_timestamp_seconds(raw, expected):
    assert voice_converter.parse_timestamp_seconds(raw) == expected


@pytest.mark.parametrize("bad", ["", "-5", "1:75", "abc", "1:2:3:4"])
def test_parse_timestamp_invalid(bad):
    assert voice_converter.parse_timestamp_seconds(bad) is None


def test_parse_tovoice_range():
    assert voice_converter.parse_tovoice_range("") == (None, None, "")
    assert voice_converter.parse_tovoice_range("0:55 1:10") == (55.0, 70.0, "")
    assert voice_converter.parse_tovoice_range("0:55 - 1:10") == (55.0, 70.0, "")
    assert voice_converter.parse_tovoice_range("0:55") == (55.0, None, "")
    # end <= start must return error
    _, _, err = voice_converter.parse_tovoice_range("1:10 0:55")
    assert err != ""


@pytest.mark.asyncio
async def test_tovoice_real_ffmpeg_trim_and_waveform(tmp_path):
    """Real ffmpeg bilan 5 soniyalik sinov ohangini yaratib, 1s..3s oralig'ini OGG Opus voice + waveform ga o'giradi."""
    src_wav = str(tmp_path / "tone.wav")
    out_ogg = str(tmp_path / "voice.ogg")

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=5", src_wav,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    assert os.path.isfile(src_wav)

    ok, err = await voice_converter.convert_to_voice_ogg(src_wav, out_ogg, start_sec=1.0, end_sec=3.0)
    assert ok is True, err
    assert os.path.isfile(out_ogg)
    dur = await voice_converter.probe_duration_seconds(out_ogg)
    assert dur in (1, 2, 3)

    wf = await voice_converter.generate_waveform_bytes(out_ogg)
    assert len(wf) == 63  # 100 * 5 bits = 500 bits = 63 bytes


def test_parse_tg_post_link():
    p1 = post_fetcher.parse_tg_post_link("https://t.me/c/1234567890/45")
    assert p1 and p1.is_private and p1.peer == -1001234567890 and p1.msg_id == 45 and not p1.single_only

    p2 = post_fetcher.parse_tg_post_link("https://t.me/c/1234567890/12/99?single")
    assert p2 and p2.is_private and p2.peer == -1001234567890 and p2.msg_id == 99 and p2.single_only

    p3 = post_fetcher.parse_tg_post_link("https://t.me/Stride_Ai/120")
    assert p3 and not p3.is_private and p3.peer == "Stride_Ai" and p3.msg_id == 120

    assert post_fetcher.parse_tg_post_link("https://t.me/+invitehash") is None


@pytest.mark.asyncio
async def test_post_fetcher_respects_noforwards_and_copies_allowed_post():
    # 1. Protected channel (noforwards=True) MUST be rejected
    protected_chan = SimpleNamespace(id=1, title="Protected Chan", noforwards=True)
    fake_client = AsyncMock()
    fake_client.get_entity = AsyncMock(return_value=protected_chan)

    ok, msg = await post_fetcher.fetch_and_deliver_post(fake_client, "https://t.me/c/1234567890/10")
    assert ok is False
    assert "noforwards" in msg
    fake_client.send_message.assert_not_called()

    # 2. Allowed private channel (noforwards=False) copies preserving exact media type (video_note)
    open_chan = SimpleNamespace(id=2, title="My Private Archive", noforwards=False)
    sample_msg = SimpleNamespace(
        id=10,
        noforwards=False,
        grouped_id=None,
        media=SimpleNamespace(ttl_seconds=None),
        video_note=True,
        voice=None,
        video=None,
        photo=None,
        audio=None,
        sticker=None,
        gif=None,
        document=None,
    )
    fake_client2 = AsyncMock()
    fake_client2.get_entity = AsyncMock(return_value=open_chan)
    fake_client2.get_messages = AsyncMock(return_value=sample_msg)

    ok2, msg2 = await post_fetcher.fetch_and_deliver_post(fake_client2, "https://t.me/c/1234567890/10", dest_chat="me")
    assert ok2 is True
    assert "Video xabar" in msg2
    fake_client2.send_message.assert_awaited_once_with("me", sample_msg)


def test_tovoice_and_getpost_regex():
    assert re.match(r"^/tovoice(?:\s+(.*))?$", "/tovoice 0:55 1:10")
    assert not re.match(r"^/tovoice(?:\s+(.*))?$", "/tovoicememo")
    assert re.match(r"^/(?:getpost|getmedia|copy)(?:\s+(.*))?$", "/getpost https://t.me/c/123/4")
    assert not re.match(r"^/(?:getpost|getmedia|copy)(?:\s+(.*))?$", "/copyright")
