"""Validate and idempotently import material records into MySQL."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import select

try:
    from server.material_store import MaterialRecord, get_session
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import MaterialRecord, get_session


DEFAULT_DATA_PATH = Path(__file__).with_name("data.json")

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

REQUIRED_SOURCE_FIELDS = {
    "id",
    "category",
    "sub_category",
    "metric_type",
    "value",
    "unit",
    "period",
    "source",
}


@dataclass(frozen=True)
class ImportStats:
    total: int
    inserted: int
    updated: int
    unchanged: int
    deleted: int = 0
    backup_path: str | None = None
    backup_sha256: str | None = None


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"无法序列化类型：{type(value).__name__}")


def _canonical_record_key(record: dict[str, Any]) -> tuple[Any, ...]:
    """Natural key used by source-window replacement.

    Partner rows and weather grid points share a period, so the key includes
    the stable dimensions that distinguish those observations.  Revision
    metadata and the value itself are deliberately excluded.
    """
    metadata = record.get("raw_metadata") or {}
    dimensions = {
        "region": record.get("region"),
        **{
            key: metadata.get(key)
            for key in (
                "reporterCode", "partnerCode", "originCode", "destinationCode",
                "flow", "cmdCode", "motCode", "country_code", "attribute",
                "usage", "segment", "latitude", "longitude", "timezone", "model",
            )
            if metadata.get(key) not in (None, "")
        },
    }
    period = record.get("period")
    if isinstance(period, datetime):
        period = period.isoformat()
    return (
        str(record.get("source") or "").lower(),
        str(record.get("sub_category") or ""),
        str(record.get("metric_type") or ""),
        str(period or ""),
        json.dumps(dimensions, ensure_ascii=False, sort_keys=True, default=_json_default),
    )


def _record_snapshot(record: Any) -> dict[str, Any]:
    if isinstance(record, MaterialRecord):
        return {
            field: getattr(record, field)
            for field in IMPORT_FIELDS
        }
    return {field: record.get(field) for field in IMPORT_FIELDS}


def _write_backup(
    rows: list[dict[str, Any]],
    backup_path: Path,
    *,
    context: dict[str, Any] | None = None,
) -> str:
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    envelope = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "recordCount": len(rows),
        "sha256": digest,
        "replacement": context or None,
        "records": rows,
    }
    backup_path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
    return digest


def _read_backup(backup_path: Path | str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load and verify a replacement backup before any database write."""
    path = Path(backup_path).expanduser().resolve()
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"找不到备份文件：{path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"备份 JSON 格式错误：第 {exc.lineno} 行，第 {exc.colno} 列") from exc
    if not isinstance(envelope, dict) or not isinstance(envelope.get("records"), list):
        raise ValueError("备份文件缺少 records 数组")
    rows = envelope["records"]
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default)
    actual_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if str(envelope.get("sha256") or "") != actual_sha:
        raise ValueError("备份 SHA-256 校验失败；拒绝恢复")
    context = envelope.get("replacement")
    return rows, context if isinstance(context, dict) else {}


def _restore_snapshot(record: dict[str, Any]) -> dict[str, Any]:
    """Convert a JSON snapshot back to the SQLModel import shape."""
    if not isinstance(record, dict):
        raise ValueError("备份中的记录必须是对象")
    values = {field: record.get(field) for field in IMPORT_FIELDS}
    for field in ("period", "fetched_at"):
        value = values.get(field)
        if isinstance(value, str):
            values[field] = parse_datetime(value, field, 0)
        elif value is not None and not isinstance(value, datetime):
            raise ValueError(f"备份记录的 {field} 不是日期字符串")
    try:
        validated = MaterialRecord.model_validate(values)
    except Exception as exc:
        raise ValueError(f"备份记录校验失败：{exc}") from exc
    return {field: getattr(validated, field) for field in IMPORT_FIELDS}


