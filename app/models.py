from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class UserRole(str, Enum):
    VIEWER = "viewer"
    OPS_AGENT = "ops_agent"
    OPS_MANAGER = "ops_manager"
    ADMIN = "admin"


class IntentType(str, Enum):
    LEAD_QUALIFICATION = "lead_qualification"
    SUPPORT_TRIAGE = "support_triage"
    BILLING_REFUND = "billing_refund"
    GENERAL_INQUIRY = "general_inquiry"
    BLOCKED_INJECTION = "blocked_injection"


class LeadTier(str, Enum):
    ENTERPRISE = "enterprise"
    MID_MARKET = "mid_market"
    SMB = "smb"
    UNQUALIFIED = "unqualified"
    UNKNOWN = "unknown"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    FAILED = "failed"


class ToolCallTrace(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    is_mutating: bool = False
    status: Literal["executed", "queued_for_approval", "blocked_guardrail", "blocked_rbac", "error"]
    latency_ms: float = 0.0
    result_summary: str = ""
    approval_id: str | None = None
    output: dict[str, Any] | None = None


class ProposedAction(BaseModel):
    tool_name: str
    arguments: dict[str, Any]
    reason: str
    risk_level: RiskLevel = RiskLevel.MEDIUM
    requires_approval: bool = True
    approval_id: str | None = None
    status: ApprovalStatus = ApprovalStatus.PENDING


class LeadQualification(BaseModel):
    account_id: str | None = None
    company_name: str | None = None
    tier: LeadTier = LeadTier.UNKNOWN
    fit_score: int = Field(default=0, ge=0, le=100)
    recommended_stage: str | None = None
    key_signals: list[str] = Field(default_factory=list)


OutputOutcome = Literal["first_pass", "recovered", "fallback", "no_final", "preblocked"]


class RunMetrics(BaseModel):
    output_outcome: OutputOutcome | None = None
    provider_steps: list[str] = Field(default_factory=list)
    provider_fallback: bool = False
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    retries: int = 0


class AgentStructuredOutput(BaseModel):
    """Strict Pydantic v2 contract validated on every agent response."""

    intent: IntentType
    summary: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)
    qualification: LeadQualification | None = None
    citations: list[str] = Field(default_factory=list)
    proposed_actions: list[ProposedAction] = Field(default_factory=list)
    guardrail_flags: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    session_id: str = Field(default="default-session", min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)
    actor_role: UserRole = UserRole.OPS_AGENT
    actor_id: str = Field(default="demo-operator", min_length=1, max_length=128)


class ChatResponse(BaseModel):
    run_id: str
    session_id: str
    output: AgentStructuredOutput
    tool_trace: list[ToolCallTrace] = Field(default_factory=list)
    metrics: RunMetrics


class ApprovalRecordView(BaseModel):
    id: str
    run_id: str
    session_id: str
    tool_name: str
    arguments: dict[str, Any]
    reason: str
    risk_level: RiskLevel
    status: ApprovalStatus
    requested_by: str
    decided_by: str | None = None
    decision_note: str | None = None
    execution_result: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reviewer_id: str = Field(default="ops-manager-1", min_length=1, max_length=128)
    reviewer_role: UserRole = UserRole.OPS_MANAGER
    note: str = Field(default="", max_length=500)


class ApprovalDecisionResponse(BaseModel):
    approval: ApprovalRecordView
    executed: bool
    tool_output: dict[str, Any] | None = None


class AuditLogView(BaseModel):
    id: int
    run_id: str
    session_id: str
    event_type: str
    actor_id: str
    actor_role: str
    tool_name: str | None = None
    status: str
    payload: dict[str, Any]
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0
    created_at: datetime


class NormalizedPublicNotice(BaseModel):
    """Typed JSON record normalized from non-API gov.ph XML/HTML feeds."""

    id: str
    source_agency: str
    title: str
    url: str
    published_at: str | None = None
    categories: list[str] = Field(default_factory=list)
    summary: str = ""


class PublicSourceResponse(BaseModel):
    """Resilient JSON API response with explicit provenance and fallback status."""

    source_key: str
    agency_name: str
    source_url: str
    fetch_mode: Literal["live", "sqlite_cache", "bundled_snapshot"]
    stale: bool = False
    fetched_at: str
    raw_sha256: str
    latency_ms: float = 0.0
    upstream_error: str | None = None
    count: int
    items: list[NormalizedPublicNotice] = Field(default_factory=list)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
