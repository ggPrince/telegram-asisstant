import asyncio
import html
import logging
import os
import tempfile
from typing import Optional

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps
from telethon import events

import aiohttp
import config
from services.notification_bot_router import notification_bot_router
from services.notification_service import notification_service

logger = logging.getLogger("ImageSketch")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))

MAX_IMAGE_BYTES = 30 * 1024 * 1024  # 30 MB
MAX_WORK_DIM = 1800

MODE_ALIASES = {
    "": "pencil",
    "pencil": "pencil",
    "qalam": "pencil",
    "sketch": "pencil",
    "color": "color",
    "rangli": "color",
    "colour": "color",
    "ink": "ink",
    "tush": "ink",
    "comic": "ink",
    "komiks": "ink",
    "manga": "ink",
    "pixel": "pixel",
    "8bit": "pixel",
    "retro": "pixel",
}

MODE_LABELS = {
    "pencil": "✏️ Qalam chizmasi (Pencil Sketch)",
    "color": "🖍 Rangli qalam eskizi (Color Sketch)",
    "ink": "🖋 Tush / Komiks chizgisi (Ink Art)",
    "pixel": "👾 Retro 8-bit Pixel Art",
}


def parse_sketch_args(cmd_name: str, raw_args: str) -> tuple[str, int, str]:
    """
    Buyruq va argumentlarni tahlil qiladi.
    Returns: (mode, pixel_grid_size, error_message)
    """
    cmd = (cmd_name or "sketch").lower().lstrip("/")
    tokens = (raw_args or "").strip().lower().split()

    if cmd == "pixel":
        mode = "pixel"
        size = 64
        if tokens:
            if tokens[0].isdigit():
                size = max(16, min(160, int(tokens[0])))
            elif tokens[0] in ("help", "?"):
                return "help", 64, ""
            else:
                return "", 64, f"⚠️ Noma'lum parametr: `{tokens[0]}`. Namuna: `/pixel 48`"
        return mode, size, ""

    if not tokens:
        return "pencil", 64, ""

    first = tokens[0]
    if first in ("help", "?"):
        return "help", 64, ""

    if first not in MODE_ALIASES:
        return (
            "",
            64,
            "⚠️ Noma'lum rejim! Mavjud rejimlar:\n"
            "• `/sketch` — qalam chizmasi\n"
            "• `/sketch color` — rangli qalam\n"
            "• `/sketch ink` — tush/komiks\n"
            "• `/sketch pixel [16..160]` — 8-bit pixel art",
        )

    mode = MODE_ALIASES[first]
    size = 64
    if mode == "pixel" and len(tokens) >= 2:
        if tokens[1].isdigit():
            size = max(16, min(160, int(tokens[1])))
        else:
            return "", 64, "⚠️ Pixel o'lchami raqam bo'lishi kerak (16 dan 160 gacha, masalan: `/sketch pixel 48`)."

    return mode, size, ""