def restore_records(backup_path: Path | str, *, dry_run: bool = False) -> ImportStats:
    """Restore a source-window backup atomically.

    New backups carry the original replacement scope, allowing the restore to
    remove records introduced after the backup.  Older scope-less backups are
    still safe: they upsert only the snapshotted record IDs and never delete
    unrelated rows.
    """
    raw_rows, context = _read_backup(backup_path)
    records = [_restore_snapshot(row) for row in raw_rows]
    source = str(context.get("source") or "").strip().lower()
    commodities = {str(item).strip() for item in context.get("commodities") or [] if str(item).strip()}
    metrics = {str(item).strip() for item in context.get("metrics") or [] if str(item).strip()}
    start_text = context.get("start")
    end_text = context.get("end")
    start = parse_datetime(start_text, "replacement.start", 0) if start_text else None
    end = parse_datetime(end_text, "replacement.end", 0) if end_text else None
    if bool(source or commodities or metrics or start or end) and not (source and commodities and metrics and start and end):
        raise ValueError("备份 replacement 范围不完整；拒绝恢复")

    with get_session() as session:
        try:
            with session.begin():
                target: list[MaterialRecord] = []
                if source:
                    target = session.exec(select(MaterialRecord).where(
                        MaterialRecord.source == source,
                        MaterialRecord.sub_category.in_(sorted(commodities)),
                        MaterialRecord.metric_type.in_(sorted(metrics)),
                        MaterialRecord.period >= start,
                        MaterialRecord.period <= end,
                    )).all()
                elif records:
                    ids = sorted({record["record_id"] for record in records})
                    for offset in range(0, len(ids), 1000):
                        target.extend(session.exec(select(MaterialRecord).where(
                            MaterialRecord.record_id.in_(ids[offset:offset + 1000])
                        )).all())
                target_ids = {row.record_id for row in target}
                if records:
                    ids = sorted({record["record_id"] for record in records})
                    existing_by_id: dict[str, MaterialRecord] = {}
                    for offset in range(0, len(ids), 1000):
                        existing_by_id.update({
                            row.record_id: row
                            for row in session.exec(select(MaterialRecord).where(
                                MaterialRecord.record_id.in_(ids[offset:offset + 1000])
                            )).all()
                        })
                    outside = sorted(record_id for record_id in ids if record_id in existing_by_id and record_id not in target_ids)
                    if outside:
                        raise ValueError(f"备份记录 ID 与恢复范围外记录冲突：{outside[:5]}")
                if not dry_run:
                    for row in target:
                        session.delete(row)
                    for record in records:
                        session.add(MaterialRecord(**record))
        except Exception:
            session.rollback()
            raise
    return ImportStats(
        total=len(records),
        inserted=len(records),
        updated=0,
        unchanged=0,
        deleted=len(target),
        backup_path=str(Path(backup_path).expanduser().resolve()),
    )


def _validate_replacement_records(
    records: list[dict[str, Any]],
    *,
    source: str,
    commodities: set[str],
    metrics: set[str],
    start: datetime,
    end: datetime,
) -> dict[tuple[Any, ...], dict[str, Any]]:
    if start > end:
        raise ValueError("替换窗口 start 不能晚于 end")
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    units_by_metric: dict[str, set[str]] = {}
    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            raise ValueError(f"第 {index} 条替换记录必须是对象")
        record_source = str(record.get("source") or "").lower()
        if record_source != source.lower():
            raise ValueError(f"第 {index} 条 source={record_source!r} 不属于替换来源 {source!r}")
        commodity = str(record.get("sub_category") or "")
        metric = str(record.get("metric_type") or "")
        if commodity not in commodities or metric not in metrics:
            raise ValueError(f"第 {index} 条商品/指标不在替换范围：{commodity}/{metric}")
        period = record.get("period")
        if not isinstance(period, datetime) or not (start <= period <= end):
            raise ValueError(f"第 {index} 条 period 不在替换窗口：{period!r}")
        value = record.get("value")
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"第 {index} 条 value 不是数字") from None
        if numeric != numeric or numeric in (float("inf"), float("-inf")):
            raise ValueError(f"第 {index} 条 value 不是有限数字")
        unit = str(record.get("unit") or "").strip()
        if not unit:
            raise ValueError(f"第 {index} 条缺少 unit")
        if metric in {"imports", "exports", "trade_flow"} and numeric < 0:
            raise ValueError(f"第 {index} 条进出口量不能为负数")
        metadata = record.get("raw_metadata") or {}
        if metric == "weather_temperature" and (numeric < -90 or numeric > 60):
            raise ValueError(f"第 {index} 条气温超出 [-90,60]°C")
        if metric == "weather_precipitation" and numeric < 0:
            raise ValueError(f"第 {index} 条降水不能为负数")
        raw_value = metadata.get("rawValue", metadata.get("rawTemperature", metadata.get("rawPrecipitation", numeric)))
        if metric in {"weather_temperature", "weather_precipitation"} and (raw_value is None or str(raw_value).strip() == "-999"):
            raise ValueError(f"第 {index} 条气象记录包含 provider 缺测码")
        key = _canonical_record_key(record)
        if key in grouped:
            raise ValueError(f"替换批次存在重复自然键：{key}")
        grouped[key] = record
        units_by_metric.setdefault(metric, set()).add(unit.lower())
    mixed = {metric: sorted(units) for metric, units in units_by_metric.items() if len(units) > 1}
    if mixed:
        raise ValueError(f"替换批次单位冲突：{mixed}")
    return grouped


