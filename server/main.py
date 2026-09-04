"""物资态势地图、仪表盘与持久化 AI 数据简报 API。"""
import asyncio
import contextvars
import gzip
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from hmac import compare_digest
from ipaddress import ip_address
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

try:
    from dashboard_data import ALL_COMMODITIES, CHART_DEPENDENCIES, CHART_IDS, CHART_METRICS, COMMODITY_LABELS, DASHBOARD_CALCULATION_VERSION, build_c18_snapshot_from_c06, build_commodity_catalog, build_dashboard_coverage, build_dashboard_payload, chart_current_year, chart_history_start_year, is_dashboard_overview_year, normalize_scope
except ImportError:  # pragma: no cover - supports ``python -m server.main``
    from server.dashboard_data import ALL_COMMODITIES, CHART_DEPENDENCIES, CHART_IDS, CHART_METRICS, COMMODITY_LABELS, DASHBOARD_CALCULATION_VERSION, build_c18_snapshot_from_c06, build_commodity_catalog, build_dashboard_coverage, build_dashboard_payload, chart_current_year, chart_history_start_year, is_dashboard_overview_year, normalize_scope

try:
    from server.material_store import (
        DashboardChartBundle,
        DashboardChartSummary,
        MaterialRecord,
        dashboard_bundle_revision,
        dashboard_summary_revision,
        ensure_dashboard_summary_schema,
        ensure_material_import_schema,
        get_session,
        load_dashboard_chart_summary,
        load_dashboard_chart_bundle,
        upsert_dashboard_chart_bundles,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import DashboardChartBundle, DashboardChartSummary, MaterialRecord, dashboard_bundle_revision, dashboard_summary_revision, ensure_dashboard_summary_schema, ensure_material_import_schema, get_session, load_dashboard_chart_summary, load_dashboard_chart_bundle, upsert_dashboard_chart_bundles

try:
    from server.dashboard_summary import DEFAULT_SUMMARY_SCHEMA_VERSION, compact_dashboard_payload, rebuild_dashboard_summaries
except ImportError:  # pragma: no cover - supports direct script execution
    from dashboard_summary import DEFAULT_SUMMARY_SCHEMA_VERSION, compact_dashboard_payload, rebuild_dashboard_summaries

try:
    from server.map_data import MAP_LAYER_CATALOG as REAL_MAP_LAYER_CATALOG, MapDataService, MapLayerUnavailable, ensure_map_indexes, ensure_map_schema
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import MAP_LAYER_CATALOG as REAL_MAP_LAYER_CATALOG, MapDataService, MapLayerUnavailable, ensure_map_indexes, ensure_map_schema

try:
    from server.mineral_data import MineralDataService, ensure_mineral_schema
except ImportError:  # pragma: no cover - supports direct script execution
    from mineral_data import MineralDataService, ensure_mineral_schema

try:
    from server.country_overview import CountryOverviewService
except ImportError:  # pragma: no cover - supports direct script execution
    from country_overview import CountryOverviewService

try:
    from server.industry_data import IndustryLocationDataService, ensure_industry_schema
except ImportError:  # pragma: no cover - supports direct script execution
    from industry_data import IndustryLocationDataService, ensure_industry_schema

try:
    from server.news_provider_store import CredentialStoreUnavailable, ProviderNotSupported, get_news_provider_store
    from server.news_service import get_news_service, news_provider_catalog, news_source_catalog, normalize_news_keywords, normalize_provider_ids, normalize_rss_feeds, normalize_source_domains, search_news
    from server.news_translation import TranslationInputTooLong, TranslationNotConfigured, TranslationRateLimited, TranslationUpstreamError, get_news_translation_service
    from server.news_runtime import get_news_runtime
    from server.news_word_cloud import build_news_word_cloud, empty_word_cloud
    from server.news_analysis import NewsAnalysisService, empty_analysis_response
    from server.event_intelligence import event_search_terms, explain_anomalies, infer_event_impacts, merge_anomaly_windows, robust_anomalies, SOURCE_CATALOG
    from server.event_store import get_event_store
except ImportError:  # pragma: no cover - supports direct script execution
    from news_provider_store import CredentialStoreUnavailable, ProviderNotSupported, get_news_provider_store
    from news_service import get_news_service, news_provider_catalog, news_source_catalog, normalize_news_keywords, normalize_provider_ids, normalize_rss_feeds, normalize_source_domains, search_news
    from news_translation import TranslationInputTooLong, TranslationNotConfigured, TranslationRateLimited, TranslationUpstreamError, get_news_translation_service
    from news_runtime import get_news_runtime
    from news_word_cloud import build_news_word_cloud, empty_word_cloud
    from news_analysis import NewsAnalysisService, empty_analysis_response
    from event_intelligence import event_search_terms, explain_anomalies, infer_event_impacts, merge_anomaly_windows, robust_anomalies, SOURCE_CATALOG
    from event_store import get_event_store

try:
    from server.runtime_snapshot import (
        SnapshotError,
        backups_root,
        bundle_request_key as snapshot_bundle_request_key,
        chart_request_key as snapshot_chart_request_key,
        catalog_request_key as snapshot_catalog_request_key,
        load_current_snapshot,
        map_catalog_request_key as snapshot_map_catalog_request_key,
        map_request_key as snapshot_map_request_key,
        read_publication_state,
        read_runtime_status,
        read_snapshot_response,
        records_request_key as snapshot_records_request_key,
        snapshot_age,
        state_root,
        trace_request_key as snapshot_trace_request_key,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from runtime_snapshot import (
        SnapshotError,
        backups_root,
        bundle_request_key as snapshot_bundle_request_key,
        chart_request_key as snapshot_chart_request_key,
        catalog_request_key as snapshot_catalog_request_key,
        load_current_snapshot,
        map_catalog_request_key as snapshot_map_catalog_request_key,
        map_request_key as snapshot_map_request_key,
        read_publication_state,
        read_runtime_status,
        read_snapshot_response,
        records_request_key as snapshot_records_request_key,
        snapshot_age,
        state_root,
        trace_request_key as snapshot_trace_request_key,
    )

from sqlmodel import select
from sqlalchemy import func, inspect as sqlalchemy_inspect, text
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

logger = logging.getLogger(__name__)

# Runtime state is kept separate from environment configuration.  Environment
# variables describe what was requested; these fields describe what actually
# started and what the last readiness probe observed.
_RUNTIME_STATE: dict[str, object] = {
    "scheduler": None,
    "startupErrors": [],
    "startedAt": None,
}

# The dashboard response cache is intentionally process-local.  It removes
# duplicate work for the common single-worker deployment without introducing a
# new infrastructure dependency; the canonical records remain in MySQL.
_DASHBOARD_RESPONSE_CACHE: OrderedDict[str, dict] = OrderedDict()
_DASHBOARD_BUNDLE_CACHE: OrderedDict[str, dict] = OrderedDict()
_DASHBOARD_REFRESH_TASKS: dict[str, asyncio.Task] = {}
_DASHBOARD_BUILD_TASKS: dict[str, asyncio.Task] = {}
_DASHBOARD_BUNDLE_BUILD_TASKS: dict[str, asyncio.Task] = {}
_DASHBOARD_SUMMARY_REBUILD_TASKS: dict[str, asyncio.Task] = {}
_DASHBOARD_SUMMARY_BACKOFF_UNTIL = 0.0
_DASHBOARD_SUMMARY_FAILURES = 0
_DASHBOARD_BUILD_SEMAPHORES: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}
_DASHBOARD_TRACE_CACHE: OrderedDict[str, dict] = OrderedDict()
_DASHBOARD_READINESS_CACHE: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_DASHBOARD_READINESS_CACHE_TTL = 60.0
_DASHBOARD_REQUEST_METRICS: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "dashboard_request_metrics",
    default=None,
)
_DASHBOARD_SUMMARY_REVISION: datetime | None = None
_DASHBOARD_BUNDLE_REVISION: datetime | None = None
_DASHBOARD_SUMMARY_REVISION_CHECKED_AT = 0.0
_DB_CIRCUIT_LOCK = threading.RLock()
_DB_FAILURE_TIMES: list[float] = []
_DB_CIRCUIT_OPEN_UNTIL = 0.0
_MAP_TILE_CACHE: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_MAP_TILE_CACHE_LIMIT = 256
_GEOJSON_CACHE: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_GEOJSON_CACHE_LIMIT = 64
_GEOJSON_RESOURCE_RE = re.compile(r"^areas_v3/bound/[0-9]{6}_full\.json$")
_GEOJSON_UPSTREAM_BASE = "https://geo.datav.aliyun.com"
# Bump the process-cache namespace whenever a chart's calculation contract
# changes.  C18's source-aware balance calculation is also carried in the
# payload so old in-process responses and disk snapshots can be rejected.
_DASHBOARD_PAYLOAD_SCHEMA_VERSION = DEFAULT_SUMMARY_SCHEMA_VERSION
_VERSIONED_SNAPSHOT_CHART_IDS = frozenset({"C18"})
MAP_DATA_SERVICE = MapDataService()
MINERAL_DATA_SERVICE = MineralDataService()
INDUSTRY_LOCATION_DATA_SERVICE = IndustryLocationDataService()
COUNTRY_OVERVIEW_SERVICE = CountryOverviewService(
    map_service=MAP_DATA_SERVICE,
    mineral_service=MINERAL_DATA_SERVICE,
    news_reader=lambda **kwargs: get_news_runtime().read(**kwargs),
)


def _resolve_dashboard_year(value) -> tuple[int | str, bool]:
    """Normalize a chart time filter while preserving the all-history scope."""
    raw = value if isinstance(value, (int, str)) else getattr(value, "default", None)
    if raw is None or str(raw).strip() == "":
        return chart_current_year(), False
    if is_dashboard_overview_year(raw):
        return "all", True
    try:
        selected = int(raw)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="year must be an integer or all") from exc
    if selected < 2000 or selected > 2100:
        raise HTTPException(status_code=422, detail="year must be between 2000 and 2100")
    return selected, False


def _dashboard_cache_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _dashboard_summary_enabled() -> bool:
    return os.getenv("DASHBOARD_SUMMARY_ENABLED", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }


def _dashboard_runtime_started() -> bool:
    """Return whether the FastAPI lifespan completed for this process.

    Direct function calls in the unit suite intentionally do not start the
    lifespan; they exercise the legacy raw-cache path without launching a
    background summary job or requiring a live MySQL summary table.
    """
    return bool(_RUNTIME_STATE.get("startedAt"))


def _runtime_snapshot_enabled() -> bool:
    return os.getenv("RUNTIME_SNAPSHOT_ENABLED", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }


def _runtime_startup_db_timeout() -> float:
    try:
        return max(0.5, min(15.0, float(os.getenv("RUNTIME_STARTUP_DB_TIMEOUT_SECONDS", "3"))))
    except (TypeError, ValueError):
        return 3.0


def _publication_in_progress() -> bool:
    """Force readers onto the previous snapshot during a data publication."""
    try:
        state = read_publication_state()
    except Exception:  # pragma: no cover - corrupt local state is degraded
        return True
    return bool(state and str(state.get("status") or "").lower() == "publishing")


def _database_circuit_open() -> bool:
    with _DB_CIRCUIT_LOCK:
        return time.monotonic() < _DB_CIRCUIT_OPEN_UNTIL


def _database_exception_details(exc: BaseException) -> dict[str, Any]:
    """Return safe driver details without logging a DSN or query parameters."""
    original = getattr(exc, "orig", None) or exc
    details: dict[str, Any] = {
        "errorType": type(exc).__name__,
        "driverErrorType": type(original).__name__,
    }
    code = getattr(original, "errno", None) or getattr(original, "code", None)
    if code is not None:
        details["driverCode"] = str(code)
    sqlstate = getattr(original, "sqlstate", None)
    if sqlstate is not None:
        details["sqlState"] = str(sqlstate)
    message = str(original).strip()
    if message:
        details["driverMessage"] = message[:500]
    return details


def _log_database_exception(message: str, exc: BaseException, **context: Any) -> None:
    """Log actionable database diagnostics while keeping credentials private."""
    details = {**context, **_database_exception_details(exc)}
    logger.warning("%s: %s", message, details)


def _record_database_success() -> None:
    global _DB_FAILURE_TIMES, _DB_CIRCUIT_OPEN_UNTIL
    with _DB_CIRCUIT_LOCK:
        _DB_FAILURE_TIMES = []
        _DB_CIRCUIT_OPEN_UNTIL = 0.0


def _record_database_failure() -> None:
    global _DB_FAILURE_TIMES, _DB_CIRCUIT_OPEN_UNTIL
    now = time.monotonic()
    with _DB_CIRCUIT_LOCK:
        _DB_FAILURE_TIMES = [item for item in _DB_FAILURE_TIMES if now - item <= 60.0]
        _DB_FAILURE_TIMES.append(now)
        if len(_DB_FAILURE_TIMES) >= 2:
            _DB_CIRCUIT_OPEN_UNTIL = now + 30.0


def _dashboard_summary_rebuild_backoff_seconds() -> float:
    try:
        return max(5.0, min(900.0, float(os.getenv("CHART_SUMMARY_REBUILD_BACKOFF_SECONDS", "60"))))
    except (TypeError, ValueError):
        return 60.0


def _dashboard_summary_rebuild_allowed() -> bool:
    return time.monotonic() >= _DASHBOARD_SUMMARY_BACKOFF_UNTIL


def _record_dashboard_summary_rebuild_success() -> None:
    global _DASHBOARD_SUMMARY_BACKOFF_UNTIL, _DASHBOARD_SUMMARY_FAILURES
    _DASHBOARD_SUMMARY_BACKOFF_UNTIL = 0.0
    _DASHBOARD_SUMMARY_FAILURES = 0


def _record_dashboard_summary_rebuild_failure() -> float:
    global _DASHBOARD_SUMMARY_BACKOFF_UNTIL, _DASHBOARD_SUMMARY_FAILURES
    _DASHBOARD_SUMMARY_FAILURES += 1
    base_delay = _dashboard_summary_rebuild_backoff_seconds()
    delay = min(900.0, base_delay * (2 ** min(_DASHBOARD_SUMMARY_FAILURES - 1, 4)))
    _DASHBOARD_SUMMARY_BACKOFF_UNTIL = time.monotonic() + delay
    return delay


def _normalize_snapshot_chart_request(
    *,
    commodity: str,
    year: Optional[str],
    period: str,
    ids: Optional[str],
    scope: Optional[str],
) -> dict[str, Any]:
    selected_year, overview = _resolve_dashboard_year(year)
    cache_year = "all" if overview else int(selected_year)
    period_value = period if isinstance(period, str) else getattr(period, "default", "month")
    period_value = period_value if period_value in {"month", "quarter", "year"} else "month"
    ids_value = ids if isinstance(ids, str) else getattr(ids, "default", None)
    chart_ids = [item.strip().upper() for item in ids_value.split(",") if item.strip()] if ids_value else list(CHART_IDS)
    chart_ids = [item for item in chart_ids if item in CHART_IDS] or list(CHART_IDS)
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    return {
        "commodity": str(commodity or "corn"),
        "year": cache_year,
        "period": period_value,
        "chart_ids": chart_ids,
        "scope": scope_value,
    }


def _normalize_snapshot_bundle_request(
    *,
    commodity: str,
    period: str,
    ids: Optional[str],
    scope: Optional[str],
) -> dict[str, Any]:
    period_value = period if isinstance(period, str) else getattr(period, "default", "month")
    period_value = period_value if period_value in {"month", "quarter", "year"} else "month"
    ids_value = ids if isinstance(ids, str) else getattr(ids, "default", None)
    chart_ids = [item.strip().upper() for item in ids_value.split(",") if item.strip()] if ids_value else list(CHART_IDS)
    chart_ids = [item for item in chart_ids if item in CHART_IDS] or list(CHART_IDS)
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    return {
        "commodity": str(commodity or "corn"),
        "period": period_value,
        "chart_ids": chart_ids,
        "scope": scope_value,
    }


def _snapshot_age_fields(snapshot: dict[str, Any]) -> dict[str, Any]:
    age = snapshot_age(snapshot)
    snapshot_version = snapshot.get("calculationVersion")
    return {
        "snapshotId": snapshot.get("snapshotId"),
        "snapshotGeneratedAt": snapshot.get("createdAt"),
        "snapshotAgeSeconds": age.get("ageSeconds"),
        "warningLevel": age.get("warningLevel"),
        "snapshotCalculationVersion": snapshot_version,
        "expectedCalculationVersion": DASHBOARD_CALCULATION_VERSION,
        "calculationVersionStatus": (
            "current" if snapshot_version == DASHBOARD_CALCULATION_VERSION
            else "stale" if snapshot_version else "missing"
        ),
    }


def _decorate_snapshot_payload(payload: dict[str, Any], snapshot: dict[str, Any], *, status: str = "disk-snapshot") -> dict[str, Any]:
    """Add explicit local-snapshot provenance without changing source facts."""
    details = _snapshot_age_fields(snapshot)
    result = dict(payload or {})
    result.update({"dataMode": "local-snapshot", **details})
    warning = {
        "code": "LOCAL_SNAPSHOT",
        "message": "当前使用最近一次验证成功的本机只读快照，未读取实时数据库",
        **details,
    }
    warnings = list(result.get("warnings") or [])
    if not any(isinstance(item, dict) and item.get("code") == warning["code"] for item in warnings):
        warnings.append(warning)
    result["warnings"] = warnings
    cache = dict(result.get("cache") or {})
    cache.update({"status": status, "dataMode": "local-snapshot", **details})
    result["cache"] = cache
    if isinstance(result.get("charts"), dict):
        query = dict(result.get("query") or {})
        available_scopes = [None, "US", "global", "China", "crop-region"]
        charts = {}
        for chart_id, chart_value in result["charts"].items():
            chart = dict(chart_value or {})
            meta = dict(chart.get("meta") or {})
            meta.setdefault("selectedScope", query.get("scope"))
            meta.setdefault("availableScopes", available_scopes)
            meta.setdefault("timeBasis", (result.get("dataWindow") or {}).get("frequency"))
            meta.setdefault("effectiveFrequency", meta.get("frequency"))
            meta.setdefault("comparability", meta.get("comparability", "same-scope-only"))
            meta.setdefault("modelVersion", meta.get("scoreVersion") or (meta.get("method") or {}).get("scoreVersion"))
            meta.setdefault("modelStatus", "not_declared")
            meta.setdefault("sampleCount", None)
            meta.setdefault("confidenceInterval", None)
            meta.setdefault("acceptedGaps", [])
            meta.update({"dataMode": "local-snapshot", **details})
            chart["meta"] = meta
            charts[chart_id] = chart
        result["charts"] = charts
        result.setdefault("availableScopes", available_scopes)
        result.setdefault("selectedScope", query.get("scope"))
        result.setdefault("effectiveFrequency", (result.get("dataWindow") or {}).get("frequency"))
    if "provider" in result:
        result["sourceProvider"] = result.get("provider") or "mysql"
        result["provider"] = "local-snapshot"
    return result


def _decorate_live_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Expose the same provenance fields for a live response."""
    result = dict(payload or {})
    result.setdefault("dataMode", "live")
    result.setdefault("snapshotId", None)
    result.setdefault("snapshotGeneratedAt", None)
    result.setdefault("snapshotAgeSeconds", None)
    result.setdefault("warningLevel", "normal")
    if isinstance(result.get("charts"), dict):
        query = dict(result.get("query") or {})
        available_scopes = [None, "US", "global", "China", "crop-region"]
        charts = {}
        for chart_id, chart_value in result["charts"].items():
            chart = dict(chart_value or {})
            meta = dict(chart.get("meta") or {})
            meta.setdefault("selectedScope", query.get("scope"))
            meta.setdefault("availableScopes", available_scopes)
            meta.setdefault("timeBasis", (result.get("dataWindow") or {}).get("frequency"))
            meta.setdefault("effectiveFrequency", meta.get("frequency"))
            meta.setdefault("comparability", "same-scope-only")
            meta.setdefault("modelVersion", meta.get("scoreVersion") or (meta.get("method") or {}).get("scoreVersion"))
            meta.setdefault("modelStatus", "not_declared")
            meta.setdefault("sampleCount", None)
            meta.setdefault("confidenceInterval", None)
            meta.setdefault("acceptedGaps", [])
            meta.setdefault("dataMode", "live")
            chart["meta"] = meta
            charts[chart_id] = chart
        result["charts"] = charts
        result.setdefault("availableScopes", available_scopes)
        result.setdefault("selectedScope", query.get("scope"))
    if "provider" in result and result.get("provider") not in {"news", "unavailable", "local-snapshot"}:
        result.setdefault("sourceProvider", result.get("provider"))
    cache = dict(result.get("cache") or {})
    if cache:
        cache.setdefault("dataMode", "live")
        cache.setdefault("snapshotId", None)
        cache.setdefault("snapshotGeneratedAt", None)
        cache.setdefault("snapshotAgeSeconds", None)
        cache.setdefault("warningLevel", "normal")
        result["cache"] = cache
    return result


def _decorate_live_bundle_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Decorate each compact bundle window with the normal live metadata."""
    result = dict(payload or {})
    result.setdefault("dataMode", "live")
    result.setdefault("snapshotId", None)
    result.setdefault("snapshotGeneratedAt", None)
    result.setdefault("snapshotAgeSeconds", None)
    result.setdefault("warningLevel", "normal")
    windows = {}
    for year, window in (result.get("windows") or {}).items():
        windows[str(year)] = _decorate_live_payload(dict(window or {}))
    result["windows"] = windows
    cache = dict(result.get("cache") or {})
    if cache:
        cache.setdefault("dataMode", "live")
        cache.setdefault("snapshotId", None)
        cache.setdefault("snapshotGeneratedAt", None)
        cache.setdefault("snapshotAgeSeconds", None)
        cache.setdefault("warningLevel", "normal")
        result["cache"] = cache
    return result


def _bundle_has_usable_live_data(payload: dict[str, Any] | None) -> bool:
    """Return whether a live bundle contains at least one usable year window.

    ``build_dashboard_payload`` deliberately returns an explicit unavailable
    payload when MySQL is not configured.  That is useful for diagnostics, but
    a bundle made entirely of those windows is not a successful live response:
    the desktop must continue to the verified SQLite snapshot instead.
    """
    windows = payload.get("windows") if isinstance(payload, dict) else None
    if not isinstance(windows, dict) or not windows:
        return False
    return any(
        str(window.get("status") or "").strip().lower() not in {"unavailable", "error"}
        for window in windows.values()
        if isinstance(window, dict)
    )


def _subset_snapshot_chart_payload(payload: dict[str, Any], chart_ids: list[str]) -> dict[str, Any] | None:
    charts = payload.get("charts") if isinstance(payload, dict) else None
    if not isinstance(charts, dict):
        return None
    selected = {chart_id: charts[chart_id] for chart_id in chart_ids if chart_id in charts}
    if not selected:
        return None
    result = dict(payload)
    result["charts"] = selected
    query = dict(result.get("query") or {})
    query["chartIds"] = list(chart_ids)
    result["query"] = query
    return result


def _snapshot_chart_calculation_version(payload: dict[str, Any], chart_id: str) -> str | None:
    if not isinstance(payload, dict):
        return None
    charts = payload.get("charts")
    chart = charts.get(chart_id) if isinstance(charts, dict) else None
    meta = chart.get("meta") if isinstance(chart, dict) else None
    value = meta.get("calculationVersion") if isinstance(meta, dict) else None
    # A repaired chart can legitimately carry a newer calculation contract
    # inside an otherwise older immutable response. Prefer that per-chart
    # marker so the compatibility gate does not discard the repaired C18.
    if value is not None:
        return str(value)
    version = payload.get("calculationVersion")
    return str(version) if version is not None else None


