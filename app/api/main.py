from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.govph_normalizer import GovPhNormalizerAdapter
from app.adapters.mock_adapters import AdapterBundle
from app.agent.orchestrator import OpsAgentOrchestrator
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.mcp_server.server import MCPToolBridge, build_mcp_server
from app.models import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalRecordView,
    AuditLogView,
    ChatRequest,
    ChatResponse,
    PublicSourceResponse,
)
from app.security.approval_gate import ApprovalGate
from app.storage.database import OpsDatabase


class AppContainer:
    """Dependency container allowing clean overrides in pytest and production."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        configure_logging(self.settings.log_level)
        self.db = OpsDatabase(self.settings.database_url, self.settings.approval_secret)
        self.adapters = AdapterBundle()
        self.govph_adapter = GovPhNormalizerAdapter(
            db=self.db,
            live_fetch=self.settings.govph_live_fetch,
            timeout_seconds=self.settings.govph_timeout_seconds,
            cache_ttl_seconds=self.settings.govph_cache_ttl_seconds,
        )
        self.approval_gate = ApprovalGate(self.db)
        self.mcp_server = build_mcp_server(
            self.adapters,
            self.approval_gate,
            govph_adapter=self.govph_adapter,
        )
        self.mcp_bridge = MCPToolBridge(self.mcp_server)
        self.orchestrator = OpsAgentOrchestrator(
            settings=self.settings,
            db=self.db,
            mcp_bridge=self.mcp_bridge,
            approval_gate=self.approval_gate,
        )


def create_app(container: AppContainer | None = None) -> FastAPI:
    state = container or AppContainer()
    app = FastAPI(
        title="MCP B2B Ops Agent",
        version="0.1.0",
        description="Custom MCP Server + Human-in-the-Loop B2B Lead Qualification & Support Ops Agent",
    )
    app.state.container = state

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "provider": state.settings.effective_provider(),
            "database": "sqlite" if state.settings.database_url.startswith("sqlite") else "postgres",
        }

    @app.get("/api/tools")
    async def list_tools() -> dict[str, Any]:
        tools = await state.mcp_bridge.list_tools_schema()
        return {"count": len(tools), "tools": tools}

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        return await state.orchestrator.handle_chat(request)

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        messages = state.db.get_session_messages(session_id, limit=50)
        return {"session_id": session_id, "messages": messages}

    @app.get("/api/approvals", response_model=list[ApprovalRecordView])
    async def list_approvals(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[ApprovalRecordView]:
        return state.db.list_approvals(status=status, limit=limit)

    @app.post("/api/approvals/{approval_id}/decide", response_model=ApprovalDecisionResponse)
    async def decide_approval(
        approval_id: str,
        body: ApprovalDecisionRequest,
    ) -> ApprovalDecisionResponse:
        try:
            return await state.orchestrator.decide_approval(approval_id, body)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/audit", response_model=list[AuditLogView])
    async def list_audit(
        limit: int = Query(default=50, ge=1, le=200),
        run_id: str | None = Query(default=None),
    ) -> list[AuditLogView]:
        return state.db.list_audit_logs(limit=limit, run_id=run_id)

    @app.get("/api/metrics")
    async def get_metrics() -> dict[str, Any]:
        return state.db.summary_metrics()

    @app.get("/api/sources/catalog")
    async def get_sources_catalog() -> dict[str, Any]:
        from app.adapters.govph_normalizer import list_source_catalog

        sources = list_source_catalog()
        return {"count": len(sources), "sources": sources}

    @app.get("/api/sources/govph", response_model=PublicSourceResponse)
    async def normalize_govph_source(
        source: str = Query(default="npc", description="One of: npc, gppb, official_gazette"),
        query: str = Query(default="", max_length=200),
        limit: int = Query(default=5, ge=1, le=15),
        force_refresh: bool = Query(default=False),
    ) -> PublicSourceResponse:
        try:
            return await state.govph_adapter.fetch_notices(
                source_key=source,
                query=query,
                limit=limit,
                force_refresh=force_refresh,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sources/govph/raw")
    async def get_govph_raw_sample(
        source: str = Query(default="npc", description="Registered live source key"),
    ) -> dict[str, Any]:
        import re
        from app.adapters.govph_normalizer import GOVPH_SOURCES

        key = source.strip().lower()
        if key not in GOVPH_SOURCES:
            raise HTTPException(status_code=400, detail=f"Unsupported source '{source}'")
        meta = GOVPH_SOURCES[key]
        url = meta["url"]
        fmt = meta["format"]
        snippet = f"Upstream URL: {url}\nFormat: {fmt}"
        if state.govph_adapter.live_fetch:
            try:
                raw_text = await state.govph_adapter._fetch_with_retries(url)
                if fmt == "rss_xml":
                    match = re.search(r"<item>[\s\S]*?</item>", raw_text)
                    snippet = (
                        match.group(0).strip()[:680] + "\n  ...\n</item>"
                        if match
                        else raw_text[:680]
                    )
                else:
                    snippet = raw_text.strip()[:720] + ("\n..." if len(raw_text) > 720 else "")
            except Exception:
                pass
        return {
            "source_key": key,
            "agency_name": meta["agency_name"],
            "field_label": meta["field_label"],
            "format": fmt,
            "source_url": url,
            "raw_snippet": snippet,
        }

    web_dir = Path(__file__).resolve().parents[2] / "web"
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            return FileResponse(str(web_dir / "index.html"))

    return app


app = create_app()
