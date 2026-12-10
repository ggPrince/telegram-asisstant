import os
import uuid
import zipfile
import logging
from telethon import events
import config

logger = logging.getLogger("Archiver")

def register_archiver_handlers(client):
    @client.on(events.NewMessage(outgoing=True))
    async def archiver_router(event):
        owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
        if event.sender_id != owner_id and owner_id != 0:
            return

        text = (event.raw_text or "").strip()
        is_zip = text.startswith("/zip")
        is_unzip = text.startswith("/unzip")

        if not is_zip and not is_unzip:
            return

        if not event.is_reply:
            if is_zip:
                await event.reply("📦 **ZIP ARXIVATOR:**\n\nIstalgan fayl, rasm yoki hujjatga **Reply** qilib `/zip` yuboring.")
            else:
                await event.reply("📂 **UNZIP (ARXIVDAN CHIQARISH):**\n\n`.zip` faylga **Reply** qilib `/unzip` yuboring.")
            return

        reply_msg = await event.get_reply_message()
        if not reply_msg or not reply_msg.file:
            await event.reply("⚠️ Reply qilingan xabarda fayl yoki media topilmadi!")
            return

        uid = uuid.uuid4().hex[:8]

        # 1. /zip buyrug'i
        if is_zip:
            status_msg = await event.reply("📦 Fayl yuklab olinmoqda va arxivlanmoqda...")
            in_dir = f"/tmp/zip_in_{uid}"
            out_zip = f"/tmp/archive_{uid}.zip"
            os.makedirs(in_dir, exist_ok=True)

            try:
                downloaded = await reply_msg.download_media(file=in_dir)
                if not downloaded or not os.path.exists(downloaded):
                    await status_msg.edit("⚠️ Faylni yuklab olishda xatolik!")
                    return

                base_name = os.path.basename(downloaded)
                with zipfile.ZipFile(out_zip, 'w', zipfile.ZIP_DEFLATED) as zipf:
                    zipf.write(downloaded, arcname=base_name)

                zip_size = os.path.getsize(out_zip)
                orig_size = os.path.getsize(downloaded)

                await status_msg.edit("🚀 ZIP arxiv yuklanmoqda...")
                await client.send_file(
                    event.chat_id,
                    out_zip,
                    caption=f"📦 **ZIP Arxiv:** `{base_name}.zip`\n📊 Hajmi: `{orig_size // 1024} KB` ➡️ `{zip_size // 1024} KB`",
                    force_document=True,
                    reply_to=reply_msg.id
                )
                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass

            except Exception as e:
                logger.error(f"Zip xatolik: {e}")
                await status_msg.edit(f"⚠️ Arxivlashda xatolik: {e}")
            finally:
                if os.path.exists(in_dir):
                    import shutil
                    shutil.rmtree(in_dir, ignore_errors=True)
                if os.path.exists(out_zip):
                    try:
                        os.remove(out_zip)
                    except Exception:
                        pass

        # 2. /unzip buyrug'i
        elif is_unzip:
            status_msg = await event.reply("📂 ZIP arxiv ochilmoqda...")
            in_file = f"/tmp/unzip_in_{uid}.zip"
            out_dir = f"/tmp/unzip_out_{uid}"
            os.makedirs(out_dir, exist_ok=True)

            try:
                downloaded = await reply_msg.download_media(file=in_file)
                if not downloaded or not os.path.exists(downloaded):
                    await status_msg.edit("⚠️ Arxivni yuklab olishda xatolik!")
                    return

                if not zipfile.is_zipfile(downloaded):
                    await status_msg.edit("⚠️ Ushbu fayl haqiqiy ZIP arxiv emas!")
                    return

                with zipfile.ZipFile(downloaded, 'r') as zipf:
                    # Xavfsiz ochish (path traversal oldini olish)
                    for member in zipf.namelist():
                        filename = os.path.basename(member)
                        if not filename:
                            continue
                        source = zipf.open(member)
                        target = open(os.path.join(out_dir, filename), "wb")
                        with source, target:
                            import shutil
                            shutil.copyfileobj(source, target)

                extracted_files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))]

                if not extracted_files:
                    await status_msg.edit("⚠️ Arxiv ichi bo'sh yoki fayllar topilmadi.")
                    return

                await status_msg.edit(f"📤 {len(extracted_files)} ta fayl chatga yuborilmoqda...")
                # Maksimal 10 ta fayl yuborish
                for f_path in extracted_files[:10]:
                    await client.send_file(
                        event.chat_id,
                        f_path,
                        force_document=True,
                        reply_to=reply_msg.id
                    )

                if len(extracted_files) > 10:
                    await event.reply(f"ℹ️ Arxivda jami {len(extracted_files)} ta fayl bor edi, dastlabki 10 tasi yuborildi.")

                await status_msg.delete()
                try:
                    await event.delete()
                except Exception:
                    pass

            except Exception as e:
                logger.error(f"Unzip xatolik: {e}")
                await status_msg.edit(f"⚠️ Arxivni ochishda xatolik: {e}")
            finally:
                if os.path.exists(in_file):
                    try:
                        os.remove(in_file)
                    except Exception:
                        pass
                if os.path.exists(out_dir):
                    import shutil
                    shutil.rmtree(out_dir, ignore_errors=True)