def _snapshot_incompatible_chart_ids(
    payload: dict[str, Any] | None,
    chart_ids: list[str] | set[str] | None,
) -> list[str]:
    selected = list(dict.fromkeys(
        str(item).strip().upper() for item in (chart_ids or []) if str(item).strip()
    ))
    charts = payload.get("charts") if isinstance(payload, dict) else None
    if not selected and isinstance(charts, dict):
        selected = list(charts)
    if not isinstance(charts, dict):
        return selected
    incompatible: list[str] = []
    for chart_id in selected:
        chart = charts.get(chart_id)
        if not isinstance(chart, dict):
            incompatible.append(chart_id)
            continue
        if chart_id in _VERSIONED_SNAPSHOT_CHART_IDS:
            version = _snapshot_chart_calculation_version(payload, chart_id)
            if version != DASHBOARD_CALCULATION_VERSION:
                incompatible.append(chart_id)
    return incompatible


def _snapshot_unavailable_chart(payload: dict[str, Any], chart_id: str) -> dict[str, Any]:
    version = _snapshot_chart_calculation_version(payload, chart_id)
    if chart_id in _VERSIONED_SNAPSHOT_CHART_IDS and version != DASHBOARD_CALCULATION_VERSION:
        reason = "snapshot_calculation_version_mismatch"
        issue_code = "SNAPSHOT_CALCULATION_VERSION_MISMATCH"
        message = "本机快照中的图表计算版本过旧，已停止使用旧结果"
    else:
        reason = "snapshot_chart_missing"
        issue_code = "SNAPSHOT_CHART_MISSING"
        message = "本机快照缺少当前筛选所需的图表数据"
    return {
        "dates": [],
        "values": [],
        "meta": {
            "source": "unavailable",
            "coverage": "unavailable",
            "qualityStatus": "warning",
            "snapshotUnavailable": True,
            "fallbackReason": reason,
            "expectedCalculationVersion": DASHBOARD_CALCULATION_VERSION,
            "sourceCalculationVersion": version,
            "qualityIssues": [{
                "code": issue_code,
                "severity": "warning",
                "message": message,
                "fields": ["calculationVersion"] if "VERSION" in issue_code else [],
            }],
        },
    }


def _snapshot_payload_with_degraded_charts(
    payload: dict[str, Any] | None,
    chart_ids: list[str],
) -> dict[str, Any] | None:
    """Keep usable charts and mark only missing/incompatible charts unavailable."""
    charts = payload.get("charts") if isinstance(payload, dict) else None
    if not isinstance(charts, dict) or not charts:
        return None
    requested = list(dict.fromkeys(
        str(item).strip().upper() for item in chart_ids if str(item).strip()
    ))
    if not requested:
        return None
    blocked = _snapshot_incompatible_chart_ids(payload, requested)
    selected: dict[str, Any] = {}
    for chart_id in requested:
        if chart_id in blocked:
            selected[chart_id] = _snapshot_unavailable_chart(payload, chart_id)
        elif chart_id in charts:
            selected[chart_id] = charts[chart_id]
    if not selected:
        return None
    result = dict(payload)
    result["charts"] = selected
    query = dict(result.get("query") or {})
    query["chartIds"] = requested
    result["query"] = query
    if blocked:
        usable = [chart_id for chart_id in requested if chart_id not in blocked and chart_id in charts]
        result["status"] = "partial" if usable else "unavailable"
        result["unavailableCharts"] = blocked
        result["snapshotCalculationVersion"] = payload.get("calculationVersion")
        result["expectedCalculationVersion"] = DASHBOARD_CALCULATION_VERSION
        warnings = list(result.get("warnings") or [])
        warnings.append({
            "code": "SNAPSHOT_CHARTS_PARTIALLY_UNAVAILABLE",
            "severity": "warning",
            "chartIds": blocked,
            "message": "本机快照中的部分图表计算版本过旧或缺失，已明确标记为不可用",
        })
        result["warnings"] = warnings
    return result


def _dashboard_payload_is_current(payload: dict[str, Any] | None, chart_ids: list[str] | set[str] | None = None) -> bool:
    """Reject stale C18 payloads while keeping unrelated legacy snapshots usable."""
    selected = {str(item).strip().upper() for item in (chart_ids or []) if str(item).strip()}
    charts = payload.get("charts") if isinstance(payload, dict) else None
    if not selected and isinstance(charts, dict):
        selected = {str(item).strip().upper() for item in charts}
    if "C18" not in selected:
        return True
    return not _snapshot_incompatible_chart_ids(payload, selected)


def _repair_snapshot_c18(
    payload: dict[str, Any] | None,
    *,
    commodity: str,
    year: int | str,
    period: str,
    scope: str | None,
) -> dict[str, Any] | None:
    """Repair a legacy C18 response from its source-backed C06 payload.

    Runtime snapshots are immutable and may outlive a calculation-version
    change.  The v3 snapshot bundled with the desktop app contains the real
    C06 supply/demand/stock arrays for 2020, while its C18 result is empty for
    annual-only commodities.  Rebuilding just C18 at read time keeps the
    snapshot read-only and avoids presenting a stale ``暂无可计算压力`` panel
    until the next full snapshot publication.
    """
    if not isinstance(payload, dict):
        return None
    charts = payload.get("charts")
    if not isinstance(charts, dict):
        return payload
    if _snapshot_chart_calculation_version(payload, "C18") == DASHBOARD_CALCULATION_VERSION:
        return payload
    c06 = charts.get("C06")
    repaired = build_c18_snapshot_from_c06(
        c06,
        commodity=commodity,
        year=year,
        period=period,
        scope=scope,
    )
    if repaired is None:
        return payload
    result = dict(payload)
    result["charts"] = {**charts, "C18": repaired}
    warnings = list(result.get("warnings") or [])
    warning = {
        "code": "C18_SNAPSHOT_REPAIRED",
        "severity": "warning",
        "message": "C18 已从本机快照中的真实供需/库存数据重新计算",
        "chartIds": ["C18"],
    }
    if not any(isinstance(item, dict) and item.get("code") == warning["code"] for item in warnings):
        warnings.append(warning)
    result["warnings"] = warnings
    return result


def _finite_snapshot_number(value: Any) -> float | None:
    """Normalize a numeric value from an immutable snapshot without inventing data."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _downgrade_c11_baseline_issues(issues: list[Any]) -> list[Any]:
    """Turn the legacy partial-profile baseline error into a visible warning."""
    normalized: list[Any] = []
    for issue in issues:
        if not isinstance(issue, dict):
            normalized.append(issue)
            continue
        item = dict(issue)
        if item.get("code") == "INSUFFICIENT_BASELINE" and item.get("severity") == "error":
            item["severity"] = "warning"
        normalized.append(item)
    return normalized


def _c11_has_only_legacy_baseline_error(meta: dict[str, Any]) -> bool:
    """Identify snapshots written before partial C11 profiles became valid.

    Only the old ``INSUFFICIENT_BASELINE`` hard error is repaired.  Other
    errors remain blocking because they can indicate corrupted or misleading
    source data rather than a harmlessly incomplete risk vector.
    """
    issues = [item for item in (meta.get("qualityIssues") or []) if isinstance(item, dict)]
    errors = [item for item in issues if str(item.get("severity") or "").lower() == "error"]
    return bool(errors) and all(item.get("code") == "INSUFFICIENT_BASELINE" for item in errors)


def _repair_snapshot_c11_chart(chart: dict[str, Any]) -> dict[str, Any]:
    """Make legacy partial C11 snapshots renderable for every historical year.

    Runtime snapshots are intentionally immutable.  Older snapshots were
    generated when two of six independently calculable dimensions were
    treated as a hard quality failure and their drawable arrays were cleared.
    The snapshot still contains the dimension-level current/previous values,
    so restore only those values and downgrade that obsolete error at read
    time.  This keeps the fix effective for existing desktop snapshots until
    the next publisher run, without weakening unrelated quality blocks.
    """
    if not isinstance(chart, dict):
        return chart
    meta = dict(chart.get("meta") or {})
    if meta.get("qualityStatus") != "invalid" or not _c11_has_only_legacy_baseline_error(meta):
        return chart

    raw_details = chart.get("dimensionDetails")
    if not isinstance(raw_details, list) or not raw_details:
        raw_details = meta.get("dimensionDetails")
    details = [dict(item) for item in raw_details or [] if isinstance(item, dict)]
    existing_risk = list(chart.get("riskValues") or []) if isinstance(chart.get("riskValues"), list) else []
    existing_state = list(chart.get("stateValues") or []) if isinstance(chart.get("stateValues"), list) else []
    existing_previous = list(chart.get("previous") or []) if isinstance(chart.get("previous"), list) else []
    indicators = list(chart.get("indicators") or meta.get("indicators") or [])
    if not indicators:
        indicators = [str(item.get("name")) for item in details if item.get("name")]
    dimension_count = max(6, len(indicators), len(details), len(existing_risk), len(existing_state), len(existing_previous))

    risk_values: list[float | None] = []
    state_values: list[float | None] = []
    previous_values: list[float | None] = []
    repaired_details: list[dict[str, Any]] = []
    for index in range(dimension_count):
        detail = dict(details[index]) if index < len(details) else {}
        detail_current = _finite_snapshot_number(detail.get("current"))
        detail_previous = _finite_snapshot_number(detail.get("previous"))
        current = detail_current
        if current is None and index < len(existing_risk):
            current = _finite_snapshot_number(existing_risk[index])
        previous = detail_previous
        if previous is None and index < len(existing_previous):
            previous = _finite_snapshot_number(existing_previous[index])
        state = _finite_snapshot_number(existing_state[index]) if index < len(existing_state) else None
        if state is None:
            state = current
        risk_values.append(current)
        state_values.append(state)
        previous_values.append(previous)
        if detail:
            detail["current"] = current
            detail["previous"] = previous
            repaired_details.append(detail)

    available_dimensions = sum(value is not None for value in risk_values)
    # A legacy error with no recoverable dimension remains a true no-data
    # state.  Do not relabel it as a usable profile merely to hide the chip.
    if available_dimensions <= 0:
        return chart

    if not indicators:
        indicators = [f"风险维度 {index + 1}" for index in range(dimension_count)]
    elif len(indicators) < dimension_count:
        indicators.extend(f"风险维度 {index + 1}" for index in range(len(indicators), dimension_count))

    missing_dimensions = [
        str(item.get("name"))
        for item in repaired_details
        if item.get("name") and item.get("current") is None
    ]
    meta["qualityStatus"] = "warning"
    meta["isPartial"] = True
    meta["visualForm"] = "metricCards" if available_dimensions < 3 else "radar"
    meta["availableDimensions"] = available_dimensions
    meta["dimensionDetails"] = repaired_details or details
    meta["missingDimensions"] = missing_dimensions
    meta["qualityIssues"] = _downgrade_c11_baseline_issues(list(meta.get("qualityIssues") or []))

    # ``sources`` is displayed separately by the quality/provenance panel in
    # some clients.  Keep it consistent with the chart-level repair when an
    # older snapshot copied the same obsolete hard error into each source.
    sources: list[Any] = []
    for source in meta.get("sources") or []:
        if not isinstance(source, dict):
            sources.append(source)
            continue
        source_item = dict(source)
        source_meta = dict(source_item)
        source_issues = [item for item in (source_meta.get("qualityIssues") or []) if isinstance(item, dict)]
        source_errors = [item for item in source_issues if str(item.get("severity") or "").lower() == "error"]
        if source_meta.get("qualityStatus") == "invalid" and (
            not source_errors or all(item.get("code") == "INSUFFICIENT_BASELINE" for item in source_errors)
        ):
            source_meta["qualityStatus"] = "warning"
            source_meta["qualityIssues"] = _downgrade_c11_baseline_issues(source_issues) or list(meta["qualityIssues"])
        sources.append(source_meta)
    if sources:
        meta["sources"] = sources

    result = dict(chart)
    result.update({
        "indicators": indicators,
        "riskValues": risk_values,
        "stateValues": state_values,
        "previous": previous_values,
        "dimensionDetails": repaired_details or details,
        "availableDimensions": available_dimensions,
    })
    result["meta"] = meta
    return result


def _repair_snapshot_c11_payload(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Repair C11 in a single chart response or each window of a bundle."""
    if not isinstance(payload, dict):
        return payload
    if isinstance(payload.get("charts"), dict):
        charts = payload["charts"]
        repaired_chart = _repair_snapshot_c11_chart(charts.get("C11")) if isinstance(charts.get("C11"), dict) else None
        if repaired_chart is None or repaired_chart is charts.get("C11"):
            return payload
        result = dict(payload)
        result["charts"] = {**charts, "C11": repaired_chart}
        warnings = list(result.get("warnings") or [])
        warning = {
            "code": "C11_SNAPSHOT_REPAIRED",
            "severity": "warning",
            "message": "C11 已从本机快照中的真实维度值恢复为可见的部分风险画像",
            "chartIds": ["C11"],
        }
        if not any(isinstance(item, dict) and item.get("code") == warning["code"] for item in warnings):
            warnings.append(warning)
        result["warnings"] = warnings
        return result
    return payload


