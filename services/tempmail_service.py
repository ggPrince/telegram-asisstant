import asyncio
import html
import logging
import os
import re
import secrets
import string
import time
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Optional

import aiohttp
import aiosqlite
from bs4 import BeautifulSoup

logger = logging.getLogger("TempMailService")

DB_PATH = os.path.join("data", "assistant.db")
MAIL_TM_BASE = "https://api.mail.tm"
DEFAULT_TTL_SECONDS = 3600  # 1 soat
MAX_TTL_SECONDS = 6 * 3600  # maksimal 6 soat
POLL_INTERVAL_SECONDS = 8.0

_PREFIX_CLEAN_RE = re.compile(r"[^a-z0-9._-]+")
_URL_RE = re.compile(r"https?://[^\s<>\"'()]+", re.IGNORECASE)

# OTP / tasdiqlash kodi qidirish regexlari
_OTP_CONTEXT_RE = re.compile(
    r"(?:verification\s+code|tasdiqlash\s+kod\w*|code|kod\w*|otp|pin|passcode|verify|confirm|tasdiqlash|parol\w*|token|код\w*|подтвержд\w*)"
    r"[^\n\r0-9]{0,20}"
    r"(?<!\d)(\d{4,8}|\d{3}[-\s]\d{3})(?!\d)",
    re.IGNORECASE,
)
_OTP_STANDALONE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")

_ACTION_LINK_KEYWORDS = (
    "verify",
    "confirm",
    "activate",
    "validation",
    "validate",
    "magic",
    "auth",
    "login",
    "signin",
    "sign-in",
    "reset",
    "token",
    "tasdiq",
    "complete",
    "accept",
)
_IGNORE_LINK_KEYWORDS = (
    "unsubscribe",
    "privacy",
    "terms",
    "policy",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "linkedin.com",
    "youtube.com",
    "tiktok.com",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".css",
    ".ico",
    "fonts.googleapis.com",
)


class TempMailError(Exception):
    """TempMail API yoki tarmoq xatoligi."""


@dataclass
class TempMailAccount:
    account_id: str
    address: str
    password: str
    token: str
    created_at: float
    expires_at: float
    received_count: int = 0
    is_active: bool = True


@dataclass
class TempMailMessage:
    msg_id: str
    account_id: str
    address: str
    sender: str
    subject: str
    body_text: str
    otp_codes: list[str]
    action_links: list[str]
    received_at: float


def sanitize_prefix(prefix: Optional[str]) -> str:
    """Foydalanuvchi bergan email prefiksini xavfsiz formatga keltiradi."""
    if not prefix:
        rand_letters = "".join(secrets.choice(string.ascii_lowercase) for _ in range(4))
        rand_digits = "".join(secrets.choice(string.digits) for _ in range(4))
        return f"u{rand_letters}{rand_digits}"

    cleaned = _PREFIX_CLEAN_RE.sub("", prefix.strip().lower()).strip("._-")
    if len(cleaned) < 3:
        cleaned = (cleaned or "user") + secrets.token_hex(3)
    return cleaned[:20]


