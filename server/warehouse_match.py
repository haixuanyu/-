"""Generate and review evidence-backed trade-to-warehouse candidates.

The matcher is deliberately conservative.  A detailed event may point to a
warehouse directly, or it may be bridged to one dashboard aggregate when the
commodity/year/direction/partner/unit tuple is unique.  City, port, nearest
warehouse and country-center heuristics are never used.  Generated rows stay
``pending`` until an operator explicitly approves them.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from sqlmodel import Session, select

try:
    from server.map_data import (
        _as_dict,
        _country,
        _is_active_warehouse,
        _is_export_flow,
        _normalize_trade_measure,
        _trade_endpoints,
        _trade_measure_type,
        _year_bounds,
        ensure_map_schema,
    )
    from server.material_store import (
        MaterialRecord,
        TradeLogisticsEvent,
        TradeWarehouseAllocation,
        TradeWarehouseMatchCandidate,
        WarehouseLocation,
        WarehouseSourceRecord,
        get_engine,
        get_session,
    )
    from server.warehouse_import import import_warehouse_rows
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _as_dict, _country, _is_active_warehouse, _is_export_flow, _normalize_trade_measure, _trade_endpoints, _trade_measure_type, _year_bounds, ensure_map_schema
    from material_store import MaterialRecord, TradeLogisticsEvent, TradeWarehouseAllocation, TradeWarehouseMatchCandidate, WarehouseLocation, WarehouseSourceRecord, get_engine, get_session
    from warehouse_import import import_warehouse_rows


REVIEW_STATUSES = frozenset({"pending", "approved", "rejected", "applied", "superseded"})


@dataclass(frozen=True)
class MatchStats:
    source_record_count: int
    candidate_count: int
    auto_review_count: int
    unresolved_record_count: int
    amount_by_unit: dict[str, float]
    warnings: list[str]
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _row_value(row: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if isinstance(row, Mapping):
            value = row.get(key)
        else:
            value = getattr(row, key, None)
        if value is not None:
            return value
    return default


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        current = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _canonical_code(value: Any) -> str:
    token = str(value or "").strip()
    if token.endswith(".0") and token[:-2].isdigit():
        token = token[:-2]
    return token.zfill(3) if token.isdigit() else token.casefold()


def _record_flow(record: MaterialRecord) -> tuple[str, bool]:
    metadata = _as_dict(record.raw_metadata)
    raw = (
        metadata.get("flow") or metadata.get("tradeFlow") or metadata.get("trade_flow")
        or metadata.get("direction") or metadata.get("tradeDirection")
        or metadata.get("tradeMetric") or metadata.get("trade_metric") or metadata.get("进出口")
    )
    is_export = _is_export_flow(raw)
    return ("exports" if is_export else "imports"), is_export


def _record_foreign_code(record: MaterialRecord, is_export: bool) -> str | None:
    metadata = _as_dict(record.raw_metadata)
    origin, destination = _trade_endpoints(metadata, is_export)
    foreign = destination if is_export else origin
    if foreign:
        return _canonical_code(foreign.get("code"))
    explicit_origin = metadata.get("originCode") or metadata.get("origin_code")
    explicit_destination = metadata.get("destinationCode") or metadata.get("destination_code")
    partner_code = metadata.get("partnerCode") or metadata.get("partner_code")
    raw_foreign = (explicit_destination or partner_code) if is_export else (explicit_origin or partner_code)
    return _canonical_code(raw_foreign) or None


def _event_year(event: TradeLogisticsEvent) -> int | None:
    event_time = _row_value(event, "event_time", "eventTime")
    if isinstance(event_time, datetime):
        return event_time.year
    try:
        return datetime.fromisoformat(str(event_time).replace("Z", "+00:00")).year
    except (TypeError, ValueError):
        payload = _as_dict(_row_value(event, "raw_payload"))
        value = payload.get("year") or payload.get("Year") or payload.get("period") or payload.get("date")
        try:
            return int(str(value)[:4]) if value is not None else None
        except (TypeError, ValueError):
            return None


def _event_month(event: TradeLogisticsEvent) -> int | None:
    event_time = _row_value(event, "event_time", "eventTime")
    if isinstance(event_time, datetime):
        return event_time.month
    try:
        return datetime.fromisoformat(str(event_time).replace("Z", "+00:00")).month
    except (TypeError, ValueError):
        payload = _as_dict(_row_value(event, "raw_payload"))
        value = payload.get("month") or payload.get("月份") or payload.get("period") or payload.get("date")
        try:
            text_value = str(value)
            return int(text_value[5:7]) if len(text_value) >= 7 and text_value[4] in "-/" else None
        except (TypeError, ValueError):
            return None


def _event_flow(event: TradeLogisticsEvent) -> str | None:
    value = _row_value(event, "flow")
    if value in (None, ""):
        return None
    return "exports" if _is_export_flow(value) else "imports"


def _event_foreign_code(event: TradeLogisticsEvent) -> str | None:
    value = _row_value(event, "foreign_country_code", "foreignCountryCode")
    location = _country(value, _row_value(event, "foreign_country_name", "foreignCountryName"))
    return location["code"] if location else (_canonical_code(value) or None)


def _usable_warehouses(session: Session) -> dict[str, WarehouseLocation]:
    rows = list(session.exec(select(WarehouseLocation)).all())
    result: dict[str, WarehouseLocation] = {}
    for row in rows:
        if not _is_active_warehouse(_row_value(row, "active", default=True)):
            continue
        longitude = _number(_row_value(row, "longitude", "lon"))
        latitude = _number(_row_value(row, "latitude", "lat"))
        if longitude is None or latitude is None or not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
            continue
        warehouse_id = str(_row_value(row, "warehouse_id", "warehouseId", default="") or "").strip()
        if warehouse_id:
            result[warehouse_id.casefold()] = row
    return result


def _source_warehouse_index(session: Session) -> tuple[dict[tuple[str, str], str], dict[str, set[str]]]:
    by_source_external: dict[tuple[str, str], str] = {}
    by_external: dict[str, set[str]] = defaultdict(set)
    rows = list(session.exec(select(WarehouseSourceRecord)).all())
    for row in rows:
        warehouse_id = str(_row_value(row, "warehouse_id", "warehouseId", default="") or "").strip()
        external_id = str(_row_value(row, "external_id", "externalId", default="") or "").strip()
        source = str(_row_value(row, "source", default="") or "").strip()
        status = str(_row_value(row, "status", default="candidate") or "candidate").casefold()
        if not warehouse_id or not external_id or status not in {"confirmed", "applied", "已确认", "已应用"}:
            continue
        by_source_external[(source.casefold(), external_id.casefold())] = warehouse_id
        by_external[external_id.casefold()].add(warehouse_id)
    return by_source_external, by_external


def _resolve_event_warehouse(
    event: TradeLogisticsEvent,
    warehouses: Mapping[str, WarehouseLocation],
    by_source_external: Mapping[tuple[str, str], str],
    by_external: Mapping[str, set[str]],
) -> tuple[str | None, str | None]:
    direct = str(_row_value(event, "warehouse_id", "warehouseId", default="") or "").strip()
    if direct:
        warehouse = warehouses.get(direct.casefold())
        canonical = str(_row_value(warehouse, "warehouse_id", "warehouseId", default=direct) or direct).strip() if warehouse else None
        return (canonical, "direct_warehouse_id" if warehouse else "warehouse_not_usable")
    external = str(_row_value(event, "external_warehouse_ref", "externalWarehouseRef", default="") or "").strip()
    if not external:
        return None, "warehouse_reference_missing"
    source = str(_row_value(event, "source", default="") or "").strip().casefold()
    mapped = by_source_external.get((source, external.casefold()))
    if mapped is None:
        candidates = by_external.get(external.casefold(), set())
        mapped = next(iter(candidates)) if len(candidates) == 1 else None
    if mapped is None:
        return None, "warehouse_reference_unresolved"
    warehouse = warehouses.get(mapped.casefold())
    if warehouse is None:
        return None, "warehouse_not_usable"
    canonical = str(_row_value(warehouse, "warehouse_id", "warehouseId", default=mapped) or mapped).strip()
    return canonical, "external_warehouse_reference"


def _candidate_key(source_record_id: str, warehouse_id: str, unit: str, method: str) -> tuple[str, str, str, str]:
    return (source_record_id.casefold(), warehouse_id.casefold(), unit.casefold(), method)


def _candidate_from_event(
    record: MaterialRecord,
    event: TradeLogisticsEvent,
    *,
    warehouse_id: str,
    method: str,
    confidence: float,
    amount: float,
    measure: str,
) -> dict[str, Any]:
    event_id = f"{_row_value(event, 'source', default='source')}:{_row_value(event, 'external_id', default=_row_value(event, 'id', default='event'))}"
    evidence_ids = [event_id]
    evidence_hash = _row_value(event, "evidence_hash", "evidenceHash")
    if evidence_hash and str(evidence_hash) not in evidence_ids:
        evidence_ids.append(str(evidence_hash))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return {
        "source_record_id": record.record_id,
        "warehouse_id": warehouse_id,
        "suggested_amount": round(amount, 8),
        "unit": str(record.unit or _row_value(event, "unit") or "").strip(),
        "measure_type": measure,
        "match_method": method,
        "confidence": confidence,
        "evidence_ids": evidence_ids,
        "explanation": {
            "eventId": event_id,
            "documentType": _row_value(event, "document_type", "documentType"),
            "documentId": _row_value(event, "document_id", "documentId"),
            "eventTime": _iso(_row_value(event, "event_time", "eventTime")),
            "warehouseResolution": method,
            "sourceRecordLink": "explicit" if _row_value(event, "source_record_id", "sourceRecordId") else "deterministic_bridge",
        },
        "review_status": "pending",
        "created_at": now,
        "updated_at": now,
    }


def _upsert_candidates(session: Session, rows: Sequence[dict[str, Any]]) -> None:
    for incoming in rows:
        existing = session.exec(select(TradeWarehouseMatchCandidate).where(
            TradeWarehouseMatchCandidate.source_record_id == incoming["source_record_id"],
            TradeWarehouseMatchCandidate.warehouse_id == incoming["warehouse_id"],
            TradeWarehouseMatchCandidate.unit == incoming["unit"],
            TradeWarehouseMatchCandidate.match_method == incoming["match_method"],
        )).first()
        if existing is None:
            session.add(TradeWarehouseMatchCandidate(**incoming))
            continue
        # A new source snapshot may carry a revised amount or evidence list.
        # Such a change invalidates a previous approval and must return to
        # pending; an unchanged candidate keeps its review decision.
        prior_status = existing.review_status
        materially_changed = any(
            getattr(existing, field, None) != incoming.get(field)
            for field in ("suggested_amount", "unit", "measure_type", "match_method", "confidence", "evidence_ids", "explanation")
        )
        for field, value in incoming.items():
            if field in {"review_status", "reviewed_by", "reviewed_at", "created_at"}:
                continue
            setattr(existing, field, value)
        existing.review_status = "pending" if materially_changed and prior_status in {"approved", "applied"} else (prior_status or "pending")
        if materially_changed and prior_status in {"approved", "applied"}:
            existing.reviewed_by = None
            existing.reviewed_at = None
        session.add(existing)


def generate_match_candidates(
    *,
    commodity: str,
    year: int,
    measure: str = "quantity",
    session_factory: Callable[[], Session] = get_session,
    write_candidates: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Return deterministic candidates and optionally persist them as pending."""
    normalized_measure = str(measure or "quantity").strip().casefold()
    if normalized_measure not in {"quantity", "value"}:
        raise ValueError("measure must be quantity or value")
    start, end = _year_bounds(int(year))
    warnings: list[str] = []
    with session_factory() as session:
        records = list(session.exec(select(MaterialRecord).where(
            MaterialRecord.sub_category == commodity,
            MaterialRecord.metric_type == "trade_flow",
            MaterialRecord.period >= start,
            MaterialRecord.period < end,
        )).all())
        selected: list[MaterialRecord] = []
        for record in records:
            amount = _number(record.value)
            if amount is None or amount <= 0:
                continue
            if _trade_measure_type(record.unit, _as_dict(record.raw_metadata)) != normalized_measure:
                continue
            selected.append(record)
        record_by_id = {record.record_id.casefold(): record for record in selected}
        all_record_by_id = {record.record_id.casefold(): record for record in records}
        direct_event_count: dict[str, int] = defaultdict(int)
        events = [event for event in session.exec(select(TradeLogisticsEvent)).all() if str(_row_value(event, "status", default="staged") or "").casefold() not in {"rejected", "superseded"}]
        for event in events:
            source_record_id = str(_row_value(event, "source_record_id", "sourceRecordId", default="") or "").strip().casefold()
            if source_record_id in record_by_id:
                direct_event_count[source_record_id] += 1
        bridge_index: dict[tuple[str, int, int, str, str, str], list[MaterialRecord]] = defaultdict(list)
        bridge_year_index: dict[tuple[str, int, str, str, str], list[MaterialRecord]] = defaultdict(list)
        for record in selected:
            flow, is_export = _record_flow(record)
            foreign_code = _record_foreign_code(record, is_export) or ""
            bridge_index[(str(record.sub_category or "").casefold(), int(record.period.year), int(record.period.month), flow, foreign_code, str(record.unit or "").casefold())].append(record)
            bridge_year_index[(str(record.sub_category or "").casefold(), int(record.period.year), flow, foreign_code, str(record.unit or "").casefold())].append(record)
        warehouses = _usable_warehouses(session)
        by_source_external, by_external = _source_warehouse_index(session)
        existing_allocations = list(session.exec(select(TradeWarehouseAllocation)).all())
        already_mapped: dict[str, float] = defaultdict(float)
        for allocation in existing_allocations:
            review_status = str(_row_value(allocation, "review_status", default="approved") or "approved").casefold()
            if review_status in {"pending", "rejected", "superseded", "待审核", "已拒绝"}:
                continue
            key = str(_row_value(allocation, "source_record_id", default="") or "").casefold()
            if key not in record_by_id:
                continue
            if str(_row_value(allocation, "unit", default="") or "").casefold() != str(record_by_id[key].unit or "").casefold():
                continue
            amount = _number(_row_value(allocation, "allocated_quantity", "quantity"))
            if amount is not None and amount > 0:
                already_mapped[key] += amount

        aggregated: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        proposed_amount: dict[str, float] = defaultdict(float)
        unresolved: set[str] = set(record_by_id)
        for record_key, mapped_amount in already_mapped.items():
            record_amount = _number(record_by_id[record_key].value) or 0.0
            if mapped_amount >= record_amount - 1e-9:
                unresolved.discard(record_key)
        for event in events:
            source_record_id = str(_row_value(event, "source_record_id", "sourceRecordId", default="") or "").strip()
            direct_record = record_by_id.get(source_record_id.casefold()) if source_record_id else None
            matched_records: list[MaterialRecord] = []
            link_kind = "explicit"
            if direct_record is not None:
                matched_records = [direct_record]
            elif source_record_id:
                if source_record_id.casefold() not in all_record_by_id:
                    warnings.append(f"事件 {_row_value(event, 'external_id', default='?')} 引用了未知贸易记录 {source_record_id}")
                continue
            else:
                event_year = _event_year(event)
                event_month = _event_month(event)
                event_flow = _event_flow(event)
                event_foreign = _event_foreign_code(event)
                event_commodity = str(_row_value(event, "commodity", "sub_category", default="") or "").casefold()
                event_unit = str(_row_value(event, "unit", default="") or "").casefold()
                if event_year is None or event_month is None or event_flow is None or not event_foreign or not event_commodity or not event_unit:
                    continue
                matched_records = bridge_index.get((event_commodity, event_year, event_month, event_flow, event_foreign, event_unit), [])
                if not matched_records:
                    # Annual aggregates are conventionally stored on January
                    # 1.  If there is no month-level hit, allow a unique
                    # year-level bridge; multiple candidates remain blocked.
                    matched_records = bridge_year_index.get((event_commodity, event_year, event_flow, event_foreign, event_unit), [])
                link_kind = "bridge"
                if len(matched_records) != 1:
                    continue
            warehouse_id, warehouse_resolution = _resolve_event_warehouse(event, warehouses, by_source_external, by_external)
            if warehouse_id is None:
                if matched_records:
                    warnings.append(f"事件 {_row_value(event, 'external_id', default='?')} 未解析到可用仓库（{warehouse_resolution}）")
                continue
            event_unit = str(_row_value(event, "unit", default="") or "").strip()
            raw_event_measure = str(_row_value(event, "measure_type", "measureType", default="") or "").strip().casefold() or None
            known_measure_aliases = {
                "quantity", "value", "amount", "trade_value", "tradevalue", "money", "货值", "金额",
                "volume", "physical", "数量", "实物",
            }
            event_measure = _normalize_trade_measure(raw_event_measure) if raw_event_measure in known_measure_aliases else None
            event_amount = _number(_row_value(event, "amount"))
            for record in matched_records:
                record_key = record.record_id.casefold()
                record_amount = _number(record.value) or 0.0
                record_measure = _trade_measure_type(record.unit, _as_dict(record.raw_metadata))
                if record_measure != normalized_measure:
                    continue
                if event_amount is not None:
                    if event_amount <= 0:
                        continue
                    if not event_unit or event_unit.casefold() != str(record.unit or "").casefold():
                        warnings.append(f"事件 {_row_value(event, 'external_id', default='?')} 与记录 {record.record_id} 单位不一致")
                        continue
                    if event_measure and event_measure != normalized_measure:
                        warnings.append(f"事件 {_row_value(event, 'external_id', default='?')} 与所选口径不一致")
                        continue
                    amount = event_amount
                else:
                    # A no-quantity document is safe only when it is the sole
                    # direct/bridged event for this aggregate.
                    if direct_event_count.get(record_key, 0) != 1:
                        warnings.append(f"记录 {record.record_id} 的事件缺少数量且无法唯一确定整行分配")
                        continue
                    amount = record_amount
                    event_unit = str(record.unit or "")
                available = max(
                    record_amount
                    - already_mapped.get(record_key, 0.0)
                    - proposed_amount.get(record_key, 0.0),
                    0.0,
                )
                if available <= 1e-9:
                    continue
                if amount > available + 1e-9:
                    warnings.append(f"事件 {_row_value(event, 'external_id', default='?')} 超过记录 {record.record_id} 尚未分配的数量，按剩余量截断")
                    amount = available
                method = "exact_record_warehouse" if link_kind == "explicit" and warehouse_resolution == "direct_warehouse_id" else (
                    "external_warehouse_reference" if link_kind == "explicit" else "document_bridge"
                )
                confidence = {"exact_record_warehouse": 1.0, "external_warehouse_reference": 0.98, "document_bridge": 0.95}[method]
                candidate = _candidate_from_event(record, event, warehouse_id=warehouse_id, method=method, confidence=confidence, amount=amount, measure=normalized_measure)
                proposed_amount[record_key] += amount
                key = _candidate_key(record.record_id, warehouse_id, candidate["unit"], method)
                bucket = aggregated.get(key)
                if bucket is None:
                    aggregated[key] = candidate
                else:
                    bucket["suggested_amount"] += amount
                    bucket["evidence_ids"] = sorted(set(bucket["evidence_ids"]) | set(candidate["evidence_ids"]))
                    explanation = bucket.setdefault("explanation", {})
                    explanation["eventCount"] = int(explanation.get("eventCount", 1)) + 1

        # A deterministic event can cover only part of an aggregate.  Keep
        # that record unresolved until the approved/existing allocation sum
        # reaches its original amount so the worklist still exposes the
        # remainder.
        for record in selected:
            record_key = record.record_id.casefold()
            record_amount = _number(record.value) or 0.0
            if already_mapped.get(record_key, 0.0) + proposed_amount.get(record_key, 0.0) >= record_amount - 1e-9:
                unresolved.discard(record_key)

        candidate_rows = list(aggregated.values())
        if write_candidates:
            try:
                _upsert_candidates(session, candidate_rows)
                current_keys = {
                    _candidate_key(row["source_record_id"], row["warehouse_id"], row["unit"], row["match_method"])
                    for row in candidate_rows
                }
                selected_ids = [record.record_id for record in selected]
                if selected_ids:
                    stale_rows = session.exec(select(TradeWarehouseMatchCandidate).where(
                        TradeWarehouseMatchCandidate.source_record_id.in_(selected_ids)
                    )).all()
                    now = datetime.now(timezone.utc).replace(tzinfo=None)
                    for stale in stale_rows:
                        stale_key = _candidate_key(stale.source_record_id, stale.warehouse_id, stale.unit, stale.match_method)
                        if stale_key in current_keys or stale.review_status == "applied":
                            continue
                        stale.review_status = "superseded"
                        stale.updated_at = now
                        session.add(stale)
                session.flush()
                if not dry_run:
                    for candidate in candidate_rows:
                        persisted = session.exec(select(TradeWarehouseMatchCandidate).where(
                            TradeWarehouseMatchCandidate.source_record_id == candidate["source_record_id"],
                            TradeWarehouseMatchCandidate.warehouse_id == candidate["warehouse_id"],
                            TradeWarehouseMatchCandidate.unit == candidate["unit"],
                            TradeWarehouseMatchCandidate.match_method == candidate["match_method"],
                        )).first()
                        if persisted is not None and persisted.id is not None:
                            candidate["candidate_id"] = int(persisted.id)
                if dry_run:
                    session.rollback()
                else:
                    session.commit()
            except Exception:
                session.rollback()
                raise
        amount_by_unit: dict[str, float] = defaultdict(float)
        for candidate in candidate_rows:
            amount_by_unit[str(candidate["unit"])] += float(candidate["suggested_amount"])
    result = {
        "commodity": commodity,
        "year": int(year),
        "measure": normalized_measure,
        "sourceRecordCount": len(selected),
        "candidateCount": len(candidate_rows),
        "autoReviewCount": sum(1 for row in candidate_rows if float(row["confidence"]) >= 0.95),
        "unresolvedRecordCount": len(unresolved),
        "amountByUnit": {unit: round(amount, 8) for unit, amount in amount_by_unit.items()},
        "unit": next(iter(amount_by_unit), None) if len(amount_by_unit) == 1 else ("mixed" if amount_by_unit else None),
        "reasonCode": (
            "no_trade_records" if not selected else
            "no_logistics_events" if not events else
            "no_deterministic_matches" if not candidate_rows else
            "candidates_pending"
        ),
        "warnings": list(dict.fromkeys(warnings))[:50],
        "candidates": candidate_rows,
        "dryRun": bool(dry_run),
    }
    return result