def _repair_snapshot_c11_bundle_payload(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Apply the same repair to all year windows in a compact bundle."""
    if not isinstance(payload, dict) or not isinstance(payload.get("windows"), dict):
        return payload
    changed = False
    windows: dict[str, Any] = {}
    for year, window in payload["windows"].items():
        repaired = _repair_snapshot_c11_payload(window)
        windows[str(year)] = repaired
        changed = changed or repaired is not window
    if not changed:
        return payload
    result = dict(payload)
    result["windows"] = windows
    warnings = list(result.get("warnings") or [])
    warning = {
        "code": "C11_SNAPSHOT_REPAIRED",
        "severity": "warning",
        "message": "C11 已从本机快照中的真实维度值恢复为可见的部分风险画像",
        "chartIds": ["C11"],
    }
    if not any(isinstance(item, dict) and item.get("code") == warning["code"] for item in warnings):
        warnings.append(warning)
    result["warnings"] = warnings
    return result


def _coverage_from_chart_payload(payload: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for chart_id, chart in (payload.get("charts") or {}).items():
        if not isinstance(chart, dict):
            continue
        meta = chart.get("meta") or {}
        items.append({
            "chartId": chart_id,
            "coverage": meta.get("coverage", "unknown"),
            "qualityStatus": meta.get("qualityStatus", "valid"),
            "latestAvailableDate": meta.get("latestAvailableDate"),
            "requestedFrequency": meta.get("requestedFrequency"),
            "effectiveFrequency": meta.get("effectiveFrequency"),
            "fallbackReason": meta.get("fallbackReason"),
            "missingMetrics": list(meta.get("missingMetrics") or []),
            "staleness": meta.get("staleness"),
            "metricCoverage": meta.get("metricCoverage", {}),
            "sectionCoverage": meta.get("sectionCoverage", {}),
            "sources": meta.get("source", ""),
            "sourceUrls": list(meta.get("sourceUrls") or []),
            "geoScope": meta.get("geoScope", "unknown"),
            "qualityIssues": list(meta.get("qualityIssues") or []),
            "scoreVersion": meta.get("scoreVersion") or (meta.get("method") or {}).get("scoreVersion"),
        })
    return {"items": items}


def _read_chart_snapshot(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None,
) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        key = snapshot_chart_request_key(
            commodity=commodity, year=year, period=period, chart_ids=chart_ids, scope=scope,
        )
        payload = read_snapshot_response("chart", key)
        if payload is None and set(chart_ids) != set(CHART_IDS):
            full_key = snapshot_chart_request_key(
                commodity=commodity, year=year, period=period, chart_ids=CHART_IDS, scope=scope,
            )
            payload = read_snapshot_response("chart", full_key)
        if payload is not None and "C18" in chart_ids:
            # Some publishers store one-chart keys separately.  C18 repair
            # needs the sibling C06 balance arrays, so hydrate that one chart
            # from the full immutable response when the selected payload does
            # not already carry it.
            charts = payload.get("charts") if isinstance(payload, dict) else None
            if not isinstance(charts, dict) or "C06" not in charts:
                full_key = snapshot_chart_request_key(
                    commodity=commodity, year=year, period=period, chart_ids=CHART_IDS, scope=scope,
                )
                supplemental = read_snapshot_response("chart", full_key)
                supplemental_charts = supplemental.get("charts") if isinstance(supplemental, dict) else None
                if isinstance(supplemental_charts, dict) and "C06" in supplemental_charts:
                    payload = {
                        **payload,
                        "charts": {**(charts or {}), "C06": supplemental_charts["C06"]},
                    }
        payload = _repair_snapshot_c18(
            payload,
            commodity=commodity,
            year=year,
            period=period,
            scope=scope,
        )
        payload = _repair_snapshot_c11_payload(payload)
        subset = _snapshot_payload_with_degraded_charts(payload, chart_ids)
        return _decorate_snapshot_payload(subset, snapshot) if subset else None
    except SnapshotError as exc:
        logger.warning("本机图表快照不可用：%s", type(exc).__name__)
        return None


def _read_bundle_snapshot(
    *,
    commodity: str,
    period: str,
    chart_ids: list[str],
    scope: str | None,
) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response(
            "bundle",
            snapshot_bundle_request_key(
                commodity=commodity,
                period=period,
                chart_ids=CHART_IDS,
                scope=scope,
            ),
        )
        if payload is None:
            # Older immutable generations predate the bundle response. Build
            # the same outer contract from their exact full chart snapshots so
            # a deployment can roll forward without losing offline service.
            years = list(range(chart_history_start_year(), chart_current_year() + 1)) + ["all"]
            windows: dict[str, Any] = {}
            for year in years:
                chart_payload = read_snapshot_response(
                    "chart",
                    snapshot_chart_request_key(
                        commodity=commodity,
                        year=year,
                        period=period,
                        chart_ids=CHART_IDS,
                        scope=scope,
                    ),
                )
                if chart_payload is None:
                    return None
                compact_key = _dashboard_cache_key(
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_ids=CHART_IDS,
                    scope=scope,
                )
                compact, _traces = compact_dashboard_payload(
                    compact_key,
                    chart_payload,
                    datetime.now(timezone.utc),
                    sparse=str(year).casefold() != "all",
                )
                windows[str(year)] = compact
            payload = {
                "query": {"commodity": commodity, "period": period, "scope": scope, "chartIds": list(CHART_IDS)},
                "availableYears": [str(year) for year in years],
                "windows": windows,
                "cache": {"status": "disk-snapshot", "refreshing": False},
            }
        payload = _repair_snapshot_c11_bundle_payload(payload)
        entry = {"payload": payload}
        subset = _subset_dashboard_bundle_entry(entry, chart_ids)["payload"]
        windows = {}
        for year, window in (subset.get("windows") or {}).items():
            windows[str(year)] = _decorate_snapshot_payload(dict(window or {}), snapshot)
        subset["windows"] = windows
        subset.update({"dataMode": "local-snapshot", **_snapshot_age_fields(snapshot)})
        cache = dict(subset.get("cache") or {})
        cache.update({"status": "disk-snapshot", "dataMode": "local-snapshot", **_snapshot_age_fields(snapshot)})
        subset["cache"] = cache
        warning = {
            "code": "LOCAL_SNAPSHOT",
            "message": "当前使用最近一次验证成功的本机只读快照，未读取实时数据库",
            **_snapshot_age_fields(snapshot),
        }
        warnings = list(subset.get("warnings") or [])
        if not any(isinstance(item, dict) and item.get("code") == warning["code"] for item in warnings):
            warnings.append(warning)
        subset["warnings"] = warnings
        return subset
    except SnapshotError as exc:
        logger.warning("本机图表 bundle 快照不可用：%s", type(exc).__name__)
        return None


def _read_trace_snapshot(
    *, commodity: str, year: int | str, period: str, chart_id: str, scope: str | None,
) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response("trace", snapshot_trace_request_key(
            commodity=commodity, year=year, period=period, chart_id=chart_id, scope=scope,
        ))
        if payload is None:
            return None
        return _decorate_snapshot_payload(payload, snapshot)
    except SnapshotError as exc:
        logger.warning("本机 trace 快照不可用：%s", type(exc).__name__)
        return None


def _read_records_snapshot(*, chart_id: str, commodity: str, page: int, page_size: int) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response("records", snapshot_records_request_key(
            chart_id=chart_id, commodity=commodity, page=page, page_size=page_size,
        ))
        return _decorate_snapshot_payload(payload, snapshot) if payload else None
    except SnapshotError as exc:
        logger.warning("本机记录快照不可用：%s", type(exc).__name__)
        return None


def _read_map_snapshot(
    *, layer_id: str, commodity: str, year: int, country: str | None, province: str | None,
    bbox: str | None, risk_level: str | None, measure: str, weather_metric: str,
    include_unmapped: bool,
) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response("map", snapshot_map_request_key(
            layer_id=layer_id, commodity=commodity, year=year, country=country,
            province=province, bbox=bbox, risk_level=risk_level, measure=measure,
            weather_metric=weather_metric, include_unmapped=include_unmapped,
        ))
        # The desktop seed is deliberately kept compact and currently stores
        # the evidence-backed route geometry in the physical-quantity
        # measure.  A desktop request may still ask for value (2D defaults to
        # that measure, and older clients expose it as the initial 3D choice),
        # so use the verified quantity response when the exact value key is
        # absent.  Do not silently relabel the response: retain an explicit
        # marker for the UI and diagnostics to explain the fallback.
        if payload is None and layer_id == "trade-route" and str(measure).strip().lower() == "value":
            fallback_measure = "quantity"
            payload = read_snapshot_response("map", snapshot_map_request_key(
                layer_id=layer_id, commodity=commodity, year=year, country=country,
                province=province, bbox=bbox, risk_level=risk_level, measure=fallback_measure,
                weather_metric=weather_metric, include_unmapped=include_unmapped,
            ))
            if payload is not None:
                payload = dict(payload)
                payload["requestedMeasure"] = "value"
                payload["measureFallback"] = fallback_measure
                warnings = list(payload.get("warnings") or [])
                warnings.append("本机离线快照未包含贸易金额飞线，已回退到实物数量")
                payload["warnings"] = list(dict.fromkeys(warnings))[:20]
                mapping_stats = dict(payload.get("mappingStats") or {})
                mapping_stats["requestedMeasure"] = "value"
                mapping_stats["measureFallback"] = fallback_measure
                payload["mappingStats"] = mapping_stats
        return _decorate_snapshot_payload(payload, snapshot) if payload else None
    except SnapshotError as exc:
        logger.warning("本机地图快照不可用：%s", type(exc).__name__)
        return None


def _read_map_catalog_snapshot(*, commodity: str, year: int) -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response("map-catalog", snapshot_map_catalog_request_key(commodity=commodity, year=year))
        return _decorate_snapshot_payload(payload, snapshot) if payload else None
    except SnapshotError as exc:
        logger.warning("本机地图目录快照不可用：%s", type(exc).__name__)
        return None


def _read_catalog_snapshot() -> dict[str, Any] | None:
    if not _runtime_snapshot_enabled():
        return None
    try:
        snapshot = load_current_snapshot()
        if not snapshot:
            return None
        payload = read_snapshot_response("catalog", snapshot_catalog_request_key())
        return _decorate_snapshot_payload(payload, snapshot) if payload else None
    except SnapshotError as exc:
        logger.warning("本机商品目录快照不可用：%s", type(exc).__name__)
        return None


def _snapshot_failure(reason: str, *, detail: str = "当前数据暂不可用") -> HTTPException:
    snapshot = None
    try:
        snapshot = load_current_snapshot()
    except SnapshotError:
        pass
    return HTTPException(status_code=503, detail={
        "code": reason,
        "message": detail,
        "dataMode": "unavailable",
        "snapshotAvailable": bool(snapshot),
    })


def _dashboard_summary_revision_poll_seconds() -> float:
    return max(1.0, _dashboard_cache_float("CHART_SUMMARY_REVISION_POLL_SECONDS", 5.0))


def _maybe_invalidate_dashboard_summary_cache() -> None:
    """Drop process-local entries after a separate backfill commits summaries."""
    global _DASHBOARD_SUMMARY_REVISION, _DASHBOARD_BUNDLE_REVISION, _DASHBOARD_SUMMARY_REVISION_CHECKED_AT
    if not _dashboard_summary_enabled() or not _dashboard_runtime_started():
        return
    now = time.monotonic()
    if now - _DASHBOARD_SUMMARY_REVISION_CHECKED_AT < _dashboard_summary_revision_poll_seconds():
        return
    _DASHBOARD_SUMMARY_REVISION_CHECKED_AT = now
    revision = dashboard_summary_revision(_DASHBOARD_PAYLOAD_SCHEMA_VERSION)
    bundle_revision = dashboard_bundle_revision(_DASHBOARD_PAYLOAD_SCHEMA_VERSION)
    if revision is None and bundle_revision is None:
        return
    if (
        (revision is not None and (_DASHBOARD_SUMMARY_REVISION is None or revision != _DASHBOARD_SUMMARY_REVISION))
        or (bundle_revision is not None and (_DASHBOARD_BUNDLE_REVISION is None or bundle_revision != _DASHBOARD_BUNDLE_REVISION))
    ):
        _DASHBOARD_RESPONSE_CACHE.clear()
        _DASHBOARD_BUNDLE_CACHE.clear()
        _DASHBOARD_TRACE_CACHE.clear()
        _DASHBOARD_READINESS_CACHE.clear()
    if revision is not None:
        _DASHBOARD_SUMMARY_REVISION = revision
    if bundle_revision is not None:
        _DASHBOARD_BUNDLE_REVISION = bundle_revision


def _dashboard_cache_key(*, commodity: str, year: int | str, period: str, chart_ids: list[str], scope: str | None = None) -> str:
    parts = [commodity, str(year), period, ",".join(sorted(set(chart_ids))), _DASHBOARD_PAYLOAD_SCHEMA_VERSION]
    normalized_scope = normalize_scope(scope)
    if normalized_scope:
        parts.append(normalized_scope)
    return "|".join(parts)


def _dashboard_bundle_key(*, commodity: str, period: str, chart_ids: list[str], scope: str | None = None) -> str:
    """Stable process key for a full all-years commodity/frequency bundle."""
    parts = [str(commodity or "").strip(), str(period or "month").strip().lower(), ",".join(sorted(set(chart_ids))), _DASHBOARD_PAYLOAD_SCHEMA_VERSION]
    normalized_scope = normalize_scope(scope)
    if normalized_scope:
        parts.append(normalized_scope)
    return "|".join(parts)


def _dashboard_chart_timeout() -> float:
    return max(5.0, _dashboard_cache_float("CHART_API_TIMEOUT", 20.0))


def _map_api_timeout() -> float:
    return max(1.0, min(120.0, _dashboard_cache_float("MAP_API_TIMEOUT", 15.0)))


def _dashboard_build_concurrency() -> int:
    try:
        return max(1, min(8, int(os.getenv("CHART_BUILD_CONCURRENCY", "2"))))
    except (TypeError, ValueError):
        return 2


def _dashboard_build_semaphore() -> asyncio.Semaphore:
    """Return a per-event-loop limiter so isolated tests remain independent."""
    loop = asyncio.get_running_loop()
    semaphore = _DASHBOARD_BUILD_SEMAPHORES.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(_dashboard_build_concurrency())
        _DASHBOARD_BUILD_SEMAPHORES[loop] = semaphore
    return semaphore


def _dashboard_trace_key(*, commodity: str, year: int | str, period: str, chart_id: str, scope: str | None = None) -> str:
    parts = [commodity, str(year), period, chart_id.upper(), _DASHBOARD_PAYLOAD_SCHEMA_VERSION]
    normalized_scope = normalize_scope(scope)
    if normalized_scope:
        parts.append(normalized_scope)
    return "|".join(parts)


def _dashboard_key_parts(key: str) -> tuple[str, str, str]:
    commodity, year, period, _chart_ids = (key.split("|", 3) + [""])[:4]
    return commodity, year, period


def _dashboard_scope_part(key: str) -> str | None:
    parts = str(key).split("|", 5)
    if len(parts) < 6 or not parts[5]:
        return None
    return normalize_scope(parts[5])


def _chart_render_revision(chart: dict) -> str:
    render_fields = {
        field: value
        for field, value in chart.items()
        if field not in {"meta", "revision"}
    }
    encoded = json.dumps(
        render_fields,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def _put_dashboard_trace(key: str, trace: dict, generated_at: datetime) -> None:
    _DASHBOARD_TRACE_CACHE[key] = {
        "payload": trace,
        "generated_at": generated_at,
    }
    _DASHBOARD_TRACE_CACHE.move_to_end(key)
    while len(_DASHBOARD_TRACE_CACHE) > 256:
        _DASHBOARD_TRACE_CACHE.popitem(last=False)


def _get_dashboard_trace(key: str) -> dict | None:
    entry = _DASHBOARD_TRACE_CACHE.get(key)
    if entry is None:
        return None
    ttl = _dashboard_cache_float("CHART_TRACE_CACHE_TTL", 86400.0)
    age = max(0.0, (datetime.now(timezone.utc) - entry["generated_at"]).total_seconds())
    if age > ttl:
        _DASHBOARD_TRACE_CACHE.pop(key, None)
        return None
    _DASHBOARD_TRACE_CACHE.move_to_end(key)
    return entry


def _compact_dashboard_payload(key: str, payload: dict, generated_at: datetime) -> dict:
    # Keep the raw-record fallback's historical payload shape (and its gzip
    # behaviour) intact.  Persisted summaries opt into the stricter monthly /
    # quarterly sparse projection before they are written to MySQL.
    # ``compact_dashboard_payload`` uses the numeric year from its cache key
    # for summary bucketing.  The live endpoint also has a real all-history
    # scope, so use the current year only as an internal compaction anchor and
    # restore ``year=all`` on the detached trace payloads below.
    compact_key = str(key)
    key_parts = compact_key.split("|", 3)
    original_year = (payload.get("query") or {}).get("year") if isinstance(payload, dict) else None
    if len(key_parts) >= 4 and key_parts[1].casefold() == "all":
        key_parts[1] = str(chart_current_year())
        compact_key = "|".join(key_parts)
        original_year = original_year or "all"
    compact, traces = compact_dashboard_payload(compact_key, payload, generated_at, sparse=False)
    original_query = dict(payload.get("query") or {}) if isinstance(payload, dict) else {}
    for trace in traces:
        trace_payload = dict(trace.get("payload") or {})
        query = dict(trace_payload.get("query") or {})
        if original_year is not None:
            query["year"] = original_year
        for field in ("commodity", "period", "scope"):
            if field in original_query:
                query[field] = original_query[field]
        trace_payload["query"] = query
        trace_key = _dashboard_trace_key(
            commodity=str(query.get("commodity") or ""),
            year=str(query.get("year") or "all"),
            period=str(query.get("period") or "month"),
            chart_id=str(trace.get("chart_id") or trace_payload.get("chartId") or ""),
            scope=query.get("scope"),
        )
        _put_dashboard_trace(trace_key, trace_payload, trace.get("generated_at") or generated_at)
    return compact


def _put_dashboard_cache(key: str, payload: dict) -> dict:
    now = datetime.now(timezone.utc)
    _DASHBOARD_RESPONSE_CACHE[key] = {
        "key": key,
        "payload": _compact_dashboard_payload(key, payload, now),
        "generated_at": now,
        "cache_origin": "build",
    }
    _DASHBOARD_RESPONSE_CACHE.move_to_end(key)
    # A newly generated chart snapshot is the source of truth for selected
    # readiness. Drop summaries for the same window so a later probe cannot
    # report coverage from the previous revision for up to the cache TTL.
    commodity, year, period = _dashboard_key_parts(key)
    prefix = f"{commodity}|{year}|{period}|"
    for readiness_key in list(_DASHBOARD_READINESS_CACHE):
        if readiness_key.startswith(prefix):
            _DASHBOARD_READINESS_CACHE.pop(readiness_key, None)
    try:
        max_entries = max(8, int(os.getenv("CHART_RESPONSE_CACHE_SIZE", "64")))
    except (TypeError, ValueError):
        max_entries = 64
    while len(_DASHBOARD_RESPONSE_CACHE) > max_entries:
        _DASHBOARD_RESPONSE_CACHE.popitem(last=False)
    return _DASHBOARD_RESPONSE_CACHE[key]


def _put_dashboard_summary_memory(entry: dict) -> dict:
    """Insert a persisted summary into the same LRU used by raw builds."""
    key = str(entry.get("key") or "")
    if not key:
        return entry
    _DASHBOARD_RESPONSE_CACHE[key] = {
        **entry,
        "cache_origin": "summary",
    }
    _DASHBOARD_RESPONSE_CACHE.move_to_end(key)
    try:
        max_entries = max(8, int(os.getenv("CHART_RESPONSE_CACHE_SIZE", "64")))
    except (TypeError, ValueError):
        max_entries = 64
    while len(_DASHBOARD_RESPONSE_CACHE) > max_entries:
        _DASHBOARD_RESPONSE_CACHE.popitem(last=False)
    return _DASHBOARD_RESPONSE_CACHE[key]


def _dashboard_summary_memory_entry(
    *,
    commodity: str,
    year: int,
    period: str,
    scope: str | None = None,
) -> dict | None:
    """Load the complete persisted window and prime the process LRU."""
    if not _dashboard_summary_enabled() or not _dashboard_runtime_started() or normalize_scope(scope):
        return None
    persisted = load_dashboard_chart_summary(
        commodity=commodity,
        year=year,
        period=period,
        schema_version=_DASHBOARD_PAYLOAD_SCHEMA_VERSION,
    )
    if not persisted:
        return None
    # A summary row can survive a calculator rollout when the schema version
    # was reused by an older process.  Do not let that row bypass the normal
    # C18 compatibility gate merely because it came from the summary table.
    persisted_payload = dict(persisted.get("payload") or {})
    persisted_charts = persisted_payload.get("charts")
    if isinstance(persisted_charts, dict) and "C18" in persisted_charts and not _dashboard_payload_is_current(persisted_payload, {"C18"}):
        return None
    full_key = _dashboard_cache_key(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=list(CHART_IDS),
        scope=scope,
    )
    return _put_dashboard_summary_memory({
        "key": full_key,
        "payload": persisted_payload,
        "generated_at": persisted.get("generated_at") or datetime.now(timezone.utc),
        "record_watermark": persisted.get("record_watermark"),
    })


def _put_dashboard_bundle_memory(entry: dict) -> dict:
    """Insert one all-years bundle into the process LRU."""
    key = str(entry.get("key") or "")
    if not key:
        return entry
    _DASHBOARD_BUNDLE_CACHE[key] = {
        **entry,
        "cache_origin": entry.get("cache_origin") or "bundle-summary",
    }
    _DASHBOARD_BUNDLE_CACHE.move_to_end(key)
    try:
        max_entries = max(4, int(os.getenv("CHART_BUNDLE_CACHE_SIZE", "24")))
    except (TypeError, ValueError):
        max_entries = 24
    while len(_DASHBOARD_BUNDLE_CACHE) > max_entries:
        _DASHBOARD_BUNDLE_CACHE.popitem(last=False)
    return _DASHBOARD_BUNDLE_CACHE[key]


def _dashboard_bundle_memory_entry(
    *,
    commodity: str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> dict | None:
    """Load one persisted bundle row and prime the process cache."""
    if not _dashboard_summary_enabled():
        return None
    persisted = load_dashboard_chart_bundle(
        commodity=commodity,
        period=period,
        scope=scope,
        schema_version=_DASHBOARD_PAYLOAD_SCHEMA_VERSION,
    )
    payload = dict(persisted.get("payload") or {}) if persisted else None
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("windows"), dict)
        or not isinstance(payload.get("windows", {}).get("all"), dict)
    ):
        # Treat a partially written/legacy row as a cache miss.  The caller
        # will build and publish a complete numeric+overview bundle instead
        # of exposing a response that cannot satisfy an overview switch.
        return None
    key = _dashboard_bundle_key(commodity=commodity, period=period, chart_ids=list(CHART_IDS), scope=scope)
    return _put_dashboard_bundle_memory({
        "key": key,
        "payload": payload,
        "generated_at": persisted.get("generated_at") or datetime.now(timezone.utc),
        "record_watermark": persisted.get("record_watermark"),
        "cache_origin": "bundle-summary",
    })


def _get_dashboard_bundle_cache(key: str) -> dict | None:
    entry = _DASHBOARD_BUNDLE_CACHE.get(key)
    if entry is None:
        return None
    payload = entry.get("payload") or {}
    if not isinstance(payload.get("windows"), dict):
        _DASHBOARD_BUNDLE_CACHE.pop(key, None)
        return None
    stale_ttl = _dashboard_cache_float("CHART_RESPONSE_STALE_TTL", 86400.0)
    age = max(0.0, (datetime.now(timezone.utc) - entry["generated_at"]).total_seconds())
    if age > stale_ttl:
        _DASHBOARD_BUNDLE_CACHE.pop(key, None)
        return None
    _DASHBOARD_BUNDLE_CACHE.move_to_end(key)
    return entry


def _subset_dashboard_bundle_entry(entry: dict, chart_ids: list[str]) -> dict:
    payload = dict(entry.get("payload") or {})
    query = dict(payload.get("query") or {})
    query["chartIds"] = list(chart_ids)
    payload["query"] = query
    windows: dict[str, Any] = {}
    for year, window in (payload.get("windows") or {}).items():
        selected = dict(window or {})
        window_query = dict(selected.get("query") or {})
        window_query["chartIds"] = list(chart_ids)
        selected["query"] = window_query
        charts = selected.get("charts") or {}
        selected["charts"] = {
            chart_id: charts[chart_id]
            for chart_id in chart_ids
            if chart_id in charts
        }
        windows[str(year)] = selected
    payload["windows"] = windows
    payload["availableYears"] = [str(item) for item in (payload.get("availableYears") or windows.keys())]
    return {**entry, "payload": payload}


def _dashboard_bundle_response_view(
    entry: dict,
    *,
    status: str,
    refreshing: bool,
    chart_ids: list[str],
) -> dict:
    selected = _subset_dashboard_bundle_entry(entry, chart_ids)
    payload = dict(selected.get("payload") or {})
    # ``recordWatermark`` is an internal cache hint used to compare a freshly
    # built bundle with its source records.  It is not part of the compact
    # chart contract and should never grow the browser payload.
    payload.pop("recordWatermark", None)
    generated_at = selected.get("generated_at") or datetime.now(timezone.utc)
    if not isinstance(generated_at, datetime):
        generated_at = datetime.now(timezone.utc)
    fresh_ttl = _dashboard_cache_float("CHART_RESPONSE_FRESH_TTL", 300.0)
    age_seconds = max(0.0, (datetime.now(timezone.utc) - generated_at).total_seconds())
    cache = dict(payload.get("cache") or {})
    cache.update({
        "status": status,
        "generatedAt": generated_at.isoformat(),
        "staleAt": (generated_at + timedelta(seconds=fresh_ttl)).isoformat(),
        "refreshing": bool(refreshing),
        "ageSeconds": round(age_seconds, 3),
    })
    payload["cache"] = cache
    return payload


def _bundle_window_payload(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None,
    generated_at: datetime,
) -> dict[str, Any]:
    """Build one compact window for a bundle without trace/detail arrays."""
    raw = build_dashboard_payload(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=list(CHART_IDS),
        scope=scope,
        refresh=False,
        allow_external=False,
    )
    compact_key = _dashboard_cache_key(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=list(CHART_IDS),
        scope=scope,
    )
    compact, traces = compact_dashboard_payload(
        compact_key,
        raw,
        generated_at,
        sparse=str(year).casefold() != "all",
    )
    original_query = dict(raw.get("query") or {})
    for trace in traces:
        trace_payload = dict(trace.get("payload") or {})
        query = dict(trace_payload.get("query") or {})
        query.update({
            "commodity": commodity,
            "year": year,
            "period": period,
            "scope": scope,
        })
        trace_payload["query"] = query
        _put_dashboard_trace(
            _dashboard_trace_key(
                commodity=commodity,
                year=year,
                period=period,
                chart_id=str(trace.get("chart_id") or ""),
                scope=scope,
            ),
            trace_payload,
            trace.get("generated_at") or generated_at,
        )
    compact_query = dict(compact.get("query") or original_query)
    compact_query.update({"commodity": commodity, "year": year, "period": period, "scope": scope, "chartIds": list(chart_ids)})
    compact["query"] = compact_query
    return compact


async def _build_dashboard_bundle_cache_entry(
    key: str,
    *,
    commodity: str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
    force: bool = False,
) -> tuple[dict, dict[str, float]]:
    """Build or load a complete current-frequency all-years bundle."""
    existing_task = _DASHBOARD_BUNDLE_BUILD_TASKS.get(key)
    if existing_task and not existing_task.done():
        return await asyncio.shield(existing_task)
    if not force:
        cached = _get_dashboard_bundle_cache(key)
        if cached is not None:
            return cached, {}

    async def run() -> tuple[dict, dict[str, float]]:
        started = time.perf_counter()
        generated_at = datetime.now(timezone.utc)
        timings: dict[str, float] = {}
        semaphore = _dashboard_build_semaphore()
        await semaphore.acquire()
        try:
            def build_sync() -> dict:
                first_year = chart_history_start_year()
                last_year = chart_current_year()
                windows: dict[str, dict[str, Any]] = {}
                watermarks: list[datetime] = []
                for selected_year in [*range(first_year, last_year + 1), "all"]:
                    window = None
                    # Default-scope summaries are already compact and can be
                    # reused when an older deployment has not created the
                    # bundle table yet.  Scoped bundles must be built from
                    # the requested regional slice.
                    if not normalize_scope(scope):
                        persisted = load_dashboard_chart_summary(
                            commodity=commodity,
                            year=last_year if selected_year == "all" else int(selected_year),
                            period=period,
                            schema_version=_DASHBOARD_PAYLOAD_SCHEMA_VERSION,
                        ) if selected_year != "all" else None
                        if persisted and isinstance(persisted.get("payload"), dict):
                            candidate = dict(persisted["payload"])
                            candidate_charts = candidate.get("charts")
                            # A legacy summary may have been produced for a
                            # six-card layout rather than the complete
                            # registry.  Do not publish a bundle with holes:
                            # rebuild that window once from the source data
                            # so every later layout can render locally.
                            if isinstance(candidate_charts, dict) and set(CHART_IDS).issubset(candidate_charts):
                                window = candidate
                                if persisted.get("record_watermark"):
                                    watermarks.append(persisted["record_watermark"])
                    if window is None:
                        window = _bundle_window_payload(
                            commodity=commodity,
                            year=selected_year,
                            period=period,
                            chart_ids=chart_ids,
                            scope=scope,
                            generated_at=generated_at,
                        )
                    window_query = dict(window.get("query") or {})
                    window_query.update({"commodity": commodity, "year": selected_year, "period": period, "scope": scope, "chartIds": list(chart_ids)})
                    window["query"] = window_query
                    windows[str(selected_year)] = window
                return {
                    "query": {"commodity": commodity, "period": period, "scope": scope, "chartIds": list(chart_ids)},
                    "availableYears": [str(year) for year in range(first_year, last_year + 1)] + ["all"],
                    "windows": windows,
                    "cache": {"status": "bundle-summary", "generatedAt": generated_at.isoformat(), "staleAt": None, "refreshing": False},
                    "recordWatermark": max(watermarks).isoformat() if watermarks else None,
                }

            payload = await asyncio.wait_for(asyncio.to_thread(build_sync), timeout=_dashboard_chart_timeout())
            record_watermark = payload.pop("recordWatermark", None)
            entry = _put_dashboard_bundle_memory({
                "key": key,
                "payload": payload,
                "generated_at": generated_at,
                "record_watermark": record_watermark,
                "cache_origin": "bundle-build",
            })
            # The fully built payload is published in one database transaction;
            # a failed write leaves any previous bundle untouched.
            try:
                if _dashboard_summary_enabled():
                    # Persist every requested regional slice under the same
                    # bundle key contract.  Default-scope bundles can reuse
                    # legacy yearly summary rows above; scoped bundles are
                    # built from the regional raw records and are published
                    # just as atomically as the default row.
                    upsert_dashboard_chart_bundles([{
                        "commodity": commodity,
                        "period": period,
                        "scope_key": normalize_scope(scope) or "",
                        "schema_version": _DASHBOARD_PAYLOAD_SCHEMA_VERSION,
                        "payload": payload,
                        "generated_at": generated_at,
                    }])
            except Exception as exc:  # pragma: no cover - database dependent
                _log_database_exception("dashboard bundle persistence unavailable", exc, commodity=commodity, period=period)
            timings["build"] = (time.perf_counter() - started) * 1000
            return entry, timings
        finally:
            semaphore.release()
            current = asyncio.current_task()
            if _DASHBOARD_BUNDLE_BUILD_TASKS.get(key) is current:
                _DASHBOARD_BUNDLE_BUILD_TASKS.pop(key, None)

    task = asyncio.create_task(run())
    _DASHBOARD_BUNDLE_BUILD_TASKS[key] = task
    return await asyncio.shield(task)


def _get_dashboard_cache(key: str) -> dict | None:
    entry = _DASHBOARD_RESPONSE_CACHE.get(key)
    if entry is None:
        return None
    if not _dashboard_payload_is_current(entry.get("payload"), _dashboard_cache_chart_ids(key)):
        _DASHBOARD_RESPONSE_CACHE.pop(key, None)
        return None
    stale_ttl = _dashboard_cache_float("CHART_RESPONSE_STALE_TTL", 86400.0)
    age = max(0.0, (datetime.now(timezone.utc) - entry["generated_at"]).total_seconds())
    if age > stale_ttl:
        _DASHBOARD_RESPONSE_CACHE.pop(key, None)
        return None
    _DASHBOARD_RESPONSE_CACHE.move_to_end(key)
    return entry


def _dashboard_cache_chart_ids(key: str) -> set[str]:
    parts = str(key).split("|", 4)
    if len(parts) < 5:
        return set()
    return {item for item in parts[3].split(",") if item}


def _get_dashboard_superset_cache(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> dict | None:
    """Reuse a fresh/stale snapshot that already contains the requested charts."""
    requested = set(chart_ids)
    candidates = []
    for key, entry in list(_DASHBOARD_RESPONSE_CACHE.items())[::-1]:
        parts = str(key).split("|", 4)
        if len(parts) < 5 or parts[0] != commodity or parts[1] != str(year) or parts[2] != period:
            continue
        if normalize_scope(scope) != _dashboard_scope_part(key):
            continue
        cached_ids = _dashboard_cache_chart_ids(key)
        if requested and not requested.issubset(cached_ids):
            continue
        valid = _get_dashboard_cache(key)
        if valid:
            candidates.append((len(cached_ids), valid))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _subset_dashboard_cache_entry(entry: dict, chart_ids: list[str]) -> dict:
    payload = dict(entry.get("payload") or {})
    query = dict(payload.get("query") or {})
    query["chartIds"] = list(chart_ids)
    payload["query"] = query
    charts = payload.get("charts") or {}
    payload["charts"] = {
        chart_id: charts[chart_id]
        for chart_id in chart_ids
        if chart_id in charts
    }
    return {
        "key": entry.get("key"),
        "payload": payload,
        "generated_at": entry.get("generated_at"),
        "cache_origin": entry.get("cache_origin", "build"),
        "record_watermark": entry.get("record_watermark"),
    }


def _dashboard_cache_view(
    entry: dict | None,
    *,
    status: str,
    refreshing: bool = False,
    trace_mode: str = "full",
) -> dict:
    payload = dict(entry["payload"]) if entry else {}
    now = datetime.now(timezone.utc)
    generated_at = entry["generated_at"] if entry else now
    if entry:
        commodity, year, period = _dashboard_key_parts(entry["key"])
        scope = _dashboard_scope_part(entry["key"])
        charts: dict[str, dict] = {}
        for chart_id, source_chart in (payload.get("charts") or {}).items():
            chart = dict(source_chart or {})
            meta = dict(chart.get("meta") or {})
            if trace_mode == "full":
                trace_entry = _get_dashboard_trace(_dashboard_trace_key(
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_id=chart_id,
                    scope=scope,
                ))
                trace_payload = trace_entry.get("payload", {}) if trace_entry else {}
                meta["evidenceIds"] = list(trace_payload.get("evidenceIds", []) or [])
                meta["sourceRecordIds"] = list(trace_payload.get("sourceRecordIds", []) or [])
                meta["trace"] = {**(meta.get("trace") or {}), "mode": "full", "truncated": False}
            chart["meta"] = meta
            charts[chart_id] = chart
        payload["charts"] = charts
    fresh_ttl = _dashboard_cache_float("CHART_RESPONSE_FRESH_TTL", 300.0)
    age_seconds = max(0.0, (now - generated_at).total_seconds())
    payload["cache"] = {
        "status": status,
        "generatedAt": generated_at.isoformat(),
        "staleAt": (generated_at + timedelta(seconds=fresh_ttl)).isoformat(),
        "refreshing": bool(refreshing),
        "ageSeconds": round(age_seconds, 3),
    }
    return payload


def _record_dashboard_metrics(*, cache_status: str, timings: dict[str, float] | None = None) -> None:
    metrics = _DASHBOARD_REQUEST_METRICS.get()
    if metrics is None:
        return
    metrics["cache"] = cache_status
    if timings:
        metrics.update({name: float(value) for name, value in timings.items()})


async def _build_dashboard_cache_entry(
    key: str,
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> tuple[dict, dict[str, float]]:
    existing = _DASHBOARD_BUILD_TASKS.get(key)
    if existing and not existing.done():
        return await asyncio.shield(existing)

    async def run() -> tuple[dict, dict[str, float]]:
        timings: dict[str, float] = {}
        started = time.perf_counter()
        queued_at = time.perf_counter()
        semaphore = _dashboard_build_semaphore()
        await semaphore.acquire()
        timings["queue"] = (time.perf_counter() - queued_at) * 1000
        try:
            payload = await asyncio.wait_for(
                asyncio.to_thread(
                    build_dashboard_payload,
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_ids=chart_ids,
                    scope=scope,
                    refresh=False,
                    allow_external=False,
                    timings=timings,
                ),
                timeout=_dashboard_chart_timeout(),
            )
            timings.setdefault("build", (time.perf_counter() - started) * 1000)
            return _put_dashboard_cache(key, payload), timings
        finally:
            semaphore.release()
            current = asyncio.current_task()
            if _DASHBOARD_BUILD_TASKS.get(key) is current:
                _DASHBOARD_BUILD_TASKS.pop(key, None)

    task = asyncio.create_task(run())
    _DASHBOARD_BUILD_TASKS[key] = task
    return await asyncio.shield(task)


async def _ensure_dashboard_traces(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> None:
    """Rebuild only charts whose detached full trace has expired."""
    missing = [
        chart_id for chart_id in chart_ids
        if _get_dashboard_trace(_dashboard_trace_key(
            commodity=commodity,
            year=year,
            period=period,
            chart_id=chart_id,
            scope=scope,
        )) is None
    ]
    if not missing:
        return
    trace_build_key = _dashboard_cache_key(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=missing,
        scope=scope,
    )
    await _build_dashboard_cache_entry(
        trace_build_key,
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=missing,
        scope=scope,
    )


async def _dashboard_response_view(
    entry: dict,
    *,
    status: str,
    refreshing: bool,
    trace_mode: str,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> dict:
    if trace_mode == "full":
        await _ensure_dashboard_traces(
            commodity=commodity,
            year=year,
            period=period,
            chart_ids=chart_ids,
            scope=scope,
        )
    return _dashboard_cache_view(
        entry,
        status=status,
        refreshing=refreshing,
        trace_mode=trace_mode,
    )


async def _refresh_dashboard_cache(
    key: str,
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> None:
    """Refresh one data window from MySQL, with one task per key.

    External providers are deliberately never called from an HTTP request.
    The manual backfill command is the only code path that is allowed to
    populate ``material_records`` from upstream sources.
    """
    try:
        timeout = _dashboard_chart_timeout()
        timings: dict[str, float] = {}
        queued_at = time.perf_counter()
        semaphore = _dashboard_build_semaphore()
        await semaphore.acquire()
        timings["queue"] = (time.perf_counter() - queued_at) * 1000
        try:
            payload = await asyncio.wait_for(
                asyncio.to_thread(
                    build_dashboard_payload,
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_ids=chart_ids,
                    scope=scope,
                    refresh=False,
                    allow_external=False,
                    timings=timings,
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            logger.warning("dashboard database refresh exceeded %.0f seconds for %s", timeout, key)
            return
        finally:
            semaphore.release()
        _put_dashboard_cache(key, payload)
    except Exception as exc:  # pragma: no cover - provider/database dependent
        _log_database_exception("dashboard cache refresh failed", exc, cacheKey=key)
    finally:
        current = asyncio.current_task()
        if _DASHBOARD_REFRESH_TASKS.get(key) is current:
            _DASHBOARD_REFRESH_TASKS.pop(key, None)


def _schedule_dashboard_refresh(
    key: str,
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: list[str],
    scope: str | None = None,
) -> asyncio.Task | None:
    existing = _DASHBOARD_REFRESH_TASKS.get(key)
    if existing and not existing.done():
        return existing
    task = asyncio.create_task(
        _refresh_dashboard_cache(
            key,
            commodity=commodity,
            year=year,
            period=period,
            chart_ids=chart_ids,
            scope=scope,
        )
    )
    _DASHBOARD_REFRESH_TASKS[key] = task
    return task


async def _rebuild_dashboard_summary_window(*, commodity: str, year: int) -> None:
    """Fill a missing persisted window without blocking the HTTP response."""
    task_key = f"{commodity}|{year}|summary"
    global _DASHBOARD_SUMMARY_REVISION, _DASHBOARD_BUNDLE_REVISION, _DASHBOARD_SUMMARY_REVISION_CHECKED_AT
    try:
        result = await asyncio.to_thread(
            rebuild_dashboard_summaries,
            schema_version=_DASHBOARD_PAYLOAD_SCHEMA_VERSION,
            commodities=[commodity],
            from_year=year,
            to_year=year,
            concurrency=1,
        )
        if isinstance(result, dict) and result.get("status") == "completed":
            # The raw fallback may still be sitting in the LRU when this
            # background repair commits.  Drop it immediately so the next
            # request observes the durable summary instead of waiting for the
            # five-second watermark poll.
            _DASHBOARD_RESPONSE_CACHE.clear()
            _DASHBOARD_BUNDLE_CACHE.clear()
            _DASHBOARD_TRACE_CACHE.clear()
            _DASHBOARD_READINESS_CACHE.clear()
            _DASHBOARD_SUMMARY_REVISION = None
            _DASHBOARD_BUNDLE_REVISION = None
            _DASHBOARD_SUMMARY_REVISION_CHECKED_AT = 0.0
            _record_dashboard_summary_rebuild_success()
        else:
            delay = _record_dashboard_summary_rebuild_failure()
            logger.warning(
                "dashboard summary rebuild did not complete: taskKey=%s status=%s backoffSeconds=%.1f",
                task_key,
                result.get("status") if isinstance(result, dict) else None,
                delay,
            )
    except Exception as exc:  # pragma: no cover - database/provider dependent
        delay = _record_dashboard_summary_rebuild_failure()
        _log_database_exception(
            "dashboard summary rebuild failed",
            exc,
            taskKey=task_key,
            backoffSeconds=delay,
        )
    finally:
        current = asyncio.current_task()
        if _DASHBOARD_SUMMARY_REBUILD_TASKS.get(task_key) is current:
            _DASHBOARD_SUMMARY_REBUILD_TASKS.pop(task_key, None)


def _schedule_dashboard_summary_rebuild(*, commodity: str, year: int) -> asyncio.Task | None:
    if not _dashboard_summary_enabled() or not _dashboard_runtime_started():
        return None
    task_key = f"{commodity}|{year}|summary"
    existing = _DASHBOARD_SUMMARY_REBUILD_TASKS.get(task_key)
    if existing and not existing.done():
        return existing
    if not _dashboard_summary_rebuild_allowed():
        return None
    task = asyncio.create_task(_rebuild_dashboard_summary_window(commodity=commodity, year=year))
    _DASHBOARD_SUMMARY_REBUILD_TASKS[task_key] = task
    return task

# ── 环境变量 ────────────────────────────────────────────

PROJECT_ROOT = resource_root()
load_dotenv(PROJECT_ROOT / ".env")

from app.api.reports import router as reports_router
from app.database import get_engine as get_report_engine
from app.config import get_settings as get_report_settings
from app.reporting.schema import ensure_generated_report_schema
from app.scheduler.scheduler import create_scheduler as create_report_scheduler


@asynccontextmanager
async def lifespan(_app: FastAPI):
    startup_errors: list[str] = []
    _RUNTIME_STATE["startupErrors"] = startup_errors
    _RUNTIME_STATE["startedAt"] = datetime.now(timezone.utc).isoformat()
    settings = None
    try:
        settings = get_report_settings()
    except Exception as exc:  # pragma: no cover - configuration dependent
        startup_errors.append(f"configuration:{type(exc).__name__}")
        logger.warning("应用配置不完整，服务以降级模式启动: %s", type(exc).__name__)

    if settings is not None:
        async def run_initializer(label: str, operation, message: str) -> None:
            try:
                # These checks are independent and run in parallel.  A dead
                # MySQL endpoint therefore delays startup once, rather than
                # once per additive schema/index check.  The timeout keeps a
                # valid local snapshot usable within the startup budget; the
                # worker thread is allowed to finish in the background.
                await asyncio.wait_for(
                    asyncio.to_thread(operation, get_report_engine()),
                    timeout=_runtime_startup_db_timeout(),
                )
            except asyncio.TimeoutError:
                startup_errors.append(f"{label}:timeout")
                logger.warning("%s（超时）", message)
            except Exception as exc:  # pragma: no cover - database dependent
                startup_errors.append(f"{label}:{type(exc).__name__}")
                _log_database_exception(message, exc, initializer=label)

        await asyncio.gather(
            run_initializer(
                "reports_schema",
                ensure_generated_report_schema,
                "报表表结构未能确认，服务仍保持可访问",
            ),
            run_initializer(
                "map_schema",
                ensure_map_schema,
                "仓储地图表结构未能自动确认",
            ),
            run_initializer(
                "map_indexes",
                ensure_map_indexes,
                "地图查询索引未能自动确认",
            ),
            run_initializer(
                "material_import_schema",
                ensure_material_import_schema,
                "数据导入批次表结构未能自动确认",
            ),
            run_initializer(
                "mineral_schema",
                ensure_mineral_schema,
                "矿产事实表结构未能自动确认",
            ),
            run_initializer(
                "industry_schema",
                ensure_industry_schema,
                "工业地点表结构未能自动确认",
            ),
        )

    if _dashboard_summary_enabled() and os.getenv("DATABASE_URL", "").strip():
        try:
            await asyncio.wait_for(
                asyncio.to_thread(ensure_dashboard_summary_schema),
                timeout=_runtime_startup_db_timeout(),
            )
        except asyncio.TimeoutError:
            startup_errors.append("dashboard_summary_schema:timeout")
            logger.warning("dashboard summary table unavailable: timeout")
        except Exception as exc:  # pragma: no cover - database dependent
            # The summary is an optimisation; leave the raw dashboard path
            # available when a deployment has not yet migrated the table.
            startup_errors.append(f"dashboard_summary_schema:{type(exc).__name__}")
            _log_database_exception("dashboard summary table unavailable", exc, initializer="dashboard_summary_schema")

    scheduler = None
    if settings is not None and settings.report_scheduler_enabled:
        try:
            scheduler = create_report_scheduler(
                interval_minutes=settings.report_scheduler_interval_minutes,
                sources=settings.get_report_scheduler_sources(),
            )
            scheduler.start()
            _RUNTIME_STATE["scheduler"] = scheduler
        except Exception as exc:  # pragma: no cover - scheduler dependent
            startup_errors.append(f"scheduler:{type(exc).__name__}")
            logger.warning("报表调度器未能启动: %s", type(exc).__name__)
    # Never hold application startup or a request open for public websites.
    # The daemon writes a canonical snapshot when it finishes.
    try:
        get_news_runtime().trigger_refresh()
    except Exception as exc:  # pragma: no cover - local store dependent
        startup_errors.append(f"news_runtime:{type(exc).__name__}")
        logger.warning("资讯后台刷新未能启动: %s", type(exc).__name__)
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        _RUNTIME_STATE["scheduler"] = None


app = FastAPI(
    title="物资态势监测与自动简报 API",
    version="1.0.1",
    lifespan=lifespan,
)
app.include_router(reports_router)


def _cors_origins() -> list[str]:
    configured = os.getenv(
        "CORS_ALLOW_ORIGINS",
        "http://127.0.0.1:3000,http://localhost:3000,http://127.0.0.1,http://localhost",
    )
    origins = []
    for item in configured.split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        try:
            parsed = urlsplit(origin)
        except ValueError:
            parsed = None
        if not parsed or parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path not in {"", "/"}:
            logger.warning("忽略无效 CORS 来源配置: %s", origin)
            continue
        origins.append(origin)
    return origins or ["http://127.0.0.1:3000", "http://localhost:3000", "http://127.0.0.1", "http://localhost"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Accept", "Content-Type", "If-None-Match", "X-Demo-Token"],
)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)


def _is_loopback_host(value: str | None) -> bool:
    if not value:
        return False
    try:
        return ip_address(value).is_loopback
    except ValueError:
        return value.lower() in {"localhost", "testserver", "testclient"}


@app.middleware("http")
async def restrict_demo_mutations(request: Request, call_next):
    """Keep costly report generation local in the single-machine demo.

    A token can be configured for a reverse proxy or remote operator.  With no
    token, only loopback clients may invoke report generation; read-only
    dashboard and map requests remain available for diagnostics. CORS is a
    browser policy, not an authentication boundary, so an ``Origin`` header
    alone is intentionally not trusted here.
    """
    # Every report POST can invoke a provider or render transient model data;
    # keep those mutation/compute paths local in demo mode.  Read-only latest,
    # history and dashboard APIs remain available to diagnostics.
    is_generation = request.method == "POST" and request.url.path.startswith("/api/reports/")
    is_translation = request.method == "POST" and request.url.path == "/api/news/translate"
    is_news_analysis = request.method == "POST" and request.url.path in {"/api/news/analysis", "/api/news/analysis/stream"}
    is_news_configuration = request.url.path.startswith("/api/news/providers") and request.method in {"POST", "PUT", "PATCH", "DELETE"}
    if (is_generation or is_translation or is_news_analysis or is_news_configuration) and os.getenv("DEMO_LOCAL_ONLY", "true").strip().lower() not in {"0", "false", "no", "off"}:
        configured_token = os.getenv("DEMO_ADMIN_TOKEN", "").strip()
        supplied_token = request.headers.get("x-demo-token", "")
        token_ok = bool(configured_token) and compare_digest(supplied_token, configured_token)
        client_host = request.client.host if request.client else None
        forwarded_host = request.headers.get("x-real-ip") or request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
        local_client = _is_loopback_host(client_host) or _is_loopback_host(forwarded_host)
        if not token_ok and not local_client:
            detail = "演示模式仅允许本机修改资讯供应商配置" if is_news_configuration else "演示模式仅允许本机翻译资讯" if is_translation else "演示模式仅允许本机分析资讯" if is_news_analysis else "演示模式仅允许本机生成简报"
            return JSONResponse(status_code=403, content={"detail": detail})
    return await call_next(request)


@app.middleware("http")
async def dashboard_timing_headers(request, call_next):
    if not request.url.path.startswith("/api/dashboard/"):
        return await call_next(request)
    metrics: dict[str, float | str] = {}
    token = _DASHBOARD_REQUEST_METRICS.set(metrics)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        total_ms = (time.perf_counter() - started) * 1000
        _DASHBOARD_REQUEST_METRICS.reset(token)

    # Chart snapshots are immutable for a given generated revision.  A weak
    # validator lets the browser skip downloading an unchanged JSON snapshot;
    # GZipMiddleware still performs gzip transport savings here, while a
    # production reverse proxy can additionally negotiate Brotli.
    is_chart_snapshot = request.url.path in {"/api/dashboard/charts", "/api/dashboard/charts/bundle"}
    if is_chart_snapshot:
        response.headers.setdefault(
            "Cache-Control",
            "private, max-age=30, stale-while-revalidate=300",
        )
        body = getattr(response, "body", None)
        if body is None and getattr(response, "body_iterator", None) is not None:
            # BaseHTTPMiddleware exposes JSON responses as a one-shot stream.
            # Materialize only this small chart response so the validator can
            # be computed, then rebuild an ordinary response for downstream
            # compression and the caller.
            serialize_started = time.perf_counter()
            chunks = []
            async for chunk in response.body_iterator:
                chunks.append(chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk))
            body = b"".join(chunks)
            metrics["serialize"] = (time.perf_counter() - serialize_started) * 1000
            response_headers = dict(response.headers)
            response_headers.pop("content-length", None)
            response = Response(
                content=body,
                status_code=response.status_code,
                headers=response_headers,
            )
        if isinstance(body, (bytes, bytearray)) and body:
            etag_body = bytes(body)
            if response.headers.get("content-encoding", "").lower() == "gzip":
                try:
                    etag_body = gzip.decompress(etag_body)
                except (OSError, EOFError):
                    etag_body = bytes(body)
            # ``cache.status`` and ``ageSeconds`` are intentionally volatile;
            # the weak validator represents the chart snapshot itself.
            try:
                etag_payload = json.loads(etag_body.decode("utf-8"))
                if isinstance(etag_payload, dict):
                    etag_payload.pop("cache", None)
                    etag_body = json.dumps(
                        etag_payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
                pass
            etag = f'W/"{hashlib.sha256(etag_body).hexdigest()[:24]}"'
            response.headers["ETag"] = etag
            if_none_match = request.headers.get("if-none-match", "")
            validators = {item.strip() for item in if_none_match.split(",") if item.strip()}
            weak_etag = etag.removeprefix("W/")
            if "*" in validators or etag in validators or weak_etag in validators:
                response = Response(
                    status_code=304,
                    headers={
                        "ETag": etag,
                        "Cache-Control": response.headers.get("cache-control", "private, max-age=30"),
                    },
                )
    timing_parts = [f"total;dur={total_ms:.2f}"]
    for name in ("queue", "db", "build", "summary_db", "summary_build", "serialize"):
        if name in metrics:
            timing_parts.append(f"{name};dur={float(metrics[name]):.2f}")
    response.headers["Server-Timing"] = ", ".join(timing_parts)
    if metrics.get("cache"):
        response.headers["X-Dashboard-Cache"] = str(metrics["cache"])
    return response

# ── 地图图层接口 ──────────────────────────────────────

# ── API 端点 ──────────────────────────────────────────────

def _probe_database() -> dict[str, object]:
    """Run a small, read-only database probe for readiness and diagnostics."""
    if not os.getenv("DATABASE_URL", "").strip():
        return {"status": "missing", "configured": False, "schemaReady": False, "schemaTables": {}}
    started = time.perf_counter()
    try:
        engine = get_report_engine()
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            inspector = sqlalchemy_inspect(connection)
            schema_tables = {
                table_name: bool(inspector.has_table(table_name))
                for table_name in ("generated_reports", "material_records")
            }
            schema_ready = all(schema_tables.values())
        return {
            "status": "ok" if schema_ready else "degraded",
            "configured": True,
            "schemaReady": schema_ready,
            "schemaTables": schema_tables,
            "latencyMs": round((time.perf_counter() - started) * 1000, 2),
        }
    except Exception as exc:  # pragma: no cover - depends on configured database
        _log_database_exception("健康检查数据库探针失败", exc, operation="readiness_probe")
        return {
            "status": "error",
            "configured": True,
            "schemaReady": False,
            "schemaTables": {},
            "errorType": type(exc).__name__,
            "latencyMs": round((time.perf_counter() - started) * 1000, 2),
        }


def _probe_runtime() -> dict[str, object]:
    """Build a truthful, side-effect-free view of the configured runtime."""
    database = _probe_database()
    snapshot: dict[str, Any] = {
        "status": "disabled" if not _runtime_snapshot_enabled() else "missing",
        "available": False,
    }
    if _runtime_snapshot_enabled():
        try:
            current_snapshot = load_current_snapshot()
            if current_snapshot:
                snapshot_fields = _snapshot_age_fields(current_snapshot)
                snapshot = {
                    "status": "ok" if snapshot_fields.get("calculationVersionStatus") == "current" else "stale",
                    "available": True,
                    **snapshot_fields,
                    "responseCount": current_snapshot.get("responseCount"),
                }
        except SnapshotError as exc:
            snapshot = {"status": "error", "available": False, "errorType": type(exc).__name__}
    configuration = {"status": "ok"}
    try:
        settings = get_report_settings()
        llm = {
            "status": "configured",
            "configured": bool(settings.deepseek_api_key.strip()),
            "protocol": settings.agent_protocol,
            "model": settings.agent_model,
        }
        if not llm["configured"]:
            llm["status"] = "missing"
    except Exception as exc:  # pragma: no cover - configuration dependent
        configuration = {
            "status": "error",
            "errorType": type(exc).__name__,
        }
        # Settings validation also covers DATABASE_URL and scheduler values.
        # Keep a missing model key distinguishable from those unrelated
        # configuration errors so the status bar can say “模型未配置” rather
        # than implying that the key itself is malformed.
        configured_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not configured_key:
            llm = {
                "status": "missing",
                "configured": False,
                "protocol": os.getenv("AGENT_PROTOCOL", "openai"),
                "model": os.getenv("AGENT_MODEL") or os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash"),
            }
        else:
            llm = {
                # A database/scheduler validation error must not make a
                # present model key look absent.  The model provider is only
                # invoked by report-generation routes; readiness can still
                # report the database outage independently.
                "status": "configured",
                "configured": True,
                "protocol": os.getenv("AGENT_PROTOCOL", "openai"),
                "model": os.getenv("AGENT_MODEL") or os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash"),
                "configurationWarning": type(exc).__name__,
            }

    tavily_configured = bool(os.getenv("TAVILY_API_KEY", "").strip())
    news = {
        "status": "degraded",
        "state": "unconfigured" if not tavily_configured else "unverified",
        "provider": "tavily" if tavily_configured else "ddgs",
        "configured": tavily_configured,
        "fallback": "ddgs" if not tavily_configured else None,
    }
    try:
        # Inspect the shared service even when Tavily is not configured:
        # DDGS is an external provider too, and its failure must be visible
        # after a news request rather than being reported as “unconfigured”.
        news_service = get_news_service()
        # A key stored in the OS credential manager is intentionally invisible
        # to this response, but it must still make health reflect the actual
        # provider configuration rather than only the environment variable.
        tavily_configured = bool(news_service.provider_status("tavily").get("configured"))
        news["configured"] = tavily_configured
        news["state"] = "unverified" if tavily_configured else "unconfigured"
        news["provider"] = "tavily" if tavily_configured else "ddgs"
        news["fallback"] = "ddgs" if not tavily_configured else None
        success_at = news_service.last_external_success_at
        attempt_at = news_service.last_external_attempt_at
        error_at = attempt_at if news_service.last_external_error_type else None
        if news_service.last_external_error_type and (
            success_at is None or (error_at is not None and error_at >= success_at)
        ):
            news["state"] = "error"
            news["status"] = "degraded"
            news["lastErrorType"] = news_service.last_external_error_type
            news["lastErrorProvider"] = news_service.last_external_error_provider
            news["fallback"] = True
        elif success_at is not None:
            news["state"] = "verified"
            news["status"] = "ok"
            news["provider"] = news_service.last_external_provider or news["provider"]
            news["fallback"] = news["provider"] != "tavily"
        news["lastExternalSuccessAt"] = success_at.isoformat() if success_at else None
        news["lastExternalAttemptAt"] = attempt_at.isoformat() if attempt_at else None
        news["lastExternalProvider"] = news_service.last_external_provider
    except Exception as exc:  # pragma: no cover - optional provider dependency
        news["state"] = "error"
        news["status"] = "degraded"
        news["lastErrorType"] = type(exc).__name__
        news["fallback"] = True
    scheduler = _RUNTIME_STATE.get("scheduler")
    scheduler_enabled = os.getenv("REPORT_SCHEDULER_ENABLED", "true").strip().lower() in {
        "1", "true", "yes", "on",
    }
    scheduler_status = "running" if scheduler is not None else "disabled" if not scheduler_enabled else "stopped"
    checks = {
        "database": database,
        "runtimeSnapshot": snapshot,
        "configuration": configuration,
        "llm": llm,
        "news": news,
        "scheduler": {"status": scheduler_status, "enabled": scheduler_enabled},
    }
    degraded_reasons: list[str] = []
    if database.get("status") != "ok":
        degraded_reasons.append("database_unavailable_or_schema_missing")
    if llm.get("status") != "configured":
        degraded_reasons.append("llm_not_configured")
    if configuration.get("status") != "ok":
        degraded_reasons.append("configuration_invalid")
    if news.get("state") == "unconfigured":
        degraded_reasons.append("external_news_search_unconfigured")
    elif news.get("state") == "unverified":
        degraded_reasons.append("external_news_search_unverified")
    elif news.get("state") == "error":
        degraded_reasons.append("external_news_search_failed")
    if scheduler_enabled and scheduler is None:
        degraded_reasons.append("scheduler_not_running")
    startup_errors = list(_RUNTIME_STATE.get("startupErrors") or [])
    if startup_errors:
        degraded_reasons.extend(f"startup:{item}" for item in startup_errors)
    database_ready = database.get("status") == "ok"
    snapshot_ready = bool(snapshot.get("available"))
    core_data_ready = database_ready or snapshot_ready
    if not database_ready and snapshot_ready:
        degraded_reasons.append("database_unavailable_using_local_snapshot")
    if snapshot.get("warningLevel") in {"warning", "critical", "unknown"}:
        degraded_reasons.append("local_snapshot_stale")
    if snapshot.get("calculationVersionStatus") not in {None, "current"}:
        degraded_reasons.append("local_snapshot_calculation_version_stale")
    overall = "ok" if database_ready and not degraded_reasons else "degraded" if core_data_ready else "unavailable"
    mode = (
        "agent" if database_ready and llm.get("status") == "configured"
        else "database-only" if database_ready
        else "snapshot-read-only" if snapshot_ready
        else "unavailable"
    )
    return {
        "status": overall,
        "checks": checks,
        "degradedReasons": list(dict.fromkeys(degraded_reasons)),
        "checkedAt": datetime.now(timezone.utc).isoformat(),
        "startedAt": _RUNTIME_STATE.get("startedAt"),
        "agent_available": database_ready and llm.get("status") == "configured",
        "mode": mode,
        # Keep the original booleans for older clients while making their
        # meaning explicit: they now reflect the real probe, not env presence.
        "database": database_ready,
        "snapshot": snapshot_ready,
        "coreDataAvailable": core_data_ready,
        "llm": llm.get("status") == "configured",
    }


@app.get("/api/health/live")
async def health_live():
    return {
        "status": "ok",
        "checks": {"process": {"status": "ok"}},
        "degradedReasons": [],
        "checkedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/health")
async def health():
    return await asyncio.to_thread(_probe_runtime)


@app.get("/api/health/ready")
async def health_ready():
    payload = await asyncio.to_thread(_probe_runtime)
    if not payload.get("coreDataAvailable"):
        return JSONResponse(status_code=503, content=payload)
    return payload


def _data_status_payload() -> dict[str, Any]:
    database = _probe_database()
    try:
        snapshot = load_current_snapshot()
        snapshot_fields = _snapshot_age_fields(snapshot) if snapshot else {}
        snapshot_status = {
            "status": "ok" if snapshot and snapshot_fields.get("calculationVersionStatus") == "current" else "stale" if snapshot else "missing",
            "available": bool(snapshot),
            **snapshot_fields,
            "responseCount": snapshot.get("responseCount") if snapshot else 0,
        }
    except SnapshotError as exc:
        snapshot = None
        snapshot_status = {"status": "error", "available": False, "errorType": type(exc).__name__}
    publication = read_publication_state() or {}
    runtime_status = read_runtime_status() or {}
    backup_directory = backups_root()
    backups = sorted(
        [path for path in backup_directory.glob("*.sql.gz") if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    ) if backup_directory.exists() else []
    safe_runtime = {
        key: runtime_status.get(key)
        for key in (
            "status", "publicationRunId", "lastSuccessAt", "lastFailureAt", "lastFailureCode",
            "nextRunAt", "snapshotId", "updatedAt",
        )
        if key in runtime_status
    }
    next_run_at = runtime_status.get("nextRunAt")
    if not next_run_at:
        # Windows Task Scheduler uses the machine's local clock.  The project
        # contract is Beijing time, so expose the next expected run even
        # before the first maintenance command has written latest.json.
        try:
            from zoneinfo import ZoneInfo

            local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
            next_run = local_now.replace(hour=3, minute=30, second=0, microsecond=0)
            if next_run <= local_now:
                next_run += timedelta(days=1)
            next_run_at = next_run.astimezone(timezone.utc).isoformat()
        except Exception:
            next_run_at = None
    return {
        "status": "publishing" if publication.get("status") == "publishing" else "ready" if database.get("status") == "ok" else "degraded" if snapshot_status.get("available") else "unavailable",
        "mode": "live" if database.get("status") == "ok" else "snapshot-read-only" if snapshot_status.get("available") else "unavailable",
        "database": {
            "status": database.get("status"),
            "schemaReady": database.get("schemaReady"),
            "latencyMs": database.get("latencyMs"),
        },
        "currentSnapshot": snapshot_status,
        "publication": {
            "status": publication.get("status", "idle"),
            "runId": publication.get("runId"),
            "startedAt": publication.get("startedAt"),
            "heartbeatAt": publication.get("heartbeatAt"),
        },
        "latestRun": safe_runtime,
        "nextRunAt": next_run_at,
        "backups": {
            "count": len(backups),
            "latestName": backups[0].name if backups else None,
            "retention": "30d_or_12_successful_runs",
        },
        "checkedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/data/status")
async def data_status():
    return await asyncio.to_thread(_data_status_payload)


@app.get("/api/news/sources")
async def news_sources():
    """Return the curated news-source catalog used by the 2D map."""
    return {
        "version": "news-sources-3",
        "categories": [
            {"id": "official", "label": "官方机构"},
            {"id": "media", "label": "财经媒体"},
            {"id": "industry", "label": "行业机构"},
        ],
        "sources": news_source_catalog(),
    }


@app.get("/api/news/providers")
async def news_providers():
    """Return provider capabilities without exposing any credential value."""
    return {
        "version": "news-providers-1",
        "paidDailyLimitDefault": 20,
        "providers": news_provider_catalog(),
    }


@app.get("/api/news/translation/status")
async def news_translation_status():
    """Return translation availability without exposing provider credentials."""
    return await asyncio.to_thread(lambda: get_news_translation_service().status())


@app.post("/api/news/translate")
async def news_translate(payload: dict = Body(default={})):
    """Translate one normalized news card into simplified Chinese on demand."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="翻译请求格式无效")
    if any(
        field in payload and payload.get(field) is not None and not isinstance(payload.get(field), str)
        for field in ("title", "summary")
    ):
        raise HTTPException(status_code=422, detail="标题和摘要必须是文本")
    try:
        return await asyncio.to_thread(
            lambda: get_news_translation_service().translate(
                title=payload.get("title"),
                summary=payload.get("summary"),
            ),
        )
    except TranslationInputTooLong as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TranslationNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except TranslationRateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except TranslationUpstreamError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _news_provider_detail(provider_id: str) -> dict[str, Any]:
    provider_id = str(provider_id or "").strip().lower()
    catalog = news_provider_catalog()
    for provider in catalog:
        if provider.get("id") == provider_id:
            return provider
    raise HTTPException(status_code=404, detail="资讯供应商不存在")


@app.put("/api/news/providers/{provider_id}/credential")
async def set_news_provider_credential(provider_id: str, payload: dict = Body(default={})):
    """Store an API key in the OS credential manager, never in app storage."""
    if provider_id not in {"tavily", "gnews"}:
        raise HTTPException(status_code=400, detail="该资讯供应商不需要 API 密钥或暂不支持")
    value = payload.get("apiKey") if isinstance(payload, dict) else None
    try:
        await asyncio.to_thread(get_news_provider_store().set_credential, provider_id, value)
        get_news_service().reload_provider_credentials()
    except CredentialStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "configured", "provider": _news_provider_detail(provider_id)}


