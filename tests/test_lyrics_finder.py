import pytest

from services.lyrics_service import (
    LyricsService,
    clean_music_query,
    is_generic_name,
    parse_artist_title,
    split_lyrics_chunks,
    strip_lrc_timestamps,
)


def test_clean_music_query_and_parse():
    assert clean_music_query("Konsta - Bilmaydi (Official Video) @uzmusic.mp3") == "Konsta - Bilmaydi"
    assert parse_artist_title("Konsta - Bilmaydi [320kbps].mp3") == ("Konsta", "Bilmaydi")
    assert parse_artist_title("Adele Hello") == (None, None)
    assert is_generic_name("audio_12345") is True
    assert is_generic_name("Konsta") is False


def test_strip_lrc_timestamps():
    synced = "[00:01.20] Salom dunyo\n[00:05.00][00:06.10] Ikkinchi qator\n\n[00:10.50] Uchinchi"
    assert strip_lrc_timestamps(synced) == "Salom dunyo\nIkkinchi qator\n\nUchinchi"


def test_split_lyrics_chunks_respects_limit():
    header = "🎵 <b>Artist — Track</b>"
    long_text = "\n".join(f"Line number {i} <test> & more text here" for i in range(250))
    chunks = split_lyrics_chunks(header, long_text, max_len=900)
    assert len(chunks) > 2
    assert all(len(c) <= 900 for c in chunks)
    assert "&lt;test&gt; &amp;" in chunks[0]


@pytest.mark.asyncio
async def test_lyrics_service_lrclib_and_ovh_fallback(monkeypatch):
    svc = LyricsService()

    async def fake_get_json(url, params=None, timeout_sec=12.0):
        if "/api/get" in url and params and params.get("track_name") == "Bilmaydi":
            return {
                "artistName": "Konsta",
                "trackName": "Bilmaydi",
                "albumName": "Single",
                "duration": 195.4,
                "plainLyrics": "",
                "syncedLyrics": "[00:10.00] Hech kim bilmaydi\n[00:15.00] Yurakdagi so'zni",
            }
        if "lyrics.ovh" in url:
            return {"lyrics": "Hello from fallback\r\nLine 2"}
        return []

    monkeypatch.setattr(svc, "_get_json", fake_get_json)

    res1 = await svc.search(query="Konsta - Bilmaydi")
    assert res1 is not None
    assert res1.artist == "Konsta"
    assert res1.title == "Bilmaydi"
    assert "Hech kim bilmaydi" in res1.plain_lyrics
    assert "[00:10.00]" not in res1.plain_lyrics
    assert res1.synced_lyrics.startswith("[00:10.00]")

    res2 = await svc.search(artist="RareArtist", title="RareSong")
    assert res2 is not None
    assert res2.source == "lyrics.ovh"
    assert res2.plain_lyrics == "Hello from fallback\nLine 2"
