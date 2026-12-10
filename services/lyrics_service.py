import asyncio
import html
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

import aiohttp

logger = logging.getLogger("LyricsService")

LRCLIB_BASE = "https://lrclib.net/api"
LYRICS_OVH_BASE = "https://api.lyrics.ovh/v1"
USER_AGENT = "TelegramAssistant/1.0 (https://github.com)"

_NOISE_BRACKETS_RE = re.compile(
    r"[\(\[\{][^)\]}]*(?:official|video|audio|lyric|hd|4k|hq|320\s*kbps|mp3|clip|klip|remix|prod\.?|feat\.?|ft\.?|t\.me|@\w+|www\.|\.uz|\.ru|\.com)[^)\]}]*[\)\]\}]",
    re.IGNORECASE,
)
_AT_TAG_RE = re.compile(r"@\w+|https?://\S+|www\.\S+", re.IGNORECASE)
_EXT_RE = re.compile(r"\.(?:mp3|m4a|ogg|wav|flac|aac|opus)$", re.IGNORECASE)
_SEP_RE = re.compile(r"\s+[-–—]\s+|\s*\|\s*")
_LRC_TS_RE = re.compile(r"^\s*(?:\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*)+")
_GENERIC_NAMES = {"audio", "track", "music", "song", "unknown", "untitled", "voice", "record"}


@dataclass
class LyricsResult:
    artist: str
    title: str
    album: str = ""
    duration: int = 0
    plain_lyrics: str = ""
    synced_lyrics: str = ""
    source: str = "lrclib.net"


