import asyncio
import logging
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import aiohttp
import emoji as emoji_lib
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont
from telethon import events
from telethon.errors import (
    ChatGuestSendForbiddenError,
    ChatSendStickersForbiddenError,
    ChatWriteForbiddenError,
    FloodWaitError,
)
from telethon.tl.functions.messages import GetCustomEmojiDocumentsRequest
from telethon.tl.types import (
    DocumentAttributeAudio,
    MessageEntityBold,
    MessageEntityBotCommand,
    MessageEntityCode,
    MessageEntityCustomEmoji,
    MessageEntityHashtag,
    MessageEntityMention,
    MessageEntityPre,
    MessageEntityStrike,
    MessageEntityTextUrl,
    MessageEntityUnderline,
    MessageEntityUrl,
    PhotoSize,
    PhotoSizeProgressive,
)

import config

logger = logging.getLogger("QuoteSticker")
TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))

FONT_REGULAR_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_MONO_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FALLBACK_FONT_PATHS = [
    "/usr/share/fonts/opentype/stix/STIXGeneral-Regular.otf",
    "/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]

EMOJI_CACHE_DIR = os.path.join("data", "emoji_cache", "apple")
CUSTOM_EMOJI_CACHE_DIR = os.path.join("data", "emoji_cache", "custom")
APPLE_EMOJI_CDN = "https://cdn.jsdelivr.net/npm/emoji-datasource-apple/img/apple/64/{code}.png"
TWEMOJI_CDN = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets/72x72/{code}.png"

# Telegram klassik peer ranglari (ism va avatar foni uchun)
PEER_COLORS_DARK = [
    ("#FF6B6B", "#D63031"),  # Qizil / Korall
    ("#FFA94D", "#E17055"),  # To'q sariq
    ("#B197FC", "#6C5CE7"),  # Binafsha
    ("#69DB7C", "#00B894"),  # Yashil
    ("#66D9E8", "#00CEC9"),  # Moviy-ko'k
    ("#74C0FC", "#0984E3"),  # Ko'k
    ("#F783AC", "#E84393"),  # Pushti
]

THEMES = {
    "dark": {
        "bubble": (24, 34, 45, 252),
        "text": (242, 245, 248, 255),
        "muted": (138, 154, 173, 255),
        "accent": (106, 178, 242, 255),
        "code_bg": (255, 255, 255, 22),
        "reply_bg": (255, 255, 255, 16),
        "voice_bg": (255, 255, 255, 18),
    },
    "light": {
        "bubble": (255, 255, 255, 253),
        "text": (20, 27, 36, 255),
        "muted": (122, 134, 148, 255),
        "accent": (22, 138, 205, 255),
        "code_bg": (0, 0, 0, 14),
        "reply_bg": (0, 0, 0, 12),
        "voice_bg": (0, 0, 0, 12),
    },
    "blue": {
        "bubble": (21, 44, 76, 252),
        "text": (242, 247, 255, 255),
        "muted": (145, 174, 210, 255),
        "accent": (125, 200, 255, 255),
        "code_bg": (255, 255, 255, 22),
        "reply_bg": (255, 255, 255, 18),
        "voice_bg": (255, 255, 255, 20),
    },
    "purple": {
        "bubble": (46, 29, 70, 252),
        "text": (246, 241, 255, 255),
        "muted": (180, 160, 212, 255),
        "accent": (196, 155, 255, 255),
        "code_bg": (255, 255, 255, 22),
        "reply_bg": (255, 255, 255, 18),
        "voice_bg": (255, 255, 255, 20),
    },
}

# Matn formatlash bitmasklari
STYLE_NORMAL = 0
STYLE_BOLD = 1
STYLE_CODE = 2
STYLE_ACCENT = 4
STYLE_STRIKE = 8
STYLE_UNDERLINE = 16


@lru_cache(maxsize=32)
def _load_font(path: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size=size)
    except Exception:
        pass
    return ImageFont.load_default()


@lru_cache(maxsize=16)
def _get_font_cmap(path: str) -> set[int]:
    try:
        if os.path.isfile(path):
            tt = TTFont(path, lazy=True)
            cmap = tt.getBestCmap() or {}
            keys = set(cmap.keys())
            tt.close()
            return keys
    except Exception:
        pass
    return set()


def _split_font_runs(text: str, primary_font) -> list[tuple[str, object]]:
    """
    Matnni har bir belgini aniq qo'llab-quvvatlaydigan shrift bo'laklariga ajratadi.
    Masalan: '𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗' (Matematik Unicode shrift) -> STIXGeneral/FreeSerif orqali chiziladi,
    hech bir shriftda bo'lmasa NFKC oddiy harfga o'giriladi.
    """
    if not text:
        return []
    primary_path = getattr(primary_font, "path", None)
    primary_size = int(getattr(primary_font, "size", 22) or 22)
    primary_cmap = _get_font_cmap(primary_path) if primary_path else set()

    if not primary_cmap:
        return [(text, primary_font)]

    runs: list[tuple[str, object]] = []
    cur_chars: list[str] = []
    cur_font = primary_font

    for ch in text:
        cp = ord(ch)
        if cp < 0x20 or cp in primary_cmap:
            target_font = primary_font
            out_ch = ch
        else:
            target_font = None
            for fb_path in FALLBACK_FONT_PATHS:
                if cp in _get_font_cmap(fb_path):
                    target_font = _load_font(fb_path, primary_size)
                    break
            if target_font is not None:
                out_ch = ch
            else:
                norm = unicodedata.normalize("NFKC", ch)
                out_ch = norm if norm else ch
                target_font = primary_font

        if target_font is cur_font:
            cur_chars.append(out_ch)
        else:
            if cur_chars:
                runs.append(("".join(cur_chars), cur_font))
            cur_chars = [out_ch]
            cur_font = target_font

    if cur_chars:
        runs.append(("".join(cur_chars), cur_font))
    return runs


def _measure_text_with_fallback(draw: ImageDraw.ImageDraw, text: str, primary_font) -> float:
    return sum(draw.textlength(seg, font=f) for seg, f in _split_font_runs(text, primary_font))


def _draw_text_with_fallback(
    draw: ImageDraw.ImageDraw, x: float, y: float, text: str, primary_font, fill
) -> float:
    cur_x = float(x)
    for seg, f in _split_font_runs(text, primary_font):
        draw.text((cur_x, y), seg, font=f, fill=fill)
        cur_x += draw.textlength(seg, font=f)
    return cur_x - float(x)


def _hex_to_rgba(hex_str: str, alpha: int = 255) -> tuple[int, int, int, int]:
    h = hex_str.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def _get_initials(name: str) -> str:
    cleaned = emoji_lib.replace_emoji(name or "", replace="")
    cleaned = unicodedata.normalize("NFKC", cleaned).strip()
    words = [w for w in re.split(r"\s+", cleaned) if w]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][0].upper()
    return (words[0][0] + words[-1][0]).upper()


