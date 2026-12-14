from __future__ import annotations

from typing import Any

from app.models import ApprovalRecordView, RiskLevel
from app.security.guardrails import MUTATING_TOOLS, TOOL_RISK_LEVELS
from app.storage.database import OpsDatabase


class ApprovalRequiredError(PermissionError):
    """Raised when a mutating MCP tool is invoked without a valid human approval token."""


class ApprovalGate:
    """Deterministic human-in-the-loop gate enforced at the MCP server boundary."""

    def __init__(self, db: OpsDatabase) -> None:
        self.db = db

    @staticmethod
    def is_mutating(tool_name: str) -> bool:
        return tool_name in MUTATING_TOOLS

    def queue_action(
        self,
        *,
        run_id: str,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str,
        requested_by: str,
    ) -> ApprovalRecordView:
        if not self.is_mutating(tool_name):
            raise ValueError(f"Tool '{tool_name}' is read-only and does not require approval")
        # Strip any spoofed approval_token supplied by an LLM or untrusted caller
        sanitized_args = {k: v for k, v in arguments.items() if k != "approval_token"}
        risk_level = TOOL_RISK_LEVELS.get(tool_name, RiskLevel.MEDIUM)
        return self.db.create_approval_request(
            run_id=run_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments=sanitized_args,
            reason=reason,
            risk_level=risk_level,
            requested_by=requested_by,
        )

    def authorize_execution(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        approval_token: str | None,
    ) -> ApprovalRecordView:
        """Verify and consume a single-use approval token before any mutating adapter executes."""
        if not approval_token or not approval_token.strip():
            raise ApprovalRequiredError(
                f"Blocked mutating tool '{tool_name}': missing human approval token."
            )
        sanitized_args = {k: v for k, v in arguments.items() if k != "approval_token"}
        try:
            return self.db.verify_and_consume_token(
                approval_token=approval_token.strip(),
                tool_name=tool_name,
                arguments=sanitized_args,
            )
        except PermissionError as exc:
            raise ApprovalRequiredError(str(exc)) from exc
