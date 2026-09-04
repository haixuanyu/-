"""Import manually exported China Customs port detail.

The importer is intentionally conservative.  It never guesses a port from a
country or from distance, and it never turns a cumulative spreadsheet row into
an additional monthly fact.  Every accepted fact is pending review by default;
the map projection only consumes approved rows.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from sqlmodel import Session, select

try:
    from server.map_data import _country, _is_export_flow, _trade_country_code, ensure_map_schema
    from server.material_store import (
        MaterialRecord,
        TradeLocationAlias,
        TradeRouteFact,
        TradeRouteImportBatch,
        UNLocodeLocation,
        get_engine,
        get_session,
    )
    from server.warehouse_import import load_table
except ImportError:  # pragma: no cover - direct script execution
    from map_data import _country, _is_export_flow, _trade_country_code, ensure_map_schema
    from material_store import MaterialRecord, TradeLocationAlias, TradeRouteFact, TradeRouteImportBatch, UNLocodeLocation, get_engine, get_session
    from warehouse_import import load_table


class CustomsPortImportError(ValueError):
    """Raised when an input row would make the route facts unsafe."""


COMMODITY_HS_PREFIXES: dict[str, tuple[str, ...]] = {
    "corn": ("1005",),
    "soybean": ("1201",),
    "crude_oil": ("2709",),
    "natural_gas": ("2711",),
    "iron_ore": ("2601",),
}
COMMODITY_ALIASES = {
    "玉米": "corn", "corn": "corn", "maize": "corn", "1005": "corn",
    "大豆": "soybean", "豆类": "soybean", "soybean": "soybean", "soya": "soybean", "1201": "soybean",
    "原油": "crude_oil", "crude oil": "crude_oil", "crude_oil": "crude_oil", "2709": "crude_oil",
    "天然气": "natural_gas", "natural gas": "natural_gas", "natural_gas": "natural_gas", "2711": "natural_gas",
    "铁矿石": "iron_ore", "iron ore": "iron_ore", "iron_ore": "iron_ore", "2601": "iron_ore",
}
REQUIRED_FIELDS = ("period", "flow", "hs_code", "partner", "port")
QUANTITY_FIELDS = ("quantity", "qty", "net_weight", "netWeight", "netWgt", "数量", "重量", "进口量", "出口量")
VALUE_FIELDS = ("trade_value", "tradeValue", "value", "primaryValue", "cifValue", "fobValue", "金额", "货值", "进口额", "出口额")
QUANTITY_UNIT_FIELDS = ("quantity_unit", "quantityUnit", "weight_unit", "weightUnit", "netWgtUnit", "net_weight_unit", "数量单位", "重量单位")
VALUE_UNIT_FIELDS = ("value_unit", "valueUnit", "currency", "currency_unit", "currencyUnit", "currencyCode", "primaryValueCurrency", "金额单位", "币种")
PORT_CODE_FIELDS = ("port_code", "portCode", "customs_port_code", "customsPortCode", "location_code", "locationCode", "locode", "UNLOCODE", "口岸代码", "中国口岸代码")
PORT_NAME_FIELDS = ("port_name", "portName", "port", "location_name", "locationName", "口岸名称", "中国口岸名称")
PARTNER_CODE_FIELDS = ("partner_code", "partnerCode", "partner_country_code", "partnerCountryCode", "partner", "partner_country", "partnerCountry", "伙伴国", "贸易伙伴")
ROW_ID_FIELDS = ("source_row_id", "sourceRowId", "row_id", "rowId", "凭证行号", "报表行号")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _first(row: Mapping[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        if key in row and row[key] is not None and _text(row[key]):
            return row[key]
    return None


def _row_number(row: Mapping[str, Any], default: int) -> int:
    value = row.get("__row_number") or row.get("__row_number__") or default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _number(value: Any) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        result = float(str(value).replace(",", "").replace("，", ""))
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _parse_period(value: Any, row_no: int) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        token = _text(value).replace("/", "-")
        if re.fullmatch(r"\d{4}-\d{1,2}", token):
            token = f"{token}-01"
        elif re.fullmatch(r"\d{4}\d{2}", token):
            token = f"{token[:4]}-{token[4:]}-01"
        try:
            parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise CustomsPortImportError(f"第 {row_no} 行 period 必须是 YYYY-MM 或 ISO 日期") from exc
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _canonical_flow(value: Any, row_no: int) -> str:
    token = _text(value).casefold()
    if token in {"imports", "import", "进口", "入境", "i"}:
        return "imports"
    if token in {"exports", "export", "出口", "出境", "e"}:
        return "exports"
    raise CustomsPortImportError(f"第 {row_no} 行进出口方向无效：{value}")


def _canonical_hs(value: Any) -> str:
    raw = _text(value)
    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]
    token = re.sub(r"[^0-9]", "", raw)
    return token


def _canonical_commodity(value: Any, hs_code: str, row_no: int) -> str:
    token = _text(value).casefold().replace("-", "_")
    mapped = COMMODITY_ALIASES.get(token) or COMMODITY_ALIASES.get(token.replace(" ", "_"))
    if not mapped and hs_code:
        mapped = next((commodity for commodity, prefixes in COMMODITY_HS_PREFIXES.items() if any(hs_code.startswith(prefix) for prefix in prefixes)), None)
    if not mapped:
        raise CustomsPortImportError(f"第 {row_no} 行未知商品或 HS 编码：{value or hs_code or '空'}")
    if hs_code and not any(hs_code.startswith(prefix) for prefix in COMMODITY_HS_PREFIXES[mapped]):
        raise CustomsPortImportError(f"第 {row_no} 行商品与 HS 编码冲突：{mapped}/{hs_code}")
    return mapped


def _canonical_partner(value: Any, row_no: int) -> tuple[str, str]:
    raw = _text(value)
    if not raw:
        raise CustomsPortImportError(f"第 {row_no} 行缺少伙伴国")
    resolved = _country(raw)
    if resolved is None:
        # Numeric M49 values that are not in the country-centre reference are
        # intentionally rejected; the map cannot render or filter them safely.
        raise CustomsPortImportError(f"第 {row_no} 行未知伙伴国：{raw}")
    if resolved["code"] == "156":
        raise CustomsPortImportError(f"第 {row_no} 行伙伴国不能是中国自身")
    return _trade_country_code(resolved["code"]), str(resolved["name"])


def _canonical_unit(value: Any, *, quantity: bool, row_no: int) -> str:
    token = _text(value)
    if not token:
        raise CustomsPortImportError(f"第 {row_no} 行缺少{'数量' if quantity else '金额'}单位")
    normalized = token.casefold().replace(" ", "_")
    if quantity:
        if normalized in {"kg", "kgs", "kilogram", "kilograms", "公斤", "千克"}:
            return "metric_ton"  # conversion is performed by _quantity_amount
        if normalized in {"t", "mt", "ton", "tons", "tonne", "tonnes", "metric_ton", "metric_tonne", "公吨", "吨"}:
            return "metric_ton"
        raise CustomsPortImportError(f"第 {row_no} 行数量单位必须是 kg 或 metric_ton：{token}")
    if not re.fullmatch(r"[A-Za-z]{3,8}", token):
        raise CustomsPortImportError(f"第 {row_no} 行金额币种无效：{token}")
    return token.upper()


def _quantity_amount(value: Any, unit: Any, row_no: int) -> tuple[float | None, str | None]:
    amount = _number(value)
    if amount is None:
        return None, None
    if amount <= 0:
        raise CustomsPortImportError(f"第 {row_no} 行数量必须为正数")
    raw_unit = _text(unit)
    canonical = _canonical_unit(raw_unit, quantity=True, row_no=row_no)
    if raw_unit.casefold() in {"kg", "kgs", "kilogram", "kilograms", "公斤", "千克"}:
        amount /= 1000.0
    return amount, canonical


def _is_cumulative(row: Mapping[str, Any]) -> bool:
    for key in ("is_cumulative", "cumulative", "累计", "累计值", "period_type", "periodType"):
        if key not in row:
            continue
        token = _text(row[key]).casefold()
        if token in {"1", "true", "yes", "y", "是", "累计", "ytd", "year_to_date"}:
            return True
    return False


def _port_tokens(row: Mapping[str, Any]) -> tuple[str | None, str | None]:
    code = _text(_first(row, PORT_CODE_FIELDS)).upper().replace(" ", "") or None
    name = _text(_first(row, PORT_NAME_FIELDS)) or None
    generic_port = _text(row.get("port"))
    if not code and generic_port and _is_locode(generic_port.upper().replace(" ", "")):
        code = generic_port.upper().replace(" ", "")
        if name and name.casefold() == generic_port.casefold():
            name = None
    return code, name


def _is_locode(value: str | None) -> bool:
    return bool(value and len(value) == 5 and value[:2].isalpha() and value[2:].isalnum())


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _candidate_fact_id(source: str, row: Mapping[str, Any], values: Mapping[str, Any], measure: str, unit: str, amount: float) -> str:
    source_row = _first(row, ROW_ID_FIELDS)
    identity = {
        "source": source,
        "source_row": _text(source_row) or str(row.get("__row_number") or row.get("__row_number__") or ""),
        "period": values["period"].strftime("%Y-%m"),
        "commodity": values["commodity"],
        "hs_code": values["hs_code"],
        "flow": values["flow"],
        "partner": values["partner"],
        "port_code": values.get("port_code"),
        "port_name": values.get("port_name"),
        "measure": measure,
        "unit": unit,
        "amount": round(amount, 9),
    }
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:48]


def _lookup_port(
    session: Session,
    *,
    source: str,
    code: str | None,
    name: str | None,
    aliases: list[TradeLocationAlias],
    locations: dict[str, UNLocodeLocation],
) -> tuple[str | None, str]:
    """Return ``(locode, status)`` where status explains unresolved rows."""
    if code and _is_locode(code):
        locode = code.upper()
        location = locations.get(locode)
        if location is None or str(location.country_code).upper() != "CN":
            return None, "unknown_locode"
        if not location.is_usable or location.longitude is None or location.latitude is None:
            return None, "invalid_location"
        return locode, "resolved"
    alias_matches = [row for row in aliases if str(row.source or source).casefold() == source.casefold() and (code and str(row.external_code or "").casefold() == code.casefold() or name and str(row.external_name or "").strip().casefold() == name.strip().casefold())]
    approved = [row for row in alias_matches if str(row.review_status or "pending").casefold() in {"approved", "确认", "已确认", "已应用"}]
    if len(approved) == 1:
        locode = str(approved[0].locode or "").upper()
        location = locations.get(locode)
        if location and location.is_usable and location.longitude is not None and location.latitude is not None and str(location.country_code).upper() == "CN":
            return locode, "resolved"
        return None, "invalid_location"
    if len(approved) > 1:
        return None, "ambiguous_alias"
    # Exact name matching is allowed only against a single UN/LOCODE name.
    if name:
        candidates = [location for location in locations.values() if str(location.country_code).upper() == "CN" and (str(location.name or "").strip().casefold() == name.strip().casefold() or str(location.name_without_diacritics or "").strip().casefold() == name.strip().casefold())]
        usable = [location for location in candidates if location.is_usable and location.longitude is not None and location.latitude is not None]
        if len(usable) == 1:
            return str(usable[0].locode).upper(), "pending_alias"
        if len(usable) > 1:
            return None, "ambiguous_name"
    return None, "unresolved_port"


def normalize_customs_port_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    source: str = "customs_port",
) -> list[dict[str, Any]]:
    """Normalize spreadsheet rows; database lookups are intentionally separate."""
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    seen_source_rows: set[str] = set()
    for index, raw in enumerate(rows, start=1):
        row = dict(raw)
        row_no = _row_number(row, index)
        if _is_cumulative(row):
            raise CustomsPortImportError(f"第 {row_no} 行是累计值，必须提供月度明细")
        period_value = _first(row, ("period", "month", "月份", "年月", "date"))
        year_value = _first(row, ("year", "年份"))
        if year_value is not None and period_value is not None and re.fullmatch(r"\d{1,2}", _text(period_value)):
            period_value = f"{_text(year_value)}-{_text(period_value)}"
        elif period_value is None and year_value is not None:
            month_value = _first(row, ("month", "月份"))
            if month_value is not None:
                period_value = f"{_text(year_value)}-{_text(month_value)}"
        flow_value = _first(row, ("flow", "direction", "trade_flow", "tradeFlow", "进出口方向", "进出口"))
        hs_value = _first(row, ("hs_code", "hsCode", "HS编码", "HS编码（4位）", "商品编码"))
        partner_value = _first(row, PARTNER_CODE_FIELDS)
        port_code, port_name = _port_tokens(row)
        missing = [label for label, value in (("period", period_value), ("flow", flow_value), ("hs_code", hs_value), ("partner", partner_value), ("port", port_code or port_name)) if value is None or not _text(value)]
        if missing:
            raise CustomsPortImportError(f"第 {row_no} 行缺少必填字段：{', '.join(missing)}")
        period = _parse_period(period_value, row_no)
        flow = _canonical_flow(flow_value, row_no)
        hs_code = _canonical_hs(hs_value)
        if not hs_code:
            raise CustomsPortImportError(f"第 {row_no} 行 HS 编码必须是数字：{hs_value}")
        commodity = _canonical_commodity(_first(row, ("commodity", "product", "商品", "品种")), hs_code, row_no)
        partner_code, partner_name = _canonical_partner(partner_value, row_no)
        quantity_value = _first(row, QUANTITY_FIELDS)
        quantity_unit = _first(row, QUANTITY_UNIT_FIELDS) or (_first(row, ("unit", "单位")) if quantity_value is not None else None)
        value_value = _first(row, VALUE_FIELDS)
        value_unit = _first(row, VALUE_UNIT_FIELDS) or (_first(row, ("unit", "单位")) if value_value is not None and quantity_value is None else None)
        facts: list[tuple[str, float, str]] = []
        if quantity_value is not None and _text(quantity_value):
            quantity_amount, quantity_unit_canonical = _quantity_amount(quantity_value, quantity_unit, row_no)
            if quantity_amount is not None and quantity_unit_canonical:
                facts.append(("quantity", quantity_amount, quantity_unit_canonical))
        if value_value is not None and _text(value_value):
            value_amount = _number(value_value)
            if value_amount is None or value_amount <= 0:
                raise CustomsPortImportError(f"第 {row_no} 行金额必须为正数")
            value_unit_canonical = _canonical_unit(value_unit, quantity=False, row_no=row_no)
            facts.append(("value", value_amount, value_unit_canonical))
        if not facts:
            raise CustomsPortImportError(f"第 {row_no} 行数量和金额至少提供一个")
        base = {
            "period": period,
            "flow": flow,
            "hs_code": hs_code,
            "commodity": commodity,
            "partner": partner_code,
            "partner_name": partner_name,
            "port_code": port_code,
            "port_name": port_name,
            "source": _text(row.get("source")) or source,
            "source_url": _text(row.get("source_url") or row.get("sourceUrl") or row.get("来源链接")) or None,
            "evidence_id": _text(row.get("evidence_id") or row.get("evidenceId") or row.get("凭证ID")) or None,
            "row_number": row_no,
            "source_row": _text(_first(row, ROW_ID_FIELDS)) or str(row_no),
            "raw_payload": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
        }
        explicit_source_row = _text(_first(row, ROW_ID_FIELDS))
        if explicit_source_row:
            source_row_key = f"{base['source']}|{explicit_source_row.casefold()}"
            if source_row_key in seen_source_rows:
                raise CustomsPortImportError(f"第 {row_no} 行与前面重复来源行：{explicit_source_row}")
            seen_source_rows.add(source_row_key)
        for measure, amount, unit in facts:
            dedupe_key = (base["period"], base["flow"], base["hs_code"], base["partner"], base["port_code"], base["port_name"], measure, unit, round(amount, 9), base["source_row"])
            if dedupe_key in seen:
                raise CustomsPortImportError(f"第 {row_no} 行与前面重复来源行")
            seen.add(dedupe_key)
            normalized.append({**base, "measure_type": measure, "amount": amount, "unit": unit})
    return normalized


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def import_customs_port_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    session_factory=get_session,
    source: str = "customs_port",
    file_hash: str | None = None,
    file_name: str | None = None,
    source_url: str | None = None,
    dry_run: bool = False,
    batch_id: str | None = None,
    review_status: str = "pending",
    reviewer: str | None = None,
) -> dict[str, Any]:
    normalized = normalize_customs_port_rows(rows, source=source)
    if not normalized:
        raise CustomsPortImportError("海关口岸文件没有有效数据行")
    input_row_count = len({row.get("row_number") for row in normalized})
    if review_status.casefold() not in {"pending", "approved"}:
        raise CustomsPortImportError("review_status 只能是 pending 或 approved")
    with session_factory() as session:
        # The importer can also be used from a test SQLite engine where the
        # caller has not explicitly initialized additive tables.
        try:
            existing_batches = list(session.exec(select(TradeRouteImportBatch)).all())
        except Exception:
            existing_batches = []
        if file_hash:
            duplicate = next((batch for batch in existing_batches if str(batch.file_hash) == file_hash), None)
            if duplicate:
                return {
                    "batchId": duplicate.batch_id,
                    "fileHash": duplicate.file_hash,
                    "status": duplicate.status,
                    "duplicate": True,
                    "dryRun": bool(dry_run),
                    "rowCount": duplicate.row_count,
                    "factCount": duplicate.fact_count,
                }
        effective_hash = file_hash or hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        effective_batch_id = batch_id or f"customs-{source}-{effective_hash[:24]}"
        locations = {}
        try:
            location_rows = list(session.exec(select(UNLocodeLocation).where(UNLocodeLocation.country_code.in_(["CN", "cn"]))).all())
            locations = {str(row.locode).upper(): row for row in location_rows}
        except Exception as exc:
            raise CustomsPortImportError(f"UN/LOCODE 主数据不可用：{type(exc).__name__}") from exc
        try:
            aliases = list(session.exec(select(TradeLocationAlias)).all())
        except Exception:
            aliases = []
        resolved_facts: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        pending_aliases: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in normalized:
            if not (row.get("source_url") or row.get("evidence_id") or source_url):
                raise CustomsPortImportError(f"第 {row.get('row_number', '?')} 行必须提供 source_url 或 evidence_id 以便追溯")
            locode, resolution = _lookup_port(session, source=row["source"], code=row["port_code"], name=row["port_name"], aliases=aliases, locations=locations)
            if not locode:
                unresolved.append({"row": row["row_number"], "status": resolution, "portCode": row["port_code"], "portName": row["port_name"]})
                continue
            if resolution == "pending_alias":
                key = (row["source"], row["port_code"] or "", row["port_name"] or "")
                pending_aliases[key] = {
                    "source": row["source"], "external_code": row["port_code"], "external_name": row["port_name"],
                    "locode": locode, "country_code": "CN", "review_status": "pending",
                    "source_url": row["source_url"] or source_url, "evidence_id": row["evidence_id"], "raw_payload": {**row["raw_payload"], "batch_id": effective_batch_id},
                }
            fact = dict(row)
            fact["locode"] = locode
            fact["route_fact_id"] = _candidate_fact_id(source, row, {**row, "partner": row["partner"]}, row["measure_type"], row["unit"], row["amount"])
            fact["review_status"] = review_status if resolution == "resolved" else "pending"
            fact["reviewed_by"] = reviewer if fact["review_status"] == "approved" else None
            fact["reviewed_at"] = _now() if fact["review_status"] == "approved" and reviewer else None
            resolved_facts.append(fact)
        if unresolved:
            details = ", ".join(
                f"第 {item['row']} 行 {item.get('portCode') or item.get('portName') or '口岸'}（{item['status']}）"
                for item in unresolved[:10]
            )
            raise CustomsPortImportError(f"存在无法确认的中国口岸，批次未提交：{details}")
        # Reject duplicate fact IDs already present in a different batch.  A
        # same file is handled above as a clean idempotent no-op.
        existing_fact_ids: set[str] = set()
        if resolved_facts:
            try:
                existing_facts = list(session.exec(select(TradeRouteFact)).all())
                existing_fact_ids = {str(fact.route_fact_id) for fact in existing_facts}
            except Exception:
                existing_facts = []
        duplicate_facts = [fact for fact in resolved_facts if fact["route_fact_id"] in existing_fact_ids]
        if duplicate_facts:
            raise CustomsPortImportError(f"存在已导入的来源行：{duplicate_facts[0]['route_fact_id']}")
        batch_status = "approved" if review_status == "approved" and reviewer else "pending"
        batch = TradeRouteImportBatch(
            batch_id=effective_batch_id,
            file_hash=effective_hash,
            file_name=file_name,
            source=source,
            source_url=source_url,
            status=batch_status,
            row_count=input_row_count,
            fact_count=len(resolved_facts),
            rejected_count=len(unresolved),
            unresolved_port_count=len(unresolved),
            pending_review_count=0 if batch_status == "approved" else len(resolved_facts) + len(pending_aliases),
            stats={"unresolved": unresolved, "measures": _amount_summary(resolved_facts), "pendingAliases": len(pending_aliases)},
            reviewer=reviewer,
            created_at=_now(),
            updated_at=_now(),
        )
        session.add(batch)
        for values in pending_aliases.values():
            key = (str(values["source"]).casefold(), str(values.get("external_code") or "").casefold(), str(values.get("external_name") or "").casefold())
            existing_alias = next((alias for alias in aliases if (str(alias.source or "").casefold(), str(alias.external_code or "").casefold(), str(alias.external_name or "").casefold()) == key), None)
            if existing_alias is None:
                session.add(TradeLocationAlias(**values, updated_at=_now()))
        for fact in resolved_facts:
            session.add(TradeRouteFact(
                route_fact_id=fact["route_fact_id"], batch_id=effective_batch_id, source=fact["source"], source_url=fact["source_url"] or source_url,
                source_row=fact["source_row"], period=fact["period"], commodity=fact["commodity"], hs_code=fact["hs_code"], flow=fact["flow"],
                foreign_country_code=fact["partner"], foreign_country_name=fact["partner_name"], port_external_code=fact["port_code"],
                port_external_name=fact["port_name"], port_code=fact["port_code"], port_name=fact["port_name"], locode=fact["locode"], amount=fact["amount"], unit=fact["unit"], measure_type=fact["measure_type"],
                evidence_id=fact["evidence_id"], review_status=fact["review_status"], reviewed_by=fact["reviewed_by"], reviewed_at=fact["reviewed_at"],
                updated_at=_now(), raw_payload=fact["raw_payload"],
            ))
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return {
        "batchId": effective_batch_id,
        "fileHash": effective_hash,
        "status": batch_status,
        "dryRun": bool(dry_run),
        "rowCount": input_row_count,
        "factCount": len(resolved_facts),
        "rejectedCount": len(unresolved),
        "unresolvedPortCount": len(unresolved),
        "pendingAliasCount": len(pending_aliases),
        "pendingReviewCount": 0 if batch_status == "approved" else len(resolved_facts) + len(pending_aliases),
        "measures": _amount_summary(resolved_facts),
        "unresolved": unresolved,
    }


def _amount_summary(facts: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    summary: dict[str, float] = {}
    for fact in facts:
        key = f"{fact.get('measure_type')}:{fact.get('unit')}"
        summary[key] = summary.get(key, 0.0) + float(fact.get("amount") or 0.0)
    return {key: round(value, 9) for key, value in summary.items()}


def approve_route_batch(batch_id: str, *, reviewer: str, session_factory=get_session) -> dict[str, Any]:
    if not _text(batch_id) or not _text(reviewer):
        raise CustomsPortImportError("审核批次必须提供 batch_id 和 reviewer")
    with session_factory() as session:
        batch = session.exec(select(TradeRouteImportBatch).where(TradeRouteImportBatch.batch_id == batch_id)).first()
        if batch is None:
            raise CustomsPortImportError(f"找不到导入批次：{batch_id}")
        facts = list(session.exec(select(TradeRouteFact).where(TradeRouteFact.batch_id == batch_id)).all())
        aliases = list(session.exec(select(TradeLocationAlias)).all())
        now = _now()
        for fact in facts:
            fact.review_status = "approved"
            fact.reviewed_by = reviewer
            fact.reviewed_at = now
            fact.updated_at = now
            session.add(fact)
        for alias in aliases:
            # Alias candidates generated by this batch are explicitly linked
            # through the source evidence/raw payload; leave unrelated aliases untouched.
            payload = alias.raw_payload if isinstance(alias.raw_payload, dict) else {}
            if payload.get("batch_id") == batch_id:
                alias.review_status = "approved"
                alias.reviewed_by = reviewer
                alias.reviewed_at = now
                alias.updated_at = now
                session.add(alias)
        batch.status = "approved"
        batch.reviewed_by = reviewer
        batch.reviewed_at = now
        batch.updated_at = now
        batch.pending_review_count = 0
        session.add(batch)
        session.commit()
    return {"batchId": batch_id, "status": "approved", "factCount": len(facts), "reviewedBy": reviewer}


def import_trade_location_alias_rows(
    rows: Iterable[Mapping[str, Any]],
    *,
    session_factory=get_session,
    source: str = "customs_port",
    dry_run: bool = False,
    review_status: str = "pending",
    reviewer: str | None = None,
) -> dict[str, Any]:
    """Load the small reviewed alias sheet used by Customs port codes."""
    if review_status.casefold() not in {"pending", "approved"}:
        raise CustomsPortImportError("口岸别名 review_status 只能是 pending 或 approved")
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, raw in enumerate(rows, start=1):
        row = dict(raw)
        row_no = _row_number(row, index)
        external_code = _text(_first(row, ("external_code", "externalCode", "customs_code", "customsCode", "口岸代码"))) or None
        external_name = _text(_first(row, ("external_name", "externalName", "port_name", "portName", "口岸名称"))) or None
        locode = _text(_first(row, ("locode", "location_code", "locationCode", "UNLOCODE"))).upper()
        if not external_code and not external_name:
            raise CustomsPortImportError(f"别名第 {row_no} 行必须提供 external_code 或 external_name")
        if not _is_locode(locode) or not locode.startswith("CN"):
            raise CustomsPortImportError(f"别名第 {row_no} 行 locode 必须是中国五位 UN/LOCODE")
        key = (external_code or "", external_name or "", locode)
        if key in seen:
            raise CustomsPortImportError(f"别名第 {row_no} 行重复")
        seen.add(key)
        normalized.append({
            "source": _text(row.get("source")) or source,
            "external_code": external_code,
            "external_name": external_name,
            "locode": locode,
            "country_code": "CN",
            "review_status": review_status,
            "source_url": _text(row.get("source_url") or row.get("sourceUrl")) or None,
            "evidence_id": _text(row.get("evidence_id") or row.get("evidenceId")) or None,
            "reviewed_by": reviewer if review_status == "approved" else None,
            "reviewed_at": _now() if review_status == "approved" and reviewer else None,
            "raw_payload": {str(k): v for k, v in row.items() if not str(k).startswith("__")},
        })
    with session_factory() as session:
        locodes = {row["locode"] for row in normalized}
        try:
            locations = {str(row.locode).upper(): row for row in session.exec(select(UNLocodeLocation).where(UNLocodeLocation.locode.in_(sorted(locodes)))).all()}
        except Exception as exc:
            raise CustomsPortImportError(f"UN/LOCODE 主数据不可用：{type(exc).__name__}") from exc
        for locode in locodes:
            location = locations.get(locode)
            if location is None or str(location.country_code).upper() != "CN" or not location.is_usable or location.longitude is None or location.latitude is None:
                raise CustomsPortImportError(f"别名引用的 UN/LOCODE 无有效中国坐标：{locode}")
        existing = list(session.exec(select(TradeLocationAlias)).all())
        existing_by_key = {(str(row.source or "").casefold(), str(row.external_code or "").casefold(), str(row.external_name or "").casefold()): row for row in existing}
        inserted = updated = unchanged = 0
        for values in normalized:
            key = (values["source"].casefold(), (values["external_code"] or "").casefold(), (values["external_name"] or "").casefold())
            current = existing_by_key.get(key)
            if current is None:
                session.add(TradeLocationAlias(**values, updated_at=_now()))
                inserted += 1
            elif all(getattr(current, field, None) == values.get(field) for field in ("locode", "country_code", "review_status", "source_url", "evidence_id", "reviewed_by")):
                unchanged += 1
            else:
                for field, value in values.items():
                    setattr(current, field, value)
                current.updated_at = _now()
                session.add(current)
                updated += 1
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return {"total": len(normalized), "inserted": inserted, "updated": updated, "unchanged": unchanged, "dryRun": bool(dry_run)}


def import_customs_port_file(
    path: str | Path,
    *,
    session_factory=get_session,
    source: str = "customs_port",
    source_url: str | None = None,
    sheet_name: str | None = None,
    dry_run: bool = False,
    batch_id: str | None = None,
    review_status: str = "pending",
    reviewer: str | None = None,
) -> dict[str, Any]:
    resolved = Path(path).expanduser().resolve()
    rows = load_table(resolved, sheet_name=sheet_name)
    return import_customs_port_rows(
        rows,
        session_factory=session_factory,
        source=source,
        source_url=source_url,
        file_hash=_file_hash(resolved),
        file_name=resolved.name,
        dry_run=dry_run,
        batch_id=batch_id,
        review_status=review_status,
        reviewer=reviewer,
    )


def _cli() -> int:
    parser = argparse.ArgumentParser(description="导入海关口岸明细并生成待审核贸易线路事实")
    parser.add_argument("--file", help="CSV/XLSX 文件")
    parser.add_argument("--alias-file", help="口岸代码/名称到 UN/LOCODE 别名 CSV/XLSX")
    parser.add_argument("--source", default="customs_port")
    parser.add_argument("--source-url")
    parser.add_argument("--sheet")
    parser.add_argument("--batch-id")
    parser.add_argument("--review-status", default="pending", choices=("pending", "approved"))
    parser.add_argument("--reviewer")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--approve-batch")
    args = parser.parse_args()
    try:
        ensure_map_schema(get_engine())
        if args.approve_batch:
            result = approve_route_batch(args.approve_batch, reviewer=args.reviewer or "manual-review")
        elif args.alias_file:
            result = import_trade_location_alias_rows(load_table(Path(args.alias_file).expanduser().resolve(), sheet_name=args.sheet), source=args.source, review_status=args.review_status, reviewer=args.reviewer, dry_run=args.dry_run)
        elif args.file:
            result = import_customs_port_file(args.file, source=args.source, source_url=args.source_url, sheet_name=args.sheet, batch_id=args.batch_id, review_status=args.review_status, reviewer=args.reviewer, dry_run=args.dry_run)
        else:
            parser.error("必须提供 --file、--alias-file 或 --approve-batch")
            return 2
    except (CustomsPortImportError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
