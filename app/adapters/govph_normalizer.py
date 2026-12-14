from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

import httpx

from app.logging_config import log_event
from app.models import NormalizedPublicNotice, PublicSourceResponse
from app.storage.database import OpsDatabase

logger = logging.getLogger(__name__)

GOVPH_SOURCES: dict[str, dict[str, str]] = {
    "npc": {
        "field": "government",
        "field_label": "Government (gov.ph)",
        "agency_name": "National Privacy Commission (privacy.gov.ph)",
        "url": "https://privacy.gov.ph/feed/",
        "format": "rss_xml",
        "description": "Data privacy advisories, breach updates, and show-cause orders.",
        "sample_prompt": "Fetch the latest NPC data privacy notices from privacy.gov.ph and draft an internal compliance digest email for compliance-team@example.com.",
    },
    "gppb": {
        "field": "government",
        "field_label": "Government (gov.ph)",
        "agency_name": "Government Procurement Policy Board (gppb.gov.ph)",
        "url": "https://www.gppb.gov.ph/feed/",
        "format": "rss_xml",
        "description": "Public bidding updates, procurement policy news, and resolutions.",
        "sample_prompt": "Fetch the latest public procurement notices from gppb.gov.ph and create a compliance review alert.",
    },
    "official_gazette": {
        "field": "government",
        "field_label": "Government (gov.ph)",
        "agency_name": "Official Gazette PH (officialgazette.gov.ph)",
        "url": "https://www.officialgazette.gov.ph/feed/",
        "format": "rss_xml",
        "description": "Executive orders, proclamations, and republic acts.",
        "sample_prompt": "Fetch the latest Official Gazette notices from officialgazette.gov.ph and draft a policy summary email for legal-team@example.com.",
    },
    "ecommerce_catalog": {
        "field": "shopping",
        "field_label": "Shopping & Retail",
        "agency_name": "Public Retail Storefront Catalog (dummyjson.com)",
        "url": "https://dummyjson.com/products?limit=5",
        "format": "ecommerce_json",
        "description": "Live product SKUs, pricing, discount %, ratings, and stock levels.",
        "sample_prompt": "Fetch live shopping catalog prices and stock from ecommerce_catalog and draft a retail merchandising digest email for ops-team@example.com.",
    },
    "fx_rates": {
        "field": "finance",
        "field_label": "Finance & FX",
        "agency_name": "Live USD Exchange Rates (open.er-api.com)",
        "url": "https://open.er-api.com/v6/latest/USD",
        "format": "fx_json",
        "description": "Live USD conversion rates to PHP, EUR, GBP, JPY, and SGD.",
        "sample_prompt": "Fetch today's live USD to PHP and global exchange rates from fx_rates and draft a finance treasury email for finance@example.com.",
    },
    "github_status": {
        "field": "tech",
        "field_label": "Tech & Cloud Status",
        "agency_name": "GitHub Platform Incidents (githubstatus.com)",
        "url": "https://www.githubstatus.com/api/v2/incidents.json",
        "format": "github_status_json",
        "description": "Live cloud platform incidents, impact severity, and resolution times.",
        "sample_prompt": "Fetch recent GitHub platform incidents from github_status and create an engineering status alert.",
    },
}

