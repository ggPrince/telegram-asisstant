import time
import pytest

from services.tempmail_service import (
    TempMailManager,
    extract_action_links,
    extract_otp_codes,
    format_email_alert_html,
    format_remaining,
    html_to_clean_text,
    sanitize_prefix,
)


class FakeMailTmClient:
    def __init__(self):
        self.created = []
        self.deleted = []
        self.inbox_items = []
        self.full_messages = {}
        self.require_token_refresh = False

    async def create_account(self, prefix=None):
        pref = sanitize_prefix(prefix)
        acc_id = f"acc_{len(self.created) + 1}"
        addr = f"{pref}@euploading.com"
        pwd = "secret_password"
        tok = f"tok_{acc_id}_1"
        self.created.append((acc_id, addr))
        return acc_id, addr, pwd, tok

    async def get_token(self, address, password):
        return "tok_refreshed"

    async def list_messages(self, token):
        if self.require_token_refresh and token != "tok_refreshed":
            return 401, []
        return 200, list(self.inbox_items)

    async def get_message(self, token, msg_id):
        return self.full_messages.get(msg_id)

    async def delete_account(self, token, account_id):
        self.deleted.append(account_id)
        return True


def test_sanitize_prefix():
    assert sanitize_prefix("Alisher_01!") == "alisher_01"
    assert len(sanitize_prefix(None)) == 9
    assert len(sanitize_prefix("a")) >= 4


def test_html_to_clean_text():
    raw_html = (
        "<html><head><style>body{color:red}</style></head>"
        "<body><h1>Welcome</h1><script>alert(1)</script><p>Your code is <b>482910</b></p></body></html>"
    )
    cleaned = html_to_clean_text(raw_html)
    assert "Welcome" in cleaned
    assert "482910" in cleaned
    assert "alert(1)" not in cleaned
    assert "color:red" not in cleaned


def test_extract_otp_codes_context_and_fallback():
    assert extract_otp_codes("Verification code", "Your OTP code is 482910. Valid 10 min.") == ["482910"]
    assert extract_otp_codes("Tasdiqlash", "Tasdiqlash kodi: 123-456") == ["123456"]
    # Yilni (2026) OTP deb olmasligi kerak
    assert extract_otp_codes("Newsletter 2026", "Copyright 2026 Company Inc.") == []
    assert extract_otp_codes("Login", "Use 908412 to sign in. Copyright 2026.") == ["908412"]


def test_extract_action_links_filters_noise():
    html_part = """
    <a href="https://example.com/unsubscribe?id=1">Unsubscribe</a>
    <a href="https://app.example.com/auth/verify?token=abc123">Verify Email</a>
    <a href="https://twitter.com/example">Twitter</a>
    """
    links = extract_action_links([html_part], "")
    assert links == ["https://app.example.com/auth/verify?token=abc123"]


def test_format_remaining():
    assert format_remaining(3600) == "1 soat"
    assert format_remaining(5400) == "1 soat 30 daq"
    assert format_remaining(45) == "45 soniya"


@pytest.mark.asyncio
async def test_tempmail_manager_lifecycle_and_polling(tmp_path):
    db_file = str(tmp_path / "test_tm.db")
    fake_api = FakeMailTmClient()
    mgr = TempMailManager(db_path=db_file, api_client=fake_api)

    notified = []

    async def on_new(acc, msg):
        notified.append((acc.address, msg.msg_id, msg.otp_codes))

    mgr.set_callbacks(on_new_message=on_new)

    acc = await mgr.create_new_mailbox(prefix="demo")
    assert acc.address == "demo@euploading.com"

    fake_api.require_token_refresh = True
    fake_api.inbox_items = [{"id": "m1", "subject": "Verify your account"}]
    fake_api.full_messages["m1"] = {
        "id": "m1",
        "from": {"name": "GitHub", "address": "noreply@github.com"},
        "subject": "Verify your account",
        "text": "",
        "html": [
            "<p>Your verification code is <b>739204</b></p>"
            '<a href="https://github.com/verify?token=xyz">Confirm</a>'
        ],
    }

    new_msgs = await mgr.poll_once(notify=True)
    assert len(new_msgs) == 1
    assert new_msgs[0].otp_codes == ["739204"]
    assert new_msgs[0].action_links == ["https://github.com/verify?token=xyz"]
    assert notified == [("demo@euploading.com", "m1", ["739204"])]

    # Qayta poll qilganda dublikat bildirishnoma yubormasligi kerak
    again = await mgr.poll_once(notify=True)
    assert again == []
    assert len(notified) == 1

    alert_html = format_email_alert_html(new_msgs[0], full=False)
    assert "<code>739204</code>" in alert_html
    assert "https://github.com/verify?token=xyz" in alert_html

    # Uzaytirish va to'xtatish
    ext = await mgr.extend_active_mailbox(extra_seconds=1800)
    assert ext is not None and ext.expires_at > acc.expires_at

    stopped = await mgr.stop_active_mailbox(delete_remote=True)
    assert stopped is not None
    assert "acc_1" in fake_api.deleted
    assert await mgr.get_active_account() is None
    if mgr._poll_task:
        mgr._poll_task.cancel()