def review_candidates(
    candidate_ids: Iterable[int],
    *,
    status: str,
    reviewer: str,
    session_factory: Callable[[], Session] = get_session,
) -> dict[str, Any]:
    normalized_status = str(status or "").strip().casefold()
    if normalized_status not in {"approved", "rejected"}:
        raise ValueError("候选审核状态只能是 approved 或 rejected")
    ids = [int(value) for value in candidate_ids]
    if not ids:
        raise ValueError("至少提供一个 candidate_id")
    reviewer_name = str(reviewer or "").strip()
    if not reviewer_name:
        raise ValueError("reviewer 不能为空")
    changed = 0
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_factory() as session:
        rows = list(session.exec(select(TradeWarehouseMatchCandidate).where(TradeWarehouseMatchCandidate.id.in_(ids))).all())
        found = {int(row.id) for row in rows if row.id is not None}
        missing = sorted(set(ids) - found)
        if missing:
            raise ValueError(f"未知匹配候选：{', '.join(map(str, missing))}")
        for row in rows:
            if row.review_status == "applied":
                raise ValueError(f"候选 {row.id} 已应用，不能再次审核")
            row.review_status = normalized_status
            row.reviewed_by = reviewer_name
            row.reviewed_at = now
            row.updated_at = now
            session.add(row)
            changed += 1
        session.commit()
    return {"updated": changed, "status": normalized_status, "reviewer": reviewer_name}


