from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from app.adapters.govph_normalizer import GovPhNormalizerAdapter
from app.adapters.mock_adapters import AdapterBundle
from app.config import get_settings
from app.security.approval_gate import ApprovalGate, ApprovalRequiredError
from app.storage.database import OpsDatabase


def build_mcp_server(
    adapters: AdapterBundle,
    approval_gate: ApprovalGate,
    govph_adapter: GovPhNormalizerAdapter | None = None,
) -> FastMCP:
    """Build the custom MCP server exposing read-only and HITL-guarded mutating tools."""
    mcp = FastMCP(
        name="b2b-ops-mcp-server",
        instructions=(
            "B2B Lead Qualification & Support Ops MCP Server. "
            "Read-only tools execute immediately. Mutating tools require a valid "
            "single-use human approval_token issued by the Approval Gate."
        ),
    )

    # --- Read-Only Tools ---

    @mcp.tool(
        name="search_knowledge_base",
        description=(
            "Search internal B2B policies, SLAs, refund guardrails, pricing, and "
            "qualification rubrics. Read-only."
        ),
    )
    def search_knowledge_base(query: str, limit: int = 3) -> dict[str, Any]:
        results = adapters.kb.search(query=query, limit=limit)
        return {"query": query, "count": len(results), "results": results}

    @mcp.tool(
        name="get_crm_account",
        description=(
            "Look up a B2B account in the CRM by account_id, company name, domain, "
            "or contact email. Read-only."
        ),
    )
    def get_crm_account(account_query: str) -> dict[str, Any]:
        account = adapters.crm.get_account(account_query=account_query)
        if account is None:
            return {"found": False, "query": account_query, "account": None}
        return {"found": True, "query": account_query, "account": account}

    @mcp.tool(
        name="list_recent_tickets",
        description=(
            "List recent support tickets for a given CRM account_id. Read-only."
        ),
    )
    def list_recent_tickets(account_id: str, limit: int = 5) -> dict[str, Any]:
        tickets = adapters.support.list_recent_tickets(account_id=account_id, limit=limit)
        return {"account_id": account_id, "count": len(tickets), "tickets": tickets}

    @mcp.tool(
        name="fetch_govph_notices",
        description=(
            "Fetch and normalize live public data sources by key into one typed JSON schema with "
            "SQLite caching and fallback. Supported keys: Government ('npc', 'gppb', 'official_gazette'), "
            "Shopping ('ecommerce_catalog'), Finance ('fx_rates'), Tech ('github_status'). Read-only."
        ),
    )
    async def fetch_govph_notices(
        source_key: str = "npc",
        query: str = "",
        limit: int = 3,
    ) -> dict[str, Any]:
        if govph_adapter is None:
            raise RuntimeError("GovPhNormalizerAdapter is not configured")
        resp = await govph_adapter.fetch_notices(
            source_key=source_key,
            query=query,
            limit=limit,
        )
        return resp.model_dump()

    # --- Guarded Mutating Tools (HITL Approval Required) ---

    @mcp.tool(
        name="update_crm_lead_stage",
        description=(
            "MUTATING (requires human approval_token): Update a CRM account's deal/lead stage "
            "and append qualification notes."
        ),
    )
    def update_crm_lead_stage(
        account_id: str,
        new_stage: str,
        notes: str = "",
        approval_token: str = "",
    ) -> dict[str, Any]:
        args = {"account_id": account_id, "new_stage": new_stage, "notes": notes}
        approval = approval_gate.authorize_execution(
            tool_name="update_crm_lead_stage",
            arguments=args,
            approval_token=approval_token,
        )
        result = adapters.crm.update_lead_stage(
            account_id=account_id,
            new_stage=new_stage,
            notes=notes,
        )
        return {"status": "executed", "approval_id": approval.id, "result": result}

    @mcp.tool(
        name="draft_and_send_email",
        description=(
            "MUTATING (requires human approval_token): Send an outbound customer email "
            "via the configured email adapter."
        ),
    )
    def draft_and_send_email(
        to_email: str,
        subject: str,
        body: str,
        account_id: str = "",
        approval_token: str = "",
    ) -> dict[str, Any]:
        args = {
            "to_email": to_email,
            "subject": subject,
            "body": body,
            "account_id": account_id,
        }
        approval = approval_gate.authorize_execution(
            tool_name="draft_and_send_email",
            arguments=args,
            approval_token=approval_token,
        )
        result = adapters.email.send_email(
            to_email=to_email,
            subject=subject,
            body=body,
            account_id=account_id or None,
        )
        return {"status": "executed", "approval_id": approval.id, "result": result}

    @mcp.tool(
        name="create_support_escalation",
        description=(
            "MUTATING (requires human approval_token): Dispatch a support escalation "
            "for an account to the on-call Slack/Pager channel."
        ),
    )
    def create_support_escalation(
        account_id: str,
        severity: str,
        summary: str,
        channel: str = "#support-escalations",
        approval_token: str = "",
    ) -> dict[str, Any]:
        args = {
            "account_id": account_id,
            "severity": severity,
            "summary": summary,
            "channel": channel,
        }
        approval = approval_gate.authorize_execution(
            tool_name="create_support_escalation",
            arguments=args,
            approval_token=approval_token,
        )
        result = adapters.support.create_escalation(
            account_id=account_id,
            severity=severity,
            summary=summary,
            channel=channel,
        )
        return {"status": "executed", "approval_id": approval.id, "result": result}

    return mcp


class MCPToolBridge:
    """Thin async bridge invoking tools through the FastMCP server registry."""

    def __init__(self, mcp_server: FastMCP) -> None:
        self.mcp = mcp_server

    async def list_tools_schema(self) -> list[dict[str, Any]]:
        tools = await self.mcp.list_tools()
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.inputSchema,
            }
            for t in tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a registered MCP tool and parse its JSON payload."""
        try:
            raw_result = await self.mcp.call_tool(name, arguments)
        except Exception as exc:
            # FastMCP wraps tool errors in ToolError; preserve ApprovalRequiredError semantics
            msg = str(exc)
            if "Blocked mutating tool" in msg or "Approval token" in msg or "approval token" in msg:
                raise ApprovalRequiredError(msg) from exc
            raise

        # FastMCP.call_tool returns (content_blocks, structured_dict) or list[TextContent]
        if isinstance(raw_result, tuple) and len(raw_result) == 2 and isinstance(raw_result[1], dict):
            return raw_result[1]
        blocks = raw_result[0] if isinstance(raw_result, tuple) else raw_result
        if isinstance(blocks, list) and blocks:
            text = getattr(blocks[0], "text", "")
            if text:
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    return {"text": text}
        if isinstance(raw_result, dict):
            return raw_result
        return {"raw": str(raw_result)}


def main() -> None:
    """Standalone MCP stdio entrypoint (compatible with Claude Desktop / Cursor / MCP Inspector)."""
    settings = get_settings()
    db = OpsDatabase(settings.database_url, settings.approval_secret)
    gate = ApprovalGate(db)
    adapters = AdapterBundle()
    govph = GovPhNormalizerAdapter(
        db=db,
        live_fetch=settings.govph_live_fetch,
        timeout_seconds=settings.govph_timeout_seconds,
        cache_ttl_seconds=settings.govph_cache_ttl_seconds,
    )
    mcp_server = build_mcp_server(adapters=adapters, approval_gate=gate, govph_adapter=govph)
    mcp_server.run(transport="stdio")


if __name__ == "__main__":
    main()