def emoji_to_twemoji_codes(em: str) -> list[str]:
    """Emoji belgisidan fayl nomlari variantlarini (fe0f bilan va fe0f siz) qaytaradi."""
    if not em:
        return []
    full = "-".join(f"{ord(c):x}" for c in em)
    no_fe0f = "-".join(f"{ord(c):x}" for c in em if ord(c) != 0xFE0F)
    out = []
    if full:
        out.append(full)
    if no_fe0f and no_fe0f not in out:
        out.append(no_fe0f)
    return out


async def prefetch_twemoji_images(texts: list[str]) -> dict[str, str]:
    """Matnlardagi barcha Unicode emojilar (jumladan 🫆) uchun Apple iOS PNG rasmlarini yuklab keshlaydi."""
    unique_emojis: set[str] = set()
    for t in texts:
        if not t:
            continue
        for item in emoji_lib.emoji_list(t):
            unique_emojis.add(item["emoji"])

    if not unique_emojis:
        return {}

    os.makedirs(EMOJI_CACHE_DIR, exist_ok=True)
    result: dict[str, str] = {}
    to_fetch: list[str] = []

    for em in unique_emojis:
        codes = emoji_to_twemoji_codes(em)
        cached = None
        for code in codes:
            candidate = os.path.join(EMOJI_CACHE_DIR, f"{code}.png")
            if os.path.isfile(candidate) and os.path.getsize(candidate) > 50:
                cached = candidate
                break
        if cached:
            result[em] = cached
        elif codes:
            to_fetch.append(em)

    if not to_fetch:
        return result

    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async def _fetch_one(em: str):
                codes = emoji_to_twemoji_codes(em)
                for cdn in (APPLE_EMOJI_CDN, TWEMOJI_CDN):
                    for code in codes:
                        url = cdn.format(code=code)
                        try:
                            async with session.get(url) as resp:
                                if resp.status == 200:
                                    data = await resp.read()
                                    if len(data) > 50:
                                        path = os.path.join(EMOJI_CACHE_DIR, f"{code}.png")
                                        with open(path, "wb") as f:
                                            f.write(data)
                                        result[em] = path
                                        return
                        except Exception:
                            continue

            await asyncio.gather(*[_fetch_one(em) for em in to_fetch], return_exceptions=True)
    except Exception as exc:
        logger.debug(f"Emoji CDN yuklashda xatolik: {exc}")

    return result


def utf16_span_to_py(text: str, offset: int, length: int) -> tuple[int, int]:
    """Telegram UTF-16 entity offset/length ni Python string indeksiga o'giradi."""
    if not text or length <= 0:
        return 0, 0
    b = text.encode("utf-16-le")
    start_py = len(b[: max(0, offset) * 2].decode("utf-16-le", errors="ignore"))
    end_py = len(b[: max(0, offset + length) * 2].decode("utf-16-le", errors="ignore"))
    return start_py, end_py


def extract_style_map(text: str, entities) -> list[int]:
    """Har bir belgi uchun formatlash bitmaskini (bold, code, accent, strike, underline) hisoblaydi."""
    n = len(text or "")
    styles = [STYLE_NORMAL] * n
    if not text or not entities:
        return styles

    for ent in entities:
        flag = STYLE_NORMAL
        if isinstance(ent, MessageEntityBold):
            flag = STYLE_BOLD
        elif isinstance(ent, (MessageEntityCode, MessageEntityPre)):
            flag = STYLE_CODE
        elif isinstance(
            ent,
            (
                MessageEntityMention,
                MessageEntityHashtag,
                MessageEntityBotCommand,
                MessageEntityUrl,
                MessageEntityTextUrl,
            ),
        ):
            flag = STYLE_ACCENT
        elif isinstance(ent, MessageEntityStrike):
            flag = STYLE_STRIKE
        elif isinstance(ent, MessageEntityUnderline):
            flag = STYLE_UNDERLINE

        if flag == STYLE_NORMAL:
            continue
        s, e = utf16_span_to_py(text, int(ent.offset), int(ent.length))
        for i in range(max(0, s), min(n, e)):
            styles[i] |= flag
    return styles


def tokenize_rich_text(
    text: str,
    emoji_map: dict[str, str] | None = None,
    custom_spans: list[tuple[int, int, str]] | None = None,
    style_map: list[int] | None = None,
) -> list[tuple[str, str, int]]:
    """
    Matnni ('text', str, style_mask) va ('img', path, 0) tokenlariga ajratadi.
    Telegram Premium custom emojilar, Apple iOS Unicode emojilar (🫆, 🔥, 🇺🇿) va formatlashni saqlaydi.
    """
    if not text:
        return []
    e_map = emoji_map or {}
    spans = sorted(custom_spans or [], key=lambda x: x[0])
    n = len(text)
    s_map = style_map if (style_map and len(style_map) == n) else [STYLE_NORMAL] * n

    tokens: list[tuple[str, str, int]] = []
    pos = 0

    # 1. Custom emoji oraliqlarini ajratish
    raw_chunks: list[tuple[bool, int, int, str]] = []
    for start, end, path in spans:
        if start < pos or start >= n:
            continue
        if start > pos:
            raw_chunks.append((False, pos, start, text[pos:start]))
        if path and os.path.isfile(path):
            raw_chunks.append((True, start, end, path))
        else:
            raw_chunks.append((False, start, end, text[start:end]))
        pos = max(pos, end)
    if pos < n:
        raw_chunks.append((False, pos, n, text[pos:]))

    def _emit_styled_text(seg: str, base_idx: int):
        if not seg:
            return
        run_style = s_map[base_idx] if base_idx < n else STYLE_NORMAL
        run_chars = [seg[0]]
        for offset_i in range(1, len(seg)):
            st = s_map[base_idx + offset_i] if (base_idx + offset_i) < n else STYLE_NORMAL
            if st == run_style:
                run_chars.append(seg[offset_i])
            else:
                tokens.append(("text", "".join(run_chars), run_style))
                run_style = st
                run_chars = [seg[offset_i]]
        if run_chars:
            tokens.append(("text", "".join(run_chars), run_style))

    # 2. Oddiy qismlar ichidan Unicode emojilarni ajratish
    for is_custom_img, chunk_start, _chunk_end, chunk in raw_chunks:
        if is_custom_img:
            tokens.append(("img", chunk, STYLE_NORMAL))
            continue
        e_matches = emoji_lib.emoji_list(chunk)
        if not e_matches:
            _emit_styled_text(chunk, chunk_start)
            continue
        c_pos = 0
        for m in e_matches:
            ms, me, em = m["match_start"], m["match_end"], m["emoji"]
            if ms > c_pos:
                _emit_styled_text(chunk[c_pos:ms], chunk_start + c_pos)
            img_path = e_map.get(em)
            if img_path and os.path.isfile(img_path):
                tokens.append(("img", img_path, STYLE_NORMAL))
            else:
                _emit_styled_text(em, chunk_start + ms)
            c_pos = me
        if c_pos < len(chunk):
            _emit_styled_text(chunk[c_pos:], chunk_start + c_pos)

    return tokens