def parse_datetime(value: Any, field_name: str, row_number: int) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"第 {row_number} 条的 {field_name} 必须是 ISO 日期字符串")

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"第 {row_number} 条的 {field_name} 不是有效 ISO 日期：{value!r}"
        ) from exc

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def map_source_record(source: dict[str, Any], row_number: int) -> dict[str, Any]:
    missing = sorted(REQUIRED_SOURCE_FIELDS - source.keys())
    if missing:
        raise ValueError(f"第 {row_number} 条缺少必填字段：{', '.join(missing)}")

    record_id = source["id"]
    if not isinstance(record_id, str) or not record_id.strip():
        raise ValueError(f"第 {row_number} 条的 id 必须是非空字符串")

    for field_name in ("raw_metadata", "geo_ref"):
        value = source.get(field_name)
        if value is not None and not isinstance(value, dict):
            raise ValueError(f"第 {row_number} 条的 {field_name} 必须是对象或 null")

    raw_metadata = dict(source.get("raw_metadata") or {})
    if source.get("schema_version") is not None:
        raw_metadata["schema_version"] = source["schema_version"]

    mapped = {
        "record_id": record_id.strip(),
        "category": source.get("category"),
        "sub_category": source.get("sub_category"),
        "region": source.get("region"),
        "metric_type": source.get("metric_type"),
        "value": source.get("value"),
        "unit": source.get("unit"),
        "period": parse_datetime(source.get("period"), "period", row_number),
        "source": source.get("source"),
        "source_url": source.get("source_url"),
        "confidence": source.get("confidence"),
        "geo_scale": source.get("geo_scale"),
        "mom_change": source.get("mom_change"),
        "yoy_change": source.get("yoy_change"),
        "fetched_at": parse_datetime(source.get("fetched_at"), "fetched_at", row_number),
        "raw_metadata": raw_metadata or None,
        "geo_ref": dict(source["geo_ref"]) if source.get("geo_ref") else None,
    }

    validated = MaterialRecord.model_validate(mapped)
    return {field: getattr(validated, field) for field in IMPORT_FIELDS}


def load_records(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"找不到数据文件：{path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 格式错误：第 {exc.lineno} 行，第 {exc.colno} 列") from exc

    if not isinstance(payload, list):
        raise ValueError("data.json 顶层必须是数组")
    if not payload:
        raise ValueError("data.json 中没有可导入记录")

    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for row_number, source in enumerate(payload, start=1):
        if not isinstance(source, dict):
            raise ValueError(f"第 {row_number} 条必须是 JSON 对象")
        record = map_source_record(source, row_number)
        record_id = record["record_id"]
        if record_id in seen_ids:
            raise ValueError(f"第 {row_number} 条出现重复 id：{record_id}")
        seen_ids.add(record_id)
        records.append(record)
    return records


def record_changed(existing: MaterialRecord, incoming: dict[str, Any]) -> bool:
    return any(getattr(existing, field) != incoming[field] for field in IMPORT_FIELDS)


def import_records(records: list[dict[str, Any]], dry_run: bool = False) -> ImportStats:
    record_ids = [record["record_id"] for record in records]

    with get_session() as session:
        try:
            existing_records = session.exec(
                select(MaterialRecord).where(MaterialRecord.record_id.in_(record_ids))
            ).all()
            existing_by_id = {record.record_id: record for record in existing_records}

            inserted = 0
            updated = 0
            unchanged = 0

            for incoming in records:
                existing = existing_by_id.get(incoming["record_id"])
                if existing is None:
                    inserted += 1
                    if not dry_run:
                        session.add(MaterialRecord(**incoming))
                elif record_changed(existing, incoming):
                    updated += 1
                    if not dry_run:
                        for field in IMPORT_FIELDS:
                            setattr(existing, field, incoming[field])
                        session.add(existing)
                else:
                    unchanged += 1

            if dry_run:
                session.rollback()
            else:
                session.commit()
        except Exception:
            session.rollback()
            raise

    return ImportStats(
        total=len(records),
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
    )