def _load_rgb_image(src_path: str) -> Image.Image:
    with Image.open(src_path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            rgb = bg
        else:
            rgb = im.convert("RGB")
        if max(rgb.size) > MAX_WORK_DIM:
            rgb.thumbnail((MAX_WORK_DIM, MAX_WORK_DIM), Image.Resampling.LANCZOS)
        return rgb


def _color_dodge_gray(gray_img: Image.Image, radius: int) -> np.ndarray:
    gray = np.asarray(gray_img, dtype=np.float32)
    inv_img = ImageOps.invert(gray_img)
    blur_img = inv_img.filter(ImageFilter.GaussianBlur(radius=radius))
    blur = np.asarray(blur_img, dtype=np.float32)
    denom = np.maximum(1.0, 255.0 - blur)
    dodge = np.clip((gray * 255.0) / denom, 0.0, 255.0)
    return dodge


def render_pencil_sketch(rgb: Image.Image) -> Image.Image:
    """Realistik grafit qalam chizmasi (Color Dodge + qog'oz teksturasi)."""
    w, h = rgb.size
    radius = max(5, min(26, min(w, h) // 42))
    gray_img = rgb.convert("L")
    dodge = _color_dodge_gray(gray_img, radius=radius)

    # Grafit chiziqlarga chuqurlik berish (gamma)
    toned = np.power(dodge / 255.0, 1.38) * 255.0

    # Yengil qog'oz donadorligi (deterministik)
    rng = np.random.default_rng(42)
    grain = rng.normal(0.0, 3.2, size=toned.shape).astype(np.float32)
    paper_l = np.clip(toned + grain, 0.0, 255.0)

    # Iliq chizmachilik qog'ozi ohangi
    r = np.clip(paper_l * 1.00, 0, 255)
    g = np.clip(paper_l * 0.99, 0, 255)
    b = np.clip(paper_l * 0.96, 0, 255)
    out = np.stack([r, g, b], axis=-1).astype(np.uint8)
    res = Image.fromarray(out, mode="RGB")
    return ImageOps.autocontrast(res, cutoff=0.5)


def render_color_sketch(rgb: Image.Image) -> Image.Image:
    """Rangli qalam / yumshoq akvarel eskizi."""
    w, h = rgb.size
    radius = max(5, min(24, min(w, h) // 45))
    gray_img = rgb.convert("L")
    dodge = _color_dodge_gray(gray_img, radius=radius)
    line_mask = np.power(dodge / 255.0, 1.45)  # 0 (qora chiziq) .. 1 (oq qog'oz)

    soft_color = rgb.filter(ImageFilter.GaussianBlur(radius=1.5))
    soft_color = ImageEnhance.Color(soft_color).enhance(1.38)
    soft_color = ImageEnhance.Brightness(soft_color).enhance(1.06)
    color_arr = np.asarray(soft_color, dtype=np.float32)

    # Chiziqlarni yumshoq ranglar ustiga ko'paytirish (multiply)
    mask_3d = (0.18 + 0.82 * line_mask)[..., None]
    # Oq qog'oz effektini yengil aralashtirish
    blended = np.clip(color_arr * mask_3d * 0.85 + (line_mask[..., None] * 255.0) * 0.15, 0, 255)
    return Image.fromarray(blended.astype(np.uint8), mode="RGB")


def render_ink_sketch(rgb: Image.Image) -> Image.Image:
    """Yuqori kontrastli qora tush / komiks (manga) uslubi."""
    w, h = rgb.size
    radius = max(3, min(12, min(w, h) // 90))
    gray_img = rgb.convert("L")
    dodge = _color_dodge_gray(gray_img, radius=radius)
    ink = np.clip((dodge - 185.0) * 4.8 + 185.0, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(ink, mode="L").convert("RGB")


def render_pixel_art(rgb: Image.Image, grid_size: int = 64) -> Image.Image:
    """Retro 8-bit Pixel Art (adaptiv 24 rangli palitra + aniq kvadrat piksellar)."""
    w, h = rgb.size
    grid_w = max(16, min(160, int(grid_size)))
    grid_h = max(16, int(round(grid_w * (h / max(1, w)))))
    if grid_h > 180:
        grid_h = 180
        grid_w = max(16, int(round(grid_h * (w / max(1, h)))))

    vivid = ImageEnhance.Color(rgb).enhance(1.20)
    vivid = ImageEnhance.Contrast(vivid).enhance(1.12)

    small = vivid.resize((grid_w, grid_h), Image.Resampling.BOX)
    quantized = small.quantize(
        colors=24,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    ).convert("RGB")

    # Aniq butun karrali kattalashtirish (Telegramda xiralashib ketmasligi uchun >= 768px)
    scale = max(4, min(20, int(round(960 / max(grid_w, grid_h)))))
    out_w = grid_w * scale
    out_h = grid_h * scale
    return quantized.resize((out_w, out_h), Image.Resampling.NEAREST)


def render_image_effect(src_path: str, dst_path: str, mode: str = "pencil", pixel_size: int = 64) -> tuple[int, int]:
    """Asosiy sinxron rasm qayta ishlovchi (thread ichida chaqiriladi)."""
    rgb = _load_rgb_image(src_path)
    if mode == "color":
        out = render_color_sketch(rgb)
    elif mode == "ink":
        out = render_ink_sketch(rgb)
    elif mode == "pixel":
        out = render_pixel_art(rgb, grid_size=pixel_size)
    else:
        out = render_pencil_sketch(rgb)

    out.save(dst_path, format="PNG", optimize=True)
    return out.size


def _is_image_msg(msg) -> bool:
    if not msg or not msg.media:
        return False
    if getattr(msg, "photo", None):
        return True
    doc = getattr(msg, "document", None)
    if doc:
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("image/") and mime not in ("image/gif",):
            return True
    return False




def _extract_bot_photo_file_id(msg: dict) -> Optional[str]:
    if not isinstance(msg, dict):
        return None
    photos = msg.get("photo")
    if isinstance(photos, list) and photos:
        return photos[-1].get("file_id")
    doc = msg.get("document")
    if isinstance(doc, dict):
        mime = (doc.get("mime_type") or "").lower()
        if mime.startswith("image/") and mime != "image/gif":
            return doc.get("file_id")
    sticker = msg.get("sticker")
    if isinstance(sticker, dict) and not sticker.get("is_animated") and not sticker.get("is_video"):
        return sticker.get("file_id")
    return None


def _is_sketch_bot_cmd(msg: dict) -> bool:
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0].split("@")[0].lower()
    return cmd in ("/sketch", "/pixel")


async def _download_bot_file(token: str, file_id: str, dst_path: str) -> bool:
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(
            f"https://api.telegram.org/bot{token}/getFile", params={"file_id": file_id}
        ) as resp:
            if resp.status != 200:
                return False
            data = await resp.json()
        file_path = (data.get("result") or {}).get("file_path")
        if not file_path:
            return False
        dl_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        async with session.get(dl_url) as f_resp:
            if f_resp.status != 200:
                return False
            raw = await f_resp.read()
        with open(dst_path, "wb") as f:
            f.write(raw)
        return True


async def handle_notif_bot_sketch(msg: dict):
    chat_id = (msg.get("chat") or {}).get("id")
    msg_id = msg.get("message_id")
    raw_text = (msg.get("text") or msg.get("caption") or "").strip()
    parts = raw_text.split(maxsplit=1)
    cmd_name = parts[0].split("@")[0].lstrip("/").lower()
    raw_args = parts[1].strip() if len(parts) > 1 else ""

    mode, pixel_size, err = parse_sketch_args(cmd_name, raw_args)
    if err:
        await notification_service.send_message_to_chat(
            chat_id, html.escape(err), parse_mode="HTML", reply_to_message_id=msg_id
        )
        return

    file_id = _extract_bot_photo_file_id(msg) or _extract_bot_photo_file_id(msg.get("reply_to_message"))
    if mode == "help" or not file_id:
        await notification_service.send_message_to_chat(
            chat_id,
            "✏️ <b>QALAM CHIZMASI VA PIXEL ART (<code>/sketch</code>):</b>\n\n"
            "Rasm yuborib izohiga yozing (yoki rasmga reply qiling):\n"
            "• <code>/sketch</code> — realistik qalam chizmasi\n"
            "• <code>/sketch color</code> — rangli qalam eskizi\n"
            "• <code>/sketch ink</code> — tush / komiks uslubi\n"
            "• <code>/sketch pixel</code> (yoki <code>/pixel 48</code>) — 8-bit Pixel Art",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )
        return

    token = getattr(config, "NOTIFICATION_BOT_TOKEN", "")
    if not token:
        return

    label = MODE_LABELS.get(mode, "✏️ Eskiz")
    try:
        with tempfile.TemporaryDirectory(prefix="botsketch_") as tmpdir:
            src_path = os.path.join(tmpdir, "src_img")
            ok = await _download_bot_file(token, file_id, src_path)
            if not ok:
                await notification_service.send_message_to_chat(
                    chat_id, "❌ Rasmni yuklab bo'lmadi.", parse_mode="HTML", reply_to_message_id=msg_id
                )
                return
            out_path = os.path.join(tmpdir, f"result_{mode}.png")
            w, h = await asyncio.to_thread(render_image_effect, src_path, out_path, mode, pixel_size)
            extra = f" ({pixel_size}px to'r)" if mode == "pixel" else ""
            caption = f"{label}{extra}\n<i>📐 {w}×{h} PNG</i>"
            await notification_service.send_photo(
                chat_id, out_path, caption=caption, parse_mode="HTML", reply_to_message_id=msg_id
            )
    except Exception as exc:
        logger.error(f"Bot ImageSketch xatosi: {exc}", exc_info=True)
        await notification_service.send_message_to_chat(
            chat_id,
            f"❌ <b>Xatolik:</b> <code>{html.escape(str(exc)[:200])}</code>",
            parse_mode="HTML",
            reply_to_message_id=msg_id,
        )


def register_image_sketch_handlers(client):
    """Rasmni qalam chizmasi / rangli eskiz / tush / 8-bit Pixel Art'ga o'girish (/sketch, /pixel)."""
    notification_bot_router.register_message_handler(
        matcher=_is_sketch_bot_cmd,
        handler=handle_notif_bot_sketch,
        name="notif_bot_sketch_cmd",
    )
    notification_bot_router.start()

    @client.on(events.NewMessage(outgoing=True, pattern=r"^/(sketch|pixel)(?:\s+(.*))?$"))
    async def sketch_handler(event):
        if event.sender_id != OWNER_ID and OWNER_ID != 0:
            return

        cmd_name = event.pattern_match.group(1) or "sketch"
        raw_args = (event.pattern_match.group(2) or "").strip()
        mode, pixel_size, err = parse_sketch_args(cmd_name, raw_args)

        if err:
            await event.edit(err, parse_mode="markdown")
            return

        if mode == "help" or not event.is_reply:
            await event.edit(
                "✏️ <b>QALAM CHIZMASI VA PIXEL ART (<code>/sketch</code>):</b>\n\n"
                "Istalgan rasm yoki stikerga <b>reply</b> qilib yozing:\n"
                "• <code>/sketch</code> — realistik qalam chizmasi (Pencil)\n"
                "• <code>/sketch color</code> — rangli qalam eskizi\n"
                "• <code>/sketch ink</code> — qora tush / komiks uslubi\n"
                "• <code>/sketch pixel</code> (yoki <code>/pixel 48</code>) — retro 8-bit Pixel Art",
                parse_mode="html",
            )
            return

        reply_msg = await event.get_reply_message()
        if not _is_image_msg(reply_msg):
            await event.edit("⚠️ <b>Iltimos, rasm yoki statik stikerga reply qiling!</b>", parse_mode="html")
            return

        doc = getattr(reply_msg, "document", None)
        if doc and getattr(doc, "size", 0) and doc.size > MAX_IMAGE_BYTES:
            await event.edit("❌ Rasm hajmi juda katta (maks. 30 MB).", parse_mode="html")
            return

        label = MODE_LABELS.get(mode, "✏️ Eskiz")
        await event.edit(f"🎨 <i>Tayyorlanmoqda: {html.escape(label)}...</i>", parse_mode="html")

        try:
            with tempfile.TemporaryDirectory(prefix="sketch_") as tmpdir:
                src_path = await client.download_media(reply_msg, file=os.path.join(tmpdir, "src_img"))
                if not src_path or not os.path.exists(src_path):
                    await event.edit("❌ Rasmni yuklab bo'lmadi.", parse_mode="html")
                    return

                out_path = os.path.join(tmpdir, f"result_{mode}.png")
                w, h = await asyncio.to_thread(render_image_effect, src_path, out_path, mode, pixel_size)

                extra = f" ({pixel_size}px to'r)" if mode == "pixel" else ""
                caption = f"{label}{extra}\n<i>📐 {w}×{h} PNG</i>"
                await client.send_file(
                    event.chat_id,
                    out_path,
                    caption=caption,
                    parse_mode="html",
                    reply_to=reply_msg.id,
                )

            try:
                await event.delete()
            except Exception:
                pass
        except Exception as exc:
            logger.error(f"ImageSketch xatosi: {exc}", exc_info=True)
            await event.edit(
                f"❌ <b>Rasmni qayta ishlashda xatolik:</b> <code>{html.escape(str(exc)[:220])}</code>",
                parse_mode="html",
            )
