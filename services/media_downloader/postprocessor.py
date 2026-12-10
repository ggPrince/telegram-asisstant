import asyncio
import json
import logging
import os
from typing import Optional

from PIL import Image
from mutagen.id3 import APIC, ID3, TIT2, TPE1
from mutagen.mp3 import MP3

from services.media_downloader.models import MediaItem, MediaKind

logger = logging.getLogger("MediaPostprocessor")

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv"}
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".avif"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".opus", ".flac", ".wav", ".aac"}
IGNORE_EXTS = {".json", ".txt", ".part", ".ytdl", ".description", ".vtt", ".srt", ".info", ".tmp"}


async def probe_video_metadata(path: str) -> tuple[int, int, int]:
    """ffprobe orqali video width, height va duration (soniya) ni aniqlaydi."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        if proc.returncode != 0 or not stdout:
            return 0, 0, 0
        data = json.loads(stdout.decode("utf-8", errors="ignore"))
        width, height, duration = 0, 0, 0
        for s in data.get("streams", []):
            if s.get("codec_type") == "video":
                width = int(s.get("width") or 0)
                height = int(s.get("height") or 0)
                # Rotation teglarini hisobga olish (vertikal Reels/Shorts/TikTok uchun!)
                rotation = 0
                for sd in s.get("side_data_list", []):
                    if "rotation" in sd:
                        rotation = abs(int(sd["rotation"]))
                tags = s.get("tags") or {}
                if "rotate" in tags:
                    try:
                        rotation = abs(int(tags["rotate"]))
                    except ValueError:
                        pass
                if rotation in (90, 270) and width and height:
                    width, height = height, width
                if s.get("duration"):
                    try:
                        duration = int(float(s["duration"]))
                    except ValueError:
                        pass
                break
        if not duration:
            fmt_dur = (data.get("format") or {}).get("duration")
            if fmt_dur:
                try:
                    duration = int(float(fmt_dur))
                except ValueError:
                    pass
        return width, height, duration
    except Exception as e:
        logger.debug(f"ffprobe error for {path}: {e}")
        return 0, 0, 0


async def generate_video_thumbnail(video_path: str, thumb_dir: str, idx: int) -> Optional[str]:
    """Video uchun Telegram'ga mos 320px JPEG thumbnail yaratadi."""
    os.makedirs(thumb_dir, exist_ok=True)
    out_path = os.path.join(thumb_dir, f"vthumb_{idx:03d}.jpg")
    for seek in ("00:00:01", "00:00:00"):
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-ss",
                seek,
                "-i",
                video_path,
                "-vframes",
                "1",
                "-vf",
                "scale='min(320,iw)':-2",
                "-q:v",
                "4",
                out_path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=20.0)
            if os.path.isfile(out_path) and os.path.getsize(out_path) > 500:
                return out_path
        except Exception as e:
            logger.debug(f"ffmpeg thumbnail error: {e}")
    return None


def normalize_photo_for_telegram(photo_path: str) -> tuple[str, int, int]:
    """
    WebP/AVIF/juda katta PNG rasmlarni Telegram albomda muammosiz ko'rinadigan
    yuqori sifatli JPEG ga o'tkazadi va (path, width, height) qaytaradi.
    """
    ext = os.path.splitext(photo_path)[1].lower()
    try:
        with Image.open(photo_path) as img:
            width, height = img.size
            if ext in (".webp", ".avif", ".bmp") or (ext == ".png" and os.path.getsize(photo_path) > 9 * 1024 * 1024):
                jpg_path = os.path.splitext(photo_path)[0] + ".jpg"
                rgb = img.convert("RGB")
                rgb.save(jpg_path, format="JPEG", quality=93, optimize=True)
                try:
                    os.remove(photo_path)
                except OSError:
                    pass
                return jpg_path, width, height
            return photo_path, width, height
    except Exception as e:
        logger.debug(f"Pillow inspect warning for {photo_path}: {e}")
        return photo_path, 0, 0


