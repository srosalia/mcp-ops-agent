from __future__ import annotations

import pytest

from app.api.main import AppContainer
from app.security.approval_gate import ApprovalRequiredError


@pytest.mark.asyncio
async def test_mcp_lists_all_seven_expected_tools(isolated_container: AppContainer) -> None:
    tools = await isolated_container.mcp_bridge.list_tools_schema()
    names = {t["name"] for t in tools}
    assert names == {
        "search_knowledge_base",
        "get_crm_account",
        "list_recent_tickets",
        "fetch_govph_notices",
        "update_crm_lead_stage",
        "draft_and_send_email",
        "create_support_escalation",
    }


@pytest.mark.asyncio
async def test_read_only_mcp_tools_execute_directly(isolated_container: AppContainer) -> None:
    kb = await isolated_container.mcp_bridge.call_tool(
        "search_knowledge_base", {"query": "SOC2 enterprise pricing", "limit": 2}
    )
    assert kb["count"] >= 1

    crm = await isolated_container.mcp_bridge.call_tool(
        "get_crm_account", {"account_query": "Veridian BioLabs"}
    )
    assert crm["found"] is True
    assert crm["account"]["account_id"] == "acc-veridian-002"

    tickets = await isolated_container.mcp_bridge.call_tool(
        "list_recent_tickets", {"account_id": "acc-acme-001", "limit": 5}
    )
    assert tickets["count"] == 2


@pytest.mark.asyncio
async def test_mutating_mcp_tools_refuse_without_approval_token(
    isolated_container: AppContainer,
) -> None:
    with pytest.raises(ApprovalRequiredError):
        await isolated_container.mcp_bridge.call_tool(
            "update_crm_lead_stage",
            {
                "account_id": "acc-veridian-002",
                "new_stage": "Sales Qualified Lead",
                "notes": "Direct call without token",
            },
        )

    # Verify CRM state was NOT mutated
    acc = isolated_container.adapters.crm.get_account("acc-veridian-002")
    assert acc is not None
    assert acc["stage"] == "Inbound Lead"
