"""Validate and import evidence-backed trade-to-city/port provenance.

UN/LOCODE is a location reference.  This command is the second, deliberately
explicit step that attaches a location and an amount to a normalized trade
record.  Rows remain pending unless the input carries an approved review
status, and only approved rows are eligible for the map route projection.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from sqlmodel import Session, select

try:
    from server.map_data import (
        _as_dict,
        _country,
        _is_export_flow,
        _trade_endpoints,
        _trade_measure_type,
        ensure_map_schema,
    )
    from server.material_store import (
        MaterialRecord,
        TradeLocationProvenance,
        TradeLogisticsEvent,
        UNLocodeLocation,
        get_engine,
        get_session,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _as_dict, _country, _is_export_flow, _trade_endpoints, _trade_measure_type, ensure_map_schema
    from material_store import MaterialRecord, TradeLocationProvenance, TradeLogisticsEvent, UNLocodeLocation, get_engine, get_session


class TradeLocationImportError(ValueError):
    """Raised when city/port provenance would be unsafe to import."""


PROVENANCE_FIELDS = (
    "source_record_id",
    "locode",
    "role",
    "amount",
    "unit",
    "measure_type",
    "source",
    "source_url",
    "evidence_id",
    "confidence",
    "review_status",
    "reviewed_by",
    "reviewed_at",
)

# Excel-friendly worklist fields.  ``amount`` and ``locode`` are intentionally
# blank for a row that still needs business confirmation; ``record_amount``
# and ``remaining_amount`` provide the immutable context needed to fill one or
# more city/port allocations without losing the original trade value.
LOCATION_WORKLIST_FIELDS = (
    "source_record_id",
    "commodity",
    "year",
    "flow",
    "foreign_country_code",
    "foreign_country_name",
    "record_amount",
    "remaining_amount",
    "amount",
    "unit",
    "measure_type",
    "locode",
    "role",
    "source",
    "source_url",
    "evidence_id",
    "review_status",
    "reviewed_by",
)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _canonical_role(value: Any) -> str | None:
    token = str(value or "").strip().casefold()
    if token in {"origin", "from", "source", "起点", "来源", "出口起点", "出口"}:
        return "origin"
    if token in {"destination", "to", "target", "目的地", "去向", "进口目的地", "进口"}:
        return "destination"
    return None


def _canonical_status(value: Any) -> str:
    token = str(value or "pending").strip().casefold()
    return {
        "待审核": "pending",
        "候选": "pending",
        "确认": "approved",
        "已确认": "approved",
        "已应用": "approved",
        "拒绝": "rejected",
        "已拒绝": "rejected",
    }.get(token, token)


def _canonical_code(value: Any) -> str:
    token = str(value or "").strip().upper().replace(" ", "")
    if len(token) == 5 and token[:2].isalpha() and token[2:].isalnum():
        return token
    return token


def _canonical_measure(value: Any) -> str | None:
    """Return a known measure token without silently coercing bad input."""
    token = str(value or "").strip().casefold()
    if not token:
        return None
    if token in {"quantity", "value"}:
        return token
    aliases = {
        "amount": "value",
        "trade_value": "value",
        "tradevalue": "value",
        "money": "value",
        "货值": "value",
        "金额": "value",
        "volume": "quantity",
        "physical": "quantity",
        "数量": "quantity",
        "实物": "quantity",
    }
    return aliases.get(token)


def _parse_datetime(value: Any, *, label: str, row_no: int) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise TradeLocationImportError(f"第 {row_no} 行 {label} 必须是 ISO 日期时间") from exc
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _canonical_country(value: Any) -> str:
    """Normalize alpha-2/alpha-3/M49 country tokens for validation."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    resolved = _country(raw)
    if resolved:
        return str(resolved["code"]).upper()
    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]
    return raw.zfill(3).upper() if raw.isdigit() else raw.upper()


def _record_flow(record: MaterialRecord) -> tuple[str, bool]:
    metadata = _as_dict(record.raw_metadata)
    raw = (
        metadata.get("flow") or metadata.get("tradeFlow") or metadata.get("trade_flow")
        or metadata.get("direction") or metadata.get("tradeDirection")
        or metadata.get("tradeMetric") or metadata.get("trade_metric") or metadata.get("进出口")
    )
    is_export = _is_export_flow(raw)
    return ("exports" if is_export else "imports"), is_export


def _record_measure(record: MaterialRecord) -> str | None:
    return _trade_measure_type(str(record.unit or ""), _as_dict(record.raw_metadata))