def normalize_thumbnail_jpeg(thumb_path: Optional[str], thumb_dir: str) -> Optional[str]:
    """Telegram video/audio thumb'ini <= 320px JPEG formatga keltiradi."""
    if not thumb_path or not os.path.isfile(thumb_path):
        return None
    try:
        os.makedirs(thumb_dir, exist_ok=True)
        out_jpg = os.path.join(thumb_dir, "normalized_thumb.jpg")
        with Image.open(thumb_path) as img:
            img = img.convert("RGB")
            img.thumbnail((320, 320))
            img.save(out_jpg, format="JPEG", quality=88)
        if os.path.isfile(out_jpg) and os.path.getsize(out_jpg) <= 200 * 1024:
            return out_jpg
    except Exception as e:
        logger.debug(f"Thumbnail normalize error: {e}")
    return None


def tag_mp3_file(audio_path: str, title: str, artist: str = "", cover_path: Optional[str] = None):
    """MP3 faylga ID3 metadata va cover art yozadi."""
    if not audio_path or not audio_path.lower().endswith(".mp3") or not os.path.isfile(audio_path):
        return
    try:
        audio = MP3(audio_path, ID3=ID3)
        try:
            audio.add_tags()
        except Exception:
            pass
        if title:
            audio.tags.add(TIT2(encoding=3, text=title))
        if artist:
            audio.tags.add(TPE1(encoding=3, text=artist))
        if cover_path and os.path.isfile(cover_path):
            with open(cover_path, "rb") as f:
                audio.tags.add(
                    APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=f.read())
                )
        audio.save()
    except Exception as e:
        logger.debug(f"MP3 tagging warning: {e}")


async def collect_media_items(
    media_dir: str,
    thumb_dir: str,
    existing_thumb: Optional[str] = None,
    is_audio_only: bool = False,
    title: str = "",
    artist: str = "",
) -> list[MediaItem]:
    """
    media_dir ichidagi barcha haqiqiy media fayllarni tartib bilan yig'adi,
    sidecar/thumbnail/vaqtinchalik fayllarni chiqarib tashlaydi va metadata bilan boyitadi.
    """
    if not os.path.isdir(media_dir):
        return []

    raw_files = []
    for root, _, files in os.walk(media_dir):
        for fname in sorted(files):
            full = os.path.join(root, fname)
            ext = os.path.splitext(fname)[1].lower()
            if ext in IGNORE_EXTS or not os.path.isfile(full):
                continue
            if os.path.getsize(full) < 256:
                continue
            raw_files.append(full)

    # Tartibni saqlash (fayl nomi bo'yicha 001_, 002_, ...)
    raw_files.sort(key=lambda p: os.path.basename(p).lower())

    norm_thumb = normalize_thumbnail_jpeg(existing_thumb, thumb_dir)
    items: list[MediaItem] = []

    for idx, fpath in enumerate(raw_files):
        ext = os.path.splitext(fpath)[1].lower()

        if is_audio_only or ext in AUDIO_EXTS:
            if ext not in AUDIO_EXTS:
                continue
            _, _, dur = await probe_video_metadata(fpath)
            if ext == ".mp3":
                tag_mp3_file(fpath, title=title or os.path.splitext(os.path.basename(fpath))[0], artist=artist, cover_path=norm_thumb)
            items.append(
                MediaItem(
                    path=fpath,
                    kind=MediaKind.AUDIO,
                    order_index=idx,
                    duration=dur,
                    file_size=os.path.getsize(fpath),
                    thumbnail_path=norm_thumb,
                    title=title,
                )
            )
        elif ext in VIDEO_EXTS:
            w, h, dur = await probe_video_metadata(fpath)
            v_thumb = norm_thumb if (len(raw_files) == 1 and norm_thumb) else await generate_video_thumbnail(fpath, thumb_dir, idx)
            items.append(
                MediaItem(
                    path=fpath,
                    kind=MediaKind.VIDEO,
                    order_index=idx,
                    width=w,
                    height=h,
                    duration=dur,
                    file_size=os.path.getsize(fpath),
                    thumbnail_path=v_thumb,
                    title=title,
                )
            )
        elif ext in PHOTO_EXTS:
            final_path, w, h = normalize_photo_for_telegram(fpath)
            items.append(
                MediaItem(
                    path=final_path,
                    kind=MediaKind.PHOTO,
                    order_index=idx,
                    width=w,
                    height=h,
                    file_size=os.path.getsize(final_path),
                    title=title,
                )
            )

    return items