# Verified real Dec 2026 public snapshot used ONLY when upstream gov.ph is unreachable
# or live fetch is disabled (e.g., offline demos / deterministic CI).
BUNDLED_SNAPSHOTS: dict[str, dict[str, Any]] = {
    "npc": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-npc-20261214",
        "items": [
            {
                "id": "npc-20261210-breach-update",
                "source_agency": "National Privacy Commission (privacy.gov.ph)",
                "title": "NPC PROVIDES UPDATE ON THE ASSESSMENT OF REPORTED PERSONAL DATA BREACHES INVOLVING GOVERNMENT AGENCIES",
                "url": "https://privacy.gov.ph/npc-provides-update-on-the-assessment-of-reported-personal-data-breaches-involving-government-agencies/",
                "published_at": "Thu, 10 Dec 2026 08:05:25 +0000",
                "categories": ["Press Releases"],
                "summary": "NPC released an update on its assessment of reported personal data breaches involving government agencies and mandatory breach notification compliance.",
            },
            {
                "id": "npc-20261203-show-cause",
                "source_agency": "National Privacy Commission (privacy.gov.ph)",
                "title": "NPC ISSUES SHOW CAUSE ORDERS TO GOVERNMENT AGENCIES OVER REPORTED PERSONAL DATA BREACHES",
                "url": "https://privacy.gov.ph/npc-issues-show-cause-orders-to-government-agencies-over-reported-personal-data-breaches/",
                "published_at": "Thu, 03 Dec 2026 01:19:32 +0000",
                "categories": ["Press Releases"],
                "summary": "Show cause orders issued requiring organizations to explain data security controls and breach response timelines under the Data Privacy Act.",
            },
            {
                "id": "npc-20261201-berlin-group",
                "source_agency": "National Privacy Commission (privacy.gov.ph)",
                "title": "NPC Hosts 78th Berlin Group Meeting, Highlights International Cooperation on Data Protection",
                "url": "https://privacy.gov.ph/npc-hosts-78th-berlin-group-meeting-highlights-international-cooperation-on-data-protection/",
                "published_at": "Tue, 01 Dec 2026 06:42:18 +0000",
                "categories": ["Press Releases"],
                "summary": "International data protection regulators convened to align cross-border privacy and AI governance standards.",
            },
        ],
    },
    "gppb": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-gppb-20261214",
        "items": [
            {
                "id": "gppb-20261203-canada-procurement",
                "source_agency": "Government Procurement Policy Board (gppb.gov.ph)",
                "title": "Philippines, Canada Conclude Government Procurement Chapter Negotiations",
                "url": "https://www.gppb.gov.ph/philippines-canada-conclude-government-procurement-chapter-negotiations/",
                "published_at": "Thu, 03 Dec 2026 01:55:07 +0000",
                "categories": ["GPPB-TSO in Action"],
                "summary": "Concluded bilateral procurement chapter negotiations impacting cross-border public bidding standards.",
            },
            {
                "id": "gppb-20261127-bacon-pcc",
                "source_agency": "Government Procurement Policy Board (gppb.gov.ph)",
                "title": "GPPB and PCC Hold BACON Program on Competition in Public Procurement",
                "url": "https://www.gppb.gov.ph/gppb-and-pcc-hold-bacon-program-on-competition-in-public-procurement/",
                "published_at": "Fri, 27 Nov 2026 03:04:22 +0000",
                "categories": ["GPPB-TSO in Action"],
                "summary": "Joint program with the Philippine Competition Commission strengthening competitive bidding and compliance.",
            },
        ],
    },
    "official_gazette": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-og-20261214",
        "items": [
            {
                "id": "og-202612-public-issuance",
                "source_agency": "Official Gazette PH (officialgazette.gov.ph)",
                "title": "Official Gazette Public Issuances & Executive Orders Feed",
                "url": "https://www.officialgazette.gov.ph/",
                "published_at": "Thu, 10 Dec 2026 00:00:00 +0000",
                "categories": ["Issuances"],
                "summary": "Normalized public issuances feed from officialgazette.gov.ph.",
            }
        ],
    },
    "ecommerce_catalog": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-shop-20261214",
        "items": [
            {
                "id": "shop-sku-1",
                "source_agency": "Public Retail Storefront Catalog (dummyjson.com)",
                "title": "Essence Mascara Lash Princess — $9.99 (10.5% off)",
                "url": "https://dummyjson.com/products/1",
                "published_at": "2026-12-14T00:00:00Z",
                "categories": ["beauty", "in_stock"],
                "summary": "SKU #1 | Price: $9.99 | Rating: 4.94/5 | Stock: 5 units remaining.",
            }
        ],
    },
    "fx_rates": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-fx-20261214",
        "items": [
            {
                "id": "fx-usd-php",
                "source_agency": "Live USD Exchange Rates (open.er-api.com)",
                "title": "USD / PHP: 58.40",
                "url": "https://open.er-api.com/v6/latest/USD",
                "published_at": "2026-12-14T00:00:00Z",
                "categories": ["FX", "PHP"],
                "summary": "1 USD = 58.40 PHP (snapshot fallback when upstream FX feed is unreachable).",
            }
        ],
    },
    "github_status": {
        "fetched_at": "2026-12-14T00:15:00+00:00",
        "raw_sha256": "snapshot-gh-20261214",
        "items": [
            {
                "id": "gh-inc-1",
                "source_agency": "GitHub Platform Incidents (githubstatus.com)",
                "title": "GitHub Actions degraded performance (resolved)",
                "url": "https://www.githubstatus.com/",
                "published_at": "2026-12-13T12:00:00Z",
                "categories": ["minor", "resolved"],
                "summary": "Impact: minor | Status: resolved | Normalized from githubstatus.com incidents API.",
            }
        ],
    },
}


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = " ".join(self._parts)
        return re.sub(r"\s+", " ", html.unescape(raw)).strip()