def promote_approved_candidates(
    *,
    candidate_ids: Iterable[int] | None = None,
    session_factory: Callable[[], Session] = get_session,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Promote approved candidates through the existing validated importer."""
    ids = [int(value) for value in candidate_ids or []]
    with session_factory() as session:
        statement = select(TradeWarehouseMatchCandidate).where(TradeWarehouseMatchCandidate.review_status == "approved")
        if ids:
            statement = statement.where(TradeWarehouseMatchCandidate.id.in_(ids))
        candidates = list(session.exec(statement).all())
        if ids:
            found = {int(row.id) for row in candidates if row.id is not None}
            missing = sorted(set(ids) - found)
            if missing:
                raise ValueError(f"候选不是 approved 或不存在：{', '.join(map(str, missing))}")
        if not candidates:
            return {"candidateCount": 0, "allocationCount": 0, "dryRun": dry_run}
        source_ids = sorted({row.source_record_id for row in candidates})
        existing = list(session.exec(select(TradeWarehouseAllocation).where(TradeWarehouseAllocation.source_record_id.in_(source_ids))).all())
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for row in existing:
            key = (str(row.source_record_id).casefold(), str(row.warehouse_id).casefold())
            by_key[key] = {
                "source_record_id": row.source_record_id,
                "warehouse_id": row.warehouse_id,
                "allocated_quantity": float(row.allocated_quantity),
                "unit": row.unit,
                "source": row.source,
                "updated_at": row.updated_at,
                "match_method": row.match_method,
                "confidence": row.confidence,
                "evidence_ids": list(row.evidence_ids or []),
                "review_status": row.review_status or "approved",
                "reviewed_by": row.reviewed_by,
                "reviewed_at": row.reviewed_at,
            }
        for candidate in candidates:
            key = (candidate.source_record_id.casefold(), candidate.warehouse_id.casefold())
            incoming = by_key.get(key)
            if incoming is None:
                incoming = {
                    "source_record_id": candidate.source_record_id,
                    "warehouse_id": candidate.warehouse_id,
                    "allocated_quantity": 0.0,
                    "unit": candidate.unit,
                    "source": "reviewed_match_candidate",
                    "updated_at": candidate.updated_at,
                    "match_method": candidate.match_method,
                    "confidence": candidate.confidence,
                    "evidence_ids": [],
                    "review_status": "approved",
                    "reviewed_by": candidate.reviewed_by,
                    "reviewed_at": candidate.reviewed_at,
                }
                by_key[key] = incoming
            if str(incoming["unit"] or "").casefold() != candidate.unit.casefold():
                raise ValueError(f"候选 {candidate.id} 与已有分配单位不一致")
            incoming["allocated_quantity"] += float(candidate.suggested_amount)
            incoming["evidence_ids"] = sorted(set(incoming.get("evidence_ids") or []) | set(candidate.evidence_ids or []))
            incoming["match_method"] = candidate.match_method
            incoming["confidence"] = max(float(incoming.get("confidence") or 0), float(candidate.confidence))
            incoming["source"] = "reviewed_match_candidate"
            incoming["review_status"] = "approved"
            incoming["reviewed_by"] = candidate.reviewed_by or incoming.get("reviewed_by")
            incoming["reviewed_at"] = candidate.reviewed_at or incoming.get("reviewed_at")
        allocation_rows = list(by_key.values())

    import_stats = import_warehouse_rows([], allocation_rows, session_factory=session_factory, dry_run=dry_run)
    if not dry_run:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with session_factory() as session:
            for candidate in candidates:
                candidate.review_status = "applied"
                candidate.updated_at = now
                session.add(candidate)
            session.commit()
    return {
        "candidateCount": len(candidates),
        "allocationCount": len(allocation_rows),
        "import": import_stats.as_dict(),
        "dryRun": dry_run,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成、审核或应用贸易仓储匹配候选")
    parser.add_argument("--commodity", help="商品编码，如 corn（生成候选时必填）")
    parser.add_argument("--year", type=int, help="贸易年份（生成候选时必填）")
    parser.add_argument("--measure", choices=("quantity", "value"), default="quantity")
    parser.add_argument("--write-candidates", action="store_true", help="把候选写入待审核表")
    parser.add_argument("--dry-run", action="store_true", help="只校验/统计，不写入数据库")
    parser.add_argument("--review-status", choices=("approved", "rejected"), help="审核候选")
    parser.add_argument("--candidate-ids", help="逗号分隔的 candidate_id")
    parser.add_argument("--reviewer", help="审核人")
    parser.add_argument("--promote-approved", action="store_true", help="将 approved 候选经正式导入器写入分配表")
    return parser.parse_args()


def _ids(raw: str | None) -> list[int]:
    if not raw:
        return []
    return [int(item.strip()) for item in raw.split(",") if item.strip()]


def main() -> int:
    args = parse_args()
    try:
        ensure_map_schema(get_engine())
        if args.review_status:
            result = review_candidates(_ids(args.candidate_ids), status=args.review_status, reviewer=args.reviewer or "cli")
        elif args.promote_approved:
            result = promote_approved_candidates(candidate_ids=_ids(args.candidate_ids), dry_run=args.dry_run)
        else:
            if not args.commodity or args.year is None:
                raise ValueError("生成候选时必须提供 --commodity 和 --year")
            result = generate_match_candidates(
                commodity=args.commodity,
                year=args.year,
                measure=args.measure,
                write_candidates=args.write_candidates,
                dry_run=args.dry_run,
            )
    except (ValueError, OSError) as exc:
        raise SystemExit(f"仓储匹配失败：{exc}") from None
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


__all__ = [
    "MatchStats",
    "generate_match_candidates",
    "promote_approved_candidates",
    "review_candidates",
]


if __name__ == "__main__":
    raise SystemExit(main())
