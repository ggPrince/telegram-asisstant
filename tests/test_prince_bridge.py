import pytest
from services.prince_bridge import PrinceBridgeClient


@pytest.mark.asyncio
async def test_bridge_disabled_returns_none():
    b = PrinceBridgeClient(base_url="http://127.0.0.1:8100", service_token="tok", enabled=False)
    assert b.is_ready is False
    assert await b.create_task("Test") is None
    assert await b.list_tasks() is None
    assert await b.create_note("Qayd") is None
    assert await b.create_reminder("Eslatma", "2027-01-01T10:00:00+05:00") is None
    assert await b.create_expense(10000, "ovqat") is None
    assert await b.chat_quick("Salom") is None
    assert await b.list_pending_confirmations() is None


@pytest.mark.asyncio
async def test_bridge_unreachable_graceful_fallback():
    # Uses closed local port -> must never raise, returns None cleanly
    b = PrinceBridgeClient(base_url="http://127.0.0.1:19999", service_token="tok", enabled=True, timeout=0.3)
    assert b.is_ready is True
    assert await b.get_overview() is None
    assert await b.create_task("Unreachable test") is None
    assert await b.approve_confirmation("nonexistent") is None
    assert await b.reject_confirmation("nonexistent") is None


def test_rag_extract_document_text(tmp_path):
    from handlers.rag_index import extract_document_text

    md = tmp_path / "roadmap.md"
    md.write_text("# PRINCE AI\nRAG hujjat sinovi.", encoding="utf-8")
    res = extract_document_text(md)
    assert res is not None
    txt, mime = res
    assert "RAG hujjat sinovi" in txt
    assert mime == "text/markdown"

    empty = tmp_path / "empty.txt"
    empty.write_text("   ", encoding="utf-8")
    assert extract_document_text(empty) is None


def test_control_server_auth_check(monkeypatch):
    from types import SimpleNamespace
    from services.control_server import _authorized

    monkeypatch.setenv("PRINCE_SERVICE_TOKEN", "secret-token-123")
    req_ok = SimpleNamespace(headers={"X-Service-Token": "secret-token-123"})
    req_bad = SimpleNamespace(headers={"X-Service-Token": "wrong"})
    req_none = SimpleNamespace(headers={})
    assert _authorized(req_ok) is True
    assert _authorized(req_bad) is False
    assert _authorized(req_none) is False
