import asyncio
import json
import logging
import os
import re
import struct
import tempfile
from typing import Optional

from telethon import events
from telethon.tl.types import DocumentAttributeAudio

import config

logger = logging.getLogger("VoiceConverter")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

MAX_VOICE_SOURCE_BYTES = 500 * 1024 * 1024  # 500 MB
FFMPEG_TIMEOUT = 180.0


def parse_timestamp_seconds(raw: str) -> Optional[float]:
    """
    Vaqt belgisini soniyalarga o'giradi:
    '0:55' -> 55.0, '1:10' -> 70.0, '01:02:03' -> 3723.0, '45' -> 45.0, '1:10.5' -> 70.5
    """
    s = (raw or "").strip()
    if not s:
        return None

    if ":" in s:
        parts = s.split(":")
        if len(parts) not in (2, 3):
            return None
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        if any(x < 0 for x in nums):
            return None
        if len(nums) == 2:
            mins, secs = nums
            if secs >= 60:
                return None
            return mins * 60.0 + secs
        hrs, mins, secs = nums
        if mins >= 60 or secs >= 60:
            return None
        return hrs * 3600.0 + mins * 60.0 + secs

    try:
        val = float(s)
        return val if val >= 0 else None
    except ValueError:
        return None


def parse_tovoice_range(raw_args: str) -> tuple[Optional[float], Optional[float], str]:
    """
    '/tovoice [start] [end]' argumentlarini tahlil qiladi.
    Returns: (start_sec, end_sec, error_message)
    """
    text = (raw_args or "").strip()
    if not text:
        return None, None, ""

    # '0:55-1:10' yoki '0:55 - 1:10' formatini ham qabul qilish
    normalized = re.sub(r"\s*[-–—]\s*", " ", text)
    tokens = normalized.split()

    if len(tokens) > 2:
        return (
            None,
            None,
            "⚠️ Noto'g'ri format! Namuna:\n• `/tovoice` (to'liq)\n• `/tovoice 0:55 1:10` (kesib olish)\n• `/tovoice 0:55` (oxirigacha)",
        )

    start_sec = parse_timestamp_seconds(tokens[0])
    if start_sec is None:
        return None, None, f"⚠️ Boshlanish vaqti noto'g'ri: `{tokens[0]}` (namuna: `0:55`)"

    end_sec = None
    if len(tokens) == 2:
        end_sec = parse_timestamp_seconds(tokens[1])
        if end_sec is None:
            return None, None, f"⚠️ Tugash vaqti noto'g'ri: `{tokens[1]}` (namuna: `1:10`)"
        if end_sec <= start_sec:
            return None, None, "⚠️ Tugash vaqti boshlanish vaqtidan katta bo'lishi kerak! (masalan: `/tovoice 0:55 1:10`)"

    return start_sec, end_sec, ""


def format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def pack_telegram_waveform(samples_0_31: list[int]) -> bytes:
    """100 ta 5-bitli (0..31) amplitudani Telegram voice waveform baytlariga (63 bayt) o'raydi."""
    bits = 0
    bit_count = 0
    out = bytearray()
    for val in samples_0_31[:100]:
        v = max(0, min(31, int(val)))
        bits |= v << bit_count
        bit_count += 5
        while bit_count >= 8:
            out.append(bits & 0xFF)
            bits >>= 8
            bit_count -= 8
    if bit_count > 0:
        out.append(bits & 0xFF)
    return bytes(out)


