from abc import ABC, abstractmethod
from typing import Awaitable, Callable, Optional

from services.media_downloader.models import DownloadResult, Platform

ProgressCallback = Callable[[str, Optional[float], str], Awaitable[None]]


class BaseDownloadEngine(ABC):
    """Yangi platforma/dvigatel qo'shish uchun yagona abstrakt interfeys."""

    name: str = "base"

    @abstractmethod
    async def download(
        self,
        url: str,
        work_dir: str,
        platform: Platform,
        content_hint: str,
        is_audio: bool = False,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> DownloadResult:
        raise NotImplementedError
