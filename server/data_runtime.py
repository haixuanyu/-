"""Single-machine data maintenance and local snapshot publication.

The web process is intentionally read-only with respect to upstream sources.
This module is the only scheduled entry point that may collect data, promote
validated MySQL batches, rebuild summaries, and publish a local SQLite
generation.  A failed run leaves the active pointer and the serving database
unchanged whenever the existing batch rollback contract permits it.

Examples::

    .venv\\Scripts\\python.exe -m server.data_runtime startup-check
    .venv\\Scripts\\python.exe -m server.data_runtime daily-update
    .venv\\Scripts\\python.exe -m server.data_runtime verify-snapshot
    .venv\\Scripts\\python.exe -m server.data_runtime rollback-publication RUN_ID
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote, urlsplit

from dotenv import load_dotenv

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

try:
    from server.runtime_snapshot import (
        PublicationActive,
        SnapshotError,
        activate_snapshot,
        append_runtime_log,
        backups_root,
        bundle_request_key,
        catalog_request_key,
        chart_request_key,
        discard_snapshot,
        heartbeat_publication,
        load_current_snapshot,
        map_catalog_request_key,
        map_request_key,
        publication_guard,
        prune_snapshots,
        read_publication_state,
        read_runtime_status,
        records_request_key,
        restore_snapshot,
        runtime_root,
        snapshot_age,
        snapshot_response_records,
        snapshots_root,
        trace_request_key,
        update_publication_state,
        verify_snapshot,
        write_runtime_status,
        publish_snapshot,
        state_root,
    )
except ImportError:  # pragma: no cover - direct script compatibility
    from runtime_snapshot import (
        PublicationActive,
        SnapshotError,
        activate_snapshot,
        append_runtime_log,
        backups_root,
        bundle_request_key,
        catalog_request_key,
        chart_request_key,
        discard_snapshot,
        heartbeat_publication,
        load_current_snapshot,
        map_catalog_request_key,
        map_request_key,
        publication_guard,
        prune_snapshots,
        read_publication_state,
        read_runtime_status,
        records_request_key,
        restore_snapshot,
        runtime_root,
        snapshot_age,
        snapshot_response_records,
        snapshots_root,
        trace_request_key,
        update_publication_state,
        verify_snapshot,
        write_runtime_status,
        publish_snapshot,
        state_root,
    )


PROJECT_ROOT = resource_root()
load_dotenv(PROJECT_ROOT / ".env", override=True)


def _dashboard_calculation_version() -> str:
    try:
        from server.dashboard_data import DASHBOARD_CALCULATION_VERSION
    except ImportError:  # pragma: no cover - direct script compatibility
        from dashboard_data import DASHBOARD_CALCULATION_VERSION
    return str(DASHBOARD_CALCULATION_VERSION)


DEFAULT_SNAPSHOT_SCOPES: tuple[str | None, ...] = (None, "US", "global", "China", "crop-region")
DEFAULT_PERIODS: tuple[str, ...] = ("month", "quarter", "year")
PUBLICATION_SCHEMA_VERSION = "runtime-publication-v1"


class RuntimeMaintenanceError(RuntimeError):
    """Raised when a maintenance run cannot safely publish a generation."""


@dataclass(frozen=True)
class DatabaseConnection:
    scheme: str
    host: str
    port: int
    user: str
    database: str
    password: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_json(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json(item) for item in value]
    return value


def _canonical(value: Any) -> str:
    return json.dumps(_safe_json(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(_canonical(payload), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _runtime_base() -> Path:
    base = runtime_root()
    for directory in (base, state_root(base), snapshots_root(base / "snapshots"), backups_root(base), base / "reports"):
        directory.mkdir(parents=True, exist_ok=True)
    return base


def _run_id(prefix: str = "publication") -> str:
    return f"{prefix}-{_now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}"


def parse_database_url(value: str | None = None) -> DatabaseConnection:
    """Parse a MySQL URL without returning credentials in any report."""
    raw = str(value if value is not None else os.getenv("DATABASE_URL", "")).strip()
    if not raw:
        raise RuntimeMaintenanceError("DATABASE_URL 未配置")
    parsed = urlsplit(raw)
    scheme = str(parsed.scheme or "").lower()
    if scheme not in {"mysql", "mysql+pymysql", "mysql+mysqlconnector", "mysql+mysqldb"}:
        raise RuntimeMaintenanceError("DATABASE_URL 不是支持的 MySQL 连接")
    database = unquote(str(parsed.path or "").lstrip("/"))
    if not database:
        raise RuntimeMaintenanceError("DATABASE_URL 缺少数据库名称")
    try:
        port = int(parsed.port or 3306)
    except ValueError as exc:
        raise RuntimeMaintenanceError("DATABASE_URL 端口无效") from exc
    if not 1 <= port <= 65535:
        raise RuntimeMaintenanceError("DATABASE_URL 端口超出范围")
    return DatabaseConnection(
        scheme=scheme,
        host=str(parsed.hostname or "127.0.0.1"),
        port=port,
        user=unquote(str(parsed.username or "")),
        database=database,
        password=unquote(str(parsed.password or "")),
    )


def _mysqldump_executable() -> str:
    configured = os.getenv("MYSQLDUMP_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if path.is_file():
            return str(path)
        raise RuntimeMaintenanceError("MYSQLDUMP_PATH 不存在")
    found = shutil.which("mysqldump")
    if found:
        return found
    windows_default = Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "MySQL" / "MySQL Server 8.0" / "bin" / "mysqldump.exe"
    if windows_default.is_file():
        return str(windows_default)
    raise RuntimeMaintenanceError("未找到 mysqldump，已禁止发布")


def _backup_name(run_id: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in "-_" else "-" for char in str(run_id))
    return f"{_now().strftime('%Y%m%d%H%M%S')}-{cleaned[:80]}.sql.gz"


def create_mysql_backup(*, run_id: str, timeout_seconds: float | None = None) -> dict[str, Any]:
    """Create a compressed single-transaction dump before any promotion.

    The password is passed only in ``MYSQL_PWD`` for the child process.  It is
    never part of argv, the returned metadata, or the JSONL runtime log.
    """
    connection = parse_database_url()
    executable = _mysqldump_executable()
    directory = backups_root()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / _backup_name(run_id)
    temporary_sql = directory / f".{target.stem}.{uuid.uuid4().hex}.sql.tmp"
    command = [
        executable,
        "--single-transaction",
        "--quick",
        "--routines",
        "--events",
        "--set-gtid-purged=OFF",
        "--host", connection.host,
        "--port", str(connection.port),
        "--user", connection.user,
        connection.database,
    ]
    child_env = os.environ.copy()
    # Do not leak a URL-embedded password into the dump process environment;
    # mysqldump receives the credential only through the dedicated variable.
    child_env.pop("DATABASE_URL", None)
    if connection.password:
        child_env["MYSQL_PWD"] = connection.password
    else:
        child_env.pop("MYSQL_PWD", None)
    timeout = float(timeout_seconds or os.getenv("MYSQL_BACKUP_TIMEOUT_SECONDS", "900"))
    try:
        with temporary_sql.open("wb") as handle:
            completed = subprocess.run(
                command,
                stdout=handle,
                stderr=subprocess.PIPE,
                env=child_env,
                timeout=max(1.0, timeout),
                check=False,
            )
        if completed.returncode != 0:
            raise RuntimeMaintenanceError(f"MySQL 备份失败，退出码 {completed.returncode}")
        if not temporary_sql.stat().st_size:
            raise RuntimeMaintenanceError("MySQL 备份为空")
        digest = hashlib.sha256()
        with temporary_sql.open("rb") as source, gzip.open(target.with_suffix(".tmp.gz"), "wb", compresslevel=6) as compressed:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                compressed.write(chunk)
        compressed_target = target.with_suffix(".tmp.gz")
        os.replace(compressed_target, target)
        compressed_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest = {
            "backupFile": target.name,
            "runId": run_id,
            "createdAt": _now().isoformat(),
            "database": connection.database,
            "host": connection.host,
            "port": connection.port,
            "dumpSha256": digest.hexdigest(),
            "compressedSha256": compressed_hash,
            "sizeBytes": target.stat().st_size,
            "method": "mysqldump-single-transaction-gzip",
        }
        _atomic_json(target.with_suffix(".json"), manifest)
        return manifest
    except subprocess.TimeoutExpired as exc:
        raise RuntimeMaintenanceError("MySQL 备份超时") from exc
    except OSError as exc:
        raise RuntimeMaintenanceError("MySQL 备份文件写入失败") from exc
    finally:
        for path in (temporary_sql, target.with_suffix(".tmp.gz")):
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass


def _publication_journal_path(run_id: str, *, base: Path | None = None) -> Path:
    text = str(run_id or "").strip()
    if not text or any(char in text for char in "\\/.:"):
        raise RuntimeMaintenanceError("发布运行编号无效")
    return state_root(base or _runtime_base()) / f"publication-{text}.json"


def _write_journal(run_id: str, payload: dict[str, Any]) -> Path:
    path = _publication_journal_path(run_id)
    _atomic_json(path, {"publicationRunId": run_id, **payload})
    return path


def _read_journal(run_id: str) -> dict[str, Any] | None:
    path = _publication_journal_path(run_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _clear_exact_path(path: Path) -> None:
    resolved = path.resolve()
    expected_root = state_root().resolve()
    if resolved.parent != expected_root:
        raise RuntimeMaintenanceError("状态文件路径不安全")
    try:
        resolved.unlink()
    except FileNotFoundError:
        pass


def _pid_alive(pid: Any) -> bool:
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0 or value == os.getpid():
        return value == os.getpid()
    try:
        os.kill(value, 0)
    except (PermissionError, OSError):
        return False
    return True


def _rollback_source_batches(batch_ids: Iterable[str], *, run_id: str) -> list[dict[str, Any]]:
    from server.backfill_dashboard_data import rollback_publication_batch

    results: list[dict[str, Any]] = []
    for batch_id in reversed([str(item) for item in batch_ids if str(item).strip()]):
        try:
            results.append(rollback_publication_batch(batch_id))
        except Exception as exc:
            results.append({
                "batchId": batch_id,
                "status": "rollback_failed",
                "errorType": type(exc).__name__,
            })
            append_runtime_log({
                "event": "rollback_failed",
                "publicationRunId": run_id,
                "batchId": batch_id,
                "errorType": type(exc).__name__,
            })
    return results


def recover_interrupted_run() -> dict[str, Any]:
    """Recover a crashed publisher while preserving the active snapshot."""
    base = _runtime_base()
    publication = read_publication_state(root=base) or {}
    lock_path = state_root(base) / "publication.lock"
    if not lock_path.exists():
        return {"status": "none"}
    if _pid_alive(publication.get("pid")):
        return {"status": "active", "publicationRunId": publication.get("runId")}

    run_id = str(publication.get("runId") or "")
    journal = _read_journal(run_id) if run_id else None
    journal_status = str((journal or {}).get("status") or "").lower()
    if journal_status in {"completed", "rolled_back"}:
        # A crash after the journal was durably completed but before the
        # context manager removed its lock must not undo a successful
        # publication. It is safe to clean only the exact stale lock.
        _clear_exact_path(lock_path)
        recovery = {
            "status": "cleaned_completed_lock",
            "publicationRunId": run_id or None,
            "pointerRestored": False,
            "rollbackResults": [],
            "recoveredAt": _now().isoformat(),
        }
        append_runtime_log({"event": "completed_publication_lock_cleaned", **recovery})
        return recovery
    rollback_ids = [*(journal or {}).get("sourceBatchIds", [])]
    if (journal or {}).get("summaryBatchId"):
        rollback_ids.append(str(journal["summaryBatchId"]))
    rollback_results = _rollback_source_batches(rollback_ids, run_id=run_id or "recovery")
    previous_id = (journal or {}).get("previousSnapshotId")
    pointer_restored = False
    if previous_id:
        try:
            restore_snapshot(str(previous_id), root=snapshots_root(base / "snapshots"))
            pointer_restored = True
        except Exception as exc:
            append_runtime_log({"event": "recovery_pointer_restore_failed", "publicationRunId": run_id, "errorType": type(exc).__name__})
    _clear_exact_path(lock_path)
    recovery = {
        "status": "recovered",
        "publicationRunId": run_id or None,
        "pointerRestored": pointer_restored,
        "rollbackResults": rollback_results,
        "recoveredAt": _now().isoformat(),
    }
    append_runtime_log({"event": "publication_recovered", **recovery})
    write_runtime_status({
        "status": "recovered",
        "lastRecoveryAt": recovery["recoveredAt"],
        "lastRecoveryRunId": run_id or None,
        "lastRecoveryRollbackCount": len(rollback_results),
    }, root=base)
    return recovery


def _normalise_years(years: Iterable[int] | None, *, start: int, end: int) -> list[int]:
    if years is None:
        return list(range(start, end + 1))
    result = sorted({int(item) for item in years if start <= int(item) <= end})
    return result or [end]


def _normalise_scopes(scopes: Iterable[str | None] | None) -> list[str | None]:
    values = list(scopes if scopes is not None else DEFAULT_SNAPSHOT_SCOPES)
    result: list[str | None] = []
    for value in values:
        item = None if value is None or not str(value).strip() else str(value).strip()
        if item not in result:
            result.append(item)
    return result or [None]


def _chart_response_contract(payload: Any) -> list[str]:
    if not isinstance(payload, dict) or not isinstance(payload.get("charts"), dict):
        return ["chart_response_not_object"]
    issues: list[str] = []
    for chart_id, chart in payload["charts"].items():
        if not isinstance(chart, dict):
            issues.append(f"{chart_id}:chart_not_object")
            continue
        if not isinstance(chart.get("meta"), dict):
            issues.append(f"{chart_id}:meta_missing")
    return issues


def _map_response_contract(payload: Any, *, layer_id: str, commodity: str) -> list[str]:
    if not isinstance(payload, dict):
        return ["map_response_not_object"]
    issues: list[str] = []
    if payload.get("layerId") != layer_id:
        issues.append("layer_id_mismatch")
    if payload.get("provider") not in {"mysql", "official-reference"}:
        issues.append("map_provider_not_supported")
    if not isinstance(payload.get("items"), list):
        issues.append("items_not_list")
    if not isinstance(payload.get("warningDetails"), list):
        issues.append("warning_details_missing")
    if layer_id == "weather":
        metric = payload.get("selectedMetric")
        legend = payload.get("legend") or {}
        if metric not in {"temperature", "precipitation"}:
            issues.append("weather_metric_missing")
        if legend.get("unit") != ("mm" if metric == "precipitation" else "°C"):
            issues.append("weather_unit_mismatch")
    if layer_id == "trade-route" and str(commodity).casefold() in {"natural_gas", "天然气"}:
        if payload.get("representation") != "pipeline_network" or payload.get("detailLevel") != "schematic_pipeline":
            issues.append("natural_gas_detail_contract")
        if payload.get("provider") != "official-reference":
            issues.append("natural_gas_reference_provider_missing")
        if not payload.get("asOf") or not payload.get("coordinateBasis"):
            issues.append("natural_gas_reference_metadata_missing")
        if not isinstance(payload.get("pipelineStats"), dict):
            issues.append("natural_gas_pipeline_stats_missing")
        if "countryAggregate" in payload or "mappingStats" in payload:
            issues.append("natural_gas_trade_metadata_present")
        pipeline_items = payload.get("items") if isinstance(payload.get("items"), list) else []
        for item in pipeline_items:
            if not isinstance(item, dict) or item.get("entityType") != "pipeline":
                issues.append("natural_gas_pipeline_item_invalid")
                continue
            if any(field in item for field in ("amount", "quantity", "volume", "tradeValue")):
                issues.append("natural_gas_trade_measure_present")
            if str(item.get("statusCode") or "").casefold() != "operating":
                issues.append("natural_gas_pipeline_not_operating")
    if layer_id == "production" and payload.get("status") in {"empty", "disabled"}:
        if payload.get("disabledReason") != "no_geocoded_production_nodes":
            issues.append("production_empty_reason_missing")
    return issues


def validate_snapshot_candidate(
    responses: Iterable[dict[str, Any]],
    *,
    commodities: Iterable[str],
    years: Iterable[int],
    periods: Iterable[str] = DEFAULT_PERIODS,
    scopes: Iterable[str | None] = DEFAULT_SNAPSHOT_SCOPES,
    include_records: bool = True,
    include_maps: bool = True,
) -> dict[str, Any]:
    """Validate the in-memory candidate before it can own ``current.json``."""
    from server.dashboard_data import CHART_IDS
    expected_calculation_version = _dashboard_calculation_version()
    from server.map_data import MAP_LAYER_CATALOG

    rows = list(responses)
    chart_keys: set[str] = set()
    bundle_keys: set[str] = set()
    map_keys: set[str] = set()
    catalog_keys: set[str] = set()
    map_catalog_keys: set[str] = set()
    trace_keys: set[str] = set()
    record_keys: set[str] = set()
    issues: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            issues.append({"code": "RESPONSE_NOT_OBJECT"})
            continue
        kind = str(item.get("kind") or "").strip().lower()
        key = str(item.get("requestKey") or "")
        payload = item.get("payload")
        if kind == "chart":
            chart_keys.add(key)
            errors = _chart_response_contract(payload)
            actual_calculation_version = payload.get("calculationVersion") if isinstance(payload, dict) else None
            if actual_calculation_version is None:
                errors.append("CHART_CALCULATION_VERSION_MISSING")
            elif str(actual_calculation_version) != expected_calculation_version:
                errors.append("CHART_CALCULATION_VERSION_MISMATCH")
        elif kind == "bundle":
            bundle_keys.add(key)
            errors = []
            if not isinstance(payload, dict) or not isinstance(payload.get("windows"), dict):
                errors.append("bundle_windows_missing")
            elif "all" not in payload.get("windows", {}):
                errors.append("bundle_overview_missing")
        elif kind == "map":
            map_keys.add(key)
            filters = payload.get("filters") if isinstance(payload, dict) else {}
            errors = _map_response_contract(payload, layer_id=str(payload.get("layerId") or ""), commodity=str((filters or {}).get("commodity") or ""))
        elif kind == "trace":
            trace_keys.add(key)
            errors = [] if isinstance(payload, dict) and payload.get("chartId") else ["trace_chart_id_missing"]
        elif kind == "records":
            record_keys.add(key)
            errors = [] if isinstance(payload, dict) and isinstance(payload.get("records"), list) else ["records_contract_missing"]
        elif kind == "catalog":
            catalog_keys.add(key)
            errors = [] if isinstance(payload, dict) and isinstance(payload.get("items"), list) else ["catalog_contract_missing"]
        elif kind == "map-catalog":
            map_catalog_keys.add(key)
            errors = [] if isinstance(payload, dict) and isinstance(payload.get("layers"), list) else ["map_catalog_contract_missing"]
        else:
            errors = ["unknown_response_kind"]
        for error in errors:
            issues.append({"kind": kind, "requestKey": key, "code": error})

    commodity_list = [str(item) for item in commodities]
    year_list = [int(item) for item in years]
    period_list = [str(item) for item in periods]
    scope_list = list(scopes)
    expected_chart = len(commodity_list) * (len(year_list) + 1) * len(period_list) * len(scope_list)
    # Eight baseline business layers are stored for each commodity/year and
    # weather has one additional precipitation request.
    expected_maps = len(commodity_list) * len(year_list) * (8 + 1 if include_maps else 0)
    expected_chart_keys = {
        chart_request_key(
            commodity=commodity,
            year=year,
            period=period,
            chart_ids=CHART_IDS,
            scope=scope,
        )
        for commodity in commodity_list
        for year in [*year_list, "all"]
        for period in period_list
        for scope in scope_list
    }
    expected_trace_keys = {
        trace_request_key(
            commodity=commodity,
            year=year,
            period=period,
            chart_id=chart_id,
            scope=scope,
        )
        for commodity in commodity_list
        for year in [*year_list, "all"]
        for period in period_list
        for scope in scope_list
        for chart_id in CHART_IDS
    }
    expected_bundle_keys = {
        bundle_request_key(
            commodity=commodity,
            period=period,
            chart_ids=CHART_IDS,
            scope=scope,
        )
        for commodity in commodity_list
        for period in period_list
        for scope in scope_list
    }
    expected_map_keys = {
        map_request_key(
            layer_id=str(layer["id"]), commodity=commodity, year=year,
            measure="quantity", weather_metric=weather_metric,
            include_unmapped=False,
        )
        for commodity in commodity_list
        for year in year_list
        for layer in MAP_LAYER_CATALOG
        if str(layer["id"]) != "base"
        for weather_metric in (("temperature", "precipitation") if str(layer["id"]) == "weather" else ("temperature",))
    } if include_maps else set()
    expected_map_catalog_keys = {
        map_catalog_request_key(commodity=commodity, year=year)
        for commodity in commodity_list
        for year in year_list
    } if include_maps else set()
    missing_chart_keys = sorted(expected_chart_keys - chart_keys)
    unexpected_chart_keys = sorted(chart_keys - expected_chart_keys)
    missing_bundle_keys = sorted(expected_bundle_keys - bundle_keys)
    unexpected_bundle_keys = sorted(bundle_keys - expected_bundle_keys)
    missing_map_keys = sorted(expected_map_keys - map_keys)
    unexpected_map_keys = sorted(map_keys - expected_map_keys)
    for key in missing_chart_keys[:20]:
        issues.append({"kind": "chart", "code": "CHART_REQUEST_MISSING", "requestKey": key})
    for key in unexpected_chart_keys[:20]:
        issues.append({"kind": "chart", "code": "CHART_REQUEST_UNEXPECTED", "requestKey": key})
    for key in missing_bundle_keys[:20]:
        issues.append({"kind": "bundle", "code": "BUNDLE_REQUEST_MISSING", "requestKey": key})
    for key in unexpected_bundle_keys[:20]:
        issues.append({"kind": "bundle", "code": "BUNDLE_REQUEST_UNEXPECTED", "requestKey": key})
    for key in missing_map_keys[:20]:
        issues.append({"kind": "map", "code": "MAP_REQUEST_MISSING", "requestKey": key})
    for key in unexpected_map_keys[:20]:
        issues.append({"kind": "map", "code": "MAP_REQUEST_UNEXPECTED", "requestKey": key})
    if catalog_request_key() not in catalog_keys:
        issues.append({"kind": "catalog", "code": "CATALOG_REQUEST_MISSING", "requestKey": catalog_request_key()})
    for key in sorted(expected_map_catalog_keys - map_catalog_keys)[:20]:
        issues.append({"kind": "map-catalog", "code": "MAP_CATALOG_REQUEST_MISSING", "requestKey": key})
    if trace_keys != expected_trace_keys:
        for key in sorted(expected_trace_keys - trace_keys)[:20]:
            issues.append({"kind": "trace", "code": "TRACE_REQUEST_MISSING", "requestKey": key})
        for key in sorted(trace_keys - expected_trace_keys)[:20]:
            issues.append({"kind": "trace", "code": "TRACE_REQUEST_UNEXPECTED", "requestKey": key})
    result = {
        "valid": not issues and chart_keys == expected_chart_keys and bundle_keys == expected_bundle_keys and (not include_maps or map_keys == expected_map_keys),
        "responseCount": len(rows),
        "counts": {
            "chart": len(chart_keys),
            "bundle": len(bundle_keys),
            "trace": len(trace_keys),
            "records": len(record_keys),
            "map": len(map_keys),
            "catalog": len(catalog_keys),
            "mapCatalog": len(map_catalog_keys),
        },
        "expected": {
            "chartResponses": expected_chart,
            "bundleResponses": len(expected_bundle_keys),
            "mapResponses": expected_maps,
            "baselineChartCombinations": len(commodity_list) * len(year_list) * 16,
            "baselineMapRequests": len(commodity_list) * len(year_list) * 8,
        },
        "issues": issues[:500],
    }
    if include_records and not record_keys:
        result["valid"] = False
        result["issues"].append({"code": "RECORD_SNAPSHOT_MISSING"})
    if include_maps and not map_catalog_keys:
        result["valid"] = False
        result["issues"].append({"code": "MAP_CATALOG_SNAPSHOT_MISSING"})
    if not catalog_keys:
        result["valid"] = False
        result["issues"].append({"code": "COMMODITY_CATALOG_SNAPSHOT_MISSING"})
    return result


def build_snapshot_responses(
    *,
    commodities: Iterable[str] | None = None,
    years: Iterable[int] | None = None,
    scopes: Iterable[str | None] | None = None,
    periods: Iterable[str] = DEFAULT_PERIODS,
    include_records: bool | None = None,
    include_maps: bool = True,
    progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build all exact chart/detail/map request keys from the live database."""
    from server.dashboard_data import (
        ALL_COMMODITIES,
        CHART_IDS,
        DASHBOARD_CALCULATION_VERSION,
        build_commodity_catalog,
        build_dashboard_payload,
        chart_current_year,
        chart_history_start_year,
    )
    from server.dashboard_summary import DEFAULT_SUMMARY_SCHEMA_VERSION, compact_dashboard_payload, summary_cache_key
    from server.map_data import MAP_LAYER_CATALOG, MapDataService

    selected_commodities = [str(item).strip() for item in (commodities or ALL_COMMODITIES) if str(item).strip() in ALL_COMMODITIES]
    selected_commodities = list(dict.fromkeys(selected_commodities)) or list(ALL_COMMODITIES)
    current_year = chart_current_year()
    selected_years = _normalise_years(years, start=chart_history_start_year(), end=current_year)
    selected_scopes = _normalise_scopes(scopes)
    selected_periods = [str(item) for item in periods if str(item) in DEFAULT_PERIODS] or list(DEFAULT_PERIODS)
    include_records_value = (
        include_records
        if include_records is not None
        else os.getenv("RUNTIME_SNAPSHOT_INCLUDE_RECORDS", "true").strip().lower() not in {"0", "false", "no", "off"}
    )
    responses: list[dict[str, Any]] = []
    generated_at = _now()
    chart_response_count = 0
    trace_response_count = 0
    record_response_count = 0
    map_response_count = 0
    map_catalog_response_count = 0
    bundle_windows: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = {}
    bundle_generated: dict[tuple[str, str, str], datetime] = {}

    # The catalog is captured once per generation and is independent from the
    # selected chart scope.  The full product list remains visible even when a
    # product has a documented coverage gap.
    catalog_payload = {
        "items": build_commodity_catalog(refresh=True),
        "updatedAt": generated_at.isoformat(),
        "dataMode": "live",
    }
    responses.append({"kind": "catalog", "requestKey": catalog_request_key(), "payload": catalog_payload})

    for scope in selected_scopes:
        for commodity in selected_commodities:
            for year in [*selected_years, "all"]:
                for period in selected_periods:
                    if progress:
                        progress(f"生成图表快照 {commodity}/{year}/{period}/{scope or 'default'}")
                    payload = build_dashboard_payload(
                        commodity=commodity,
                        year=year,
                        period=period,
                        chart_ids=list(CHART_IDS),
                        scope=scope,
                        refresh=False,
                        allow_external=False,
                    )
                    if not isinstance(payload, dict):
                        raise RuntimeMaintenanceError("图表构建返回格式无效")
                    request_key = chart_request_key(
                        commodity=commodity,
                        year=year,
                        period=period,
                        chart_ids=CHART_IDS,
                        scope=scope,
                    )
                    responses.append({"kind": "chart", "requestKey": request_key, "payload": payload})
                    chart_response_count += 1
                    numeric_year = chart_current_year() if year == "all" else int(year)
                    compact_key = summary_cache_key(
                        commodity=commodity,
                        year=year,
                        period=period,
                        chart_ids=CHART_IDS,
                        schema_version=os.getenv("DASHBOARD_SUMMARY_SCHEMA_VERSION", DEFAULT_SUMMARY_SCHEMA_VERSION),
                    )
                    compact, traces = compact_dashboard_payload(
                        compact_key,
                        payload,
                        generated_at,
                        sparse=year != "all",
                    )
                    bundle_key = (str(scope or ""), commodity, period)
                    compact_query = dict(compact.get("query") or {})
                    compact_query.update({"commodity": commodity, "year": year, "period": period, "scope": scope, "chartIds": list(CHART_IDS)})
                    compact["query"] = compact_query
                    bundle_windows.setdefault(bundle_key, {})[str(year)] = compact
                    bundle_generated[bundle_key] = generated_at
                    for trace in traces:
                        chart_id = str(trace.get("chart_id") or "").upper()
                        trace_payload = dict(trace.get("payload") or {})
                        query = dict(trace_payload.get("query") or {})
                        query.update({"commodity": commodity, "year": year, "period": period, "scope": scope})
                        trace_payload["query"] = query
                        responses.append({
                            "kind": "trace",
                            "requestKey": trace_request_key(
                                commodity=commodity,
                                year=year,
                                period=period,
                                chart_id=chart_id,
                                scope=scope,
                            ),
                            "payload": trace_payload,
                        })
                        trace_response_count += 1

    bundle_response_count = 0
    for (scope_key, commodity, period), windows in bundle_windows.items():
        years = sorted((year for year in windows if year != "all"), key=lambda value: int(value))
        available_years = years + (["all"] if "all" in windows else [])
        bundle_payload = {
            "query": {
                "commodity": commodity,
                "period": period,
                "scope": scope_key or None,
                "chartIds": list(CHART_IDS),
            },
            "availableYears": available_years,
            "windows": {year: windows[year] for year in available_years},
            "cache": {
                "status": "bundle-summary",
                "generatedAt": bundle_generated[(scope_key, commodity, period)].isoformat(),
                "staleAt": None,
                "refreshing": False,
            },
        }
        responses.append({
            "kind": "bundle",
            "requestKey": bundle_request_key(
                commodity=commodity,
                period=period,
                chart_ids=CHART_IDS,
                scope=scope_key or None,
            ),
            "payload": bundle_payload,
        })
        bundle_response_count += 1

    if include_records_value:
        # Detail responses are all-history and do not use the chart scope. The
        # request key still contains commodity, chart, page and page size so a
        # page can never borrow a different product's evidence records.
        from server.main import _query_dashboard_records

        for commodity in selected_commodities:
            for chart_id in CHART_IDS:
                # Fetch each chart's complete detail set once.  The endpoint
                # is paginated for the browser, but repeating the same count,
                # source and row query for every page made a large C02 history
                # unnecessarily slow to snapshot.
                full_payload = _query_dashboard_records(
                    chart_id=chart_id,
                    commodity=commodity,
                    page=1,
                    page_size=1_000_000,
                )
                full_records = list(full_payload.get("records") or [])
                total = int(full_payload.get("total") or len(full_records))
                for page_size in (50, 100):
                    total_pages = max(1, (total + page_size - 1) // page_size)
                    for page in range(1, total_pages + 1):
                        if progress:
                            progress(f"生成详情快照 {commodity}/{chart_id}/page-{page}/size-{page_size}")
                        start = (page - 1) * page_size
                        payload = {
                            **full_payload,
                            "page": page,
                            "pageSize": page_size,
                            "totalPages": total_pages,
                            "records": full_records[start:start + page_size],
                        }
                        responses.append({
                            "kind": "records",
                            "requestKey": records_request_key(chart_id=chart_id, commodity=commodity, page=page, page_size=page_size),
                            "payload": payload,
                        })
                        record_response_count += 1

    map_service = MapDataService()
    map_layer_ids = [str(item["id"]) for item in MAP_LAYER_CATALOG if str(item["id"]) != "base"]
    if include_maps:
        for commodity in selected_commodities:
            for year in selected_years:
                if progress:
                    progress(f"生成地图目录快照 {commodity}/{year}")
                catalog = {
                    "version": "mysql-map-v1",
                    "coordinateSystem": "EPSG:4326",
                    "filters": {"commodity": commodity, "year": year},
                    "layers": map_service.catalog(commodity=commodity, year=year),
                }
                responses.append({
                    "kind": "map-catalog",
                    "requestKey": map_catalog_request_key(commodity=commodity, year=year),
                    "payload": catalog,
                })
                map_catalog_response_count += 1
                for layer_id in map_layer_ids:
                    metrics = ("temperature", "precipitation") if layer_id == "weather" else ("temperature",)
                    for weather_metric in metrics:
                        if progress:
                            progress(f"生成地图快照 {commodity}/{year}/{layer_id}/{weather_metric}")
                        payload = map_service.get_layer(
                            layer_id,
                            commodity=commodity,
                            year=year,
                            measure="quantity",
                            weather_metric=weather_metric,
                            include_unmapped=False,
                        )
                        responses.append({
                            "kind": "map",
                            "requestKey": map_request_key(
                                layer_id=layer_id,
                                commodity=commodity,
                                year=year,
                                measure="quantity",
                                weather_metric=weather_metric,
                                include_unmapped=False,
                            ),
                            "payload": payload,
                        })
                        map_response_count += 1

    metadata = {
        "publicationSchemaVersion": PUBLICATION_SCHEMA_VERSION,
        "calculationVersion": str(DASHBOARD_CALCULATION_VERSION),
        "createdBy": "server.data_runtime",
        "host": socket.gethostname(),
        "commodities": selected_commodities,
        "years": selected_years,
        "periods": selected_periods,
        "scopes": selected_scopes,
        "includeRecords": bool(include_records_value),
        "includeMaps": bool(include_maps),
        "chartResponseCount": chart_response_count,
        "traceResponseCount": trace_response_count,
        "recordResponseCount": record_response_count,
        "mapResponseCount": map_response_count,
        "mapCatalogResponseCount": map_catalog_response_count,
        "bundleResponseCount": bundle_response_count,
        "sourceProvider": "mysql",
        "definitionVersion": os.getenv("DASHBOARD_DATA_DEFINITION_VERSION", "dashboard-data-contract-v2"),
        "generatedAt": generated_at.isoformat(),
    }
    return responses, metadata


def publish_runtime_snapshot(
    *,
    run_id: str,
    commodities: Iterable[str] | None = None,
    years: Iterable[int] | None = None,
    scopes: Iterable[str | None] | None = None,
    include_records: bool | None = None,
    include_maps: bool = True,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Build, contract-check and atomically activate a verified snapshot."""
    snapshot_directory = snapshots_root()
    try:
        previous_snapshot = load_current_snapshot(root=snapshot_directory)
    except SnapshotError:
        previous_snapshot = None
    responses, metadata = build_snapshot_responses(
        commodities=commodities,
        years=years,
        scopes=scopes,
        include_records=include_records,
        include_maps=include_maps,
        progress=progress,
    )
    selected_commodities = metadata["commodities"]
    selected_years = metadata["years"]
    selected_scopes = metadata["scopes"]
    audit = validate_snapshot_candidate(
        responses,
        commodities=selected_commodities,
        years=selected_years,
        scopes=selected_scopes,
        include_records=metadata["includeRecords"],
        include_maps=metadata["includeMaps"],
    )
    metadata["candidateAudit"] = audit
    if not audit["valid"]:
        raise RuntimeMaintenanceError(f"候选快照审计失败：{audit['issues'][:10]}")
    candidate = publish_snapshot(
        responses,
        snapshot_id=f"{run_id}-snapshot",
        metadata=metadata,
        root=snapshots_root(),
        activate=False,
    )
    try:
        # ``publish_snapshot`` already ran SQLite and payload hash checks. A
        # second full verification before activation catches filesystem-level
        # damage between the write and the pointer switch.
        candidate_verification = verify_snapshot_file(candidate)
        if not candidate_verification.get("valid"):
            raise RuntimeMaintenanceError(f"候选快照文件验证失败：{candidate_verification.get('reason')}")
        activated = activate_snapshot(candidate, root=snapshots_root())
        active_verification = verify_runtime_snapshot()
        if not active_verification.get("valid"):
            raise RuntimeMaintenanceError("快照切换后的健康检查失败")
        return {**activated, "candidateAudit": audit, "verification": active_verification}
    except Exception:
        try:
            current_snapshot = load_current_snapshot(root=snapshot_directory)
            if current_snapshot and current_snapshot.get("snapshotId") == candidate.get("snapshotId"):
                if previous_snapshot:
                    restore_snapshot(str(previous_snapshot["snapshotId"]), root=snapshot_directory)
                else:
                    # There was no usable pointer before the first
                    # publication. Remove only this exact pointer so a
                    # failed health check can never leave the bad candidate
                    # as the next process's source of truth.
                    pointer_path = snapshot_directory / "current.json"
                    if pointer_path.is_file():
                        pointer_path.unlink()
            discard_snapshot(candidate, root=snapshot_directory)
        except Exception:
            pass
        raise


def verify_snapshot_file(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Verify a candidate manifest without changing ``current.json``."""
    path = Path(snapshot["sqlitePath"])
    manifest_path = Path(snapshot.get("manifestPath") or "")
    if not path.is_file():
        return {"valid": False, "reason": "sqlite_missing"}
    if not manifest_path.is_file():
        return {"valid": False, "reason": "manifest_missing"}
    expected_manifest_hash = str(snapshot.get("manifestSha256") or "")
    if expected_manifest_hash:
        manifest_hash = hashlib.sha256(
            manifest_path.read_bytes()
        ).hexdigest()
        # The JSON bytes are canonicalized when the manifest is written. The
        # candidate may also be returned by callers that omit the derived
        # hash, so only enforce this check when it is available.
        if manifest_hash != expected_manifest_hash:
            try:
                manifest_hash = hashlib.sha256(
                    json.dumps(
                        json.loads(manifest_path.read_text(encoding="utf-8")),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
            except (OSError, ValueError, TypeError):
                return {"valid": False, "reason": "manifest_hash_mismatch"}
            if manifest_hash != expected_manifest_hash:
                return {"valid": False, "reason": "manifest_hash_mismatch"}
    if str(snapshot.get("fileSha256")) != hashlib.sha256(path.read_bytes()).hexdigest():
        return {"valid": False, "reason": "file_hash_mismatch"}
    import sqlite3

    checked = 0
    connection = None
    try:
        connection = sqlite3.connect(str(path), timeout=5.0)
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            return {"valid": False, "reason": "integrity_check_failed"}
        for row in connection.execute("SELECT payload, content_hash FROM responses"):
            raw = zlib.decompress(bytes(row[0]))
            if hashlib.sha256(raw).hexdigest() != str(row[1]):
                return {"valid": False, "reason": "payload_hash_mismatch"}
            checked += 1
    except Exception as exc:
        return {"valid": False, "reason": type(exc).__name__}
    finally:
        if connection is not None:
            connection.close()
    return {"valid": True, "responseCount": checked, "snapshotId": snapshot.get("snapshotId")}


def verify_runtime_snapshot(*, root: Path | str | None = None) -> dict[str, Any]:
    """Verify the immutable snapshot and its dashboard calculation contract."""
    verification = verify_snapshot(root=root)
    if not verification.get("valid"):
        return verification
    snapshot = load_current_snapshot(root=root)
    expected = _dashboard_calculation_version()
    actual = snapshot.get("calculationVersion") if snapshot else None
    result = {
        **verification,
        "calculationVersion": actual,
        "expectedCalculationVersion": expected,
        "calculationVersionStatus": "current" if actual == expected else "stale",
    }
    if actual != expected:
        result.update({
            "valid": False,
            "reason": "calculation_version_mismatch",
        })
    return result


def _database_probe() -> dict[str, Any]:
    """Use the existing health probe while keeping data_runtime import-safe."""
    try:
        from server.main import _probe_database

        return dict(_probe_database())
    except Exception as exc:
        return {"status": "error", "errorType": type(exc).__name__}


def _status_payload() -> dict[str, Any]:
    base = _runtime_base()
    database = _database_probe()
    try:
        snapshot = load_current_snapshot()
        age = snapshot_age(snapshot)
        actual_calculation_version = snapshot.get("calculationVersion") if snapshot else None
        expected_calculation_version = _dashboard_calculation_version()
        current_snapshot = {
            "status": "ok" if snapshot and actual_calculation_version == expected_calculation_version else "stale" if snapshot else "missing",
            "available": bool(snapshot),
            "snapshotId": snapshot.get("snapshotId") if snapshot else None,
            "generatedAt": snapshot.get("createdAt") if snapshot else None,
            "calculationVersion": actual_calculation_version,
            "expectedCalculationVersion": expected_calculation_version,
            "calculationVersionStatus": "current" if actual_calculation_version == expected_calculation_version else "stale" if snapshot else "missing",
            **age,
            "responseCount": snapshot.get("responseCount", 0) if snapshot else 0,
        }
    except SnapshotError as exc:
        snapshot = None
        current_snapshot = {"status": "error", "available": False, "errorType": type(exc).__name__}
    publication = read_publication_state(root=base) or {}
    runtime_status = read_runtime_status(root=base) or {}
    next_run_at = runtime_status.get("nextRunAt") or _next_daily_run().isoformat()
    backup_dir = backups_root(base)
    backups = sorted((item for item in backup_dir.glob("*.sql.gz") if item.is_file()), key=lambda item: item.stat().st_mtime, reverse=True)
    return {
        "status": "publishing" if publication.get("status") == "publishing" else "ready" if database.get("status") == "ok" else "degraded" if current_snapshot.get("available") else "unavailable",
        "mode": "live" if database.get("status") == "ok" else "snapshot-read-only" if current_snapshot.get("available") else "unavailable",
        "database": {
            "status": database.get("status"),
            "schemaReady": database.get("schemaReady"),
            "latencyMs": database.get("latencyMs"),
        },
        "currentSnapshot": current_snapshot,
        "publication": {
            "status": publication.get("status", "idle"),
            "runId": publication.get("runId"),
            "startedAt": publication.get("startedAt"),
            "heartbeatAt": publication.get("heartbeatAt"),
        },
        "latestRun": {
            key: runtime_status.get(key)
            for key in ("status", "publicationRunId", "lastSuccessAt", "lastFailureAt", "lastFailureCode", "nextRunAt", "snapshotId", "updatedAt")
            if key in runtime_status
        },
        "nextRunAt": next_run_at,
        "backups": {
            "count": len(backups),
            "latestName": backups[0].name if backups else None,
            "retention": "30d_or_12_successful_runs",
        },
        "checkedAt": _now().isoformat(),
    }


def run_startup_check(*, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Validate runtime state and bootstrap a snapshot only when necessary."""
    recovery = recover_interrupted_run()
    base = _runtime_base()
    try:
        active = load_current_snapshot(verify_hash=True)
        snapshot_check = verify_runtime_snapshot()
    except SnapshotError as exc:
        active = None
        snapshot_check = {"valid": False, "reason": type(exc).__name__}
    if active and snapshot_check.get("valid"):
        result = {"status": "checked", "snapshot": snapshot_check, "recovery": recovery}
        write_runtime_status({
            "status": "success",
            "lastSuccessAt": _now().isoformat(),
            "lastSuccessAction": "startup-check",
            "snapshotId": active.get("snapshotId"),
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        return result
    database = _database_probe()
    if database.get("status") != "ok":
        result = {"status": "degraded", "reason": "snapshot_missing_or_invalid_and_database_unavailable", "database": {"status": database.get("status")}, "recovery": recovery}
        write_runtime_status({
            "status": "failed",
            "lastFailureAt": _now().isoformat(),
            "lastFailureCode": "NO_VALID_SNAPSHOT",
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        return result
    run_id = _run_id("bootstrap")
    try:
        with publication_guard(run_id, root=base):
            _write_journal(run_id, {"status": "publishing", "previousSnapshotId": active.get("snapshotId") if active else None, "sourceBatchIds": []})
            if progress:
                progress("当前快照缺失或损坏，开始从已审计数据库生成初始快照")
            result_snapshot = publish_runtime_snapshot(run_id=run_id, progress=progress)
            _write_journal(run_id, {"status": "completed", "snapshotId": result_snapshot.get("snapshotId"), "previousSnapshotId": active.get("snapshotId") if active else None, "sourceBatchIds": [], "completedAt": _now().isoformat()})
        result = {"status": "bootstrapped", "snapshotId": result_snapshot.get("snapshotId"), "recovery": recovery}
        write_runtime_status({
            "status": "success",
            "lastSuccessAt": _now().isoformat(),
            "lastSuccessAction": "startup-check",
            "snapshotId": result_snapshot.get("snapshotId"),
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        return result
    except Exception as exc:
        write_runtime_status({
            "status": "failed",
            "lastFailureAt": _now().isoformat(),
            "lastFailureCode": type(exc).__name__,
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        append_runtime_log({"event": "startup_check_failed", "publicationRunId": run_id, "errorType": type(exc).__name__})
        return {"status": "failed", "reason": type(exc).__name__, "recovery": recovery}


def run_daily_update(*, preflight: bool = False, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Back up, collect, promote, audit and publish one complete generation."""
    base = _runtime_base()
    recovery = recover_interrupted_run()
    run_id = _run_id("daily")
    try:
        previous = load_current_snapshot() if (snapshots_root()).joinpath("current.json").is_file() else None
    except SnapshotError:
        previous = None
    if preflight:
        from server.backfill_dashboard_data import run_backfill

        summary = run_backfill(
            dry_run=True,
            from_year=int(os.getenv("CHART_HISTORY_START_YEAR", "2020")),
            report_path=base / "reports" / f"preflight-{run_id}.json",
            progress=progress,
        )
        preflight_pass = summary.failed == 0 and (summary.summary_rebuild or {}).get("status", "completed") != "failed"
        result = {"status": "preflight", "runId": run_id, "preflightPass": preflight_pass, "backfill": summary.to_report(), "recovery": recovery}
        write_runtime_status({
            "status": "success" if preflight_pass else "failed",
            "lastSuccessAt": _now().isoformat() if preflight_pass else None,
            "lastFailureAt": None if preflight_pass else _now().isoformat(),
            "lastFailureCode": None if preflight_pass else "PREFLIGHT_FAILED",
            "lastSuccessAction": "daily-preflight",
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        return result

    backup = None
    promoted_batches: list[str] = []
    summary_batch_id: str | None = None
    candidate: dict[str, Any] | None = None
    try:
        with publication_guard(run_id, root=base):
            backup = create_mysql_backup(run_id=run_id)
            journal_payload = {
                "status": "publishing",
                "previousSnapshotId": previous.get("snapshotId") if previous else None,
                "sourceBatchIds": [],
                "summaryBatchId": None,
                "backupFile": backup.get("backupFile") if backup else None,
            }
            _write_journal(run_id, journal_payload)
            write_runtime_status({"status": "publishing", "publicationRunId": run_id, "lastBackupName": backup.get("backupFile") if backup else None}, root=base)
            from server.backfill_dashboard_data import run_backfill

            summary = run_backfill(
                from_year=int(os.getenv("CHART_HISTORY_START_YEAR", "2020")),
                refresh_stale=True,
                report_path=base / "reports" / f"daily-{run_id}.json",
                progress=progress,
            )
            promoted_batches = [
                str(item.get("batchId"))
                for item in summary.batches
                if item.get("status") == "active" and not item.get("idempotent") and item.get("batchId")
            ]
            summary_batch_id = (summary.summary_rebuild or {}).get("batchId") if summary.summary_rebuild else None
            _write_journal(run_id, {
                **journal_payload,
                "sourceBatchIds": promoted_batches,
                "summaryBatchId": summary_batch_id,
                "backfillStatus": "completed" if not summary.failed else "partial",
            })
            heartbeat_publication(run_id, root=base, sourceBatchIds=promoted_batches, summaryBatchId=summary_batch_id)
            candidate = publish_runtime_snapshot(run_id=run_id, progress=progress)
            _write_journal(run_id, {
                **journal_payload,
                "sourceBatchIds": promoted_batches,
                "summaryBatchId": summary_batch_id,
                "snapshotId": candidate.get("snapshotId"),
                "status": "completed",
                "completedAt": _now().isoformat(),
            })
            prune_result = prune_snapshots(
                retain_days=int(os.getenv("RUNTIME_SNAPSHOT_RETAIN_DAYS", "30")),
                retain_successful=int(os.getenv("RUNTIME_SNAPSHOT_RETAIN_RUNS", "12")),
            )
        result = {
            "status": "completed",
            "runId": run_id,
            "backup": backup,
            "snapshotId": candidate.get("snapshotId") if candidate else None,
            "promotedBatchIds": promoted_batches,
            "summaryBatchId": summary_batch_id,
            "prune": prune_result,
            "recovery": recovery,
        }
        write_runtime_status({
            "status": "success",
            "publicationRunId": run_id,
            "lastSuccessAt": _now().isoformat(),
            "lastSuccessAction": "daily-update",
            "snapshotId": result["snapshotId"],
            "nextRunAt": _next_daily_run().isoformat(),
        }, root=base)
        append_runtime_log({"event": "publication_completed", **{key: value for key, value in result.items() if key not in {"backup"}}})
        return result
    except PublicationActive as exc:
        write_runtime_status({"status": "skipped", "lastFailureAt": _now().isoformat(), "lastFailureCode": "PUBLICATION_ALREADY_ACTIVE", "publicationRunId": run_id}, root=base)
        return {"status": "skipped", "reason": "publication_already_active", "publication": exc.state}
    except Exception as exc:
        # The pointer remains unchanged if candidate publication did not
        # activate. If it did activate and the post-check failed, restore the
        # exact previous generation before compensating the MySQL batches.
        # Reacquire the publication guard for compensation: otherwise the
        # first context manager would release its lock before the database
        # rollback finished, allowing a live reader to observe a half-reverted
        # batch.
        rollback_results: list[dict[str, Any]] = []
        try:
            with publication_guard(run_id, root=base):
                if previous and candidate and candidate.get("snapshotId"):
                    try:
                        current = load_current_snapshot()
                        if current and current.get("snapshotId") == candidate.get("snapshotId"):
                            restore_snapshot(str(previous["snapshotId"]), root=snapshots_root())
                    except Exception:
                        pass
                rollback_ids = [*promoted_batches]
                if summary_batch_id:
                    rollback_ids.append(str(summary_batch_id))
                rollback_results = _rollback_source_batches(rollback_ids, run_id=run_id) if rollback_ids else []
                try:
                    if candidate:
                        discard_snapshot(candidate, root=snapshots_root())
                except Exception:
                    pass
        except PublicationActive:
            append_runtime_log({
                "event": "rollback_deferred_publication_lock",
                "publicationRunId": run_id,
                "errorType": "PublicationActive",
            })
        else:
            try:
                update_publication_state(
                    run_id=run_id,
                    status="failed",
                    root=base,
                    finishedAt=_now().isoformat(),
                    failureType=type(exc).__name__,
                    rollbackCount=len(rollback_results),
                )
            except Exception as state_exc:
                append_runtime_log({
                    "event": "publication_failure_state_write_failed",
                    "publicationRunId": run_id,
                    "errorType": type(state_exc).__name__,
                })
        failure = {
            "status": "failed",
            "runId": run_id,
            "failureCode": type(exc).__name__,
            "rollbackCount": len(rollback_results),
            "rollbackResults": rollback_results,
            "recovery": recovery,
        }
        write_runtime_status({"status": "failed", "publicationRunId": run_id, "lastFailureAt": _now().isoformat(), "lastFailureCode": type(exc).__name__, "nextRunAt": _next_daily_run().isoformat()}, root=base)
        append_runtime_log({"event": "publication_failed", **failure})
        return failure


def _next_daily_run(now: datetime | None = None) -> datetime:
    current = now or _now()
    # The scheduler uses local Beijing time; this value is informational only.
    from zoneinfo import ZoneInfo

    local = current.astimezone(ZoneInfo("Asia/Shanghai"))
    target = local.replace(hour=3, minute=30, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return target.astimezone(timezone.utc)


def run_rollback_publication(run_id: str) -> dict[str, Any]:
    base = _runtime_base()
    journal = _read_journal(run_id)
    if not journal:
        raise RuntimeMaintenanceError("找不到发布运行记录")
    operation_id = _run_id("rollback")
    with publication_guard(operation_id, root=base):
        rollback_ids = [*journal.get("sourceBatchIds", [])]
        if journal.get("summaryBatchId"):
            rollback_ids.append(str(journal["summaryBatchId"]))
        rollback_results = _rollback_source_batches(rollback_ids, run_id=run_id)
        previous_id = journal.get("previousSnapshotId")
        pointer = None
        if previous_id:
            pointer = restore_snapshot(str(previous_id), root=snapshots_root())
        result = {
            "status": "rolled_back",
            "publicationRunId": run_id,
            "operationId": operation_id,
            "pointerSnapshotId": pointer.get("snapshotId") if pointer else None,
            "rollbackResults": rollback_results,
        }
        _write_journal(run_id, {**journal, "status": "rolled_back", "rollbackAt": _now().isoformat(), "rollbackOperationId": operation_id})
    write_runtime_status({"status": "success", "lastSuccessAt": _now().isoformat(), "lastSuccessAction": "rollback-publication", "snapshotId": result.get("pointerSnapshotId")}, root=base)
    append_runtime_log({"event": "publication_rolled_back", **result})
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Wuziditu 单机数据运行时维护入口")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("startup-check", help="校验状态，缺少有效快照时从当前数据库生成初始快照")
    daily = sub.add_parser("daily-update", help="备份、更新、审计并发布新快照")
    daily.add_argument("--preflight", action="store_true", help="仅采集并校验，不写数据库、不备份、不发布")
    sub.add_parser("status", help="查看脱敏运行状态")
    sub.add_parser("verify-snapshot", help="验证当前快照指针、文件和响应哈希")
    rollback = sub.add_parser("rollback-publication", help="按发布运行编号回滚数据批次并恢复旧快照指针")
    rollback.add_argument("run_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    progress = lambda message: print(message, flush=True)
    try:
        if args.command == "startup-check":
            result = run_startup_check(progress=progress)
        elif args.command == "daily-update":
            result = run_daily_update(preflight=bool(args.preflight), progress=progress)
        elif args.command == "status":
            result = _status_payload()
        elif args.command == "verify-snapshot":
            result = verify_runtime_snapshot()
        elif args.command == "rollback-publication":
            result = run_rollback_publication(args.run_id)
        else:  # pragma: no cover
            raise RuntimeMaintenanceError("未知维护命令")
    except (RuntimeMaintenanceError, SnapshotError) as exc:
        result = {"status": "failed", "failureCode": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(_safe_json(result), ensure_ascii=False, indent=2))
    return 0 if (
        result.get("valid") is True
        or str(result.get("status")) in {"ready", "checked", "bootstrapped", "completed", "success", "rolled_back"}
        or (str(result.get("status")) == "preflight" and result.get("preflightPass") is True)
    ) else 1


if __name__ == "__main__":  # pragma: no cover - CLI wrapper
    raise SystemExit(main())
