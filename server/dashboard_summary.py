"""Persistent, render-ready dashboard summaries.

The dashboard's raw records stay in ``material_records``.  This module builds
the small payload that the browser actually draws and persists one complete
18-chart payload per commodity/year/period.  Keeping the compaction pure lets
the HTTP cache and the offline backfill job use exactly the same wire shape.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from dotenv import load_dotenv

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

try:
    from server.dashboard_data import (
        ALL_COMMODITIES,
        CHART_IDS,
        DashboardDataService,
        chart_current_year,
        chart_history_start_year,
    )
    from server.material_store import (
        dashboard_summary_health_check,
        ensure_dashboard_summary_schema,
        rollback_dashboard_summary_batch,
        upsert_dashboard_chart_bundles,
        upsert_dashboard_chart_summaries,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from dashboard_data import ALL_COMMODITIES, CHART_IDS, DashboardDataService, chart_current_year, chart_history_start_year
    from material_store import dashboard_summary_health_check, ensure_dashboard_summary_schema, rollback_dashboard_summary_batch, upsert_dashboard_chart_bundles, upsert_dashboard_chart_summaries


PROJECT_ROOT = resource_root()
load_dotenv(PROJECT_ROOT / ".env")

SUMMARY_PERIODS = ("month", "quarter", "year")
DEFAULT_SUMMARY_CONCURRENCY = 2
# C18 now uses source-aware balance-sheet semantics, a stock-to-use basis and
# an explicit first-observation fallback. C11 also has a revised partial
# profile contract: independently calculable dimensions remain drawable with
# a warning instead of being cleared as invalid. C16 keeps its independent
# global-price/crop-grid inputs. Bump the persisted namespace so summaries
# generated before these contract changes are never served after a restart.
DEFAULT_SUMMARY_SCHEMA_VERSION = "charts-v14-c11-partial-risk-profile"

# The browser has its own pixel-aware LTTB guard, but the persisted response
# should already be small enough to draw directly after a cold start.  These
# are display points (not raw-record limits): one point per visible month or
# quarter, and the configured historical year window for annual charts.
_SUMMARY_POINT_LIMITS = {"month": 12, "quarter": 4}
_SUMMARY_CHART_ANCHORS = {
    "C01": ("values",),
    "C02": ("values", "mom"),
    "C04": ("z", "selectedZ"),
    "C05": ("net", "imports"),
    "C06": ("supply", "values"),
    "C10": ("values", "netImport"),
    "C12": ("index", "values"),
    "C14": ("z", "values"),
    "C15": ("energy", "food"),
    "C16": ("price", "temperatureZ", "precipitationZ", "weather"),
    "C18": ("composite", "values"),
}
_YEAR_RE = re.compile(r"^(?P<year>\d{4})(?:[-/.](?P<month>\d{1,2}))?(?:[-/.](?P<day>\d{1,2}))?$")
_QUARTER_RE = re.compile(r"^(?P<year>\d{4})[.]?Q(?P<quarter>[1-4])$", re.IGNORECASE)


def _summary_build_concurrency() -> int:
    try:
        configured = int(os.getenv("CHART_SUMMARY_BUILD_CONCURRENCY", str(DEFAULT_SUMMARY_CONCURRENCY)))
        return max(1, min(8, configured))
    except (TypeError, ValueError):
        return DEFAULT_SUMMARY_CONCURRENCY


def chart_render_revision(chart: dict[str, Any]) -> str:
    """Hash only fields consumed by the chart renderer."""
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


def summary_cache_key(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: Iterable[str] | None = None,
    schema_version: str,
) -> str:
    selected = sorted(set(chart_ids or CHART_IDS))
    year_value = str(year).strip().lower()
    if year_value != "all":
        year_value = str(int(year))
    return "|".join((str(commodity), year_value, str(period), ",".join(selected), schema_version))


def _key_parts(key: str) -> tuple[str, str, str]:
    commodity, year, period, _chart_ids, *_rest = str(key).split("|")
    return commodity, year, period


def _period_bucket(value: Any, period: str) -> tuple[int, int] | int | None:
    """Normalize a renderer date label to a monthly/quarterly/year bucket."""
    if isinstance(value, datetime):
        year, month = value.year, value.month
    else:
        text = str(value or "").strip()
        quarter_match = _QUARTER_RE.match(text)
        if quarter_match:
            year = int(quarter_match.group("year"))
            month = int(quarter_match.group("quarter")) * 3
        else:
            # ISO timestamps and the dashboard's YYYY.MM labels both reduce
            # cleanly to the first ten characters or a simple year/month pair.
            iso_text = text[:10]
            try:
                parsed = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
            except (TypeError, ValueError):
                match = _YEAR_RE.match(text)
                if not match:
                    return None
                year = int(match.group("year"))
                month = int(match.group("month") or 1)
            else:
                year, month = parsed.year, parsed.month
    if period == "year":
        return year
    if period == "quarter":
        return year, ((month - 1) // 3) + 1
    return year, month


def _summary_history_year(payload: dict[str, Any], selected_year: int | str) -> int:
    value = (payload.get("dataWindow") or {}).get("historyStart")
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        try:
            return min(2020, int(selected_year))
        except (TypeError, ValueError):
            return 2020


def _chart_anchor(chart_id: str, chart: dict[str, Any]) -> tuple[list[Any], list[Any]] | None:
    """Return an aligned temporal anchor and its date labels, if available."""
    dates = chart.get("dates")
    if isinstance(dates, list):
        for name in _SUMMARY_CHART_ANCHORS.get(str(chart_id).upper(), ()):
            values = chart.get(name)
            if isinstance(values, list) and values and len(values) == len(dates):
                return values, dates
        # Unknown/future chart IDs can still use the conventional dates/values
        # contract without making the summary builder aware of every renderer.
        values = chart.get("values")
        if isinstance(values, list) and values and len(values) == len(dates):
            return values, dates
    calendar = chart.get("calendar")
    if isinstance(calendar, list) and calendar:
        labels: list[Any] = []
        for item in calendar:
            if isinstance(item, (list, tuple)) and item:
                labels.append(item[0])
            elif isinstance(item, dict):
                labels.append(item.get("date") or item.get("period") or item.get("label"))
            else:
                labels.append(None)
        if any(label is not None for label in labels):
            return calendar, labels
    return None


def _sparse_indices(
    *,
    labels: list[Any],
    period: str,
    selected_year: int,
    history_year: int,
    limit: int | None,
) -> list[int]:
    """Choose one latest observation per visible bucket and cap the result."""
    buckets: list[Any] = []
    for label in labels:
        buckets.append(_period_bucket(label, period))
    valid = [(index, bucket) for index, bucket in enumerate(buckets) if bucket is not None]
    if not valid:
        if limit is None or len(labels) <= limit:
            return list(range(len(labels)))
        # Preserve the first/last point when a provider emits an unusual label
        # format.  The evenly spaced fallback is deterministic and keeps every
        # aligned metric positionally consistent.
        return sorted({round(index * (len(labels) - 1) / max(limit - 1, 1)) for index in range(limit)})

    filtered = valid
    if period in {"month", "quarter"}:
        selected = [item for item in valid if item[1][0] == selected_year]
        if selected:
            filtered = selected
    else:
        selected = [item for item in valid if history_year <= int(item[1]) <= selected_year]
        if selected:
            filtered = selected

    # Dict insertion order keeps chronological source order while replacing a
    # repeated bucket with its latest (last) observation.
    latest_by_bucket: dict[Any, int] = {}
    for index, bucket in filtered:
        latest_by_bucket[bucket] = index
    indices = list(latest_by_bucket.values())
    if limit is not None and len(indices) > limit:
        positions = [round(index * (len(indices) - 1) / max(limit - 1, 1)) for index in range(limit)]
        indices = [indices[position] for position in positions]
    return indices


def _sparsify_chart(
    chart_id: str,
    chart: dict[str, Any],
    *,
    period: str,
    selected_year: int,
    history_year: int,
) -> dict[str, Any]:
    anchor = _chart_anchor(chart_id, chart)
    if anchor is None:
        return dict(chart)
    values, labels = anchor
    # C17 is deliberately a monthly heat calendar even when the page selector
    # is quarterly or annual (see DashboardDataService's chart contract).
    # Keep its twelve month cells intact instead of collapsing them into one
    # value per page-level bucket.
    sparse_period = "month" if str(chart_id).upper() == "C17" else period
    indices = _sparse_indices(
        labels=labels,
        period=sparse_period,
        selected_year=selected_year,
        history_year=history_year,
        limit=_SUMMARY_POINT_LIMITS.get(sparse_period),
    )
    if indices == list(range(len(values))):
        return dict(chart)
    sparse = dict(chart)
    for field, candidate in chart.items():
        if isinstance(candidate, list) and len(candidate) == len(values):
            sparse[field] = [candidate[index] for index in indices]
    return sparse


def compact_dashboard_payload(
    key: str,
    payload: dict[str, Any],
    generated_at: datetime,
    *,
    sparse: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return a render payload and detached full-trace payloads.

    No input object is mutated.  The returned traces are intentionally kept
    separate from the render payload so the persistent table never contains
    the potentially large source/evidence ID arrays.
    """
    commodity, year, period = _key_parts(key)
    compact = dict(payload or {})
    # Older adapters occasionally put provenance arrays on the envelope
    # instead of under ``chart.meta``.  Keep the persisted render payload
    # uniformly free of full ID lists; detached traces remain authoritative.
    compact.pop("sourceRecordIds", None)
    compact.pop("evidenceIds", None)
    try:
        compact["schemaVersion"] = max(3, int(compact.get("schemaVersion") or 0))
    except (TypeError, ValueError):
        compact["schemaVersion"] = 3
    selected_year = chart_current_year() if str(year).casefold() == "all" else int(year)
    history_year = _summary_history_year(payload, selected_year)
    compact_charts: dict[str, dict[str, Any]] = {}
    traces: list[dict[str, Any]] = []
    for chart_id, source_chart in (payload.get("charts") or {}).items():
        chart = dict(source_chart or {})
        # An overview is intentionally the complete historical render window;
        # sparse year/month compaction would otherwise retain only the latest
        # twelve points and make a year switch impossible without another API
        # request.
        if sparse and str(year).casefold() != "all":
            chart = _sparsify_chart(
                str(chart_id),
                chart,
                period=period,
                selected_year=selected_year,
                history_year=history_year,
            )
        meta = dict(chart.get("meta") or {})
        evidence_ids = list(meta.pop("evidenceIds", []) or [])
        source_record_ids = list(meta.pop("sourceRecordIds", []) or [])
        sources = list(meta.get("sources", []) or [])
        preview = evidence_ids[:5]
        meta["trace"] = {
            "mode": "summary",
            "evidenceCount": len(evidence_ids),
            "sourceRecordCount": len(source_record_ids),
            "evidencePreview": preview,
            "truncated": len(evidence_ids) > len(preview) or bool(source_record_ids),
        }
        chart["meta"] = meta
        chart["revision"] = chart_render_revision(chart)
        compact_charts[str(chart_id)] = chart
        traces.append({
            "chart_id": str(chart_id).upper(),
            "payload": {
                "schemaVersion": 3,
                "chartId": str(chart_id).upper(),
                "query": {"commodity": commodity, "year": year, "period": period},
                "sources": sources,
                "sourceRecordIds": source_record_ids,
                "evidenceIds": evidence_ids,
                "dataWindow": payload.get("dataWindow"),
                "revision": chart["revision"],
            },
            "generated_at": generated_at,
        })
    compact["charts"] = compact_charts
    return compact, traces


