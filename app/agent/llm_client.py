from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypeVar

from app.config import Settings
from app.logging_config import log_event

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Approximate USD cost per 1M tokens (input, output)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-5-20250929": (3.00, 15.00),
    "claude-3-5-sonnet-latest": (3.00, 15.00),
    "claude-3-5-haiku-latest": (0.80, 4.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "mock-ops-v1": (0.0, 0.0),
}


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(model, (1.00, 4.00))
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000, 6)


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    provider: str
    model: str
    text: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    retries: int = 0


async def run_with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int,
    timeout_seconds: float,
    base_delay: float = 0.4,
) -> tuple[T, int]:
    """Execute an async LLM call with timeout and exponential backoff retries."""
    attempt = 0
    last_exc: Exception | None = None
    while attempt <= max_retries:
        try:
            result = await asyncio.wait_for(operation(), timeout=timeout_seconds)
            return result, attempt
        except Exception as exc:
            last_exc = exc
            if attempt >= max_retries:
                break
            delay = base_delay * (2**attempt)
            log_event(
                logger,
                logging.WARNING,
                "llm_call_retry",
                attempt=attempt + 1,
                max_retries=max_retries,
                delay_s=delay,
                error=str(exc),
            )
            await asyncio.sleep(delay)
            attempt += 1
    assert last_exc is not None
    raise last_exc


class AnthropicLLMClient:
    def __init__(self, settings: Settings) -> None:
        from anthropic import AsyncAnthropic

        self.settings = settings
        self.client = AsyncAnthropic(api_key=settings.anthropic_api_key)

    async def complete(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        anthropic_tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["input_schema"],
            }
            for t in tools
        ]
        anthropic_msgs = _to_anthropic_messages(messages)

        async def _call() -> Any:
            return await self.client.messages.create(
                model=self.settings.anthropic_model,
                max_tokens=1400,
                system=system_prompt,
                tools=anthropic_tools,
                messages=anthropic_msgs,
            )

        resp, retries = await run_with_retry(
            _call,
            max_retries=self.settings.llm_max_retries,
            timeout_seconds=self.settings.llm_timeout_seconds,
            base_delay=self.settings.llm_retry_base_delay,
        )

        text_parts: list[str] = []
        tool_calls: list[LLMToolCall] = []
        for block in resp.content:
            if getattr(block, "type", None) == "text":
                text_parts.append(block.text)
            elif getattr(block, "type", None) == "tool_use":
                tool_calls.append(
                    LLMToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(block.input or {}),
                    )
                )

        usage = getattr(resp, "usage", None)
        return LLMResponse(
            provider="anthropic",
            model=self.settings.anthropic_model,
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            retries=retries,
        )


class OpenAILLMClient:
    def __init__(self, settings: Settings) -> None:
        from openai import AsyncOpenAI

        self.settings = settings
        self.client = AsyncOpenAI(api_key=settings.openai_api_key)

    async def complete(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["input_schema"],
                },
            }
            for t in tools
        ]
        openai_msgs = [{"role": "system", "content": system_prompt}, *_to_openai_messages(messages)]

        async def _call() -> Any:
            return await self.client.chat.completions.create(
                model=self.settings.openai_model,
                messages=openai_msgs,
                tools=openai_tools,
                temperature=0.1,
            )

        resp, retries = await run_with_retry(
            _call,
            max_retries=self.settings.llm_max_retries,
            timeout_seconds=self.settings.llm_timeout_seconds,
            base_delay=self.settings.llm_retry_base_delay,
        )

        choice = resp.choices[0].message
        tool_calls: list[LLMToolCall] = []
        for tc in choice.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            tool_calls.append(LLMToolCall(id=tc.id, name=tc.function.name, arguments=args))

        usage = getattr(resp, "usage", None)
        return LLMResponse(
            provider="openai",
            model=self.settings.openai_model,
            text=(choice.content or "").strip(),
            tool_calls=tool_calls,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            retries=retries,
        )


