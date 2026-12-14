from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.govph_normalizer import (
    GovPhNormalizerAdapter,
    parse_rss_to_notices,
    parse_source_payload,
)
from app.storage.database import OpsDatabase

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>National Privacy Commission</title>
    <item>
      <title>NPC Issues &amp; Updates Breach Advisory</title>
      <link>https://privacy.gov.ph/advisory-2026-01/</link>
      <pubDate>Thu, 10 Dec 2026 08:05:25 +0000</pubDate>
      <category>Press Releases</category>
      <description><![CDATA[<p>Mandatory <strong>72-hour</strong> breach notification guidance.</p>]]></description>
    </item>
  </channel>
</rss>
"""


def test_parse_rss_strips_html_and_normalizes_to_pydantic() -> None:
    items = parse_rss_to_notices(
        SAMPLE_RSS,
        agency_name="National Privacy Commission (privacy.gov.ph)",
        source_key="npc",
    )
    assert len(items) == 1
    assert items[0].title == "NPC Issues & Updates Breach Advisory"
    assert items[0].summary == "Mandatory 72-hour breach notification guidance."
    assert items[0].categories == ["Press Releases"]


@pytest.mark.asyncio
async def test_live_fetch_caches_in_sqlite_and_falls_back_gracefully_on_outage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = OpsDatabase(f"sqlite:///{tmp_path / 'govph.db'}", "secret")
    adapter = GovPhNormalizerAdapter(db=db, live_fetch=True, cache_ttl_seconds=600)

    async def fake_live_ok(url: str) -> str:
        return SAMPLE_RSS

    monkeypatch.setattr(adapter, "_fetch_with_retries", fake_live_ok)

    # 1. Live fetch succeeds and populates SQLite cache
    live_resp = await adapter.fetch_notices(source_key="npc", limit=3)
    assert live_resp.fetch_mode == "live"
    assert live_resp.stale is False
    assert live_resp.count == 1

    # 2. Subsequent call hits fresh SQLite cache without calling upstream
    async def should_not_call(url: str) -> str:
        raise AssertionError("Should have served from fresh SQLite cache")

    monkeypatch.setattr(adapter, "_fetch_with_retries", should_not_call)
    cached_resp = await adapter.fetch_notices(source_key="npc", limit=3)
    assert cached_resp.fetch_mode == "sqlite_cache"
    assert cached_resp.stale is False

    # 3. Forced refresh during upstream outage degrades gracefully to stale SQLite cache
    async def fake_outage(url: str) -> str:
        raise TimeoutError("gov.ph upstream timed out")

    monkeypatch.setattr(adapter, "_fetch_with_retries", fake_outage)
    fallback_resp = await adapter.fetch_notices(source_key="npc", limit=3, force_refresh=True)
    assert fallback_resp.fetch_mode == "sqlite_cache"
    assert fallback_resp.stale is True
    assert fallback_resp.upstream_error is not None
    assert "TimeoutError" in fallback_resp.upstream_error


def test_govph_rest_endpoint_and_agent_tool_flow(api_client: TestClient) -> None:
    # REST normalizer endpoint returns clean typed JSON
    resp = api_client.get("/api/sources/govph?source=npc&limit=2")
    assert resp.status_code == 200
    body = resp.json()
    assert body["source_key"] == "npc"
    assert body["count"] == 2
    assert body["items"][0]["url"].startswith("https://privacy.gov.ph/")

    # Invalid source returns 400
    bad = api_client.get("/api/sources/govph?source=unknown_agency")
    assert bad.status_code == 400

    # End-to-end agent chat calling fetch_govph_notices (100% real gov.ph data, no CRM needed)
    chat = api_client.post(
        "/api/chat",
        json={
            "session_id": "govph-e2e",
            "message": "Fetch the latest NPC data privacy notices from privacy.gov.ph and draft an internal compliance digest email for compliance-team@example.com.",
            "actor_role": "ops_agent",
        },
    )
    assert chat.status_code == 200
    data = chat.json()
    tool_names = {t["tool_name"] for t in data["tool_trace"]}
    assert "fetch_govph_notices" in tool_names
    assert "draft_and_send_email" in tool_names
    assert "get_crm_account" not in tool_names
    assert any("privacy.gov.ph" in c for c in data["output"]["citations"])


def test_multi_field_catalog_and_shopping_finance_parsers(api_client: TestClient) -> None:
    cat = api_client.get("/api/sources/catalog")
    assert cat.status_code == 200
    body = cat.json()
    assert body["count"] == 6
    fields = {s["field"] for s in body["sources"]}
    assert fields == {"government", "shopping", "finance", "tech"}

    # Shopping JSON normalization
    shop_items = parse_source_payload(
        '{"products":[{"id":7,"title":"Canvas Backpack","price":42.5,"discountPercentage":12,"stock":4,"rating":4.8,"category":"bags","description":"Water-resistant pack."}]}',
        source_format="ecommerce_json",
        agency_name="Public Retail Storefront Catalog",
        source_key="ecommerce_catalog",
        source_url="https://dummyjson.com/products",
    )
    assert len(shop_items) == 1
    assert "Canvas Backpack" in shop_items[0].title
    assert "low_stock" in shop_items[0].categories

    # Finance FX JSON normalization
    fx_items = parse_source_payload(
        '{"time_last_update_utc":"Mon, 14 Dec 2026 00:00:00 +0000","rates":{"PHP":58.42,"EUR":0.94}}',
        source_format="fx_json",
        agency_name="Live USD Exchange Rates",
        source_key="fx_rates",
        source_url="https://open.er-api.com/v6/latest/USD",
    )
    assert len(fx_items) == 2
    assert any("USD / PHP: 58.42" in i.title for i in fx_items)

    # End-to-end Shopping query through agent API
    shop_chat = api_client.post(
        "/api/chat",
        json={
            "session_id": "shop-e2e",
            "message": "Fetch live shopping catalog prices and stock from ecommerce_catalog and draft a retail merchandising digest email for ops-team@example.com.",
            "actor_role": "ops_agent",
        },
    )
    assert shop_chat.status_code == 200
    tools_called = {t["tool_name"] for t in shop_chat.json()["tool_trace"]}
    assert "fetch_govph_notices" in tools_called
    assert "draft_and_send_email" in tools_called

    # Proposed Action = Update CRM Stage on live GPPB source
    crm_chat = api_client.post(
        "/api/chat",
        json={
            "session_id": "gppb-crm-e2e",
            "message": "Fetch the latest live data from gppb (Government Procurement Policy Board) and update CRM stage with a summary note.",
            "actor_role": "ops_agent",
        },
    )
    assert crm_chat.status_code == 200
    crm_tools = {t["tool_name"] for t in crm_chat.json()["tool_trace"]}
    assert "fetch_govph_notices" in crm_tools
    assert "update_crm_lead_stage" in crm_tools

    # Proposed Action = Read Only queues zero write tools
    ro_chat = api_client.post(
        "/api/chat",
        json={
            "session_id": "fx-readonly-e2e",
            "message": "Fetch the latest live data from fx_rates. Read only, summary only, no write actions.",
            "actor_role": "ops_agent",
        },
    )
    assert ro_chat.status_code == 200
    assert ro_chat.json()["output"]["proposed_actions"] == []
