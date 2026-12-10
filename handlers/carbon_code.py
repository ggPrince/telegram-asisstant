import os
import uuid
import logging
from PIL import Image, ImageDraw, ImageFont
from telethon import events
import config

logger = logging.getLogger("CarbonCode")

def render_code_card(code_text: str, output_path: str):
    lines = code_text.strip().splitlines()
    if not lines:
        lines = ["# Kod bo'sh"]

    # Maksimal 50 qator
    lines = lines[:50]
    
    # Shriftni yuklash
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 20)
        num_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 18)
        title_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 16)
    except Exception:
        font = ImageFont.load_default()
        num_font = font
        title_font = font

    # Hajmni hisoblash
    max_line_len = max(len(l) for l in lines)
    char_width = 12
    line_height = 28

    content_w = max(600, max_line_len * char_width + 120)
    content_h = len(lines) * line_height + 100

    # Tashqi fon bilan umumiy o'lcham
    pad = 40
    total_w = content_w + pad * 2
    total_h = content_h + pad * 2

    # Tashqi gradient yoki quyuq fon
    base = Image.new("RGB", (total_w, total_h), color=(30, 30, 46))
    draw = ImageDraw.Draw(base)

    # Oyna foni (Terminal oyna)
    win_x1, win_y1 = pad, pad
    win_x2, win_y2 = total_w - pad, total_h - pad
    radius = 16

    # Oyna to'rtburchagi
    draw.rounded_rectangle([win_x1, win_y1, win_x2, win_y2], radius=radius, fill=(24, 24, 37), outline=(69, 71, 90), width=1)

    # macOS tugmalari (Qizil, Sariq, Yashil)
    btn_y = win_y1 + 22
    draw.ellipse([win_x1 + 20, btn_y - 6, win_x1 + 32, btn_y + 6], fill=(243, 139, 168)) # Qizil
    draw.ellipse([win_x1 + 40, btn_y - 6, win_x1 + 52, btn_y + 6], fill=(249, 226, 175)) # Sariq
    draw.ellipse([win_x1 + 60, btn_y - 6, win_x1 + 72, btn_y + 6], fill=(166, 227, 161)) # Yashil

    # Oyna sarlavhasi
    draw.text((win_x1 + (win_x2 - win_x1) // 2 - 40, btn_y - 8), "snippet.py", fill=(147, 153, 178), font=title_font)

    # Ajratuvchi chiziq
    draw.line([win_x1, win_y1 + 45, win_x2, win_y1 + 45], fill=(49, 50, 68), width=1)

    # Kod satrlari
    y = win_y1 + 65
    for i, line in enumerate(lines, 1):
        # Qator raqami
        draw.text((win_x1 + 25, y), str(i).rjust(2), fill=(108, 112, 134), font=num_font)
        # Kod matni
        # Kalit so'zlarni oddiy ranglash
        color = (205, 214, 244)
        s_line = line.strip()
        if s_line.startswith("#") or s_line.startswith("//"):
            color = (147, 153, 178) # Izoh
        elif s_line.startswith("def ") or s_line.startswith("class ") or s_line.startswith("import ") or s_line.startswith("from "):
            color = (203, 166, 247) # Kalit so'z
        elif s_line.startswith("return ") or s_line.startswith("if ") or s_line.startswith("else:") or s_line.startswith("for ") or s_line.startswith("while "):
            color = (137, 180, 250) # Boshqaruv
        
        draw.text((win_x1 + 75, y), line, fill=color, font=font)
        y += line_height

    base.save(output_path, "PNG")

def register_carbon_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def carbon_cmd_handler(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        if not text.startswith("/carbon"):
            return

        code = text[7:].strip()
        if not code and event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.raw_text:
                code = reply_msg.raw_text.strip()

        if not code:
            await event.reply("💻 **CARBON CODE GENERATOR:**\n\nIshlatish:\n• `/carbon <kod>`\n• Yoki kod yozilgan xabarga **Reply** qilib `/carbon` yuboring.")
            return

        # Markdown ``` teglarni tozalash
        if code.startswith("```") and code.endswith("```"):
            code = code.strip("`")
            if "\n" in code:
                code = code.split("\n", 1)[1]

        status_msg = await event.reply("🎨 Kod kartochkasi generatsiya qilinmoqda...")
        uid = uuid.uuid4().hex[:8]
        out_png = f"/tmp/carbon_{uid}.png"

        try:
            render_code_card(code, out_png)

            await client.send_file(
                event.chat_id,
                out_png,
                caption="💻 **Code Snippet (Carbon)**",
                reply_to=event.reply_to_msg_id if event.is_reply else None
            )
            await status_msg.delete()
            try:
                await event.delete()
            except Exception:
                pass

        except Exception as e:
            logger.error(f"Carbon xatolik: {e}")
            await status_msg.edit(f"⚠️ Xatolik: {e}")
        finally:
            if os.path.exists(out_png):
                try:
                    os.remove(out_png)
                except Exception:
                    pass
