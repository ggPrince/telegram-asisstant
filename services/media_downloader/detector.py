import asyncio
import ipaddress
import logging
import re
import socket
from typing import Optional
from urllib.parse import urlparse

import aiohttp

from services.media_downloader.models import DownloadError, Platform

logger = logging.getLogger("MediaDetector")

URL_EXTRACT_RE = re.compile(r"https?://[^\s<>\"'()]+", re.IGNORECASE)

SHORT_HOSTS = {
    "pin.it",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "t.co",
    "youtu.be",
    "instagr.am",
    "redd.it",
    "fb.watch",
    "dai.ly",
}

REDIRECT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


def extract_url(text: str) -> Optional[str]:
    """Matn ichidan birinchi HTTP/HTTPS havolani ajratib oladi."""
    if not text:
        return None
    m = URL_EXTRACT_RE.search(text)
    if not m:
        return None
    return m.group(0).rstrip(".,);!]>")


def _is_forbidden_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(url: str) -> str:
    """
    SSRF himoyasi: faqat http/https va ommaviy internet domen/IP larini qabul qiladi.
    Ichki tarmoq (127.0.0.1, 10.x, 169.254.x, localhost va b.) qat'iyan bloklanadi.
    """
    if not url:
        raise DownloadError("⚠️ Havola ko'rsatilmadi.")

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise DownloadError("⚠️ Faqat `http://` yoki `https://` havolalar qo'llab-quvvatlanadi.")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise DownloadError("⚠️ Havolada domen nomi noto'g'ri.")

    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise DownloadError("🛡 Xavfsizlik sababli ichki tarmoq manzillariga ruxsat berilmaydi.")

    # Agar host bevosita IP bo'lsa
    try:
        ipaddress.ip_address(host)
        if _is_forbidden_ip(host):
            raise DownloadError("🛡 Xavfsizlik sababli mahalliy/ichki IP manzillar bloklangan.")
        return url.strip()
    except ValueError:
        pass

    # DNS orqali tekshirish (agar hal bo'lsa, ichki IP emasligini tasdiqlaymiz)
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip_addr = info[4][0]
            if _is_forbidden_ip(ip_addr):
                raise DownloadError("🛡 Xavfsizlik sababli ichki tarmoqqa yo'naluvchi domen bloklandi.")
    except DownloadError:
        raise
    except Exception:
        # DNS vaqtinchalik javob bermasa, downloader o'zi aniq xato qaytaradi
        pass

    return url.strip()


async def expand_short_url(url: str) -> str:
    """Qisqa havolalarni (pin.it, vm.tiktok.com, t.co va b.) asl URL ga kengaytiradi."""
    host = (urlparse(url).hostname or "").lower().lstrip("www.")
    if host not in SHORT_HOSTS:
        return url

    timeout = aiohttp.ClientTimeout(total=10.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=REDIRECT_HEADERS) as session:
            async with session.get(url, allow_redirects=True) as resp:
                final_url = str(resp.url)
                if final_url and final_url.startswith(("http://", "https://")):
                    validate_public_url(final_url)
                    return final_url
    except DownloadError:
        raise
    except Exception as e:
        logger.debug(f"Short URL expansion skipped for {url}: {e}")
    return url


def detect_platform(url: str) -> tuple[Platform, str]:
    """URL dan platforma va kontent turini (hint) aniqlaydi."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    if host.startswith("mobile."):
        host = host[7:]
    path = (parsed.path or "").lower()

    if host in ("instagram.com", "instagr.am", "ddinstagram.com"):
        if "/reel/" in path or "/reels/" in path or "/tv/" in path:
            return Platform.INSTAGRAM, "reel"
        if "/stories/" in path:
            return Platform.INSTAGRAM, "story"
        if "/p/" in path:
            return Platform.INSTAGRAM, "post_or_carousel"
        return Platform.INSTAGRAM, "post_or_carousel"

    if host.endswith("tiktok.com"):
        if "/photo/" in path:
            return Platform.TIKTOK, "slideshow"
        return Platform.TIKTOK, "video"

    if host in ("youtube.com", "youtu.be", "music.youtube.com") or host.endswith(".youtube.com"):
        if "/shorts/" in path:
            return Platform.YOUTUBE, "shorts"
        return Platform.YOUTUBE, "video"

    if "pinterest." in host or host == "pin.it":
        return Platform.PINTEREST, "pin"

    if host in ("x.com", "twitter.com", "fxtwitter.com", "vxtwitter.com", "fixupx.com", "fixvx.com"):
        return Platform.TWITTER, "tweet"

    if host.endswith("reddit.com") or host in ("redd.it", "v.redd.it", "i.redd.it"):
        return Platform.REDDIT, "post"

    if host.endswith("facebook.com") or host in ("fb.watch", "fb.com"):
        return Platform.FACEBOOK, "video"

    if host.endswith("soundcloud.com") or host == "on.soundcloud.com":
        return Platform.SOUNDCLOUD, "audio"

    if host.endswith("vimeo.com"):
        return Platform.VIMEO, "video"

    if host.endswith("twitch.tv"):
        return Platform.TWITCH, "video"

    if host in ("vk.com", "vkvideo.ru", "vk.ru"):
        return Platform.VK, "video"

    if host in ("dailymotion.com", "dai.ly"):
        return Platform.DAILYMOTION, "video"

    return Platform.GENERIC, "generic"
