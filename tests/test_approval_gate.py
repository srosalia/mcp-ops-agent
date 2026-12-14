from __future__ import annotations

import pytest

from app.api.main import AppContainer
from app.models import ApprovalStatus
from app.security.approval_gate import ApprovalRequiredError


@pytest.mark.asyncio
async def test_approval_gate_blocks_forged_and_replayed_tokens(
    isolated_container: AppContainer,
) -> None:
    gate = isolated_container.approval_gate
    db = isolated_container.db

    approval = gate.queue_action(
        run_id="run_test_1",
        session_id="sess_1",
        tool_name="update_crm_lead_stage",
        arguments={
            "account_id": "acc-veridian-002",
            "new_stage": "Sales Qualified Lead",
            "notes": "Qualified 450 seats",
        },
        reason="Test qualification",
        requested_by="ops-agent-1",
    )
    assert approval.status == ApprovalStatus.PENDING

    # 1. Forged token must fail
    with pytest.raises(ApprovalRequiredError):
        await isolated_container.mcp_bridge.call_tool(
            "update_crm_lead_stage",
            {
                "account_id": "acc-veridian-002",
                "new_stage": "Sales Qualified Lead",
                "notes": "Qualified 450 seats",
                "approval_token": "apr_forged_token_123",
            },
        )

    # 2. Approve & issue legitimate token
    decided, token = db.decide_approval(
        approval_id=approval.id,
        approve=True,
        reviewer_id="manager-1",
        note="Looks good",
    )
    assert decided.status == ApprovalStatus.APPROVED
    assert token is not None

    # 3. Tampered arguments with valid token must fail
    with pytest.raises(ApprovalRequiredError):
        await isolated_container.mcp_bridge.call_tool(
            "update_crm_lead_stage",
            {
                "account_id": "acc-veridian-002",
                "new_stage": "Churned",
                "notes": "Qualified 450 seats",
                "approval_token": token,
            },
        )

    # 4. Exact matching args with valid token succeeds
    result = await isolated_container.mcp_bridge.call_tool(
        "update_crm_lead_stage",
        {
            "account_id": "acc-veridian-002",
            "new_stage": "Sales Qualified Lead",
            "notes": "Qualified 450 seats",
            "approval_token": token,
        },
    )
    assert result["status"] == "executed"
    assert result["result"]["new_stage"] == "Sales Qualified Lead"

    # 5. Replaying the same token a second time must fail
    with pytest.raises(ApprovalRequiredError):
        await isolated_container.mcp_bridge.call_tool(
            "update_crm_lead_stage",
            {
                "account_id": "acc-veridian-002",
                "new_stage": "Sales Qualified Lead",
                "notes": "Qualified 450 seats",
                "approval_token": token,
            },
        )


@pytest.mark.asyncio
async def test_rejected_approval_never_executes(isolated_container: AppContainer) -> None:
    gate = isolated_container.approval_gate
    db = isolated_container.db

    approval = gate.queue_action(
        run_id="run_test_2",
        session_id="sess_2",
        tool_name="draft_and_send_email",
        arguments={
            "to_email": "maya.chen@acmelogistics.io",
            "subject": "Refund confirmation",
            "body": "We issued a refund.",
            "account_id": "acc-acme-001",
        },
        reason="Draft email",
        requested_by="ops-agent-1",
    )
    decided, token = db.decide_approval(
        approval_id=approval.id,
        approve=False,
        reviewer_id="manager-1",
        note="Policy does not allow auto-refund",
    )
    assert decided.status == ApprovalStatus.REJECTED
    assert token is None
    assert len(isolated_container.adapters.email.sent_emails) == 0


@pytest.mark.asyncio
async def test_expired_approval_token_is_rejected(isolated_container: AppContainer) -> None:
    from datetime import timedelta
    from sqlalchemy import update
    from app.models import utc_now
    from app.storage.database import ApprovalRequestRow

    gate = isolated_container.approval_gate
    db = isolated_container.db

    approval = gate.queue_action(
        run_id="run_test_exp",
        session_id="sess_exp",
        tool_name="create_support_escalation",
        arguments={
            "account_id": "govph-npc",
            "severity": "medium",
            "summary": "Review advisory",
            "channel": "#compliance-alerts",
        },
        reason="Test TTL expiry",
        requested_by="ops-agent-1",
    )
    _, token = db.decide_approval(
        approval_id=approval.id,
        approve=True,
        reviewer_id="manager-1",
    )
    assert token is not None

    # Force token expiry in the past
    with db._session() as sess:
        sess.execute(
            update(ApprovalRequestRow)
            .where(ApprovalRequestRow.id == approval.id)
            .values(token_expires_at=utc_now() - timedelta(minutes=1))
        )
        sess.commit()

    with pytest.raises(ApprovalRequiredError, match="expired"):
        await isolated_container.mcp_bridge.call_tool(
            "create_support_escalation",
            {
                "account_id": "govph-npc",
                "severity": "medium",
                "summary": "Review advisory",
                "channel": "#compliance-alerts",
                "approval_token": token,
            },
        )