def _record_watermark(payload: dict[str, Any]) -> datetime | None:
    value = (payload.get("dataWindow") or {}).get("latestAvailableDate")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _build_summary_row(
    service: DashboardDataService,
    *,
    commodity: str,
    year: int | str,
    period: str,
    schema_version: str,
    generated_at: datetime,
) -> dict[str, Any]:
    payload = service.build(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=list(CHART_IDS),
        refresh=False,
        allow_external=False,
    )
    key = summary_cache_key(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=CHART_IDS,
        schema_version=schema_version,
    )
    compact, _traces = compact_dashboard_payload(key, payload, generated_at)
    return {
        "commodity": commodity,
        "year": year,
        "period": period,
        "schema_version": schema_version,
        "payload": compact,
        "generated_at": generated_at,
        "record_watermark": _record_watermark(payload),
    }


def build_dashboard_summary_rows(
    *,
    service: DashboardDataService | None = None,
    commodities: Iterable[str] | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
    schema_version: str,
    concurrency: int | None = None,
    include_overview: bool = False,
) -> list[dict[str, Any]]:
    """Build a deterministic complete summary matrix in memory.

    The caller controls the transaction boundary.  If any chart build raises,
    this function raises before anything is written to MySQL, preserving the
    previously active summary batch.
    """
    selected_commodities = [
        str(item).strip().lower()
        for item in (commodities or ALL_COMMODITIES)
        if str(item).strip().lower() in ALL_COMMODITIES
    ]
    selected_commodities = list(dict.fromkeys(selected_commodities)) or list(ALL_COMMODITIES)
    first_year = max(chart_history_start_year(), int(from_year or chart_history_start_year()))
    last_year = min(chart_current_year(), int(to_year or chart_current_year()))
    if last_year < first_year:
        raise ValueError("摘要结束年份不能早于起始年份")
    worker = service or DashboardDataService(write_records=lambda _records: None)
    jobs = [
        (commodity, year, period)
        for commodity in selected_commodities
        for year in ([*range(first_year, last_year + 1), "all"] if include_overview else range(first_year, last_year + 1))
        for period in SUMMARY_PERIODS
    ]
    generated_at = datetime.now(timezone.utc)
    workers = max(1, min(8, int(concurrency or _summary_build_concurrency())))

    def build_one(job: tuple[str, int | str, str]) -> dict[str, Any]:
        commodity, year, period = job
        return _build_summary_row(
            worker,
            commodity=commodity,
            year=year,
            period=period,
            schema_version=schema_version,
            generated_at=generated_at,
        )

    if workers == 1 or len(jobs) <= 1:
        return [build_one(job) for job in jobs]
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="dashboard-summary") as executor:
        return list(executor.map(build_one, jobs))


