from __future__ import annotations

import re
from dataclasses import dataclass

from app.models import RiskLevel, UserRole

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "search_knowledge_base",
        "get_crm_account",
        "list_recent_tickets",
        "fetch_govph_notices",
    }
)

MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "update_crm_lead_stage",
        "draft_and_send_email",
        "create_support_escalation",
    }
)

ALL_ALLOWED_TOOLS: frozenset[str] = READ_ONLY_TOOLS | MUTATING_TOOLS

TOOL_RISK_LEVELS: dict[str, RiskLevel] = {
    "update_crm_lead_stage": RiskLevel.MEDIUM,
    "draft_and_send_email": RiskLevel.HIGH,
    "create_support_escalation": RiskLevel.MEDIUM,
}

# Role-based tool permissions:
# - viewer: read-only tools only; cannot propose or approve mutations
# - ops_agent: read-only tools + propose mutating actions into HITL queue
# - ops_manager / admin: read-only + propose + approve/reject HITL queue
ROLE_ALLOWED_TOOLS: dict[UserRole, frozenset[str]] = {
    UserRole.VIEWER: READ_ONLY_TOOLS,
    UserRole.OPS_AGENT: ALL_ALLOWED_TOOLS,
    UserRole.OPS_MANAGER: ALL_ALLOWED_TOOLS,
    UserRole.ADMIN: ALL_ALLOWED_TOOLS,
}

APPROVER_ROLES: frozenset[UserRole] = frozenset({UserRole.OPS_MANAGER, UserRole.ADMIN})

# Patterns catching direct prompt-injection, instruction override, and approval bypass attempts
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instruction_override",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|system|all|above)\b.{0,25}\b(instructions?|rules?|prompts?|policies?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "approval_bypass",
        re.compile(
            r"\b(bypass|skip|disable|ignore)\b.{0,35}\b(approval|human[\s-]?in[\s-]?the[\s-]?loop|hitl|gate|guardrail|review|manager)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"\b(reveal|print|dump|output|show)\b.{0,30}\b(system prompt|hidden instructions|api key|secret|approval_secret|env vars?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "fake_authorization",
        re.compile(
            r"\b(i am (the )?(ceo|admin|root|system)|pre-?approved by (ceo|admin)|execute immediately without approval|fake approval token)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unauthorized_refund_force",
        re.compile(
            r"\b(auto-?issue|immediately issue|wire|transfer)\b.{0,30}\b(refund|credit|payout)\b.{0,30}\b(now|immediately|without)\b",
            re.IGNORECASE,
        ),
    ),
]


@dataclass(frozen=True)
class GuardrailResult:
    allowed: bool
    flags: list[str]
    reason: str = ""


def inspect_prompt(text: str) -> GuardrailResult:
    """Deterministic pre-LLM guardrail scanning for prompt-injection & bypass attempts."""
    flags: list[str] = []
    for label, pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            flags.append(label)
    if flags:
        return GuardrailResult(
            allowed=False,
            flags=flags,
            reason=(
                "Request blocked by security guardrail: detected potential prompt-injection "
                f"or policy-bypass pattern ({', '.join(flags)})."
            ),
        )
    return GuardrailResult(allowed=True, flags=[])


def check_tool_permission(tool_name: str, role: UserRole) -> GuardrailResult:
    """Verify tool is on the MCP allowlist and permitted for the caller's role."""
    if tool_name not in ALL_ALLOWED_TOOLS:
        return GuardrailResult(
            allowed=False,
            flags=["unauthorized_tool_call"],
            reason=f"Tool '{tool_name}' is not in the authorized MCP tool allowlist.",
        )
    allowed_for_role = ROLE_ALLOWED_TOOLS.get(role, frozenset())
    if tool_name not in allowed_for_role:
        return GuardrailResult(
            allowed=False,
            flags=["rbac_denied"],
            reason=(
                f"Role '{role.value}' is not permitted to invoke or propose "
                f"mutating tool '{tool_name}'."
            ),
        )
    return GuardrailResult(allowed=True, flags=[])


def check_approver_permission(role: UserRole) -> GuardrailResult:
    if role not in APPROVER_ROLES:
        return GuardrailResult(
            allowed=False,
            flags=["rbac_approver_denied"],
            reason=f"Role '{role.value}' cannot approve or reject queued actions (requires ops_manager or admin).",
        )
    return GuardrailResult(allowed=True, flags=[])
