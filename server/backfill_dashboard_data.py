"""Manually fetch dashboard data and idempotently persist it to MySQL.

The web application is intentionally database-only.  Run this command when
the data snapshot should be extended or refreshed, for example:

    .venv\\Scripts\\python.exe -m server.backfill_dashboard_data

It is safe to run repeatedly: records use the same stable dimensions and
``record_id`` values as the dashboard adapters and are upserted through the
existing ``material_records`` importer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from contextlib import contextmanager
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent.parent
# The backfill command is the only process allowed to contact external
# sources.  Let the local .env explicitly select its outbound proxy even when
# the shell inherits a different HTTP(S)_PROXY value from the host runtime.
load_dotenv(PROJECT_ROOT / ".env", override=True)

try:
    from server.dashboard_data import (
        ALL_COMMODITIES,
        CHART_METRICS,
        DashboardDataService,
        DATA_SOURCE_RULES,
        metric_is_applicable,
        chart_history_start_year,
        chart_current_year,
    )
    from server.dashboard_summary import (
        DEFAULT_SUMMARY_SCHEMA_VERSION,
        rebuild_dashboard_summaries,
    )
    from server.data_import import ImportStats, import_records
    from server.material_import_batches import (
        MaterialImportError,
        rollback_material_import_batch,
        stage_validate_promote,
        validate_customs_window,
    )
    from server.material_store import rollback_dashboard_summary_batch
    from server.source_manifest import ManifestResult, SourceManifestError, load_source_manifest
except ImportError:  # pragma: no cover - supports direct script execution
    from dashboard_data import ALL_COMMODITIES, CHART_METRICS, DATA_SOURCE_RULES, DashboardDataService, metric_is_applicable, chart_history_start_year, chart_current_year
    from dashboard_summary import DEFAULT_SUMMARY_SCHEMA_VERSION, rebuild_dashboard_summaries
    from data_import import ImportStats, import_records
    from material_import_batches import MaterialImportError, rollback_material_import_batch, stage_validate_promote, validate_customs_window
    from material_store import rollback_dashboard_summary_batch
    from source_manifest import ManifestResult, SourceManifestError, load_source_manifest


@dataclass
class CommodityBackfillResult:
    commodity: str
    requested_pairs: int = 0
    fetched: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    import_stats: ImportStats | None = None
    source_counts: dict[str, int] = field(default_factory=dict)
    remaining: list[str] = field(default_factory=list)
    checkpoints: list[dict[str, object]] = field(default_factory=list)


@dataclass
class BackfillSummary:
    results: list[CommodityBackfillResult]
    dry_run: bool = False
    mode: str = "incremental"
    manifest: dict[str, object] | None = None
    manifest_import_stats: ImportStats | None = None
    summary_rebuild: dict[str, object] | None = None
    batches: list[dict[str, object]] = field(default_factory=list)

    @property
    def fetched(self) -> int:
        return sum(item.fetched for item in self.results)

    @property
    def inserted(self) -> int:
        return (self.manifest_import_stats.inserted if self.manifest_import_stats else 0) + sum(item.import_stats.inserted for item in self.results if item.import_stats)

    @property
    def updated(self) -> int:
        return (self.manifest_import_stats.updated if self.manifest_import_stats else 0) + sum(item.import_stats.updated for item in self.results if item.import_stats)

    @property
    def unchanged(self) -> int:
        return (self.manifest_import_stats.unchanged if self.manifest_import_stats else 0) + sum(item.import_stats.unchanged for item in self.results if item.import_stats)

    @property
    def failed(self) -> int:
        return sum(1 for item in self.results if item.error)

    def to_report(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "dryRun": self.dry_run,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "totals": {
                "fetched": self.fetched,
                "manifestRecords": self.manifest_import_stats.total if self.manifest_import_stats else 0,
                "inserted": self.inserted,
                "updated": self.updated,
                "unchanged": self.unchanged,
                "failedCommodities": self.failed,
            },
            "manifest": self.manifest,
            "summaryRebuild": self.summary_rebuild,
            "batches": self.batches,
            "commodities": [
                {
                    "commodity": item.commodity,
                    "requestedPairs": item.requested_pairs,
                    "fetched": item.fetched,
                    "sourceCounts": item.source_counts,
                    "checkpoints": item.checkpoints,
                    "remaining": item.remaining,
                    "warnings": item.warnings,
                    "error": item.error,
                    "import": {
                        "inserted": item.import_stats.inserted,
                        "updated": item.import_stats.updated,
                        "unchanged": item.import_stats.unchanged,
                    } if item.import_stats else None,
                }
                for item in self.results
            ],
        }


def _record_checkpoints(records: Iterable[dict]) -> list[dict[str, object]]:
    """Summarise idempotent source/metric/period checkpoints for a run."""
    grouped: defaultdict[tuple[str, str, str, str], int] = defaultdict(int)
    for row in records:
        source = str(row.get("source") or "unknown")
        commodity = str(row.get("sub_category") or "unknown")
        metric = str(row.get("metric_type") or "unknown")
        raw_period = str(row.get("period") or "")[:10]
        frequency = str((row.get("raw_metadata") or {}).get("frequency") or "").lower()
        period = raw_period[:4] if frequency in {"annual", "yearly", "year"} else raw_period[:7]
        grouped[(source, commodity, metric, period)] += 1
    return [
        {
            "source": source,
            "commodity": commodity,
            "metric": metric,
            "period": period,
            "records": count,
        }
        for (source, commodity, metric, period), count in sorted(grouped.items())
    ]


def _parse_date(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"日期必须是 YYYY-MM-DD：{value}") from exc


def _normalise_commodities(values: Iterable[str] | None) -> list[str]:
    if values is None:
        return list(ALL_COMMODITIES)
    result = []
    for value in values:
        item = str(value).strip().lower()
        if item and item not in result:
            result.append(item)
    return result or list(ALL_COMMODITIES)


def _normalise_values(values: Iterable[str] | None) -> set[str]:
    return {str(value).strip().lower() for value in (values or []) if str(value).strip()}


def _batch_id(source: str, records: Iterable[dict]) -> str:
    """Create a deterministic, bounded batch identity from source content."""
    canonical = json.dumps(
        list(records),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"{str(source).strip().lower()[:48]}-{digest[:48]}"


def _batch_stats(result: object) -> ImportStats:
    """Convert a batch promotion result into the legacy import-count shape."""
    return ImportStats(
        total=int(getattr(result, "total", 0)),
        inserted=int(getattr(result, "inserted", 0)),
        updated=int(getattr(result, "updated", 0)),
        unchanged=int(getattr(result, "unchanged", 0)),
        deleted=int(getattr(result, "deleted", 0)),
    )


def _record_batch_metadata(records: list[dict]) -> dict[str, object]:
    rows = [row for row in records if isinstance(row, dict)]
    metadata = [row.get("raw_metadata") or {} for row in rows]
    source = str(rows[0].get("source") or "unknown").strip().lower() if rows else "unknown"
    file_hashes = sorted({str(item.get("fileHash") or item.get("file_hash") or "").strip() for item in metadata if item.get("fileHash") or item.get("file_hash")})
    release_dates = sorted({str(item.get("releaseDate") or item.get("release_date") or "").strip() for item in metadata if item.get("releaseDate") or item.get("release_date")})
    scopes = sorted({str(item.get("geoScope") or item.get("geo_scope") or row.get("geo_scale") or row.get("region") or "").strip() for row, item in zip(rows, metadata) if item.get("geoScope") or item.get("geo_scope") or row.get("geo_scale") or row.get("region")})
    frequencies = sorted({str(item.get("frequency") or "").strip().lower() for item in metadata if item.get("frequency")})
    dates = sorted(str(row.get("period"))[:10] for row in rows if row.get("period"))
    coverage_start = next((str(item.get("coverageWindowStart") or "").strip() for item in metadata if item.get("coverageWindowStart")), dates[0] if dates else None)
    coverage_end = next((str(item.get("coverageWindowEnd") or "").strip() for item in metadata if item.get("coverageWindowEnd")), dates[-1] if dates else None)
    complete = all(bool(item.get("coverageWindowComplete")) for item in metadata) if metadata else False
    return {
        "source": source,
        "sourceUrl": next((str(row.get("source_url")) for row in rows if row.get("source_url")), None),
        "fileHash": file_hashes[0] if len(file_hashes) == 1 else None,
        "releaseDate": release_dates[-1] if release_dates else None,
        "geoScope": ", ".join(scopes) if scopes else None,
        "timeBasis": ", ".join(frequencies) if frequencies else None,
        "coverageStart": coverage_start,
        "coverageEnd": coverage_end,
        "coverageComplete": complete,
        "commodities": sorted({str(row.get("sub_category")) for row in rows if row.get("sub_category")}),
        "metrics": sorted({str(row.get("metric_type")) for row in rows if row.get("metric_type")}),
    }


def rollback_publication_batch(batch_id: str) -> dict[str, object]:
    """Rollback raw records and any render summaries published under a batch id."""
    raw_result: dict[str, object] | None = None
    raw_error: str | None = None
    try:
        raw_result = rollback_material_import_batch(batch_id)
    except MaterialImportError as exc:
        raw_error = str(exc)
    summary_result = rollback_dashboard_summary_batch(batch_id)
    if raw_result is None and summary_result.get("status") == "not_found":
        raise MaterialImportError(raw_error or f"找不到原始或摘要发布批次：{batch_id}")
    return {
        "batchId": str(batch_id),
        "status": "rolled_back",
        "raw": raw_result or {"status": "not_found", "error": raw_error},
        "summary": summary_result,
    }


def _publish_batch_records(
    records: list[dict],
    *,
    dry_run: bool,
    strict_customs: bool = False,
    expected_commodities: Iterable[str] | None = None,
) -> tuple[ImportStats, list[dict[str, object]]]:
    """Stage, validate, and promote source groups as one auditable run."""
    if not records:
        return ImportStats(total=0, inserted=0, updated=0, unchanged=0), []
    groups: defaultdict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in records:
        metadata = row.get("raw_metadata") or {}
        source = str(row.get("source") or "unknown").strip().lower()
        file_hash = str(metadata.get("fileHash") or metadata.get("file_hash") or "").strip()
        groups[(source, file_hash)].append(row)

    totals = ImportStats(total=0, inserted=0, updated=0, unchanged=0, deleted=0)
    reports: list[dict[str, object]] = []
    promoted: list[str] = []
    try:
        for (_source, _file_hash), group in sorted(groups.items(), key=lambda item: item[0]):
            info = _record_batch_metadata(group)
            start_text = str(info.get("coverageStart") or "")
            end_text = str(info.get("coverageEnd") or "")
            parse = lambda value: datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None) if value else None
            coverage_start = parse(start_text)
            coverage_end = parse(end_text)
            if strict_customs and str(info.get("source") or "").lower() == "customs_cn":
                if coverage_start is None or coverage_end is None:
                    raise MaterialImportError("严格来源批次缺少 coverage 起止日期")
                custom_report = validate_customs_window(
                    group,
                    start=coverage_start,
                    end=coverage_end,
                    commodities=expected_commodities or (),
                    expected_file_hash=str(info.get("fileHash") or ""),
                )
                if not custom_report.get("complete"):
                    raise MaterialImportError(f"严格来源批次校验失败：{custom_report.get('errors') or []}")
            replacement_scope = {
                "replace": bool(info.get("coverageComplete")) and bool(coverage_start and coverage_end),
                "source": info.get("source"),
                "commodities": info.get("commodities", []),
                "metrics": info.get("metrics", []),
                "start": coverage_start.isoformat() if coverage_start else None,
                "end": coverage_end.isoformat() if coverage_end else None,
            }
            batch_id = _batch_id(str(info.get("source") or "unknown"), group)
            if dry_run:
                stats = ImportStats(total=len(group), inserted=0, updated=0, unchanged=len(group), deleted=0)
                reports.append({
                    "batchId": batch_id,
                    "source": info.get("source"),
                    "status": "preflight",
                    "recordCount": len(group),
                    "replacementScope": replacement_scope,
                    "metadata": info,
                })
            else:
                result = stage_validate_promote(
                    group,
                    source=str(info.get("source") or "unknown"),
                    batch_id=batch_id,
                    source_url=info.get("sourceUrl"),
                    release_date=info.get("releaseDate"),
                    file_hash=info.get("fileHash"),
                    parser_version="dashboard-adapter-v2",
                    definition_version="dashboard-data-contract-v2",
                    geo_scope=info.get("geoScope"),
                    time_basis=info.get("timeBasis"),
                    coverage_start=coverage_start,
                    coverage_end=coverage_end,
                    replacement_scope=replacement_scope,
                    strict_customs=strict_customs and str(info.get("source") or "").lower() == "customs_cn",
                    expected_commodities=expected_commodities,
                    official_only=True,
                )
                if not result.idempotent:
                    promoted.append(result.batch_id)
                stats = _batch_stats(result)
                reports.append({**result.to_report(), "metadata": info, "replacementScope": replacement_scope})
            totals = ImportStats(
                total=totals.total + stats.total,
                inserted=totals.inserted + stats.inserted,
                updated=totals.updated + stats.updated,
                unchanged=totals.unchanged + stats.unchanged,
                deleted=totals.deleted + stats.deleted,
            )
    except Exception:
        for batch_id in reversed(promoted):
            try:
                rollback_material_import_batch(batch_id)
            except Exception:
                pass
        raise
    return totals, reports


def _write_coverage_matrix(
    service: DashboardDataService,
    commodities: Iterable[str],
    *,
    year: int,
    path: Path,
) -> None:
    """Materialise chart-level coverage after a successful/partial backfill."""
    if not callable(getattr(service, "build", None)):
        return
    matrix: list[dict[str, object]] = []
    try:
        for commodity in commodities:
            for period in ("month", "quarter", "year"):
                payload = service.build(
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_ids=None,
                    refresh=False,
                    allow_external=False,
                )
                for chart_id, chart in (payload.get("charts") or {}).items():
                    meta = chart.get("meta") or {}
                    matrix.append({
                        "commodity": commodity,
                        "period": period,
                        "chartId": chart_id,
                        "coverage": meta.get("coverage", "unavailable"),
                        "requestedFrequency": meta.get("requestedFrequency"),
                        "effectiveFrequency": meta.get("effectiveFrequency", meta.get("frequency")),
                        "dataAsOf": meta.get("latestAvailableDate") or "",
                        "missingMetrics": meta.get("missingMetrics", []),
                        "sources": meta.get("source", ""),
                        "sourceUrls": meta.get("sourceUrls", []),
                        "evidenceIds": meta.get("evidenceIds", []),
                        "metricCoverage": meta.get("metricCoverage", {}),
                        "sectionCoverage": meta.get("sectionCoverage", {}),
                        "geoScope": meta.get("geoScope", "unknown"),
                    })
    except Exception:
        # Coverage reporting must not turn a completed import into a failed
        # job; the provider/import report remains authoritative for the run.
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")


@contextmanager
def _mysql_advisory_lock(name: str = "dashboard_backfill"):
    """Prevent overlapping scheduler/manual runs without new infrastructure."""
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url or os.getenv("BACKFILL_LOCK", "on").strip().lower() in {"0", "off", "false", "no"}:
        yield
        return
    connection = None
    try:
        from sqlalchemy import text
        try:
            from server.material_store import get_engine
        except ImportError:  # pragma: no cover - supports direct script execution
            from material_store import get_engine
        connection = get_engine().connect()
        acquired = connection.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": name}).scalar()
        if int(acquired or 0) != 1:
            raise RuntimeError("已有另一个图表回填任务运行中")
        yield
    except RuntimeError:
        raise
    except Exception as exc:
        # A fake service/unit test may use a non-MySQL URL.  Real MySQL
        # deployments fail closed only when the lock query itself succeeds;
        # connection setup errors are reported but do not block data repair.
        print(f"回填锁不可用，继续执行：{type(exc).__name__}", file=sys.stderr)
        yield
    finally:
        if connection is not None:
            try:
                from sqlalchemy import text
                connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})
            except Exception:
                pass
            connection.close()


def run_backfill(
    *,
    commodities: Iterable[str] | None = None,
    from_year: int | None = None,
    to_date: datetime | None = None,
    force: bool = False,
    refresh_stale: bool = False,
    dry_run: bool = False,
    mode: str = "incremental",
    sources: Iterable[str] | None = None,
    metrics_filter: Iterable[str] | None = None,
    source_manifest: str | Path | None = None,
    service: DashboardDataService | None = None,
    report_path: str | Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> BackfillSummary:
    """Fetch and persist a snapshot, continuing after per-commodity failures."""
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL 未配置，无法执行图表数据回填")

    start_year = int(from_year or chart_history_start_year())
    end = (to_date or datetime.now(timezone.utc).replace(tzinfo=None)).replace(tzinfo=None)
    start = datetime(start_year, 1, 1)
    if end < start:
        raise ValueError("结束日期不能早于起始年份")

    all_metrics = set().union(*(set(items) for items in CHART_METRICS.values())) | {"usage"}
    metrics = _normalise_values(metrics_filter) & all_metrics if metrics_filter else all_metrics
    selected_sources = _normalise_values(sources)
    manifest_result: ManifestResult | None = None
    manifest_stats: ImportStats | None = None
    batch_reports: list[dict[str, object]] = []
    promoted_batch_ids: list[str] = []
    # Fetch-only test doubles do not have a database query path.  Keep them
    # on the callback importer while the real service uses staged batches.
    batch_pipeline = service is None or bool(getattr(service, "_database_backed", False))
    if source_manifest:
        # A manifest dry-run is intentionally a file preflight only.  It must
        # prove columns, units, coverage and hashes without contacting the
        # other configured providers or writing a partial database batch.
        manifest_result = load_source_manifest(
            source_manifest,
            require_complete_customs=True,
            strict_customs=True,
            start=start,
            end=end,
        )
        if batch_pipeline:
            manifest_stats, manifest_batch_reports = _publish_batch_records(
                manifest_result.records,
                dry_run=dry_run,
                strict_customs=True,
                expected_commodities=ALL_COMMODITIES,
            )
            batch_reports.extend(manifest_batch_reports)
            promoted_batch_ids.extend(
                str(item.get("batchId"))
                for item in manifest_batch_reports
                if item.get("status") == "active" and not item.get("idempotent")
            )
        else:
            manifest_stats = import_records(manifest_result.records, dry_run=dry_run)
        if dry_run:
            summary = BackfillSummary(
                results=[],
                dry_run=True,
                mode=mode,
                manifest=manifest_result.to_report(),
                manifest_import_stats=manifest_stats,
                batches=batch_reports,
            )
            if report_path:
                report_file = Path(report_path)
                report_file.parent.mkdir(parents=True, exist_ok=True)
                report_file.write_text(json.dumps(summary.to_report(), ensure_ascii=False, indent=2), encoding="utf-8")
            return summary
    worker = service or DashboardDataService(
        # The importer below reports insert/update counts.  Avoid writing the
        # same batch a second time through the service's normal write hook.
        write_records=lambda _records: None,
        allowed_sources=selected_sources,
    )
    if mode not in {"incremental", "full"}:
        raise ValueError("mode 必须是 incremental 或 full")
    if mode == "full":
        force = True
    results: list[CommodityBackfillResult] = []
    selected_commodities = _normalise_commodities(commodities)
    report_file = Path(report_path) if report_path else None

    def write_progress_report() -> None:
        if report_file is None:
            return
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(
            json.dumps(
                BackfillSummary(
                    results=results,
                    dry_run=dry_run,
                    mode=mode,
                    manifest=manifest_result.to_report() if manifest_result else None,
                    manifest_import_stats=manifest_stats,
                    batches=batch_reports,
                ).to_report(),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    for commodity in selected_commodities:
        result = CommodityBackfillResult(commodity=commodity)
        existing: list[dict] = []
        fetched: list[dict] = []
        applicable_metrics: set[str] = set()
        if progress:
            progress(f"开始处理 {commodity}")
        try:
            existing = worker.query_records(
                commodities=[commodity],
                metrics=sorted(metrics),
                start=start,
                end=end,
            )
            applicable_metrics = {
                metric for metric in metrics
                if metric_is_applicable(commodity, metric)
                and (not selected_sources or any(
                    source in selected_sources
                    for source in [DATA_SOURCE_RULES.get(commodity, {}).get(metric, {}).get("source", "")]
                    + list(DATA_SOURCE_RULES.get(commodity, {}).get(metric, {}).get("fallback", []))
                ))
            }
            if force:
                targets = sorted((commodity, metric) for metric in applicable_metrics)
            else:
                missing = worker._missing_window_pairs(
                    existing,
                    {commodity},
                    applicable_metrics,
                    start=start,
                    end=end,
                    year=end.year,
                    period="year",
                )
                stale = [pair for pair in worker._stale_pairs(existing) if pair[0] == commodity and pair[1] in applicable_metrics] if refresh_stale else []
                explicit_source_targets = [
                    (commodity, metric)
                    for metric in applicable_metrics
                    if any(
                        source in selected_sources
                        for source in [DATA_SOURCE_RULES.get(commodity, {}).get(metric, {}).get("source", "")]
                        + list(DATA_SOURCE_RULES.get(commodity, {}).get(metric, {}).get("fallback", []))
                    )
                    and not any(
                        str(row.get("sub_category") or "") == commodity
                        and str(row.get("metric_type") or "") == metric
                        and str(row.get("source") or "").lower() in selected_sources
                        for row in existing
                    )
                ] if selected_sources else []
                targets = sorted(set(missing + stale + explicit_source_targets))
            result.requested_pairs = len(targets)

            if not targets and not force:
                if progress:
                    progress(f"{commodity}: 数据库覆盖已满足，无需联网")
                results.append(result)
                write_progress_report()
                continue

            batch_stats: list[ImportStats] = []
            pending_batch_records: list[dict] = []

            def persist_batch(batch: list[dict]) -> None:
                if batch:
                    if batch_pipeline:
                        pending_batch_records.extend(batch)
                    else:
                        batch_stats.append(import_records(batch, dry_run=dry_run))

            try:
                fetched, warnings = worker._fetch_missing(
                    {commodity},
                    applicable_metrics,
                    start,
                    end,
                    None if force else targets,
                    existing_records=existing,
                    batch_writer=persist_batch,
                )
            except TypeError as exc:
                if "existing_records" not in str(exc) and "batch_writer" not in str(exc):
                    raise
                # Keep small test/dry-run service doubles compatible with the
                # pre-planner method signature.
                try:
                    fetched, warnings = worker._fetch_missing(
                        {commodity},
                        applicable_metrics,
                        start,
                        end,
                        None if force else targets,
                        existing_records=existing,
                    )
                except TypeError as second_exc:
                    if "existing_records" not in str(second_exc):
                        raise
                    fetched, warnings = worker._fetch_missing(
                        {commodity},
                        applicable_metrics,
                        start,
                        end,
                        None if force else targets,
                    )
            fetched = worker._dedupe_records(fetched)
            result.fetched = len(fetched)
            result.warnings.extend(warnings)
            result.source_counts = dict(Counter(str(row.get("source") or "unknown") for row in fetched))
            result.checkpoints = _record_checkpoints(fetched)
            if progress:
                progress(f"{commodity}: 目标 {result.requested_pairs} 对，采集 {result.fetched} 条")
            if batch_pipeline:
                to_publish = worker._dedupe_records([*pending_batch_records, *fetched])
                if to_publish:
                    result.import_stats, published = _publish_batch_records(
                        to_publish,
                        dry_run=dry_run,
                    )
                    batch_reports.extend(published)
                    promoted_batch_ids.extend(
                        str(item.get("batchId"))
                        for item in published
                        if item.get("status") == "active" and not item.get("idempotent")
                    )
            elif batch_stats:
                result.import_stats = ImportStats(
                    total=sum(item.total for item in batch_stats),
                    inserted=sum(item.inserted for item in batch_stats),
                    updated=sum(item.updated for item in batch_stats),
                    unchanged=sum(item.unchanged for item in batch_stats),
                )
            elif fetched:
                result.import_stats = import_records(fetched, dry_run=dry_run)
            result.remaining = [f"{item[0]}:{item[1]}" for item in worker._missing_window_pairs(
                existing + fetched,
                {commodity},
                applicable_metrics,
                start=start,
                end=end,
                year=end.year,
                period="year",
            )]
        except Exception as exc:  # pragma: no cover - provider/database dependent
            result.error = f"{type(exc).__name__}: {exc}"
            if progress:
                progress(f"{commodity}: 失败 {result.error}")
            if applicable_metrics:
                try:
                    result.remaining = [f"{item[0]}:{item[1]}" for item in worker._missing_window_pairs(
                        existing + fetched,
                        {commodity},
                        applicable_metrics,
                        start=start,
                        end=end,
                        year=end.year,
                        period="year",
                    )]
                except Exception:
                    result.remaining = []
        results.append(result)
        write_progress_report()

    summary_rebuild: dict[str, object] | None = None
    changed = bool(
        manifest_stats
        and (manifest_stats.inserted > 0 or manifest_stats.updated > 0 or manifest_stats.deleted > 0)
    ) or any(
        item.import_stats is not None
        and (item.import_stats.inserted > 0 or item.import_stats.updated > 0 or getattr(item.import_stats, "deleted", 0) > 0)
        for item in results
    )
    # A real dashboard service can rebuild the full chart matrix.  Keep the
    # guard capability-based instead of type-based so deployment wrappers and
    # test doubles that expose the same ``build`` contract participate too;
    # the small fetch-only doubles used by the legacy backfill tests continue
    # to skip the expensive summary phase.
    if not dry_run and changed and callable(getattr(worker, "build", None)):
        try:
            if progress:
                progress("原始数据已更新，开始重建持久化图表摘要")
            summary_rebuild = rebuild_dashboard_summaries(
                schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION,
                commodities=ALL_COMMODITIES,
                from_year=chart_history_start_year(),
                # A historical-only backfill (for example 2016–2019) changes
                # the baseline of every public 2020+ window.  Rebuild through
                # the current dashboard year instead of passing an end year
                # that is earlier than the public history boundary.
                to_year=max(end.year, chart_current_year()),
                concurrency=None,
                batch_id=f"summary-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}",
            )
        except Exception as exc:  # pragma: no cover - database dependent
            summary_rebuild = {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
            }
            if progress:
                progress(f"图表摘要重建失败：{summary_rebuild['error']}")
            rolled_back: list[str] = []
            for batch_id in reversed(promoted_batch_ids):
                try:
                    rollback_material_import_batch(batch_id)
                    rolled_back.append(batch_id)
                except Exception as rollback_exc:
                    summary_rebuild.setdefault("rollbackErrors", []).append(
                        f"{batch_id}: {type(rollback_exc).__name__}: {rollback_exc}"
                    )
            if rolled_back:
                summary_rebuild["rolledBackBatches"] = rolled_back
                for item in batch_reports:
                    if item.get("batchId") in rolled_back:
                        item["status"] = "rolled_back"

    summary = BackfillSummary(
        results=results,
        dry_run=dry_run,
        mode=mode,
        manifest=manifest_result.to_report() if manifest_result else None,
        manifest_import_stats=manifest_stats,
        summary_rebuild=summary_rebuild,
        batches=batch_reports,
    )
    if report_file:
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(json.dumps(summary.to_report(), ensure_ascii=False, indent=2), encoding="utf-8")
    matrix_path = Path(os.getenv("DASHBOARD_COVERAGE_MATRIX_PATH", "").strip() or (
        report_file.parent / "coverage_matrix.json" if report_file else PROJECT_ROOT / "output" / "coverage_matrix.json"
    ))
    _write_coverage_matrix(worker, selected_commodities, year=end.year, path=matrix_path)
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="将可获取的图表数据回填到 material_records")
    parser.add_argument(
        "--commodities",
        default=",".join(ALL_COMMODITIES),
        help="逗号分隔的品类，默认：全部五个品类",
    )
    parser.add_argument(
        "--from-year",
        type=int,
        default=chart_history_start_year(),
        help="历史起始年份，默认读取 CHART_HISTORY_START_YEAR",
    )
    parser.add_argument(
        "--to-date",
        type=_parse_date,
        default=None,
        help="结束日期 YYYY-MM-DD，默认当前日期",
    )
    parser.add_argument("--force", action="store_true", help="忽略已有覆盖，重新请求所有来源")
    parser.add_argument("--refresh-stale", action="store_true", help="额外刷新超过来源频率的新鲜期记录")
    parser.add_argument("--dry-run", action="store_true", help="采集并校验但不写入数据库")
    parser.add_argument("--mode", choices=("incremental", "full"), default="incremental", help="增量缺口或全量重抓")
    parser.add_argument("--sources", default="", help="逗号分隔的来源 ID，例如 comtrade,eia")
    parser.add_argument("--metrics", default="", help="逗号分隔的指标，例如 price,imports,supply")
    parser.add_argument("--source-manifest", default="", help="官方 CSV/XLSX 来源清单 JSON；相对路径按 Manifest 所在目录解析")
    parser.add_argument("--rollback-batch", default="", help="按 batch_id 精确回滚已发布的数据批次，不重新采集")
    parser.add_argument("--report", default="", help="写入 JSON 运行报告的路径")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.rollback_batch:
            result = rollback_publication_batch(args.rollback_batch)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        with _mysql_advisory_lock():
            summary = run_backfill(
                commodities=args.commodities.split(","),
                from_year=args.from_year,
                to_date=args.to_date,
                force=args.force,
                refresh_stale=args.refresh_stale,
                dry_run=args.dry_run,
                mode=args.mode,
                sources=args.sources.split(",") if args.sources else None,
                metrics_filter=args.metrics.split(",") if args.metrics else None,
                source_manifest=args.source_manifest or None,
                report_path=args.report or None,
                progress=lambda message: print(message, flush=True),
            )
    except (RuntimeError, ValueError) as exc:
        print(f"回填失败：{exc}", file=sys.stderr)
        return 2

    mode = "预检" if summary.dry_run else "回填"
    print(
        f"{mode}完成：采集 {summary.fetched} 条，新增 {summary.inserted}，"
        f"更新 {summary.updated}，未变化 {summary.unchanged}，失败品类 {summary.failed}"
    )
    for item in summary.results:
        state = "失败：" + item.error if item.error else f"目标 {item.requested_pairs} 对，采集 {item.fetched} 条"
        print(f"- {item.commodity}: {state}")
        for warning in item.warnings:
            print(f"  警告：{warning}")
    return 1 if summary.failed or (summary.summary_rebuild or {}).get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
