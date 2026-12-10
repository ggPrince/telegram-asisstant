import asyncio
import html
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote, urlparse

import aiohttp
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1
from mutagen.mp3 import MP3

import config
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service

logger = logging.getLogger("YandexMusicService")

YANDEX_URL_RE = re.compile(
    r"https?://(?:(?:www|m)\.)?music\.yandex\.(?:ru|uz|com|kz|by)/[^\s<>\"']+",
    re.IGNORECASE,
)

TRACK_ALBUM_RE = re.compile(r"/album/(\d+)/track/(\d+)")
TRACK_ONLY_RE = re.compile(r"/track/(\d+)")
ALBUM_ONLY_RE = re.compile(r"/album/(\d+)(?:/?$|\?)")
USER_PLAYLIST_RE = re.compile(r"/users/([^/?#]+)/playlists/(\d+)")
UUID_PLAYLIST_RE = re.compile(r"/playlists/([A-Za-z0-9._-]+)")

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

PLATFORM_LABELS = {
    "yandex": ("🟡 Yandex Music", 1),
    "youtubeMusic": ("🔴 YouTube Music", 2),
    "spotify": ("🟢 Spotify", 3),
    "appleMusic": ("🍎 Apple Music", 4),
    "deezer": ("🟣 Deezer", 5),
    "youtube": ("▶️ YouTube", 6),
    "soundcloud": ("🟠 SoundCloud", 7),
}


@dataclass
class ParsedYandexUrl:
    raw_url: str
    kind: str  # "track" | "album" | "playlist" | "unknown"
    track_id: Optional[str] = None
    album_id: Optional[str] = None
    playlist_owner: Optional[str] = None
    playlist_kind: Optional[str] = None
    playlist_uuid: Optional[str] = None


@dataclass
class YandexTrackMeta:
    title: str
    artists: str
    album: str = ""
    year: Optional[int] = None
    duration_sec: int = 0
    cover_url: str = ""
    source_url: str = ""
    track_id: Optional[str] = None
    album_id: Optional[str] = None
    preview_url: str = ""
    preview_source: str = ""
    platform_links: dict[str, str] = field(default_factory=dict)


@dataclass
class YandexCollectionMeta:
    kind: str  # "album" | "playlist"
    title: str
    owner_or_artist: str
    year: Optional[int] = None
    track_count: int = 0
    cover_url: str = ""
    source_url: str = ""
    tracks: list[YandexTrackMeta] = field(default_factory=list)


class YandexGeoBlockedError(Exception):
    """Yandex Music API server hududida HTTP 451 geo-cheklov qaytarganda."""


def extract_yandex_music_url(text: str) -> Optional[str]:
    """Matn ichidan birinchi Yandex Music URL'ini ajratib oladi."""
    if not text:
        return None
    m = YANDEX_URL_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,);!]>")


def parse_yandex_music_url(url: str) -> ParsedYandexUrl:
    """Yandex Music track, album yoki playlist havolasini aniq tahlil qiladi."""
    parsed = urlparse(url)
    path = parsed.path or ""

    m = TRACK_ALBUM_RE.search(path)
    if m:
        return ParsedYandexUrl(raw_url=url, kind="track", album_id=m.group(1), track_id=m.group(2))

    m = TRACK_ONLY_RE.search(path)
    if m:
        return ParsedYandexUrl(raw_url=url, kind="track", track_id=m.group(1))

    m = ALBUM_ONLY_RE.search(path)
    if m:
        return ParsedYandexUrl(raw_url=url, kind="album", album_id=m.group(1))

    m = USER_PLAYLIST_RE.search(path)
    if m:
        return ParsedYandexUrl(
            raw_url=url, kind="playlist", playlist_owner=m.group(1), playlist_kind=m.group(2)
        )

    m = UUID_PLAYLIST_RE.search(path)
    if m:
        return ParsedYandexUrl(raw_url=url, kind="playlist", playlist_uuid=m.group(1))

    return ParsedYandexUrl(raw_url=url, kind="unknown")


