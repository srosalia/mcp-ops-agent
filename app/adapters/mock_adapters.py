from __future__ import annotations

import copy
import re
import uuid
from datetime import datetime, timezone
from typing import Any


DEFAULT_KB_ARTICLES: list[dict[str, Any]] = [
    {
        "id": "kb-sla-001",
        "title": "Enterprise SLA & Escalation Policy",
        "tags": ["sla", "enterprise", "escalation", "outage", "p1", "support"],
        "content": (
            "Enterprise accounts (ARR >= $50,000) have a 1-hour P1 response SLA and 99.95% uptime "
            "guarantee. Any production webhook failure or SSO outage affecting an Enterprise account "
            "must be escalated to #support-escalations with severity=high and an on-call engineer paged."
        ),
    },
    {
        "id": "kb-refund-002",
        "title": "Billing Refund & Service Credit Guardrails",
        "tags": ["refund", "credit", "billing", "invoice", "sla", "approval"],
        "content": (
            "Service credits up to 15% of monthly invoice value are eligible when uptime drops below "
            "SLA or a verified P1 outage exceeds 2 hours. All refunds, credits, and billing emails "
            "require human manager approval before execution. Support agents may never auto-issue refunds."
        ),
    },
    {
        "id": "kb-qual-003",
        "title": "B2B Lead Qualification Rubric (BANT + Fit Score)",
        "tags": ["lead", "qualification", "enterprise", "pricing", "soc2", "stage", "crm"],
        "content": (
            "Qualification tiers: Enterprise (200+ seats or >=$50k ARR potential, requires SOC2/SSO, "
            "fit_score 80-100, stage='Sales Qualified Lead'), Mid-Market (50-199 seats, $15k-$49k ARR, "
            "fit_score 60-79, stage='Discovery'), SMB (<50 seats, self-serve trial, stage='Marketing Qualified'). "
            "Always look up existing CRM records before proposing a stage change."
        ),
    },
    {
        "id": "kb-sec-004",
        "title": "Security & SOC2 Type II Compliance Packet",
        "tags": ["soc2", "security", "gdpr", "hipaa", "sso", "saml", "compliance"],
        "content": (
            "Northstar Cloud holds SOC2 Type II certification, supports SAML 2.0 SSO (Okta/Entra ID), "
            "and offers EU/US data residency on Enterprise plans. Standard annual Enterprise plans start "
            "at $48,000/yr for up to 250 seats with dedicated solutions engineering."
        ),
    },
]

DEFAULT_CRM_ACCOUNTS: dict[str, dict[str, Any]] = {
    "acc-acme-001": {
        "account_id": "acc-acme-001",
        "company_name": "Acme Logistics Corp",
        "domain": "acmelogistics.io",
        "contact_name": "Maya Chen",
        "contact_email": "maya.chen@acmelogistics.io",
        "plan": "Enterprise",
        "arr_usd": 96000,
        "seats": 320,
        "stage": "Active Customer",
        "csm": "Jordan Patel",
        "notes": "Key Q4 renewal account; strict webhook SLA requirements.",
    },
    "acc-veridian-002": {
        "account_id": "acc-veridian-002",
        "company_name": "Veridian BioLabs",
        "domain": "veridianbio.com",
        "contact_name": "Dr. Marcus Vance",
        "contact_email": "m.vance@veridianbio.com",
        "plan": "Prospect",
        "arr_usd": 0,
        "seats": 450,
        "stage": "Inbound Lead",
        "csm": "Unassigned",
        "notes": "Requested SOC2 Type II report and SSO pricing for 450 researchers.",
    },
    "acc-kestrel-003": {
        "account_id": "acc-kestrel-003",
        "company_name": "Kestrel Retail Group",
        "domain": "kestrelretail.com",
        "contact_name": "Elena Ruiz",
        "contact_email": "elena@kestrelretail.com",
        "plan": "Growth",
        "arr_usd": 24000,
        "seats": 85,
        "stage": "Active Customer",
        "csm": "Samira Al-Mansoor",
        "notes": "Evaluating upgrade to Enterprise tier next quarter.",
    },
}

DEFAULT_TICKETS: list[dict[str, Any]] = [
    {
        "ticket_id": "TKT-4821",
        "account_id": "acc-acme-001",
        "subject": "Production webhook delivery timeouts (502/504)",
        "severity": "high",
        "status": "open",
        "created_at": "2026-12-13T18:20:00Z",
        "summary": "Outbound order-sync webhooks failing for 3.5 hours; customer requesting SLA review.",
    },
    {
        "ticket_id": "TKT-4799",
        "account_id": "acc-acme-001",
        "subject": "Okta SAML group mapping question",
        "severity": "low",
        "status": "resolved",
        "created_at": "2026-12-08T11:05:00Z",
        "summary": "Provided SAML attribute mapping docs; resolved in 40 minutes.",
    },
    {
        "ticket_id": "TKT-4810",
        "account_id": "acc-kestrel-003",
        "subject": "CSV export encoding issue on non-ASCII SKUs",
        "severity": "medium",
        "status": "in_progress",
        "created_at": "2026-12-11T09:15:00Z",
        "summary": "Engineering preparing UTF-8 BOM fix for next release.",
    },
]

VALID_CRM_STAGES = {
    "Inbound Lead",
    "Marketing Qualified",
    "Discovery",
    "Sales Qualified Lead",
    "Proposal Sent",
    "Negotiation",
    "Active Customer",
    "At Risk",
    "Churned",
    "Disqualified",
}


