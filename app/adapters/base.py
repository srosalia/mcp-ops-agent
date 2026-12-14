from __future__ import annotations

from typing import Any, Protocol


class KnowledgeBaseAdapter(Protocol):
    """Interface for knowledge base search (e.g., Notion, Confluence, pgvector)."""

    def search(self, query: str, limit: int = 3) -> list[dict[str, Any]]: ...


class CRMAdapter(Protocol):
    """Interface for CRM account lookups and stage mutations (e.g., HubSpot, Salesforce)."""

    def get_account(self, account_query: str) -> dict[str, Any] | None: ...

    def update_lead_stage(
        self,
        account_id: str,
        new_stage: str,
        notes: str = "",
    ) -> dict[str, Any]: ...


class SupportAdapter(Protocol):
    """Interface for support ticket lookups and escalations (e.g., Zendesk, Linear, Slack)."""

    def list_recent_tickets(self, account_id: str, limit: int = 5) -> list[dict[str, Any]]: ...

    def create_escalation(
        self,
        account_id: str,
        severity: str,
        summary: str,
        channel: str = "#support-escalations",
    ) -> dict[str, Any]: ...


class EmailAdapter(Protocol):
    """Interface for outbound email delivery (e.g., Gmail API, Resend, SendGrid)."""

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        account_id: str | None = None,
    ) -> dict[str, Any]: ...
