import os
import uuid
import asyncio
import logging
from PIL import Image
from telethon import events
import config

logger = logging.getLogger("CleanMeta")

def register_clean_meta_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def clean_meta_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/cleanmeta"):
            return

        if not event.is_reply:
            await event.reply("🛡 **METAMA'LUMOTLARNI TOZALASH (CLEAN META):**\n\nIstalgan rasm yoki videoga **Reply** qilib `/cleanmeta` yuboring.\nBot GPS joylashuv, kamera modeli va barcha EXIF teglarini tozalab yuboradi.")
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg or not (reply_msg.photo or reply_msg.video or reply_msg.file):
            await event.reply("⚠️ Reply qilingan xabarda media fayl topilmadi!")
            return

        status_msg = await event.reply("🛡 Metama'lumotlar tekshirilmoqda va tozalanmoqda...")
        uid = uuid.uuid4().hex[:8]
        in_file = f"/tmp/meta_in_{uid}"
        out_file = f"/tmp/meta_clean_{uid}"

        try:
            downloaded = await reply_msg.download_media(file=in_file)
            if not downloaded or not os.path.exists(downloaded):
                await status_msg.edit("⚠️ Mediani yuklab olishda xatolik!")
                return

            is_img = reply_msg.photo or (reply_msg.file and reply_msg.file.mime_type and reply_msg.file.mime_type.startswith("image/"))
            is_vid = bool(reply_msg.video)

            if is_img:
                out_path = f"{out_file}.jpg"
                with Image.open(downloaded) as img:
                    # EXIF ma'lumotlarni butunlay olib tashlash
                    data = list(img.getdata())
                    image_without_exif = Image.new(img.mode, img.size)
                    image_without_exif.putdata(data)
                    if image_without_exif.mode in ("RGBA", "P"):
                        image_without_exif = image_without_exif.convert("RGB")
                    image_without_exif.save(out_path, "JPEG", quality=95)

                await status_msg.edit("📤 Tozalangan rasm yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    out_path,
                    caption="🛡 **EXIF va GPS lokatsiya ma'lumotlari muvaffaqiyatli tozalandi!**",
                    reply_to=reply_msg.id
                )
            elif is_vid:
                out_path = f"{out_file}.mp4"
                # FFmpeg orqali barcha metama'lumotlarni -map_metadata -1 bilan tozalash
                cmd = [
                    "ffmpeg", "-y", "-i", downloaded,
                    "-map_metadata", "-1",
                    "-c:v", "copy", "-c:a", "copy",
                    out_path
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.wait()

                if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                    await status_msg.edit("⚠️ Videoni tozalashda xatolik!")
                    return

                await status_msg.edit("📤 Tozalangan video yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    out_path,
                    caption="🛡 **Video metama'lumotlari muvaffaqiyatli tozalandi!**",
                    reply_to=reply_msg.id
                )
            else:
                await status_msg.edit("⚠️ Faqat rasm va video formatlari qo'llab-quvvatlanadi.")
                return

            await status_msg.delete()
            try:
                await event.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"Cleanmeta xatolik: {e}")
            await status_msg.edit(f"⚠️ Xatolik: {e}")
        finally:
            for f in os.listdir("/tmp"):
                if f.startswith(f"meta_in_{uid}") or f.startswith(f"meta_clean_{uid}"):
                    try:
                        os.remove(os.path.join("/tmp", f))
                    except Exception:
                        pass