async def generate_waveform_bytes(ogg_path: str) -> bytes:
    """ffmpeg PCM oqimidan haqiqiy Telegram voice waveform (5-bit packed) yasaydi."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-v",
            "quiet",
            "-i",
            ogg_path,
            "-ac",
            "1",
            "-ar",
            "4000",
            "-f",
            "s16le",
            "-",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        pcm, _ = await asyncio.wait_for(proc.communicate(), timeout=25.0)
        if not pcm or len(pcm) < 4:
            return b""
        n_samples = len(pcm) // 2
        ints = struct.unpack(f"<{n_samples}h", pcm[: n_samples * 2])
        bins = 100
        step = max(1, n_samples // bins)
        peaks = []
        for i in range(bins):
            start = i * step
            chunk = ints[start : start + step]
            if not chunk:
                peaks.append(0)
            else:
                peaks.append(max(abs(x) for x in chunk))
        max_peak = max(peaks) or 1
        scaled = [min(31, int(round((p / max_peak) * 31))) for p in peaks]
        return pack_telegram_waveform(scaled)
    except Exception as e:
        logger.debug(f"Waveform generation fallback: {e}")
        return b""


async def probe_duration_seconds(path: str) -> int:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        if proc.returncode == 0 and stdout:
            data = json.loads(stdout.decode("utf-8", errors="ignore"))
            dur = (data.get("format") or {}).get("duration")
            if dur:
                return max(1, int(round(float(dur))))
    except Exception:
        pass
    return 1


async def convert_to_voice_ogg(
    input_path: str,
    output_ogg: str,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> tuple[bool, str]:
    """Audio yoki videoni Telegram OGG Opus (48kHz mono) ovozli xabariga o'giradi."""
    cmd = ["ffmpeg", "-y"]
    if start_sec is not None:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", input_path])
    if end_sec is not None:
        dur = end_sec - (start_sec or 0.0)
        cmd.extend(["-t", f"{dur:.3f}"])

    cmd.extend(
        [
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-c:a",
            "libopus",
            "-b:a",
            "64k",
            "-vbr",
            "on",
            "-application",
            "voip",
            output_ogg,
        ]
    )

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        return False, "Konvertatsiya vaqti tugadi (timeout)."

    if proc.returncode != 0 or not os.path.isfile(output_ogg) or os.path.getsize(output_ogg) < 512:
        err = (stderr or b"").decode("utf-8", errors="ignore")[-180:].strip()
        if "does not contain any stream" in err.lower() or "matches no streams" in err.lower():
            return False, "Bu faylda audio (ovoz) yo'lagi topilmadi."
        return False, f"Konvertatsiya xatosi: {err or 'Noma`lum xato'}"

    return True, ""


def register_voice_converter_handlers(client):
    """Audio/Videoni Telegram ovozli xabariga (/tovoice [start] [end]) aylantirish."""

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/tovoice(?:\s+(.*))?$"))
    async def tovoice_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        raw_args = (event.pattern_match.group(1) or "").strip()

        if not event.is_reply:
            await event.edit(
                "🎤 **OVOZLI XABARGA AYLANTIRISH (`/tovoice`):**\n\n"
                "Istalgan MP3, audio, video yoki ovozli xabarga **Reply** qiling:\n"
                "• `/tovoice` — To'liq ovozli xabar qilish\n"
                "• `/tovoice 0:55 1:10` — Aynan `0:55` dan `1:10` gacha kesib ovozli xabar qilish\n"
                "• `/tovoice 0:55` — `0:55` dan oxirigacha ovozli xabar qilish"
            )
            return

        start_sec, end_sec, err_msg = parse_tovoice_range(raw_args)
        if err_msg:
            await event.edit(err_msg)
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg or not (
            reply_msg.audio
            or reply_msg.voice
            or reply_msg.video
            or reply_msg.video_note
            or reply_msg.document
        ):
            await event.edit("⚠️ Reply qilingan xabarda audio, qo'shiq yoki video topilmadi!")
            return

        fsize = getattr(reply_msg.file, "size", 0) or 0
        if fsize > MAX_VOICE_SOURCE_BYTES:
            await event.edit("⚠️ Fayl hajmi 500 MB dan katta!")
            return

        range_note = ""
        if start_sec is not None and end_sec is not None:
            range_note = f" (`{format_mmss(start_sec)} – {format_mmss(end_sec)}`)"
        elif start_sec is not None:
            range_note = f" (`{format_mmss(start_sec)}` dan)"

        await event.edit(f"🎤 *Ovozli xabar tayyorlanmoqda{range_note}...*")

        try:
            with tempfile.TemporaryDirectory(prefix="tovoice_") as tmp_dir:
                in_path = await reply_msg.download_media(file=os.path.join(tmp_dir, "input_media"))
                if not in_path or not os.path.isfile(in_path):
                    await event.edit("⚠️ Faylni yuklab bo'lmadi.")
                    return

                out_ogg = os.path.join(tmp_dir, "voice.ogg")
                ok, conv_err = await convert_to_voice_ogg(in_path, out_ogg, start_sec, end_sec)
                if not ok:
                    await event.edit(f"⚠️ {conv_err}")
                    return

                duration = await probe_duration_seconds(out_ogg)
                waveform = await generate_waveform_bytes(out_ogg)

                attrs = [
                    DocumentAttributeAudio(
                        duration=duration,
                        voice=True,
                        waveform=waveform if waveform else None,
                    )
                ]

                await client.send_file(
                    event.chat_id,
                    out_ogg,
                    voice_note=True,
                    attributes=attrs,
                    reply_to=reply_msg.id,
                )

            try:
                await event.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"/tovoice xatosi: {e}", exc_info=True)
            await event.edit(f"⚠️ Xatolik yuz berdi: `{str(e)[:180]}`")