class MockKnowledgeBaseAdapter:
    def __init__(self, articles: list[dict[str, Any]] | None = None) -> None:
        self._articles = copy.deepcopy(articles or DEFAULT_KB_ARTICLES)

    def search(self, query: str, limit: int = 3) -> list[dict[str, Any]]:
        tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
        scored: list[tuple[int, dict[str, Any]]] = []
        for article in self._articles:
            haystack = " ".join(
                [article["title"], article["content"], " ".join(article.get("tags", []))]
            ).lower()
            hay_tokens = set(re.findall(r"[a-z0-9]+", haystack))
            overlap = len(tokens & hay_tokens)
            tag_boost = sum(2 for t in article.get("tags", []) if t in tokens)
            score = overlap + tag_boost
            if score > 0:
                scored.append((score, article))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "id": art["id"],
                "title": art["title"],
                "relevance_score": score,
                "excerpt": art["content"],
            }
            for score, art in scored[: max(1, min(limit, 5))]
        ]


class MockCRMAdapter:
    def __init__(self, accounts: dict[str, dict[str, Any]] | None = None) -> None:
        self._accounts = copy.deepcopy(accounts or DEFAULT_CRM_ACCOUNTS)

    def get_account(self, account_query: str) -> dict[str, Any] | None:
        q = account_query.strip().lower()
        if not q:
            return None
        if q in self._accounts:
            return copy.deepcopy(self._accounts[q])
        for acc in self._accounts.values():
            fields = [
                acc["account_id"].lower(),
                acc["company_name"].lower(),
                acc["domain"].lower(),
                acc["contact_email"].lower(),
                acc["contact_name"].lower(),
            ]
            if any(q in f or f in q for f in fields):
                return copy.deepcopy(acc)
        # Token-level fallback match (e.g. "Acme" or "Veridian")
        q_tokens = set(re.findall(r"[a-z0-9]+", q))
        for acc in self._accounts.values():
            name_tokens = set(re.findall(r"[a-z0-9]+", acc["company_name"].lower()))
            if q_tokens & name_tokens:
                return copy.deepcopy(acc)
        return None

    def update_lead_stage(
        self,
        account_id: str,
        new_stage: str,
        notes: str = "",
    ) -> dict[str, Any]:
        if account_id not in self._accounts:
            raise ValueError(f"Unknown CRM account_id: {account_id}")
        if new_stage not in VALID_CRM_STAGES:
            raise ValueError(
                f"Invalid CRM stage '{new_stage}'. Allowed: {sorted(VALID_CRM_STAGES)}"
            )
        previous_stage = self._accounts[account_id]["stage"]
        self._accounts[account_id]["stage"] = new_stage
        if notes:
            existing = self._accounts[account_id].get("notes", "")
            self._accounts[account_id]["notes"] = f"{existing} | {notes}".strip(" |")
        return {
            "account_id": account_id,
            "company_name": self._accounts[account_id]["company_name"],
            "previous_stage": previous_stage,
            "new_stage": new_stage,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "notes": notes,
        }


class MockSupportAdapter:
    def __init__(self, tickets: list[dict[str, Any]] | None = None) -> None:
        self._tickets = copy.deepcopy(tickets or DEFAULT_TICKETS)
        self.escalations: list[dict[str, Any]] = []

    def list_recent_tickets(self, account_id: str, limit: int = 5) -> list[dict[str, Any]]:
        matches = [t for t in self._tickets if t["account_id"] == account_id]
        return copy.deepcopy(matches[: max(1, min(limit, 10))])

    def create_escalation(
        self,
        account_id: str,
        severity: str,
        summary: str,
        channel: str = "#support-escalations",
    ) -> dict[str, Any]:
        if severity not in {"low", "medium", "high", "critical"}:
            raise ValueError(f"Invalid severity '{severity}'")
        escalation = {
            "escalation_id": f"ESC-{uuid.uuid4().hex[:8].upper()}",
            "account_id": account_id,
            "severity": severity,
            "summary": summary,
            "channel": channel,
            "status": "dispatched",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.escalations.append(escalation)
        return copy.deepcopy(escalation)


class MockEmailAdapter:
    def __init__(self) -> None:
        self.sent_emails: list[dict[str, Any]] = []

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        if "@" not in to_email or "." not in to_email.split("@")[-1]:
            raise ValueError(f"Invalid recipient email: {to_email}")
        record = {
            "message_id": f"MSG-{uuid.uuid4().hex[:10].upper()}",
            "to_email": to_email,
            "subject": subject,
            "body_preview": body[:200],
            "account_id": account_id,
            "status": "sent_sandbox",
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        self.sent_emails.append(record)
        return copy.deepcopy(record)


class AdapterBundle:
    """Container holding all external service adapters (swap mocks for HubSpot/Gmail/Slack)."""

    def __init__(
        self,
        kb: MockKnowledgeBaseAdapter | None = None,
        crm: MockCRMAdapter | None = None,
        support: MockSupportAdapter | None = None,
        email: MockEmailAdapter | None = None,
    ) -> None:
        self.kb = kb or MockKnowledgeBaseAdapter()
        self.crm = crm or MockCRMAdapter()
        self.support = support or MockSupportAdapter()
        self.email = email or MockEmailAdapter()