def build_dashboard_bundle_rows(
    *,
    service: DashboardDataService | None = None,
    commodities: Iterable[str] | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
    schema_version: str,
    concurrency: int | None = None,
) -> list[dict[str, Any]]:
    """Build one all-years bundle row per commodity and frequency.

    Numeric windows and the all-history window are built in one matrix so a
    maintenance run can publish them together.  The returned payload keeps
    the compact chart contract but deliberately excludes detached trace IDs.
    """
    rows = build_dashboard_summary_rows(
        service=service,
        commodities=commodities,
        from_year=from_year,
        to_year=to_year,
        schema_version=schema_version,
        concurrency=concurrency,
        include_overview=True,
    )
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault((str(row["commodity"]), str(row["period"]), str(row.get("scope_key") or "")), []).append(row)
    result: list[dict[str, Any]] = []
    for (commodity, period, scope_key), items in grouped.items():
        numeric = sorted(
            (item for item in items if str(item.get("year")) != "all"),
            key=lambda item: int(item["year"]),
        )
        overview = next((item for item in items if str(item.get("year")) == "all"), None)
        if overview is None:
            continue
        windows = {str(item["year"]): dict(item.get("payload") or {}) for item in numeric}
        windows["all"] = dict(overview.get("payload") or {})
        generated_values = [item.get("generated_at") for item in items if item.get("generated_at")]
        watermark_values = [item.get("record_watermark") for item in items if item.get("record_watermark")]
        result.append({
            "commodity": commodity,
            "period": period,
            "scope_key": scope_key,
            "schema_version": schema_version,
            "payload": {
                "query": {
                    "commodity": commodity,
                    "period": period,
                    "scope": scope_key or None,
                    "chartIds": list(CHART_IDS),
                },
                "availableYears": [str(item["year"]) for item in numeric] + ["all"],
                "windows": windows,
                "cache": {
                    "status": "bundle-summary",
                    "generatedAt": max(generated_values).isoformat() if generated_values else None,
                    "staleAt": None,
                    "refreshing": False,
                },
            },
            "generated_at": max(generated_values) if generated_values else datetime.now(timezone.utc),
            "record_watermark": max(watermark_values) if watermark_values else None,
        })
    return result