def strip_html(raw: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(raw or "")
    return parser.get_text()


def parse_rss_to_notices(xml_text: str, *, agency_name: str, source_key: str) -> list[NormalizedPublicNotice]:
    """Normalize raw RSS/XML + embedded HTML descriptions into typed Pydantic v2 records."""
    root = ET.fromstring(xml_text)
    notices: list[NormalizedPublicNotice] = []
    for item in root.findall(".//item"):
        title = strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip() or None
        desc_raw = item.findtext("description") or ""
        summary = strip_html(desc_raw)[:320]
        categories = [strip_html(c.text or "") for c in item.findall("category") if c.text]
        if not title or not link:
            continue
        item_hash = hashlib.sha256(f"{source_key}:{link}".encode("utf-8")).hexdigest()[:12]
        notices.append(
            NormalizedPublicNotice(
                id=f"{source_key}-{item_hash}",
                source_agency=agency_name,
                title=title,
                url=link,
                published_at=pub_date,
                categories=categories[:5],
                summary=summary,
            )
        )
    return notices


class GovPhNormalizerAdapter:
    """Turns non-API, flaky-uptime gov.ph feeds into resilient, cached, typed JSON."""

    def __init__(
        self,
        *,
        db: OpsDatabase,
        live_fetch: bool = True,
        timeout_seconds: float = 8.0,
        cache_ttl_seconds: int = 900,
        max_retries: int = 2,
    ) -> None:
        self.db = db
        self.live_fetch = live_fetch
        self.timeout_seconds = timeout_seconds
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_retries = max_retries

    async def fetch_notices(
        self,
        *,
        source_key: str = "npc",
        query: str = "",
        limit: int = 5,
        force_refresh: bool = False,
    ) -> PublicSourceResponse:
        key = source_key.strip().lower()
        if key not in GOVPH_SOURCES:
            raise ValueError(f"Unsupported gov.ph source '{source_key}'. Allowed: {sorted(GOVPH_SOURCES)}")

        meta = GOVPH_SOURCES[key]
        agency_name = meta["agency_name"]
        url = meta["url"]
        t0 = time.perf_counter()

        # 1. Check fresh SQLite cache first (unless force_refresh)
        cached = self.db.get_cached_public_source(key)
        if cached and not force_refresh:
            fetched_dt = cached["fetched_at"]
            if fetched_dt.tzinfo is None:
                fetched_dt = fetched_dt.replace(tzinfo=timezone.utc)
            age_s = (datetime.now(timezone.utc) - fetched_dt).total_seconds()
            if age_s <= self.cache_ttl_seconds:
                items = [NormalizedPublicNotice.model_validate(i) for i in cached["items"]]
                filtered = _filter_notices(items, query, limit)
                return PublicSourceResponse(
                    source_key=key,
                    agency_name=agency_name,
                    source_url=url,
                    fetch_mode="sqlite_cache",
                    stale=False,
                    fetched_at=fetched_dt.isoformat(),
                    raw_sha256=cached["raw_sha256"],
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    count=len(filtered),
                    items=filtered,
                )

        # 2. Attempt live fetch with timeout + exponential backoff
        upstream_error: str | None = None
        if self.live_fetch:
            try:
                raw_text = await self._fetch_with_retries(url)
                raw_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
                parsed = parse_source_payload(
                    raw_text,
                    source_format=meta["format"],
                    agency_name=agency_name,
                    source_key=key,
                    source_url=url,
                )
                if not parsed:
                    raise ValueError("Upstream source returned zero parseable items")
                fetched_at = self.db.upsert_cached_public_source(
                    source_key=key,
                    source_url=url,
                    raw_sha256=raw_sha,
                    items=[n.model_dump() for n in parsed],
                )
                filtered = _filter_notices(parsed, query, limit)
                return PublicSourceResponse(
                    source_key=key,
                    agency_name=agency_name,
                    source_url=url,
                    fetch_mode="live",
                    stale=False,
                    fetched_at=fetched_at.isoformat(),
                    raw_sha256=raw_sha,
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    count=len(filtered),
                    items=filtered,
                )
            except Exception as exc:
                upstream_error = f"{type(exc).__name__}: {exc}"
                log_event(
                    logger,
                    logging.WARNING,
                    "govph_live_fetch_failed_falling_back",
                    source_key=key,
                    url=url,
                    error=upstream_error,
                )

        # 3. Graceful fallback: stale SQLite cache if available
        if cached:
            fetched_dt = cached["fetched_at"]
            if fetched_dt.tzinfo is None:
                fetched_dt = fetched_dt.replace(tzinfo=timezone.utc)
            items = [NormalizedPublicNotice.model_validate(i) for i in cached["items"]]
            filtered = _filter_notices(items, query, limit)
            return PublicSourceResponse(
                source_key=key,
                agency_name=agency_name,
                source_url=url,
                fetch_mode="sqlite_cache",
                stale=True,
                fetched_at=fetched_dt.isoformat(),
                raw_sha256=cached["raw_sha256"],
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                upstream_error=upstream_error,
                count=len(filtered),
                items=filtered,
            )

        # 4. Final fallback: verified bundled Dec 2026 snapshot
        snap = BUNDLED_SNAPSHOTS[key]
        items = [NormalizedPublicNotice.model_validate(i) for i in snap["items"]]
        filtered = _filter_notices(items, query, limit)
        return PublicSourceResponse(
            source_key=key,
            agency_name=agency_name,
            source_url=url,
            fetch_mode="bundled_snapshot",
            stale=bool(upstream_error),
            fetched_at=snap["fetched_at"],
            raw_sha256=snap["raw_sha256"],
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            upstream_error=upstream_error,
            count=len(filtered),
            items=filtered,
        )

    async def _fetch_with_retries(self, url: str) -> str:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                async with httpx.AsyncClient(
                    timeout=self.timeout_seconds,
                    follow_redirects=True,
                    headers={"User-Agent": "mcp-ops-agent/0.1 (public-govph-normalizer)"},
                ) as client:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    return resp.text
            except Exception as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    await asyncio.sleep(0.3 * (2**attempt))
        assert last_exc is not None
        raise last_exc


def parse_source_payload(
    raw_text: str,
    *,
    source_format: str,
    agency_name: str,
    source_key: str,
    source_url: str,
) -> list[NormalizedPublicNotice]:
    """Normalize diverse external payloads (RSS/XML, e-commerce JSON, FX JSON, status JSON) into one typed schema."""
    import json

    if source_format == "rss_xml":
        return parse_rss_to_notices(raw_text, agency_name=agency_name, source_key=source_key)

    data = json.loads(raw_text)
    notices: list[NormalizedPublicNotice] = []

    if source_format == "ecommerce_json":
        for prod in data.get("products", [])[:10]:
            pid = prod.get("id", "")
            title = str(prod.get("title", "Product"))
            price = prod.get("price", 0)
            discount = prod.get("discountPercentage", 0)
            stock = prod.get("stock", 0)
            rating = prod.get("rating", 0)
            cat = str(prod.get("category", "retail"))
            stock_tag = "low_stock" if isinstance(stock, (int, float)) and stock < 10 else "in_stock"
            notices.append(
                NormalizedPublicNotice(
                    id=f"{source_key}-sku-{pid}",
                    source_agency=agency_name,
                    title=f"{title} — ${price} ({discount}% off)",
                    url=f"https://dummyjson.com/products/{pid}",
                    published_at=datetime.now(timezone.utc).isoformat(),
                    categories=[cat, stock_tag],
                    summary=(
                        f"SKU #{pid} | Price: ${price} | Discount: {discount}% | "
                        f"Rating: {rating}/5 | Stock: {stock} units. "
                        f"{str(prod.get('description', ''))[:160]}"
                    ),
                )
            )
        return notices

    if source_format == "fx_json":
        rates = data.get("rates", {})
        updated = str(data.get("time_last_update_utc", "")) or datetime.now(timezone.utc).isoformat()
        for currency in ("PHP", "EUR", "GBP", "JPY", "SGD"):
            if currency in rates:
                val = rates[currency]
                notices.append(
                    NormalizedPublicNotice(
                        id=f"{source_key}-usd-{currency.lower()}",
                        source_agency=agency_name,
                        title=f"USD / {currency}: {val}",
                        url=source_url,
                        published_at=updated,
                        categories=["FX", "USD", currency],
                        summary=f"Live exchange rate: 1 USD = {val} {currency} (updated {updated}).",
                    )
                )
        return notices

    if source_format == "github_status_json":
        for inc in data.get("incidents", [])[:8]:
            inc_id = str(inc.get("id", ""))
            name = str(inc.get("name", "Incident"))
            impact = str(inc.get("impact", "none"))
            status = str(inc.get("status", "unknown"))
            updated = str(inc.get("updated_at") or inc.get("created_at") or "")
            shortlink = str(inc.get("shortlink") or source_url)
            updates = inc.get("incident_updates") or []
            latest_body = strip_html(str(updates[0].get("body", "")))[:220] if updates else ""
            notices.append(
                NormalizedPublicNotice(
                    id=f"{source_key}-{inc_id[:10]}",
                    source_agency=agency_name,
                    title=f"{name} ({status})",
                    url=shortlink,
                    published_at=updated or None,
                    categories=[impact, status],
                    summary=f"Impact: {impact} | Status: {status}. {latest_body}".strip(),
                )
            )
        return notices

    raise ValueError(f"Unsupported source format: {source_format}")


def list_source_catalog() -> list[dict[str, str]]:
    """Return metadata for all registered live public data sources sorted by field."""
    return [
        {
            "source_key": key,
            "field": meta["field"],
            "field_label": meta["field_label"],
            "agency_name": meta["agency_name"],
            "url": meta["url"],
            "format": meta["format"],
            "description": meta["description"],
            "sample_prompt": meta["sample_prompt"],
        }
        for key, meta in GOVPH_SOURCES.items()
    ]


def _filter_notices(
    items: list[NormalizedPublicNotice],
    query: str,
    limit: int,
) -> list[NormalizedPublicNotice]:
    capped = max(1, min(limit, 15))
    q = query.strip().lower()
    if not q:
        return items[:capped]
    tokens = set(re.findall(r"[a-z0-9]+", q))
    scored: list[tuple[int, NormalizedPublicNotice]] = []
    for item in items:
        hay = f"{item.title} {item.summary} {' '.join(item.categories)}".lower()
        hay_tokens = set(re.findall(r"[a-z0-9]+", hay))
        overlap = len(tokens & hay_tokens)
        if overlap > 0:
            scored.append((overlap, item))
    if not scored:
        return items[:capped]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:capped]]
