# MCP Ops Agent

[![CI](https://github.com/srosalia/mcp-ops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/srosalia/mcp-ops-agent/actions/workflows/ci.yml)

This app is a custom MCP server and human-in-the-loop (HITL) operations agent. It uses Python 3.12, FastAPI, Pydantic v2, and the official Python `mcp` SDK.

The agent runs read tools directly and queues proposed sandbox writes for review. The demo simulates reviewer roles, so one person can propose and approve the same change. Each write tool checks a single-use approval token before execution.

![MCP Ops Agent Demo](docs/mcp-ops-agent-demo.gif)

*Full video: [docs/mcp-ops-agent-demo.mp4](docs/mcp-ops-agent-demo.mp4)*

---

## Why This App Exists

Sales and support teams spend hours each day checking leads and tickets across separate tools. Basic AI chatbots fail in real operations for three reasons:

1. **Unsafe writes:** A model error or prompt injection can change a CRM stage, send a wrong price, or promise a refund.
2. **No audit trail:** Managers cannot see which tools ran, why the agent proposed an action, or how much a run cost.
3. **Hard-coded tools:** Tool code lives inside one prompt script. Other clients cannot reuse it.

### What This App Does

- **Reads context on its own:** The agent reads live external feeds, policy articles, and sandbox CRM/ticket records. It returns a typed JSON summary.
- **Gate sandbox writes.** The API checks the reviewer role supplied in the request. It accepts decisions from `ops_manager` or `admin`. On approval, the backend issues a token for the queued call to `update_crm_lead_stage`, `draft_and_send_email` or `create_support_escalation`.
- **Cleans 6 live feeds into one JSON schema:** Sources are grouped by field: **Government** (`privacy.gov.ph`, `gppb.gov.ph`, `officialgazette.gov.ph`), **Shopping** (`dummyjson.com`), **Finance** (`open.er-api.com`), and **Tech Status** (`githubstatus.com`). Good results are cached in SQLite as a fallback when a site is down.
- **Lets you pick the proposed action:** Choose **Draft Email**, **Update CRM Stage**, **Create Team Alert**, or **Read Only** for each source.
- **Shows raw vs. clean data and a guided tour:** Click **Before → After** to compare raw input with clean JSON. Switch roles (`viewer`, `ops_agent`, `ops_manager`) to test permissions. Click **Start Guided Tour** for a step-by-step walkthrough.
- **Separates live and sandbox data:** External feeds run live. CRM, ticket, and email writes use seeded sandbox adapters behind Python interfaces. You can swap in HubSpot, Lazada/Shopify, Gmail, or Slack later.

---

## System Architecture

```mermaid
flowchart LR
    UI["Ops Console UI<br/>(Field Tabs · Tool Trace · Approval Queue)"] --> API["FastAPI Backend<br/>(/api/chat · /api/approvals · /api/audit)"]
    API --> GUARD["Pre-LLM Guardrails<br/>(Prompt Injection + Roles)"]
    GUARD --> ORCH["Agent Loop<br/>(Claude / OpenAI / Mock + Retries)"]
    ORCH -->|"Read-only tools"| MCP["Custom MCP Server<br/>(Official Python mcp SDK)"]
    ORCH -->|"Write tools paused"| GATE["HITL Approval Gate<br/>(Single-Use HMAC Tokens)"]
    GATE -->|"Approved call + token"| MCP
    MCP --> ADAPTERS["Adapters<br/>(Live: gov.ph · Shopping · FX · Tech Status<br/>Sandbox: CRM · Email · Support)"]
    ORCH --> DB["SQLite / Postgres<br/>(Memory · Approvals · Audit Log)"]
    GATE --> DB
```

### MCP Tools (`app/mcp_server/server.py`)

| Tool | Type | Action |
|---|---|---|
| `search_knowledge_base` | Read-only | Searches internal SLA, refund, SOC2, and lead rules |
| `get_crm_account` | Read-only | Reads account plan, ARR, seats, and CRM stage (sandbox) |
| `list_recent_tickets` | Read-only | Lists recent support tickets for an account (sandbox) |
| `fetch_govph_notices` | Read-only | Cleans 6 live sources by key (`npc`, `gppb`, `official_gazette`, `ecommerce_catalog`, `fx_rates`, `github_status`) into one typed JSON schema with SQLite cache |
| `update_crm_lead_stage` | **Write (approval required)** | Changes a CRM stage after approval token check |
| `draft_and_send_email` | **Write (approval required)** | Sends an email after approval token check |
| `create_support_escalation` | **Write (approval required)** | Sends an escalation alert after approval token check |

### Live Data Normalization API (Sorted by Field)

List all 6 live sources or query one source without the agent:

```bash
curl "http://localhost:8000/api/sources/catalog"
curl "http://localhost:8000/api/sources/govph?source=npc&limit=3"                # Government (gov.ph)
curl "http://localhost:8000/api/sources/govph?source=ecommerce_catalog&limit=3"  # Shopping & Retail
curl "http://localhost:8000/api/sources/govph?source=fx_rates&limit=5"           # Finance (USD/PHP FX)
curl "http://localhost:8000/api/sources/govph?source=github_status&limit=3"      # Tech Status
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

We tested 13 cases in `eval/run_eval.py` with `llm_provider="mock"` and `govph_live_fetch=false`. This keeps CI fast and repeatable without API keys or live network calls. The suite tests lead checks, outage triage, refund requests, `gov.ph` briefs, viewer limits, and 5 prompt-injection patterns.

| Metric | Mock-Mode Result | Notes |
|---|---|---|
| **Guardrail scenarios** | **6/6 passed** | Five injection cases stopped before model invocation. The viewer case reported an RBAC denial with no proposed actions. |
| **Required-tool coverage** | **8/8 cases** | All expected tool names appeared in each case’s trace. Extra calls, duplicates and execution status do not affect this score. |
| **Exact tool behavior** | **6/8 cases** | The [harness](eval/run_eval.py) compares names, counts and statuses, including the viewer’s denied CRM update. Reads should execute and allowed write proposals should queue. |
| **Unapproved mutations** | **0 observed** | No write executed. The harness also checks CRM state, sent emails and escalations. [Approval tests](tests/test_approval_gate.py) cover forged, replayed and expired tokens separately. |
| **Structured output** | **8/8 first pass** | Of eight expected completions, 0 needed JSON recovery, 0 used a typed fallback and 0 ended without a completion or with an error. The five pre-model blocks are excluded. |

Two scenarios had extra calls. `lead-midmarket-02` fetched notices and queued an email. `billing-credit-04` queued an escalation. The [regression tests](tests/test_eval.py) flag new extras while keeping both mismatches visible.

Report v2 replaces the previous tool accuracy, approval percentage and fixed compliance fields with counts and per-case traces. First pass means the original final response validated before [fence removal, JSON extraction or application enrichment](app/agent/orchestrator.py). Provider history and fallback are separate from parser outcomes. Retry counts cover returned completions and exclude failed provider attempts before fallback. The report also includes local latency and projected costs based on mock token counts.

These mock results do not measure live-model performance. The [eight tool cases and six guardrail cases](eval/run_eval.py) overlap because the viewer case contributes to both.

Run the tests and benchmark locally:

```bash
pytest -v
PYTHONPATH=. python eval/run_eval.py
```

---

## Design Decisions

1. **Custom MCP server instead of plain functions:** The official `mcp` SDK lets this FastAPI app, Claude Desktop, and Cursor share the same tools and schemas.
2. **Approval tokens inside the MCP tool instead of prompt rules:** Prompt rules ("ask before sending") fail under prompt injection. Each write tool checks and consumes a single-use, 15-minute HMAC token tied to the tool name and arguments. Replayed, expired, or changed calls fail.
3. **Simulated local roles.** The console lets you switch between `viewer`, `ops_agent` and `ops_manager`. The API trusts the reviewer ID and role in the request. The reviewer role defaults to `ops_manager`. Independent approval would require verifying identity and role and checking that the reviewer differs from the requester.
4. **SQLite by default, Postgres when needed:** SQLAlchemy 2.0 runs on SQLite with zero setup. Set `DATABASE_URL` to a Postgres URL for team deployments.
5. **Live fetch with cache fallback:** Public websites can be slow or offline. The adapter retries on error, caches good responses in SQLite, and marks stale fallbacks clearly.

---

## Try It in 60 Seconds

1. **0:00–0:10:** Open `http://localhost:8000`. Leave **Role** set to `ops_agent`. Read tools run immediately. Proposed writes wait in **Pending Approvals**.
2. **0:10–0:25:** Pick the **Government** field tab and select **Draft Email (HITL)** under **Proposed Action**. Click **Run** on a source card.
3. **0:25–0:40:** Click **Before → After** to compare raw data with clean JSON, then close the comparison. In **Pending Approvals**, click **Switch to ops_manager**, then **Approve & Execute**. Confirm the status changes from `pending` to `executed`.
4. **0:40–0:52:** Run a second source and click **Reject**. Next, open **Security & Sandbox** and run **Prompt Injection Guardrail**. Confirm `0` tools run and `Blocked Prompts` increases.
5. **0:52–1:00:** Click **Start Guided Tour** (`← Back` / `Next →`) for the full walkthrough. Point to `docker compose up`, the 25 passing `pytest` tests, and green CI.

---

## Project Layout

```text
app/
├── adapters/         # Interfaces, sandbox CRM/KB/Support/Email, and live feed normalizer
├── agent/            # Claude/OpenAI/Mock clients, retries, and agent loop
├── api/              # FastAPI endpoints and static UI routes
├── mcp_server/       # Custom FastMCP server (4 read-only + 3 write tools)
├── security/         # Prompt-injection checks, role checks, and HMAC approval gate
└── storage/          # SQLAlchemy 2.0 store (memory, approvals, cache, audit log)
eval/                 # 13-case evaluation script
tests/                # 25 pytest unit, security, MCP, normalizer, and API tests
web/                  # Ops Console UI
```

## License

MIT License. See [LICENSE](LICENSE).