def format_duration(seconds: int) -> str:
    if not seconds or seconds <= 0:
        return "Noma'lum"
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _build_cover_url(cover_uri: Optional[str], size: str = "600x600") -> str:
    if not cover_uri:
        return ""
    if cover_uri.startswith("http://") or cover_uri.startswith("https://"):
        return cover_uri.replace("%%", size)
    return f"https://{cover_uri.replace('%%', size)}"


def _norm_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9а-яё]+", (text or "").lower()) if len(t) >= 2}


def _is_exact_catalog_match(
    want_artist: str,
    want_title: str,
    want_dur: int,
    cand_artist: str,
    cand_title: str,
    cand_dur: int,
) -> bool:
    """O'xshash nomli boshqa qo'shiqni adashtirib yubormaslik uchun qat'iy tekshiruv."""
    wt = _norm_tokens(want_title)
    ct = _norm_tokens(cand_title)
    wa = _norm_tokens(want_artist)
    ca = _norm_tokens(cand_artist)
    if not wt or not ct:
        return False

    # Title so'zlarining kamida 70% mos kelishi shart
    title_overlap = len(wt & ct) / max(1, len(wt))
    if title_overlap < 0.7:
        return False

    # Ijrochi nomi ham mos kelishi shart
    if wa and ca and not (wa & ca):
        return False

    # Remix/live/cover/karaoke filtr
    want_low = want_title.lower()
    cand_low = cand_title.lower()
    for bad in ("remix", "cover", "karaoke", "slowed", "nightcore", "tribute", "instrumental"):
        if bad in cand_low and bad not in want_low:
            return False

    # Davomiylik ma'lum bo'lsa, farqi <= 6 soniya
    if want_dur > 0 and cand_dur > 0 and abs(want_dur - cand_dur) > 6:
        return False

    return True


