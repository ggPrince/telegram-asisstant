import asyncio
import glob
import logging
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from typing import Optional

from services.media_downloader.detector import (
    detect_platform,
    expand_short_url,
    validate_public_url,
)
from services.media_downloader.engines.base import BaseDownloadEngine, ProgressCallback
from services.media_downloader.engines.gallery_engine import GalleryDlEngine
from services.media_downloader.engines.ytdlp_engine import YtDlpEngine
from services.media_downloader.models import DownloadError, DownloadResult, Platform

logger = logging.getLogger("DownloadManager")

# Bir vaqtda ko'pi bilan 3 ta parallel yuklash (5.8 GB RAM xavfsizligi uchun)
MAX_CONCURRENT_DOWNLOADS = 3
TEMP_PREFIX = "dl_job_"


def _friendly_error_message(platform: Platform, raw_errors: list[str]) -> str:
    joined = " | ".join(raw_errors).lower()

    if any(k in joined for k in ("confirm you're not a bot", "confirm you’re not a bot", "captcha")):
        return (
            f"🛡 <b>{platform.value} anti-bot tekshiruvi:</b> Server (Oracle Cloud datacenter IP) "
            "vaqtincha bot-tekshiruvga tushdi. Anti-bot himoyasi chetlab o'tilmaydi — "
            "zarur bo'lsa <code>.env</code> ga shaxsiy <code>MEDIA_PROXY_URL</code> ulang."
        )
    if any(k in joined for k in ("drm", "widevine", "protected content")):
        return f"🔒 {platform.value} kontenti DRM bilan himoyalangan — yuklab olish mumkin emas."
    if any(k in joined for k in ("private", "login", "sign in", "cookies", "authentication", "unauthorized", "requested content is not available", "login_required")):
        return (
            f"🔒 <b>{platform.value} kontenti yopiq (private) yoki avtorizatsiya talab qiladi.</b>\n"
            "Faqat ommaviy (public) postlar yuklab olinadi."
        )
    if any(k in joined for k in ("429", "too many requests", "rate-limit", "rate limit")):
        return f"⏳ {platform.value} vaqtincha so'rovlarni chekladi (rate-limit). Birozdan so'ng qayta urinib ko'ring."
    if any(k in joined for k in ("larger than max_filesize", "file is larger")):
        return "⚠️ Fayl hajmi belgilangan chegaradan (1.5 GB) katta!"
    if any(k in joined for k in ("not available in your country", "geo", "country")):
        return f"🌍 Bu {platform.value} kontenti server hududida geo-cheklangan."
    if any(k in joined for k in ("404", "not found", "unavailable", "deleted", "removed", "does not exist")):
        return f"❌ Kontent topilmadi yoki o'chirilgan ({platform.value})."
    if any(k in joined for k in ("timeout", "timed out")):
        return f"⏳ {platform.value} serveridan javob kutish vaqti tugadi. Qayta urinib ko'ring."

    short = (raw_errors[-1] if raw_errors else "Noma'lum xatolik")[:180]
    return f"⚠️ {platform.value} kontentini yuklab bo'lmadi.\n<i>Tafsilot:</i> <code>{short}</code>"


def cleanup_stale_temp_dirs():
    """Bot qayta ishga tushganda avvalgi uzilib qolgan vaqtinchalik papkalarni tozalaydi."""
    tmp_root = tempfile.gettempdir()
    removed = 0
    for path in glob.glob(os.path.join(tmp_root, f"{TEMP_PREFIX}*")):
        try:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except Exception:
            pass
    if removed:
        logger.info(f"DownloadManager: {removed} ta eski vaqtinchalik papka tozalandi.")


class DownloadManager:
    """
    Modulli Universal Media Downloader boshqaruvchisi.
    Platforma bo'yicha eng mos dvigatellar zanjirini tanlaydi, parallel so'rovlarni
    izolyatsiya qiladi va vaqtinchalik fayllarni kafolatli tozalaydi.
    """

    def __init__(self, max_concurrent: int = MAX_CONCURRENT_DOWNLOADS):
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._ytdlp = YtDlpEngine()
        self._gallery = GalleryDlEngine()

    def select_engines(self, platform: Platform, content_hint: str, is_audio: bool) -> list[BaseDownloadEngine]:
        """Platforma va kontent turiga qarab eng optimal dvigatel tartibini qaytaradi."""
        if is_audio:
            return [self._ytdlp]

        if platform == Platform.INSTAGRAM:
            if content_hint == "reel":
                return [self._ytdlp, self._gallery]
            return [self._gallery, self._ytdlp]

        if platform == Platform.PINTEREST:
            return [self._gallery, self._ytdlp]

        if platform == Platform.TWITTER:
            return [self._gallery, self._ytdlp]

        if platform == Platform.TIKTOK:
            if content_hint == "slideshow":
                return [self._gallery, self._ytdlp]
            return [self._ytdlp, self._gallery]

        if platform == Platform.REDDIT:
            return [self._ytdlp, self._gallery]

        if platform in (
            Platform.YOUTUBE,
            Platform.FACEBOOK,
            Platform.SOUNDCLOUD,
            Platform.VIMEO,
            Platform.TWITCH,
            Platform.VK,
            Platform.DAILYMOTION,
        ):
            return [self._ytdlp, self._gallery]

        return [self._ytdlp, self._gallery]

    @asynccontextmanager
    async def download_session(
        self,
        raw_url: str,
        is_audio: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ):
        """
        Izolyatsiyalangan TemporaryDirectory ichida yuklab, DownloadResult beradi.
        `async with` bloki tugashi bilan (hatto xato chiqsa ham) barcha temp fayllar o'chiriladi.
        """
        safe_url = validate_public_url(raw_url)
        expanded_url = await expand_short_url(safe_url)
        platform, content_hint = detect_platform(expanded_url)

        if platform == Platform.INSTAGRAM and content_hint == "story":
            raise DownloadError(
                "🔒 Instagram Stories avtorizatsiya talab qiladi — faqat ommaviy post va Reels yuklanadi."
            )

        engines = self.select_engines(platform, content_hint, is_audio)

        async with self._semaphore:
            with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as work_dir:
                raw_errors: list[str] = []
                result: Optional[DownloadResult] = None

                for engine in engines:
                    engine_dir = os.path.join(work_dir, engine.name)
                    os.makedirs(engine_dir, exist_ok=True)
                    try:
                        if progress_cb:
                            await progress_cb(
                                f"{platform.value} yuklanmoqda",
                                None,
                                engine.name,
                            )
                        result = await engine.download(
                            url=expanded_url,
                            work_dir=engine_dir,
                            platform=platform,
                            content_hint=content_hint,
                            is_audio=is_audio,
                            progress_cb=progress_cb,
                        )
                        if result and result.items:
                            break
                    except DownloadError as de:
                        logger.info(f"[{engine.name}] {platform.value} fallback: {de.raw_error[:180]}")
                        raw_errors.append(de.raw_error)
                    except Exception as e:
                        logger.info(f"[{engine.name}] {platform.value} error: {str(e)[:180]}")
                        raw_errors.append(str(e))

                if result is None or not result.items:
                    raise DownloadError(
                        _friendly_error_message(platform, raw_errors),
                        " | ".join(raw_errors),
                    )

                yield result


download_manager = DownloadManager()
