import asyncio
import logging
import os
import re
import shutil
import sys
from typing import Optional

import aiohttp

import config
from services.media_downloader.engines.base import BaseDownloadEngine, ProgressCallback
from services.media_downloader.models import DownloadError, DownloadResult, Platform
from services.media_downloader.postprocessor import collect_media_items

logger = logging.getLogger("GalleryEngine")

GALLERY_TIMEOUT_SECONDS = 180.0
TWITTER_STATUS_RE = re.compile(
    r"(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com|fixvx\.com)/([^/]+)/status/(\d+)",
    re.IGNORECASE,
)


def _find_gallery_dl_bin() -> str:
    venv_bin = os.path.join(os.path.dirname(sys.executable), "gallery-dl")
    if os.path.isfile(venv_bin):
        return venv_bin
    found = shutil.which("gallery-dl")
    if found:
        return found
    return "gallery-dl"


async def _try_fxtwitter_public(url: str, media_dir: str, thumb_dir: str) -> Optional[DownloadResult]:
    """
    X (Twitter) ommaviy postlari (ko'p rasmli, video yoki aralash) uchun
    ochiq api.fxtwitter.com JSON API orqali asl media elementlarini tartib bilan yuklaydi.
    Faqat public postlar (login/private bypass yo'q).
    """
    m = TWITTER_STATUS_RE.search(url)
    if not m:
        return None
    user_handle, tweet_id = m.group(1), m.group(2)
    api_url = f"https://api.fxtwitter.com/{user_handle}/status/{tweet_id}"

    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; TelegramAssistant/1.0)"
    }
    timeout = aiohttp.ClientTimeout(total=20.0)
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(api_url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()

            tweet = data.get("tweet") or {}
            media = tweet.get("media") or {}
            media_all = media.get("all") or []
            if not media_all:
                # Ba'zan faqat photos yoki videos massivida bo'ladi
                media_all = (media.get("photos") or []) + (media.get("videos") or [])
            if not media_all:
                return None

            title = (tweet.get("text") or "").strip()
            author = tweet.get("author") or {}
            uploader = author.get("name") or author.get("screen_name") or user_handle

            dl_timeout = aiohttp.ClientTimeout(total=120.0)
            async with aiohttp.ClientSession(timeout=dl_timeout, headers=headers) as dl_sess:
                for idx, entry in enumerate(media_all[:20], 1):
                    m_type = (entry.get("type") or "").lower()
                    media_url = entry.get("url") or ""
                    if m_type == "video" and entry.get("variants"):
                        # Eng yuqori bitrate MP4 variantni tanlash
                        mp4s = [
                            v for v in entry["variants"]
                            if "mp4" in (v.get("content_type") or "") and v.get("url")
                        ]
                        if mp4s:
                            mp4s.sort(key=lambda v: int(v.get("bitrate") or 0), reverse=True)
                            media_url = mp4s[0]["url"]

                    if not media_url:
                        continue

                    ext = ".mp4" if m_type in ("video", "gif") else ".jpg"
                    if m_type not in ("video", "gif"):
                        if ".png" in media_url.lower():
                            ext = ".png"
                        elif ".webp" in media_url.lower():
                            ext = ".webp"

                    out_path = os.path.join(media_dir, f"{idx:03d}_x_{tweet_id}{ext}")
                    async with dl_sess.get(media_url) as fresp:
                        if fresp.status == 200:
                            with open(out_path, "wb") as f:
                                async for chunk in fresp.content.iter_chunked(65536):
                                    f.write(chunk)

            items = await collect_media_items(
                media_dir=media_dir,
                thumb_dir=thumb_dir,
                is_audio_only=False,
                title=title,
                artist=uploader,
            )
            if not items:
                return None

            return DownloadResult(
                platform=Platform.TWITTER,
                source_url=url,
                title=title[:180],
                uploader=uploader[:80],
                items=items,
                engine_used="fxtwitter-public",
                is_audio_only=False,
            )
    except Exception as e:
        logger.debug(f"fxtwitter public fallback error: {e}")
        return None


class GalleryDlEngine(BaseDownloadEngine):
    name = "gallery-dl"

    async def download(
        self,
        url: str,
        work_dir: str,
        platform: Platform,
        content_hint: str,
        is_audio: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> DownloadResult:
        if is_audio:
            raise DownloadError("Audio rejimi uchun gallery-dl qo'llanilmaydi.", "audio not supported by gallery-dl")

        media_dir = os.path.join(work_dir, "media")
        thumb_dir = os.path.join(work_dir, "thumbs")
        os.makedirs(media_dir, exist_ok=True)
        os.makedirs(thumb_dir, exist_ok=True)

        if progress_cb:
            await progress_cb("Media elementlari yig'ilmoqda", None, platform.value)

        # X (Twitter) public postlar uchun tezkor va tartibli ommaviy API
        if platform == Platform.TWITTER:
            fx_res = await _try_fxtwitter_public(url, media_dir, thumb_dir)
            if fx_res and fx_res.items:
                return fx_res

        gdl_bin = _find_gallery_dl_bin()
        cmd = [
            gdl_bin,
            "--no-input",
            "-D",
            media_dir,
            "-f",
            "{num|0:>03}_{filename}.{extension}",
            "--retries",
            "3",
            "--http-timeout",
            "25",
            "--filesize-max",
            "1500M",
            "--range",
            "1-30",
        ]

        proxy_url = getattr(config, "MEDIA_PROXY_URL", "") or ""
        if proxy_url:
            cmd.extend(["--proxy", proxy_url])

        cmd.append(url)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=GALLERY_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            raise DownloadError("⏳ Media yuklash vaqti tugadi (timeout).", "gallery-dl timeout")

        err_text = (stderr or b"").decode("utf-8", errors="ignore").strip()
        if proc.returncode != 0 and not os.listdir(media_dir):
            raise DownloadError(
                "⚠️ Ushbu havoladan ommaviy media olib bo'lmadi.",
                err_text or f"gallery-dl exit {proc.returncode}",
            )

        items = await collect_media_items(
            media_dir=media_dir,
            thumb_dir=thumb_dir,
            is_audio_only=False,
        )

        if not items:
            raise DownloadError(
                "⚠️ Ushbu havolada ruxsat etilgan media topilmadi.",
                err_text or "gallery-dl produced 0 items",
            )

        return DownloadResult(
            platform=platform,
            source_url=url,
            title=f"{platform.value} media ({len(items)} ta)" if len(items) > 1 else f"{platform.value} media",
            uploader="",
            items=items,
            engine_used=self.name,
            is_audio_only=False,
        )