def _pick_token_font(style: int, font_reg, font_bold, font_mono):
    if style & STYLE_CODE:
        return font_mono
    if style & STYLE_BOLD:
        return font_bold
    return font_reg


def _measure_tokens_width(
    draw: ImageDraw.ImageDraw,
    tokens: list[tuple[str, str, int]],
    font_reg,
    font_bold,
    font_mono,
    emoji_px: int,
) -> float:
    total = 0.0
    for kind, val, style in tokens:
        if kind == "img":
            total += emoji_px + 2
        elif val:
            f = _pick_token_font(style, font_reg, font_bold, font_mono)
            total += _measure_text_with_fallback(draw, val, f)
    return total


def _wrap_rich_text(
    draw: ImageDraw.ImageDraw,
    tokens: list[tuple[str, str, int]],
    font_reg,
    font_bold,
    font_mono,
    emoji_px: int,
    max_width: int,
    max_lines: int = 12,
) -> list[list[tuple[str, str, int]]]:
    """Matn, formatlash va emojilarni piksel kengligi bo'yicha aniq qatorlarga bo'ladi."""
    if not tokens:
        return [[("text", "", STYLE_NORMAL)]]

    lines: list[list[tuple[str, str, int]]] = []
    cur_line: list[tuple[str, str, int]] = []
    cur_w = 0.0

    def _flush_line():
        nonlocal cur_line, cur_w
        lines.append(cur_line)
        cur_line = []
        cur_w = 0.0

    paragraphs: list[list[tuple[str, str, int]]] = [[]]
    for kind, val, style in tokens:
        if kind == "img":
            paragraphs[-1].append((kind, val, style))
        else:
            parts = val.replace("\r\n", "\n").split("\n")
            for idx, part in enumerate(parts):
                if part:
                    paragraphs[-1].append(("text", part, style))
                if idx < len(parts) - 1:
                    paragraphs.append([])

    for para in paragraphs:
        if len(lines) >= max_lines:
            break
        if not para:
            _flush_line()
            continue

        units: list[tuple[str, str, int]] = []
        for kind, val, style in para:
            if kind == "img":
                units.append(("img", val, style))
            else:
                for piece in re.findall(r"\S+\s*|\s+", val):
                    units.append(("text", piece, style))

        for kind, val, style in units:
            if len(lines) >= max_lines:
                break
            if kind == "img":
                uw = float(emoji_px + 2)
                if cur_line and cur_w + uw > max_width:
                    _flush_line()
                    if len(lines) >= max_lines:
                        break
                cur_line.append(("img", val, style))
                cur_w += uw
            else:
                f = _pick_token_font(style, font_reg, font_bold, font_mono)
                uw = _measure_text_with_fallback(draw, val, f)
                if not cur_line and val.strip() == "":
                    continue
                if cur_line and cur_w + uw > max_width:
                    _flush_line()
                    if len(lines) >= max_lines:
                        break
                    val = val.lstrip()
                    if not val:
                        continue
                    uw = _measure_text_with_fallback(draw, val, f)
                if uw <= max_width:
                    cur_line.append(("text", val, style))
                    cur_w += uw
                else:
                    chunk = ""
                    for ch in val:
                        cw = _measure_text_with_fallback(draw, chunk + ch, f)
                        if cw <= max_width or not chunk:
                            chunk += ch
                        else:
                            cur_line.append(("text", chunk, style))
                            _flush_line()
                            if len(lines) >= max_lines:
                                chunk = ""
                                break
                            chunk = ch
                    if chunk and len(lines) < max_lines:
                        cur_line.append(("text", chunk, style))
                        cur_w = _measure_text_with_fallback(draw, chunk, f)

        if len(lines) < max_lines:
            _flush_line()

    if not lines:
        return [[("text", "", STYLE_NORMAL)]]
    return lines[:max_lines]


def _draw_rich_tokens(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    tokens: list[tuple[str, str, int]],
    font_reg,
    font_bold,
    font_mono,
    default_fill: tuple[int, int, int, int],
    accent_fill: tuple[int, int, int, int],
    code_bg: tuple[int, int, int, int],
    emoji_px: int,
    emoji_img_cache: dict[tuple[str, int], Image.Image],
):
    cur_x = float(x)
    y_em = int(round(y + 1))
    for kind, val, style in tokens:
        if kind == "img":
            cache_key = (val, emoji_px)
            em_im = emoji_img_cache.get(cache_key)
            if em_im is None:
                try:
                    with Image.open(val) as src:
                        em_im = src.convert("RGBA").resize((emoji_px, emoji_px), Image.Resampling.LANCZOS)
                        emoji_img_cache[cache_key] = em_im
                except Exception:
                    em_im = None
            if em_im is not None:
                img.paste(em_im, (int(round(cur_x + 1)), y_em), em_im)
            cur_x += emoji_px + 2
        elif val:
            f = _pick_token_font(style, font_reg, font_bold, font_mono)
            tw = _measure_text_with_fallback(draw, val, f)
            fill = accent_fill if (style & STYLE_ACCENT) else default_fill
            if style & STYLE_CODE:
                draw.rounded_rectangle(
                    (cur_x - 2, y - 1, cur_x + tw + 2, y + emoji_px + 1),
                    radius=4,
                    fill=code_bg,
                )
            _draw_text_with_fallback(draw, cur_x, y, val, f, fill)
            if style & STYLE_STRIKE:
                mid_y = y + emoji_px * 0.52
                draw.line((cur_x, mid_y, cur_x + tw, mid_y), fill=fill, width=2)
            if style & STYLE_UNDERLINE:
                bot_y = y + emoji_px + 1
                draw.line((cur_x, bot_y, cur_x + tw, bot_y), fill=fill, width=1)
            cur_x += tw