def replace_records(
    records: list[dict[str, Any]],
    *,
    source: str,
    commodities: set[str] | list[str] | tuple[str, ...],
    metrics: set[str] | list[str] | tuple[str, ...],
    start: datetime,
    end: datetime,
    dry_run: bool = False,
    backup_path: Path | str | None = None,
) -> ImportStats:
    """Atomically replace one source/commodity/metric time window.

    The function performs the complete preflight before mutating the session,
    reports add/update/delete/retain counts, and writes a canonical JSON
    backup immediately before the transaction.  A database exception rolls
    back the whole replacement, including rows that would otherwise have been
    deleted.
    """
    source = str(source or "").strip().lower()
    commodity_set = {str(value).strip() for value in commodities if str(value).strip()}
    metric_set = {str(value).strip() for value in metrics if str(value).strip()}
    if not source or not commodity_set or not metric_set:
        raise ValueError("replace_records 必须提供 source、commodities 和 metrics")
    incoming_by_key = _validate_replacement_records(
        records,
        source=source,
        commodities=commodity_set,
        metrics=metric_set,
        start=start,
        end=end,
    )
    incoming_records = list(incoming_by_key.values())

    with get_session() as session:
        try:
            # Begin the transaction before the first SELECT. SQLAlchemy starts
            # an implicit transaction on reads, so this ordering also works
            # with MySQL and SQLite engines.
            with session.begin():
                statement = select(MaterialRecord).where(
                    MaterialRecord.source == source,
                    MaterialRecord.sub_category.in_(sorted(commodity_set)),
                    MaterialRecord.metric_type.in_(sorted(metric_set)),
                    MaterialRecord.period >= start,
                    MaterialRecord.period <= end,
                )
                existing = session.exec(statement).all()
                existing_snapshots = [_record_snapshot(row) for row in existing]
                backup_sha = None
                resolved_backup: Path | None = None
                if not dry_run:
                    resolved_backup = Path(backup_path) if backup_path else (
                        Path(__file__).resolve().parent.parent
                        / "tmp" / "repair_backups"
                        / f"{source}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
                    )
                    backup_sha = _write_backup(
                        existing_snapshots,
                        resolved_backup,
                        context={
                            "source": source,
                            "commodities": sorted(commodity_set),
                            "metrics": sorted(metric_set),
                            "start": start.isoformat(),
                            "end": end.isoformat(),
                        },
                    )

                existing_by_key = {_canonical_record_key(_record_snapshot(row)): row for row in existing}
                incoming_ids = {str(record.get("record_id")) for record in incoming_records}
                incoming_by_id = {}
                if incoming_ids:
                    # Keep the collision check bounded for large daily
                    # backfills (NASA has tens of thousands of observations)
                    # and avoid oversized IN clauses on MySQL/SQLite.
                    ordered_ids = sorted(incoming_ids)
                    for offset in range(0, len(ordered_ids), 1000):
                        batch = ordered_ids[offset:offset + 1000]
                        incoming_by_id.update({
                            row.record_id: row
                            for row in session.exec(
                                select(MaterialRecord).where(MaterialRecord.record_id.in_(batch))
                            ).all()
                        })
                # An incoming ID that belongs to a different source/window is
                # a collision, not an update. Refuse it before any delete.
                target_ids = {row.record_id for row in existing}
                outside = sorted(record_id for record_id in incoming_ids if record_id in incoming_by_id and record_id not in target_ids)
                if outside:
                    raise ValueError(f"替换记录 ID 已存在于目标窗口之外：{outside[:5]}")
                # A target-row ID may still point at a different natural
                # observation.  Treat that as a collision too; otherwise an
                # INSERT would fail late on the primary key after deletes had
                # already been scheduled in the same transaction.
                for incoming in incoming_records:
                    row_with_id = incoming_by_id.get(incoming["record_id"])
                    if row_with_id is None or row_with_id.record_id not in target_ids:
                        continue
                    if _canonical_record_key(_record_snapshot(row_with_id)) != _canonical_record_key(incoming):
                        raise ValueError(
                            "替换记录 ID 与目标窗口内另一自然键冲突："
                            f"{incoming['record_id']}"
                        )

                inserted = updated = unchanged = deleted = 0
                matched_existing: set[int] = set()
                for incoming in incoming_records:
                    key = _canonical_record_key(incoming)
                    existing_row = existing_by_key.get(key)
                    if existing_row is None:
                        inserted += 1
                        if not dry_run:
                            session.add(MaterialRecord(**incoming))
                        continue
                    matched_existing.add(id(existing_row))
                    if existing_row.record_id != incoming["record_id"]:
                        # The natural observation is the same but its ID was
                        # generated by an older identity scheme. Replace it
                        # inside the same transaction.
                        deleted += 1
                        inserted += 1
                        if not dry_run:
                            session.delete(existing_row)
                            session.add(MaterialRecord(**incoming))
                    elif record_changed(existing_row, incoming):
                        updated += 1
                        if not dry_run:
                            for field in IMPORT_FIELDS:
                                setattr(existing_row, field, incoming[field])
                            session.add(existing_row)
                    else:
                        unchanged += 1

                for existing_row in existing:
                    if id(existing_row) in matched_existing:
                        continue
                    deleted += 1
                    if not dry_run:
                        session.delete(existing_row)
                # In dry-run mode the loop performs no writes.  Leaving the
                # transaction context normally keeps the preview read-only
                # and avoids rolling back from inside ``session.begin()``.
        except Exception:
            session.rollback()
            raise

    return ImportStats(
        total=len(incoming_records),
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        deleted=deleted,
        backup_path=str(resolved_backup) if not dry_run and resolved_backup else None,
        backup_sha256=backup_sha,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="将 data.json 幂等导入 material_records 表")
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=DEFAULT_DATA_PATH,
        help=f"JSON 文件路径（默认：{DEFAULT_DATA_PATH}）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只校验并统计，不写入数据库")
    parser.add_argument("--replace-source", help="启用来源窗口替换时的 source ID")
    parser.add_argument("--replace-commodities", help="逗号分隔的商品 ID")
    parser.add_argument("--replace-metrics", help="逗号分隔的指标 ID")
    parser.add_argument("--replace-start", help="替换窗口起点（ISO 日期时间）")
    parser.add_argument("--replace-end", help="替换窗口终点（ISO 日期时间）")
    parser.add_argument("--backup-path", type=Path, help="替换前 JSON 备份路径")
    parser.add_argument("--restore-backup", type=Path, help="从来源窗口替换备份恢复")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        if args.restore_backup:
            stats = restore_records(args.restore_backup, dry_run=args.dry_run)
        else:
            records = load_records(args.path.resolve())
        if not args.restore_backup and args.replace_source:
            if not args.replace_commodities or not args.replace_metrics or not args.replace_start or not args.replace_end:
                raise ValueError("来源窗口替换必须同时提供 --replace-commodities、--replace-metrics、--replace-start 和 --replace-end")
            start = parse_datetime(args.replace_start, "replace-start", 0)
            end = parse_datetime(args.replace_end, "replace-end", 0)
            if start is None or end is None:
                raise ValueError("替换窗口日期不能为空")
            stats = replace_records(
                records,
                source=args.replace_source,
                commodities=args.replace_commodities.split(","),
                metrics=args.replace_metrics.split(","),
                start=start,
                end=end,
                dry_run=args.dry_run,
                backup_path=args.backup_path,
            )
        elif not args.restore_backup:
            stats = import_records(records, dry_run=args.dry_run)
    except (ValueError, SQLAlchemyError) as exc:
        raise SystemExit(f"导入失败：{exc}") from None

    mode = "预检" if args.dry_run else "导入"
    print(
        f"{mode}完成：总计 {stats.total}，新增 {stats.inserted}，"
        f"更新 {stats.updated}，未变化 {stats.unchanged}，删除 {stats.deleted}"
    )
    if stats.backup_path:
        print(f"替换前备份：{stats.backup_path}（SHA-256 {stats.backup_sha256}）")


if __name__ == "__main__":
    main()
