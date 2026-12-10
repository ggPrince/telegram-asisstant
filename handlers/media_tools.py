import os
import re
import uuid
import asyncio
import logging
from telethon import events
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo
import config

logger = logging.getLogger("MediaTools")

def parse_time_str(t_str: str) -> str:
    # 1:20 -> 00:01:20 yoki 45 -> 00:00:45
    t_str = t_str.strip()
    if ":" in t_str:
        parts = t_str.split(":")
        if len(parts) == 2:
            return f"00:{parts[0].zfill(2)}:{parts[1].zfill(2)}"
        elif len(parts) == 3:
            return f"{parts[0].zfill(2)}:{parts[1].zfill(2)}:{parts[2].zfill(2)}"
    else:
        try:
            sec = int(t_str)
            m, s = divmod(sec, 60)
            h, m = divmod(m, 60)
            return f"{str(h).zfill(2)}:{str(m).zfill(2)}:{str(s).zfill(2)}"
        except ValueError:
            pass
    return t_str

def register_media_tools_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def media_tools_router(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        is_speed = text.startswith("/speed")
        is_cut = text.startswith("/cut")

        if not is_speed and not is_cut:
            return

        if not event.is_reply:
            if is_speed:
                await event.reply("⚠️ Audio, video yoki ovozli xabarga **Reply** qilib yozing:\n`/speed 1.5` yoki `/speed 1.25`")
            else:
                await event.reply("⚠️ Audio, video yoki ovozli xabarga **Reply** qilib yozing:\n`/cut 0:10 1:20` yoki `/cut 15 45`")
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg or not (reply_msg.audio or reply_msg.voice or reply_msg.video or reply_msg.file):
            await event.reply("⚠️ Reply qilingan xabarda audio, video yoki ovozli xabar topilmadi!")
            return

        is_voice = bool(reply_msg.voice)
        is_video = bool(reply_msg.video)

        # 1. /speed buyrug'i
        if is_speed:
            args = text[6:].strip().replace("x", "")
            try:
                rate = float(args) if args else 1.5
                if rate < 0.25 or rate > 4.0:
                    await event.reply("⚠️ Tezlik koeffitsienti 0.25x dan 4.0x gacha bo'lishi kerak.")
                    return
            except ValueError:
                await event.reply("⚠️ Noto'g'ri tezlik ko'rsatildi! Masalan: `/speed 1.5` yoki `/speed 2`")
                return

            status_msg = await event.reply(f"⏳ Fayl yuklab olinmoqda va {rate}x tezlashtirilmoqda...")
            uid = uuid.uuid4().hex[:8]
            in_file = f"/tmp/in_{uid}"
            out_file = f"/tmp/out_{uid}"

            try:
                downloaded = await reply_msg.download_media(file=in_file)
                if not downloaded or not os.path.exists(downloaded):
                    await status_msg.edit("⚠️ Mediani yuklab olishda xatolik!")
                    return

                # FFmpeg tezlik filtri
                if is_video:
                    out_path = f"{out_file}.mp4"
                    pts_val = 1.0 / rate
                    # video filter: setpts, audio filter: atempo
                    cmd = [
                        "ffmpeg", "-y", "-i", downloaded,
                        "-filter_complex", f"[0:v]setpts={pts_val}*PTS[v];[0:a]atempo={rate}[a]",
                        "-map", "[v]", "-map", "[a]",
                        "-preset", "ultrafast", out_path
                    ]
                else:
                    out_path = f"{out_file}.ogg" if is_voice else f"{out_file}.mp3"
                    # Agar rate > 2.0 bo'lsa atempo zanjirini qurish kerak
                    atempo_filters = []
                    curr_rate = rate
                    while curr_rate > 2.0:
                        atempo_filters.append("atempo=2.0")
                        curr_rate /= 2.0
                    while curr_rate < 0.5:
                        atempo_filters.append("atempo=0.5")
                        curr_rate /= 0.5
                    atempo_filters.append(f"atempo={curr_rate}")
                    filter_str = ",".join(atempo_filters)

                    if is_voice:
                        cmd = [
                            "ffmpeg", "-y", "-i", downloaded,
                            "-filter:a", filter_str,
                            "-c:a", "libopus", "-b:a", "32k", "-vbr", "on", out_path
                        ]
                    else:
                        cmd = [
                            "ffmpeg", "-y", "-i", downloaded,
                            "-filter:a", filter_str,
                            "-q:a", "2", out_path
                        ]

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.wait()

                if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                    await status_msg.edit("⚠️ Tezlashtirish jarayonida xatolik yuz berdi.")
                    return

                await status_msg.edit("🚀 Tezlashtirilgan fayl yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    out_path,
                    voice_note=is_voice,
                    video_note=False,
                    caption=f"⚡ **Tezlik:** `{rate}x`",
                    reply_to=reply_msg.id
                )
                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass

            except Exception as e:
                logger.error(f"Speed xatolik: {e}")
                await status_msg.edit(f"⚠️ Xatolik: {e}")
            finally:
                for f in [in_file, f"{out_file}.mp4", f"{out_file}.ogg", f"{out_file}.mp3"]:
                    if os.path.exists(f):
                        try:
                            os.remove(f)
                        except Exception:
                            pass

        # 2. /cut buyrug'i
        elif is_cut:
            args = text[4:].strip().split()
            if len(args) < 2:
                await event.reply("⚠️ Boshlanish va tugash vaqtini kiriting:\nMasalan: `/cut 0:10 1:20` yoki `/cut 15 45`")
                return

            start_t = parse_time_str(args[0])
            end_t = parse_time_str(args[1])

            status_msg = await event.reply(f"✂️ `{start_t}` dan `{end_t}` gacha kesilmoqda...")
            uid = uuid.uuid4().hex[:8]
            in_file = f"/tmp/cut_in_{uid}"
            out_file = f"/tmp/cut_out_{uid}"

            try:
                downloaded = await reply_msg.download_media(file=in_file)
                if not downloaded or not os.path.exists(downloaded):
                    await status_msg.edit("⚠️ Mediani yuklab olishda xatolik!")
                    return

                ext = os.path.splitext(downloaded)[1] or (".mp4" if is_video else (".ogg" if is_voice else ".mp3"))
                out_path = f"{out_file}{ext}"

                # FFmpeg kesish
                cmd = [
                    "ffmpeg", "-y", "-ss", start_t, "-to", end_t,
                    "-i", downloaded,
                    "-c", "copy",
                    out_path
                ]

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.wait()

                # Agar stream copy xato bersa re-encode bilan qayta urinish
                if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                    if is_video:
                        cmd_re = ["ffmpeg", "-y", "-ss", start_t, "-to", end_t, "-i", downloaded, "-preset", "ultrafast", out_path]
                    elif is_voice:
                        cmd_re = ["ffmpeg", "-y", "-ss", start_t, "-to", end_t, "-i", downloaded, "-c:a", "libopus", out_path]
                    else:
                        cmd_re = ["ffmpeg", "-y", "-ss", start_t, "-to", end_t, "-i", downloaded, out_path]
                    
                    proc2 = await asyncio.create_subprocess_exec(
                        *cmd_re,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    await proc2.wait()

                if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                    await status_msg.edit("⚠️ Kesish jarayonida xatolik yuz berdi.")
                    return

                await status_msg.edit("📤 Kesilgan fayl yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    out_path,
                    voice_note=is_voice,
                    caption=f"✂️ **Kesilgan oraliq:** `{start_t}` — `{end_t}`",
                    reply_to=reply_msg.id
                )
                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass

            except Exception as e:
                logger.error(f"Cut xatolik: {e}")
                await status_msg.edit(f"⚠️ Xatolik: {e}")
            finally:
                for f in [in_file, out_file, f"{out_file}{ext}"]:
                    if os.path.exists(f):
                        try:
                            os.remove(f)
                        except Exception:
                            pass