def _parse_artist_title_hint(hint_text: str) -> tuple[str, str]:
    """Telegram web preview yoki share matnidan 'Artist — Track' juftligini ajratadi."""
    if not hint_text:
        return "", ""
    cleaned = re.sub(r"\.\s*(Слушать|Listen).*$", "", hint_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[|•]\s*(Яндекс Музыка|Yandex Music).*$", "", cleaned, flags=re.IGNORECASE).strip()
    if "Яндекс Музыка" in cleaned and "собираем музыку" in cleaned:
        return "", ""
    for sep in (" — ", " – ", " - "):
        if sep in cleaned:
            a, t = cleaned.split(sep, 1)
            if a.strip() and t.strip():
                return a.strip(), t.strip()
    return "", ""


def _sync_fetch_yandex_public_api(parsed: ParsedYandexUrl):
    """
    yandex-music kutubxonasi orqali toksiz (anonim) ommaviy metama'lumotlarni olish.
    DRM yoki yopiq endpointlar chetlab o'tilmaydi — faqat ruxsat etilgan ommaviy metadata.
    """
    from yandex_music import Client
    from yandex_music.utils.request import Request

    proxy_url = getattr(config, "MEDIA_PROXY_URL", "") or None
    req = Request(proxy_url=proxy_url) if proxy_url else None
    try:
        ym = Client(request=req).init() if req else Client().init()
    except Exception as e:
        if "451" in str(e) or "Unavailable For Legal Reasons" in str(e):
            raise YandexGeoBlockedError(str(e))
        raise

    try:
        if parsed.kind == "track" and parsed.track_id:
            tid = f"{parsed.track_id}:{parsed.album_id}" if parsed.album_id else str(parsed.track_id)
            tracks = ym.tracks([tid])
            if not tracks:
                return None
            t = tracks[0]
            title = t.title or "Noma'lum trek"
            if getattr(t, "version", None):
                title = f"{title} ({t.version})"
            artists = ", ".join(a.name for a in (t.artists or []) if getattr(a, "name", None)) or "Noma'lum ijrochi"
            album_obj = t.albums[0] if getattr(t, "albums", None) else None
            album_title = getattr(album_obj, "title", "") or ""
            year = getattr(album_obj, "year", None)
            duration_sec = int((getattr(t, "duration_ms", 0) or 0) // 1000)
            cover_url = _build_cover_url(getattr(t, "cover_uri", None) or getattr(album_obj, "cover_uri", None))
            return YandexTrackMeta(
                title=title,
                artists=artists,
                album=album_title,
                year=year,
                duration_sec=duration_sec,
                cover_url=cover_url,
                source_url=parsed.raw_url,
                track_id=str(t.id),
                album_id=str(album_obj.id) if album_obj and getattr(album_obj, "id", None) else parsed.album_id,
            )

        if parsed.kind == "album" and parsed.album_id:
            alb = ym.albums_with_tracks(int(parsed.album_id))
            if not alb:
                return None
            artists = ", ".join(a.name for a in (alb.artists or []) if getattr(a, "name", None)) or "Noma'lum ijrochi"
            items: list[YandexTrackMeta] = []
            for vol in (getattr(alb, "volumes", None) or []):
                for t in vol:
                    t_title = t.title or "Trek"
                    if getattr(t, "version", None):
                        t_title = f"{t_title} ({t.version})"
                    t_artists = ", ".join(a.name for a in (t.artists or []) if getattr(a, "name", None)) or artists
                    items.append(
                        YandexTrackMeta(
                            title=t_title,
                            artists=t_artists,
                            album=alb.title or "",
                            year=getattr(alb, "year", None),
                            duration_sec=int((getattr(t, "duration_ms", 0) or 0) // 1000),
                            source_url=f"https://music.yandex.ru/album/{alb.id}/track/{t.id}",
                            track_id=str(t.id),
                            album_id=str(alb.id),
                        )
                    )
            return YandexCollectionMeta(
                kind="album",
                title=alb.title or "Albom",
                owner_or_artist=artists,
                year=getattr(alb, "year", None),
                track_count=getattr(alb, "track_count", len(items)) or len(items),
                cover_url=_build_cover_url(getattr(alb, "cover_uri", None)),
                source_url=parsed.raw_url,
                tracks=items,
            )

        if parsed.kind == "playlist":
            pl = None
            if parsed.playlist_owner and parsed.playlist_kind:
                pl = ym.users_playlists(int(parsed.playlist_kind), parsed.playlist_owner)
            elif parsed.playlist_uuid:
                try:
                    pl = ym.request.get(f"{ym.base_url}/playlist/{parsed.playlist_uuid}")
                except Exception:
                    pl = None
            if pl is None:
                return None

            if isinstance(pl, dict):
                title = pl.get("title", "Pleylist")
                owner = (pl.get("owner") or {}).get("name") or (pl.get("owner") or {}).get("login") or "Foydalanuvchi"
                raw_tracks = pl.get("tracks") or []
                items = []
                for entry in raw_tracks[:25]:
                    t = entry.get("track") if isinstance(entry, dict) else None
                    if not t:
                        continue
                    t_artists = ", ".join(a.get("name", "") for a in (t.get("artists") or []) if a.get("name")) or "Noma'lum"
                    alb_id = (t.get("albums") or [{}])[0].get("id")
                    t_id = t.get("id")
                    t_url = f"https://music.yandex.ru/album/{alb_id}/track/{t_id}" if (alb_id and t_id) else ""
                    items.append(
                        YandexTrackMeta(
                            title=t.get("title", "Trek"),
                            artists=t_artists,
                            duration_sec=int((t.get("durationMs") or 0) // 1000),
                            source_url=t_url,
                            track_id=str(t_id) if t_id else None,
                        )
                    )
                return YandexCollectionMeta(
                    kind="playlist",
                    title=title,
                    owner_or_artist=owner,
                    track_count=pl.get("trackCount", len(raw_tracks)),
                    cover_url=_build_cover_url((pl.get("cover") or {}).get("uri")),
                    source_url=parsed.raw_url,
                    tracks=items,
                )

            owner_obj = getattr(pl, "owner", None)
            owner = getattr(owner_obj, "name", None) or getattr(owner_obj, "login", None) or parsed.playlist_owner or "Foydalanuvchi"
            short_tracks = pl.fetch_tracks() if hasattr(pl, "fetch_tracks") else (getattr(pl, "tracks", None) or [])
            items = []
            for st in (short_tracks or [])[:25]:
                t = getattr(st, "track", None) or st
                if not t or not getattr(t, "title", None):
                    continue
                t_artists = ", ".join(a.name for a in (getattr(t, "artists", None) or []) if getattr(a, "name", None)) or "Noma'lum"
                albs = getattr(t, "albums", None) or []
                alb_id = albs[0].id if albs and getattr(albs[0], "id", None) else None
                t_url = f"https://music.yandex.ru/album/{alb_id}/track/{t.id}" if alb_id else f"https://music.yandex.ru/track/{t.id}"
                items.append(
                    YandexTrackMeta(
                        title=t.title,
                        artists=t_artists,
                        duration_sec=int((getattr(t, "duration_ms", 0) or 0) // 1000),
                        source_url=t_url,
                        track_id=str(t.id),
                    )
                )
            cover_obj = getattr(pl, "cover", None)
            cover_uri = getattr(cover_obj, "uri", None) if cover_obj else None
            return YandexCollectionMeta(
                kind="playlist",
                title=getattr(pl, "title", None) or "Pleylist",
                owner_or_artist=owner,
                track_count=getattr(pl, "track_count", len(short_tracks or [])) or len(items),
                cover_url=_build_cover_url(cover_uri),
                source_url=parsed.raw_url,
                tracks=items,
            )
    except YandexGeoBlockedError:
        raise
    except Exception as e:
        if "451" in str(e) or "Unavailable For Legal Reasons" in str(e):
            raise YandexGeoBlockedError(str(e))
        raise

    return None


async def enrich_via_deezer_public(track: YandexTrackMeta):
    """
    Deezer ommaviy katalog API'sidan qat'iy moslik bilan rasmiy havola, cover va 30s preview oladi.
    Bepul, kalitsiz, 100% qonuniy rasmiy API.
    """
    query = f"{track.artists} {track.title}".strip()
    if not query:
        return
    url = f"https://api.deezer.com/search?q={quote(query)}&limit=5"
    timeout = aiohttp.ClientTimeout(total=10.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=HTTP_HEADERS) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                for item in (data.get("data") or []):
                    cand_title = item.get("title") or ""
                    cand_artist = (item.get("artist") or {}).get("name") or ""
                    cand_dur = int(item.get("duration") or 0)
                    if not _is_exact_catalog_match(
                        track.artists, track.title, track.duration_sec, cand_artist, cand_title, cand_dur
                    ):
                        continue
                    if item.get("link"):
                        track.platform_links["deezer"] = item["link"]
                    if not track.preview_url and item.get("preview"):
                        track.preview_url = item["preview"]
                        track.preview_source = "Deezer rasmiy 30s preview"
                    if not track.duration_sec and cand_dur:
                        track.duration_sec = cand_dur
                    alb = item.get("album") or {}
                    if not track.album and alb.get("title"):
                        track.album = alb["title"]
                    if not track.cover_url:
                        track.cover_url = alb.get("cover_xl") or alb.get("cover_big") or ""
                    return
    except Exception as e:
        logger.debug(f"Deezer public lookup error: {e}")


async def enrich_via_itunes_public(track: YandexTrackMeta):
    """
    Apple Music / iTunes ommaviy Search API orqali qat'iy moslik bilan rasmiy Apple Music havolasi
    va 30s preview oladi. Bepul, kalitsiz, 100% qonuniy.
    """
    query = f"{track.artists} {track.title}".strip()
    if not query:
        return
    url = f"https://itunes.apple.com/search?term={quote(query)}&entity=song&limit=5"
    timeout = aiohttp.ClientTimeout(total=10.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=HTTP_HEADERS) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
                for item in (data.get("results") or []):
                    cand_title = item.get("trackName") or ""
                    cand_artist = item.get("artistName") or ""
                    cand_dur = int((item.get("trackTimeMillis") or 0) // 1000)
                    if not _is_exact_catalog_match(
                        track.artists, track.title, track.duration_sec, cand_artist, cand_title, cand_dur
                    ):
                        continue
                    if item.get("trackViewUrl"):
                        track.platform_links["appleMusic"] = item["trackViewUrl"]
                    if not track.preview_url and item.get("previewUrl"):
                        track.preview_url = item["previewUrl"]
                        track.preview_source = "Apple Music rasmiy 30s preview"
                    if not track.duration_sec and cand_dur:
                        track.duration_sec = cand_dur
                    if not track.album and item.get("collectionName"):
                        track.album = item["collectionName"]
                    if not track.cover_url and item.get("artworkUrl100"):
                        track.cover_url = item["artworkUrl100"].replace("100x100bb", "600x600bb")
                    return
    except Exception as e:
        logger.debug(f"iTunes public lookup error: {e}")


async def fetch_youtube_official_link(artists: str, title: str, duration_sec: int = 0) -> str:
    """
    YOUTUBE_API_KEY (YouTube Data API v3) orqali rasmiy tinglash havolasini qat'iy moslik bilan topadi.
    Option A: faqat rasmiy tinglash havolasi (mualliflik huquqidagi trek noqonuniy yuklab olinmaydi).
    """
    api_key = getattr(config, "YOUTUBE_API_KEY", "") or ""
    if not api_key or not title:
        return ""

    query = f"{artists} {title}".strip()
    search_url = "https://www.googleapis.com/youtube/v3/search"
    params = {
        "part": "snippet",
        "q": query,
        "type": "video",
        "videoCategoryId": "10",
        "maxResults": 4,
        "key": api_key,
    }
    timeout = aiohttp.ClientTimeout(total=10.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(search_url, params=params) as resp:
                if resp.status != 200:
                    return ""
                data = await resp.json()
                items = data.get("items") or []
                title_tokens = _norm_tokens(title)
                artist_tokens = _norm_tokens(artists)
                title_low = title.lower()

                for item in items:
                    vid_id = (item.get("id") or {}).get("videoId")
                    snip = item.get("snippet") or {}
                    v_title = snip.get("title") or ""
                    v_channel = snip.get("channelTitle") or ""
                    v_low = v_title.lower()
                    if not vid_id:
                        continue
                    skip = False
                    for bad in ("remix", "cover", "karaoke", "slowed", "nightcore", "8d", "reaction"):
                        if bad in v_low and bad not in title_low:
                            skip = True
                            break
                    if skip:
                        continue
                    vt = _norm_tokens(v_title)
                    vc = _norm_tokens(v_channel)
                    if title_tokens and (len(title_tokens & vt) / len(title_tokens)) >= 0.65:
                        if not artist_tokens or (artist_tokens & (vt | vc)):
                            return f"https://www.youtube.com/watch?v={vid_id}"
    except Exception as e:
        logger.debug(f"YouTube official link lookup error: {e}")
    return ""


async def resolve_yandex_url(url: str, hint_text: str = ""):
    """
    Yandex Music URL'ini qonuniy yo'llar bilan tahlil qiladi:
      1) yandex-music anonim ommaviy API (geo-ruxsat etilgan IP yoki MEDIA_PROXY_URL bilan)
      2) Telegram web-preview / share matni hint'i (agar Frankfurt VPS HTTP 451 geo-blok olsa)
      3) Deezer Public API + Apple iTunes Public API + YouTube Data API v3 orqali
         qat'iy moslik bilan cover art, rasmiy 30s katalog preview va rasmiy platforma havolalari.
    """
    parsed = parse_yandex_music_url(url)
    if parsed.kind == "unknown":
        return None

    geo_blocked = False
    ym_meta = None
    try:
        ym_meta = await asyncio.to_thread(_sync_fetch_yandex_public_api, parsed)
    except YandexGeoBlockedError:
        geo_blocked = True
        logger.info("Yandex Music public API HTTP 451 (geo-cheklov) qaytardi.")
    except Exception as e:
        logger.info(f"yandex-music public API xatosi ({parsed.kind}): {e}")

    if isinstance(ym_meta, YandexCollectionMeta):
        return ym_meta

    track: Optional[YandexTrackMeta] = ym_meta if isinstance(ym_meta, YandexTrackMeta) else None

    # Agar geo-blok bo'lsa, xabar matni yoki Telegram link preview'dan 'Artist — Track' ni olamiz
    if track is None and hint_text:
        h_artist, h_title = _parse_artist_title_hint(hint_text)
        if h_artist and h_title:
            track = YandexTrackMeta(
                title=h_title,
                artists=h_artist,
                source_url=url,
                track_id=parsed.track_id,
                album_id=parsed.album_id,
            )

    if track is None:
        if geo_blocked:
            raise YandexGeoBlockedError(
                "Yandex Music API ushbu server hududida (Yevropa/Frankfurt IP) HTTP 451 geo-cheklov qaytarmoqda."
            )
        return None

    track.platform_links["yandex"] = url

    # Parallel ravishda Deezer, Apple/iTunes va YouTube Data API v3 bilan boyitish (100% qonuniy)
    await asyncio.gather(
        enrich_via_deezer_public(track),
        enrich_via_itunes_public(track),
    )

    yt_url = await fetch_youtube_official_link(track.artists, track.title, track.duration_sec)
    if yt_url:
        track.platform_links["youtube"] = yt_url

    return track


async def download_preview_and_tag(track: YandexTrackMeta, work_dir: str) -> tuple[Optional[str], Optional[str]]:
    """
    Rasmiy 30s audio preview va cover art'ni izolyatsiyalangan papkaga yuklaydi,
    hamda mutagen orqali ID3 metadata (Title, Artist, Album, Cover Art) biriktiradi.
    """
    cover_path = None
    audio_path = None
    timeout = aiohttp.ClientTimeout(total=30.0)

    async with aiohttp.ClientSession(timeout=timeout, headers=HTTP_HEADERS) as session:
        if track.cover_url:
            try:
                async with session.get(track.cover_url) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data and len(data) > 500:
                            cover_path = os.path.join(work_dir, "cover.jpg")
                            with open(cover_path, "wb") as f:
                                f.write(data)
            except Exception as e:
                logger.debug(f"Cover download error: {e}")

        if track.preview_url:
            try:
                async with session.get(track.preview_url) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data and len(data) > 4096:
                            ext = ".m4a" if ".m4a" in track.preview_url.lower() else ".mp3"
                            safe_base = re.sub(
                                r"[^A-Za-z0-9А-Яа-яЁё_\- ]+", "", f"{track.artists} - {track.title}"
                            )[:80].strip() or "track_preview"
                            raw_audio = os.path.join(work_dir, f"{safe_base}{ext}")
                            with open(raw_audio, "wb") as f:
                                f.write(data)

                            if ext == ".m4a":
                                mp3_path = os.path.join(work_dir, f"{safe_base}.mp3")
                                proc = await asyncio.create_subprocess_exec(
                                    "ffmpeg", "-y", "-i", raw_audio, "-vn", "-b:a", "192k", mp3_path,
                                    stdout=asyncio.subprocess.DEVNULL,
                                    stderr=asyncio.subprocess.DEVNULL,
                                )
                                await asyncio.wait_for(proc.wait(), timeout=25.0)
                                audio_path = mp3_path if os.path.isfile(mp3_path) else raw_audio
                            else:
                                audio_path = raw_audio
            except Exception as e:
                logger.debug(f"Preview download error: {e}")

    if audio_path and audio_path.lower().endswith(".mp3"):
        try:
            audio = MP3(audio_path, ID3=ID3)
            try:
                audio.add_tags()
            except Exception:
                pass
            audio.tags.add(TIT2(encoding=3, text=track.title))
            audio.tags.add(TPE1(encoding=3, text=track.artists))
            if track.album:
                audio.tags.add(TALB(encoding=3, text=track.album))
            if track.year:
                audio.tags.add(TDRC(encoding=3, text=str(track.year)))
            if cover_path and os.path.isfile(cover_path):
                with open(cover_path, "rb") as cf:
                    audio.tags.add(
                        APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cf.read())
                    )
            audio.save()
        except Exception as tag_err:
            logger.debug(f"ID3 tagging warning: {tag_err}")

    return audio_path, cover_path


def build_track_card_html(track: YandexTrackMeta, has_preview: bool = False) -> str:
    """Trek uchun chiroyli va aniq HTML kartochka."""
    lines = [
        "🎵 <b>YANDEX MUSIC — TREK MA'LUMOTI</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"🎧 <b>Nomi:</b> {html.escape(track.title)}",
        f"👤 <b>Ijrochi:</b> {html.escape(track.artists)}",
    ]
    if track.album:
        yr = f" ({track.year})" if track.year else ""
        lines.append(f"💿 <b>Albom:</b> {html.escape(track.album)}{yr}")
    if track.duration_sec:
        lines.append(f"⏱ <b>Davomiyligi:</b> <code>{format_duration(track.duration_sec)}</code>")

    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")

    if has_preview:
        src = html.escape(track.preview_source or "Rasmiy 30s preview")
        lines.append(f"▶️ <i>{src} yuklandi. To'liq versiyani rasmiy platformalarda tinglang:</i>")
    else:
        lines.append(
            "ℹ️ <i>Yandex Music mualliflik huquqi va DRM qoidalari sababli to'liq trek fayli "
            "bevosita yuklab olinmaydi. Rasmiy platformalarda tinglash:</i>"
        )

    ordered = sorted(
        [(k, v) for k, v in track.platform_links.items() if k in PLATFORM_LABELS],
        key=lambda x: PLATFORM_LABELS[x[0]][1],
    )
    if ordered:
        link_parts = [f'<a href="{html.escape(u)}">{PLATFORM_LABELS[k][0]}</a>' for k, u in ordered]
        lines.append(" • ".join(link_parts))

    return "\n".join(lines)


def build_track_inline_keyboard(track: YandexTrackMeta) -> Optional[dict]:
    """Notification Bot uchun rasmiy platforma inline havola tugmalari."""
    ordered = sorted(
        [(k, v) for k, v in track.platform_links.items() if k in PLATFORM_LABELS],
        key=lambda x: PLATFORM_LABELS[x[0]][1],
    )
    if not ordered:
        return None
    rows = []
    row = []
    for k, u in ordered:
        row.append({"text": PLATFORM_LABELS[k][0], "url": u})
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return {"inline_keyboard": rows}


def build_collection_card_html(col: YandexCollectionMeta) -> str:
    """Albom yoki pleylist uchun chiroyli HTML kartochka."""
    kind_label = "ALBOM" if col.kind == "album" else "PLEYLIST"
    owner_label = "Ijrochi" if col.kind == "album" else "Muallif"
    yr = f" ({col.year})" if col.year else ""

    lines = [
        f"💿 <b>YANDEX MUSIC — {kind_label}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📌 <b>Nomi:</b> {html.escape(col.title)}{yr}",
        f"👤 <b>{owner_label}:</b> {html.escape(col.owner_or_artist)}",
    ]
    if col.track_count:
        lines.append(f"🔢 <b>Treklar soni:</b> <code>{col.track_count}</code> ta")
    lines.append(f'🔗 <a href="{html.escape(col.source_url)}">Yandex Music\'da ochish</a>')

    if col.tracks:
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
        max_show = 15
        for idx, t in enumerate(col.tracks[:max_show], 1):
            dur = f" <code>[{format_duration(t.duration_sec)}]</code>" if t.duration_sec else ""
            label = f"{html.escape(t.artists)} — {html.escape(t.title)}"
            if t.source_url:
                lines.append(f'{idx}. <a href="{html.escape(t.source_url)}">{label}</a>{dur}')
            else:
                lines.append(f"{idx}. {label}{dur}")
        if col.track_count > max_show:
            lines.append(f"\n<i>... va yana {col.track_count - max_show} ta trek.</i>")

    return "\n".join(lines)


GEO_BLOCK_USER_MSG = (
    "🌍 <b>Yandex Music geo-cheklovi (HTTP 451)</b>\n\n"
    "Serveringiz Yevropa (Frankfurt) IP manzilida joylashgani sababli Yandex Music API "
    "to'g'ridan-to'g'ri metama'lumot bermayapti.\n\n"
    "💡 <b>Yechimlar:</b>\n"
    "1. Havola bilan birga qo'shiq nomini yuboring: <code>Ijrochi — Qo'shiq https://music.yandex.ru/...</code>\n"
    "2. Yoki serverdagi <code>.env</code> fayliga CIS/UZ <code>MEDIA_PROXY_URL</code> qo'shing."
)


async def handle_notification_bot_yandex_message(msg: dict):
    """Notification Botga Yandex Music havolasi yuborilganda ishlaydigan handler."""
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    text = msg.get("text") or msg.get("caption") or ""
    url = extract_yandex_music_url(text)
    if not chat_id or not url:
        return

    hint_text = text.replace(url, "").strip()

    await notification_service.send_chat_action(chat_id, "typing")
    status_res = await notification_service.send_message_to_chat(
        chat_id,
        "🎵 <b>Yandex Music havolasi tahlil qilinmoqda...</b>",
        parse_mode="HTML",
        reply_to_message_id=msg_id,
    )
    status_msg_id = status_res.get("message_id")

    try:
        meta = await resolve_yandex_url(url, hint_text=hint_text)
        if meta is None:
            err_text = (
                "⚠️ <b>Yandex Music havolasini aniqlab bo'lmadi.</b>\n\n"
                "Havola to'g'ri va ommaviy ekanini tekshiring:\n"
                "<code>https://music.yandex.ru/album/.../track/...</code>"
            )
            if status_msg_id:
                await notification_service.edit_message_text(chat_id, status_msg_id, err_text, parse_mode="HTML")
            else:
                await notification_service.send_message_to_chat(chat_id, err_text, parse_mode="HTML")
            return

        if isinstance(meta, YandexCollectionMeta):
            card = build_collection_card_html(meta)
            kb = {"inline_keyboard": [[{"text": "🟡 Yandex Music'da ochish", "url": meta.source_url}]]}
            sent = {}
            if meta.cover_url and len(card) <= 1000:
                sent = await notification_service.send_photo(
                    chat_id, meta.cover_url, caption=card, parse_mode="HTML", reply_markup=kb, reply_to_message_id=msg_id
                )
            if not sent:
                await notification_service.send_message_to_chat(
                    chat_id, card, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=False, reply_to_message_id=msg_id
                )
            if status_msg_id:
                await notification_service.delete_message(chat_id, status_msg_id)
            return

        with tempfile.TemporaryDirectory(prefix="ym_bot_") as work_dir:
            audio_path, cover_path = await download_preview_and_tag(meta, work_dir)
            has_preview = bool(audio_path and os.path.isfile(audio_path))
            card = build_track_card_html(meta, has_preview=has_preview)
            kb = build_track_inline_keyboard(meta)

            sent = {}
            if has_preview:
                await notification_service.send_chat_action(chat_id, "upload_audio")
                sent = await notification_service.send_audio(
                    chat_id=chat_id,
                    audio_path=audio_path,
                    caption=card,
                    title=f"{meta.title} (Preview)",
                    performer=meta.artists,
                    duration=30,
                    thumbnail_path=cover_path,
                    parse_mode="HTML",
                    reply_markup=kb,
                    reply_to_message_id=msg_id,
                )

            if not sent and (cover_path or meta.cover_url):
                await notification_service.send_chat_action(chat_id, "upload_photo")
                sent = await notification_service.send_photo(
                    chat_id=chat_id,
                    photo=cover_path or meta.cover_url,
                    caption=card,
                    parse_mode="HTML",
                    reply_markup=kb,
                    reply_to_message_id=msg_id,
                )
            if not sent:
                await notification_service.send_message_to_chat(
                    chat_id,
                    card,
                    parse_mode="HTML",
                    reply_markup=kb,
                    disable_web_page_preview=True,
                    reply_to_message_id=msg_id,
                )

        if status_msg_id:
            await notification_service.delete_message(chat_id, status_msg_id)

    except YandexGeoBlockedError:
        if status_msg_id:
            await notification_service.edit_message_text(chat_id, status_msg_id, GEO_BLOCK_USER_MSG, parse_mode="HTML")
        else:
            await notification_service.send_message_to_chat(chat_id, GEO_BLOCK_USER_MSG, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Notification Bot Yandex Music xatosi: {e}", exc_info=True)
        err_text = f"❌ <b>Xatolik yuz berdi:</b> <code>{html.escape(str(e)[:200])}</code>"
        if status_msg_id:
            await notification_service.edit_message_text(chat_id, status_msg_id, err_text, parse_mode="HTML")
        else:
            await notification_service.send_message_to_chat(chat_id, err_text, parse_mode="HTML")


def register_yandex_notification_bot_handlers():
    """Yandex Music URL handlerini yagona Notification Bot routeriga ulash."""
    notification_bot_router.register_message_handler(
        matcher=lambda m: bool(extract_yandex_music_url(m.get("text") or m.get("caption") or "")),
        handler=handle_notification_bot_yandex_message,
        name="yandex_music_url",
    )
    notification_bot_router.start()
