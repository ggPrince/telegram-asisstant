import asyncio
import re
from pathlib import Path
import pytest

from services.media_downloader.detector import (
    detect_platform,
    extract_url,
    validate_public_url,
)
from services.media_downloader.manager import DownloadManager, _friendly_error_message
from services.media_downloader.models import DownloadError, Platform
from services.notification_bot_router import NotificationBotRouter
from services.yandex_music_service import (
    YandexTrackMeta,
    build_track_card_html,
    build_track_inline_keyboard,
    extract_yandex_music_url,
    format_duration,
    parse_yandex_music_url,
)
from handlers.status import HELP_TEXT, split_help_chunks


# --- 1. URL Detector & SSRF Protection Tests ---

def test_extract_url_from_mixed_text():
    assert extract_url("Ko'r buni https://www.instagram.com/p/C12345/?igsh=abc!") == "https://www.instagram.com/p/C12345/?igsh=abc"
    assert extract_url("Salom, havola yo'q") is None


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8080/test",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/secret",
        "http://192.168.1.1/",
        "ftp://example.com/file.mp4",
        "file:///etc/passwd",
        "",
    ],
)
def test_validate_public_url_blocks_ssrf(bad_url):
    with pytest.raises(DownloadError):
        validate_public_url(bad_url)


@pytest.mark.parametrize(
    "url,expected_platform,expected_hint",
    [
        ("https://www.instagram.com/reel/ABC123/", Platform.INSTAGRAM, "reel"),
        ("https://instagram.com/p/XYZ789/", Platform.INSTAGRAM, "post_or_carousel"),
        ("https://www.tiktok.com/@user/video/7321000000", Platform.TIKTOK, "video"),
        ("https://www.tiktok.com/@user/photo/7321000000", Platform.TIKTOK, "slideshow"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", Platform.YOUTUBE, "video"),
        ("https://youtube.com/shorts/abcdefghijk", Platform.YOUTUBE, "shorts"),
        ("https://youtu.be/dQw4w9WgXcQ", Platform.YOUTUBE, "video"),
        ("https://www.pinterest.com/pin/123456789/", Platform.PINTEREST, "pin"),
        ("https://pin.it/abc123", Platform.PINTEREST, "pin"),
        ("https://x.com/elonmusk/status/1234567890", Platform.TWITTER, "tweet"),
        ("https://twitter.com/user/status/9876543210", Platform.TWITTER, "tweet"),
        ("https://www.reddit.com/r/python/comments/abc123/title/", Platform.REDDIT, "post"),
        ("https://soundcloud.com/artist/track", Platform.SOUNDCLOUD, "audio"),
        ("https://vimeo.com/123456789", Platform.VIMEO, "video"),
        ("https://www.facebook.com/reel/123456789", Platform.FACEBOOK, "video"),
    ],
)
def test_detect_platform(url, expected_platform, expected_hint):
    plat, hint = detect_platform(url)
    assert plat == expected_platform
    assert hint == expected_hint


def test_engine_selection_order():
    mgr = DownloadManager()
    assert [e.name for e in mgr.select_engines(Platform.INSTAGRAM, "post_or_carousel", False)] == ["gallery-dl", "yt-dlp"]
    assert [e.name for e in mgr.select_engines(Platform.INSTAGRAM, "reel", False)] == ["yt-dlp", "gallery-dl"]
    assert [e.name for e in mgr.select_engines(Platform.PINTEREST, "pin", False)] == ["gallery-dl", "yt-dlp"]
    assert [e.name for e in mgr.select_engines(Platform.TWITTER, "tweet", False)] == ["gallery-dl", "yt-dlp"]
    assert [e.name for e in mgr.select_engines(Platform.YOUTUBE, "video", False)] == ["yt-dlp", "gallery-dl"]
    assert [e.name for e in mgr.select_engines(Platform.TIKTOK, "slideshow", False)] == ["gallery-dl", "yt-dlp"]
    assert [e.name for e in mgr.select_engines(Platform.YOUTUBE, "video", True)] == ["yt-dlp"]


def test_friendly_error_messages():
    assert "private" in _friendly_error_message(Platform.INSTAGRAM, ["HTTP 401 login_required"]).lower()
    assert "drm" in _friendly_error_message(Platform.YOUTUBE, ["DRM protected content"]).lower()
    assert "timeout" in _friendly_error_message(Platform.TIKTOK, ["Read timed out"]).lower() or "vaqti" in _friendly_error_message(Platform.TIKTOK, ["Read timed out"]).lower()


# --- 2. Yandex Music Parser & Formatter Tests ---

def test_extract_and_parse_yandex_urls():
    share_text = "Tinglang: https://music.yandex.uz/album/12345/track/67890?utm_source=web!"
    u = extract_yandex_music_url(share_text)
    assert u == "https://music.yandex.uz/album/12345/track/67890?utm_source=web"
    p = parse_yandex_music_url(u)
    assert p.kind == "track"
    assert p.album_id == "12345"
    assert p.track_id == "67890"

    p2 = parse_yandex_music_url("https://music.yandex.ru/track/999999")
    assert p2.kind == "track" and p2.track_id == "999999" and p2.album_id is None

    p3 = parse_yandex_music_url("https://music.yandex.com/album/55555")
    assert p3.kind == "album" and p3.album_id == "55555"

    p4 = parse_yandex_music_url("https://music.yandex.ru/users/alice/playlists/1003")
    assert p4.kind == "playlist" and p4.playlist_owner == "alice" and p4.playlist_kind == "1003"

    p5 = parse_yandex_music_url("https://music.yandex.ru/playlists/lk.abc-123-def")
    assert p5.kind == "playlist" and p5.playlist_uuid == "lk.abc-123-def"


def test_yandex_track_card_and_keyboard():
    track = YandexTrackMeta(
        title="Test <Song> & Mix",
        artists="Artist A, Artist B",
        album="Great Album",
        year=2025,
        duration_sec=215,
        source_url="https://music.yandex.ru/album/1/track/2",
        platform_links={
            "yandex": "https://music.yandex.ru/album/1/track/2",
            "spotify": "https://open.spotify.com/track/xyz",
            "youtubeMusic": "https://music.youtube.com/watch?v=abc",
        },
    )
    assert format_duration(215) == "3:35"
    card = build_track_card_html(track, has_preview=False)
    assert "&lt;Song&gt; &amp; Mix" in card
    assert "3:35" in card
    kb = build_track_inline_keyboard(track)
    assert kb and "inline_keyboard" in kb
    assert len(kb["inline_keyboard"]) == 2  # 3 buttons -> 2 rows


# --- 3. Notification Bot Router Tests ---

@pytest.mark.asyncio
async def test_notification_bot_router_auth_and_dispatch(monkeypatch):
    import config as cfg
    monkeypatch.setattr(cfg, "NOTIFICATION_CHAT_ID", "111222")
    monkeypatch.setattr(cfg, "OWNER_ID", 111222)

    router = NotificationBotRouter()
    seen = []

    async def cb_handler(cq):
        seen.append(("cb", cq["data"]))

    async def msg_handler(msg):
        seen.append(("msg", msg["text"]))

    router.register_callback("del_dl_", cb_handler)
    router.register_message_handler(lambda m: "music.yandex" in (m.get("text") or ""), msg_handler, "ym")

    # Unauthorized update must be dropped
    await router.dispatch_update({
        "update_id": 1,
        "message": {"chat": {"id": 999999}, "from": {"id": 999999}, "text": "https://music.yandex.ru/track/1"},
    })
    # Authorized callback
    await router.dispatch_update({
        "update_id": 2,
        "callback_query": {"id": "cq1", "data": "del_dl_42", "from": {"id": 111222}, "message": {"chat": {"id": 111222}}},
    })
    # Authorized Yandex message
    await router.dispatch_update({
        "update_id": 3,
        "message": {"chat": {"id": 111222}, "from": {"id": 111222}, "text": "https://music.yandex.ru/track/1"},
    })
    await asyncio.sleep(0.05)

    assert ("cb", "del_dl_42") in seen
    assert ("msg", "https://music.yandex.ru/track/1") in seen
    assert len(seen) == 2


# --- 4. Regression Tests (Command Anchors, /all Conflict, HELP_TEXT Chunking) ---

def test_help_text_chunking_under_telegram_limit():
    chunks = split_help_chunks(HELP_TEXT)
    assert len(chunks) >= 2
    for ch in chunks:
        assert len(ch) <= 4096


def test_command_regex_anchors_and_no_all_conflict():
    dl_pat = re.compile(r"^/(dl|mp3)(?:\s+(.*))?$")
    assert dl_pat.match("/dl https://example.com")
    assert dl_pat.match("/mp3 https://example.com")
    assert dl_pat.match("/dl")
    assert not dl_pat.match("/dlink https://example.com")
    assert not dl_pat.match("/mp3player")

    music_pat = re.compile(r"^/music(?:\s+(.*))?$")
    assert music_pat.match("/music https://music.yandex.ru/track/1")
    assert music_pat.match("/music Konsta")
    assert not music_pat.match("/musicbot")

    status_src = Path("/home/ubuntu/mybot/handlers/status.py").read_text(encoding="utf-8")
    assert '"/all"' not in status_src
    study_src = Path("/home/ubuntu/mybot/handlers/study.py").read_text(encoding="utf-8")
    assert "getUpdates" not in study_src  # Must be centralized in notification_bot_router!