def _make_circular_avatar(
    avatar_path: str | None,
    size: int,
    display_name: str,
    peer_id: int,
) -> Image.Image:
    """4x supersampling bilan silliq doira avatar (yoki bosh harfli avatar) yaratadi."""
    scale = 4
    big = size * scale
    _, bg_hex = PEER_COLORS_DARK[abs(peer_id) % len(PEER_COLORS_DARK)]

    if avatar_path and os.path.isfile(avatar_path):
        try:
            with Image.open(avatar_path) as src:
                src = src.convert("RGBA")
                w, h = src.size
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                cropped = src.crop((left, top, left + side, top + side))
                avatar_big = cropped.resize((big, big), Image.Resampling.LANCZOS)
        except Exception:
            avatar_big = None
    else:
        avatar_big = None

    if avatar_big is None:
        avatar_big = Image.new("RGBA", (big, big), _hex_to_rgba(bg_hex, 255))
        draw = ImageDraw.Draw(avatar_big)
        initials = _get_initials(display_name)
        font = _load_font(FONT_BOLD_PATH, int(big * 0.40))
        bbox = draw.textbbox((0, 0), initials, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (big - tw) // 2 - bbox[0]
        ty = (big - th) // 2 - bbox[1]
        draw.text((tx, ty), initials, font=font, fill=(255, 255, 255, 255))

    mask = Image.new("L", (big, big), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.ellipse((0, 0, big - 1, big - 1), fill=255)

    out_big = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out_big.paste(avatar_big, (0, 0), mask)
    return out_big.resize((size, size), Image.Resampling.LANCZOS)


def _round_image_corners(src_img: Image.Image, radius: int = 12) -> Image.Image:
    rgba = src_img.convert("RGBA")
    w, h = rgba.size
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(rgba, (0, 0), mask)
    return out


def _draw_bubble_with_tail(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    radius: int,
    fill: tuple[int, int, int, int],
):
    """Telegram uslubidagi yumaloq burchakli bubble va pastki chap dumcha (speech tail)."""
    draw.rounded_rectangle((x1, y1, x2, y2), radius=radius, fill=fill)
    # Pastki chap tarafga yumshoq Telegram tail
    tail = [
        (x1 + 2, y2 - 18),
        (x1 - 8, y2 - 2),
        (x1 + 14, y2),
    ]
    draw.polygon(tail, fill=fill)


def render_quote_sticker(
    sender_name: str,
    text: str,
    peer_id: int = 1,
    avatar_path: str | None = None,
    time_str: str = "",
    reply_author: str = "",
    reply_snippet: str = "",
    theme_name: str = "dark",
    emoji_map: dict[str, str] | None = None,
    custom_emoji_spans: list[tuple[int, int, str]] | None = None,
    reply_custom_emoji_spans: list[tuple[int, int, str]] | None = None,
    style_map: list[int] | None = None,
    status_emoji_path: str | None = None,
    forwarded_from: str = "",
    sticker_image_path: str | None = None,
    media_preview_path: str | None = None,
    media_is_video: bool = False,
    voice_duration: int | None = None,
) -> Image.Image:
    """
    @QuotLyBot darajasida (va undan ham boy) 512px WEBP Telegram stikerini chizadi:
    - Apple iOS emojilar (🫆 va b.)
    - Telegram Premium Custom Emojis (matn, reply va ism yonidagi status badge)
    - Bold / Code / Mention / Hashtag / Link / Strike / Underline formatlash
    - Stiker, Rasm/Video preview va Ovozli xabar to'lqini
    """
    theme = THEMES.get(theme_name, THEMES["dark"])
    name_hex_dark, name_hex_light = PEER_COLORS_DARK[abs(peer_id) % len(PEER_COLORS_DARK)]
    name_color = _hex_to_rgba(name_hex_light if theme_name == "light" else name_hex_dark, 255)

    canvas_w = 512
    pad_outer = 10
    avatar_size = 56
    gap_avatar = 14

    bubble_x = pad_outer + avatar_size + gap_avatar
    bubble_max_w = canvas_w - bubble_x - pad_outer
    pad_x = 18
    pad_y = 14
    content_max_w = bubble_max_w - (pad_x * 2)

    font_name = _load_font(FONT_BOLD_PATH, 21)
    font_fwd = _load_font(FONT_REGULAR_PATH, 15)
    font_text = _load_font(FONT_REGULAR_PATH, 22)
    font_text_bold = _load_font(FONT_BOLD_PATH, 22)
    font_text_mono = _load_font(FONT_MONO_PATH, 20)
    font_time = _load_font(FONT_REGULAR_PATH, 14)
    font_reply_name = _load_font(FONT_BOLD_PATH, 16)
    font_reply_text = _load_font(FONT_REGULAR_PATH, 16)

    emoji_px_name = 22
    emoji_px_text = 24
    emoji_px_reply = 17
    emoji_img_cache: dict[tuple[str, int], Image.Image] = {}

    tmp_img = Image.new("RGBA", (canvas_w, 600), (0, 0, 0, 0))
    tmp_draw = ImageDraw.Draw(tmp_img)

    # 1. Ism + Premium status badge
    safe_name = (sender_name or "Foydalanuvchi").strip()[:36]
    name_tokens = tokenize_rich_text(safe_name, emoji_map=emoji_map)
    if status_emoji_path and os.path.isfile(status_emoji_path):
        name_tokens.append(("text", " ", STYLE_NORMAL))
        name_tokens.append(("img", status_emoji_path, STYLE_NORMAL))
    name_w = _measure_tokens_width(tmp_draw, name_tokens, font_name, font_name, font_name, emoji_px_name)
    name_h = 25

    # Forwarded header
    fwd_h = 0
    fwd_w = 0.0
    fwd_label = ""
    if forwarded_from:
        fwd_label = f"Forwarded from {forwarded_from.strip()[:30]}"
        fwd_w = tmp_draw.textlength(fwd_label, font=font_fwd)
        fwd_h = 20

    # Reply bloki
    has_reply = bool(reply_author and reply_snippet)
    reply_h = 0
    reply_w = 0
    r_auth_tokens: list[tuple[str, str, int]] = []
    r_snip_tokens: list[tuple[str, str, int]] = []
    if has_reply:
        r_auth = reply_author.strip()[:28]
        r_snip = reply_snippet.replace("\n", " ").strip()[:36]
        if len(reply_snippet.strip()) > 36:
            r_snip += "..."
        r_auth_tokens = tokenize_rich_text(r_auth, emoji_map=emoji_map)
        r_snip_tokens = tokenize_rich_text(
            r_snip, emoji_map=emoji_map, custom_spans=reply_custom_emoji_spans
        )
        ra_w = _measure_tokens_width(tmp_draw, r_auth_tokens, font_reply_name, font_reply_name, font_reply_name, emoji_px_reply)
        rs_w = _measure_tokens_width(tmp_draw, r_snip_tokens, font_reply_text, font_reply_text, font_reply_text, emoji_px_reply)
        reply_w = min(content_max_w, int(max(ra_w, rs_w)) + 22)
        reply_h = 44

    # Media/Stiker/Voice tayyorlash
    sticker_im: Image.Image | None = None
    if sticker_image_path and os.path.isfile(sticker_image_path):
        try:
            with Image.open(sticker_image_path) as s_raw:
                s_rgba = s_raw.convert("RGBA")
                s_rgba.thumbnail((190, 190), Image.Resampling.LANCZOS)
                sticker_im = s_rgba
        except Exception:
            sticker_im = None

    media_im: Image.Image | None = None
    if sticker_im is None and media_preview_path and os.path.isfile(media_preview_path):
        try:
            with Image.open(media_preview_path) as m_raw:
                m_rgba = m_raw.convert("RGBA")
                m_rgba.thumbnail((content_max_w, 210), Image.Resampling.LANCZOS)
                media_im = _round_image_corners(m_rgba, radius=12)
                if media_is_video:
                    md = ImageDraw.Draw(media_im)
                    mw, mh = media_im.size
                    cx, cy = mw // 2, mh // 2
                    r_play = 22
                    md.ellipse((cx - r_play, cy - r_play, cx + r_play, cy + r_play), fill=(0, 0, 0, 155))
                    md.polygon([(cx - 6, cy - 10), (cx - 6, cy + 10), (cx + 11, cy)], fill=(255, 255, 255, 240))
        except Exception:
            media_im = None

    has_voice = sticker_im is None and media_im is None and voice_duration is not None
    voice_h = 46 if has_voice else 0
    voice_w = 240 if has_voice else 0

    time_label = time_str or datetime.now(TZ).strftime("%H:%M")
    time_w = tmp_draw.textlength(time_label, font=font_time)

    # Matn qatorlari (stiker bo'lsa matn kerak emas; rasm/video caption bo'lsa chizamiz)
    wrapped_lines: list[list[tuple[str, str, int]]] = []
    max_line_w = 0.0
    show_text = sticker_im is None and bool(text and not (has_voice and text == "[🎤 Ovozli xabar]"))
    if media_im is not None and text in ("[🖼 Rasm]", "[🎬 Video]"):
        show_text = False

    if show_text:
        text_tokens = tokenize_rich_text(
            text, emoji_map=emoji_map, custom_spans=custom_emoji_spans, style_map=style_map
        )
        max_ln = 6 if media_im is not None else 11
        wrapped_lines = _wrap_rich_text(
            tmp_draw, text_tokens, font_text, font_text_bold, font_text_mono, emoji_px_text, content_max_w, max_lines=max_ln
        )
        for ln_tokens in wrapped_lines:
            lw = _measure_tokens_width(tmp_draw, ln_tokens, font_text, font_text_bold, font_text_mono, emoji_px_text)
            max_line_w = max(max_line_w, lw)

    media_w = float(sticker_im.size[0]) if sticker_im else (float(media_im.size[0]) if media_im else float(voice_w))
    media_h = (sticker_im.size[1] + 4) if sticker_im else ((media_im.size[1] + (8 if wrapped_lines else 4)) if media_im else (voice_h + (6 if wrapped_lines else 0)))

    needed_content_w = max(name_w, fwd_w, max_line_w, float(reply_w), media_w, time_w + 42)
    bubble_w = min(bubble_max_w, max(190, int(needed_content_w) + pad_x * 2))

    line_h = 30
    text_block_h = len(wrapped_lines) * line_h
    if wrapped_lines:
        last_line_w = _measure_tokens_width(
            tmp_draw, wrapped_lines[-1], font_text, font_text_bold, font_text_mono, emoji_px_text
        )
        extra_time_row = 18 if (last_line_w + time_w + 20 > bubble_w - pad_x * 2) else 6
    else:
        extra_time_row = 18

    bubble_h = (
        pad_y
        + name_h
        + (fwd_h + 2 if fwd_h else 0)
        + 6
        + (reply_h + 8 if has_reply else 0)
        + media_h
        + text_block_h
        + extra_time_row
        + pad_y
    )

    canvas_h = max(avatar_size + pad_outer * 2, bubble_h + pad_outer * 2)
    img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 1. Avatar
    avatar_img = _make_circular_avatar(avatar_path, avatar_size, safe_name, peer_id)
    avatar_y = canvas_h - pad_outer - avatar_size
    img.paste(avatar_img, (pad_outer, avatar_y), avatar_img)

    # 2. Bubble + Speech Tail
    bubble_y = pad_outer
    _draw_bubble_with_tail(
        draw, bubble_x, bubble_y, bubble_x + bubble_w, bubble_y + bubble_h, radius=20, fill=theme["bubble"]
    )

    # 3. Ism (+ Premium Status Badge)
    cur_x = bubble_x + pad_x
    cur_y = bubble_y + pad_y
    _draw_rich_tokens(
        img, draw, cur_x, cur_y, name_tokens, font_name, font_name, font_name,
        name_color, name_color, theme["code_bg"], emoji_px_name, emoji_img_cache
    )
    cur_y += name_h

    # Forwarded from
    if fwd_label:
        draw.text((cur_x, cur_y), fwd_label, font=font_fwd, fill=theme["muted"])
        cur_y += fwd_h + 2
    cur_y += 6

    # 4. Reply bloki
    if has_reply:
        draw.rounded_rectangle(
            (cur_x, cur_y, cur_x + reply_w, cur_y + reply_h),
            radius=8,
            fill=theme["reply_bg"],
        )
        draw.rectangle(
            (cur_x, cur_y + 4, cur_x + 3, cur_y + reply_h - 4),
            fill=name_color,
        )
        _draw_rich_tokens(
            img, draw, cur_x + 10, cur_y + 4, r_auth_tokens, font_reply_name, font_reply_name, font_reply_name,
            name_color, name_color, theme["code_bg"], emoji_px_reply, emoji_img_cache
        )
        _draw_rich_tokens(
            img, draw, cur_x + 10, cur_y + 23, r_snip_tokens, font_reply_text, font_reply_text, font_reply_text,
            theme["muted"], theme["accent"], theme["code_bg"], emoji_px_reply, emoji_img_cache
        )
        cur_y += reply_h + 8

    # 5. Media / Stiker / Voice
    if sticker_im is not None:
        img.paste(sticker_im, (cur_x, cur_y), sticker_im)
        cur_y += sticker_im.size[1] + 4
    elif media_im is not None:
        img.paste(media_im, (cur_x, cur_y), media_im)
        cur_y += media_im.size[1] + (8 if wrapped_lines else 4)
    elif has_voice:
        vw = min(content_max_w, voice_w)
        draw.rounded_rectangle((cur_x, cur_y, cur_x + vw, cur_y + voice_h), radius=12, fill=theme["voice_bg"])
        # Play doira
        px, py = cur_x + 22, cur_y + voice_h // 2
        draw.ellipse((px - 14, py - 14, px + 14, py + 14), fill=theme["accent"])
        draw.polygon([(px - 4, py - 6), (px - 4, py + 6), (px + 7, py)], fill=(255, 255, 255, 255))
        # Waveform chiziqlari
        bars = [6, 12, 18, 10, 22, 16, 8, 20, 14, 18, 9, 15, 21, 12, 7, 13, 10]
        bx = cur_x + 46
        for bh in bars:
            if bx + 4 > cur_x + vw - 46:
                break
            draw.rounded_rectangle((bx, py - bh // 2, bx + 3, py + bh // 2), radius=1, fill=theme["accent"])
            bx += 7
        dm, ds = divmod(max(0, int(voice_duration or 0)), 60)
        dur_str = f"{dm}:{ds:02d}"
        draw.text((cur_x + vw - 38, py - 7), dur_str, font=font_time, fill=theme["muted"])
        cur_y += voice_h + (6 if wrapped_lines else 0)

    # 6. Matn qatorlari
    for ln_tokens in wrapped_lines:
        if ln_tokens:
            _draw_rich_tokens(
                img, draw, cur_x, cur_y, ln_tokens, font_text, font_text_bold, font_text_mono,
                theme["text"], theme["accent"], theme["code_bg"], emoji_px_text, emoji_img_cache
            )
        cur_y += line_h

    # 7. Vaqt
    time_x = bubble_x + bubble_w - pad_x - time_w
    time_y = bubble_y + bubble_h - pad_y - 14
    draw.text((time_x, time_y), time_label, font=font_time, fill=theme["muted"])

    # Telegram stiker talabi: max(w, h) <= 512
    w, h = img.size
    if h > 512:
        new_h = 512
        new_w = max(1, int(round((w * 512) / h)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    return img


def _describe_media_fallback(msg) -> str:
    if getattr(msg, "photo", None):
        return "[🖼 Rasm]"
    if getattr(msg, "video", None):
        return "[🎬 Video]"
    if getattr(msg, "voice", None):
        return "[🎤 Ovozli xabar]"
    if getattr(msg, "audio", None):
        return "[🎵 Audio]"
    if getattr(msg, "sticker", None):
        return "[🎭 Stiker]"
    if getattr(msg, "document", None):
        return "[📎 Fayl]"
    return "[Bo'sh xabar]"


GROUP_CHAT_COOLDOWN_SEC = 1.5
GROUP_USER_COOLDOWN_SEC = 2.0
_last_group_chat_ts: dict[int, float] = {}
_last_group_user_ts: dict[tuple[int, int], float] = {}


def parse_quote_args(raw_arg: str, allow_custom_text: bool = True) -> tuple[str, str]:
    """
    '/q [theme] [custom_text]' argumentlarini ajratadi.
    Guruhdagi boshqa a'zolar uchun allow_custom_text=False (faqat mavzu tanlash, soxta matn kiritish bloklanadi).
    """
    arg = (raw_arg or "").strip()
    if not arg:
        return "dark", ""
    parts = arg.split(maxsplit=1)
    if parts[0].lower() in THEMES:
        theme = parts[0].lower()
        custom = parts[1].strip() if (allow_custom_text and len(parts) > 1) else ""
        return theme, custom
    return "dark", (arg if allow_custom_text else "")


def check_group_quote_cooldown(chat_id: int, sender_id: int, now: float | None = None) -> bool:
    """Anti-spam: guruhda /q haddan tashqari tez chaqirilishining oldini oladi."""
    ts = time.monotonic() if now is None else now
    last_chat = _last_group_chat_ts.get(chat_id, 0.0)
    last_user = _last_group_user_ts.get((chat_id, sender_id), 0.0)
    if (ts - last_chat) < GROUP_CHAT_COOLDOWN_SEC or (ts - last_user) < GROUP_USER_COOLDOWN_SEC:
        return False
    _last_group_chat_ts[chat_id] = ts
    _last_group_user_ts[(chat_id, sender_id)] = ts
    return True


def _pick_best_photo_thumb(thumbs):
    """PhotoPathSize/VideoSize ni chetlab o'tib, eng sifatli PhotoSize/PhotoSizeProgressive thumb ni tanlaydi."""
    best = None
    best_area = -1
    for t in thumbs or []:
        if isinstance(t, (PhotoSize, PhotoSizeProgressive)):
            area = int(getattr(t, "w", 0) or 0) * int(getattr(t, "h", 0) or 0)
            if area >= best_area:
                best_area = area
                best = t
    return best


async def fetch_custom_emoji_paths(client, doc_ids: list[int], tmp_dir: str) -> dict[int, str]:
    """Telegram Premium custom emoji hujjatlarini keshlab yuklaydi (static webp, tgs thumb, webm kadr)."""
    unique_ids = list({int(d) for d in doc_ids if d})
    if not unique_ids:
        return {}

    os.makedirs(CUSTOM_EMOJI_CACHE_DIR, exist_ok=True)
    result: dict[int, str] = {}
    to_fetch: list[int] = []

    for did in unique_ids:
        for ext in ("webp", "png"):
            cand = os.path.join(CUSTOM_EMOJI_CACHE_DIR, f"{did}.{ext}")
            if os.path.isfile(cand) and os.path.getsize(cand) > 50:
                result[did] = cand
                break
        else:
            to_fetch.append(did)

    if not to_fetch:
        return result

    try:
        docs = await client(GetCustomEmojiDocumentsRequest(document_id=to_fetch))
        for doc in docs:
            did = int(getattr(doc, "id", 0))
            if not did:
                continue
            mime = (getattr(doc, "mime_type", "") or "").lower()
            out_webp = os.path.join(CUSTOM_EMOJI_CACHE_DIR, f"{did}.webp")

            dl = None
            if mime == "image/webp":
                dl = await client.download_media(doc, file=out_webp)
            else:
                best_thumb = _pick_best_photo_thumb(getattr(doc, "thumbs", None))
                if best_thumb is not None:
                    dl = await client.download_media(doc, file=out_webp, thumb=best_thumb)

            # Zaxira: agar video/webm da PhotoSize thumb bo'lmasa, 1-kadrni ffmpeg bilan olamiz
            if (not dl or not os.path.isfile(dl)) and mime == "video/webm":
                raw_webm = await client.download_media(doc, file=os.path.join(tmp_dir, f"ce_{did}.webm"))
                if raw_webm and os.path.isfile(raw_webm):
                    out_png = os.path.join(CUSTOM_EMOJI_CACHE_DIR, f"{did}.png")
                    proc = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", raw_webm, "-vframes", "1", out_png,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    await asyncio.wait_for(proc.communicate(), timeout=10)
                    if os.path.isfile(out_png) and os.path.getsize(out_png) > 50:
                        dl = out_png

            if dl and os.path.isfile(dl) and os.path.getsize(dl) > 50:
                result[did] = dl
    except Exception as exc:
        logger.debug(f"Custom emoji yuklashda xatolik: {exc}")

    return result


def _build_custom_spans_for_msg(msg, text: str, doc_paths: dict[int, str]) -> list[tuple[int, int, str]]:
    entities = getattr(msg, "entities", None) or []
    spans: list[tuple[int, int, str]] = []
    if not text or not entities:
        return spans
    for ent in entities:
        if isinstance(ent, MessageEntityCustomEmoji):
            path = doc_paths.get(int(ent.document_id))
            if not path:
                continue
            s, e = utf16_span_to_py(text, int(ent.offset), int(ent.length))
            if e > s:
                spans.append((s, e, path))
    return spans


async def _download_sticker_preview(client, reply_msg, tmp_dir: str) -> str | None:
    """Reply qilingan stiker xabarining statik tasvirini (yoki animatsiya thumb/kadrini) yuklaydi."""
    if not getattr(reply_msg, "sticker", None):
        return None
    doc = getattr(reply_msg, "document", None)
    mime = (getattr(doc, "mime_type", "") or "").lower() if doc else ""
    try:
        if mime == "image/webp" or not mime:
            dl = await client.download_media(reply_msg, file=os.path.join(tmp_dir, "stk.webp"))
            if dl and os.path.isfile(dl):
                return dl
        best_thumb = _pick_best_photo_thumb(getattr(doc, "thumbs", None)) if doc else None
        if best_thumb is not None:
            dl_thumb = await client.download_media(
                reply_msg, file=os.path.join(tmp_dir, "stk_thumb.webp"), thumb=best_thumb
            )
            if dl_thumb and os.path.isfile(dl_thumb):
                return dl_thumb
        if mime == "video/webm":
            raw_webm = await client.download_media(reply_msg, file=os.path.join(tmp_dir, "stk.webm"))
            if raw_webm and os.path.isfile(raw_webm):
                png_out = os.path.join(tmp_dir, "stk_frame.png")
                proc = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", raw_webm, "-vframes", "1", png_out,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                await asyncio.wait_for(proc.communicate(), timeout=10)
                if os.path.isfile(png_out):
                    return png_out
    except Exception as exc:
        logger.debug(f"Stiker rasmini yuklashda xatolik: {exc}")
    return None


async def _download_media_preview(client, reply_msg, tmp_dir: str) -> tuple[str | None, bool]:
    """Rasm yoki video xabar uchun preview tasvirini ishonchli yuklaydi."""
    try:
        if getattr(reply_msg, "photo", None):
            # Telethon photo uchun thumb= bermasdan to'g'ridan-to'g'ri yuklash eng ishonchli
            dl = await client.download_media(
                reply_msg, file=os.path.join(tmp_dir, "media_photo.jpg")
            )
            if dl and os.path.isfile(dl) and os.path.getsize(dl) > 0:
                return dl, False
            logger.warning(f"Photo download bo'sh qaytdi: msg_id={getattr(reply_msg, 'id', None)}")
        if getattr(reply_msg, "video", None):
            dl = await client.download_media(
                reply_msg, file=os.path.join(tmp_dir, "media_vid.jpg"), thumb=-1
            )
            if dl and os.path.isfile(dl) and os.path.getsize(dl) > 0:
                return dl, True
            # Agar videoda thumb bo'lmasa va hajmi kichik bo'lsa, 1-kadrni ffmpeg bilan olamiz
            doc = getattr(reply_msg, "document", None)
            size = getattr(doc, "size", 0) if doc else 0
            if size and size <= 25 * 1024 * 1024:
                raw_vid = await client.download_media(reply_msg, file=os.path.join(tmp_dir, "vid_src.mp4"))
                if raw_vid and os.path.isfile(raw_vid):
                    png_out = os.path.join(tmp_dir, "vid_frame.png")
                    proc = await asyncio.create_subprocess_exec(
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", raw_vid, "-vframes", "1", png_out,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    await asyncio.wait_for(proc.communicate(), timeout=12)
                    if os.path.isfile(png_out) and os.path.getsize(png_out) > 0:
                        return png_out, True
    except Exception as exc:
        logger.warning(f"Media preview yuklashda xatolik: {exc}")
    return None, False


def _get_voice_duration(msg) -> int | None:
    if not getattr(msg, "voice", None):
        return None
    doc = getattr(msg, "document", None)
    if doc:
        for attr in getattr(doc, "attributes", None) or []:
            if isinstance(attr, DocumentAttributeAudio):
                return int(round(getattr(attr, "duration", 0) or 0))
    return 0


async def _build_and_send_quote(
    client,
    chat_id: int,
    reply_msg,
    reply_to_id: int,
    theme_name: str,
    custom_text: str = "",
):
    # Asl unstripped message ni saqlaymiz (entity UTF-16 offsetlari aniq mos tushishi uchun!)
    raw_msg_exact = getattr(reply_msg, "message", None) or getattr(reply_msg, "raw_text", None) or ""
    use_original_entities = not bool(custom_text) and bool(raw_msg_exact.strip())
    quote_text = custom_text if custom_text else (raw_msg_exact if raw_msg_exact.strip() else _describe_media_fallback(reply_msg))

    # Yuboruvchi va forward muallifini aniqlash
    sender = await reply_msg.get_sender()
    sender_id = getattr(sender, "id", None) or reply_msg.sender_id or 1
    sender_name = ""
    forwarded_from = ""

    if getattr(reply_msg, "fwd_from", None):
        fwd = reply_msg.fwd_from
        if getattr(fwd, "from_name", None):
            sender_name = fwd.from_name
            forwarded_from = fwd.from_name
        elif getattr(fwd, "from_id", None):
            try:
                fwd_ent = await client.get_entity(fwd.from_id)
                sender = fwd_ent
                sender_id = getattr(fwd_ent, "id", sender_id)
                forwarded_from = (
                    getattr(fwd_ent, "title", None)
                    or f"{getattr(fwd_ent, 'first_name', '') or ''} {getattr(fwd_ent, 'last_name', '') or ''}".strip()
                )
            except Exception:
                pass

    if not sender_name and sender is not None:
        if getattr(sender, "title", None):
            sender_name = sender.title
        else:
            sender_name = f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip()
            if not sender_name and getattr(sender, "username", None):
                sender_name = f"@{sender.username}"
    if not sender_name:
        sender_name = "Foydalanuvchi"

    # Nested reply
    r_author, r_snip = "", ""
    nested = None
    if reply_msg.is_reply:
        try:
            nested = await reply_msg.get_reply_message()
            if nested:
                ns = await nested.get_sender()
                if ns is not None:
                    r_author = (
                        getattr(ns, "title", None)
                        or f"{getattr(ns, 'first_name', '') or ''} {getattr(ns, 'last_name', '') or ''}".strip()
                        or getattr(ns, "username", "")
                    )
                r_snip = (getattr(nested, "message", None) or nested.raw_text or "").strip() or _describe_media_fallback(nested)
        except Exception:
            pass

    time_str = reply_msg.date.astimezone(TZ).strftime("%H:%M") if getattr(reply_msg, "date", None) else ""

    with tempfile.TemporaryDirectory(prefix="quote_stk_") as tmp_dir:
        avatar_path = None
        if sender is not None:
            try:
                av_target = os.path.join(tmp_dir, "avatar.jpg")
                dl = await client.download_profile_photo(sender, file=av_target, download_big=False)
                if dl and os.path.isfile(dl):
                    avatar_path = dl
            except Exception:
                pass

        # Barcha kerakli Telegram Premium Custom Emoji ID larini bir so'rovda yig'ish
        needed_ce_ids: list[int] = []
        status_doc_id = getattr(getattr(sender, "emoji_status", None), "document_id", None)
        if status_doc_id:
            needed_ce_ids.append(int(status_doc_id))
        if use_original_entities:
            for ent in getattr(reply_msg, "entities", None) or []:
                if isinstance(ent, MessageEntityCustomEmoji):
                    needed_ce_ids.append(int(ent.document_id))
        if nested is not None:
            for ent in getattr(nested, "entities", None) or []:
                if isinstance(ent, MessageEntityCustomEmoji):
                    needed_ce_ids.append(int(ent.document_id))

        # Parallel: Apple iOS emojilar + Telegram Premium Custom Emojilar
        emoji_map, ce_doc_paths = await asyncio.gather(
            prefetch_twemoji_images([sender_name, quote_text, r_author, r_snip]),
            fetch_custom_emoji_paths(client, needed_ce_ids, tmp_dir),
        )

        status_emoji_path = ce_doc_paths.get(int(status_doc_id)) if status_doc_id else None
        custom_spans = _build_custom_spans_for_msg(reply_msg, quote_text, ce_doc_paths) if use_original_entities else []
        reply_custom_spans = _build_custom_spans_for_msg(nested, r_snip, ce_doc_paths) if nested is not None else []
        style_map = extract_style_map(quote_text, getattr(reply_msg, "entities", None)) if use_original_entities else None

        sticker_path = None
        media_preview_path = None
        media_is_video = False
        voice_dur = None

        if not custom_text:
            if getattr(reply_msg, "sticker", None):
                sticker_path = await _download_sticker_preview(client, reply_msg, tmp_dir)
            elif getattr(reply_msg, "photo", None) or getattr(reply_msg, "video", None):
                media_preview_path, media_is_video = await _download_media_preview(client, reply_msg, tmp_dir)
            elif getattr(reply_msg, "voice", None):
                voice_dur = _get_voice_duration(reply_msg)

        sticker_img = await asyncio.to_thread(
            render_quote_sticker,
            sender_name=sender_name,
            text=quote_text,
            peer_id=int(sender_id),
            avatar_path=avatar_path,
            time_str=time_str,
            reply_author=r_author,
            reply_snippet=r_snip,
            theme_name=theme_name,
            emoji_map=emoji_map,
            custom_emoji_spans=custom_spans,
            reply_custom_emoji_spans=reply_custom_spans,
            style_map=style_map,
            status_emoji_path=status_emoji_path,
            forwarded_from=forwarded_from if forwarded_from and forwarded_from != sender_name else "",
            sticker_image_path=sticker_path,
            media_preview_path=media_preview_path,
            media_is_video=media_is_video,
            voice_duration=voice_dur,
        )

        out_webp = os.path.join(tmp_dir, "quote.webp")
        await asyncio.to_thread(sticker_img.save, out_webp, "WEBP", quality=95)

        await client.send_file(
            chat_id,
            out_webp,
            reply_to=reply_to_id,
        )


def register_quote_handlers(client):
    """Chatdagi xabardan QuotLy+ uslubida Telegram stikeri (/quote, /q) yasash."""

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/(?:quote|q)(?:\s+(.*))?$"))
    async def quote_cmd_handler(event):
        if not event.is_reply:
            await event.edit(
                "💬 **QUOTLY+ STIKER YASASH (`/quote`):**\n\n"
                "Istalgan xabarga **Reply** qilib yuboring:\n"
                "• `/quote` (yoki `/q`) — Standart qorong'i uslub\n"
                "• `/quote light` — Oq uslub\n"
                "• `/quote blue` / `/quote purple` — Rangli uslublar\n"
                "• `/quote <matn>` — Matnni o'zgartirib stiker qilish"
            )
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg:
            await event.edit("⚠️ Reply qilingan xabarni olib bo'lmadi.")
            return

        raw_arg = (event.pattern_match.group(1) or "").strip()
        theme_name, custom_text = parse_quote_args(raw_arg, allow_custom_text=True)

        try:
            await _build_and_send_quote(
                client=client,
                chat_id=event.chat_id,
                reply_msg=reply_msg,
                reply_to_id=reply_msg.id,
                theme_name=theme_name,
                custom_text=custom_text,
            )
            try:
                await event.delete()
            except Exception:
                pass
        except (ChatGuestSendForbiddenError, ChatWriteForbiddenError, ChatSendStickersForbiddenError):
            try:
                await event.edit("⚠️ Bu chatda stiker yuborish cheklangan.")
            except Exception:
                pass
        except Exception as e:
            logger.error(f"/quote xatosi: {e}", exc_info=True)
            try:
                await event.edit(f"⚠️ Stiker yasashda xatolik: `{str(e)[:150]}`")
            except Exception:
                pass

    @client.on(events.NewMessage(incoming=True, pattern=r"^/(?:quote|q)(?:@\w+)?(?:\s+(.*))?$"))
    async def group_incoming_quote_handler(event):
        """Guruh yoki shaxsiy chatda kimdir xabarga /q yoki /quote deb reply yozsa, o'sha /q ga javoban stiker yuboradi."""
        if event.is_channel and not event.is_group:
            return
        if not event.is_reply:
            return

        try:
            cmd_sender = await event.get_sender()
            if getattr(cmd_sender, "bot", False):
                return
        except Exception:
            pass

        sender_id = int(event.sender_id or 0)
        if not check_group_quote_cooldown(int(event.chat_id), sender_id):
            logger.info(f"Incoming /quote cooldown bilan o'tkazib yuborildi: chat_id={event.chat_id}, sender_id={sender_id}")
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg:
            return

        raw_arg = (event.pattern_match.group(1) or "").strip()
        theme_name, _ = parse_quote_args(raw_arg, allow_custom_text=False)

        logger.info(f"Incoming /quote qabul qilindi: chat_id={event.chat_id}, sender_id={sender_id}, reply_to={event.id}")
        try:
            await _build_and_send_quote(
                client=client,
                chat_id=event.chat_id,
                reply_msg=reply_msg,
                reply_to_id=event.id,
                theme_name=theme_name,
                custom_text="",
            )
        except (ChatGuestSendForbiddenError, ChatWriteForbiddenError, ChatSendStickersForbiddenError) as perm_err:
            logger.warning(f"Chatda stiker/xabar yuborish taqiqlangan ({type(perm_err).__name__}): chat_id={event.chat_id}")
        except FloodWaitError as fw:
            logger.warning(f"Guruh /quote FloodWait ({fw.seconds}s): chat_id={event.chat_id}")
        except Exception as e:
            logger.error(f"Guruh incoming /quote xatosi: {e}", exc_info=True)
