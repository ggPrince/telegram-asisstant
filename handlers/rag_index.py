"""
Telegram -> PRINCE AI Knowledge Base (/index) handler (Milestone M4.3).
Reply to any PDF/Markdown/TXT/JSON/CSV/Python file or text message with `/index [nom]`
to extract text and index vectors into PRINCE AI PostgreSQL + pgvector.
"""
import logging
import os
from pathlib import Path
import subprocess
import tempfile

from telethon import events

import config
from services.prince_bridge import get_prince_bridge

logger = logging.getLogger("RagIndexHandler")
OWNER_ID = int(getattr(config, "OWNER_ID", 0) or getattr(config, "ADMIN_USER_ID", 0))
TEXT_EXTS = {".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".py", ".log", ".rst"}
MAX_BYTES = 10 * 1024 * 1024


def extract_document_text(file_path: Path) -> tuple[str, str] | None:
    ext = file_path.suffix.lower()
    if ext in TEXT_EXTS:
        txt = file_path.read_text(encoding="utf-8", errors="ignore").strip()
        if not txt:
            return None
        mime = "text/markdown" if ext == ".md" else "text/plain"
        return txt[:40000], mime
    if ext == ".pdf":
        # Try pypdf first, then pdftotext CLI fallback
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(file_path))
            parts = [(page.extract_text() or "").strip() for page in reader.pages[:60]]
            txt = "\n\n".join(p for p in parts if p).strip()
            if txt:
                return txt[:40000], "application/pdf"
        except Exception:
            pass
        try:
            res = subprocess.run(["pdftotext", "-nopgbrk", str(file_path), "-"], capture_output=True, text=True, timeout=15)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()[:40000], "application/pdf"
        except Exception:
            pass
    return None


def register_rag_index_handlers(client):
    @client.on(events.NewMessage(pattern=r'^/index(?:\s+(.*))?$'))
    async def index_to_knowledge_handler(event):
        if event.sender_id != OWNER_ID and not event.out:
            return

        bridge = get_prince_bridge()
        if not bridge.is_ready:
            msg = "⚠️ PRINCE AI Bridge yoqilmagan (`PRINCE_BRIDGE_ENABLED=false`)."
            await (event.edit(msg) if event.out else event.reply(msg))
            return

        custom_name = (event.pattern_match.group(1) or "").strip()
        target = await event.get_reply_message() if event.is_reply else None
        if not target:
            help_msg = (
                "📚 **PRINCE AI Bilimlar Bazasi (`/index`)**\n\n"
                "PDF, Markdown, TXT, CSV yoki muhim matnli xabarga **Reply** qilib `/index` yozing.\n"
                "Hujjat avtomatik vektorlanib Dashboard va `/prince` qidiruviga qo'shiladi."
            )
            await (event.edit(help_msg) if event.out else event.reply(help_msg))
            return

        status_msg = await (event.edit("📚 *Hujjat PRINCE AI bilimlar bazasiga indekslanmoqda...*") if event.out else event.reply("📚 *Hujjat indekslanmoqda...*"))

        try:
            # Case A: Attached document/file
            if target.file:
                size = getattr(target.file, "size", 0) or 0
                if size > MAX_BYTES:
                    await status_msg.edit("⚠️ Fayl hajmi 10 MB dan katta — Google Drive `PrinceAI/` papkasiga yuklang.")
                    return
                orig_name = getattr(target.file, "name", None) or f"tg_doc_{target.id}.txt"
                with tempfile.TemporaryDirectory() as tmpdir:
                    dl_path = Path(tmpdir) / orig_name
                    await target.download_media(file=str(dl_path))
                    extracted = extract_document_text(dl_path)
                if not extracted:
                    await status_msg.edit(f"⚠️ `{orig_name}` faylidan matn ajratib bo'lmadi (qo'llab-quvvatlanadigan formatlar: PDF, MD, TXT, JSON, CSV, PY).")
                    return
                content, mime = extracted
                doc_name = custom_name or orig_name
                storage_path = f"telegram/{target.chat_id}/{target.id}/{doc_name}"
            else:
                # Case B: Text message
                content = (target.raw_text or "").strip()
                if not content:
                    await status_msg.edit("⚠️ Reply qilingan xabarda matn yoki hujjat topilmadi.")
                    return
                mime = "text/plain"
                doc_name = custom_name or f"Telegram xabar #{target.id}"
                storage_path = f"telegram/{target.chat_id}/{target.id}.txt"

            res = await bridge.index_file_text(
                name=doc_name,
                text_content=content,
                storage_path=storage_path,
                mime_type=mime,
                storage_backend="oracle",
            )
            if not res:
                await status_msg.edit("⚠️ PRINCE AI Core bilan ulanib bo'lmadi.")
                return
            if res.get("skipped"):
                await status_msg.edit(f"ℹ️ **{doc_name}** allaqachon o'zgarishsiz indekslangan.")
            else:
                await status_msg.edit(
                    f"✅ **Bilimlar bazasiga qo'shildi!**\n"
                    f"📄 **Fayl:** `{doc_name}`\n"
                    f"🧩 **Vektor bo'laklar:** `{res.get('chunks_indexed', 1)}`\n"
                    f"🔍 Endi `/prince` yoki Dashboard orqali qidirishingiz mumkin."
                )
        except Exception as exc:
            logger.error("RAG index xatosi: %s", exc, exc_info=True)
            await status_msg.edit(f"⚠️ Indekslashda xatolik: {str(exc)[:180]}")