def _row_number(row: Mapping[str, Any], fallback: int = 0) -> int:
    value = row.get("__row_number__", fallback)
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def normalize_provenance_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    source_default: str = "customs_city",
    reviewed_by: str | None = None,
    review_status: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize CSV/XLSX dictionaries without touching the database."""
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            raise TradeLocationImportError(f"城市溯源第 {index} 行不是对象")
        row_no = _row_number(row, index)
        record_id = _text(row.get("source_record_id") or row.get("sourceRecordId") or row.get("record_id") or row.get("recordId"))
        locode = _canonical_code(row.get("locode") or row.get("location_code") or row.get("locationCode") or row.get("UNLOCODE") or row.get("port_code") or row.get("portCode"))
        role = _canonical_role(row.get("role") or row.get("location_role") or row.get("locationRole") or row.get("方向"))
        amount = _number(row.get("amount") if row.get("amount") is not None else row.get("allocated_amount") if row.get("allocated_amount") is not None else row.get("数量") if row.get("数量") is not None else row.get("value"))
        unit = _text(row.get("unit") or row.get("单位"))
        source = _text(row.get("source") or row.get("来源")) or source_default
        status = _canonical_status(review_status or row.get("review_status") or row.get("reviewStatus") or "pending")
        if not record_id:
            raise TradeLocationImportError(f"第 {row_no} 行缺少 source_record_id")
        if len(locode) != 5:
            raise TradeLocationImportError(f"第 {row_no} 行 locode 无效：{locode or '空'}")
        if role is None:
            raise TradeLocationImportError(f"第 {row_no} 行 role 必须是 origin 或 destination")
        if amount is None or amount <= 0:
            raise TradeLocationImportError(f"第 {row_no} 行 amount 必须为正数")
        if not unit:
            raise TradeLocationImportError(f"第 {row_no} 行缺少 unit")
        if status not in {"pending", "approved", "rejected"}:
            raise TradeLocationImportError(f"第 {row_no} 行 review_status 无效：{status}")
        key = (record_id.casefold(), locode, role, unit.casefold(), source.casefold())
        if key in seen:
            raise TradeLocationImportError(f"第 {row_no} 行与前面重复：{record_id}/{locode}/{role}/{unit}/{source}")
        seen.add(key)
        confidence = _number(row.get("confidence"))
        if confidence is not None and not 0 <= confidence <= 1:
            raise TradeLocationImportError(f"第 {row_no} 行 confidence 必须在 0 到 1 之间")
        explicit_measure = row.get("measure_type") or row.get("measureType")
        inferred_measure = _trade_measure_type(unit, {})
        canonical_explicit_measure = _canonical_measure(explicit_measure)
        if explicit_measure not in (None, "") and canonical_explicit_measure is None:
            raise TradeLocationImportError(f"第 {row_no} 行 measure_type 必须是 quantity 或 value")
        if inferred_measure is None:
            raise TradeLocationImportError(f"第 {row_no} 行 unit 无法识别为数量或金额：{unit}")
        if canonical_explicit_measure and canonical_explicit_measure != inferred_measure:
            raise TradeLocationImportError(f"第 {row_no} 行 measure_type 与 unit 冲突：{explicit_measure}/{unit}")
        source_url = _text(row.get("source_url") or row.get("sourceUrl") or row.get("来源链接"))
        evidence_id = _text(
            row.get("evidence_id")
            or row.get("evidenceId")
            or row.get("evidence_hash")
            or row.get("evidenceHash")
            or row.get("凭证ID")
        )
        if not source_url and not evidence_id:
            raise TradeLocationImportError(f"第 {row_no} 行必须提供 source_url 或 evidence_id 以便追溯")
        reviewed_by_value = _text(reviewed_by or row.get("reviewed_by") or row.get("reviewedBy") or row.get("审核人"))
        reviewed_at_value = _parse_datetime(
            row.get("reviewed_at") or row.get("reviewedAt"),
            label="reviewed_at",
            row_no=row_no,
        )
        normalized.append({
            "source_record_id": record_id,
            "locode": locode,
            "role": role,
            "amount": amount,
            "unit": unit,
            "measure_type": canonical_explicit_measure or inferred_measure,
            "source": source,
            "source_url": source_url,
            "evidence_id": evidence_id,
            "confidence": confidence,
            "review_status": status,
            "reviewed_by": reviewed_by_value,
            "reviewed_at": reviewed_at_value or (
                datetime.now(timezone.utc).replace(tzinfo=None)
                if status == "approved" and reviewed_by_value
                else None
            ),
            # A missing timestamp means "leave the existing snapshot time
            # unchanged" on an idempotent re-import.  New rows receive the
            # commit time in ``import_trade_location_rows`` below.
            "updated_at": _parse_datetime(
                row.get("updated_at") or row.get("updatedAt"),
                label="updated_at",
                row_no=row_no,
            ),
            "raw_payload": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
        })
    return normalized


def _validate_rows(
    session: Session,
    rows: list[dict[str, Any]],
    *,
    allowed_country: str = "CN",
) -> tuple[dict[str, MaterialRecord], dict[str, UNLocodeLocation]]:
    record_ids = sorted({row["source_record_id"] for row in rows})
    locodes = sorted({row["locode"] for row in rows})
    records = list(session.exec(select(MaterialRecord).where(MaterialRecord.record_id.in_(record_ids))).all())
    locations = list(session.exec(select(UNLocodeLocation).where(UNLocodeLocation.locode.in_(locodes))).all())
    record_by_id = {str(row.record_id): row for row in records}
    location_by_code = {str(row.locode).upper(): row for row in locations}
    missing_records = sorted(set(record_ids) - set(record_by_id))
    if missing_records:
        raise TradeLocationImportError(f"城市溯源引用未知贸易记录：{', '.join(missing_records[:20])}")
    missing_locations = sorted(set(locodes) - set(location_by_code))
    if missing_locations:
        raise TradeLocationImportError(f"城市溯源引用未知 UN/LOCODE：{', '.join(missing_locations[:20])}")
    allowed_country_code = _canonical_country(allowed_country or "CN")
    totals: dict[str, float] = {}
    for row in rows:
        record = record_by_id[row["source_record_id"]]
        if record.metric_type != "trade_flow":
            raise TradeLocationImportError(f"记录 {record.record_id} 不是 trade_flow，不能作为飞线来源")
        record_value = _number(record.value)
        if record_value is None or record_value <= 0:
            raise TradeLocationImportError(f"记录 {record.record_id} 的贸易数值无效")
        flow, is_export = _record_flow(record)
        expected_role = "origin" if is_export else "destination"
        if row["role"] != expected_role:
            raise TradeLocationImportError(f"记录 {record.record_id} 是 {flow}，城市端点必须是 {expected_role}")
        location = location_by_code[row["locode"]]
        if _canonical_country(location.country_code) != allowed_country_code:
            raise TradeLocationImportError(f"UN/LOCODE {row['locode']} 不属于允许的国家 {allowed_country}")
        coordinate_system = str(location.coordinate_system or "EPSG:4326").strip().upper().replace(" ", "")
        if coordinate_system not in {"EPSG:4326", "WGS84", "WGS1984"}:
            raise TradeLocationImportError(f"UN/LOCODE {row['locode']} 坐标系不是 WGS84")
        if not location.is_usable or location.longitude is None or location.latitude is None:
            raise TradeLocationImportError(f"UN/LOCODE {row['locode']} 没有启用且有效的 WGS84 坐标")
        if _number(row["amount"]) is None or row["amount"] > record_value + 1e-9:
            raise TradeLocationImportError(f"记录 {record.record_id} 的城市分配超过贸易记录数值")
        record_measure = _record_measure(record)
        if record_measure is None or row["measure_type"] != record_measure:
            raise TradeLocationImportError(f"记录 {record.record_id} 的 measure 与 unit 不一致")
        if str(row["unit"]).strip().casefold() != str(record.unit or "").strip().casefold():
            raise TradeLocationImportError(f"记录 {record.record_id} 与城市分配单位不一致：{row['unit']}/{record.unit}")
        totals[record.record_id] = totals.get(record.record_id, 0.0) + float(row["amount"])
        if totals[record.record_id] > record_value + 1e-9:
            raise TradeLocationImportError(f"记录 {record.record_id} 的城市分配累计超过贸易记录数值")
    return record_by_id, location_by_code


def import_trade_location_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    session_factory=get_session,
    dry_run: bool = False,
    source_default: str = "customs_city",
    reviewed_by: str | None = None,
    review_status: str | None = None,
    allowed_country: str = "CN",
) -> dict[str, Any]:
    normalized = normalize_provenance_rows(
        rows,
        source_default=source_default,
        reviewed_by=reviewed_by,
        review_status=review_status,
    )
    with session_factory() as session:
        records, locations = _validate_rows(session, normalized, allowed_country=allowed_country)
        existing_rows = list(session.exec(select(TradeLocationProvenance)).all())
        existing_by_key = {
            (
                str(row.source_record_id).casefold(),
                str(row.locode).upper(),
                str(row.role).casefold(),
                str(row.unit).casefold(),
                str(row.source).casefold(),
            ): row
            for row in existing_rows
        }
        # Revalidate the effective snapshot including rows already persisted.
        effective_by_record: dict[str, float] = {}
        for existing in existing_rows:
            if existing.source_record_id in records and str(existing.review_status or "pending").casefold() not in {"rejected", "已拒绝", "superseded"}:
                effective_by_record[existing.source_record_id] = effective_by_record.get(existing.source_record_id, 0.0) + float(existing.amount or 0)
        for row in normalized:
            key = (
                row["source_record_id"].casefold(),
                row["locode"].upper(),
                row["role"].casefold(),
                row["unit"].casefold(),
                row["source"].casefold(),
            )
            previous = existing_by_key.get(key)
            if previous is not None and str(previous.review_status or "pending").casefold() not in {"rejected", "已拒绝", "superseded"}:
                effective_by_record[row["source_record_id"]] -= float(previous.amount or 0)
            if row["review_status"] != "rejected":
                effective_by_record[row["source_record_id"]] = effective_by_record.get(row["source_record_id"], 0.0) + float(row["amount"])
        for record_id, total in effective_by_record.items():
            record_value = _number(records[record_id].value) or 0.0
            if total > record_value + 1e-9:
                raise TradeLocationImportError(f"记录 {record_id} 的城市分配（含已有数据）超过贸易记录数值")
        inserted = updated = unchanged = 0
        fields = tuple(field for field in TradeLocationProvenance.__table__.columns.keys() if field != "id")
        for row in normalized:
            key = (
                row["source_record_id"].casefold(),
                row["locode"].upper(),
                row["role"].casefold(),
                row["unit"].casefold(),
                row["source"].casefold(),
            )
            existing = existing_by_key.get(key)
            if existing is None:
                values = dict(row)
                values["updated_at"] = values.get("updated_at") or datetime.now(timezone.utc).replace(tzinfo=None)
                session.add(TradeLocationProvenance(**values))
                inserted += 1
                continue
            # ``reviewed_at``/``updated_at`` are audit timestamps, not source
            # identity.  Do not turn an identical retry into an UPDATE merely
            # because a fresh timestamp was generated during normalization.
            semantic_fields = tuple(field for field in fields if field not in {"reviewed_at", "updated_at"})
            changed = any(getattr(existing, field, None) != row.get(field) for field in semantic_fields)
            if not changed:
                unchanged += 1
                continue
            values = dict(row)
            values["updated_at"] = values.get("updated_at") or datetime.now(timezone.utc).replace(tzinfo=None)
            if values.get("reviewed_at") is None:
                values["reviewed_at"] = existing.reviewed_at
            for field in fields:
                setattr(existing, field, values.get(field))
            session.add(existing)
            updated += 1
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return {
        "total": len(normalized),
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "recordCount": len(records),
        "locationCount": len(locations),
        "approvedCount": sum(1 for row in normalized if row["review_status"] == "approved"),
        "pendingCount": sum(1 for row in normalized if row["review_status"] == "pending"),
        "dryRun": bool(dry_run),
    }


def provenance_rows_from_events(session: Session, *, commodity: str | None = None, year: int | None = None) -> list[dict[str, Any]]:
    """Build pending city provenance rows from staged events carrying a port code.

    Detailed customs/manifest sources do not always carry the dashboard's
    generated ``material_records.record_id``.  In that case we allow the same
    deterministic bridge as the warehouse matcher: commodity, calendar year
    and month, direction, foreign country and unit must identify exactly one
    trade row.  Ambiguous rows (including duplicated source snapshots) are
    deliberately left out instead of being assigned by proximity or order.
    """
    statement = select(TradeLogisticsEvent).where(TradeLogisticsEvent.port_code.is_not(None))
    if commodity:
        statement = statement.where(TradeLogisticsEvent.commodity == commodity)
    events = list(session.exec(statement).all())
    records = list(session.exec(select(MaterialRecord)).all())

    def event_year(event: TradeLogisticsEvent) -> int | None:
        value = event.event_time
        if isinstance(value, datetime):
            return value.year
        payload = _as_dict(event.raw_payload)
        raw = payload.get("year") or payload.get("Year") or payload.get("period") or payload.get("date")
        try:
            return int(str(raw)[:4]) if raw is not None else None
        except (TypeError, ValueError):
            return None

    def event_month(event: TradeLogisticsEvent) -> int | None:
        value = event.event_time
        if isinstance(value, datetime):
            return value.month
        payload = _as_dict(event.raw_payload)
        raw = payload.get("month") or payload.get("月份") or payload.get("period") or payload.get("date")
        token = str(raw or "")
        try:
            if len(token) >= 7 and token[4] in "-":
                return int(token[5:7])
            return int(token) if len(token) <= 2 and token else None
        except (TypeError, ValueError):
            return None

    def event_flow(event: TradeLogisticsEvent) -> str | None:
        raw = str(event.flow or "").strip().casefold()
        if not raw:
            return None
        return "exports" if _is_export_flow(raw) else "imports"

    def record_key(record: MaterialRecord) -> tuple[str, int, int, str, str, str] | None:
        metadata = _as_dict(record.raw_metadata)
        raw_flow = (
            metadata.get("flow") or metadata.get("tradeFlow") or metadata.get("trade_flow")
            or metadata.get("direction") or metadata.get("tradeDirection")
            or metadata.get("tradeMetric") or metadata.get("trade_metric") or metadata.get("进出口")
        )
        flow = "exports" if _is_export_flow(raw_flow) else "imports"
        is_export = flow == "exports"
        origin, destination = _trade_endpoints(metadata, is_export)
        foreign = destination if is_export else origin
        foreign_code = str((foreign or {}).get("code") or "").strip().upper()
        if not foreign_code:
            return None
        return (
            str(record.sub_category or "").strip().casefold(),
            record.period.year if record.period else 0,
            record.period.month if record.period else 0,
            flow,
            foreign_code,
            str(record.unit or "").strip().casefold(),
        )

    record_index: dict[tuple[str, int, int, str, str, str], list[MaterialRecord]] = {}
    for record in records:
        key = record_key(record)
        if key:
            record_index.setdefault(key, []).append(record)

    rows: list[dict[str, Any]] = []
    for event in events:
        if str(event.status or "").casefold() in {"rejected", "已拒绝", "invalid", "无效"}:
            continue
        locode = _canonical_code(event.port_code)
        if len(locode) != 5 or event.amount is None or not event.unit:
            continue
        event_year_value = event_year(event)
        if year is not None and event_year_value is not None and event_year_value != year:
            continue
        flow = event_flow(event) or "imports"
        measure_type = event.measure_type or _trade_measure_type(event.unit, {})
        if not measure_type:
            continue
        source_record_id = str(event.source_record_id or "").strip()
        source_link = "explicit"
        if not source_record_id:
            month = event_month(event)
            event_commodity = str(event.commodity or commodity or "").strip().casefold()
            foreign_raw = event.foreign_country_code or event.foreign_country_name
            foreign = _country(foreign_raw)
            foreign_code = str((foreign or {}).get("code") or foreign_raw or "").strip().upper()
            if event_year_value is None or month is None or not event_commodity or not foreign_code:
                continue
            candidates = record_index.get((
                event_commodity,
                event_year_value,
                month,
                flow,
                foreign_code,
                str(event.unit or "").strip().casefold(),
            ), [])
            if len(candidates) != 1:
                continue
            source_record_id = candidates[0].record_id
            source_link = "deterministic_bridge"
        rows.append({
            "source_record_id": source_record_id,
            "locode": locode,
            "role": "origin" if _is_export_flow(flow) else "destination",
            "amount": event.amount,
            "unit": event.unit,
            "measure_type": measure_type,
            "source": event.source or "logistics_event",
            "source_url": event.source_url,
            "evidence_id": event.evidence_hash or f"{event.source}:{event.external_id}",
            "review_status": "pending",
            "raw_payload": {
                **(_as_dict(event.raw_payload)),
                "sourceRecordLink": source_link,
                **({"eventYear": event_year_value} if event_year_value is not None else {}),
            },
        })
    return rows


# These aliases deliberately describe declaration/line-level fields only.  A
# ``material_records`` row is normally a monthly/partner aggregate; its
# top-level ``value`` is therefore never used to manufacture a port amount.
_EMBEDDED_LOCATION_FIELDS = (
    "portCode", "port_code", "locode", "UNLOCODE", "locationCode", "location_code",
    "port", "口岸代码", "进出境口岸",
)
_EMBEDDED_DOCUMENT_FIELDS = (
    "evidenceId", "evidence_id", "evidenceHash", "evidence_hash",
    "declarationNo", "declaration_no", "billNo", "bill_no",
    "orderNo", "order_no", "documentId", "document_id",
)
_EMBEDDED_SOURCE_URL_FIELDS = ("sourceUrl", "source_url", "url", "来源链接")
_EMBEDDED_UNIT_FIELDS = ("declaredUnit", "declared_unit", "declarationUnit", "lineUnit", "unit", "单位")
_EMBEDDED_QUANTITY_FIELDS = (
    "declaredQuantity", "declared_quantity", "declarationQuantity", "declaration_quantity",
    "lineQuantity", "line_quantity", "declaredQty", "declared_qty", "报关数量", "申报数量",
)
_EMBEDDED_VALUE_FIELDS = (
    "declaredValue", "declared_value", "declarationValue", "declaration_value",
    "lineValue", "line_value", "declaredAmount", "declared_amount", "报关金额", "申报金额",
)


def _first_mapping_value(mapping: Mapping[str, Any], keys: Iterable[str]) -> Any:
    """Return the first explicitly present, non-empty mapping value."""
    for key in keys:
        if key in mapping and mapping.get(key) not in (None, ""):
            return mapping.get(key)
    # A few upstream JSON envelopes use snake/camel case variants that are
    # not worth adding to every alias list.  Keep this fallback exact after
    # normalizing the key, so broad fuzzy matches cannot turn a transport
    # label or aggregate value into a location amount.
    normalized = {
        "".join(character for character in str(key).casefold() if character.isalnum()): value
        for key, value in mapping.items()
    }
    for key in keys:
        compact = "".join(character for character in str(key).casefold() if character.isalnum())
        value = normalized.get(compact)
        if value not in (None, ""):
            return value
    return None


def _embedded_evidence_items(record: MaterialRecord) -> list[tuple[Mapping[str, Any], str]]:
    """Return location-bearing evidence envelopes retained on one record.

    The source manifest stores ``logisticsEvidence`` as a list, but accepting
    a mapping here keeps the bridge compatible with older JSON snapshots.  A
    top-level metadata/geo_ref object is considered only when it contains an
    explicit port/LOCODE and is still subject to the declaration amount and
    evidence-identity checks in :func:`provenance_rows_from_material_records`.
    """
    containers: list[tuple[str, Mapping[str, Any]]] = []
    for name, value in (
        ("raw_metadata", _as_dict(record.raw_metadata)),
        ("geo_ref", _as_dict(record.geo_ref)),
    ):
        if not value:
            continue
        containers.append((name, value))

    result: list[tuple[Mapping[str, Any], str]] = []
    seen: set[str] = set()
    for container_name, container in containers:
        for field in ("logisticsEvidence", "locationEvidence", "cityPortEvidence", "evidence"):
            value = container.get(field)
            if isinstance(value, Mapping):
                # A single evidence object has a location key; otherwise it
                # is treated as an object keyed by evidence/document ID.
                if _first_mapping_value(value, _EMBEDDED_LOCATION_FIELDS) is not None:
                    candidates: Iterable[Any] = (value,)
                else:
                    candidates = value.values()
            elif isinstance(value, (list, tuple)):
                candidates = value
            else:
                candidates = ()
            for candidate in candidates:
                if not isinstance(candidate, Mapping):
                    continue
                locode = _first_mapping_value(candidate, _EMBEDDED_LOCATION_FIELDS)
                if locode in (None, ""):
                    continue
                try:
                    marker = json.dumps(dict(candidate), ensure_ascii=False, sort_keys=True, default=str)
                except (TypeError, ValueError):
                    marker = repr(sorted((str(key), str(value)) for key, value in candidate.items()))
                marker = f"{container_name}:{marker}"
                if marker not in seen:
                    seen.add(marker)
                    result.append((candidate, f"{container_name}.{field}"))

        # Some integrations place a single location envelope directly under
        # ``geo_ref`` or ``raw_metadata`` instead of using a list field.
        if _first_mapping_value(container, _EMBEDDED_LOCATION_FIELDS) is not None:
            try:
                marker = json.dumps(dict(container), ensure_ascii=False, sort_keys=True, default=str)
            except (TypeError, ValueError):
                marker = repr(sorted((str(key), str(value)) for key, value in container.items()))
            marker = f"{container_name}:direct:{marker}"
            if marker not in seen:
                seen.add(marker)
                result.append((container, f"{container_name}.direct"))
    return result


def provenance_rows_from_material_records(
    session: Session,
    *,
    commodity: str | None = None,
    year: int | None = None,
    measure: str | None = None,
) -> list[dict[str, Any]]:
    """Extract pending city/port rows from explicit evidence on trade records.

    This is intentionally an extraction step, not an allocation heuristic.
    It accepts only a real ``material_records.record_id`` plus a declaration,
    bill, order or evidence identity, a usable-looking port/LOCODE token, and
    a declaration-level quantity/value field matching the record's native
    measure.  Aggregate ``record.value`` is never copied into a port row.
    The resulting rows remain ``pending`` until an operator reviews and
    imports them through :func:`import_trade_location_rows`.
    """
    requested_measure = _canonical_measure(measure) if measure not in (None, "") else None
    if measure not in (None, "") and requested_measure is None:
        raise TradeLocationImportError("measure 必须是 quantity 或 value")

    statement = select(MaterialRecord).where(MaterialRecord.metric_type == "trade_flow")
    if commodity:
        statement = statement.where(MaterialRecord.sub_category == commodity)
    records = list(session.exec(statement).all())
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str, str, float]] = set()
    for record in records:
        if year is not None:
            period = record.period
            if period is None or getattr(period, "year", None) != int(year):
                continue
        record_amount = _number(record.value)
        if record_amount is None or record_amount <= 0 or not record.unit:
            continue
        record_measure = _record_measure(record)
        if record_measure is None or (requested_measure and record_measure != requested_measure):
            continue
        _flow, is_export = _record_flow(record)
        role = "origin" if is_export else "destination"
        metadata = _as_dict(record.raw_metadata)
        record_source = _text(record.source) or "material_record_evidence"
        record_source_url = _text(record.source_url)
        for evidence, evidence_path in _embedded_evidence_items(record):
            locode = _canonical_code(_first_mapping_value(evidence, _EMBEDDED_LOCATION_FIELDS))
            if len(locode) != 5:
                continue
            evidence_id = _text(_first_mapping_value(evidence, _EMBEDDED_DOCUMENT_FIELDS))
            if not evidence_id:
                # A source URL by itself is acceptable to the validator, but
                # keep it as the trace key only when the envelope is still
                # tied to this exact material record.
                evidence_id = None
            source_url = _text(_first_mapping_value(evidence, _EMBEDDED_SOURCE_URL_FIELDS)) or record_source_url
            amount_field = _EMBEDDED_QUANTITY_FIELDS if record_measure == "quantity" else _EMBEDDED_VALUE_FIELDS
            raw_amount = _first_mapping_value(evidence, amount_field)
            amount = _number(raw_amount)
            if amount is None or amount <= 0:
                # The top-level aggregate value is deliberately not a
                # fallback.  A port label without a declaration-level amount
                # is retained as evidence by the source manifest but cannot
                # produce a drawable route.
                continue
            unit = _text(_first_mapping_value(evidence, _EMBEDDED_UNIT_FIELDS)) or str(record.unit).strip()
            raw_explicit_measure = _first_mapping_value(
                evidence, ("measureType", "measure_type", "declaredMeasureType")
            )
            explicit_measure = _canonical_measure(raw_explicit_measure)
            if raw_explicit_measure not in (None, "") and explicit_measure is None:
                # Do not emit a candidate that the normal importer would
                # reject.  Unknown measure labels are kept in the original
                # evidence envelope for manual correction.
                continue
            if explicit_measure and explicit_measure != record_measure:
                continue
            # An evidence URL or stable document identity is required by the
            # normal importer.  ``record.source_url`` is acceptable when the
            # embedded envelope has no separate URL because source_record_id
            # still anchors the exact aggregate row.
            if not evidence_id and not source_url:
                continue
            dedupe_key = (
                str(record.record_id).casefold(), locode, role,
                str(unit).casefold(), record_source.casefold(), round(amount, 12),
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            rows.append({
                "source_record_id": record.record_id,
                "locode": locode,
                "role": role,
                "amount": amount,
                "unit": unit,
                "measure_type": record_measure,
                "source": record_source,
                "source_url": source_url,
                "evidence_id": evidence_id,
                "review_status": "pending",
                "raw_payload": {
                    **{str(key): value for key, value in evidence.items()},
                    "sourceRecordLink": "embedded_logistics_evidence",
                    "evidencePath": evidence_path,
                    "recordAmount": record_amount,
                    "recordUnit": record.unit,
                    "recordMeasure": record_measure,
                    "recordSource": metadata.get("dataset") or record.source,
                },
            })
    return rows


def _location_is_usable(location: UNLocodeLocation | None) -> bool:
    if location is None or not location.is_usable:
        return False
    coordinate_system = str(location.coordinate_system or "EPSG:4326").strip().upper().replace(" ", "")
    if coordinate_system not in {"EPSG:4326", "WGS84", "WGS1984"}:
        return False
    longitude = _number(location.longitude)
    latitude = _number(location.latitude)
    return (
        longitude is not None and latitude is not None
        and -180 <= longitude <= 180 and -90 <= latitude <= 90
    )


def export_unmapped_location_worklist(
    output: Path | str,
    *,
    commodity: str,
    year: int,
    measure: str = "quantity",
    session_factory=get_session,
) -> dict[str, Any]:
    """Export records whose selected amount is not assigned to a city/port.

    The worklist is a review aid, not an allocation.  It never fills a
    UN/LOCODE, amount, or evidence identifier automatically.  A user may copy
    a row for a split allocation, fill those fields from an authoritative
    detail source, and submit it through :func:`import_trade_location_rows`.
    """
    requested_measure = _canonical_measure(measure)
    if requested_measure is None:
        raise TradeLocationImportError("measure 必须是 quantity 或 value")
    try:
        selected_year = int(year)
    except (TypeError, ValueError) as exc:
        raise TradeLocationImportError("year 必须是数字") from exc

    output_path = Path(output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    start = datetime(selected_year, 1, 1)
    end = datetime(selected_year + 1, 1, 1)
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    mapped_records = 0
    unmapped_amount_by_unit: dict[str, float] = {}
    units: dict[str, str] = {}

    with session_factory() as session:
        records = list(session.exec(select(MaterialRecord).where(
            MaterialRecord.sub_category == commodity,
            MaterialRecord.metric_type == "trade_flow",
            MaterialRecord.period >= start,
            MaterialRecord.period < end,
        )).all())
        selected: list[MaterialRecord] = []
        for record in records:
            record_amount = _number(record.value)
            record_measure = _record_measure(record)
            if record_amount is None or record_amount <= 0 or record_measure != requested_measure:
                continue
            if not record.unit:
                warnings.append(f"记录 {record.record_id} 缺少单位，未导出")
                continue
            selected.append(record)
        selected_by_id = {str(record.record_id): record for record in selected}

        record_ids = [str(record.record_id) for record in selected]
        provenance_rows: list[TradeLocationProvenance] = []
        if record_ids:
            provenance_rows = list(session.exec(
                select(TradeLocationProvenance).where(
                    TradeLocationProvenance.source_record_id.in_(record_ids)
                )
            ).all())
        locodes = sorted({str(row.locode).upper() for row in provenance_rows if row.locode})
        locations: dict[str, UNLocodeLocation] = {}
        if locodes:
            locations = {
                str(location.locode).upper(): location
                for location in session.exec(
                    select(UNLocodeLocation).where(UNLocodeLocation.locode.in_(locodes))
                ).all()
            }

        approved_by_record: dict[str, float] = {}
        for mapped in provenance_rows:
            source_id = str(mapped.source_record_id or "")
            record = selected_by_id.get(source_id)
            if record is None:
                continue
            flow, is_export = _record_flow(record)
            expected_role = "origin" if is_export else "destination"
            status = str(mapped.review_status or "pending").casefold()
            if (
                status not in {"approved", "已确认", "已应用", "applied", "通过"}
                or str(mapped.role or "").casefold() != expected_role
                or str(mapped.unit or "").casefold() != str(record.unit or "").casefold()
                or str(mapped.measure_type or "").casefold() != requested_measure
                or not _location_is_usable(locations.get(str(mapped.locode or "").upper()))
                or _number(mapped.amount) is None
                or (_number(mapped.amount) or 0) <= 0
            ):
                continue
            approved_by_record[source_id] = approved_by_record.get(source_id, 0.0) + float(mapped.amount)

        for record in selected:
            record_amount = float(_number(record.value) or 0.0)
            mapped_amount = approved_by_record.get(str(record.record_id), 0.0)
            if mapped_amount > record_amount + 1e-9:
                warnings.append(f"记录 {record.record_id} 的城市/口岸分配超过贸易数值，按未映射导出")
                mapped_amount = 0.0
            remaining_amount = max(record_amount - mapped_amount, 0.0)
            if mapped_amount > 0:
                mapped_records += 1
            if remaining_amount <= 1e-9:
                continue

            metadata = _as_dict(record.raw_metadata)
            flow, is_export = _record_flow(record)
            foreign_raw = (
                metadata.get("destinationCode") or metadata.get("destination_code")
                or metadata.get("partnerCode") or metadata.get("partner_code")
                or metadata.get("destination")
            ) if is_export else (
                metadata.get("originCode") or metadata.get("origin_code")
                or metadata.get("partnerCode") or metadata.get("partner_code")
                or metadata.get("origin")
            )
            foreign = _country(foreign_raw)
            foreign_code = foreign.get("code") if foreign else str(foreign_raw or "")
            foreign_name = foreign.get("name") if foreign else str(foreign_raw or "未解析国家")
            unit = str(record.unit or "")
            units.setdefault(unit.casefold(), unit)
            unmapped_amount_by_unit[unit.casefold()] = unmapped_amount_by_unit.get(unit.casefold(), 0.0) + remaining_amount
            rows.append({
                "source_record_id": record.record_id,
                "commodity": commodity,
                "year": selected_year,
                "flow": flow,
                "foreign_country_code": foreign_code,
                "foreign_country_name": foreign_name,
                "record_amount": record_amount,
                "remaining_amount": remaining_amount,
                "amount": "",
                "unit": unit,
                "measure_type": requested_measure,
                "locode": "",
                "role": "origin" if is_export else "destination",
                "source": record.source or "",
                "source_url": "",
                "evidence_id": "",
                "review_status": "pending",
                "reviewed_by": "",
            })

    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOCATION_WORKLIST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    if len(units) == 1:
        unit: str | None = next(iter(units.values()))
    elif len(units) > 1:
        unit = "mixed"
        warnings.insert(0, f"{requested_measure}口径包含多个单位，未映射数值按单位分别统计")
    else:
        unit = None
    return {
        "output": str(output_path),
        "commodity": commodity,
        "year": selected_year,
        "measure": requested_measure,
        "totalRecords": len(records),
        "selectedRecords": len(selected),
        "exportedRecords": len(rows),
        "mappedRecords": mapped_records,
        "unmappedAmount": round(sum(unmapped_amount_by_unit.values()), 4) if len(units) <= 1 else None,
        "unmappedAmountByUnit": {
            units.get(key, key): round(value, 4)
            for key, value in unmapped_amount_by_unit.items()
        },
        "unit": unit,
        "warnings": list(dict.fromkeys(warnings))[:20],
    }


def write_provenance_table(rows: Iterable[Mapping[str, Any]], output: Path | str) -> dict[str, Any]:
    """Write normalized city/port rows as an Excel-friendly UTF-8-SIG CSV."""
    normalized = normalize_provenance_rows(rows)
    output_path = Path(output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=PROVENANCE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(normalized)
    return {
        "output": str(output_path),
        "total": len(normalized),
        "approvedCount": sum(1 for row in normalized if row["review_status"] == "approved"),
        "pendingCount": sum(1 for row in normalized if row["review_status"] == "pending"),
    }


def load_table(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:  # pragma: no cover - deployment dependency
            raise TradeLocationImportError("读取 Excel 需要 openpyxl") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook.active
        values = list(sheet.values)
        if not values:
            return []
        headers = [str(value or "").strip() for value in values[0]]
        return [dict(zip(headers, row)) | {"__row_number__": index} for index, row in enumerate(values[1:], start=2) if any(value is not None for value in row)]
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row, __row_number__=index) for index, row in enumerate(csv.DictReader(handle), start=2)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入已核验的贸易记录—UN/LOCODE 城市/口岸溯源")
    parser.add_argument("--file", type=Path, help="城市溯源 CSV/XLSX 文件")
    parser.add_argument("--source", default="customs_city", help="缺省来源标识")
    parser.add_argument("--review-status", choices=("pending", "approved", "rejected"), default=None)
    parser.add_argument("--reviewer", help="当 review-status=approved 时的审核人")
    parser.add_argument("--allowed-country", default="CN", help="允许的 UN/LOCODE 国家，默认 CN")
    parser.add_argument("--from-events", action="store_true", help="从已暂存物流事件的 port_code 生成待审核城市溯源")
    parser.add_argument(
        "--from-records", action="store_true",
        help="从 material_records.raw_metadata/geo_ref 中已有的明细口岸证据生成待审核城市溯源",
    )
    parser.add_argument("--commodity", help="--from-events/--from-records 商品筛选")
    parser.add_argument("--year", type=int, help="--from-events/--from-records 年份筛选")
    parser.add_argument("--output", type=Path, help="仅生成城市溯源 CSV，不写入数据库")
    parser.add_argument("--export-unmapped", type=Path, help="导出待填写的城市/口岸未映射工作表")
    parser.add_argument(
        "--measure", choices=("quantity", "value"), default=None,
        help="--export-unmapped 或 --from-records 的数量/金额口径；未指定时按贸易记录原生口径提取",
    )
    parser.add_argument("--dry-run", action="store_true", help="只校验/统计，不写入数据库")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        ensure_map_schema(get_engine())
        if args.export_unmapped:
            if not args.commodity or args.year is None:
                raise TradeLocationImportError("--export-unmapped 必须同时提供 --commodity 和 --year")
            result = export_unmapped_location_worklist(
                args.export_unmapped,
                commodity=args.commodity,
                year=args.year,
                measure=args.measure or "quantity",
            )
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 0
        rows: list[dict[str, Any]] = []
        if args.file:
            path = args.file.expanduser().resolve()
            if not path.is_file():
                raise TradeLocationImportError(f"找不到城市溯源文件：{path}")
            rows.extend(load_table(path))
        if args.from_events and args.from_records:
            raise TradeLocationImportError("不能同时使用 --from-events 和 --from-records")
        if args.from_events:
            with get_session() as session:
                rows.extend(provenance_rows_from_events(session, commodity=args.commodity, year=args.year))
        if args.from_records:
            with get_session() as session:
                rows.extend(provenance_rows_from_material_records(
                    session,
                    commodity=args.commodity,
                    year=args.year,
                    measure=args.measure,
                ))
        if not rows:
            # A requested event export is still useful when the selected
            # source has no port-bearing evidence yet: emit an empty,
            # schema-valid CSV instead of turning a legitimate zero-result
            # lookup into a command-line error.
            if args.output and (args.from_events or args.from_records):
                result = write_provenance_table(rows, args.output)
                print(json.dumps(result, ensure_ascii=False, default=str))
                return 0
            raise TradeLocationImportError("至少提供 --file、--from-events 或 --from-records")
        if args.output:
            result = write_provenance_table(rows, args.output)
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 0
        result = import_trade_location_rows(
            rows,
            source_default=args.source,
            review_status=args.review_status,
            reviewed_by=args.reviewer,
            allowed_country=args.allowed_country,
            dry_run=args.dry_run,
        )
    except (TradeLocationImportError, OSError, ValueError) as exc:
        raise SystemExit(f"城市溯源导入失败：{exc}") from None
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


__all__ = [
    "TradeLocationImportError",
    "import_trade_location_rows",
    "load_table",
    "normalize_provenance_rows",
    "provenance_rows_from_events",
    "provenance_rows_from_material_records",
    "export_unmapped_location_worklist",
    "write_provenance_table",
]


if __name__ == "__main__":
    raise SystemExit(main())
