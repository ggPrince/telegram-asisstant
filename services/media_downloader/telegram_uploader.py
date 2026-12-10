import asyncio
import html
import logging
import os
import time
from typing import Optional

from telethon.errors import FloodWaitError, MessageNotModifiedError
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo

from services.media_downloader.models import DownloadError, DownloadResult, MediaItem, MediaKind

logger = logging.getLogger("TelegramUploader")

# Oddiy Telegram akkaunt limiti ~2 GB (Premium 4 GB); xavfsiz chegara:
SAFE_TELEGRAM_LIMIT_BYTES = 1950 * 1024 * 1024
ALBUM_BATCH_SIZE = 10


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    for unit in ("KB", "MB", "GB"):
        num_bytes /= 1024.0
        if num_bytes < 1024.0:
            return f"{num_bytes:.1f} {unit}"
    return f"{num_bytes:.1f} TB"


class ThrottledProgress:
    """Status xabarini har >= 2.5 soniyada tahrirlab, FloodWait xavfini yo'qotadi."""

    def __init__(self, status_msg, min_interval: float = 2.5):
        self._msg = status_msg
        self._min_interval = min_interval
        self._last_edit = 0.0
        self._last_text = ""

    async def update(self, stage: str, percent: Optional[float] = None, detail: str = "", force: bool = False):
        now = time.monotonic()
        if not force and (now - self._last_edit) < self._min_interval:
            return

        if percent is not None:
            pct_clamped = max(0.0, min(100.0, percent))
            filled = int(pct_clamped // 10)
            bar = "▓" * filled + "░" * (10 - filled)
            pct_str = f" <code>{pct_clamped:.0f}%</code> [{bar}]"
        else:
            pct_str = ""

        det_str = f" • <i>{html.escape(detail)}</i>" if detail else ""
        text = f"📥 <b>{html.escape(stage)}</b>{pct_str}{det_str}"

        if text == self._last_text:
            return

        try:
            await self._msg.edit(text, parse_mode="html")
            self._last_edit = now
            self._last_text = text
        except MessageNotModifiedError:
            pass
        except FloodWaitError as fw:
            self._last_edit = now + fw.seconds
        except Exception:
            pass


def build_caption(result: DownloadResult) -> str:
    icon = "🎵" if result.is_audio_only else "🎬"
    if len(result.items) > 1:
        icon = "🖼" if all(i.kind == MediaKind.PHOTO for i in result.items) else "📦"

    title = (result.title or f"{result.platform.value} media").strip()
    if len(title) > 220:
        title = title[:217] + "..."

    lines = [f"{icon} <b>{html.escape(title)}</b>"]
    meta_bits = [f"🌐 {html.escape(result.platform.value)}"]
    if result.uploader:
        meta_bits.append(f"👤 {html.escape(result.uploader)}")
    if len(result.items) > 1:
        meta_bits.append(f"📎 {len(result.items)} ta fayl")
    lines.append(" • ".join(meta_bits))
    lines.append(f'🔗 <a href="{html.escape(result.source_url)}">Asl havola</a>')

    caption = "\n".join(lines)
    return caption[:1020]


async def _send_with_flood_retry(coro_factory):
    for attempt in range(2):
        try:
            return await coro_factory()
        except FloodWaitError as fw:
            if attempt == 0 and fw.seconds <= 45:
                logger.warning(f"Telegram upload FloodWait: {fw.seconds}s kutilmoqda.")
                await asyncio.sleep(fw.seconds + 1)
            else:
                raise


async def upload_download_result(
    client,
    chat_id: int,
    result: DownloadResult,
    progress: ThrottledProgress,
    reply_to: Optional[int] = None,
):
    """Yuklangan bitta media yoki ko'p mediali karuselni Telegramga sifatli va tartibli yuboradi."""
    items = [item for item in result.items if os.path.isfile(item.path)]
    if not items:
        raise DownloadError("⚠️ Yuboriladigan media fayllar topilmadi.")

    oversized = [i for i in items if i.file_size > SAFE_TELEGRAM_LIMIT_BYTES]
    if len(oversized) == len(items):
        raise DownloadError(
            f"⚠️ Fayl hajmi Telegram chegarasidan katta ({_human_size(oversized[0].file_size)})."
        )
    items = [i for i in items if i.file_size <= SAFE_TELEGRAM_LIMIT_BYTES]

    caption = build_caption(result)

    # 1. Bitta fayl holati (Video, Audio yoki Photo)
    if len(items) == 1:
        item = items[0]
        await progress.update("Telegramga yuborilmoqda", 0.0, _human_size(item.file_size), force=True)

        loop = asyncio.get_running_loop()

        def _up_cb(sent: int, total: int):
            if total > 0:
                pct = sent / total * 100.0
                loop.call_soon_threadsafe(
                    lambda p=pct: asyncio.create_task(
                        progress.update("Telegramga yuborilmoqda", p, _human_size(total))
                    )
                )

        kwargs = {
            "caption": caption,
            "parse_mode": "html",
            "reply_to": reply_to,
            "progress_callback": _up_cb,
        }

        if item.kind == MediaKind.VIDEO:
            kwargs["supports_streaming"] = True
            if item.thumbnail_path and os.path.isfile(item.thumbnail_path):
                kwargs["thumb"] = item.thumbnail_path
            if item.width > 0 and item.height > 0:
                kwargs["attributes"] = [
                    DocumentAttributeVideo(
                        duration=item.duration or 0,
                        w=item.width,
                        h=item.height,
                        supports_streaming=True,
                    )
                ]
        elif item.kind == MediaKind.AUDIO:
            if item.thumbnail_path and os.path.isfile(item.thumbnail_path):
                kwargs["thumb"] = item.thumbnail_path
            kwargs["attributes"] = [
                DocumentAttributeAudio(
                    duration=item.duration or 0,
                    title=(result.title or "Audio")[:128],
                    performer=(result.uploader or result.platform.value)[:128],
                )
            ]

        await _send_with_flood_retry(lambda: client.send_file(chat_id, file=item.path, **kwargs))
        return

    # 2. Ko'p mediali post / karusel holati (tartibni saqlab 10 tadan albom qilib yuborish)
    total_count = len(items)
    for start in range(0, total_count, ALBUM_BATCH_SIZE):
        batch = items[start : start + ALBUM_BATCH_SIZE]
        batch_paths = [i.path for i in batch]

        await progress.update(
            f"Albom yuborilmoqda ({start + 1}-{start + len(batch)}/{total_count})",
            (start / total_count) * 100.0,
            result.platform.value,
            force=True,
        )

        if start == 0:
            captions = [caption] + [""] * (len(batch_paths) - 1)
        else:
            captions = [""] * len(batch_paths)

        await _send_with_flood_retry(
            lambda bp=batch_paths, caps=captions: client.send_file(
                chat_id,
                file=bp,
                caption=caps,
                parse_mode="html",
                supports_streaming=True,
                reply_to=reply_to if start == 0 else None,
            )
        )
        if start + ALBUM_BATCH_SIZE < total_count:
            await asyncio.sleep(1.0)
