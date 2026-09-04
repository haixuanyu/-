"""Staged, auditable material-record imports.

The dashboard serves ``material_records`` directly for compatibility with the
existing API.  This module adds an import envelope around that table: records
are validated and staged first, every changed row is snapshotted, and the
serving table is changed only by an atomic promotion.  A later rollback uses
the stored before/after payloads and never relies on a best-effort re-fetch.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlparse

from sqlmodel import select

try:  # pragma: no cover - direct script compatibility
    from .material_store import (
        MaterialImportBatch,
        MaterialRecord,
        MaterialRecordRevision,
        MaterialRecordStage,
        ensure_material_import_schema,
        get_session,
    )
except ImportError:  # pragma: no cover
    from material_store import (
        MaterialImportBatch,
        MaterialRecord,
        MaterialRecordRevision,
        MaterialRecordStage,
        ensure_material_import_schema,
        get_session,
    )


IMPORT_FIELDS = (
    "record_id",
    "category",
    "sub_category",
    "region",
    "metric_type",
    "value",
    "unit",
    "period",
    "source",
    "source_url",
    "confidence",
    "geo_scale",
    "mom_change",
    "yoy_change",
    "fetched_at",
    "raw_metadata",
    "geo_ref",
)


class MaterialImportError(ValueError):
    """Raised when a staged material import cannot be trusted."""


@dataclass(frozen=True)
class BatchPromotionResult:
    batch_id: str
    status: str
    total: int
    inserted: int
    updated: int
    unchanged: int
    deleted: int
    validation: dict[str, Any]
    idempotent: bool = False

    def to_report(self) -> dict[str, Any]:
        return {
            "batchId": self.batch_id,
            "status": self.status,
            "total": self.total,
            "inserted": self.inserted,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "deleted": self.deleted,
            "validation": self.validation,
            "idempotent": self.idempotent,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@contextmanager
def _session_context(session_factory=None):
    """Allow isolated SQLite tests to provide their own session factory."""
    if session_factory is None:
        with get_session() as session:
            yield session
        return
    with session_factory() as session:
        yield session


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"无法序列化类型：{type(value).__name__}")


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _canonical(value: Any) -> str:
    """Serialize a value deterministically for batch/revision hashes.

    MySQL's JSON codec may parse a decimal float and return the adjacent
    binary float (for example ``429263.72785812395`` becomes
    ``429263.7278581239``).  Hashing the provider object before the insert and
    the JSON object after a round trip must not turn that harmless conversion
    into a failed import.  Hash-only float normalisation keeps the stored
    numeric value untouched while using a stable, 15-significant-digit
    representation for identity and before/after comparisons.
    """

    def normalise(item: Any) -> Any:
        if isinstance(item, float):
            if not math.isfinite(item):
                return str(item)
            return format(item, ".15g")
        if isinstance(item, datetime):
            return item.isoformat()
        if isinstance(item, dict):
            return {str(key): normalise(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [normalise(child) for child in item]
        return item

    return json.dumps(normalise(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default)


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def record_payload(record: Any) -> dict[str, Any]:
    """Return the JSON-safe serving-table fields for a dict or SQLModel row."""
    if isinstance(record, MaterialRecord):
        values = {field: getattr(record, field) for field in IMPORT_FIELDS}
    else:
        values = {field: record.get(field) for field in IMPORT_FIELDS}
    return _json_safe(values)


def _metadata(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("raw_metadata")
    return value if isinstance(value, dict) else {}


def natural_key(record: dict[str, Any]) -> str:
    """Stable identity excluding values and provenance timestamps."""
    metadata = _metadata(record)
    dimensions = {
        "region": record.get("region"),
        **{
            key: metadata.get(key)
            for key in (
                "reporterCode", "partnerCode", "originCode", "destinationCode",
                "flow", "cmdCode", "motCode", "country_code", "attribute",
                "usage", "segment", "latitude", "longitude", "timezone", "model",
                "geoScope", "geo_scope", "scope", "timeBasis", "frequency",
                "marketingYear", "tradeMetric", "trade_measure", "tradeMeasure",
                "direction", "measure", "partner", "origin", "destination",
                "globalAggregate",
            )
            if metadata.get(key) not in (None, "")
        },
    }
    period = record.get("period")
    if isinstance(period, datetime):
        period = period.isoformat()
    return _canonical({
        "source": str(record.get("source") or "").strip().lower(),
        "commodity": str(record.get("sub_category") or ""),
        "metric": str(record.get("metric_type") or ""),
        "period": str(period or ""),
        "unit": str(record.get("unit") or "").strip().lower(),
        "dimensions": dimensions,
    })


def _validated_payload(record: dict[str, Any]) -> dict[str, Any]:
    values = {field: record.get(field) for field in IMPORT_FIELDS}
    try:
        model = MaterialRecord.model_validate(values)
    except Exception as exc:
        raise MaterialImportError(f"记录校验失败：{exc}") from exc
    payload = record_payload(model)
    metric = str(payload.get("metric_type") or "").strip().lower()
    value = payload.get("value")
    if value is not None:
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise MaterialImportError("记录 value 不是数字") from exc
        if not math.isfinite(numeric):
            raise MaterialImportError("记录 value 不是有限数字")
        if metric in {"imports", "exports", "trade_flow"} and numeric < 0:
            raise MaterialImportError("进出口记录不能为负数")
    if not payload.get("source") or not payload.get("sub_category") or not payload.get("metric_type"):
        raise MaterialImportError("记录缺少 source、sub_category 或 metric_type")
    return payload


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo is None else parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _months_between(start: datetime, end: datetime) -> list[datetime]:
    result: list[datetime] = []
    current = datetime(start.year, start.month, 1)
    last = datetime(end.year, end.month, 1)
    while current <= last:
        result.append(current)
        if current.month == 12:
            current = datetime(current.year + 1, 1, 1)
        else:
            current = datetime(current.year, current.month + 1, 1)
    return result


def _official_customs_url(value: str | None) -> bool:
    hostname = (urlparse(str(value or "")).hostname or "").strip().lower().rstrip(".")
    allowed = {
        item.strip().lower().rstrip(".")
        for item in str(os.getenv("CUSTOMS_OFFICIAL_DOMAINS", "customs.gov.cn")).split(",")
        if item.strip()
    }
    return bool(hostname) and any(hostname == domain or hostname.endswith(f".{domain}") for domain in allowed)


def validate_customs_window(
    records: Iterable[dict[str, Any]],
    *,
    start: datetime,
    end: datetime,
    commodities: Iterable[str],
    tolerance: float | None = None,
    expected_file_hash: str | None = None,
) -> dict[str, Any]:
    """Validate the complete five-commodity customs contract.

    The parser remains permissive for historical fixture compatibility.  This
    stricter gate is used only by an official customs promotion batch.
    """
    rows = list(records)
    expected_commodities = [str(item).strip() for item in commodities if str(item).strip()]
    months = _months_between(start, end)
    month_keys = {(item.year, item.month) for item in months}
    global_totals: dict[tuple[str, int, int, str], float] = {}
    partner_totals: defaultdict[tuple[str, int, int, str], float] = defaultdict(float)
    partner_months: set[tuple[str, int, int, str]] = set()
    invalid: list[str] = []
    source_hashes: set[str] = set()

    for row in rows:
        payload = _validated_payload(row)
        metadata = _metadata(payload)
        period = _parse_datetime(payload.get("period"))
        metric = str(payload.get("metric_type") or "")
        commodity = str(payload.get("sub_category") or "")
        if period is None or (period.year, period.month) not in month_keys:
            continue
        row_file_hash = str(metadata.get("fileHash") or metadata.get("file_hash") or "").strip()
        if row_file_hash:
            source_hashes.add(row_file_hash)
        if metric not in {"imports", "exports", "trade_flow"}:
            continue
        if expected_file_hash is not None and row_file_hash != str(expected_file_hash).strip():
            invalid.append(f"{commodity}/{period.date()}/{metric}: fileHash 与批次哈希不一致")
        value = payload.get("value")
        if value is None:
            invalid.append(f"{commodity}/{period.date()}/{metric}: value 缺失")
            continue
        flow = str(metadata.get("flow") or metric).lower()
        if flow not in {"imports", "exports"}:
            continue
        if period.day != 1:
            invalid.append(f"{commodity}/{period.date()}/{metric}: 期间不是单月起始日")
        if str(metadata.get("frequency") or "monthly").strip().lower() not in {"month", "monthly"}:
            invalid.append(f"{commodity}/{period.date()}/{metric}: 频率不是月度")
        unit = str(payload.get("unit") or "").strip().lower().replace(" ", "_")
        if unit not in {"metric_ton", "metric_tonne", "ton", "tonne"}:
            invalid.append(f"{commodity}/{period.date()}/{metric}: 单位未规范为公吨")
        key = (commodity, period.year, period.month, flow)
        partner_code = str(metadata.get("partnerCode") or "").strip()
        is_global = partner_code in {"", "0", "0.0"} or bool(metadata.get("globalAggregate"))
        if metric in {"imports", "exports"} and is_global:
            global_totals[key] = float(value)
        elif metric == "trade_flow" and not is_global:
            partner_months.add(key)
            partner_totals[key] += float(value)

    missing_totals: list[str] = []
    missing_partners: list[str] = []
    mismatches: list[dict[str, Any]] = []
    for commodity in expected_commodities:
        for month in months:
            for flow in ("imports", "exports"):
                key = (commodity, month.year, month.month, flow)
                label = f"{commodity}/{month.year:04d}-{month.month:02d}/{flow}"
                if key not in global_totals:
                    missing_totals.append(label)
                if key not in partner_months:
                    missing_partners.append(label)
                if key in global_totals and key in partner_months:
                    total = global_totals[key]
                    partner_sum = partner_totals[key]
                    limit = max(1.0, abs(total) * (tolerance if tolerance is not None else float(os.getenv("CUSTOMS_RECONCILIATION_TOLERANCE", "0.01"))))
                    if abs(total - partner_sum) > limit:
                        mismatches.append({
                            "commodity": commodity,
                            "period": f"{month.year:04d}-{month.month:02d}",
                            "flow": flow,
                            "global": total,
                            "partners": partner_sum,
                            "difference": total - partner_sum,
                            "tolerance": limit,
                        })

    errors = []
    if missing_totals:
        errors.append(f"缺少全球进出口月度值 {len(missing_totals)} 项")
    if missing_partners:
        errors.append(f"缺少伙伴级进出口月度值 {len(missing_partners)} 项")
    if mismatches:
        errors.append(f"全球合计与伙伴汇总超出容差 {len(mismatches)} 项")
    if invalid:
        errors.append(f"存在无效记录 {len(invalid)} 项")
    return {
        "complete": not errors,
        "expectedMonths": len(months),
        "expectedCommodities": expected_commodities,
        "missingTotals": missing_totals[:200],
        "missingPartners": missing_partners[:200],
        "reconciliationMismatches": mismatches[:200],
        "invalidRecords": invalid[:200],
        "fileHashes": sorted(source_hashes),
        "tolerance": tolerance if tolerance is not None else float(os.getenv("CUSTOMS_RECONCILIATION_TOLERANCE", "0.01")),
        "errors": errors,
    }


def _scope_query(session, scope: dict[str, Any]):
    statement = select(MaterialRecord)
    source = str(scope.get("source") or "").strip().lower()
    if source:
        statement = statement.where(MaterialRecord.source == source)
    commodities = [str(item).strip() for item in scope.get("commodities") or [] if str(item).strip()]
    metrics = [str(item).strip() for item in scope.get("metrics") or [] if str(item).strip()]
    if commodities:
        statement = statement.where(MaterialRecord.sub_category.in_(commodities))
    if metrics:
        statement = statement.where(MaterialRecord.metric_type.in_(metrics))
    start = _parse_datetime(scope.get("start"))
    end = _parse_datetime(scope.get("end"))
    if start is not None:
        statement = statement.where(MaterialRecord.period >= start)
    if end is not None:
        statement = statement.where(MaterialRecord.period <= end)
    return statement


def create_material_import_batch(
    records: Iterable[dict[str, Any]],
    *,
    source: str,
    batch_id: str,
    source_url: str | None = None,
    release_date: str | None = None,
    file_hash: str | None = None,
    parser_version: str = "material-import-v1",
    definition_version: str = "dashboard-v1",
    geo_scope: str | None = None,
    time_basis: str | None = None,
    coverage_start: datetime | None = None,
    coverage_end: datetime | None = None,
    replacement_scope: dict[str, Any] | None = None,
    session_factory=None,
) -> dict[str, Any]:
    """Validate and insert one idempotent batch into the staging tables."""
    if session_factory is None:
        ensure_material_import_schema()
    source = str(source or "").strip().lower()
    if not source or not str(batch_id or "").strip():
        raise MaterialImportError("批次必须提供 source 和 batch_id")
    payloads = [_validated_payload(dict(record)) for record in records]
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    stage_rows: list[tuple[dict[str, Any], str, str, str]] = []
    for payload in payloads:
        if str(payload.get("source") or "").strip().lower() != source:
            raise MaterialImportError("批次内 source 不一致")
        record_id = str(payload.get("record_id") or "")
        key = natural_key(payload)
        key_hash = _hash(key)
        if record_id in seen_ids:
            raise MaterialImportError(f"批次存在重复 record_id：{record_id}")
        if key in seen_keys:
            raise MaterialImportError(f"批次存在重复自然键：{record_id}")
        seen_ids.add(record_id)
        seen_keys.add(key)
        stage_rows.append((payload, key, key_hash, _hash(payload)))

    with _session_context(session_factory) as session:
        try:
            existing = session.exec(
                select(MaterialImportBatch).where(MaterialImportBatch.batch_id == str(batch_id))
            ).first()
            if existing is not None:
                existing_stage = session.exec(
                    select(MaterialRecordStage).where(MaterialRecordStage.batch_id == existing.batch_id)
                ).all()
                if len(existing_stage) != len(stage_rows) or any(
                    _hash(row.payload) != row.record_hash for row in existing_stage
                ):
                    raise MaterialImportError("同一 batch_id 已存在但内容不同")
                return {
                    "batchId": existing.batch_id,
                    "status": existing.status,
                    "recordCount": existing.record_count,
                    "idempotent": True,
                }
            if file_hash:
                same_file = session.exec(
                    select(MaterialImportBatch).where(
                        MaterialImportBatch.source == source,
                        MaterialImportBatch.file_hash == str(file_hash),
                    )
                ).first()
                if same_file is not None:
                    if same_file.status != "failed":
                        return {
                            "batchId": same_file.batch_id,
                            "status": same_file.status,
                            "recordCount": same_file.record_count,
                            "idempotent": True,
                        }
                    # A failed batch never touched material_records.  Remove
                    # its staging rows so a corrected replay can reuse the
                    # same source file hash without leaving an orphaned
                    # unique-key entry behind.  Active/validated/staged
                    # batches remain immutable and idempotent above.
                    failed_stages = session.exec(
                        select(MaterialRecordStage).where(MaterialRecordStage.batch_id == same_file.batch_id)
                    ).all()
                    for failed_stage in failed_stages:
                        session.delete(failed_stage)
                    session.delete(same_file)
                    session.flush()
            batch = MaterialImportBatch(
                batch_id=str(batch_id),
                source=source,
                source_url=source_url,
                release_date=release_date,
                file_hash=file_hash,
                parser_version=parser_version,
                definition_version=definition_version,
                geo_scope=geo_scope,
                time_basis=time_basis,
                coverage_start=coverage_start,
                coverage_end=coverage_end,
                status="staged",
                record_count=len(stage_rows),
                replacement_scope=replacement_scope or {},
            )
            session.add(batch)
            session.flush()
            for payload, _key, key_hash, record_hash in stage_rows:
                session.add(MaterialRecordStage(
                    batch_id=str(batch_id),
                    record_id=str(payload["record_id"]),
                    natural_key_hash=key_hash,
                    record_hash=record_hash,
                    payload=payload,
                ))
            session.commit()
            return {
                "batchId": str(batch_id),
                "status": "staged",
                "recordCount": len(stage_rows),
                "idempotent": False,
            }
        except Exception:
            session.rollback()
            raise


def validate_material_import_batch(
    batch_id: str,
    *,
    strict_customs: bool = False,
    expected_commodities: Iterable[str] | None = None,
    coverage_start: datetime | None = None,
    coverage_end: datetime | None = None,
    official_only: bool = True,
    session_factory=None,
) -> dict[str, Any]:
    """Run record, provenance and optional full-window validations."""
    if session_factory is None:
        ensure_material_import_schema()
    errors: list[str] = []
    warnings: list[str] = []
    custom_report: dict[str, Any] | None = None
    with _session_context(session_factory) as session:
        batch = session.exec(select(MaterialImportBatch).where(MaterialImportBatch.batch_id == str(batch_id))).first()
        if batch is None:
            raise MaterialImportError(f"找不到导入批次：{batch_id}")
        stages = session.exec(select(MaterialRecordStage).where(MaterialRecordStage.batch_id == str(batch_id))).all()
        natural_hashes: set[str] = set()
        payloads: list[dict[str, Any]] = []
        for stage in stages:
            try:
                payload = _validated_payload(dict(stage.payload or {}))
            except MaterialImportError as exc:
                errors.append(f"{stage.record_id}: {exc}")
                continue
            if _hash(payload) != str(stage.record_hash):
                errors.append(f"{stage.record_id}: 暂存记录哈希不一致")
            key_hash = _hash(natural_key(payload))
            if key_hash != str(stage.natural_key_hash):
                errors.append(f"{stage.record_id}: 自然键哈希不一致")
            if key_hash in natural_hashes:
                errors.append(f"{stage.record_id}: 重复自然键")
            natural_hashes.add(key_hash)
            source = str(payload.get("source") or "").strip().lower()
            if official_only and source in {"yahoo", "yahoo_finance", "yahoo-finance"}:
                errors.append(f"{stage.record_id}: Yahoo 记录不属于官方验收口径")
            metadata = _metadata(payload)
            if metadata.get("cumulative") is True:
                errors.append(f"{stage.record_id}: 累计值不得入库")
            payloads.append(payload)

        if strict_customs and str(batch.source).lower() == "customs_cn":
            if not _official_customs_url(batch.source_url):
                errors.append("中国海关严格批次缺少允许的官方域名 source_url")
            if not re.fullmatch(r"[0-9a-fA-F]{64}", str(batch.file_hash or "")):
                errors.append("中国海关严格批次缺少有效 SHA-256 file_hash")
            try:
                release = datetime.fromisoformat(str(batch.release_date or "").replace("Z", "+00:00"))
                if release.tzinfo is not None:
                    release = release.astimezone(timezone.utc).replace(tzinfo=None)
            except ValueError:
                errors.append("中国海关严格批次缺少有效 release_date")
            start = coverage_start or batch.coverage_start
            end = coverage_end or batch.coverage_end
            if start is None or end is None:
                errors.append("中国海关严格批次缺少 coverage_start/coverage_end")
            else:
                custom_report = validate_customs_window(
                    payloads,
                    start=start,
                    end=end,
                    commodities=expected_commodities or (),
                    expected_file_hash=str(batch.file_hash or ""),
                )
                errors.extend(custom_report.get("errors") or [])
        if not payloads:
            errors.append("批次没有可用暂存记录")

        report = {
            "valid": not errors,
            "recordCount": len(stages),
            "errors": errors[:200],
            "warnings": warnings[:200],
            "customs": custom_report,
            "validatedAt": _now().isoformat(),
        }
        batch.validation_report = report
        batch.status = "validated" if not errors else "failed"
        session.add(batch)
        session.commit()
        return report


def _load_payload(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        model = MaterialRecord.model_validate(payload)
    except Exception as exc:
        raise MaterialImportError(f"暂存记录无法恢复为 MaterialRecord：{exc}") from exc
    return {field: getattr(model, field) for field in IMPORT_FIELDS}


def promote_material_import_batch(batch_id: str, *, session_factory=None) -> BatchPromotionResult:
    """Atomically promote a validated batch and record every mutation."""
    if session_factory is None:
        ensure_material_import_schema()
    with _session_context(session_factory) as session:
        try:
            batch = session.exec(select(MaterialImportBatch).where(MaterialImportBatch.batch_id == str(batch_id))).first()
            if batch is None:
                raise MaterialImportError(f"找不到导入批次：{batch_id}")
            if batch.status == "active":
                return BatchPromotionResult(
                    batch_id=batch.batch_id, status=batch.status, total=batch.record_count,
                    inserted=batch.inserted_count, updated=batch.updated_count,
                    unchanged=0, deleted=batch.deleted_count,
                    validation=dict(batch.validation_report or {}),
                    idempotent=True,
                )
            if batch.status != "validated":
                raise MaterialImportError(f"批次未通过校验，当前状态：{batch.status}")
            stages = session.exec(select(MaterialRecordStage).where(MaterialRecordStage.batch_id == batch.batch_id)).all()
            incoming = [_load_payload(dict(stage.payload or {})) for stage in stages]
            scope = dict(batch.replacement_scope or {})
            existing = list(session.exec(_scope_query(session, scope)).all()) if scope.get("replace", False) else []
            existing_by_key = {natural_key(record_payload(row)): row for row in existing}
            existing_by_id = {str(row.record_id): row for row in session.exec(select(MaterialRecord)).all()}
            target_ids = {str(row.record_id) for row in existing}

            inserted = updated = unchanged = deleted = 0
            matched: set[int] = set()

            def add_revision(record_id: str, operation: str, before: Any, after: Any) -> None:
                session.add(MaterialRecordRevision(
                    batch_id=batch.batch_id,
                    record_id=record_id,
                    operation=operation,
                    before_payload=record_payload(before) if before is not None else None,
                    after_payload=record_payload(after) if after is not None else None,
                ))

            for payload in incoming:
                key = natural_key(payload)
                current_by_id = existing_by_id.get(str(payload["record_id"]))
                current = current_by_id or existing_by_key.get(key)
                if current_by_id is not None:
                    if scope.get("replace", False) and str(current_by_id.record_id) not in target_ids:
                        raise MaterialImportError(f"记录 ID 与替换范围外记录冲突：{payload['record_id']}")
                    if natural_key(record_payload(current_by_id)) != key:
                        raise MaterialImportError(f"记录 ID 与另一自然键冲突：{payload['record_id']}")
                    # Prefer the row addressed by the incoming stable ID.
                    # If an older import left another row under the same
                    # natural key, the replacement sweep below removes that
                    # duplicate instead of attempting to insert a duplicate
                    # record_id.
                    current = current_by_id
                if current is None:
                    target = MaterialRecord(**payload)
                    session.add(target)
                    add_revision(str(payload["record_id"]), "insert", None, target)
                    inserted += 1
                    continue

                matched.add(id(current))
                before = record_payload(current)
                after = record_payload(payload)
                if _hash(before) == _hash(after):
                    unchanged += 1
                    continue
                if str(current.record_id) != str(payload["record_id"]):
                    # An older adapter identity may describe the same
                    # natural observation with a different record_id.  Keep
                    # that identity change reversible instead of mutating a
                    # unique key in place (which would make rollback unable
                    # to find the before-image).
                    session.delete(current)
                    target = MaterialRecord(**payload)
                    session.add(target)
                    add_revision(str(payload["record_id"]), "replace", before, target)
                    deleted += 1
                    inserted += 1
                    continue
                for field in IMPORT_FIELDS:
                    setattr(current, field, payload[field])
                session.add(current)
                add_revision(str(payload["record_id"]), "update", before, current)
                updated += 1

            if scope.get("replace", False):
                for current in existing:
                    if id(current) in matched:
                        continue
                    before = record_payload(current)
                    add_revision(str(current.record_id), "delete", before, None)
                    session.delete(current)
                    deleted += 1

            batch.inserted_count = inserted
            batch.updated_count = updated
            batch.deleted_count = deleted
            batch.status = "active"
            batch.activated_at = _now()
            session.add(batch)
            session.commit()
            return BatchPromotionResult(
                batch_id=batch.batch_id,
                status=batch.status,
                total=len(incoming),
                inserted=inserted,
                updated=updated,
                unchanged=unchanged,
                deleted=deleted,
                validation=dict(batch.validation_report or {}),
            )
        except Exception:
            session.rollback()
            raise


def rollback_material_import_batch(batch_id: str, *, session_factory=None) -> dict[str, Any]:
    """Restore the exact before-image of an active material batch."""
    if session_factory is None:
        ensure_material_import_schema()
    with _session_context(session_factory) as session:
        try:
            batch = session.exec(select(MaterialImportBatch).where(MaterialImportBatch.batch_id == str(batch_id))).first()
            if batch is None:
                raise MaterialImportError(f"找不到导入批次：{batch_id}")
            if batch.status == "rolled_back":
                return {"batchId": batch.batch_id, "status": "rolled_back", "idempotent": True}
            if batch.status != "active":
                raise MaterialImportError(f"只有 active 批次可以回滚，当前状态：{batch.status}")
            revisions = list(session.exec(
                select(MaterialRecordRevision).where(MaterialRecordRevision.batch_id == batch.batch_id)
            ).all())
            current_by_id = {str(row.record_id): row for row in session.exec(select(MaterialRecord)).all()}
            restored = removed = 0
            for revision in reversed(revisions):
                record_id = str(revision.record_id)
                after = revision.after_payload or {}
                current = current_by_id.get(record_id)
                if current is None and after.get("record_id"):
                    current = current_by_id.get(str(after.get("record_id")))
                before = revision.before_payload
                # A precise rollback must not erase a later batch's edit. An
                # active batch can be restored only while its after-image is
                # still the serving row (or, for a delete, the row is still
                # absent). Any divergence aborts the transaction before a
                # partial restore can be committed.
                if before is None:
                    if current is None:
                        raise MaterialImportError(f"批次回滚冲突：插入记录已不存在 {record_id}")
                    if after and _hash(record_payload(current)) != _hash(after):
                        raise MaterialImportError(f"批次回滚冲突：记录已被后续批次修改 {record_id}")
                elif after:
                    if current is None:
                        raise MaterialImportError(f"批次回滚冲突：更新记录已不存在 {record_id}")
                    if _hash(record_payload(current)) != _hash(after):
                        raise MaterialImportError(f"批次回滚冲突：记录已被后续批次修改 {record_id}")
                elif current is not None:
                    raise MaterialImportError(f"批次回滚冲突：删除记录已被重新写入 {record_id}")
                if before is None:
                    if current is not None:
                        session.delete(current)
                        current_by_id.pop(str(current.record_id), None)
                        removed += 1
                    continue
                payload = _load_payload(dict(before))
                if current is None:
                    restored_row = MaterialRecord(**payload)
                    session.add(restored_row)
                    current_by_id[str(restored_row.record_id)] = restored_row
                    restored += 1
                else:
                    old_id = str(current.record_id)
                    for field in IMPORT_FIELDS:
                        setattr(current, field, payload[field])
                    session.add(current)
                    current_by_id.pop(old_id, None)
                    current_by_id[str(current.record_id)] = current
                    restored += 1
            batch.status = "rolled_back"
            batch.rolled_back_at = _now()
            session.add(batch)
            session.commit()
            return {
                "batchId": batch.batch_id,
                "status": "rolled_back",
                "restored": restored,
                "removed": removed,
                "revisionCount": len(revisions),
            }
        except Exception:
            session.rollback()
            raise


def stage_validate_promote(
    records: Iterable[dict[str, Any]],
    *,
    source: str,
    batch_id: str,
    source_url: str | None = None,
    release_date: str | None = None,
    file_hash: str | None = None,
    parser_version: str = "material-import-v1",
    definition_version: str = "dashboard-v1",
    geo_scope: str | None = None,
    time_basis: str | None = None,
    coverage_start: datetime | None = None,
    coverage_end: datetime | None = None,
    replacement_scope: dict[str, Any] | None = None,
    strict_customs: bool = False,
    expected_commodities: Iterable[str] | None = None,
    official_only: bool = True,
    session_factory=None,
) -> BatchPromotionResult:
    """Convenience path used by controlled repair jobs and tests."""
    created = create_material_import_batch(
        records,
        source=source,
        batch_id=batch_id,
        source_url=source_url,
        release_date=release_date,
        file_hash=file_hash,
        parser_version=parser_version,
        definition_version=definition_version,
        geo_scope=geo_scope,
        time_basis=time_basis,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        replacement_scope=replacement_scope,
        session_factory=session_factory,
    )
    # A file-hash replay may resolve to an existing active/validated batch
    # whose deterministic batch id differs from the caller's newly computed
    # id.  Always continue with the id returned by creation.
    resolved_batch_id = str(created.get("batchId") or batch_id)
    if created.get("status") == "active":
        return promote_material_import_batch(resolved_batch_id, session_factory=session_factory)
    report = validate_material_import_batch(
        resolved_batch_id,
        strict_customs=strict_customs,
        expected_commodities=expected_commodities,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        official_only=official_only,
        session_factory=session_factory,
    )
    if not report.get("valid"):
        raise MaterialImportError(f"批次校验失败：{report.get('errors') or []}")
    return promote_material_import_batch(resolved_batch_id, session_factory=session_factory)
