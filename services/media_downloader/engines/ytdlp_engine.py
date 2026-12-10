import asyncio
import logging
import os
import re
from typing import Optional

import aiohttp
from yt_dlp import YoutubeDL

import config
from services.media_downloader.engines.base import BaseDownloadEngine, ProgressCallback
from services.media_downloader.models import DownloadError, DownloadResult, Platform
from services.media_downloader.postprocessor import collect_media_items

logger = logging.getLogger("YtDlpEngine")

# Systemd PATH da deno va ffmpeg topilishini kafolatlash
for extra_bin in ("/usr/local/bin", "/home/ubuntu/.deno/bin"):
    if extra_bin not in os.environ.get("PATH", ""):
        os.environ["PATH"] = f"{extra_bin}:{os.environ.get('PATH', '')}"

MAX_USERBOT_FILESIZE = 1500 * 1024 * 1024  # 1.5 GB (User Client 2GB/4GB limiti ichida xavfsiz chegara)
YTDLP_TIMEOUT_SECONDS = 240.0


async def _enrich_youtube_metadata(url: str, current_title: str, current_uploader: str) -> tuple[str, str]:
    """Agar YouTube metadata bo'sh qolsa, YOUTUBE_API_KEY orqali rasmiy nom va kanalni oladi."""
    api_key = getattr(config, "YOUTUBE_API_KEY", "") or ""
    if not api_key or (current_title and current_uploader):
        return current_title, current_uploader

    m = re.search(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})", url)
    if not m:
        return current_title, current_uploader
    vid_id = m.group(1)

    try:
        timeout = aiohttp.ClientTimeout(total=8.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "snippet", "id": vid_id, "key": api_key},
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    items = data.get("items") or []
                    if items:
                        snip = items[0].get("snippet") or {}
                        return (
                            current_title or snip.get("title", ""),
                            current_uploader or snip.get("channelTitle", ""),
                        )
    except Exception as e:
        logger.debug(f"YouTube API metadata enrichment warning: {e}")
    return current_title, current_uploader


class YtDlpEngine(BaseDownloadEngine):
    name = "yt-dlp"

    async def download(
        self,
        url: str,
        work_dir: str,
        platform: Platform,
        content_hint: str,
        is_audio: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> DownloadResult:
        media_dir = os.path.join(work_dir, "media")
        thumb_dir = os.path.join(work_dir, "thumbs")
        os.makedirs(media_dir, exist_ok=True)
        os.makedirs(thumb_dir, exist_ok=True)

        loop = asyncio.get_running_loop()

        def _hook(d: dict):
            if not progress_cb:
                return
            status = d.get("status")
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total else None
                speed = d.get("_speed_str") or ""
                detail = speed.strip()
                loop.call_soon_threadsafe(
                    lambda p=pct, dt=detail: asyncio.create_task(progress_cb("Yuklanmoqda", p, dt))
                )
            elif status == "finished":
                loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(progress_cb("Qayta ishlanmoqda (ffmpeg)", 100.0, ""))
                )

        def _run_sync():
            ydl_opts = {
                "paths": {"home": media_dir, "thumbnail": thumb_dir},
                "outtmpl": "%(autonumber)03d_%(id)s.%(ext)s",
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "max_filesize": MAX_USERBOT_FILESIZE,
                "socket_timeout": 25,
                "retries": 3,
                "fragment_retries": 3,
                "writethumbnail": True,
                "progress_hooks": [_hook],
                "http_headers": {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    )
                },
            }

            proxy_url = getattr(config, "MEDIA_PROXY_URL", "") or ""
            if proxy_url:
                ydl_opts["proxy"] = proxy_url

            if is_audio:
                ydl_opts["format"] = "bestaudio/best"
                ydl_opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "320",
                    }
                ]
            else:
                ydl_opts["format"] = (
                    "bestvideo[ext=mp4][vcodec^=avc1][filesize<1400M]+bestaudio[ext=m4a]/"
                    "bestvideo[ext=mp4][filesize<1400M]+bestaudio[ext=m4a]/"
                    "bestvideo[filesize<1400M]+bestaudio/"
                    "best[filesize<1400M]/best"
                )
                ydl_opts["merge_output_format"] = "mp4"

            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                return info

        try:
            info = await asyncio.wait_for(asyncio.to_thread(_run_sync), timeout=YTDLP_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            raise DownloadError("⏳ Yuklab olish vaqti tugadi (timeout). Keyinroq qayta urinib ko'ring.", "yt-dlp timeout")

        title = ""
        uploader = ""
        if isinstance(info, dict):
            title = (info.get("title") or info.get("description") or "").strip()
            uploader = (info.get("uploader") or info.get("channel") or info.get("creator") or "").strip()

        if platform == Platform.YOUTUBE:
            title, uploader = await _enrich_youtube_metadata(url, title, uploader)

        # Alohida thumb_dir dan thumbnailni topish (hech qachon media_dir ga aralashmaydi!)
        existing_thumb = None
        if os.path.isdir(thumb_dir):
            for fname in sorted(os.listdir(thumb_dir)):
                fp = os.path.join(thumb_dir, fname)
                if os.path.isfile(fp) and os.path.getsize(fp) > 500:
                    existing_thumb = fp
                    break

        items = await collect_media_items(
            media_dir=media_dir,
            thumb_dir=thumb_dir,
            existing_thumb=existing_thumb,
            is_audio_only=is_audio,
            title=title,
            artist=uploader,
        )

        if not items:
            raise DownloadError("⚠️ Ushbu havoladan yuklab bo'ladigan video/audio topilmadi.", "yt-dlp produced 0 items")

        return DownloadResult(
            platform=platform,
            source_url=url,
            title=title[:180],
            uploader=uploader[:80],
            items=items,
            engine_used=self.name,
            is_audio_only=is_audio,
        )