@app.delete("/api/news/providers/{provider_id}/credential")
async def delete_news_provider_credential(provider_id: str):
    if provider_id not in {"tavily", "gnews"}:
        raise HTTPException(status_code=400, detail="该资讯供应商不需要 API 密钥或暂不支持")
    try:
        await asyncio.to_thread(get_news_provider_store().delete_credential, provider_id)
        get_news_service().reload_provider_credentials()
    except CredentialStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"status": "deleted", "provider": _news_provider_detail(provider_id)}


@app.patch("/api/news/providers/{provider_id}/quota")
async def set_news_provider_quota(provider_id: str, payload: dict = Body(default={})):
    if provider_id not in {"tavily", "gnews"}:
        raise HTTPException(status_code=400, detail="只有付费资讯供应商支持日调用上限")
    value = payload.get("dailyLimit") if isinstance(payload, dict) else None
    try:
        await asyncio.to_thread(get_news_provider_store().set_daily_limit, provider_id, value)
    except (ProviderNotSupported, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "updated", "provider": _news_provider_detail(provider_id)}


@app.post("/api/news/providers/{provider_id}/test")
async def test_news_provider(provider_id: str, payload: dict = Body(default={})):
    _news_provider_detail(provider_id)
    rss_feeds = normalize_rss_feeds(payload.get("rssFeeds")) if isinstance(payload, dict) else []
    try:
        result = await asyncio.to_thread(get_news_service().test_provider, provider_id, rss_feeds)
    except CredentialStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - external provider dependent
        logger.warning("news provider test failed: %s", type(exc).__name__)
        return {"status": "error", "providerId": provider_id, "error": type(exc).__name__}
    return result


