from __future__ import annotations

import pytest

from app.agent.llm_client import LLMResponse, run_with_retry
from app.agent.orchestrator import _parse_structured_output
from app.api.main import AppContainer
from app.models import ChatRequest, IntentType, UserRole


@pytest.mark.asyncio
async def test_retry_with_exponential_backoff_recovers_on_third_attempt() -> None:
    attempts = {"count": 0}

    async def flaky_op() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise RuntimeError("transient 429 rate limit")
        return "ok"

    result, retries = await run_with_retry(
        flaky_op,
        max_retries=3,
        timeout_seconds=2.0,
        base_delay=0.01,
    )
    assert result == "ok"
    assert retries == 2
    assert attempts["count"] == 3


def test_structured_output_validation_and_fallback() -> None:
    valid_json = """```json
    {
      "intent": "lead_qualification",
      "summary": "Qualified Veridian BioLabs as Enterprise.",
      "confidence": 0.94,
      "citations": ["kb-qual-003: B2B Lead Qualification Rubric"]
    }
    ```"""
    parsed = _parse_structured_output(valid_json)
    assert parsed.intent == IntentType.LEAD_QUALIFICATION
    assert parsed.confidence == 0.94

    # Malformed non-JSON degrades gracefully instead of crashing
    fallback = _parse_structured_output("Plain text summary without JSON")
    assert fallback.intent == IntentType.GENERAL_INQUIRY
    assert "structured_output_fallback" in fallback.guardrail_flags


@pytest.mark.asyncio
async def test_orchestrator_fallback_when_primary_llm_fails(
    isolated_container: AppContainer,
) -> None:
    class FailingLLM:
        async def complete(self, **kwargs) -> LLMResponse:
            raise RuntimeError("upstream provider outage")

    isolated_container.orchestrator.llm_client = FailingLLM()  # type: ignore[assignment]
    resp = await isolated_container.orchestrator.handle_chat(
        ChatRequest(
            session_id="sess-fallback",
            message="Qualify Veridian BioLabs for 450 seats and SOC2.",
            actor_role=UserRole.OPS_AGENT,
        )
    )
    assert resp.metrics.provider == "mock"
    assert resp.metrics.provider_fallback
    assert "mock" in resp.metrics.provider_steps
    assert resp.output.qualification is not None
    assert resp.output.qualification.account_id == "acc-veridian-002"


@pytest.mark.asyncio
async def test_viewer_role_blocks_mutating_proposals_and_logs_audit(
    isolated_container: AppContainer,
) -> None:
    resp = await isolated_container.orchestrator.handle_chat(
        ChatRequest(
            session_id="sess-viewer",
            message="Qualify Veridian BioLabs (450 seats) and update CRM stage + send pricing email.",
            actor_role=UserRole.VIEWER,
        )
    )
    assert "rbac_denied" in resp.output.guardrail_flags
    assert len(resp.output.proposed_actions) == 0
    assert any(t.status == "blocked_rbac" for t in resp.tool_trace)

    # Audit trail recorded the run
    logs = isolated_container.db.list_audit_logs(run_id=resp.run_id)
    assert len(logs) >= 3
