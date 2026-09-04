from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterable

from sqlmodel import Session

from app.sources.comtrade.analytics import calculate_comtrade_stats
from app.sources.comtrade.models import ComtradeObservation
from app.sources.comtrade.schemas import (
    ComtradeCommoditySnapshot,
    ComtradePartnerSnapshot,
    ComtradePartnerValue,
    ComtradePoint,
    ComtradeReportInput,
    ComtradeSeries,
    ComtradeTotal,
)
from app.sources.material_records import (
    GLOBAL_VALUES,
    REPORT_COMMODITIES,
    list_material_records,
    normalize_frequency,
    record_metadata,
    record_value,
    to_date,
    to_float,
)


COMTRADE_METRICS = ("imports", "exports", "trade_flow")
COMMODITY_LABELS = {"corn": "玉米", "soybean": "大豆", "crude_oil": "原油", "natural_gas": "天然气", "iron_ore": "铁矿石"}
_GLOBAL_TEXT = set(GLOBAL_VALUES) | {"0", "m49 0", "world total", "world"}


def _normal_text(value: Any) -> str:
    return str(value or "").strip()


def _measure_for(unit: Any, metadata: dict[str, Any]) -> str:
    explicit = _normal_text(metadata.get("tradeMeasure") or metadata.get("trade_measure") or metadata.get("measure")).lower()
    if any(token in explicit for token in ("value", "amount", "usd", "dollar", "金额", "价值")):
        return "value"
    if any(token in explicit for token in ("quantity", "weight", "ton", "kg", "数量", "重量")):
        return "quantity"
    if metadata.get("quantityField") or _normal_text(metadata.get("sourceUnit")).lower() in {"kg", "kgs", "kilogram", "kilograms", "metric_ton", "metric ton", "ton", "tons"}:
        return "quantity"
    unit_text = _normal_text(unit).lower()
    return "value" if unit_text in {"usd", "$", "dollar", "us dollar", "us dollars"} or unit_text.startswith("usd") else "quantity"


def _flow_for(metric: str, metadata: dict[str, Any]) -> str | None:
    value = _normal_text(metadata.get("flow") or metadata.get("tradeFlow") or metric).lower()
    if value in {"import", "imports", "inbound"}:
        return "imports"
    if value in {"export", "exports", "outbound"}:
        return "exports"
    return None


def _partner_for(flow: str, metadata: dict[str, Any], row: Any) -> str | None:
    values = (
        (metadata.get("partnerName"), metadata.get("partner"), metadata.get("originName"), metadata.get("origin"))
        if flow == "imports"
        else (metadata.get("partnerName"), metadata.get("partner"), metadata.get("destinationName"), metadata.get("destination"))
    )
    for value in values:
        text = _normal_text(value)
        if text:
            return text
    return _normal_text(record_value(row, "region")) or None


def _is_world_total(flow: str, metadata: dict[str, Any], partner: str | None, row: Any) -> bool:
    if bool(metadata.get("isWorldTotal")) or bool(metadata.get("is_world_total")):
        return True
    codes = {_normal_text(metadata.get("partnerCode")).lower(), _normal_text(metadata.get("partner_code")).lower()}
    if codes & {"0", "m49 0"}:
        return True
    tokens = {_normal_text(partner).lower()}
    tokens.update(_normal_text(metadata.get(key)).lower() for key in ("geoScope", "geo_scope", "partnerName", "partner", "originName", "origin", "destinationName", "destination"))
    if tokens & _GLOBAL_TEXT:
        return True
    return partner is None and not any(_normal_text(metadata.get(key)) for key in ("reporterCode", "originCode", "destinationCode"))


def _observation_from_row(row: Any) -> ComtradeObservation | None:
    commodity = _normal_text(record_value(row, "sub_category"))
    metric = _normal_text(record_value(row, "metric_type")).lower()
    metadata = record_metadata(row)
    flow = _flow_for(metric, metadata)
    period = to_date(record_value(row, "period"))
    value = to_float(record_value(row, "value"))
    unit = _normal_text(record_value(row, "unit"))
    if commodity not in REPORT_COMMODITIES or flow is None or period is None or value is None or not unit:
        return None
    frequency = normalize_frequency(metadata.get("frequency") or metadata.get("tradeFrequency") or "unknown")
    partner = _partner_for(flow, metadata, row)
    return ComtradeObservation(
        commodity=commodity, period=period, value=value, unit=unit, flow=flow,
        measure=_measure_for(unit, metadata), frequency=frequency, partner=partner,
        is_world_total=_is_world_total(flow, metadata, partner, row), metric_type=metric,
        record_id=_normal_text(record_value(row, "record_id")) or None,
    )


def list_comtrade_observations(session: Session) -> list[ComtradeObservation]:
    rows = list_material_records(session, source="comtrade", metric_types=COMTRADE_METRICS, commodities=REPORT_COMMODITIES)
    return [observation for row in rows if (observation := _observation_from_row(row)) is not None]