def clean_music_query(raw: str) -> str:
    """Telegram audio nomlaridagi keraksiz (@kanal, Official Video, .mp3) belgilarni tozalaydi."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = _EXT_RE.sub("", text)
    text = _AT_TAG_RE.sub(" ", text)
    text = _NOISE_BRACKETS_RE.sub(" ", text)
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" -–—|")
    return text


def is_generic_name(name: str) -> bool:
    low = re.sub(r"[\d_\-\s.]+", "", (name or "").strip().lower())
    return not low or low in _GENERIC_NAMES


def parse_artist_title(query: str) -> tuple[Optional[str], Optional[str]]:
    """'Ijrochi - Qo'shiq' ko'rinishidagi matnni ajratadi."""
    cleaned = clean_music_query(query)
    if not cleaned:
        return None, None
    parts = _SEP_RE.split(cleaned, maxsplit=1)
    if len(parts) == 2:
        a, t = parts[0].strip(), parts[1].strip()
        if a and t:
            return a, t
    return None, None


def strip_lrc_timestamps(synced_lyrics: str) -> str:
    """[01:23.45] ko'rinishidagi LRC vaqt belgilarini olib tashlab toza matn qaytaradi."""
    if not synced_lyrics:
        return ""
    out_lines = []
    for line in synced_lyrics.splitlines():
        stripped = _LRC_TS_RE.sub("", line).strip()
        out_lines.append(stripped)
    # Ketma-ket 3+ bo'sh qatorni 2 taga qisqartirish
    text = "\n".join(out_lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def split_lyrics_chunks(header_html: str, lyrics_text: str, max_len: int = 3850) -> list[str]:
    """Uzun qo'shiq matnini Telegram 4096 limitiga moslab xavfsiz bo'laklarga ajratadi."""
    clean_text = (lyrics_text or "").strip()
    if not clean_text:
        return [header_html]

    escaped_lines = [html.escape(ln) for ln in clean_text.splitlines()]
    chunks: list[str] = []
    current = header_html + "\n\n"

    for line in escaped_lines:
        candidate = current + line + "\n"
        if len(candidate) > max_len and current.strip():
            chunks.append(current.rstrip())
            current = line + "\n"
        else:
            current = candidate

    if current.strip():
        chunks.append(current.rstrip())

    return chunks


def _pick_best_lrclib_item(
    items: list[dict], artist_hint: Optional[str] = None, title_hint: Optional[str] = None
) -> Optional[dict]:
    """lrclib.net natijalari ichidan matni bor eng mos qo'shiqni tanlaydi."""
    a_low = (artist_hint or "").strip().lower()
    t_low = (title_hint or "").strip().lower()

    best_score = -1
    best_item = None
    for item in items:
        if not isinstance(item, dict):
            continue
        plain = (item.get("plainLyrics") or "").strip()
        synced = (item.get("syncedLyrics") or "").strip()
        if not plain and not synced:
            continue

        score = 10
        if plain:
            score += 5
        if synced:
            score += 2
        if item.get("instrumental"):
            score -= 8

        item_artist = str(item.get("artistName") or "").strip().lower()
        item_title = str(item.get("trackName") or "").strip().lower()

        if a_low:
            if item_artist == a_low:
                score += 12
            elif a_low in item_artist or item_artist in a_low:
                score += 6
        if t_low:
            if item_title == t_low:
                score += 12
            elif t_low in item_title or item_title in t_low:
                score += 6

        if score > best_score:
            best_score = score
            best_item = item

    return best_item


class LyricsService:
    """lrclib.net (asosiy) va lyrics.ovh (zaxira) orqali qo'shiq matnlarini qidiradi."""

    async def _get_json(self, url: str, params: Optional[dict] = None, timeout_sec: float = 12.0) -> Optional[Any]:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, params=params, headers=headers) as resp:
                    if resp.status != 200:
                        return None
                    return await resp.json(content_type=None)
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as exc:
            logger.debug(f"Lyrics HTTP xatosi ({url}): {exc}")
            return None

    def _to_result(self, item: dict, source: str = "lrclib.net") -> Optional[LyricsResult]:
        plain = (item.get("plainLyrics") or "").strip()
        synced = (item.get("syncedLyrics") or "").strip()
        if not plain and synced:
            plain = strip_lrc_timestamps(synced)
        if not plain:
            return None
        return LyricsResult(
            artist=str(item.get("artistName") or "").strip() or "Noma'lum",
            title=str(item.get("trackName") or "").strip() or "Nomsiz",
            album=str(item.get("albumName") or "").strip(),
            duration=int(round(float(item.get("duration") or 0))),
            plain_lyrics=plain,
            synced_lyrics=synced,
            source=source,
        )

    async def search(
        self,
        query: Optional[str] = None,
        artist: Optional[str] = None,
        title: Optional[str] = None,
    ) -> Optional[LyricsResult]:
        c_artist = clean_music_query(artist or "") or None
        c_title = clean_music_query(title or "") or None
        c_query = clean_music_query(query or "")

        if (not c_artist or not c_title) and c_query:
            pa, pt = parse_artist_title(c_query)
            if pa and pt:
                c_artist = c_artist or pa
                c_title = c_title or pt

        # 1) Agar artist va title aniq bo'lsa, lrclib /api/get orqali aniq qidiruv
        if c_artist and c_title:
            exact = await self._get_json(
                f"{LRCLIB_BASE}/get",
                params={"artist_name": c_artist, "track_name": c_title},
            )
            if isinstance(exact, dict):
                res = self._to_result(exact)
                if res:
                    return res

        # 2) lrclib /api/search orqali keng qidiruv
        search_q = c_query or " ".join(x for x in (c_artist, c_title) if x).strip()
        if search_q:
            items = await self._get_json(f"{LRCLIB_BASE}/search", params={"q": search_q})
            if isinstance(items, list) and items:
                best = _pick_best_lrclib_item(items, artist_hint=c_artist, title_hint=c_title)
                if best:
                    res = self._to_result(best)
                    if res:
                        return res

        # Agar faqat track nomi bo'yicha topilmasa va artist ham bor bo'lsa, faqat title bilan ham sinab ko'rish
        if c_artist and c_title and search_q != c_title:
            items2 = await self._get_json(
                f"{LRCLIB_BASE}/search",
                params={"artist_name": c_artist, "track_name": c_title},
            )
            if isinstance(items2, list) and items2:
                best2 = _pick_best_lrclib_item(items2, artist_hint=c_artist, title_hint=c_title)
                if best2:
                    res2 = self._to_result(best2)
                    if res2:
                        return res2

        # 3) Zaxira manba: api.lyrics.ovh (artist va title aniq bo'lganda)
        if c_artist and c_title:
            ovh_url = f"{LYRICS_OVH_BASE}/{quote(c_artist)}/{quote(c_title)}"
            ovh_data = await self._get_json(ovh_url, timeout_sec=10.0)
            if isinstance(ovh_data, dict):
                lyr = (ovh_data.get("lyrics") or "").strip()
                if lyr:
                    return LyricsResult(
                        artist=c_artist,
                        title=c_title,
                        plain_lyrics=re.sub(r"\r\n?", "\n", lyr),
                        source="lyrics.ovh",
                    )

        return None


lyrics_service = LyricsService()
