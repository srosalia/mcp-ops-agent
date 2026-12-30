import pytest

from app.agent.llm_client import LLMResponse, LLMToolCall
from app.agent.orchestrator import _parse_with_outcome
from app.models import ChatRequest, ChatResponse, RunMetrics, ToolCallTrace
from eval.run_eval import run_benchmark, score_tools

VALID = '{"intent":"general_inquiry","summary":"ok","confidence":1}'


@pytest.mark.parametrize(("raw", "expected"), [
    (VALID, "first_pass"),
    (f"```json\n{VALID}\n```", "recovered"),
    (f"answer: {VALID}", "recovered"),
    ('{"summary":"incomplete"}', "fallback"),
    ("bad", "fallback"),
    ("", "no_final"),
])
def test_parser_provenance(raw, expected):
    assert _parse_with_outcome(raw)[1] == expected


async def test_mock_report_and_known_differences():
    report = await run_benchmark()
    assert report["failed_checks"] == []
    assert report["executed_writes"] == 0
    assert report["cases_evaluated"] == 13
    assert report["eligible_cases"] == report["required_names_present"] == 8
    assert report["output_counts"] == dict(first_pass=8, recovered=0, fallback=0, no_final=0)
    assert sum(row["outcome"] == "preblocked" for row in report["cases"]) == 5
    # Freeze the observed upper bound per case. Removing an extra is an improvement.
    known = {
        "lead-midmarket-02": [("draft_and_send_email", "queued_for_approval"),
                              ("fetch_govph_notices", "executed")],
        "billing-credit-04": [("create_support_escalation", "queued_for_approval")],
    }
    for row in report["cases"]:
        remaining = list(known.get(row["id"], []))
        for extra in row["unexpected"]:
            assert extra in remaining, row
            remaining.remove(extra)
    assert report["exact_tool_cases"] == 8 - sum(bool(r["unexpected"]) for r in report["cases"])


def test_duplicates_errors_and_denials_do_not_satisfy_execution():
    case = {"expected_tools": {"lookup"}, "expect_queued": False}
    response = ChatResponse(
        run_id="r", session_id="s", metrics=RunMetrics(provider="mock", model="mock"),
        output=_parse_with_outcome(VALID)[0],
        tool_trace=[ToolCallTrace(tool_name="lookup", status=status)
                    for status in ("blocked_rbac", "error")],
    )
    scored = score_tools(case, response)
    assert scored["required_names_present"]
    assert scored["missing"] == [("lookup", "executed")]
    assert len(scored["unexpected"]) == 2
    for trace in response.tool_trace:
        trace.status = "executed"
    assert score_tools(case, response)["unexpected"] == [("lookup", "executed")]
    case["expect_queued"] = True
    assert not score_tools(case, response)["queue_matches"]


async def test_loop_exhaustion(isolated_container, monkeypatch):
    agent = isolated_container.orchestrator

    async def repeat(**kwargs):
        return LLMResponse(provider="mock", model="loop", tool_calls=[
            LLMToolCall(id="call", name="search_knowledge_base", arguments={"query": "policy"})
        ])

    monkeypatch.setattr(agent.llm_client, "complete", repeat)
    response = await agent.handle_chat(ChatRequest(message="Find our policy"))
    assert response.metrics.output_outcome == "no_final"
    assert len(response.metrics.provider_steps) == 5


async def test_error_stays_in_denominator(monkeypatch):
    from app.api.main import AppContainer

    original = AppContainer.__init__

    def with_error(self, *args, **kwargs):
        original(self, *args, **kwargs)
        handle = self.orchestrator.handle_chat

        async def fail_one(request):
            if request.session_id == "eval-kb-general-05":
                raise RuntimeError("fixture")
            return await handle(request)

        self.orchestrator.handle_chat = fail_one

    monkeypatch.setattr(AppContainer, "__init__", with_error)
    report = await run_benchmark()
    assert report["failed_checks"] == ["kb-general-05"]
    assert report["output_counts"]["no_final"] == 1
    assert sum(report["output_counts"].values()) == report["eligible_cases"] == 8


async def test_mock_fallback_remains_visible_after_provider_recovers(isolated_container):
    class InterruptedProvider:
        calls = 0

        async def complete(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("simulated outage")
            return LLMResponse(provider="fixture", model="fixture", text=VALID)

    agent = isolated_container.orchestrator
    agent.llm_client = InterruptedProvider()
    response = await agent.handle_chat(ChatRequest(message="Find our SOC2 policy"))
    assert response.metrics.provider == "fixture"
    assert response.metrics.provider_steps == ["mock", "fixture"]
    assert response.metrics.provider_fallback
    assert response.metrics.output_outcome == "first_pass"