def _group_key(item: ComtradeObservation) -> tuple[str, str, str, str, str]:
    return (item.commodity, item.flow, item.measure, item.unit, item.frequency)


def _dedupe_observations(items: Iterable[ComtradeObservation]) -> list[ComtradeObservation]:
    selected: dict[tuple[tuple[str, str, str, str, str], str, str, bool], ComtradeObservation] = {}
    for item in items:
        key = (_group_key(item), item.period.isoformat(), _normal_text(item.partner).lower(), item.is_world_total)
        selected[key] = item
    return sorted(selected.values(), key=lambda item: (item.period, item.record_id or ""))


def build_comtrade_report_input(observations: Iterable[ComtradeObservation], *, limit_per_group: int = 12) -> ComtradeReportInput | None:
    grouped: dict[tuple[str, str, str, str, str], list[ComtradeObservation]] = defaultdict(list)
    for item in _dedupe_observations(observations):
        grouped[_group_key(item)].append(item)
    series: list[ComtradeSeries] = []
    totals: list[ComtradeTotal] = []
    flow_totals: list[ComtradeTotal] = []
    partner_snapshots: list[ComtradePartnerSnapshot] = []
    structure: list[ComtradeCommoditySnapshot] = []
    for key in sorted(grouped):
        commodity, flow, measure, unit, frequency = key
        by_period: dict[Any, list[ComtradeObservation]] = defaultdict(list)
        for row in grouped[key]:
            by_period[row.period].append(row)
        total_points: list[ComtradePoint] = []
        total_derived = False
        partner_by_period: dict[Any, list[ComtradeObservation]] = defaultdict(list)
        for period in sorted(by_period):
            period_rows = by_period[period]
            world_rows = [row for row in period_rows if row.is_world_total]
            partner_rows = [row for row in period_rows if not row.is_world_total]
            if partner_rows:
                # Keep the partner slice even when an official world-total
                # row is present; the total and the structure are separate
                # facts and must both be available to the mapper.
                partner_by_period[period] = partner_rows
            if world_rows:
                chosen = world_rows[-1]
                total_points.append(ComtradePoint(period=period, value=chosen.value))
            else:
                if not partner_rows:
                    continue
                total_points.append(ComtradePoint(period=period, value=sum(row.value for row in partner_rows)))
                total_derived = True
                partner_by_period[period] = partner_rows
        if not total_points:
            continue
        selected_points = total_points[-limit_per_group:] if limit_per_group > 0 else total_points
        name = COMMODITY_LABELS.get(commodity, commodity)
        series_id = "-".join((commodity, flow, measure, re.sub(r"[^a-z0-9]+", "-", unit.lower()).strip("-"), frequency))
        series_item = ComtradeSeries(series_id=series_id, commodity=commodity, name=name, flow=flow, measure=measure, unit=unit, frequency=frequency, data=selected_points, stats=calculate_comtrade_stats(selected_points), derived_totals=total_derived)
        series.append(series_item)
        latest = selected_points[-1]
        totals.append(ComtradeTotal(commodity=commodity, name=name, period=latest.period, value=latest.value, flow=flow, measure=measure, unit=unit, frequency=frequency, derived=total_derived))
        latest_partners = partner_by_period.get(latest.period, [])
        if latest_partners:
            partner_values: dict[str, float] = defaultdict(float)
            for row in latest_partners:
                partner_values[row.partner or "未标注伙伴"] += row.value
            partner_snapshots.append(ComtradePartnerSnapshot(commodity=commodity, period=latest.period, flow=flow, measure=measure, unit=unit, frequency=frequency, partners=[ComtradePartnerValue(partner=partner, value=round(value, 6)) for partner, value in sorted(partner_values.items(), key=lambda item: (-item[1], item[0]))[:8]]))
        structure.append(ComtradeCommoditySnapshot(commodity=commodity, name=name, period=latest.period, value=latest.value, flow=flow, measure=measure, unit=unit, frequency=frequency))
    if not series:
        return None
    flow_groups: dict[tuple[str, str, str, str, Any], list[ComtradeSeries]] = defaultdict(list)
    for item in series:
        latest = item.data[-1]
        flow_groups[(item.flow, item.measure, item.unit, item.frequency, latest.period)].append(item)
    for (flow, measure, unit, frequency, period), items in sorted(flow_groups.items()):
        flow_totals.append(ComtradeTotal(
            commodity="all",
            name="全部商品",
            period=period,
            value=round(sum(item.data[-1].value for item in items), 6),
            flow=flow,
            measure=measure,
            unit=unit,
            frequency=frequency,
            derived=any(item.derived_totals for item in items),
        ))
    return ComtradeReportInput(
        data_as_of=max(item.stats.latest_period for item in series),
        series=series,
        latest_totals=totals,
        flow_totals=flow_totals,
        partner_snapshots=partner_snapshots,
        commodity_structure=structure,
    )


def get_latest_comtrade_period(session: Session):
    report_input = build_comtrade_report_input(list_comtrade_observations(session), limit_per_group=1)
    return report_input.data_as_of if report_input else None
