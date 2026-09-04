"""Stage a flat China Customs CSV export as auditable evidence.

The public Customs download used by this project is not always a port-detail
export.  A flat result can contain a month, direction, partner, registered
province, trade mode, quantity and value while still having no port or
UN/LOCODE.  Such a file is useful evidence, but it is not enough to create a
real port route.  This module therefore stages one quantity event and one
value event per source row in ``trade_logistics_events``.  When the operator
selects ``--province-route``, it also writes approved, auditable
province-endpoint facts; the endpoint is a representative province point,
never a physical port.

The importer reads the Windows ``Zone.Identifier`` referrer when available.
That lets a downloaded file retain the query period and direction without
guessing from the file's modification time.  The staged rows are idempotent
by file hash and source row number.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlparse

try:
    from server.map_data import CHINA_PROVINCE_ENDPOINTS, _country, _province_code_key, _trade_country_code, ensure_map_schema
    from server.material_store import TradeRouteFact, TradeRouteImportBatch, get_engine, get_session
    from server.warehouse_sources import WarehouseSourceError, stage_source_records
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import CHINA_PROVINCE_ENDPOINTS, _country, _province_code_key, _trade_country_code, ensure_map_schema
    from material_store import TradeRouteFact, TradeRouteImportBatch, get_engine, get_session
    from warehouse_sources import WarehouseSourceError, stage_source_records
from sqlmodel import Session, select


REQUIRED_HEADERS = {
    "商品编码",
    "商品名称",
    "注册地编码",
    "注册地名称",
    "贸易伙伴编码",
    "贸易伙伴名称",
    "贸易方式编码",
    "贸易方式名称",
    "第一数量",
    "第一计量单位",
    "人民币",
}
PORT_HEADERS = {
    "口岸",
    "口岸代码",
    "口岸名称",
    "进出境口岸",
    "进出境口岸代码",
    "进出境口岸名称",
    "port",
    "port_code",
    "port_name",
    "UNLOCODE",
}


def _clean_header(value: Any) -> str:
    return str(value or "").strip().lstrip("\ufeff")


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _zone_identifier(path: Path) -> dict[str, str]:
    """Read the optional Windows download metadata stream."""
    stream_path = Path(f"{path}:Zone.Identifier")
    try:
        payload = stream_path.read_bytes()
    except OSError:
        return {}
    for encoding in ("utf-8-sig", "utf-16", "ascii", "gb18030"):
        try:
            text = payload.decode(encoding).replace("\x00", "")
        except UnicodeDecodeError:
            continue
        values: dict[str, str] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip():
                values[key.strip()] = value.strip()
        if values:
            return values
    return {}


def _read_csv(path: Path) -> tuple[list[dict[str, str]], str, list[str]]:
    """Read an official export with common mainland spreadsheet encodings.

    Some Customs exports contain a trailing comma after the final header.  It
    is harmless and is removed only when the extra column is empty; any other
    unexpected data column still fails closed.
    """
    payload = path.read_bytes()
    candidates: list[tuple[int, str, list[dict[str, str]], list[str]]] = []
    for encoding in ("utf-8-sig", "gb18030", "gbk", "utf-16"):
        try:
            text = payload.decode(encoding)
        except UnicodeDecodeError:
            continue
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=","))
        except csv.Error:
            continue
        if not rows:
            continue
        headers = [_clean_header(value) for value in rows[0]]
        while headers and not headers[-1]:
            headers.pop()
        if not headers or len(headers) != len(set(headers)) or any(not value for value in headers):
            continue
        score = len(REQUIRED_HEADERS.intersection(headers))
        if score < 5:
            continue
        mapped: list[dict[str, str]] = []
        invalid_extra = False
        for row_number, values in enumerate(rows[1:], start=2):
            if len(values) > len(headers):
                extras = values[len(headers):]
                if any(str(value or "").strip() for value in extras):
                    invalid_extra = True
                    break
            values = list(values[:len(headers)])
            values.extend([""] * (len(headers) - len(values)))
            if not any(str(value or "").strip() for value in values):
                continue
            mapped.append({**dict(zip(headers, values)), "__row_number": str(row_number)})
        if invalid_extra:
            continue
        candidates.append((score, encoding, mapped, headers))
    if not candidates:
        raise WarehouseSourceError(
            f"{path} 不是可识别的中国海关 CSV，或缺少核心表头：{', '.join(sorted(REQUIRED_HEADERS))}"
        )
    candidates.sort(key=lambda item: (item[0], item[1] == "utf-8-sig"), reverse=True)
    _score, encoding, rows, headers = candidates[0]
    missing = sorted(REQUIRED_HEADERS - set(headers))
    if missing:
        raise WarehouseSourceError(f"{path} 缺少海关汇总表头：{', '.join(missing)}")
    return rows, encoding, headers


def _number(value: Any, *, field: str, row_number: str) -> float:
    token = str(value or "").strip().replace(",", "").replace("，", "")
    if not token:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 为空")
    try:
        result = float(token)
    except (TypeError, ValueError) as exc:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 不是数字：{value}") from exc
    if not math.isfinite(result) or result <= 0:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 必须是正数：{value}")
    return result


def _non_negative_number(value: Any, *, field: str, row_number: str) -> float:
    """Parse a quantity that may be zero without accepting invalid values."""
    token = str(value or "").strip().replace(",", "").replace("，", "")
    if not token:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 为空")
    try:
        result = float(token)
    except (TypeError, ValueError) as exc:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 不是数字：{value}") from exc
    if not math.isfinite(result) or result < 0:
        raise WarehouseSourceError(f"第 {row_number} 行 {field} 必须是非负数：{value}")
    return result


def _canonical_period(value: str) -> datetime:
    token = str(value or "").strip().replace("/", "-")
    if re.fullmatch(r"\d{6}", token):
        token = f"{token[:4]}-{token[4:]}"
    if re.fullmatch(r"\d{4}-\d{1,2}", token):
        year, month = (int(item) for item in token.split("-"))
        return datetime(year, month, 1)
    try:
        parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise WarehouseSourceError(f"统计期必须是 YYYY-MM：{value}") from exc
    return parsed.replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None)


def _context_from_referrer(
    referrer_url: str | None,
    *,
    period_override: str | None = None,
    flow_override: str | None = None,
) -> tuple[datetime, str]:
    query = parse_qs(urlparse(referrer_url or "").query)
    if period_override:
        period = _canonical_period(period_override)
    else:
        year = (query.get("year") or [""])[0].strip()
        start_month = (query.get("startMonth") or [""])[0].strip()
        end_month = (query.get("endMonth") or [""])[0].strip()
        if not (year and start_month and end_month):
            raise WarehouseSourceError(
                "文件没有可追溯的统计期；请用 --period 指定 YYYY-MM，不能用文件修改时间代替统计期"
            )
        if start_month != end_month:
            raise WarehouseSourceError(
                f"文件覆盖 {year}-{start_month} 至 {year}-{end_month}，不是单月汇总；请拆分文件或明确提供单月文件"
            )
        period = _canonical_period(f"{year}-{start_month}")

    if flow_override:
        token = flow_override.strip().casefold()
        if token in {"import", "imports", "进口", "1", "i"}:
            return period, "imports"
        if token in {"export", "exports", "出口", "2", "e"}:
            return period, "exports"
        raise WarehouseSourceError(f"--flow 只能是 imports 或 exports：{flow_override}")

    ie_type = (query.get("iEType") or [""])[0].strip().casefold()
    if ie_type in {"1", "import", "imports", "进口", "i"}:
        return period, "imports"
    if ie_type in {"2", "export", "exports", "出口", "e"}:
        return period, "exports"
    raise WarehouseSourceError(
        "文件没有可追溯的进出口方向；请用 --flow imports 或 --flow exports 明确指定"
    )


def _commodity(row: Mapping[str, Any], row_number: str) -> str:
    hs_code = re.sub(r"\D", "", str(row.get("商品编码") or ""))
    product = str(row.get("商品名称") or "").strip()
    if hs_code == "07104000" or hs_code.startswith("1005") or "玉米" in product:
        return "corn"
    if hs_code.startswith("1201") or "大豆" in product:
        return "soybean"
    # The Customs export used by the dashboard's iron-ore view may include
    # both 2601 iron ore and 25020000/related pyrite descriptions. Keep the
    # complete official export together under the existing iron_ore category.
    if hs_code.startswith("2601") or "铁矿" in product:
        return "iron_ore"
    if hs_code.startswith("2709") or "原油" in product:
        return "crude_oil"
    raise WarehouseSourceError(f"第 {row_number} 行暂不支持的海关商品：{hs_code or product}")


def _partner(row: Mapping[str, Any], row_number: str) -> tuple[str, str]:
    name = str(row.get("贸易伙伴名称") or "").strip()
    code = str(row.get("贸易伙伴编码") or "").strip()
    location = _country("", name) if name else None
    if location is None and code:
        location = _country(code)
    if location is None or location.get("code") == "156":
        raise WarehouseSourceError(f"第 {row_number} 行无法确认境外贸易伙伴：{name or code}")
    canonical_code = _trade_country_code(location.get("code"), location.get("name"))
    return canonical_code, name or str(location.get("name") or canonical_code)


def _row_payload(
    row: Mapping[str, Any],
    *,
    path: Path,
    file_hash: str,
    encoding: str,
    period: datetime,
    flow: str,
    source_url: str | None,
) -> dict[str, Any]:
    return {
        "sourceFileName": path.name,
        "sourceFileHash": file_hash,
        "sourceEncoding": encoding,
        "queryReferrer": source_url,
        "statisticsPeriod": period.strftime("%Y-%m"),
        "flow": flow,
        "sourceRowNumber": row.get("__row_number"),
        "registeredProvinceCode": row.get("注册地编码"),
        "registeredProvinceName": row.get("注册地名称"),
        "tradeModeCode": row.get("贸易方式编码"),
        "tradeModeName": row.get("贸易方式名称"),
        "rawSourceRow": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
    }


def build_event_rows(
    rows: list[dict[str, str]],
    *,
    path: Path,
    file_hash: str,
    encoding: str,
    period: datetime,
    flow: str,
    source_id: str,
    source_url: str | None,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    events: list[dict[str, Any]] = []
    quantity_total = 0.0
    value_total = 0.0
    for row in rows:
        row_number = str(row.get("__row_number") or "?")
        commodity = _commodity(row, row_number)
        partner_code, partner_name = _partner(row, row_number)
        quantity_kg = _non_negative_number(row.get("第一数量"), field="第一数量", row_number=row_number)
        value_cny = _number(row.get("人民币"), field="人民币", row_number=row_number)
        quantity_mt = quantity_kg / 1000.0
        payload = _row_payload(
            row,
            path=path,
            file_hash=file_hash,
            encoding=encoding,
            period=period,
            flow=flow,
            source_url=source_url,
        )
        identity = f"{file_hash}:row-{row_number}"
        common = {
            "source": source_id,
            "source_record_id": None,
            "document_type": "customs_aggregate_csv_row",
            "flow": flow,
            "commodity": commodity,
            "hs_code": re.sub(r"\D", "", str(row.get("商品编码") or "")) or None,
            "foreign_country_code": partner_code,
            "foreign_country_name": partner_name,
            "event_time": period,
            "domestic_location": str(row.get("注册地名称") or "").strip() or None,
            "source_url": source_url,
            "status": "staged",
            "raw_payload": payload,
        }
        if quantity_mt > 0:
            events.append({
                **common,
                "external_id": f"{identity}:quantity",
                "amount": quantity_mt,
                "unit": "metric_ton",
                "measure_type": "quantity",
                "evidence_hash": hashlib.sha256(f"{identity}:quantity".encode("utf-8")).hexdigest(),
            })
            quantity_total += quantity_mt
        events.append({
            **common,
            "external_id": f"{identity}:value",
            "amount": value_cny,
            "unit": "CNY",
            "measure_type": "value",
            "evidence_hash": hashlib.sha256(f"{identity}:value".encode("utf-8")).hexdigest(),
        })
        value_total += value_cny
    return events, {"quantity:metric_ton": quantity_total, "value:CNY": value_total}


def build_province_route_rows(
    rows: list[dict[str, str]],
    *,
    path: Path,
    file_hash: str,
    encoding: str,
    period: datetime,
    flow: str,
    source_id: str,
    source_url: str | None,
    batch_id: str,
    reviewer: str = "user-confirmed-province",
    reviewed_at: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Build approved province-endpoint facts from aggregate Customs rows."""
    facts: list[dict[str, Any]] = []
    totals = {"quantity:metric_ton": 0.0, "value:CNY": 0.0}
    review_time = reviewed_at or datetime.now(timezone.utc).replace(tzinfo=None)
    for row in rows:
        row_number = str(row.get("__row_number") or "?")
        province_key = _province_code_key(row.get("注册地编码"))
        endpoint = CHINA_PROVINCE_ENDPOINTS.get(province_key)
        if endpoint is None:
            raise WarehouseSourceError(
                f"第 {row_number} 行注册地编码无法映射到中国省份：{row.get('注册地编码') or '空值'}"
            )
        commodity = _commodity(row, row_number)
        partner_code, partner_name = _partner(row, row_number)
        quantity_mt = _non_negative_number(row.get("第一数量"), field="第一数量", row_number=row_number) / 1000.0
        value_cny = _number(row.get("人民币"), field="人民币", row_number=row_number)
        payload = _row_payload(
            row,
            path=path,
            file_hash=file_hash,
            encoding=encoding,
            period=period,
            flow=flow,
            source_url=source_url,
        )
        payload.update({
            "routeEndpointType": "registered_province",
            "routeEndpointBasis": "中国省级行政区代表点；海关注册地省份汇总",
            "routeProvinceCode": endpoint["adcode"],
            "routeProvinceName": endpoint["name"],
            "routeBatchId": batch_id,
            "routeReviewer": reviewer,
        })
        identity = f"{file_hash}:row-{row_number}:province"
        common = {
            "batch_id": batch_id,
            "source": source_id,
            "source_url": source_url,
            "source_row": row_number,
            "period": period,
            "commodity": commodity,
            "hs_code": re.sub(r"\D", "", str(row.get("商品编码") or "")) or None,
            "flow": flow,
            "foreign_country_code": partner_code,
            "foreign_country_name": partner_name,
            "port_external_code": None,
            "port_external_name": None,
            "port_code": None,
            "port_name": None,
            "locode": None,
            "location_type": "registered_province",
            "domestic_region_code": endpoint["adcode"],
            "domestic_region_name": endpoint["name"],
            "domestic_longitude": endpoint["lon"],
            "domestic_latitude": endpoint["lat"],
            "review_status": "approved",
            "reviewed_by": reviewer,
            "reviewed_at": review_time,
            "updated_at": review_time,
            "confidence": 1.0,
        }
        measure_rows = []
        if quantity_mt > 0:
            measure_rows.append(("quantity", quantity_mt, "metric_ton", row.get("第一数量")))
        measure_rows.append(("value", value_cny, "CNY", row.get("人民币")))
        for measure, amount, unit, original_value in measure_rows:
            evidence_id = f"{identity}:{measure}"
            measure_payload = {
                **payload,
                "routeMeasure": measure,
                "routeUnit": unit,
                "sourceAmount": original_value,
                "normalizedAmount": amount,
            }
            facts.append({
                **common,
                "route_fact_id": hashlib.sha256(evidence_id.encode("utf-8")).hexdigest(),
                "amount": amount,
                "unit": unit,
                "measure_type": measure,
                "evidence_id": evidence_id,
                "raw_payload": measure_payload,
            })
            totals[f"{measure}:{unit}"] = totals.get(f"{measure}:{unit}", 0.0) + amount
    return facts, totals


