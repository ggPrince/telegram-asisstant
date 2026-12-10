from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Platform(Enum):
    INSTAGRAM = "Instagram"
    TIKTOK = "TikTok"
    YOUTUBE = "YouTube"
    PINTEREST = "Pinterest"
    TWITTER = "X (Twitter)"
    REDDIT = "Reddit"
    FACEBOOK = "Facebook"
    SOUNDCLOUD = "SoundCloud"
    VIMEO = "Vimeo"
    TWITCH = "Twitch"
    VK = "VK"
    DAILYMOTION = "Dailymotion"
    GENERIC = "Web Media"


class MediaKind(Enum):
    VIDEO = "video"
    PHOTO = "photo"
    AUDIO = "audio"


@dataclass
class MediaItem:
    path: str
    kind: MediaKind
    order_index: int = 0
    width: int = 0
    height: int = 0
    duration: int = 0
    file_size: int = 0
    thumbnail_path: Optional[str] = None
    title: str = ""


@dataclass
class DownloadResult:
    platform: Platform
    source_url: str
    title: str = ""
    uploader: str = ""
    items: list[MediaItem] = field(default_factory=list)
    engine_used: str = ""
    is_audio_only: bool = False


class DownloadError(Exception):
    """Foydalanuvchiga tushunarli xabar bilan qaytariladigan yuklash xatoligi."""

    def __init__(self, user_message: str, raw_error: str = ""):
        super().__init__(user_message)
        self.user_message = user_message
        self.raw_error = raw_error or user_message
