"""
Drop-in async HTTP adapter for existing `telegram-asisstant` (mybot) -> PRINCE AI Core API.
Feature-flagged via `PRINCE_BRIDGE_ENABLED=true` so rollback to standalone SQLite takes 1 second.
Never throws unhandled exceptions into Telegram handlers — always returns None on Core downtime
so mybot gracefully continues with its local SQLite / Gemini fallback.
"""
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("PrinceBridge")


class PrinceBridgeClient:
    def __init__(
        self,
        base_url: str | None = None,
        service_token: str | None = None,
        enabled: bool | None = None,
        timeout: float = 4.0,
    ):
        self.base_url = (base_url or os.getenv("PRINCE_CORE_URL", "http://127.0.0.1:8100")).rstrip("/")
        self.service_token = (service_token or os.getenv("PRINCE_SERVICE_TOKEN", "")).strip()
        if enabled is None:
            self.enabled = os.getenv("PRINCE_BRIDGE_ENABLED", "false").lower() in ("1", "true", "yes")
        else:
            self.enabled = enabled
        self.timeout = timeout

    def _headers(self, channel: str = "telegram") -> dict[str, str]:
        return {
            "X-Service-Token": self.service_token,
            "X-Channel": channel,
            "Content-Type": "application/json",
        }

    @property
    def is_ready(self) -> bool:
        return self.enabled and bool(self.service_token)

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any] | list | None:
        if not self.is_ready:
            return None
        try:
            async with httpx.AsyncClient(timeout=timeout or self.timeout) as client:
                resp = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=self._headers(),
                    json=json_body,
                )
                if resp.status_code >= 400:
                    logger.warning("PrinceBridge %s %s -> HTTP %s", method, path, resp.status_code)
                    return None
                return resp.json()
        except Exception as exc:
            logger.warning("PrinceBridge unreachable (%s %s): %s", method, path, exc)
            return None

    # --- Overview ---
    async def get_overview(self) -> dict | None:
        res = await self._request("GET", "/api/v1/overview")
        return res if isinstance(res, dict) else None

    # --- Tasks ---
    async def create_task(self, title: str, priority: str = "medium", due_at: str | None = None) -> dict | None:
        payload: dict[str, Any] = {"title": title, "priority": priority}
        if due_at:
            payload["due_at"] = due_at
        res = await self._request("POST", "/api/v1/tasks", payload)
        return res if isinstance(res, dict) else None

    async def list_tasks(self, status: str | None = None) -> list[dict] | None:
        qs = f"?status={status}" if status else ""
        res = await self._request("GET", f"/api/v1/tasks{qs}")
        return res if isinstance(res, list) else None

    async def update_task(self, task_id: str, **fields: Any) -> dict | None:
        res = await self._request("PATCH", f"/api/v1/tasks/{task_id}", fields)
        return res if isinstance(res, dict) else None

    async def delete_task(self, task_id: str) -> dict | None:
        res = await self._request("DELETE", f"/api/v1/tasks/{task_id}")
        return res if isinstance(res, dict) else None

    # --- Notes ---
    async def create_note(self, content: str, title: str = "", tags: list[str] | None = None) -> dict | None:
        res = await self._request(
            "POST",
            "/api/v1/notes",
            {"title": title, "content": content, "tags": tags or ["telegram"]},
        )
        return res if isinstance(res, dict) else None

    async def list_notes(self, query: str | None = None) -> list[dict] | None:
        qs = f"?q={query}" if query else ""
        res = await self._request("GET", f"/api/v1/notes{qs}")
        return res if isinstance(res, list) else None

    async def delete_note(self, note_id: str) -> dict | None:
        res = await self._request("DELETE", f"/api/v1/notes/{note_id}")
        return res if isinstance(res, dict) else None

    # --- Reminders ---
    async def create_reminder(self, message: str, remind_at_iso: str, channel: str = "both") -> dict | None:
        res = await self._request(
            "POST",
            "/api/v1/reminders",
            {"message": message, "remind_at": remind_at_iso, "channel": channel},
        )
        return res if isinstance(res, dict) else None

    async def list_reminders(self, status: str | None = None) -> list[dict] | None:
        qs = f"?status={status}" if status else ""
        res = await self._request("GET", f"/api/v1/reminders{qs}")
        return res if isinstance(res, list) else None

    async def update_reminder(self, reminder_id: str, **fields: Any) -> dict | None:
        res = await self._request("PATCH", f"/api/v1/reminders/{reminder_id}", fields)
        return res if isinstance(res, dict) else None

    async def delete_reminder(self, reminder_id: str) -> dict | None:
        res = await self._request("DELETE", f"/api/v1/reminders/{reminder_id}")
        return res if isinstance(res, dict) else None

    # --- Expenses ---
    async def create_expense(
        self,
        amount: float,
        category: str,
        note: str = "",
        currency: str = "UZS",
    ) -> dict | None:
        res = await self._request(
            "POST",
            "/api/v1/expenses",
            {"amount": amount, "currency": currency, "category": category, "note": note},
        )
        return res if isinstance(res, dict) else None

    async def list_expenses(self) -> list[dict] | None:
        res = await self._request("GET", "/api/v1/expenses")
        return res if isinstance(res, list) else None

    async def delete_expense(self, expense_id: str) -> dict | None:
        res = await self._request("DELETE", f"/api/v1/expenses/{expense_id}")
        return res if isinstance(res, dict) else None

    # --- Unified AI Chat (Telegram <-> Dashboard shared memory) ---
    async def chat_quick(self, content: str, provider: str | None = None, model: str | None = None) -> dict | None:
        payload: dict[str, Any] = {"content": content}
        if provider:
            payload["provider"] = provider
        if model:
            payload["model"] = model
        res = await self._request("POST", "/api/v1/chat/quick", payload, timeout=28.0)
        return res if isinstance(res, dict) else None

    # --- LEVEL 2 / LEVEL 3 Confirmations ---
    async def list_pending_confirmations(self) -> list[dict] | None:
        res = await self._request("GET", "/api/v1/confirmations/pending")
        return res if isinstance(res, list) else None

    async def approve_confirmation(self, conf_id: str, pin: str | None = None) -> dict | None:
        body = {"pin": pin} if pin else {}
        res = await self._request("POST", f"/api/v1/confirmations/{conf_id}/approve", body)
        return res if isinstance(res, dict) else None

    async def reject_confirmation(self, conf_id: str) -> dict | None:
        res = await self._request("POST", f"/api/v1/confirmations/{conf_id}/reject")
        return res if isinstance(res, dict) else None

    # --- Files & RAG Indexing ---
    async def index_file_text(
        self,
        name: str,
        text_content: str,
        storage_path: str,
        mime_type: str = "text/plain",
        storage_backend: str = "oracle",
    ) -> dict | None:
        res = await self._request(
            "POST",
            "/api/v1/files/index-text",
            {
                "name": name[:260],
                "mime_type": mime_type,
                "storage_backend": storage_backend,
                "storage_path": storage_path[:600],
                "text_content": text_content[:40000],
            },
            timeout=25.0,
        )
        return res if isinstance(res, dict) else None


_bridge_singleton: PrinceBridgeClient | None = None


def get_prince_bridge() -> PrinceBridgeClient:
    global _bridge_singleton
    if _bridge_singleton is None:
        _bridge_singleton = PrinceBridgeClient()
    return _bridge_singleton