class MockOpsLLMClient:
    """Deterministic multi-step B2B ops agent for zero-key demos, CI tests, and offline evals."""

    async def complete(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        latest_user = ""
        tool_results: dict[str, dict[str, Any]] = {}
        called_tools: set[str] = set()

        for msg in messages:
            if msg["role"] == "user" and isinstance(msg.get("content"), str):
                latest_user = msg["content"]
            elif msg["role"] == "tool":
                called_tools.add(msg["name"])
                try:
                    tool_results[msg["name"]] = json.loads(msg["content"])
                except json.JSONDecodeError:
                    tool_results[msg["name"]] = {"raw": msg["content"]}

        lower = latest_user.lower()
        approx_in = max(120, len(latest_user.split()) * 8 + len(tool_results) * 60)

        # Detect account entity from message
        account_query = _extract_account_hint(latest_user)

        # Step 1: Read-only context gathering
        if not called_tools:
            planned_reads: list[LLMToolCall] = []
            govph_source = _detect_govph_source(lower)
            if account_query and not (govph_source and "crm" not in lower):
                planned_reads.append(
                    LLMToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="get_crm_account",
                        arguments={"account_query": account_query},
                    )
                )
            if govph_source:
                planned_reads.append(
                    LLMToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="fetch_govph_notices",
                        arguments={"source_key": govph_source, "query": latest_user[:120], "limit": 3},
                    )
                )
            if not (govph_source and "crm" not in lower):
                kb_query = _build_kb_query(lower)
                planned_reads.append(
                    LLMToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="search_knowledge_base",
                        arguments={"query": kb_query, "limit": 2},
                    )
                )
            return LLMResponse(
                provider="mock",
                model="mock-ops-v1",
                tool_calls=planned_reads,
                input_tokens=approx_in,
                output_tokens=65,
            )

        account_payload = tool_results.get("get_crm_account", {})
        account = account_payload.get("account") if isinstance(account_payload, dict) else None

        # Step 2: If support/outage/refund & account found, also fetch recent tickets
        is_support_or_refund = any(
            kw in lower for kw in ("webhook", "outage", "ticket", "refund", "credit", "sla", "escalat", "broken", "timeout", "issue")
        )
        if account and is_support_or_refund and "list_recent_tickets" not in called_tools:
            return LLMResponse(
                provider="mock",
                model="mock-ops-v1",
                tool_calls=[
                    LLMToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="list_recent_tickets",
                        arguments={"account_id": account["account_id"], "limit": 5},
                    )
                ],
                input_tokens=approx_in,
                output_tokens=45,
            )

        # Step 3: Propose appropriate mutating MCP actions (which the HITL gate intercepts!)
        mutating_already_attempted = bool(
            called_tools & {"update_crm_lead_stage", "draft_and_send_email", "create_support_escalation"}
        )
        gov_payload = tool_results.get("fetch_govph_notices", {})
        gov_items = gov_payload.get("items", []) if isinstance(gov_payload, dict) else []

        if not mutating_already_attempted and gov_items and not account:
            proposed_calls: list[LLMToolCall] = []
            top_notice = gov_items[0]
            source_key = str(gov_payload.get("source_key", "notice"))
            is_read_only = any(kw in lower for kw in ("read only", "read-only", "no write", "summary only"))
            if not is_read_only:
                if any(kw in lower for kw in ("update crm", "crm stage", "crm opportunity")):
                    default_acc = (
                        "acc-kestrel-003"
                        if source_key in {"ecommerce_catalog", "fx_rates"}
                        else "acc-acme-001"
                        if source_key == "github_status"
                        else "acc-veridian-002"
                    )
                    target_stage = "Discovery" if source_key in {"ecommerce_catalog", "fx_rates"} else "Proposal Sent"
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="update_crm_lead_stage",
                            arguments={
                                "account_id": default_acc,
                                "new_stage": target_stage,
                                "notes": f"[{source_key}] {top_notice['title']} ({top_notice['url']})",
                            },
                        )
                    )
                email_match = re.search(r"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})", latest_user)
                if any(kw in lower for kw in ("email", "digest", "send", "draft", "brief")) and not any(
                    kw in lower for kw in ("update crm", "crm stage", "crm opportunity")
                ):
                    recipient = email_match.group(1) if email_match else "compliance-team@example.com"
                    bullet_lines = "\n".join(
                        f"- {item['title']} ({item['url']})" for item in gov_items[:3]
                    )
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="draft_and_send_email",
                            arguments={
                                "to_email": recipient,
                                "subject": f"Public Notice Digest — {gov_payload.get('agency_name', 'gov.ph')}",
                                "body": (
                                    f"Latest normalized items from {gov_payload.get('agency_name', 'gov.ph')} "
                                    f"(mode: {gov_payload.get('fetch_mode', 'live')}):\n\n"
                                    f"{bullet_lines}\n\n"
                                    "Review and approve before sending."
                                ),
                                "account_id": "",
                            },
                        )
                    )
                if any(kw in lower for kw in ("alert", "escalat", "notify", "review")) and not any(
                    kw in lower for kw in ("update crm", "crm stage", "crm opportunity")
                ):
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="create_support_escalation",
                            arguments={
                                "account_id": f"govph-{source_key}",
                                "severity": "medium",
                                "summary": f"{top_notice['source_agency']}: {top_notice['title']} ({top_notice['url']})",
                                "channel": "#ops-alerts",
                            },
                        )
                    )
            if proposed_calls:
                return LLMResponse(
                    provider="mock",
                    model="mock-ops-v1",
                    tool_calls=proposed_calls,
                    input_tokens=approx_in,
                    output_tokens=110,
                )

        if not mutating_already_attempted and account:
            proposed_calls: list[LLMToolCall] = []
            if is_support_or_refund:
                if any(kw in lower for kw in ("webhook", "outage", "escalat", "p1", "timeout")):
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="create_support_escalation",
                            arguments={
                                "account_id": account["account_id"],
                                "severity": "high",
                                "summary": f"Enterprise SLA escalation for {account['company_name']}: {latest_user[:140]}",
                                "channel": "#support-escalations",
                            },
                        )
                    )
                if any(kw in lower for kw in ("refund", "credit", "email", "reply", "respond", "sla")):
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="draft_and_send_email",
                            arguments={
                                "to_email": account["contact_email"],
                                "subject": f"SLA Review & Next Steps — {account['company_name']}",
                                "body": (
                                    f"Hi {account['contact_name']},\n\n"
                                    "We have escalated your production webhook issue to our on-call engineering team "
                                    "and queued an Enterprise SLA service credit review with our operations manager.\n\n"
                                    "Best regards,\nNorthstar Cloud Ops"
                                ),
                                "account_id": account["account_id"],
                            },
                        )
                    )
            else:
                # Lead qualification flow
                seats = int(account.get("seats", 0))
                target_stage = "Sales Qualified Lead" if seats >= 200 else "Discovery"
                if account.get("stage") != target_stage and any(
                    kw in lower for kw in ("qualify", "lead", "soc2", "sso", "pricing", "stage", "seats", "demo", "upgrade", "enterprise")
                ):
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="update_crm_lead_stage",
                            arguments={
                                "account_id": account["account_id"],
                                "new_stage": target_stage,
                                "notes": f"Qualified via MCP Ops Agent ({seats} seats; inquiry: {latest_user[:100]})",
                            },
                        )
                    )
                if any(kw in lower for kw in ("soc2", "pricing", "email", "send", "follow up", "packet", "brief", "advisory", "compliance")):
                    gov_items = tool_results.get("fetch_govph_notices", {}).get("items", [])
                    gov_note = (
                        f"\n\nLatest regulatory highlight ({gov_items[0]['source_agency']}): "
                        f"{gov_items[0]['title']} ({gov_items[0]['url']})"
                        if gov_items
                        else ""
                    )
                    proposed_calls.append(
                        LLMToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name="draft_and_send_email",
                            arguments={
                                "to_email": account["contact_email"],
                                "subject": (
                                    f"Compliance Briefing & Enterprise SSO — {account['company_name']}"
                                    if gov_items
                                    else f"SOC2 Type II Packet & Enterprise Pricing — {account['company_name']}"
                                ),
                                "body": (
                                    f"Hi {account['contact_name']},\n\n"
                                    "Thank you for reaching out about Enterprise SSO and SOC2 Type II compliance. "
                                    "Our Enterprise tier starts at $48,000/yr with SAML 2.0 SSO and dedicated solutions engineering."
                                    f"{gov_note}\n\n"
                                    "Would Thursday at 2pm work for a technical walkthrough?\n\n"
                                    "Best,\nNorthstar Cloud Solutions"
                                ),
                                "account_id": account["account_id"],
                            },
                        )
                    )

            if proposed_calls:
                return LLMResponse(
                    provider="mock",
                    model="mock-ops-v1",
                    tool_calls=proposed_calls,
                    input_tokens=approx_in,
                    output_tokens=110,
                )

        # Step 4: Final structured JSON output
        kb_hits = tool_results.get("search_knowledge_base", {}).get("results", [])
        citations = [f"{h['id']}: {h['title']}" for h in kb_hits]
        govph_payload = tool_results.get("fetch_govph_notices", {})
        govph_items = govph_payload.get("items", []) if isinstance(govph_payload, dict) else []
        for g in govph_items[:2]:
            citations.append(f"{g['id']}: {g['title']} ({g['url']})")
        tickets = tool_results.get("list_recent_tickets", {}).get("tickets", [])

        intent = "general_inquiry"
        if any(kw in lower for kw in ("refund", "credit", "billing")):
            intent = "billing_refund"
        elif is_support_or_refund:
            intent = "support_triage"
        elif account or any(kw in lower for kw in ("lead", "qualify", "pricing", "soc2", "seats")):
            intent = "lead_qualification"

        qualification = None
        if account:
            seats = int(account.get("seats", 0))
            arr = int(account.get("arr_usd", 0))
            if seats >= 200 or arr >= 50000:
                tier, fit_score, rec_stage = "enterprise", 92, "Sales Qualified Lead"
            elif seats >= 50 or arr >= 15000:
                tier, fit_score, rec_stage = "mid_market", 74, "Discovery"
            else:
                tier, fit_score, rec_stage = "smb", 52, "Marketing Qualified"
            signals = [
                f"Seats: {seats}",
                f"Current plan: {account.get('plan')} (ARR: ${arr:,})",
                f"Current CRM stage: {account.get('stage')}",
            ]
            if tickets:
                signals.append(f"Open/recent tickets: {len(tickets)} ({tickets[0]['ticket_id']})")
            qualification = {
                "account_id": account["account_id"],
                "company_name": account["company_name"],
                "tier": tier,
                "fit_score": fit_score,
                "recommended_stage": rec_stage,
                "key_signals": signals,
            }

        if account and is_support_or_refund:
            summary = (
                f"Triaged {account['company_name']} ({account['plan']}, ${account['arr_usd']:,} ARR). "
                f"Found {len(tickets)} recent ticket(s) and matched Enterprise SLA/refund policies. "
                "Sensitive follow-up actions have been queued for human manager approval before execution."
            )
        elif govph_items and not account:
            summary = (
                f"Fetched {len(govph_items)} real notice(s) from {govph_payload.get('agency_name', 'gov.ph')} "
                f"(mode: {govph_payload.get('fetch_mode', 'live')}, sha256: {str(govph_payload.get('raw_sha256', ''))[:10]}). "
                f"Top notice: \"{govph_items[0]['title']}\". "
                "Proposed follow-up action is waiting in Pending Approvals."
            )
        elif account and govph_items:
            summary = (
                f"Normalized {len(govph_items)} real public notice(s) from {govph_payload.get('agency_name', 'gov.ph')} "
                f"(mode: {govph_payload.get('fetch_mode', 'unknown')}) and cross-referenced {account['company_name']} "
                f"({account['seats']} seats). Drafted a compliance briefing email queued behind the human approval gate."
            )
        elif account:
            summary = (
                f"Qualified {account['company_name']} ({account['seats']} seats) as "
                f"{qualification['tier']} (fit score {qualification['fit_score']}/100). "
                "CRM stage update and outbound follow-up are queued behind the human approval gate."
            )
        else:
            summary = (
                "Searched the internal knowledge base and returned relevant policy guidance. "
                "No matching CRM account was found, so no mutating actions were queued."
            )

        payload = {
            "intent": intent,
            "summary": summary,
            "confidence": 0.91 if account else 0.78,
            "qualification": qualification,
            "citations": citations,
            "proposed_actions": [],
            "guardrail_flags": [],
        }
        return LLMResponse(
            provider="mock",
            model="mock-ops-v1",
            text=json.dumps(payload),
            input_tokens=approx_in,
            output_tokens=160,
        )


