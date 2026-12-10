import os
import uuid
import logging
from PIL import Image
from telethon import events
import config

logger = logging.getLogger("StickerMaker")

def fit_to_sticker_dimensions(img: Image.Image) -> Image.Image:
    # Telegram stiker talabi: bitta tomoni aniq 512px, ikkinchisi <= 512px
    w, h = img.size
    if w >= h:
        new_w = 512
        new_h = max(1, int(round((h * 512) / w)))
    else:
        new_h = 512
        new_w = max(1, int(round((w * 512) / h)))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)

def register_sticker_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def sticker_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not (text.startswith("/sticker") or text.startswith("/kang")):
            return

        if not event.is_reply:
            await event.reply("🎭 **STIKER YASOVCHI:**\n\nIstalgan rasmga **Reply** qilib `/sticker` yoki `/kang` yuboring.")
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg or not (reply_msg.photo or (reply_msg.file and reply_msg.file.mime_type and reply_msg.file.mime_type.startswith("image/"))):
            await event.reply("⚠️ Reply qilingan xabarda rasm topilmadi!")
            return

        status_msg = await event.reply("🎨 Stiker formatiga keltirilmoqda...")
        uid = uuid.uuid4().hex[:8]
        in_file = f"/tmp/stk_in_{uid}"
        out_webp = f"/tmp/stk_out_{uid}.webp"

        try:
            downloaded = await reply_msg.download_media(file=in_file)
            if not downloaded or not os.path.exists(downloaded):
                await status_msg.edit("⚠️ Rasmni yuklab olishda xatolik!")
                return

            with Image.open(downloaded) as img:
                if img.mode != "RGBA":
                    img = img.convert("RGBA")
                stk_img = fit_to_sticker_dimensions(img)
                stk_img.save(out_webp, "WEBP", quality=95)

            await status_msg.edit("🚀 Stiker yuborilmoqda...")
            await client.send_file(
                event.chat_id,
                out_webp,
                reply_to=reply_msg.id
            )
            await status_msg.delete()
            try:
                await event.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"Sticker xatolik: {e}")
            await status_msg.edit(f"⚠️ Xatolik: {e}")
        finally:
            for f in [in_file, out_webp]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass
