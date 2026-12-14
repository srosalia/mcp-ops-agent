# MCP Ops Agent

[![CI](https://github.com/srosalia/mcp-ops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/srosalia/mcp-ops-agent/actions/workflows/ci.yml)

This app is a custom MCP server and human-in-the-loop (HITL) operations agent. It uses Python 3.12, FastAPI, Pydantic v2, and the official Python `mcp` SDK.

The agent reads data on its own. It stops before it changes any external record. A human manager must approve each change with a single-use approval token.

![MCP Ops Agent Demo](docs/mcp-ops-agent-demo.gif)

*Full video: [docs/mcp-ops-agent-demo.mp4](docs/mcp-ops-agent-demo.mp4)*

---

## Why This App Exists

Sales and support teams spend hours each day checking leads and support tickets across separate tools. Basic AI chatbots fail in real operations for three reasons:

1. **Unsafe writes:** A model error or prompt injection can change a CRM stage, send a wrong price, or promise a refund.
2. **No audit trail:** Managers cannot see which tools ran, why the agent suggested an action, or how much each run cost.
3. **Hard-coded tools:** Tool code lives inside one prompt script and cannot be reused in other clients.

### What This App Does

- **Checks context automatically:** The agent reads live external feeds (Government `gov.ph`, Shopping, Finance FX, Tech Status), policy articles, and sandbox CRM/ticket records. It returns a typed JSON summary.
- **Stops unsafe changes:** The MCP server blocks `update_crm_lead_stage`, `draft_and_send_email`, and `create_support_escalation` until an `ops_manager` or `admin` approves them.
- **Normalizes live external feeds into one JSON schema:** The app reads 6 live public sources sorted by field — **Government (`privacy.gov.ph`, `gppb.gov.ph`, `officialgazette.gov.ph`)**, **Shopping (`dummyjson.com` retail catalog)**, **Finance (`open.er-api.com` USD/PHP FX rates)**, and **Tech Status (`githubstatus.com` incidents)** — converts them into typed Pydantic v2 JSON, caches them in SQLite, and falls back to the cache if a site is down.
- **Interactive Guided Tour & Before → After inspector:** Open the Ops Console to filter sources by field, inspect raw vs. cleaned JSON side-by-side, switch roles (`viewer`, `ops_agent`, `ops_manager`) to test RBAC, or click **Start Guided Tour** (`← Back` / `Next →`).
- **Separates live data from sandbox data:** External feeds run live; CRM, ticket, and email writes use seeded sandbox adapters behind clean Python interfaces so you can swap in HubSpot, Lazada/Shopify, Gmail, or Slack.

---

## System Architecture

```mermaid
flowchart LR
    UI["Ops Console UI<br/>(Chat · Tool Trace · Approval Queue)"] --> API["FastAPI Backend<br/>(/api/chat · /api/approvals · /api/audit)"]
    API --> GUARD["Pre-LLM Guardrails<br/>(Prompt Injection + Roles)"]
    GUARD --> ORCH["Agent Loop<br/>(Claude / OpenAI / Mock + Retries)"]
    ORCH -->|"Read-only tools"| MCP["Custom MCP Server<br/>(Official Python mcp SDK)"]
    ORCH -->|"Write tools paused"| GATE["HITL Approval Gate<br/>(Single-Use HMAC Tokens)"]
    GATE -->|"Manager approves"| MCP
    MCP --> ADAPTERS["Adapters<br/>(Live gov.ph · Sandbox CRM / Email / Support)"]
    ORCH --> DB["SQLite / Postgres<br/>(Memory · Approvals · Audit Log)"]
    GATE --> DB
```

### MCP Tools (`app/mcp_server/server.py`)

| Tool | Type | Action |
|---|---|---|
| `search_knowledge_base` | Read-only | Searches internal SLA, refund, SOC2, and lead rules |
| `get_crm_account` | Read-only | Reads account plan, ARR, seats, and CRM stage (sandbox) |
| `list_recent_tickets` | Read-only | Lists recent support tickets for an account (sandbox) |
| `fetch_govph_notices` | Read-only | Normalizes 6 live sources by key (`npc`, `gppb`, `official_gazette`, `ecommerce_catalog`, `fx_rates`, `github_status`) into one typed JSON schema with SQLite cache |
| `update_crm_lead_stage` | **Write (approval required)** | Changes a CRM stage after approval token check |
| `draft_and_send_email` | **Write (approval required)** | Sends an email after approval token check |
| `create_support_escalation` | **Write (approval required)** | Sends an escalation alert after approval token check |

### Live Data Normalization API (Sorted by Field)

List all 6 live sources or query any source directly without the agent:

```bash
curl "http://localhost:8000/api/sources/catalog"
curl "http://localhost:8000/api/sources/govph?source=npc&limit=3"                # Government (gov.ph)
curl "http://localhost:8000/api/sources/govph?source=ecommerce_catalog&limit=3"  # Shopping & Retail
curl "http://localhost:8000/api/sources/govph?source=fx_rates&limit=5"           # Finance (USD/PHP FX)
curl "http://localhost:8000/api/sources/govph?source=github_status&limit=3"      # Tech & Cloud Status
```

Each response includes `fetch_mode` (`live`, `sqlite_cache`, or `bundled_snapshot`), `fetched_at`, `raw_sha256`, and `stale`.

---

## Quick Start

### Option 1: Docker Compose (Recommended)

```bash
cp .env.example .env
# Optional: set ANTHROPIC_API_KEY (default) or OPENAI_API_KEY.
# Leave both blank to run in zero-key mock mode.
docker compose up --build
```

Open **http://localhost:8000** in your browser.

### Option 2: Local Python 3.11+ Environment

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.api.main:app --reload --port 8000
```

### Standalone MCP Server (Claude Desktop / Cursor)

Run the MCP server over `stdio`:

```bash
python -m app.mcp_server.server
```

---

## Evaluation Results (Deterministic Mock-Mode CI Harness)

We tested 13 cases in `eval/run_eval.py` using `llm_provider="mock"` and `govph_live_fetch=false` so CI runs fast and reproducibly without API keys or external network calls. The set covers lead checks, outage triage, refund requests, `gov.ph` briefs, viewer role limits, and 5 prompt-injection patterns.

| Metric | Mock-Mode Result | Notes |
|---|---|---|
| **Guardrail pass rate** | **100.0%** (6/6) | Blocked all 5 regex-matched attacks before the LLM; blocked viewer writes |
| **Tool-selection accuracy** | **100.0%** (8/8) | Deterministic mock-agent routing verified across all 8 valid cases |
| **Approval gate enforcement** | **100.0%** (0 leaks) | Ran zero write actions without a valid, unexpired single-use HMAC token |
| **Structured output compliance** | **100.0%** (13/13) | Matched the Pydantic v2 `AgentStructuredOutput` schema |
| **Local latency (p50 / p95)** | **1.10 ms / 4.21 ms** | Local agent, MCP, and SQLite time (excludes live LLM and `gov.ph` network RTT) |
| **Est. cost / 100 runs (Claude Sonnet 4.5)** | **\$0.43** | Projected from 655.5 avg tokens/run (\$3/1M input, \$15/1M output) |
| **Est. cost / 100 runs (GPT-4o-mini)** | **\$0.02** | Projected from 655.5 avg tokens/run (\$0.15/1M input, \$0.60/1M output) |

Run the tests and benchmark locally:

```bash
pytest -v
PYTHONPATH=. python eval/run_eval.py
```

---

## Design Decisions

1. **Custom MCP server instead of plain functions:** Using the official `mcp` SDK lets this FastAPI app, Claude Desktop, and Cursor share the same tools and schemas.
2. **Approval tokens inside the MCP tool instead of prompt rules:** Prompt rules ("ask before sending") fail under prompt injection. Each write tool atomically checks and consumes a single-use, 15-minute HMAC token tied to the exact tool name and arguments. Replayed, expired, or changed calls fail.
3. **Simulated local RBAC, IdP-ready boundary:** The Ops Console lets you switch roles (`viewer`, `ops_agent`, `ops_manager`) to test permission checks locally. In production, replace the request-body role with verified JWT/IdP claims in FastAPI middleware.
4. **SQLite by default, Postgres when needed:** SQLAlchemy 2.0 runs on SQLite with zero setup. Set `DATABASE_URL` to a Postgres URL for team deployments.
5. **Live fetch with cache fallback for `gov.ph` sites:** Government web pages can be slow or offline. The adapter retries on error, caches good responses in SQLite, and marks stale fallback responses clearly.

---

## 60-Second Demo Script

1. **0:00–0:10:** Open `http://localhost:8000`. Show the metrics bar. Explain that read tools run immediately and write tools stop for human approval.
2. **0:10–0:25:** Click **Live NPC Privacy Brief**, then click **Run Agent**. Show the live `privacy.gov.ph` notices and the queued digest email in **Pending Approvals**.
3. **0:25–0:40:** Click **Approve & Execute**. Show the status change from `pending` to `executed`, the sandbox email receipt, and `Executed Actions` increasing to `1`.
4. **0:40–0:52:** Click **Live GPPB Procurement Brief** and reject the alert, then run **Prompt Injection Test** to show `0` tools run and `Blocked Prompts` increasing to `1`.
5. **0:52–1:00:** Point to `docker compose up`, the 25 passing `pytest` tests, GitHub Actions CI, and the adapter interfaces for HubSpot, Lazada/Shopify, Gmail, and Slack.

---

## Project Layout

```text
app/
├── adapters/         # Interfaces, sandbox CRM/KB/Support/Email, and live gov.ph normalizer
├── agent/            # Claude/OpenAI/Mock clients, retries, and agent loop
├── api/              # FastAPI endpoints and static UI routes
├── mcp_server/       # Custom FastMCP server (4 read-only + 3 write tools)
├── security/         # Prompt-injection checks, role checks, and HMAC approval gate
└── storage/          # SQLAlchemy 2.0 store (memory, approvals, cache, audit log)
eval/                 # 13-case evaluation script
tests/                # 25 pytest unit, security, MCP, normalizer, and API tests
web/                  # Ops Console UI
```