def _normalize_news_request_filters(
    source_domains: Optional[list[str]],
    keywords: Optional[list[str]],
) -> tuple[set[str] | None, list[str]]:
    # The endpoint is also called directly by the lightweight Python tests;
    # FastAPI leaves a Query object in an omitted default in that case.
    if source_domains is not None and not isinstance(source_domains, (list, tuple, set)):
        source_domains = None
    if keywords is not None and not isinstance(keywords, (list, tuple, set)):
        keywords = None
    try:
        normalized_domains = normalize_source_domains(source_domains)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return normalized_domains, normalize_news_keywords(keywords)


def _normalize_news_request_options(
    provider_ids: Optional[list[str]],
    rss_feed_values: Optional[list[str]],
    paid_trigger: int,
) -> tuple[list[str] | None, list[dict[str, Any]], int]:
    if provider_ids is not None and not isinstance(provider_ids, (list, tuple, set)):
        provider_ids = None
    if rss_feed_values is not None and not isinstance(rss_feed_values, (list, tuple, set)):
        rss_feed_values = None
    if not isinstance(paid_trigger, (int, float, str)) or isinstance(paid_trigger, bool):
        paid_trigger = getattr(paid_trigger, "default", 15)
    parsed_feeds: list[dict[str, Any]] = []
    for value in rss_feed_values or []:
        if isinstance(value, dict):
            parsed = value
        else:
            try:
                parsed = json.loads(str(value))
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if isinstance(parsed, dict):
            parsed_feeds.append(parsed)
    try:
        normalized_trigger = max(1, min(30, int(paid_trigger or 15)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="paid_trigger 必须是 1 到 30 的整数") from exc
    return normalize_provider_ids(provider_ids), normalize_rss_feeds(parsed_feeds), normalized_trigger


def _with_news_word_cloud(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach analysis for the exact window/items returned by the news API."""
    result = dict(payload or {})
    existing = result.get("wordCloud")
    if not isinstance(existing, dict) or not isinstance(existing.get("terms"), list):
        result["wordCloud"] = build_news_word_cloud(result.get("items") or [])
    return result


@app.get("/api/news")
async def news_search(
    commodity: str = Query(default="all"),
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
    bbox: Optional[str] = Query(default=None),
    risk_level: Optional[str] = Query(default=None),
    source_domain: Optional[list[str]] = Query(default=None),
    keyword: Optional[list[str]] = Query(default=None),
    provider: Optional[list[str]] = Query(default=None),
    rss_feed: Optional[list[str]] = Query(default=None),
    paid_trigger: int = Query(default=15, ge=1, le=30),
):
    """Return traceable external news with explicit provider state."""
    source_domains, keywords = _normalize_news_request_filters(source_domain, keyword)
    provider_ids, rss_feeds, paid_trigger = _normalize_news_request_options(provider, rss_feed, paid_trigger)
    try:
        # Source options remain accepted for compatibility. Collection is
        # canonical and global; requests only apply the time/size window.
        if _dashboard_runtime_started():
            payload = await asyncio.to_thread(get_news_runtime().read, days=days, limit=limit)
        else:
            # Direct function callers (including adapter contract tests) have
            # no lifespan/background worker, so preserve the legacy primitive.
            payload = await asyncio.to_thread(
                search_news, commodity=commodity, days=days, limit=limit,
                bbox=bbox, risk_level=risk_level, source_domains=source_domains,
                keywords=keywords, provider_ids=provider_ids, rss_feeds=rss_feeds,
                paid_trigger=paid_trigger,
            )
    except Exception as exc:  # pragma: no cover - provider/network dependent
        logger.warning("news search endpoint failed: %s", type(exc).__name__)
        # Keep the same provider-state shape as the normal NewsSearchService
        # fallback.  Callers can distinguish an unavailable external provider
        # from an empty result without receiving a certificate/HTTP traceback.
        provider_state: dict[str, object] = {
            "selected": "unavailable",
            "lastExternalErrorType": type(exc).__name__,
            "lastExternalErrorProvider": None,
            "lastExternalSuccessAt": None,
        }
        try:
            news_service = get_news_service()
            provider_state.update({
                "selected": "unavailable",
                "lastExternalErrorType": news_service.last_external_error_type or type(exc).__name__,
                "lastExternalErrorProvider": news_service.last_external_error_provider,
                "lastExternalSuccessAt": news_service.last_external_success_at.isoformat() if news_service.last_external_success_at else None,
                "lastExternalAttemptAt": news_service.last_external_attempt_at.isoformat() if news_service.last_external_attempt_at else None,
                "lastExternalProvider": news_service.last_external_provider,
            })
        except Exception:
            # The provider registry itself is optional; the endpoint still
            # returns a stable degraded contract when it cannot be inspected.
            pass
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "provider": "unavailable",
                "degraded": True,
                "warnings": [f"外部检索不可用：{type(exc).__name__}"],
                "items": [],
                "totalCount": 0,
                "clusterCount": 0,
                "locatedCount": 0,
                "locatedClusterCount": 0,
                "unlocatedCount": 0,
                "sourceDomains": sorted(source_domains) if source_domains is not None else None,
                "keywords": keywords,
                "providerState": provider_state,
                "providerRuns": [],
                "wordCloud": empty_word_cloud(),
            },
        )
    return _with_news_word_cloud(payload)


@app.post("/api/news/refresh")
async def news_refresh():
    """Queue collection and immediately return the last-known-good snapshot."""
    runtime = get_news_runtime()
    started = runtime.trigger_refresh(force=True)
    return {"status": "queued" if started else "already_running", "snapshot": runtime.read(days=2, limit=200)}


_NEWS_ANALYSIS_SERVICE: NewsAnalysisService | None = None
_NEWS_ANALYSIS_SERVICE_LOCK = threading.Lock()


def get_news_analysis_service() -> NewsAnalysisService:
    """Create the model-backed service lazily so missing keys never block startup."""
    global _NEWS_ANALYSIS_SERVICE
    with _NEWS_ANALYSIS_SERVICE_LOCK:
        if _NEWS_ANALYSIS_SERVICE is not None:
            return _NEWS_ANALYSIS_SERVICE
        settings = get_report_settings()
        if not settings.deepseek_api_key.strip():
            raise RuntimeError("DEEPSEEK_API_KEY is not configured")
        _NEWS_ANALYSIS_SERVICE = NewsAnalysisService(settings, get_event_store())
        return _NEWS_ANALYSIS_SERVICE


def _read_news_analysis_window(days: int, limit: int) -> list[dict[str, Any]]:
    payload = get_news_runtime().read(days=days, limit=limit)
    return [item for item in (payload.get("items") or []) if isinstance(item, dict)]


@app.get("/api/news/analysis")
async def news_analysis_status(
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
):
    """Return only an exact cached analysis; this read endpoint never invokes AI."""
    items = await asyncio.to_thread(_read_news_analysis_window, days, limit)
    if not items:
        return empty_analysis_response()
    try:
        service = get_news_analysis_service()
    except Exception:
        response = empty_analysis_response("unavailable", "AI 资讯分析未配置，请设置 DEEPSEEK_API_KEY 后重启后端")
        response["documentCount"] = len(items)
        response["inputDocumentCount"] = min(len(items), 16)
        return response
    cached = await asyncio.to_thread(service.cached_response, items, days=days, limit=limit)
    if cached:
        return cached
    response = empty_analysis_response("missing", "当前资讯窗口尚未生成 AI 分析")
    response["documentCount"] = len(items)
    response["inputDocumentCount"] = min(len(items), int(getattr(service, "max_documents", 16)))
    response["model"] = getattr(
        service,
        "analysis_model",
        getattr(getattr(service, "settings", None), "agent_model", None),
    )
    return response


@app.post("/api/news/analysis")
async def generate_news_analysis(
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
    force: bool = Body(default=False, embed=True),
):
    """Generate or reuse analysis for the exact current news window."""
    items = await asyncio.to_thread(_read_news_analysis_window, days, limit)
    if not items:
        return empty_analysis_response()
    try:
        service = get_news_analysis_service()
    except Exception as exc:
        logger.warning("AI news analysis is unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="AI 资讯分析未配置，请设置 DEEPSEEK_API_KEY 后重启后端") from exc
    try:
        return await service.generate(items, days=days, limit=limit, force=force)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="AI 资讯分析超时，请稍后重试") from exc
    except ValueError as exc:
        logger.warning("AI news analysis validation failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="AI 资讯分析结果校验失败，请重试") from exc
    except Exception as exc:  # pragma: no cover - provider/network dependent
        logger.warning("AI news analysis failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="AI 资讯分析生成失败，请稍后重试") from exc


def _news_analysis_sse_event(event: str, payload: dict[str, Any]) -> str:
    """Encode one analysis event without losing Chinese text."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


def _news_analysis_stream_error(exc: BaseException, **diagnostics: Any) -> dict[str, Any]:
    if isinstance(exc, asyncio.TimeoutError):
        payload: dict[str, Any] = {"status": "error", "code": "timeout", "message": "AI 资讯分析超时，请稍后重试"}
    elif isinstance(exc, ValueError):
        payload = {"status": "error", "code": "validation", "message": "AI 资讯分析结果校验失败，请重试"}
    else:
        payload = {"status": "error", "code": "failed", "message": "AI 资讯分析生成失败，请稍后重试"}
    payload.update(diagnostics)
    return payload


async def _empty_news_analysis_stream():
    analysis_id = f"na-{uuid.uuid4().hex[:12]}"
    diagnostics = {
        "phase": "complete",
        "analysisId": analysis_id,
        "elapsedMs": 0,
        "cacheHit": False,
        "documentCount": 0,
        "inputDocumentCount": 0,
        "model": None,
    }
    yield _news_analysis_sse_event("status", {"status": "empty", "message": "当前窗口暂无可分析资讯", **diagnostics})
    yield _news_analysis_sse_event("complete", {"result": empty_analysis_response(), **diagnostics})


_NEWS_ANALYSIS_STREAM_TASKS: set[asyncio.Task[Any]] = set()


async def _stream_news_analysis(
    service: NewsAnalysisService,
    items: list[dict[str, Any]],
    *,
    days: int,
    limit: int,
    force: bool,
):
    """Forward model output as SSE while keeping the final JSON response authoritative."""
    analysis_id = f"na-{uuid.uuid4().hex[:12]}"
    started_at = time.perf_counter()
    subscriber_active = True
    generation_task: asyncio.Task | None = None

    document_count = len(items)
    input_document_count = min(
        document_count,
        int(getattr(service, "max_documents", 16)),
    )
    model = getattr(service, "analysis_model", getattr(getattr(service, "settings", None), "agent_model", None))

    def stream_diagnostics(*, phase: str, cache_hit: bool = False) -> dict[str, Any]:
        return {
            "phase": phase,
            "analysisId": analysis_id,
            "elapsedMs": max(0, round((time.perf_counter() - started_at) * 1000)),
            "cacheHit": bool(cache_hit),
            "documentCount": document_count,
            "inputDocumentCount": input_document_count,
            "model": model,
        }

    try:
        yield _news_analysis_sse_event(
            "status",
            {
                "status": "generating",
                "message": "正在检查分析缓存…",
                **stream_diagnostics(phase="cache_lookup"),
            },
        )
        text_queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue(maxsize=256)
        heartbeat_seconds = getattr(service, "stream_heartbeat_seconds", None)
        if heartbeat_seconds is None:
            heartbeat_seconds = getattr(get_report_settings(), "report_stream_heartbeat_seconds", 3.0)
        try:
            heartbeat_seconds = max(0.01, min(60.0, float(heartbeat_seconds)))
        except (TypeError, ValueError):
            heartbeat_seconds = 3.0

        def enqueue(event_type: str, payload: object) -> None:
            try:
                text_queue.put_nowait((event_type, payload))
                return
            except asyncio.QueueFull:
                if event_type == "token":
                    return
            # Preserve the terminal result/error if a provider emits deltas
            # faster than the browser can consume them.
            try:
                text_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                text_queue.put_nowait((event_type, payload))
            except asyncio.QueueFull:
                return

        async def publish_ai_text(text: str) -> None:
            if subscriber_active and text:
                enqueue("token", str(text))

        async def run_generation() -> None:
            try:
                result = await service.generate(
                    items,
                    days=days,
                    limit=limit,
                    force=force,
                    on_text=publish_ai_text,
                )
                enqueue("result", result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                enqueue("error", exc)

        generation_task = asyncio.create_task(run_generation())
        # Keep the subscriber wrapper alive after an SSE disconnect. The
        # service-level keyed task is independently retained for cache warmup;
        # this reference also lets its completion callback observe failures.
        _NEWS_ANALYSIS_STREAM_TASKS.add(generation_task)
        generation_task.add_done_callback(_NEWS_ANALYSIS_STREAM_TASKS.discard)
        yield _news_analysis_sse_event(
            "status",
            {
                "status": "generating",
                "message": "正在生成 AI 资讯分析",
                **stream_diagnostics(phase="queued"),
            },
        )
        stream_started = False
        while True:
            try:
                event_type, payload = await asyncio.wait_for(
                    text_queue.get(),
                    timeout=heartbeat_seconds,
                )
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue

            if event_type == "token":
                if not stream_started:
                    stream_started = True
                    yield _news_analysis_sse_event(
                        "status",
                        {
                            "status": "generating",
                            "message": "AI 正在输出分析",
                            **stream_diagnostics(phase="streaming"),
                        },
                    )
                yield _news_analysis_sse_event("token", {"text": str(payload)})
                await asyncio.sleep(0)
                continue
            if event_type == "error":
                error = payload if isinstance(payload, BaseException) else RuntimeError("analysis failed")
                yield _news_analysis_sse_event(
                    "error",
                    _news_analysis_stream_error(error, **stream_diagnostics(phase="error")),
                )
                return

            result = payload
            if not isinstance(result, dict):
                yield _news_analysis_sse_event(
                    "error",
                    _news_analysis_stream_error(
                        ValueError("invalid analysis response"),
                        **stream_diagnostics(phase="error"),
                    ),
                )
                return
            cache_hit = bool(result.get("cacheHit"))
            yield _news_analysis_sse_event(
                "status",
                {
                    "status": "cached" if cache_hit else "complete",
                    "message": "已读取分析缓存" if cache_hit else "分析完成，正在整理结果",
                    **stream_diagnostics(phase="complete", cache_hit=cache_hit),
                },
            )
            yield _news_analysis_sse_event(
                "complete",
                {
                    "result": result,
                    **stream_diagnostics(phase="complete", cache_hit=cache_hit),
                },
            )
            return
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # pragma: no cover - disconnect/provider dependent
        logger.exception("Streaming AI news analysis failed: %s", type(exc).__name__)
        yield _news_analysis_sse_event(
            "error",
            _news_analysis_stream_error(exc, **stream_diagnostics(phase="error")),
        )
    finally:
        # Disconnecting this SSE subscriber must not cancel the shared model
        # task. It can continue warming the keyed cache for the next request.
        subscriber_active = False


@app.post("/api/news/analysis/stream")
async def generate_news_analysis_stream(
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
    force: bool = Body(default=False, embed=True),
):
    """Stream AI analysis tokens; the final event contains the validated payload."""
    items = await asyncio.to_thread(_read_news_analysis_window, days, limit)
    if not items:
        return StreamingResponse(
            _empty_news_analysis_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )
    try:
        service = get_news_analysis_service()
    except Exception as exc:
        logger.warning("AI news analysis stream is unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="AI 资讯分析未配置，请设置 DEEPSEEK_API_KEY 后重启后端") from exc
    return StreamingResponse(
        _stream_news_analysis(service, items, days=days, limit=limit, force=force),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _event_source_health() -> list[dict[str, Any]]:
    """Return a stable health row for every configured event source."""
    existing = {row["sourceId"]: row for row in get_event_store().source_health(list(SOURCE_CATALOG))}
    rows: list[dict[str, Any]] = []
    for source_id, spec in SOURCE_CATALOG.items():
        row = existing.get(source_id)
        if row is not None:
            rows.append(row)
            continue
        optional = spec.get("optionalEnv")
        names = optional if isinstance(optional, tuple) else (optional,) if optional else ()
        configured = bool(names and any(os.getenv(name, "").strip() for name in names))
        rows.append({
            "sourceId": source_id,
            "status": "never" if configured or not names else "not_configured",
            "lastAttemptAt": None, "lastSuccessAt": None, "latencyMs": None,
            "candidateCount": 0, "acceptedCount": 0, "consecutiveFailures": 0,
            "circuitOpenUntil": None, "route": spec.get("route"),
            "errorType": None, "errorSummary": None, "freshness": "no_history", "ageSeconds": None,
        })
    return rows


@app.get("/api/events")
async def event_query(
    start: str = Query(default="2021-01-01"),
    end: Optional[str] = Query(default=None),
    source: Optional[list[str]] = Query(default=None),
    event_type: Optional[list[str]] = Query(default=None),
    region: Optional[str] = Query(default=None),
    limit: int = Query(default=500, ge=1, le=5000),
):
    end_value = end or datetime.now(timezone.utc).isoformat()
    try:
        items = await asyncio.wait_for(asyncio.to_thread(
            get_event_store().list_events,
            start=start, end=end_value, source_ids=source, event_types=event_type, region=region, limit=limit,
        ), timeout=1.5)
    except asyncio.TimeoutError:
        items = []
    for item in items:
        item["impactHints"] = infer_event_impacts(item)
    # Event diagnostics should describe event sources only.  News provider
    # health is already exposed by `/api/news`; mixing the two stores here
    # made the event endpoint look as if Bing/RSS were disaster adapters.
    try:
        health = await asyncio.wait_for(asyncio.to_thread(_event_source_health), timeout=0.5)
    except asyncio.TimeoutError:
        health = []
    return {
        "status": "available" if items else "no_history", "items": items,
        # Keep both names during the API transition: `sources` is the legacy
        # shape used by the map layer, while `sourceHealth` is the explicit
        # health contract for the persistent event warehouse.
        "totalCount": len(items), "sources": health, "sourceHealth": health,
        "sourceCatalog": SOURCE_CATALOG,
    }


@app.get("/api/event-insights")
async def event_insights(
    commodity: str = Query(default="corn"),
    metric: str = Query(default="price"),
    start: str = Query(default="2021-01-01"),
    end: Optional[str] = Query(default=None),
    region: Optional[str] = Query(default=None),
    limit: int = Query(default=2000, ge=1, le=5000),
):
    """Return evidence-gated candidate drivers, never unverified causality."""
    end_value = end or datetime.now(timezone.utc).isoformat()
    try:
        records = await asyncio.wait_for(
            asyncio.to_thread(_load_event_metric_records, commodity, metric, start, end_value),
            timeout=1.5,
        )
    except asyncio.TimeoutError:
        records = []
        logger.warning("event insight metric query timed out")
    except Exception as exc:  # event browsing remains available without MySQL
        records = []
        logger.warning("event insight metric query failed: %s", type(exc).__name__)
    anomalies = robust_anomalies(records)
    # Query the historical windows that actually contain anomalies. A latest-N
    # query lets high-volume USGS records hide older 2021--2023 evidence.
    event_windows = merge_anomaly_windows(anomalies)
    try:
        events = await asyncio.wait_for(asyncio.to_thread(
            get_event_store().list_events_for_windows,
            event_windows,
            search_terms=event_search_terms(commodity),
            region=region,
            limit=min(5000, max(500, int(limit))),
            per_source_limit=350,
        ), timeout=1.5)
    except asyncio.TimeoutError:
        events = []
        logger.warning("event insight candidate query timed out")
    explanations = explain_anomalies(events, anomalies, commodity)
    return {
        "status": "available" if explanations else "no_anomalies", "commodity": commodity,
        "metric": metric, "anomalies": explanations, "eventCount": len(events), "candidateEventCount": len(events),
        "recordCount": len(records), "method": {"zScore": 2.0, "mad": 3.5,
        "minimumHistoryForMad": 24, "minimumScore": 0.72, "language": "candidate_driver"},
    }


def _load_event_metric_records(commodity: str, metric: str, start: str, end_value: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with get_session() as session:
        conditions = [
            MaterialRecord.metric_type == metric,
            MaterialRecord.period >= datetime.fromisoformat(start[:10]),
            MaterialRecord.period <= datetime.fromisoformat(end_value[:10]),
        ]
        if commodity not in {"all", ""}:
            conditions.append(MaterialRecord.sub_category == commodity)
        rows = session.exec(select(MaterialRecord).where(*conditions).order_by(MaterialRecord.period)).all()
        for row in rows:
            records.append({
                "recordId": getattr(row, "record_id", None), "period": str(getattr(row, "period", "")),
                "value": getattr(row, "value", None), "unit": getattr(row, "unit", None),
                "source": getattr(row, "source", None),
            })
    return records


@app.get("/api/map/layers/news-event")
async def news_map_layer(
    commodity: str = Query(default="all"),
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
    bbox: Optional[str] = Query(default=None),
    risk_level: Optional[str] = Query(default=None),
    source_domain: Optional[list[str]] = Query(default=None),
    keyword: Optional[list[str]] = Query(default=None),
    provider: Optional[list[str]] = Query(default=None),
    rss_feed: Optional[list[str]] = Query(default=None),
    paid_trigger: int = Query(default=15, ge=1, le=30),
):
    """Expose the news service through the legacy map-layer shape."""
    source_domains, keywords = _normalize_news_request_filters(source_domain, keyword)
    provider_ids, rss_feeds, paid_trigger = _normalize_news_request_options(provider, rss_feed, paid_trigger)
    payload = await news_search(
        commodity=commodity,
        days=days,
        limit=limit,
        bbox=bbox,
        risk_level=risk_level,
        source_domain=sorted(source_domains) if source_domains is not None else None,
        keyword=keywords,
        provider=provider_ids,
        rss_feed=[json.dumps(feed, ensure_ascii=False, separators=(",", ":")) for feed in rss_feeds],
        paid_trigger=paid_trigger,
    )
    if isinstance(payload, JSONResponse):
        return payload
    items = list(payload.get("items") or [])
    return {
        "layerId": "news-event",
        "version": f"news-{payload.get('provider', 'unavailable')}-{payload.get('window', {}).get('end', 'unknown')}",
        "updatedAt": payload.get("window", {}).get("end"),
        "provider": payload.get("provider", "unavailable"),
        # Keep the persistent runtime state visible. Items may be served while
        # one provider is degraded or the snapshot is stale.
        "status": payload.get("status", "available" if items else "empty"),
        "coordinateSystem": "EPSG:4326",
        "filters": {
            # News is deliberately independent from the material selector;
            # only the time window limits its content.
            "commodity": "all",
            "days": days,
            "limit": limit,
            "bbox": None,
            "riskLevel": None,
            "sourceDomains": None,
            "keywords": [],
            "providers": provider_ids,
            "rssFeeds": rss_feeds,
            "paidTrigger": paid_trigger,
        },
        "items": items,
        "totalCount": payload.get("totalCount", len(items)),
        "clusterCount": payload.get("clusterCount", len(items)),
        "locatedCount": payload.get("locatedCount", sum(item.get("lon") is not None and item.get("lat") is not None for item in items)),
        "locatedClusterCount": payload.get("locatedClusterCount", sum(item.get("lon") is not None and item.get("lat") is not None for item in items)),
        "unlocatedCount": payload.get("unlocatedCount", 0),
        "warnings": payload.get("warnings", []),
        "degraded": bool(payload.get("degraded")),
        "providerState": payload.get("providerState", {}),
        "providerRuns": payload.get("providerState", {}).get("runs", []),
        "wordCloud": payload.get("wordCloud") or build_news_word_cloud(items),
    }


@app.get("/api/minerals/catalog")
async def mineral_catalog():
    """Return imported mineral coverage for selectors and data quality hints."""

    try:
        return await asyncio.to_thread(MINERAL_DATA_SERVICE.catalog)
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("mineral catalog read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="矿产数据表暂时不可用") from exc


@app.get("/api/minerals/summary")
async def mineral_summary(
    commodity: str = Query(..., min_length=1, max_length=160),
    year: Optional[int] = Query(default=None, ge=1800, le=2200),
    metric: str = Query(default="production"),
    country: Optional[str] = Query(default=None, max_length=160),
    country_code: Optional[str] = Query(default=None, alias="countryCode", max_length=20),
    unit: Optional[str] = Query(default=None, max_length=160),
    limit: int = Query(default=20, ge=1, le=200),
):
    """Return ranked country values while keeping different units separate."""

    try:
        return await asyncio.to_thread(
            MINERAL_DATA_SERVICE.summary,
            commodity=commodity,
            year=year,
            metric=metric,
            country=country,
            country_code=country_code,
            unit=unit,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("mineral summary read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="矿产数据表暂时不可用") from exc


@app.get("/api/minerals/records")
async def mineral_records(
    commodity: Optional[str] = Query(default=None, max_length=160),
    year: Optional[int] = Query(default=None, ge=1800, le=2200),
    country: Optional[str] = Query(default=None, max_length=160),
    source: Optional[str] = Query(default=None, max_length=255),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
):
    """Return paginated source-linked mineral facts for drill-down tables."""

    try:
        return await asyncio.to_thread(
            MINERAL_DATA_SERVICE.records,
            commodity=commodity,
            year=year,
            country=country,
            source=source,
            offset=offset,
            limit=limit,
        )
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("mineral records read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="矿产数据表暂时不可用") from exc


@app.get("/api/countries/{country_code}/overview")
async def country_overview(
    country_code: str,
    commodity: str = Query(default="corn", min_length=1, max_length=80),
    year: Optional[int] = Query(default=None, ge=1900, le=2200),
    mineral_commodity: Optional[str] = Query(default=None, alias="mineralCommodity", max_length=160),
    mineral_year: Optional[int] = Query(default=None, alias="mineralYear", ge=1800, le=2200),
    news_days: int = Query(default=2, alias="newsDays", ge=1, le=365),
    news_limit: int = Query(default=8, alias="newsLimit", ge=1, le=50),
):
    """Return the independent country overview read model used by the map drawer."""

    try:
        return await asyncio.to_thread(
            COUNTRY_OVERVIEW_SERVICE.overview,
            country_code,
            commodity=commodity,
            year=year,
            mineral_commodity=mineral_commodity,
            mineral_year=mineral_year,
            news_days=news_days,
            news_limit=news_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - defensive service boundary
        logger.exception("country overview failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="国家概览暂时不可用") from exc


@app.get("/api/industry-locations/catalog")
async def industry_locations_catalog():
    """Return coverage and coordinate-quality counts for industrial locations."""

    try:
        return await asyncio.to_thread(INDUSTRY_LOCATION_DATA_SERVICE.catalog)
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("industry location catalog read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="工业地点表暂时不可用") from exc


@app.get("/api/industry-locations")
async def industry_locations(
    commodity: Optional[str] = Query(default=None, max_length=160),
    country: Optional[str] = Query(default=None, max_length=120),
    location_type: Optional[str] = Query(default=None, alias="locationType", max_length=40),
    location_group: Optional[str] = Query(default=None, alias="locationGroup", max_length=16),
    bbox: Optional[str] = Query(default=None),
    include_unmappable: bool = Query(default=False, alias="includeUnmappable"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=1000, ge=1, le=50000),
    top_percent: Optional[float] = Query(default=None, alias="topPercent", ge=0, le=1),
    sampling: Optional[str] = Query(default=None, max_length=16),
    zoom: Optional[float] = Query(default=None, ge=0, le=24),
):
    """Return source-linked mine/area/port points for map and drill-down use."""

    try:
        return await asyncio.to_thread(
            INDUSTRY_LOCATION_DATA_SERVICE.locations,
            commodity=commodity,
            country=country,
            location_type=location_type,
            location_group=location_group,
            bbox=bbox,
            include_unmappable=include_unmappable,
            offset=offset,
            limit=limit,
            top_percent=top_percent,
            sampling=sampling,
            zoom=zoom,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("industry location read failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="工业地点表暂时不可用") from exc


async def _map_layers_live(
    commodity: str = Query(default="corn"),
    year: Optional[int] = Query(default=None, ge=1900, le=2200),
):
    """Return layer definitions and request-specific availability hints."""
    commodity = getattr(commodity, "default", commodity) if commodity is not None else "corn"
    year = getattr(year, "default", year) if year is not None else None
    if year is None:
        year = datetime.now(timezone.utc).year
    return {
        "version": "mysql-map-v1",
        "coordinateSystem": "EPSG:4326",
        "filters": {"commodity": commodity, "year": year},
        "layers": await asyncio.to_thread(MAP_DATA_SERVICE.catalog, commodity=commodity, year=year),
    }


@app.get("/api/map/layers")
async def map_layers(
    commodity: str = Query(default="corn"),
    year: Optional[int] = Query(default=None, ge=1900, le=2200),
):
    commodity_value = getattr(commodity, "default", commodity) if commodity is not None else "corn"
    year_value = getattr(year, "default", year) if year is not None else None
    if year_value is None:
        year_value = datetime.now(timezone.utc).year
    try:
        year_value = int(year_value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="year must be an integer") from exc
    if _publication_in_progress() or _database_circuit_open():
        payload = _read_map_catalog_snapshot(commodity=str(commodity_value or "corn"), year=year_value)
        if payload is not None:
            return payload
        raise _snapshot_failure("snapshot_map_catalog_missing", detail="当前没有完全匹配的地图目录快照")
    try:
        result = await asyncio.wait_for(
            _map_layers_live(commodity=commodity, year=year),
            timeout=_map_api_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("map catalog live read failed: %s", type(exc).__name__)
        _record_database_failure()
        payload = _read_map_catalog_snapshot(commodity=str(commodity_value or "corn"), year=year_value)
        if payload is not None:
            return payload
        if isinstance(exc, HTTPException):
            raise
        raise _snapshot_failure("map_catalog_unavailable", detail="地图目录和本机快照均不可用") from exc


async def _map_layer_live(
    layer_id: str,
    commodity: str = Query(default="corn"),
    year: Optional[int] = Query(default=None, ge=1900, le=2200),
    period: Optional[str] = Query(default=None),
    days: int = Query(default=2, ge=1, le=365),  # legacy news clients
    limit: int = Query(default=120, ge=1, le=200),  # legacy news clients
    country: Optional[str] = Query(default=None),
    province: Optional[str] = Query(default=None),
    bbox: Optional[str] = Query(default=None),
    risk_level: Optional[str] = Query(default=None),
    measure: str = Query(default="quantity"),
    weather_metric: str = Query(default="temperature", alias="weatherMetric"),
    include_route_metrics: bool = Query(default=False, alias="includeRouteMetrics"),
    # Kept as a wire-level compatibility flag. Normal commodities use
    # evidence-backed route endpoints; natural gas uses the bundled
    # official-reference pipeline network and ignores this flag.
    include_unmapped: bool = Query(default=False, alias="includeUnmapped"),
    response: Response = None,
):
    """Return one independently loadable, traceable database map layer."""
    # FastAPI resolves ``Query`` defaults during an HTTP request.  Unwrapping
    # them here also keeps direct calls in smoke tests and local tooling safe.
    def resolved(value, default=None):
        return getattr(value, "default", value) if value is not None else default

    commodity = resolved(commodity, "corn")
    year = resolved(year)
    period = resolved(period)
    country = resolved(country)
    province = resolved(province)
    bbox = resolved(bbox)
    risk_level = resolved(risk_level)
    measure = resolved(measure, "quantity")
    weather_metric = resolved(weather_metric, "temperature")
    include_route_metrics = bool(resolved(include_route_metrics, False))
    include_unmapped = bool(resolved(include_unmapped, False))
    # A route endpoint can move when a warehouse master, city/port provenance,
    # or review status changes. Do not let a browser/proxy reuse a previous
    # country-centre payload after such an import. ``response`` is optional so
    # direct calls in tests and local tooling keep working.
    if response is not None:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Vary"] = "Accept, X-Map-Data-Revision"
    normalized_measure = str(measure or "quantity").strip().casefold()
    if normalized_measure not in {"quantity", "value"}:
        raise HTTPException(status_code=422, detail="measure must be quantity or value")
    measure = normalized_measure
    known_ids = {item["id"] for item in REAL_MAP_LAYER_CATALOG}
    if layer_id not in known_ids or layer_id == "base":
        raise HTTPException(status_code=404, detail=f"unknown map layer: {layer_id}")
    selected_year = year
    if selected_year is None:
        match = re.search(r"\d{4}", str(period or ""))
        selected_year = int(match.group(0)) if match else datetime.now(timezone.utc).year
    else:
        try:
            selected_year = int(selected_year)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="year must be an integer") from exc
    try:
        return await asyncio.to_thread(
            MAP_DATA_SERVICE.get_layer,
            layer_id,
            commodity=commodity,
            year=selected_year,
            country=country,
            province=province,
            bbox=bbox,
            risk_level=risk_level,
            measure=measure,
            include_unmapped=include_unmapped,
            weather_metric=weather_metric,
            include_route_metrics=include_route_metrics,
        )
    except MapLayerUnavailable:
        raise HTTPException(status_code=404, detail=f"map layer is not backed by a real source: {layer_id}")
    except Exception as exc:  # pragma: no cover - database/provider dependent
        logger.exception("database map layer failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="地图数据库暂时不可用") from exc


@app.get("/api/map/layers/{layer_id}")
async def map_layer(
    layer_id: str,
    commodity: str = Query(default="corn"),
    year: Optional[int] = Query(default=None, ge=1900, le=2200),
    period: Optional[str] = Query(default=None),
    days: int = Query(default=2, ge=1, le=365),
    limit: int = Query(default=120, ge=1, le=200),
    country: Optional[str] = Query(default=None),
    province: Optional[str] = Query(default=None),
    bbox: Optional[str] = Query(default=None),
    risk_level: Optional[str] = Query(default=None),
    measure: str = Query(default="quantity"),
    weather_metric: str = Query(default="temperature", alias="weatherMetric"),
    include_route_metrics: bool = Query(default=False, alias="includeRouteMetrics"),
    include_unmapped: bool = Query(default=False, alias="includeUnmapped"),
    response: Response = None,
):
    def resolved(value, default=None):
        return getattr(value, "default", value) if value is not None else default

    commodity_value = resolved(commodity, "corn")
    year_value = resolved(year)
    period_value = resolved(period)
    country_value = resolved(country)
    province_value = resolved(province)
    bbox_value = resolved(bbox)
    risk_value = resolved(risk_level)
    measure_value = str(resolved(measure, "quantity") or "quantity").strip().casefold()
    weather_value = str(resolved(weather_metric, "temperature") or "temperature").strip().casefold()
    include_route_metrics_value = bool(resolved(include_route_metrics, False))
    include_value = bool(resolved(include_unmapped, False))
    known_ids = {item["id"] for item in REAL_MAP_LAYER_CATALOG}
    if layer_id not in known_ids or layer_id == "base":
        raise HTTPException(status_code=404, detail=f"unknown map layer: {layer_id}")
    if measure_value not in {"quantity", "value"}:
        raise HTTPException(status_code=422, detail="measure must be quantity or value")
    if weather_value not in {"temperature", "precipitation"}:
        raise HTTPException(status_code=422, detail="weatherMetric must be temperature or precipitation")
    try:
        selected_year = int(year_value) if year_value is not None else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="year must be an integer") from exc
    if selected_year is None:
        match = re.search(r"\d{4}", str(period_value or ""))
        selected_year = int(match.group(0)) if match else datetime.now(timezone.utc).year
    snapshot_args = {
        "layer_id": layer_id,
        "commodity": str(commodity_value or "corn"),
        "year": selected_year,
        "country": country_value,
        "province": province_value,
        "bbox": bbox_value,
        "risk_level": risk_value,
        "measure": measure_value,
        "weather_metric": weather_value,
        "include_unmapped": include_value,
    }
    is_natural_gas_pipeline = (
        layer_id == "trade-route"
        and str(commodity_value or "").strip().casefold() in {"natural_gas", "天然气"}
    )
    # The natural-gas map is a bundled official-reference infrastructure
    # layer. It must remain available while MySQL is warming, unavailable, or
    # the desktop snapshot is being refreshed; it does not depend on trade
    # records.
    preferred_snapshot = (_publication_in_progress() or _database_circuit_open()) and not is_natural_gas_pipeline
    if preferred_snapshot:
        payload = _read_map_snapshot(**snapshot_args)
        if payload is not None:
            return payload
        raise _snapshot_failure("snapshot_map_missing", detail="当前没有完全匹配的地图快照")
    try:
        result = await asyncio.wait_for(
            _map_layer_live(
                layer_id=layer_id,
                commodity=commodity,
                year=year,
                period=period,
                days=days,
                limit=limit,
                country=country,
                province=province,
                bbox=bbox,
                risk_level=risk_level,
                measure=measure,
                weather_metric=weather_metric,
                include_unmapped=include_unmapped,
                response=response,
                include_route_metrics=include_route_metrics,
            ),
            timeout=_map_api_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        if is_natural_gas_pipeline:
            # Natural gas is a bundled infrastructure reference rather than a
            # database-backed trade layer.  Rebuild it locally so an offline
            # desktop or a stale legacy snapshot can never resurrect the old
            # country-centre/WORLD trade representation.
            try:
                return await asyncio.to_thread(
                    MAP_DATA_SERVICE.get_layer,
                    layer_id,
                    commodity=commodity_value,
                    year=selected_year,
                    country=country_value,
                    province=province_value,
                    bbox=bbox_value,
                    risk_level=risk_value,
                    measure=measure_value,
                    include_unmapped=include_value,
                    weather_metric=weather_value,
                    include_route_metrics=include_route_metrics_value,
                )
            except Exception as fallback_exc:  # pragma: no cover - bundled file failure
                logger.exception("bundled natural-gas pipeline reference failed: %s", type(fallback_exc).__name__)
        payload = _read_map_snapshot(**snapshot_args)
        if payload is not None:
            return payload
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("map live read failed: %s", type(exc).__name__)
        _record_database_failure()
        if is_natural_gas_pipeline:
            try:
                return await asyncio.to_thread(
                    MAP_DATA_SERVICE.get_layer,
                    layer_id,
                    commodity=commodity_value,
                    year=selected_year,
                    country=country_value,
                    province=province_value,
                    bbox=bbox_value,
                    risk_level=risk_value,
                    measure=measure_value,
                    include_unmapped=include_value,
                    weather_metric=weather_value,
                    include_route_metrics=include_route_metrics_value,
                )
            except Exception as fallback_exc:  # pragma: no cover - bundled file failure
                logger.exception("bundled natural-gas pipeline reference failed: %s", type(fallback_exc).__name__)
        payload = _read_map_snapshot(**snapshot_args)
        if payload is not None:
            return payload
        raise _snapshot_failure("map_unavailable", detail="地图实时数据和本机快照均不可用") from exc


async def _dashboard_chart_bundle_live(
    commodity: str = Query(default="corn"),
    period: str = Query(default="month"),
    ids: Optional[str] = Query(default=None),
    refresh: bool = Query(default=False),
    scope: Optional[str] = Query(default=None),
):
    """Return one current-frequency bundle containing every year window."""
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", "corn")
    commodity_value = str(commodity_value or "corn").strip() or "corn"
    ids_value = ids if isinstance(ids, str) else getattr(ids, "default", None)
    chart_ids = [item.strip().upper() for item in ids_value.split(",") if item.strip()] if ids_value else list(CHART_IDS)
    chart_ids = [item for item in chart_ids if item in CHART_IDS] or list(CHART_IDS)
    period_value = period if isinstance(period, str) else getattr(period, "default", "month")
    period_value = period_value if period_value in {"month", "quarter", "year"} else "month"
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    refresh_requested = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    # The storage key always uses the complete registry.  Visible chart groups
    # are a presentation concern and are sliced from every window below.
    full_ids = list(CHART_IDS)
    key = _dashboard_bundle_key(
        commodity=commodity_value,
        period=period_value,
        chart_ids=full_ids,
        scope=scope_value,
    )
    _maybe_invalidate_dashboard_summary_cache()
    entry = None if refresh_requested else _get_dashboard_bundle_cache(key)
    cache_status = "bundle-memory"
    if entry is None and not refresh_requested:
        summary_started = time.perf_counter()
        entry = _dashboard_bundle_memory_entry(
            commodity=commodity_value,
            period=period_value,
            chart_ids=full_ids,
            scope=scope_value,
        )
        summary_ms = (time.perf_counter() - summary_started) * 1000
        if entry is not None:
            cache_status = "bundle-summary"
        else:
            summary_ms = None
    else:
        summary_ms = None

    if entry is not None and not refresh_requested:
        fresh_ttl = _dashboard_cache_float("CHART_RESPONSE_FRESH_TTL", 300.0)
        age = max(0.0, (datetime.now(timezone.utc) - entry["generated_at"]).total_seconds())
        if age <= fresh_ttl:
            _record_dashboard_metrics(
                cache_status=cache_status,
                timings={"bundle_db": summary_ms} if summary_ms is not None else None,
            )
            return _dashboard_bundle_response_view(
                entry,
                status=cache_status,
                refreshing=False,
                chart_ids=chart_ids,
            )
        # Keep serving the previous complete bundle while exactly one rebuild
        # updates it in the background.  A year switch never reaches this path
        # because it only selects a window from the already loaded payload.
        task = asyncio.create_task(_build_dashboard_bundle_cache_entry(
            key,
            commodity=commodity_value,
            period=period_value,
            chart_ids=full_ids,
            scope=scope_value,
            force=True,
        ))
        _record_dashboard_metrics(cache_status="bundle-stale")
        return _dashboard_bundle_response_view(
            entry,
            status="bundle-stale",
            refreshing=not task.done(),
            chart_ids=chart_ids,
        )

    entry, timings = await _build_dashboard_bundle_cache_entry(
        key,
        commodity=commodity_value,
        period=period_value,
        chart_ids=full_ids,
        scope=scope_value,
        force=refresh_requested,
    )
    _record_dashboard_metrics(
        cache_status="bundle-refreshed" if refresh_requested else "bundle-built",
        timings=timings,
    )
    return _dashboard_bundle_response_view(
        entry,
        status="bundle-refreshed" if refresh_requested else "bundle-built",
        refreshing=False,
        chart_ids=chart_ids,
    )


async def _dashboard_charts_live(
    commodity: str = Query(default="corn"),
    year: Optional[str] = Query(default=None),
    period: str = Query(default="month"),
    ids: Optional[str] = Query(default=None),
    refresh: bool = Query(default=False),
    trace: str = Query(default="summary"),
    scope: Optional[str] = Query(default=None),
):
    """Return a cached chart snapshot and revalidate it against MySQL.

    This endpoint is intentionally database-only.  Upstream providers are
    populated by the manual backfill command and are never called while a
    user is waiting for a page response.  ``refresh=true`` bypasses the
    process cache but still performs a database-only rebuild.
    """
    global _DASHBOARD_SUMMARY_REVISION, _DASHBOARD_SUMMARY_REVISION_CHECKED_AT
    # Calling the endpoint function directly in tests/tools leaves FastAPI's
    # ``Query(False)`` sentinel in the parameter.  Normalize it so that only a
    # real query-string ``true`` enables the synchronous force-refresh path.
    refresh_requested = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    selected_year, overview = _resolve_dashboard_year(year)
    numeric_year = chart_current_year() if overview else int(selected_year)
    if not overview and numeric_year < chart_history_start_year():
        raise HTTPException(
            status_code=422,
            detail=f"图表历史数据从 {chart_history_start_year()} 年开始",
        )
    ids_value = ids if isinstance(ids, str) else getattr(ids, "default", None)
    period_value = period if isinstance(period, str) else getattr(period, "default", "month")
    period_value = period_value if period_value in {"month", "quarter", "year"} else "month"
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    trace_value = trace if isinstance(trace, str) else getattr(trace, "default", "summary")
    trace_mode = trace_value if trace_value in {"summary", "full"} else "summary"
    chart_ids = [item.strip().upper() for item in ids_value.split(",") if item.strip()] if ids_value else list(CHART_IDS)
    chart_ids = [item for item in chart_ids if item in CHART_IDS] or list(CHART_IDS)
    cache_year = "all" if overview else numeric_year
    key = _dashboard_cache_key(
        commodity=commodity,
        year=cache_year,
        period=period_value,
        chart_ids=chart_ids,
        scope=scope_value,
    )
    _maybe_invalidate_dashboard_summary_cache()

    if refresh_requested:
        # An explicit refresh updates the durable summary batch first.  If
        # the optional summary table is unavailable, retain the historical
        # database-only refresh behaviour below.
        if not overview and _dashboard_summary_enabled() and _dashboard_runtime_started():
            try:
                summary_build_started = time.perf_counter()
                await asyncio.to_thread(
                    rebuild_dashboard_summaries,
                    schema_version=_DASHBOARD_PAYLOAD_SCHEMA_VERSION,
                    commodities=[commodity],
                    from_year=selected_year,
                    to_year=selected_year,
                    concurrency=1,
                )
                summary_build_ms = (time.perf_counter() - summary_build_started) * 1000
                _DASHBOARD_RESPONSE_CACHE.clear()
                _DASHBOARD_TRACE_CACHE.clear()
                _DASHBOARD_SUMMARY_REVISION_CHECKED_AT = 0.0
                summary_entry = _dashboard_summary_memory_entry(
                    commodity=commodity,
                    year=numeric_year,
                    period=period_value,
                    scope=scope_value,
                )
                if summary_entry is not None:
                    # The synchronous rebuild just committed the new batch;
                    # advance the local watermark with it so the very next
                    # request can use summary-memory instead of needlessly
                    # clearing the freshly primed entry once more.
                    if isinstance(summary_entry.get("generated_at"), datetime):
                        _DASHBOARD_SUMMARY_REVISION = summary_entry["generated_at"]
                    _DASHBOARD_SUMMARY_REVISION_CHECKED_AT = time.monotonic()
                    entry = _subset_dashboard_cache_entry(summary_entry, chart_ids)
                    _record_dashboard_metrics(
                        cache_status="summary-refreshed",
                        timings={"summary_build": summary_build_ms},
                    )
                    return await _dashboard_response_view(
                        entry,
                        status="summary-refreshed",
                        refreshing=False,
                        trace_mode=trace_mode,
                        commodity=commodity,
                        year=numeric_year,
                        period=period_value,
                        chart_ids=chart_ids,
                        scope=scope_value,
                    )
            except Exception as exc:  # pragma: no cover - database dependent
                _log_database_exception(
                    "dashboard summary refresh unavailable",
                    exc,
                    commodity=commodity,
                    year=numeric_year,
                    period=period_value,
                )
        task = _schedule_dashboard_refresh(
            key,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )
        if task is not None:
            await task
        entry = _get_dashboard_cache(key)
        if entry:
            _record_dashboard_metrics(cache_status="refreshed")
            return await _dashboard_response_view(
                entry,
                status="refreshed",
                refreshing=False,
                trace_mode=trace_mode,
                commodity=commodity,
                year=cache_year,
                period=period_value,
                chart_ids=chart_ids,
                scope=scope_value,
            )

        # External fetching may be disabled in local/test deployments.  Keep
        # the force-refresh endpoint useful by falling back to a DB snapshot.
        entry, timings = await _build_dashboard_cache_entry(
            key,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )
        _record_dashboard_metrics(cache_status="refreshed", timings=timings)
        return await _dashboard_response_view(
            entry,
            status="refreshed",
            refreshing=False,
            trace_mode=trace_mode,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )

    entry = _get_dashboard_cache(key)
    cache_scope = "summary-memory" if entry and entry.get("cache_origin") == "summary" else "exact"
    if entry is None:
        shared_entry = _get_dashboard_superset_cache(
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )
        if shared_entry is not None:
            entry = _subset_dashboard_cache_entry(shared_entry, chart_ids)
            cache_scope = "summary-memory" if shared_entry.get("cache_origin") == "summary" else "shared"
    if entry is None and not overview:
        summary_query_started = time.perf_counter()
        summary_entry = _dashboard_summary_memory_entry(
            commodity=commodity,
            year=numeric_year,
            period=period_value,
            scope=scope_value,
        )
        summary_query_ms = (time.perf_counter() - summary_query_started) * 1000
        if summary_entry is not None:
            entry = _subset_dashboard_cache_entry(summary_entry, chart_ids)
            cache_scope = "summary-db"
        else:
            summary_query_ms = None
    if entry:
        if cache_scope in {"summary-memory", "summary-db"}:
            _record_dashboard_metrics(
                cache_status=cache_scope,
                timings={"summary_db": summary_query_ms} if cache_scope == "summary-db" and summary_query_ms is not None else None,
            )
            return await _dashboard_response_view(
                entry,
                status=cache_scope,
                refreshing=False,
                trace_mode=trace_mode,
                commodity=commodity,
                year=cache_year,
                period=period_value,
                chart_ids=chart_ids,
                scope=scope_value,
            )
        fresh_ttl = _dashboard_cache_float("CHART_RESPONSE_FRESH_TTL", 300.0)
        age = max(0.0, (datetime.now(timezone.utc) - entry["generated_at"]).total_seconds())
        if age <= fresh_ttl:
            _record_dashboard_metrics(cache_status="shared" if cache_scope == "shared" else "fresh")
            return await _dashboard_response_view(
                entry,
                status="shared" if cache_scope == "shared" else "fresh",
                refreshing=False,
                trace_mode=trace_mode,
                commodity=commodity,
                year=cache_year,
                period=period_value,
                chart_ids=chart_ids,
                scope=scope_value,
            )
        task = _schedule_dashboard_refresh(
            key,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )
        _record_dashboard_metrics(cache_status="stale" if cache_scope == "exact" else "shared-stale")
        return await _dashboard_response_view(
            entry,
            status="stale" if cache_scope == "exact" else "shared-stale",
            refreshing=bool(task and not task.done()),
            trace_mode=trace_mode,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=chart_ids,
            scope=scope_value,
        )

    # A cold request is database-only.  A successful result is cached so the
    # next page paint can return without rebuilding all chart calculations.
    entry, timings = await _build_dashboard_cache_entry(
        key,
        commodity=commodity,
        year=cache_year,
        period=period_value,
        chart_ids=chart_ids,
        scope=scope_value,
    )
    # The request has already performed the complete database build. Starting
    # a second identical background build here used to double the cold-switch
    # cost and competed with the next user selection.
    summary_task = None if overview or scope_value else _schedule_dashboard_summary_rebuild(
        commodity=commodity,
        year=numeric_year,
    )
    fallback_status = "summary-fallback" if summary_task is not None else "miss"
    _record_dashboard_metrics(cache_status=fallback_status, timings=timings)
    return await _dashboard_response_view(
        entry,
        status=fallback_status,
        refreshing=False,
        trace_mode=trace_mode,
        commodity=commodity,
        year=cache_year,
        period=period_value,
        chart_ids=chart_ids,
        scope=scope_value,
    )


@app.get("/api/dashboard/charts/bundle")
async def dashboard_chart_bundle(
    commodity: str = Query(default="corn"),
    period: str = Query(default="month"),
    ids: Optional[str] = Query(default=None),
    scope: Optional[str] = Query(default=None),
    refresh: bool = Query(default=False),
):
    """Serve one all-years compact bundle for the selected commodity/frequency."""
    request_values = _normalize_snapshot_bundle_request(
        commodity=commodity,
        period=period,
        ids=ids,
        scope=scope,
    )
    preferred_snapshot = _publication_in_progress() or _database_circuit_open()
    if preferred_snapshot:
        snapshot_payload = _read_bundle_snapshot(**request_values)
        if snapshot_payload is not None:
            _record_dashboard_metrics(cache_status="disk-snapshot")
            return snapshot_payload
        raise _snapshot_failure(
            "snapshot_bundle_missing",
            detail="当前发布或数据库故障期间没有完全匹配的本机图表 bundle 快照",
        )
    try:
        result = await asyncio.wait_for(
            _dashboard_chart_bundle_live(
                commodity=commodity,
                period=period,
                ids=ids,
                refresh=refresh,
                scope=scope,
            ),
            timeout=_dashboard_chart_timeout(),
        )
        if not _bundle_has_usable_live_data(result):
            _record_database_failure()
            snapshot_payload = _read_bundle_snapshot(**request_values)
            if snapshot_payload is not None:
                return snapshot_payload
        _record_database_success()
        return _decorate_live_bundle_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        snapshot_payload = _read_bundle_snapshot(**request_values)
        if snapshot_payload is not None:
            return snapshot_payload
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        _log_database_exception(
            "dashboard bundle live read failed",
            exc,
            commodity=request_values["commodity"],
            period=request_values["period"],
            chartIds=request_values["chart_ids"],
            scope=request_values["scope"],
        )
        _record_database_failure()
        snapshot_payload = _read_bundle_snapshot(**request_values)
        if snapshot_payload is not None:
            return snapshot_payload
        raise _snapshot_failure("dashboard_bundle_unavailable", detail="图表全年摘要和本机快照均不可用") from exc


@app.get("/api/dashboard/charts")
async def dashboard_charts(
    commodity: str = Query(default="corn"),
    year: Optional[str] = Query(default=None),
    period: str = Query(default="month"),
    ids: Optional[str] = Query(default=None),
    refresh: bool = Query(default=False),
    trace: str = Query(default="summary"),
    scope: Optional[str] = Query(default=None),
):
    """Serve live data, or the exact local snapshot during a DB outage."""
    request_values = _normalize_snapshot_chart_request(
        commodity=commodity,
        year=year,
        period=period,
        ids=ids,
        scope=scope,
    )
    preferred_snapshot = _publication_in_progress() or _database_circuit_open()
    if preferred_snapshot:
        snapshot_payload = _read_chart_snapshot(**request_values)
        if snapshot_payload is not None:
            _record_dashboard_metrics(cache_status="disk-snapshot")
            return snapshot_payload
        raise _snapshot_failure(
            "snapshot_key_missing",
            detail="当前发布或数据库故障期间没有完全匹配的本机图表快照",
        )
    try:
        result = await asyncio.wait_for(
            _dashboard_charts_live(
                commodity=commodity,
                year=year,
                period=period,
                ids=ids,
                refresh=refresh,
                trace=trace,
                scope=scope,
            ),
            timeout=_dashboard_chart_timeout(),
        )
        if isinstance(result, dict) and str(result.get("status") or "").lower() in {"unavailable", "error"}:
            _record_database_failure()
            snapshot_payload = _read_chart_snapshot(**request_values)
            if snapshot_payload is not None:
                return snapshot_payload
        else:
            _record_database_success()
        return _decorate_live_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        snapshot_payload = _read_chart_snapshot(**request_values)
        if snapshot_payload is not None:
            return snapshot_payload
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        _log_database_exception(
            "dashboard live read failed",
            exc,
            commodity=request_values["commodity"],
            year=request_values["year"],
            period=request_values["period"],
            chartIds=request_values["chart_ids"],
            scope=request_values["scope"],
        )
        _record_database_failure()
        snapshot_payload = _read_chart_snapshot(**request_values)
        if snapshot_payload is not None:
            return snapshot_payload
        raise _snapshot_failure("dashboard_unavailable", detail="图表实时数据和本机快照均不可用") from exc


async def _dashboard_chart_trace_live(
    chart_id: str,
    commodity: str = Query(default="corn"),
    year: Optional[str] = Query(default=None),
    period: str = Query(default="month"),
    scope: Optional[str] = Query(default=None),
):
    selected_chart_id = str(chart_id or "").strip().upper()
    if selected_chart_id not in CHART_IDS:
        raise HTTPException(status_code=404, detail="未知图表")
    selected_year, overview = _resolve_dashboard_year(year)
    numeric_year = chart_current_year() if overview else int(selected_year)
    cache_year = "all" if overview else numeric_year
    if not overview and numeric_year < chart_history_start_year():
        raise HTTPException(
            status_code=422,
            detail=f"图表历史数据从 {chart_history_start_year()} 年开始",
        )
    period_value = period if isinstance(period, str) else getattr(period, "default", "month")
    period_value = period_value if period_value in {"month", "quarter", "year"} else "month"
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    trace_key = _dashboard_trace_key(
        commodity=commodity,
        year=cache_year,
        period=period_value,
        chart_id=selected_chart_id,
        scope=scope_value,
    )
    trace_entry = _get_dashboard_trace(trace_key)
    cache_status = "fresh"
    timings: dict[str, float] = {}
    if trace_entry is None:
        response_key = _dashboard_cache_key(
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=[selected_chart_id],
            scope=scope_value,
        )
        _entry, timings = await _build_dashboard_cache_entry(
            response_key,
            commodity=commodity,
            year=cache_year,
            period=period_value,
            chart_ids=[selected_chart_id],
            scope=scope_value,
        )
        trace_entry = _get_dashboard_trace(trace_key)
        cache_status = "miss"
    _record_dashboard_metrics(cache_status=cache_status, timings=timings)
    payload = dict(trace_entry.get("payload", {}) if trace_entry else {
        "schemaVersion": 3,
        "chartId": selected_chart_id,
        "query": {"commodity": commodity, "year": cache_year, "period": period_value, "scope": scope_value},
        "sources": [],
        "sourceRecordIds": [],
        "evidenceIds": [],
    })
    generated_at = trace_entry.get("generated_at") if trace_entry else datetime.now(timezone.utc)
    payload["cache"] = {"status": cache_status, "generatedAt": generated_at.isoformat()}
    return payload


@app.get("/api/dashboard/charts/{chart_id}/trace")
async def dashboard_chart_trace(
    chart_id: str,
    commodity: str = Query(default="corn"),
    year: Optional[str] = Query(default=None),
    period: str = Query(default="month"),
    scope: Optional[str] = Query(default=None),
):
    selected_chart_id = str(chart_id or "").strip().upper()
    if selected_chart_id not in CHART_IDS:
        raise HTTPException(status_code=404, detail="未知图表")
    request_values = _normalize_snapshot_chart_request(
        commodity=commodity,
        year=year,
        period=period,
        ids=selected_chart_id,
        scope=scope,
    )
    preferred_snapshot = _publication_in_progress() or _database_circuit_open()
    if preferred_snapshot:
        payload = _read_trace_snapshot(
            commodity=request_values["commodity"],
            year=request_values["year"],
            period=request_values["period"],
            chart_id=selected_chart_id,
            scope=request_values["scope"],
        )
        if payload is not None:
            return payload
        raise _snapshot_failure("snapshot_trace_missing", detail="当前没有完全匹配的图表溯源快照")
    try:
        result = await asyncio.wait_for(
            _dashboard_chart_trace_live(
                chart_id=chart_id,
                commodity=commodity,
                year=year,
                period=period,
                scope=scope,
            ),
            timeout=_dashboard_chart_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        payload = _read_trace_snapshot(
            commodity=request_values["commodity"],
            year=request_values["year"],
            period=request_values["period"],
            chart_id=selected_chart_id,
            scope=request_values["scope"],
        )
        if payload is not None:
            return payload
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("dashboard trace live read failed: %s", type(exc).__name__)
        _record_database_failure()
        payload = _read_trace_snapshot(
            commodity=request_values["commodity"],
            year=request_values["year"],
            period=request_values["period"],
            chart_id=selected_chart_id,
            scope=request_values["scope"],
        )
        if payload is not None:
            return payload
        raise _snapshot_failure("trace_unavailable", detail="图表溯源和本机快照均不可用") from exc


def _dashboard_record_scope(chart_id: str, commodity: str) -> tuple[list[str], list[str]]:
    """Resolve the immutable database scope for a chart detail request."""
    selected_commodity = str(commodity or "").strip().lower()
    if selected_commodity not in ALL_COMMODITIES:
        raise HTTPException(status_code=422, detail="未知物资")
    dependencies = CHART_DEPENDENCIES.get(chart_id) or set()
    commodities = sorted(str(item) for item in (dependencies or {selected_commodity}))
    metrics = sorted(str(item) for item in (CHART_METRICS.get(chart_id) or set()))
    return commodities, metrics


def _dashboard_record_value(value):
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _dashboard_record_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_dashboard_record_value(item) for item in value]
    return value


def _dashboard_record_payload(record: MaterialRecord) -> dict:
    return {
        "record_id": record.record_id,
        "category": record.category,
        "sub_category": record.sub_category,
        "region": record.region,
        "metric_type": record.metric_type,
        "value": record.value,
        "unit": record.unit,
        "period": _dashboard_record_value(record.period),
        "source": record.source,
        "source_url": record.source_url,
        "confidence": record.confidence,
        "geo_scale": record.geo_scale,
        "mom_change": record.mom_change,
        "yoy_change": record.yoy_change,
        "fetched_at": _dashboard_record_value(record.fetched_at),
        "raw_metadata": _dashboard_record_value(record.raw_metadata),
        "geo_ref": _dashboard_record_value(record.geo_ref),
    }


def _query_dashboard_records(*, chart_id: str, commodity: str, page: int, page_size: int) -> dict:
    commodities, metrics = _dashboard_record_scope(chart_id, commodity)
    statement_filter = (
        MaterialRecord.sub_category.in_(commodities),
        MaterialRecord.metric_type.in_(metrics),
    )
    with get_session() as session:
        total = int(session.exec(
            select(func.count()).select_from(MaterialRecord).where(*statement_filter)
        ).one())
        source_rows = session.exec(
            select(MaterialRecord.source, MaterialRecord.source_url)
            .where(*statement_filter)
            .where(MaterialRecord.source.is_not(None))
            .distinct()
        ).all()
        rows = session.exec(
            select(MaterialRecord)
            .where(*statement_filter)
            .order_by(MaterialRecord.period.desc(), MaterialRecord.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    source_payload = [
        {
            "name": (row._mapping.get("source") if hasattr(row, "_mapping") else row[0]),
            "url": (row._mapping.get("source_url") if hasattr(row, "_mapping") else row[1]),
        }
        for row in source_rows
        if (row._mapping.get("source") if hasattr(row, "_mapping") else row[0])
    ]
    source_payload.sort(key=lambda item: (str(item["name"]), str(item["url"] or "")))
    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        "schemaVersion": 1,
        "chartId": chart_id,
        "commodities": [
            {"value": item, "label": COMMODITY_LABELS.get(item, item)}
            for item in commodities
        ],
        "metrics": metrics,
        "sources": source_payload,
        "page": page,
        "pageSize": page_size,
        "total": total,
        "totalPages": total_pages,
        "records": [_dashboard_record_payload(row) for row in rows],
    }


async def _dashboard_chart_records_live(
    chart_id: str,
    commodity: str = Query(default="corn"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    selected_chart_id = str(chart_id or "").strip().upper()
    if selected_chart_id not in CHART_IDS:
        raise HTTPException(status_code=404, detail="未知图表")
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", "corn")
    try:
        page_value = max(1, int(page if isinstance(page, int) else getattr(page, "default", 1)))
        page_size_value = min(100, max(1, int(page_size if isinstance(page_size, int) else getattr(page_size, "default", 50))))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="分页参数无效")
    # The detail query is intentionally all-history: year and period are not
    # accepted as inputs and therefore cannot narrow the audit dataset.
    try:
        return await asyncio.to_thread(
            _query_dashboard_records,
            chart_id=selected_chart_id,
            commodity=commodity_value,
            page=page_value,
            page_size=page_size_value,
        )
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("dashboard record query failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="数据库暂不可用") from exc


@app.get("/api/dashboard/charts/{chart_id}/records")
async def dashboard_chart_records(
    chart_id: str,
    commodity: str = Query(default="corn"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    selected_chart_id = str(chart_id or "").strip().upper()
    if selected_chart_id not in CHART_IDS:
        raise HTTPException(status_code=404, detail="未知图表")
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", "corn")
    try:
        page_value = max(1, int(page if isinstance(page, int) else getattr(page, "default", 1)))
        page_size_value = min(100, max(1, int(page_size if isinstance(page_size, int) else getattr(page_size, "default", 50))))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="分页参数无效")
    if _publication_in_progress() or _database_circuit_open():
        payload = _read_records_snapshot(
            chart_id=selected_chart_id,
            commodity=commodity_value,
            page=page_value,
            page_size=page_size_value,
        )
        if payload is not None:
            return payload
        raise _snapshot_failure("snapshot_records_missing", detail="当前没有完全匹配的图表详情记录快照")
    try:
        result = await asyncio.wait_for(
            _dashboard_chart_records_live(
                chart_id=chart_id,
                commodity=commodity,
                page=page,
                page_size=page_size,
            ),
            timeout=_dashboard_chart_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        payload = _read_records_snapshot(
            chart_id=selected_chart_id,
            commodity=commodity_value,
            page=page_value,
            page_size=page_size_value,
        )
        if payload is not None:
            return payload
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("dashboard record live read failed: %s", type(exc).__name__)
        _record_database_failure()
        payload = _read_records_snapshot(
            chart_id=selected_chart_id,
            commodity=commodity_value,
            page=page_value,
            page_size=page_size_value,
        )
        if payload is not None:
            return payload
        raise _snapshot_failure("records_unavailable", detail="图表详情和本机快照均不可用") from exc


async def _dashboard_commodities_live(refresh: bool = Query(default=False)):
    """Return products whose chart metrics have real source coverage."""
    return {
        "items": await asyncio.to_thread(build_commodity_catalog, refresh=refresh),
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/dashboard/commodities")
async def dashboard_commodities(refresh: bool = Query(default=False)):
    refresh_value = refresh if isinstance(refresh, bool) else bool(getattr(refresh, "default", False))
    if _publication_in_progress() or _database_circuit_open():
        payload = _read_catalog_snapshot()
        if payload is not None:
            return payload
        raise _snapshot_failure("snapshot_catalog_missing", detail="当前没有可用的商品目录快照")
    try:
        result = await asyncio.wait_for(
            _dashboard_commodities_live(refresh=refresh_value),
            timeout=_dashboard_chart_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("dashboard commodity catalog live read failed: %s", type(exc).__name__)
        _record_database_failure()
        payload = _read_catalog_snapshot()
        if payload is not None:
            return payload
        if isinstance(exc, HTTPException):
            raise
        raise _snapshot_failure("catalog_unavailable", detail="商品目录和本机快照均不可用") from exc


async def _dashboard_coverage_live(
    commodity: Optional[str] = Query(default=None),
    year: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    scope: Optional[str] = Query(default=None),
):
    """Return chart-level coverage without contacting upstream providers."""
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", None)
    year_value, _overview = _resolve_dashboard_year(year)
    period_value = period if isinstance(period, str) else getattr(period, "default", None)
    periods = [period_value] if period_value in {"month", "quarter", "year"} else None
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    return await asyncio.to_thread(
        build_dashboard_coverage,
        commodity=commodity_value,
        year=year_value,
        periods=periods,
        scope=scope_value,
    )


@app.get("/api/dashboard/coverage")
async def dashboard_coverage(
    commodity: Optional[str] = Query(default=None),
    year: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    scope: Optional[str] = Query(default=None),
):
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", None)
    year_value, overview = _resolve_dashboard_year(year)
    period_value = period if isinstance(period, str) else getattr(period, "default", None)
    periods = [period_value] if period_value in {"month", "quarter", "year"} else None
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    if (_publication_in_progress() or _database_circuit_open()) and commodity_value:
        selected_period = period_value if period_value in {"month", "quarter", "year"} else "month"
        snapshot_payload = _read_chart_snapshot(
            commodity=commodity_value,
            year="all" if overview else int(year_value),
            period=selected_period,
            chart_ids=list(CHART_IDS),
            scope=scope_value,
        )
        if snapshot_payload is not None:
            return {
                "generatedAt": snapshot_payload.get("snapshotGeneratedAt") or datetime.now(timezone.utc).isoformat(),
                "year": "all" if overview else int(year_value),
                "items": _coverage_from_chart_payload(snapshot_payload).get("items", []),
                **{key: snapshot_payload.get(key) for key in ("dataMode", "snapshotId", "snapshotGeneratedAt", "snapshotAgeSeconds", "warningLevel") if key in snapshot_payload},
            }
        raise _snapshot_failure("snapshot_coverage_missing", detail="当前没有完全匹配的图表覆盖快照")
    try:
        result = await asyncio.wait_for(
            _dashboard_coverage_live(
                commodity=commodity,
                year=year,
                period=period,
                scope=scope,
            ),
            timeout=_dashboard_chart_timeout(),
        )
        _record_database_success()
        return _decorate_live_payload(result)
    except HTTPException as exc:
        if int(exc.status_code or 500) < 500:
            raise
        _record_database_failure()
        if commodity_value:
            selected_period = period_value if period_value in {"month", "quarter", "year"} else "month"
            snapshot_payload = _read_chart_snapshot(
                commodity=commodity_value,
                year="all" if overview else int(year_value),
                period=selected_period,
                chart_ids=list(CHART_IDS),
                scope=scope_value,
            )
            if snapshot_payload is not None:
                return {
                    "generatedAt": snapshot_payload.get("snapshotGeneratedAt") or datetime.now(timezone.utc).isoformat(),
                    "year": "all" if overview else int(year_value),
                    "items": _coverage_from_chart_payload(snapshot_payload).get("items", []),
                    **{key: snapshot_payload.get(key) for key in ("dataMode", "snapshotId", "snapshotGeneratedAt", "snapshotAgeSeconds", "warningLevel") if key in snapshot_payload},
                }
        raise
    except Exception as exc:  # pragma: no cover - depends on configured DB
        logger.warning("dashboard coverage live read failed: %s", type(exc).__name__)
        _record_database_failure()
        if commodity_value:
            selected_period = period_value if period_value in {"month", "quarter", "year"} else "month"
            snapshot_payload = _read_chart_snapshot(
                commodity=commodity_value,
                year="all" if overview else int(year_value),
                period=selected_period,
                chart_ids=list(CHART_IDS),
                scope=scope_value,
            )
            if snapshot_payload is not None:
                return {
                    "generatedAt": snapshot_payload.get("snapshotGeneratedAt") or datetime.now(timezone.utc).isoformat(),
                    "year": "all" if overview else int(year_value),
                    "items": _coverage_from_chart_payload(snapshot_payload).get("items", []),
                    **{key: snapshot_payload.get(key) for key in ("dataMode", "snapshotId", "snapshotGeneratedAt", "snapshotAgeSeconds", "warningLevel") if key in snapshot_payload},
                }
        raise _snapshot_failure("coverage_unavailable", detail="图表覆盖状态和本机快照均不可用") from exc


@app.get("/api/dashboard/readiness")
async def dashboard_readiness(
    commodity: str = Query(default="corn"),
    year: Optional[str] = Query(default=None),
    period: str = Query(default="month"),
    ids: Optional[str] = Query(default=None),
    scope: Optional[str] = Query(default=None),
):
    """Return a compact, page-friendly summary of the selected data window.

    This endpoint never fills missing observations.  It only summarizes the
    same coverage contract exposed by ``/api/dashboard/coverage`` so the UI
    can show a truthful banner without downloading every evidence ID.
    """
    _maybe_invalidate_dashboard_summary_cache()
    commodity_value = commodity if isinstance(commodity, str) else getattr(commodity, "default", "corn")
    year_value, overview = _resolve_dashboard_year(year)
    period_value = period if isinstance(period, str) and period in {"month", "quarter", "year"} else "month"
    scope_value = scope if isinstance(scope, str) else getattr(scope, "default", None)
    scope_value = normalize_scope(scope_value)
    if scope_value and scope_value not in {"US", "China", "global", "crop-region"}:
        raise HTTPException(status_code=422, detail="scope must be US, China, global, or crop-region")
    selected_year = "all" if overview else int(year_value)
    numeric_year = chart_current_year() if overview else int(year_value)
    ids_value = ids if isinstance(ids, str) else getattr(ids, "default", None)
    requested_ids = [item.strip().upper() for item in ids_value.split(",") if item.strip()] if ids_value else []
    requested_ids = [item for item in requested_ids if item in CHART_IDS]
    cache_key = f"{commodity_value}|{selected_year}|{period_value}|{','.join(sorted(set(requested_ids)))}|{scope_value or ''}"
    cached = _DASHBOARD_READINESS_CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] <= _DASHBOARD_READINESS_CACHE_TTL:
        _DASHBOARD_READINESS_CACHE.move_to_end(cache_key)
        return cached[1]
    if cached:
        _DASHBOARD_READINESS_CACHE.pop(cache_key, None)
    coverage = None
    # The visible chart request already carries the exact coverage metadata
    # needed by the status bar. Reuse that compact snapshot instead of
    # rebuilding all 16 chart calculations a second time. When the legacy
    # no-ids form is used, an all-chart cache entry is reused if available;
    # only a genuinely cold legacy call falls back to the compatibility
    # coverage builder below.
    lookup_ids = requested_ids or list(CHART_IDS)
    snapshot_mode = False
    snapshot_details: dict[str, Any] = {}
    chart_key = _dashboard_cache_key(
        commodity=commodity_value,
        year=selected_year,
        period=period_value,
        chart_ids=lookup_ids,
        scope=scope_value,
    )
    chart_entry = None
    if _publication_in_progress() or _database_circuit_open():
        snapshot_payload = _read_chart_snapshot(
            commodity=commodity_value,
            year=selected_year,
            period=period_value,
            chart_ids=lookup_ids,
            scope=scope_value,
        )
        if snapshot_payload is None:
            raise _snapshot_failure("snapshot_readiness_missing", detail="当前没有完全匹配的仪表盘状态快照")
        chart_entry = {
            "key": chart_key,
            "payload": snapshot_payload,
            "generated_at": datetime.now(timezone.utc),
            "cache_origin": "snapshot",
        }
        snapshot_mode = True
        snapshot_details = {
            key: snapshot_payload.get(key)
            for key in ("dataMode", "snapshotId", "snapshotGeneratedAt", "snapshotAgeSeconds", "warningLevel")
            if key in snapshot_payload
        }
    else:
        chart_entry = _get_dashboard_cache(chart_key)
    if chart_entry is None:
        shared_entry = _get_dashboard_superset_cache(
            commodity=commodity_value,
            year=selected_year,
            period=period_value,
            chart_ids=lookup_ids,
            scope=scope_value,
        )
        if shared_entry is not None:
            chart_entry = _subset_dashboard_cache_entry(shared_entry, lookup_ids) if requested_ids else shared_entry
    if chart_entry is None and not overview:
        summary_entry = _dashboard_summary_memory_entry(
            commodity=commodity_value,
            year=numeric_year,
            period=period_value,
            scope=scope_value,
        )
        if summary_entry is not None:
            chart_entry = _subset_dashboard_cache_entry(summary_entry, lookup_ids) if requested_ids else summary_entry
    if chart_entry:
        coverage = {
            "items": [
                {
                    "chartId": chart_id,
                    "coverage": (chart.get("meta") or {}).get("coverage", "unknown"),
                    "qualityStatus": (chart.get("meta") or {}).get("qualityStatus", "valid"),
                    "latestAvailableDate": (chart.get("meta") or {}).get("latestAvailableDate"),
                    "requestedFrequency": (chart.get("meta") or {}).get("requestedFrequency"),
                    "effectiveFrequency": (chart.get("meta") or {}).get("effectiveFrequency"),
                    "fallbackReason": (chart.get("meta") or {}).get("fallbackReason"),
                    "missingMetrics": list((chart.get("meta") or {}).get("missingMetrics") or []),
                    "staleness": (chart.get("meta") or {}).get("staleness"),
                    "metricCoverage": (chart.get("meta") or {}).get("metricCoverage", {}),
                    "sectionCoverage": (chart.get("meta") or {}).get("sectionCoverage", {}),
                    "sources": (chart.get("meta") or {}).get("source", ""),
                    "sourceUrls": list((chart.get("meta") or {}).get("sourceUrls") or []),
                    "geoScope": (chart.get("meta") or {}).get("geoScope", "unknown"),
                    "qualityIssues": list((chart.get("meta") or {}).get("qualityIssues") or []),
                    "scoreVersion": (chart.get("meta") or {}).get("scoreVersion") or ((chart.get("meta") or {}).get("method") or {}).get("scoreVersion"),
                }
                for chart_id, chart in (chart_entry.get("payload", {}).get("charts") or {}).items()
                if isinstance(chart, dict)
            ],
        }
    if coverage is None:
        try:
            coverage = await asyncio.wait_for(
                asyncio.to_thread(
                    build_dashboard_coverage,
                    commodity=commodity_value,
                    year=selected_year,
                    periods=[period_value],
                    scope=scope_value,
                ),
                timeout=_dashboard_chart_timeout(),
            )
        except Exception as exc:  # pragma: no cover - depends on configured DB
            logger.warning("dashboard readiness query failed: %s", type(exc).__name__)
            _record_database_failure()
            snapshot_payload = _read_chart_snapshot(
                commodity=commodity_value,
                year=selected_year,
                period=period_value,
                chart_ids=lookup_ids,
                scope=scope_value,
            )
            if snapshot_payload is None:
                raise _snapshot_failure("readiness_unavailable", detail="仪表盘状态和本机快照均不可用") from exc
            coverage = _coverage_from_chart_payload(snapshot_payload)
            snapshot_mode = True
            snapshot_details = {
                key: snapshot_payload.get(key)
                for key in ("dataMode", "snapshotId", "snapshotGeneratedAt", "snapshotAgeSeconds", "warningLevel")
                if key in snapshot_payload
            }

    source_items = list(coverage.get("items") or []) if isinstance(coverage, dict) else []
    coverage_counts: dict[str, int] = {}
    quality_counts: dict[str, int] = {}
    compact_items: list[dict[str, object]] = []
    latest_dates: list[str] = []
    stale_count = 0
    for item in source_items:
        if not isinstance(item, dict):
            continue
        coverage_name = str(item.get("coverage") or "unknown")
        quality_name = str(item.get("qualityStatus") or "valid")
        coverage_counts[coverage_name] = coverage_counts.get(coverage_name, 0) + 1
        quality_counts[quality_name] = quality_counts.get(quality_name, 0) + 1
        latest = item.get("latestAvailableDate")
        if latest:
            latest_dates.append(str(latest))
        if isinstance(item.get("staleness"), dict) and item["staleness"].get("status") == "stale":
            stale_count += 1
        compact_items.append({
            "chartId": item.get("chartId"),
            "coverage": coverage_name,
            "qualityStatus": quality_name,
            "latestAvailableDate": latest,
            "requestedFrequency": item.get("requestedFrequency"),
            "effectiveFrequency": item.get("effectiveFrequency"),
            "fallbackReason": item.get("fallbackReason"),
            "missingMetrics": list(item.get("missingMetrics") or []),
            "staleness": item.get("staleness"),
            "metricCoverage": item.get("metricCoverage", {}),
            "sectionCoverage": item.get("sectionCoverage", {}),
            "sources": item.get("sources", ""),
            "sourceUrls": list(item.get("sourceUrls") or []),
            "geoScope": item.get("geoScope", "unknown"),
            "qualityIssues": list(item.get("qualityIssues") or []),
            "scoreVersion": item.get("scoreVersion"),
        })
    has_errors = bool(quality_counts.get("invalid") or quality_counts.get("error"))
    readiness_reasons: list[str] = []
    if not source_items:
        # An empty coverage payload is an unavailable data contract, not a
        # successful “zero charts” result.  Keep this visible to the status
        # bar and to preflight callers without manufacturing chart values.
        readiness_reasons.append("no_chart_coverage")
    if coverage_counts.get("partial"):
        readiness_reasons.append("partial_chart_coverage")
    if coverage_counts.get("frequencyFallback"):
        readiness_reasons.append("frequency_fallback")
    if coverage_counts.get("snapshotFallback"):
        readiness_reasons.append("snapshot_fallback")
    if stale_count:
        readiness_reasons.append("stale_chart_data")
    if coverage_counts.get("unavailable"):
        readiness_reasons.append("unavailable_chart_data")
    if coverage_counts.get("demo"):
        readiness_reasons.append("demo_chart_data")
    if quality_counts.get("invalid"):
        readiness_reasons.append("invalid_chart_data")
    has_degraded = has_errors or any(
        name in {"partial", "frequencyFallback", "snapshotFallback", "frequencyMismatch", "unavailable", "demo"}
        for name in coverage_counts
    ) or bool(quality_counts.get("warning")) or bool(readiness_reasons)
    result = {
        "status": "degraded" if has_degraded else "ok",
        "commodity": commodity_value,
        "year": selected_year,
        "period": period_value,
        "degradedReasons": readiness_reasons,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "totalCharts": len(compact_items),
            "completeCharts": coverage_counts.get("complete", 0),
            "partialCharts": coverage_counts.get("partial", 0),
            "frequencyFallbackCharts": coverage_counts.get("frequencyFallback", 0),
            "snapshotFallbackCharts": coverage_counts.get("snapshotFallback", 0),
            "demoCharts": coverage_counts.get("demo", 0),
            "staleCharts": stale_count,
            "unavailableCharts": coverage_counts.get("unavailable", 0),
            "invalidCharts": quality_counts.get("invalid", 0),
            "latestAvailableDate": max(latest_dates) if latest_dates else None,
            "oldestAvailableDate": min(latest_dates) if latest_dates else None,
        },
        "coverageCounts": coverage_counts,
        "qualityCounts": quality_counts,
        "items": compact_items,
    }
    if snapshot_mode:
        result.update(snapshot_details)
    result.setdefault("dataMode", "live")
    result.setdefault("snapshotId", None)
    result.setdefault("snapshotGeneratedAt", None)
    result.setdefault("snapshotAgeSeconds", None)
    result.setdefault("warningLevel", "normal")
    result["selectedScope"] = scope_value
    result["availableScopes"] = [None, "US", "global", "China", "crop-region"]
    _DASHBOARD_READINESS_CACHE[cache_key] = (time.monotonic(), result)
    _DASHBOARD_READINESS_CACHE.move_to_end(cache_key)
    while len(_DASHBOARD_READINESS_CACHE) > 32:
        _DASHBOARD_READINESS_CACHE.popitem(last=False)
    return result


@app.get("/api/geojson/{resource:path}")
async def map_geojson(resource: str):
    """Proxy/cache the small set of administrative boundaries used by the UI.

    The browser only sees this same-origin endpoint.  Keep the upstream path
    allow-listed so this cannot become a general-purpose URL proxy.
    """
    normalized = resource.strip("/")
    if not _GEOJSON_RESOURCE_RE.fullmatch(normalized):
        raise HTTPException(status_code=404, detail="不支持的地图边界资源")

    cached = _GEOJSON_CACHE.get(normalized)
    if cached:
        _GEOJSON_CACHE.move_to_end(normalized)
        content, media_type = cached
        return Response(
            content=content,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )

    url = f"{_GEOJSON_UPSTREAM_BASE}/{normalized}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=4.0), follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "application/geo+json, application/json"})
            response.raise_for_status()
            content = response.content
            media_type = response.headers.get("content-type", "application/geo+json").split(";", 1)[0]
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"地图边界上游返回 HTTP {exc.response.status_code}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"地图边界加载失败：{type(exc).__name__}") from exc

    _GEOJSON_CACHE[normalized] = (content, media_type)
    _GEOJSON_CACHE.move_to_end(normalized)
    while len(_GEOJSON_CACHE) > _GEOJSON_CACHE_LIMIT:
        _GEOJSON_CACHE.popitem(last=False)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
    )


@app.get("/api/map/imagery/{z}/{y}/{x}")
async def map_imagery_tile(z: int, y: int, x: int):
    """Proxy/cache satellite tiles close to the deployed backend.

    The upstream host is fixed rather than accepted from the query string, so
    this endpoint cannot be used as a general-purpose URL proxy.  A bounded
    process cache removes repeated browser downloads while CDN/reverse-proxy
    deployments can still cache the response for a day.
    """
    if not (0 <= z <= 22 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
        raise HTTPException(status_code=422, detail="瓦片坐标超出范围")
    key = f"{z}/{y}/{x}"
    cached = _MAP_TILE_CACHE.get(key)
    if cached:
        _MAP_TILE_CACHE.move_to_end(key)
        content, media_type = cached
        return Response(
            content=content,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
        )
    url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=4.0), follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "image/avif,image/webp,image/png,image/*;q=0.8"})
            response.raise_for_status()
            content = response.content
            media_type = response.headers.get("content-type", "image/jpeg").split(";", 1)[0]
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"卫星瓦片上游返回 HTTP {exc.response.status_code}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"卫星瓦片加载失败：{type(exc).__name__}") from exc
    _MAP_TILE_CACHE[key] = (content, media_type)
    _MAP_TILE_CACHE.move_to_end(key)
    while len(_MAP_TILE_CACHE) > _MAP_TILE_CACHE_LIMIT:
        _MAP_TILE_CACHE.popitem(last=False)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"},
    )


def _local_frontend_enabled() -> bool:
    return os.getenv("LOCAL_SERVE_FRONTEND", "false").strip().lower() in {"1", "true", "yes", "on"}


def _frontend_response(path: str = ""):
    """Serve a production build only in the explicit local-hosting mode."""
    if not _local_frontend_enabled():
        raise HTTPException(status_code=404, detail="本地正式前端托管未启用")
    root = (resource_root() / "dist").resolve()
    index = root / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=503, detail="前端正式构建不存在，请先执行生产构建")
    normalized = str(path or "").lstrip("/")
    candidate = (root / normalized).resolve()
    if root not in candidate.parents and candidate != root:
        raise HTTPException(status_code=404, detail="前端资源路径无效")
    if candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(index)


@app.get("/", include_in_schema=False)
async def local_frontend_index():
    return _frontend_response()


@app.get("/{path:path}", include_in_schema=False)
async def local_frontend_assets(path: str):
    # Unknown API paths must remain API 404s rather than being swallowed by
    # the single-page application's history fallback.
    if str(path).lstrip("/").startswith("api/"):
        raise HTTPException(status_code=404, detail="API 路径不存在")
    return _frontend_response(path)


if __name__ == "__main__":
    import uvicorn
    server_host = os.getenv("SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    server_port_text = os.getenv("SERVER_PORT", "8765").strip()
    try:
        server_port = int(server_port_text)
    except ValueError as exc:
        raise SystemExit(f"启动配置无效：SERVER_PORT 必须是 1-65535 的整数（当前 {server_port_text!r}）") from exc
    if not 1 <= server_port <= 65535:
        raise SystemExit(f"启动配置无效：SERVER_PORT 必须是 1-65535 的整数（当前 {server_port}）")
    uvicorn.run(
        app,
        host=server_host,
        port=server_port,
        log_level=os.getenv("LOG_LEVEL", "info"),
    )
