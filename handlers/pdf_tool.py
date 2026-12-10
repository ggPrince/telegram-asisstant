import os
import uuid
import logging
from PIL import Image, ImageDraw, ImageFont
from telethon import events
import config

logger = logging.getLogger("PDFTool")

def text_to_pdf(text: str, output_path: str):
    # Oddiy va ixcham A4 matnli PDF
    # A4 hajmi 150 DPI da: 1240 x 1754
    width, height = 1240, 1754
    margin = 80
    line_height = 36
    
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    
    # Shrift (standart bo'lsa default)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
        title_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 32)
    except Exception:
        font = ImageFont.load_default()
        title_font = font

    # Sarlavha
    draw.text((margin, margin), "Hujjat (PDF Eksport)", fill=(30, 30, 30), font=title_font)
    draw.line([(margin, margin + 45), (width - margin, margin + 45)], fill=(200, 200, 200), width=2)

    y = margin + 70
    lines = []
    for paragraph in text.split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        words = paragraph.split(" ")
        current_line = ""
        for word in words:
            test_line = f"{current_line} {word}".strip()
            # Taxminiy satr uzunligi
            if len(test_line) * 14 > (width - 2 * margin):
                lines.append(current_line)
                current_line = word
            else:
                current_line = test_line
        if current_line:
            lines.append(current_line)

    for line in lines:
        if y + line_height > height - margin:
            break
        draw.text((margin, y), line, fill=(40, 40, 40), font=font)
        y += line_height

    img.save(output_path, "PDF", resolution=150.0)

def register_pdf_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def pdf_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/topdf"):
            return

        if not event.is_reply:
            await event.reply(
                "📑 **PDF KONVERTOR:**\n\n"
                "Ishlatish:\n"
                "• Rasm yoki matnli xabarga **Reply** qilib `/topdf` yuboring.\n"
                "• Rasm yoki matn bir zumda PDF hujjatiga aylantirib beriladi."
            )
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg:
            await event.reply("⚠️ Xabar topilmadi!")
            return

        status_msg = await event.reply("⏳ PDF yaratilmoqda...")
        uid = uuid.uuid4().hex[:8]
        tmp_in = f"/tmp/pdf_in_{uid}"
        tmp_pdf = f"/tmp/document_{uid}.pdf"

        try:
            if reply_msg.photo or (reply_msg.file and reply_msg.file.mime_type and reply_msg.file.mime_type.startswith("image/")):
                downloaded = await reply_msg.download_media(file=tmp_in)
                if not downloaded or not os.path.exists(downloaded):
                    await status_msg.edit("⚠️ Rasmni yuklab olishda xatolik!")
                    return

                # Rasmni ochish va PDF ga saqlash
                img = Image.open(downloaded)
                if img.mode != "RGB":
                    img = img.convert("RGB")

                img.save(tmp_pdf, "PDF", resolution=100.0)

                await status_msg.edit("📤 PDF yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    tmp_pdf,
                    caption="📑 **Tayyor PDF Hujjat**",
                    force_document=True,
                    reply_to=reply_msg.id
                )
                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass

            elif reply_msg.raw_text:
                # Matnli xabarni PDF qilish
                text_content = reply_msg.raw_text.strip()
                text_to_pdf(text_content, tmp_pdf)

                await status_msg.edit("📤 PDF yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    tmp_pdf,
                    caption="📑 **Matndan yaratilgan PDF Hujjat**",
                    force_document=True,
                    reply_to=reply_msg.id
                )
                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass
            else:
                await status_msg.edit("⚠️ Reply qilingan xabarda rasm yoki matn topilmadi!")

        except Exception as e:
            logger.error(f"PDF xatolik: {e}")
            await status_msg.edit(f"⚠️ PDF yaratishda xatolik: {e}")
        finally:
            for p in [tmp_in, tmp_pdf]:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