def html_to_clean_text(html_content: str) -> str:
    """HTML xatni toza o'qiladigan matnga o'giradi."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup(["script", "style", "head", "noscript", "meta", "title"]):
        tag.decompose()
    raw = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
    non_empty = [ln for ln in lines if ln]
    return "\n".join(non_empty)


def extract_otp_codes(subject: str, body_text: str) -> list[str]:
    """Xat mavzusi va matnidan tasdiqlash (OTP) kodlarini ajratib oladi."""
    combined = f"{subject or ''}\n{body_text or ''}"
    found: list[str] = []

    for m in _OTP_CONTEXT_RE.finditer(combined):
        code = re.sub(r"[\s-]+", "", m.group(1))
        if code and code not in found:
            found.append(code)

    if found:
        return found[:3]

    # Zaxira qidiruv: URLlarni olib tashlab, alohida turgan 4-8 xonali kodlarni tekshirish
    no_urls = _URL_RE.sub(" ", combined)
    for m in _OTP_STANDALONE_RE.finditer(no_urls):
        code = m.group(1)
        # Yillarni (1990..2035) OTP deb qabul qilmaslik
        if len(code) == 4 and 1990 <= int(code) <= 2035:
            continue
        if code not in found:
            found.append(code)
            if len(found) >= 2:
                break

    return found


def extract_action_links(html_parts: list[str], body_text: str) -> list[str]:
    """Xat ichidan eng muhim tasdiqlash / aktivatsiya havolalarini ajratib oladi."""
    candidates: list[tuple[int, str]] = []
    seen: set[str] = set()

    def _score_and_add(url: str, anchor_text: str = ""):
        clean_url = (url or "").strip().rstrip(".,);]>'\"")
        if not clean_url.lower().startswith(("http://", "https://")):
            return
        if clean_url in seen or len(clean_url) > 600:
            return
        low_url = clean_url.lower()
        low_anchor = (anchor_text or "").lower()
        if any(bad in low_url for bad in _IGNORE_LINK_KEYWORDS):
            return
        score = 0
        for kw in _ACTION_LINK_KEYWORDS:
            if kw in low_url:
                score += 3
            if kw in low_anchor:
                score += 2
        if score > 0:
            seen.add(clean_url)
            candidates.append((score, clean_url))

    for part in html_parts or []:
        if not part:
            continue
        soup = BeautifulSoup(part, "html.parser")
        for a in soup.find_all("a", href=True):
            _score_and_add(a.get("href", ""), a.get_text(" ", strip=True))

    for m in _URL_RE.finditer(body_text or ""):
        _score_and_add(m.group(0))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [url for _, url in candidates[:2]]


def _extract_members(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        members = payload.get("hydra:member")
        if isinstance(members, list):
            return [x for x in members if isinstance(x, dict)]
    return []


def format_remaining(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} soat {m} daq" if m else f"{h} soat"
    if m:
        return f"{m} daqiqa"
    return f"{s} soniya"


class MailTmClient:
    """Asinxron api.mail.tm REST mijoz."""

    def __init__(self, base_url: str = MAIL_TM_BASE):
        self.base_url = base_url.rstrip("/")

    async def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[dict] = None,
        token: Optional[str] = None,
    ) -> tuple[int, Any]:
        headers = {
            "User-Agent": "TelegramAssistant/1.0",
            "Accept": "application/json",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"

        url = f"{self.base_url}{path}"
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.request(method, url, json=json_body, headers=headers) as resp:
                    status = resp.status
                    if status == 204:
                        return status, None
                    text = await resp.text()
                    if not text.strip():
                        return status, None
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = {"raw": text[:300]}
                    return status, data
        except asyncio.TimeoutError as exc:
            raise TempMailError("Mail.tm serveri javob bermadi (timeout).") from exc
        except aiohttp.ClientError as exc:
            raise TempMailError(f"Tarmoq xatoligi: {exc}") from exc

    async def get_active_domain(self) -> str:
        status, data = await self._request("GET", "/domains")
        if status != 200:
            raise TempMailError(f"Domenlarni olib bo'lmadi (HTTP {status}).")
        members = _extract_members(data)
        active = [
            m.get("domain")
            for m in members
            if m.get("domain") and m.get("isActive", True) and not m.get("isPrivate", False)
        ]
        if not active:
            raise TempMailError("Hozircha faol vaqtinchalik email domeni topilmadi.")
        return str(active[0])

    async def create_account(self, prefix: Optional[str] = None) -> tuple[str, str, str, str]:
        """Yangi Mail.tm akkaunti yaratadi va (account_id, address, password, token) qaytaradi."""
        domain = await self.get_active_domain()
        password = secrets.token_urlsafe(18)

        last_err = "Akkaunt yaratilmadi"
        for attempt in range(3):
            base_pref = sanitize_prefix(prefix)
            if attempt > 0:
                base_pref = f"{base_pref[:15]}{secrets.token_hex(2)}"
            address = f"{base_pref}@{domain}"
            status, data = await self._request(
                "POST", "/accounts", json_body={"address": address, "password": password}
            )
            if status in (200, 201) and isinstance(data, dict) and data.get("id"):
                account_id = str(data["id"])
                token = await self.get_token(address, password)
                return account_id, address, password, token
            if status == 422:
                last_err = "Bu nom band, boshqa nom sinab ko'rilmoqda"
                continue
            if status == 429:
                raise TempMailError("Juda ko'p so'rov yuborildi (429). Birozdan keyin urinib ko'ring.")
            last_err = f"HTTP {status}"
            break

        raise TempMailError(f"Vaqtinchalik email yaratib bo'lmadi: {last_err}")

    async def get_token(self, address: str, password: str) -> str:
        status, data = await self._request(
            "POST", "/token", json_body={"address": address, "password": password}
        )
        if status != 200 or not isinstance(data, dict) or not data.get("token"):
            raise TempMailError(f"TempMail token olib bo'lmadi (HTTP {status}).")
        return str(data["token"])

    async def list_messages(self, token: str) -> tuple[int, list[dict]]:
        status, data = await self._request("GET", "/messages", token=token)
        if status != 200:
            return status, []
        return status, _extract_members(data)

    async def get_message(self, token: str, msg_id: str) -> Optional[dict]:
        status, data = await self._request("GET", f"/messages/{msg_id}", token=token)
        if status == 200 and isinstance(data, dict):
            return data
        return None

    async def delete_account(self, token: str, account_id: str) -> bool:
        try:
            status, _ = await self._request("DELETE", f"/accounts/{account_id}", token=token)
            return status in (200, 204, 404)
        except TempMailError:
            return False


class TempMailManager:
    """SQLite xotira va fon kuzatuvchi (auto-forward) bilan TempMail boshqaruvchisi."""

    def __init__(self, db_path: str = DB_PATH, api_client: Optional[MailTmClient] = None):
        self.db_path = db_path
        self.api = api_client or MailTmClient()
        self._db_ready = False
        self._poll_task: Optional[asyncio.Task] = None
        self._poll_lock: Optional[asyncio.Lock] = None
        self._on_new_message: Optional[Callable[[TempMailAccount, TempMailMessage], Coroutine[Any, Any, None]]] = None
        self._on_expired: Optional[Callable[[TempMailAccount], Coroutine[Any, Any, None]]] = None

    def set_callbacks(
        self,
        on_new_message: Optional[Callable[[TempMailAccount, TempMailMessage], Coroutine[Any, Any, None]]] = None,
        on_expired: Optional[Callable[[TempMailAccount], Coroutine[Any, Any, None]]] = None,
    ):
        self._on_new_message = on_new_message
        self._on_expired = on_expired

    async def init_db(self):
        if self._db_ready:
            return
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS tempmail_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    address TEXT NOT NULL UNIQUE,
                    password TEXT NOT NULL,
                    token TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    received_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS tempmail_messages (
                    msg_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    address TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body_text TEXT NOT NULL,
                    otp_codes TEXT NOT NULL DEFAULT '',
                    action_links TEXT NOT NULL DEFAULT '',
                    received_at REAL NOT NULL
                )
                """
            )
            await db.commit()
        self._db_ready = True

    async def get_active_account(self) -> Optional[TempMailAccount]:
        await self.init_db()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT account_id, address, password, token, created_at, expires_at, received_count, is_active
                FROM tempmail_accounts
                WHERE is_active = 1
                ORDER BY id DESC
                LIMIT 1
                """
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return TempMailAccount(
                    account_id=row["account_id"],
                    address=row["address"],
                    password=row["password"],
                    token=row["token"],
                    created_at=float(row["created_at"]),
                    expires_at=float(row["expires_at"]),
                    received_count=int(row["received_count"]),
                    is_active=bool(row["is_active"]),
                )

    async def create_new_mailbox(
        self, prefix: Optional[str] = None, ttl_seconds: int = DEFAULT_TTL_SECONDS
    ) -> TempMailAccount:
        """Eski faol emailni yopib, yangi vaqtinchalik email yaratadi va kuzatuvni boshlaydi."""
        await self.init_db()
        prev = await self.get_active_account()

        account_id, address, password, token = await self.api.create_account(prefix=prefix)
        now = time.time()
        expires_at = now + max(300, min(ttl_seconds, MAX_TTL_SECONDS))

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE tempmail_accounts SET is_active = 0 WHERE is_active = 1")
            await db.execute(
                """
                INSERT INTO tempmail_accounts
                    (account_id, address, password, token, is_active, created_at, expires_at, received_count)
                VALUES (?, ?, ?, ?, 1, ?, ?, 0)
                """,
                (account_id, address, password, token, now, expires_at),
            )
            await db.commit()

        # Eski akkauntni fonda tozalash
        if prev:
            asyncio.create_task(self.api.delete_account(prev.token, prev.account_id))

        self.ensure_poller_running()
        return TempMailAccount(
            account_id=account_id,
            address=address,
            password=password,
            token=token,
            created_at=now,
            expires_at=expires_at,
            received_count=0,
            is_active=True,
        )

    async def extend_active_mailbox(self, extra_seconds: int = DEFAULT_TTL_SECONDS) -> Optional[TempMailAccount]:
        await self.init_db()
        acc = await self.get_active_account()
        if not acc:
            return None
        now = time.time()
        new_exp = min(max(acc.expires_at, now) + extra_seconds, now + MAX_TTL_SECONDS)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE tempmail_accounts SET expires_at = ? WHERE account_id = ?",
                (new_exp, acc.account_id),
            )
            await db.commit()
        acc.expires_at = new_exp
        self.ensure_poller_running()
        return acc

    async def stop_active_mailbox(self, delete_remote: bool = True) -> Optional[TempMailAccount]:
        await self.init_db()
        acc = await self.get_active_account()
        if not acc:
            return None
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE tempmail_accounts SET is_active = 0 WHERE account_id = ?",
                (acc.account_id,),
            )
            await db.commit()
        if delete_remote:
            await self.api.delete_account(acc.token, acc.account_id)
        acc.is_active = False
        return acc

    async def list_stored_messages(self, account_id: str, limit: int = 15) -> list[TempMailMessage]:
        await self.init_db()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT msg_id, account_id, address, sender, subject, body_text, otp_codes, action_links, received_at
                FROM tempmail_messages
                WHERE account_id = ?
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (account_id, limit),
            ) as cur:
                rows = await cur.fetchall()
                return [self._row_to_msg(r) for r in rows]

    async def get_stored_message(self, msg_id: str) -> Optional[TempMailMessage]:
        await self.init_db()
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT msg_id, account_id, address, sender, subject, body_text, otp_codes, action_links, received_at
                FROM tempmail_messages
                WHERE msg_id = ?
                """,
                (msg_id,),
            ) as cur:
                row = await cur.fetchone()
                return self._row_to_msg(row) if row else None

    @staticmethod
    def _row_to_msg(row) -> TempMailMessage:
        otps = [c for c in (row["otp_codes"] or "").split(",") if c]
        links = [u for u in (row["action_links"] or "").splitlines() if u]
        return TempMailMessage(
            msg_id=row["msg_id"],
            account_id=row["account_id"],
            address=row["address"],
            sender=row["sender"],
            subject=row["subject"],
            body_text=row["body_text"],
            otp_codes=otps,
            action_links=links,
            received_at=float(row["received_at"]),
        )

    async def poll_once(self, notify: bool = True) -> list[TempMailMessage]:
        """Faol pochta qutisini bir marta tekshiradi, yangi xatlarni saqlaydi va qaytaradi."""
        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        async with self._poll_lock:
            return await self._poll_once_locked(notify=notify)

    async def _poll_once_locked(self, notify: bool = True) -> list[TempMailMessage]:
        acc = await self.get_active_account()
        if not acc:
            return []

        now = time.time()
        if now >= acc.expires_at:
            await self.stop_active_mailbox(delete_remote=True)
            if notify and self._on_expired:
                try:
                    await self._on_expired(acc)
                except Exception as exc:
                    logger.warning(f"TempMail expired callback xatosi: {exc}")
            return []

        token = acc.token
        status, items = await self.api.list_messages(token)
        if status == 401:
            # JWT tokenni qayta olish
            token = await self.api.get_token(acc.address, acc.password)
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute(
                    "UPDATE tempmail_accounts SET token = ? WHERE account_id = ?",
                    (token, acc.account_id),
                )
                await db.commit()
            acc.token = token
            status, items = await self.api.list_messages(token)

        if status != 200 or not items:
            return []

        # Mavjud msg_id larni tekshirish
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT msg_id FROM tempmail_messages WHERE account_id = ?",
                (acc.account_id,),
            ) as cur:
                seen_ids = {r[0] for r in await cur.fetchall()}

        new_messages: list[TempMailMessage] = []
        # Eng eskisidan yangisiga qarab qayta ishlash
        for raw_item in reversed(items):
            msg_id = str(raw_item.get("id") or "")
            if not msg_id or msg_id in seen_ids:
                continue

            full = await self.api.get_message(token, msg_id) or raw_item
            from_obj = full.get("from") or raw_item.get("from") or {}
            sender_name = str(from_obj.get("name") or "").strip()
            sender_addr = str(from_obj.get("address") or "unknown").strip()
            sender = f"{sender_name} <{sender_addr}>" if sender_name else sender_addr

            subject = str(full.get("subject") or raw_item.get("subject") or "(Mavzusiz)").strip()
            text_body = str(full.get("text") or "").strip()
            html_list = full.get("html") or []
            if isinstance(html_list, str):
                html_list = [html_list]
            if not text_body and html_list:
                text_body = html_to_clean_text("\n".join(str(p) for p in html_list if p))
            if not text_body:
                text_body = str(full.get("intro") or raw_item.get("intro") or "").strip()

            otp_codes = extract_otp_codes(subject, text_body)
            action_links = extract_action_links([str(p) for p in html_list if p], text_body)
            rec_ts = time.time()

            msg_obj = TempMailMessage(
                msg_id=msg_id,
                account_id=acc.account_id,
                address=acc.address,
                sender=sender,
                subject=subject,
                body_text=text_body,
                otp_codes=otp_codes,
                action_links=action_links,
                received_at=rec_ts,
            )

            inserted = False
            async with aiosqlite.connect(self.db_path) as db:
                cur = await db.execute(
                    """
                    INSERT OR IGNORE INTO tempmail_messages
                        (msg_id, account_id, address, sender, subject, body_text, otp_codes, action_links, received_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        msg_obj.msg_id,
                        msg_obj.account_id,
                        msg_obj.address,
                        msg_obj.sender,
                        msg_obj.subject,
                        msg_obj.body_text[:12000],
                        ",".join(msg_obj.otp_codes),
                        "\n".join(msg_obj.action_links),
                        msg_obj.received_at,
                    ),
                )
                if cur.rowcount and cur.rowcount > 0:
                    inserted = True
                    await db.execute(
                        "UPDATE tempmail_accounts SET received_count = received_count + 1 WHERE account_id = ?",
                        (acc.account_id,),
                    )
                await db.commit()

            seen_ids.add(msg_id)
            if not inserted:
                continue

            acc.received_count += 1
            new_messages.append(msg_obj)

            if notify and self._on_new_message:
                try:
                    await self._on_new_message(acc, msg_obj)
                except Exception as exc:
                    logger.warning(f"TempMail yangi xat bildirishnoma xatosi: {exc}")

        return new_messages

    def ensure_poller_running(self):
        if self._poll_task and not self._poll_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._poll_task = loop.create_task(self._poll_loop())
        except RuntimeError:
            pass

    async def _poll_loop(self):
        logger.info("TempMail fon kuzatuvchisi ishga tushirildi.")
        while True:
            try:
                acc = await self.get_active_account()
                if not acc:
                    # Faol email yo'q bo'lsa, tarmoq so'rovi qilmasdan kutish
                    await asyncio.sleep(15.0)
                    continue
                await self.poll_once(notify=True)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"TempMail poll tsiklida xatolik: {exc}")
            await asyncio.sleep(POLL_INTERVAL_SECONDS)


def format_email_alert_html(msg: TempMailMessage, full: bool = False) -> str:
    """Kelgan emailni Telegram HTML formatida chiroyli qilib shakllantiradi."""
    header = "📖 <b>XAT MATNI (TempMail)</b>" if full else "📬 <b>YANGI XAT KELDI! (TempMail)</b>"
    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📧 <b>Manzil:</b> <code>{html.escape(msg.address)}</code>",
        f"👤 <b>Kimdan:</b> {html.escape(msg.sender[:120])}",
        f"📌 <b>Mavzu:</b> <b>{html.escape(msg.subject[:180])}</b>",
    ]
    if msg.otp_codes:
        codes_html = "  ".join(f"<code>{html.escape(c)}</code>" for c in msg.otp_codes)
        lines.append(f"🔑 <b>Tasdiqlash kodi:</b> {codes_html}")

    if msg.action_links:
        for idx, link in enumerate(msg.action_links, start=1):
            label = "🔗 Tasdiqlash havolasi" if idx == 1 else f"🔗 Havola #{idx}"
            lines.append(f'<a href="{html.escape(link, quote=True)}">{label}</a>')

    body = (msg.body_text or "").strip()
    max_len = 2800 if full else 700
    if body:
        snippet = body[:max_len] + ("..." if len(body) > max_len else "")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append(f"<pre>{html.escape(snippet)}</pre>")
    else:
        lines.append("<i>(Xat matni bo'sh)</i>")

    return "\n".join(lines)


tempmail_manager = TempMailManager()