def import_registered_province_routes(
    facts: list[dict[str, Any]],
    *,
    path: Path,
    file_hash: str,
    source_id: str,
    source_url: str | None,
    source_rows: int,
    totals: Mapping[str, float],
    session_factory=get_session,
    reviewer: str = "user-confirmed-province",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Persist an approved province route batch with file-hash idempotence."""
    batch_id = str(facts[0].get("batch_id") if facts else f"customs-province-{file_hash[:48]}")
    if dry_run:
        return {
            "routeBatchId": batch_id,
            "routeFactCount": len(facts),
            "routeFactInserted": 0,
            "routeFactUpdated": 0,
            "routeFactUnchanged": len(facts),
            "routeDuplicate": False,
            "routeTotals": {key: round(value, 6) for key, value in totals.items()},
        }
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_factory() as session:
        existing_batch = session.exec(
            select(TradeRouteImportBatch).where(TradeRouteImportBatch.file_hash == file_hash)
        ).first()
        if existing_batch is not None:
            existing_facts = list(session.exec(
                select(TradeRouteFact).where(TradeRouteFact.batch_id == existing_batch.batch_id)
            ).all())
            return {
                "routeBatchId": existing_batch.batch_id,
                "routeFactCount": len(existing_facts),
                "routeFactInserted": 0,
                "routeFactUpdated": 0,
                "routeFactUnchanged": len(existing_facts),
                "routeDuplicate": True,
                "routeBatchStatus": existing_batch.status,
                "routeTotals": dict(existing_batch.stats or totals),
            }
        batch = TradeRouteImportBatch(
            batch_id=batch_id,
            file_hash=file_hash,
            file_name=path.name,
            source=source_id,
            source_url=source_url,
            status="approved",
            row_count=source_rows,
            fact_count=len(facts),
            rejected_count=0,
            unresolved_port_count=0,
            pending_review_count=0,
            stats={
                **{key: round(value, 6) for key, value in totals.items()},
                "locationType": "registered_province",
                "reviewBasis": "user-confirmed-province",
            },
            reviewer=reviewer,
            reviewed_by=reviewer,
            reviewed_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(batch)
        session.add_all(TradeRouteFact(**fact) for fact in facts)
        session.commit()
    return {
        "routeBatchId": batch_id,
        "routeFactCount": len(facts),
        "routeFactInserted": len(facts),
        "routeFactUpdated": 0,
        "routeFactUnchanged": 0,
        "routeDuplicate": False,
        "routeBatchStatus": "approved",
        "routeTotals": {key: round(value, 6) for key, value in totals.items()},
    }


def stage_customs_csv(
    path: str | Path,
    *,
    session_factory=get_session,
    source_id: str = "customs_cn_csv",
    source_url: str | None = None,
    period: str | None = None,
    flow: str | None = None,
    dry_run: bool = False,
    province_route: bool = False,
    reviewer: str = "user-confirmed-province",
) -> dict[str, Any]:
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise WarehouseSourceError(f"找不到海关 CSV：{resolved}")
    rows, encoding, headers = _read_csv(resolved)
    file_hash = _file_hash(resolved)
    zone = _zone_identifier(resolved)
    effective_source_url = source_url or zone.get("ReferrerUrl") or zone.get("HostUrl") or None
    effective_period, effective_flow = _context_from_referrer(
        effective_source_url,
        period_override=period,
        flow_override=flow,
    )
    events, measures = build_event_rows(
        rows,
        path=resolved,
        file_hash=file_hash,
        encoding=encoding,
        period=effective_period,
        flow=effective_flow,
        source_id=source_id,
        source_url=effective_source_url,
    )
    stats = stage_source_records(
        [],
        events,
        source_id=source_id,
        session_factory=session_factory,
        dry_run=dry_run,
    ).as_dict()
    port_present = bool(set(headers).intersection(PORT_HEADERS))
    route_result: dict[str, Any] = {}
    if province_route:
        batch_id = f"customs-province-{file_hash[:48]}"
        province_facts, route_totals = build_province_route_rows(
            rows,
            path=resolved,
            file_hash=file_hash,
            encoding=encoding,
            period=effective_period,
            flow=effective_flow,
            source_id=source_id,
            source_url=effective_source_url,
            batch_id=batch_id,
            reviewer=reviewer,
        )
        route_result = import_registered_province_routes(
            province_facts,
            path=resolved,
            file_hash=file_hash,
            source_id=source_id,
            source_url=effective_source_url,
            source_rows=len(rows),
            totals=route_totals,
            session_factory=session_factory,
            reviewer=reviewer,
            dry_run=dry_run,
        )
    return {
        **stats,
        **route_result,
        "file": str(resolved),
        "fileHash": file_hash,
        "encoding": encoding,
        "sourceRows": len(rows),
        "statisticsPeriod": effective_period.strftime("%Y-%m"),
        "flow": effective_flow,
        "sourceUrl": effective_source_url,
        "measures": {key: round(value, 6) for key, value in measures.items()},
        "portColumnPresent": port_present,
        "routeReady": bool(province_route),
        "routeBlockedBy": [] if province_route else ["port_code_or_unlocode"],
        "routeNote": (
            "该文件按注册地/贸易伙伴汇总；当前按已确认规则把注册地省份作为省级代表点绘制，"
            "该点不是进出境口岸。"
            if province_route else
            "该文件是按注册地/贸易伙伴汇总的海关结果，没有进出境口岸或 UN/LOCODE；"
            "已暂存为证据，未把注册地省份冒充口岸，也未生成口岸飞线。"
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="暂存中国海关汇总 CSV，保留可追溯证据")
    parser.add_argument("--file", required=True, type=Path, help="中国海关 CSV 文件")
    parser.add_argument("--source-id", default="customs_cn_csv", help="来源标识")
    parser.add_argument("--source-url", help="来源/查询 URL；缺省读取 Windows 下载元数据")
    parser.add_argument("--period", help="统计期 YYYY-MM；缺省读取下载 URL")
    parser.add_argument("--flow", choices=("imports", "exports"), help="进出口方向；缺省读取下载 URL")
    parser.add_argument("--province-route", action="store_true", help="将海关注册地省份作为省级飞线终点")
    parser.add_argument("--reviewer", default="user-confirmed-province", help="省级终点确认人标识")
    parser.add_argument("--dry-run", action="store_true", help="只校验和统计，不写入 MySQL")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        ensure_map_schema(get_engine())
        result = stage_customs_csv(
            args.file,
            source_id=args.source_id,
            source_url=args.source_url,
            period=args.period,
            flow=args.flow,
            dry_run=args.dry_run,
            province_route=args.province_route,
            reviewer=args.reviewer,
        )
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "build_event_rows",
    "build_province_route_rows",
    "import_registered_province_routes",
    "stage_customs_csv",
]