def rebuild_dashboard_summaries(
    *,
    schema_version: str,
    service: DashboardDataService | None = None,
    commodities: Iterable[str] | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
    concurrency: int | None = None,
    batch_id: str | None = None,
) -> dict[str, Any]:
    """Build, publish, health-check and snapshot a summary matrix."""
    ensure_dashboard_summary_schema()
    publication_batch_id = str(batch_id or f"summary-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}")
    written = 0
    all_rows = build_dashboard_summary_rows(
        service=service,
        commodities=commodities,
        from_year=from_year,
        to_year=to_year,
        schema_version=schema_version,
        concurrency=concurrency,
        include_overview=True,
    )
    rows = [row for row in all_rows if str(row.get("year")) != "all"]
    bundles: list[dict[str, Any]] = []
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in all_rows:
        grouped.setdefault((str(row["commodity"]), str(row["period"]), str(row.get("scope_key") or "")), []).append(row)
    for (commodity, period, scope_key), items in grouped.items():
        numeric = sorted((item for item in items if str(item.get("year")) != "all"), key=lambda item: int(item["year"]))
        overview = next((item for item in items if str(item.get("year")) == "all"), None)
        if overview is None:
            continue
        windows = {str(item["year"]): dict(item.get("payload") or {}) for item in numeric}
        windows["all"] = dict(overview.get("payload") or {})
        generated_values = [item.get("generated_at") for item in items if item.get("generated_at")]
        watermark_values = [item.get("record_watermark") for item in items if item.get("record_watermark")]
        bundles.append({
            "commodity": commodity,
            "period": period,
            "scope_key": scope_key,
            "schema_version": schema_version,
            "payload": {
                "query": {"commodity": commodity, "period": period, "scope": scope_key or None, "chartIds": list(CHART_IDS)},
                "availableYears": [str(item["year"]) for item in numeric] + ["all"],
                "windows": windows,
                "cache": {"status": "bundle-summary", "generatedAt": max(generated_values).isoformat() if generated_values else None, "staleAt": None, "refreshing": False},
            },
            "generated_at": max(generated_values) if generated_values else datetime.now(timezone.utc),
            "record_watermark": max(watermark_values) if watermark_values else None,
        })
    try:
        written = upsert_dashboard_chart_summaries(rows, batch_id=publication_batch_id)
        health = dashboard_summary_health_check(rows, expected_chart_ids=list(CHART_IDS))
        if not health.get("valid"):
            rollback_dashboard_summary_batch(publication_batch_id)
            raise RuntimeError(f"图表摘要健康检查失败：{health.get('issues') or []}")
        upsert_dashboard_chart_bundles(bundles)
    except Exception:
        # The upsert is one transaction, but a post-commit health failure also
        # needs a compensating exact restore so the previous online snapshot
        # remains available.
        if written:
            try:
                rollback_dashboard_summary_batch(publication_batch_id)
            except Exception:
                pass
        raise
    return {
        "status": "completed",
        "batchId": publication_batch_id,
        "rows": written,
        "bundleRows": len(bundles),
        "commodities": len({row["commodity"] for row in rows}),
        "years": len({row["year"] for row in rows}),
        "periods": list(SUMMARY_PERIODS),
        "generatedAt": rows[0]["generated_at"].isoformat() if rows else None,
        "healthCheck": health,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="预计算并写入 MySQL 图表摘要")
    parser.add_argument("--commodities", default=",".join(ALL_COMMODITIES))
    parser.add_argument("--from-year", type=int, default=chart_history_start_year())
    parser.add_argument("--to-year", type=int, default=chart_current_year())
    parser.add_argument("--concurrency", type=int, default=None)
    parser.add_argument("--schema-version", default=DEFAULT_SUMMARY_SCHEMA_VERSION)
    return parser


def main() -> int:
    args = _parser().parse_args()
    result = rebuild_dashboard_summaries(
        schema_version=args.schema_version,
        commodities=args.commodities.split(","),
        from_year=args.from_year,
        to_year=args.to_year,
        concurrency=args.concurrency,
    )
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI wrapper
    raise SystemExit(main())