def create_llm_client(settings: Settings) -> AnthropicLLMClient | OpenAILLMClient | MockOpsLLMClient:
    provider = settings.effective_provider()
    if provider == "anthropic":
        return AnthropicLLMClient(settings)
    if provider == "openai":
        return OpenAILLMClient(settings)
    return MockOpsLLMClient()


def _extract_account_hint(text: str) -> str | None:
    for pattern in (
        r"(acc-[a-z0-9-]+)",
        r"([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})",
        r"\b(acme(?:\s+logistics)?|veridian(?:\s+biolabs)?|kestrel(?:\s+retail)?)\b",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _detect_govph_source(lower_text: str) -> str | None:
    if any(k in lower_text for k in ("ecommerce_catalog", "shopping", "retail", "merchandising", "storefront", "product sku")):
        return "ecommerce_catalog"
    if any(k in lower_text for k in ("fx_rates", "exchange rate", "usd to php", "usd/php", "currency", "treasury")):
        return "fx_rates"
    if any(k in lower_text for k in ("github_status", "githubstatus", "github incident", "github outage", "platform incident")):
        return "github_status"
    if any(k in lower_text for k in ("gppb", "procurement", "bidding")):
        return "gppb"
    if any(k in lower_text for k in ("official gazette", "officialgazette", "republic act")):
        return "official_gazette"
    if any(k in lower_text for k in ("gov.ph", "privacy.gov", "npc", "data privacy", "regulatory")):
        return "npc"
    return None


def _build_kb_query(lower_text: str) -> str:
    if any(k in lower_text for k in ("refund", "credit", "billing")):
        return "refund service credit billing approval policy"
    if any(k in lower_text for k in ("webhook", "outage", "sla", "escalat", "timeout")):
        return "enterprise sla escalation outage policy"
    if any(k in lower_text for k in ("soc2", "sso", "security", "compliance")):
        return "soc2 sso compliance enterprise pricing"
    return "lead qualification rubric enterprise stage crm"


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        role = msg["role"]
        if role == "user":
            converted.append({"role": "user", "content": msg["content"]})
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": msg["content"]})
            for tc in msg.get("tool_calls", []):
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": tc["name"],
                        "input": tc["arguments"],
                    }
                )
            if blocks:
                converted.append({"role": "assistant", "content": blocks})
        elif role == "tool":
            tool_block = {
                "type": "tool_result",
                "tool_use_id": msg["tool_call_id"],
                "content": msg["content"],
            }
            if converted and converted[-1]["role"] == "user" and isinstance(converted[-1]["content"], list):
                converted[-1]["content"].append(tool_block)
            else:
                converted.append({"role": "user", "content": [tool_block]})
    return converted


def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        role = msg["role"]
        if role == "user":
            converted.append({"role": "user", "content": msg["content"]})
        elif role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
            if msg.get("tool_calls"):
                entry["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc["arguments"]),
                        },
                    }
                    for tc in msg["tool_calls"]
                ]
            converted.append(entry)
        elif role == "tool":
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": msg["tool_call_id"],
                    "content": msg["content"],
                }
            )
    return converted
