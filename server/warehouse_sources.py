"""Stage warehouse and logistics evidence from pluggable source systems.

The source tables in this module are intentionally *not* map inputs.  They
hold raw, deduplicated evidence from WMS/ERP/customs/TMS exports or a
read-only MySQL connection.  A separate matcher creates reviewable candidates;
only the existing warehouse importer can promote an approved candidate to a
production allocation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from sqlalchemy import create_engine, text
from sqlmodel import Session, select

try:
    from server.map_data import _is_export_flow, _trade_measure_type
    from server.material_store import (
        MaterialRecord,
        TradeLogisticsEvent,
        WarehouseLocation,
        WarehouseSourceRecord,
    )
    from server.warehouse_import import import_warehouse_rows, load_table
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _is_export_flow, _trade_measure_type
    from material_store import MaterialRecord, TradeLogisticsEvent, WarehouseLocation, WarehouseSourceRecord
    from warehouse_import import import_warehouse_rows, load_table


class WarehouseSourceError(ValueError):
    """Raised when an external source row cannot be staged safely."""


@dataclass(frozen=True)
class SourceSyncStats:
    source: str
    warehouse_total: int
    warehouse_inserted: int
    warehouse_updated: int
    warehouse_unchanged: int
    event_total: int
    event_inserted: int
    event_updated: int
    event_unchanged: int
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceQueryConfig:
    """Provider-neutral read-only query definition for one external source."""

    source_id: str
    source_url: str
    warehouse_query: str | None = None
    event_query: str | None = None

    def validate(self) -> None:
        if not _normal_text(self.source_id):
            raise WarehouseSourceError("source_id 不能为空")
        if not _normal_text(self.source_url):
            raise WarehouseSourceError("source_url 不能为空")
        if not self.warehouse_query and not self.event_query:
            raise WarehouseSourceError("至少提供 warehouse_query 或 event_query")


def _normal_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _column_key(value: Any) -> str:
    text_value = _normal_text(value).lower().replace("（", "(").replace("）", ")")
    return re.sub(r"[\s_\-:/\\.,;，。:：()\[\]{}]+", "", text_value)


def _value(row: Mapping[str, Any], *aliases: str) -> Any:
    keyed = {_column_key(key): value for key, value in row.items()}
    for alias in aliases:
        candidate = keyed.get(_column_key(alias))
        if candidate is not None and str(candidate).strip() != "":
            return candidate
    return None


def _row_number(row: Mapping[str, Any]) -> Any:
    return row.get("__row_number", "?")


def _row_value(row: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if isinstance(row, Mapping):
            value = row.get(key)
        else:
            value = getattr(row, key, None)
        if value is not None:
            return value
    return default


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items() if key is not None}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, bool, float)):
        return value
    # Decimal, UUID and driver-specific scalar types are common in MySQL
    # result mappings but are not JSON serializable by SQLAlchemy's JSON type.
    return str(value)


def _payload_hash(row: Mapping[str, Any]) -> str:
    payload = _jsonable({str(key): value for key, value in row.items() if not str(key).startswith("__")})
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _text_or_none(value: Any) -> str | None:
    result = _normal_text(value)
    return result or None


def _country_code(value: Any) -> str | None:
    result = _text_or_none(value)
    if result is None:
        return None
    if result.endswith(".0") and result[:-2].isdigit():
        result = result[:-2]
    return result.zfill(3) if result.isdigit() else result


def _parse_bool(value: Any, *, label: str, row: Mapping[str, Any]) -> bool | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, bool):
        return value
    lowered = str(value).strip().casefold()
    if lowered in {"1", "true", "yes", "y", "是", "启用", "active", "enabled", "enable"}:
        return True
    if lowered in {"0", "false", "no", "n", "否", "停用", "禁用", "inactive", "disabled"}:
        return False
    raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行 active 无法识别：{value}")


def _parse_datetime(value: Any, *, label: str, row: Mapping[str, Any]) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行日期时间无效：{value}") from exc
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _number(value: Any, *, label: str, row: Mapping[str, Any], positive: bool = False) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行必须是数字：{value}") from exc
    if not math.isfinite(number):
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行必须是有限数字")
    if positive and number <= 0:
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行必须大于 0")
    return number


def _coordinate_system(value: Any) -> str:
    raw = _normal_text(value)
    key = re.sub(r"[\s_\-]+", "", raw).casefold()
    if not raw or key in {"epsg4326", "wgs84", "wgs1984", "4326", "lonlat"}:
        return "EPSG:4326"
    if key in {"gcj02", "gcj2002", "火星坐标", "火星坐标系"}:
        return "GCJ-02"
    if key in {"bd09", "bd09ll", "百度坐标"}:
        return "BD-09"
    return raw


def _out_of_china(lon: float, lat: float) -> bool:
    return not (73.66 < lon < 135.05 and 3.86 < lat < 53.55)


def _transform_lat(x: float, y: float) -> float:
    result = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    result += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    result += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    result += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return result


def _transform_lon(x: float, y: float) -> float:
    result = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    result += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    result += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    result += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return result


def _gcj02_to_wgs84(lon: float, lat: float) -> tuple[float, float]:
    if _out_of_china(lon, lat):
        return lon, lat
    earth_radius = 6378245.0
    eccentricity = 0.00669342162296594323
    delta_lat = _transform_lat(lon - 105.0, lat - 35.0)
    delta_lon = _transform_lon(lon - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = 1 - eccentricity * math.sin(rad_lat) ** 2
    sqrt_magic = math.sqrt(magic)
    delta_lat = delta_lat * 180.0 / ((earth_radius * (1 - eccentricity)) / (magic * sqrt_magic) * math.pi)
    delta_lon = delta_lon * 180.0 / (earth_radius / sqrt_magic * math.cos(rad_lat) * math.pi)
    return lon * 2 - (lon + delta_lon), lat * 2 - (lat + delta_lat)


def _bd09_to_gcj02(lon: float, lat: float) -> tuple[float, float]:
    x = lon - 0.0065
    y = lat - 0.006
    z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * math.pi)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * math.pi)
    return z * math.cos(theta), z * math.sin(theta)


def _coordinates(row: Mapping[str, Any], *, label: str) -> tuple[float | None, float | None, float | None, float | None, str]:
    longitude_raw = _value(row, "longitude", "lon", "lng", "经度", "x")
    latitude_raw = _value(row, "latitude", "lat", "纬度", "y")
    if longitude_raw is None and latitude_raw is None:
        return None, None, None, None, _coordinate_system(_value(row, "coordinate_system", "coordinateSystem", "coord_system", "coordSystem", "srid", "坐标系"))
    if longitude_raw is None or latitude_raw is None:
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行经纬度必须同时提供")
    try:
        longitude = float(longitude_raw)
        latitude = float(latitude_raw)
    except (TypeError, ValueError) as exc:
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行经纬度必须是数字") from exc
    if not math.isfinite(longitude) or not math.isfinite(latitude) or not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise WarehouseSourceError(f"{label}第 {_row_number(row)} 行经纬度超出范围")
    system = _coordinate_system(_value(row, "coordinate_system", "coordinateSystem", "coord_system", "coordSystem", "srid", "坐标系"))
    if system == "GCJ-02":
        normalized_lon, normalized_lat = _gcj02_to_wgs84(longitude, latitude)
    elif system == "BD-09":
        normalized_lon, normalized_lat = _gcj02_to_wgs84(*_bd09_to_gcj02(longitude, latitude))
    elif system == "EPSG:4326":
        normalized_lon, normalized_lat = longitude, latitude
    else:
        # Preserve an unfamiliar coordinate system but do not pretend it is
        # WGS84.  The candidate matcher ignores rows without normalized coords.
        normalized_lon = normalized_lat = None
    return longitude, latitude, normalized_lon, normalized_lat, system


def _canonical_flow(value: Any) -> str | None:
    if value is None:
        return None
    text_value = _normal_text(value).casefold()
    if not text_value:
        return None
    if _is_export_flow(text_value):
        return "exports"
    if text_value in {"import", "imports", "inbound", "i", "m", "进口", "入库", "进口量", "进口额"} or "import" in text_value or "进口" in text_value:
        return "imports"
    return None


def _status(value: Any, default: str) -> str:
    candidate = (_normal_text(value) or default).casefold()
    aliases = {
        "待审核": "candidate", "候选": "candidate", "staged": "staged", "暂存": "staged",
        "启用": "active", "停用": "inactive", "已确认": "confirmed", "确认": "confirmed",
        "已拒绝": "rejected", "拒绝": "rejected", "已应用": "applied",
    }
    return aliases.get(candidate, candidate)


def normalize_source_warehouses(rows: Iterable[Mapping[str, Any]], *, source_id: str) -> list[dict[str, Any]]:
    source = _normal_text(source_id)
    if not source:
        raise WarehouseSourceError("source_id 不能为空")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise WarehouseSourceError("仓库来源行必须是对象")
        external = _value(row, "external_id", "externalId", "source_external_id", "sourceId", "warehouse_ref", "warehouseRef", "warehouse_code", "warehouseCode", "warehouse_id", "warehouseId", "id", "code")
        external_id = _text_or_none(external)
        if not external_id:
            raise WarehouseSourceError(f"仓库来源第 {_row_number(row)} 行缺少 external_id/warehouse_id")
        identity = external_id.casefold()
        if identity in seen:
            raise WarehouseSourceError(f"仓库来源第 {_row_number(row)} 行 external_id 重复：{external_id}")
        seen.add(identity)
        longitude, latitude, normalized_lon, normalized_lat, coordinate_system = _coordinates(row, label="仓库来源")
        warehouse_id = _text_or_none(_value(row, "warehouse_id", "warehouseId", "canonical_warehouse_id", "canonicalWarehouseId"))
        payload = _jsonable({str(key): value for key, value in row.items() if not str(key).startswith("__")})
        normalized.append({
            "source": source,
            "external_id": external_id,
            "warehouse_id": warehouse_id,
            "name": _text_or_none(_value(row, "name", "warehouse_name", "warehouseName", "facility_name", "facilityName", "名称")),
            "address": _text_or_none(_value(row, "address", "full_address", "fullAddress", "地址")),
            "longitude": longitude,
            "latitude": latitude,
            "normalized_longitude": normalized_lon,
            "normalized_latitude": normalized_lat,
            "coordinate_system": coordinate_system,
            "country_code": _country_code(_value(row, "country_code", "countryCode", "country", "国家代码")),
            "province_code": _text_or_none(_value(row, "province_code", "provinceCode", "admin1_code", "admin1Code")),
            "province": _text_or_none(_value(row, "province", "province_name", "provinceName", "state", "省")),
            "city": _text_or_none(_value(row, "city", "city_name", "cityName", "市")),
            "category": _text_or_none(_value(row, "category", "warehouse_category", "warehouseCategory", "type", "类别")),
            "active": _parse_bool(_value(row, "active", "is_active", "isActive", "enabled", "isEnabled", "启用状态"), label="仓库来源", row=row),
            "source_url": _text_or_none(_value(row, "source_url", "sourceUrl", "url", "来源链接")),
            "fetched_at": _parse_datetime(_value(row, "fetched_at", "fetchedAt", "retrieved_at", "更新时间"), label="仓库来源", row=row),
            "updated_at": _parse_datetime(_value(row, "updated_at", "updatedAt", "审核更新时间"), label="仓库来源", row=row),
            "content_hash": _text_or_none(_value(row, "content_hash", "contentHash", "hash")) or _payload_hash(row),
            "status": _status(_value(row, "status", "review_status", "reviewStatus"), "candidate"),
            "reviewed_by": _text_or_none(_value(row, "reviewed_by", "reviewedBy", "审核人")),
            "reviewed_at": _parse_datetime(_value(row, "reviewed_at", "reviewedAt", "审核时间"), label="仓库来源", row=row),
            "raw_payload": payload,
        })
    return normalized


def _event_amount_and_measure(row: Mapping[str, Any]) -> tuple[float | None, str | None, str | None]:
    amount_value = _value(row, "amount", "trade_amount", "tradeValue", "trade_value", "quantity", "allocated_quantity", "value", "数值", "数量", "金额")
    if amount_value is None:
        return None, None, None
    amount = _number(amount_value, label="物流事件", row=row, positive=True)
    unit = _text_or_none(_value(row, "unit", "units", "quantity_unit", "value_unit", "allocation_unit", "单位"))
    if not unit:
        raise WarehouseSourceError(f"物流事件第 {_row_number(row)} 行有数值但缺少 unit")
    explicit_measure = _value(row, "measure_type", "measureType", "measure", "trade_measure", "tradeMeasure", "value_type", "valueType", "口径")
    if explicit_measure is None:
        keyed = {_column_key(key) for key in row}
        has_value = any("value" in key or "金额" in key for key in keyed)
        has_quantity = any("quantity" in key or "数量" in key for key in keyed)
        if has_value and not has_quantity:
            explicit_measure = "value"
        elif has_quantity and not has_value:
            explicit_measure = "quantity"
    inferred_measure = _trade_measure_type(unit, {})
    metadata = {"measure": explicit_measure} if explicit_measure is not None else {}
    measure = _trade_measure_type(unit, metadata) if explicit_measure is not None else inferred_measure
    if explicit_measure is not None and inferred_measure is not None and measure != inferred_measure:
        raise WarehouseSourceError(f"物流事件第 {_row_number(row)} 行 measure_type 与 unit 冲突：{explicit_measure}/{unit}")
    if measure is None:
        raise WarehouseSourceError(f"物流事件第 {_row_number(row)} 行 unit 无法识别为数量或金额：{unit}")
    return amount, unit, measure


def normalize_logistics_events(rows: Iterable[Mapping[str, Any]], *, source_id: str) -> list[dict[str, Any]]:
    source = _normal_text(source_id)
    if not source:
        raise WarehouseSourceError("source_id 不能为空")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            raise WarehouseSourceError("物流事件行必须是对象")
        document_id = _text_or_none(_value(row, "document_id", "documentId", "declaration_no", "declarationNo", "bill_no", "billNo", "order_no", "orderNo", "提单号", "报关单号", "订单号"))
        external_id = _text_or_none(_value(row, "external_id", "externalId", "event_id", "eventId", "物流事件ID", "id")) or document_id or f"row-{_payload_hash(row)[:32]}"
        if external_id.casefold() in seen:
            raise WarehouseSourceError(f"物流事件第 {_row_number(row)} 行 external_id 重复：{external_id}")
        seen.add(external_id.casefold())
        amount, unit, measure_type = _event_amount_and_measure(row)
        source_record_id = _text_or_none(_value(row, "source_record_id", "sourceRecordId", "record_id", "recordId", "trade_record_id", "tradeRecordId"))
        flow_raw = _value(row, "flow", "trade_flow", "direction", "tradeDirection", "进出口", "贸易方向")
        flow = _canonical_flow(flow_raw)
        if flow_raw not in (None, "") and flow is None:
            raise WarehouseSourceError(f"物流事件第 {_row_number(row)} 行 flow 无法识别：{flow_raw}")
        event_time = _parse_datetime(_value(row, "event_time", "eventTime", "event_date", "eventDate", "period", "date", "月份", "日期"), label="物流事件", row=row)
        warehouse_id = _text_or_none(_value(row, "warehouse_id", "warehouseId", "canonical_warehouse_id", "canonicalWarehouseId"))
        external_warehouse_ref = _text_or_none(_value(row, "external_warehouse_ref", "externalWarehouseRef", "warehouse_ref", "warehouseRef", "facility_id", "facilityId", "仓库编码"))
        payload = _jsonable({str(key): value for key, value in row.items() if not str(key).startswith("__")})
        normalized.append({
            "source": source,
            "external_id": external_id,
            "source_record_id": source_record_id,
            "document_type": _text_or_none(_value(row, "document_type", "documentType", "凭证类型")),
            "document_id": document_id,
            "flow": flow,
            "commodity": _text_or_none(_value(row, "commodity", "sub_category", "subCategory", "product", "商品")),
            "hs_code": _text_or_none(_value(row, "hs_code", "hsCode", "hs", "商品编码")),
            "foreign_country_code": _country_code(_value(row, "foreign_country_code", "foreignCountryCode", "partner_code", "partnerCode", "country_code", "countryCode", "伙伴代码")),
            "foreign_country_name": _text_or_none(_value(row, "foreign_country_name", "foreignCountryName", "partner", "partnerName", "country", "国家")),
            "warehouse_id": warehouse_id,
            "external_warehouse_ref": external_warehouse_ref,
            "amount": amount,
            "unit": unit,
            "measure_type": measure_type,
            "event_time": event_time,
            "domestic_location": _text_or_none(_value(row, "domestic_location", "domesticDestination", "domestic_destination", "domesticOrigin", "domestic_origin", "国内目的地", "国内来源地")),
            "customs_district": _text_or_none(_value(row, "customs_district", "customsDistrict", "customs_area", "海关关区")),
            "port_code": _text_or_none(_value(row, "port_code", "portCode", "unlocode", "UNLOCODE", "port", "港口")),
            "transport_mode": _text_or_none(_value(row, "transport_mode", "transportMode", "mode", "运输方式")),
            "source_url": _text_or_none(_value(row, "source_url", "sourceUrl", "url", "来源链接")),
            "evidence_hash": _text_or_none(_value(row, "evidence_hash", "evidenceHash", "hash")) or _payload_hash(row),
            "fetched_at": _parse_datetime(_value(row, "fetched_at", "fetchedAt", "retrieved_at", "更新时间"), label="物流事件", row=row),
            "status": _status(_value(row, "status", "review_status", "reviewStatus"), "staged"),
            "raw_payload": payload,
        })
    return normalized


def material_logistics_evidence_rows(
    records: Iterable[MaterialRecord],
    *,
    source_id: str = "customs_detail",
) -> list[dict[str, Any]]:
    """Turn retained customs detail envelopes into stageable event rows.

    The parser stores one or more ``logisticsEvidence`` objects on each
    aggregate material record.  This helper exposes them to the same staging
    path as WMS/TMS exports.  An aggregate customs row still produces an
    amount-less event; only an evidence object carrying a declaration-level
    amount (and a declaration/bill/order identity) is promoted to a quantified
    event.  This distinction prevents a monthly/partner total from being
    copied to every port or warehouse evidence object.
    """
    result: list[dict[str, Any]] = []
    document_occurrences: dict[str, int] = {}
    entries: list[tuple[MaterialRecord, Mapping[str, Any], str, str | None]] = []
    for record in records:
        raw_metadata = _row_value(record, "raw_metadata", "rawMetadata", default={})
        metadata = raw_metadata if isinstance(raw_metadata, dict) else {}
        evidence = metadata.get("logisticsEvidence")
        if not isinstance(evidence, list):
            continue
        for index, item in enumerate(evidence, start=1):
            if not isinstance(item, Mapping):
                continue
            record_id = str(_row_value(record, "record_id", "recordId", default="") or "").strip()
            if not record_id:
                continue
            document_id = _text_or_none(item.get("declarationNo") or item.get("billNo") or item.get("orderNo"))
            if document_id:
                document_occurrences[document_id.casefold()] = document_occurrences.get(document_id.casefold(), 0) + 1
            entries.append((record, item, record_id, document_id))

    for index, (record, item, record_id, document_id) in enumerate(entries, start=1):
        # A document number can legitimately occur on multiple HS lines or
        # aggregate records.  Preserve the old compact ID for a unique
        # document, but make repeated values deterministic and idempotent.
        if document_id and document_occurrences.get(document_id.casefold(), 0) == 1:
            external_id = document_id
        elif document_id:
            external_id = f"{record_id}:{document_id}:{index}"
        else:
            external_id = f"{record_id}:logistics:{index}"

        declared_quantity = item.get("declaredQuantity")
        declared_value = item.get("declaredValue")
        declared_amount = declared_quantity if declared_quantity not in (None, "") else declared_value
        amount: float | None = None
        if document_id and declared_amount not in (None, ""):
            try:
                amount = float(str(declared_amount).replace(",", "").strip())
            except (TypeError, ValueError) as exc:
                raise WarehouseSourceError(
                    f"贸易记录 {record_id} 的逐票物流数量不是数字：{declared_amount}"
                ) from exc
            if not math.isfinite(amount) or amount <= 0:
                raise WarehouseSourceError(
                    f"贸易记录 {record_id} 的逐票物流数量必须大于 0：{declared_amount}"
                )

        record_unit = _row_value(record, "unit", default=None)
        declared_unit = _text_or_none(item.get("declaredUnit"))
        # The customs parser stores declared quantities in the same normalized
        # unit as the material record.  For a hand-authored evidence envelope
        # such as ``吨``/``kg``, retain the record's canonical unit so the later
        # importer can enforce exact unit equality instead of silently mixing
        # units.
        unit = record_unit if amount is not None and record_unit else declared_unit or record_unit
        declared_measure = _text_or_none(item.get("declaredMeasureType") or item.get("measureType"))
        if declared_measure:
            measure_type = declared_measure
        elif declared_value not in (None, "") and declared_quantity in (None, ""):
            measure_type = "value"
        else:
            measure_type = _trade_measure_type(str(unit or ""), {}) if unit else None

        result.append({
            "external_id": external_id,
            "source_record_id": record_id,
            "document_type": "customs_declaration",
            "document_id": document_id,
            "flow": metadata.get("flow"),
            "commodity": _row_value(record, "sub_category", "subCategory", default=None),
            "hs_code": next(iter(metadata.get("hsCodes") or []), None),
            "foreign_country_code": metadata.get("partnerCode"),
            "foreign_country_name": metadata.get("partner"),
            "warehouse_id": item.get("warehouseId"),
            "external_warehouse_ref": item.get("warehouseId"),
            "amount": amount,
            "unit": unit,
            "measure_type": measure_type,
            "event_time": _row_value(record, "period", default=None),
            "customs_district": item.get("customsDistrict"),
            "domestic_location": (
                item.get("domesticDestination")
                or item.get("domesticOrigin")
                or item.get("registeredLocation")
            ),
            "port_code": item.get("portCode"),
            "transport_mode": item.get("transportMode"),
            "source_url": _row_value(record, "source_url", "sourceUrl", default=None),
            "fetched_at": _row_value(record, "fetched_at", "fetchedAt", default=None),
            "evidence_hash": item.get("evidenceId") or metadata.get("evidenceId"),
            "evidence_payload": _jsonable(item),
        })
    return result


_WAREHOUSE_UPDATE_FIELDS = tuple(field for field in WarehouseSourceRecord.__table__.columns.keys() if field != "id")
_EVENT_UPDATE_FIELDS = tuple(field for field in TradeLogisticsEvent.__table__.columns.keys() if field != "id")


def _upsert_rows(session: Session, model: Any, rows: Sequence[dict[str, Any]], fields: Sequence[str]) -> tuple[int, int, int]:
    inserted = updated = unchanged = 0
    for incoming in rows:
        existing = session.exec(select(model).where(
            model.source == incoming["source"],
            model.external_id == incoming["external_id"],
        )).first()
        if existing is None:
            inserted += 1
            session.add(model(**{field: incoming.get(field) for field in fields}))
            continue
        existing_status = str(getattr(existing, "status", "") or "").casefold()
        effective = dict(incoming)
        if model is WarehouseSourceRecord and existing_status in {"confirmed", "applied"}:
            if str(effective.get("status") or "").casefold() == "candidate":
                effective["status"] = getattr(existing, "status")
            if effective.get("warehouse_id") in (None, ""):
                effective["warehouse_id"] = getattr(existing, "warehouse_id")
            for field in ("reviewed_by", "reviewed_at"):
                if effective.get(field) is None:
                    effective[field] = getattr(existing, field)
        changed = any(getattr(existing, field, None) != effective.get(field) for field in fields)
        if not changed:
            unchanged += 1
            continue
        updated += 1
        for field in fields:
            setattr(existing, field, effective.get(field))
        session.add(existing)
    return inserted, updated, unchanged


def stage_source_records(
    warehouse_rows: Iterable[Mapping[str, Any]],
    event_rows: Iterable[Mapping[str, Any]],
    *,
    source_id: str,
    session_factory: Callable[[], Session],
    dry_run: bool = False,
) -> SourceSyncStats:
    """Validate and idempotently stage both source streams in one transaction."""
    warehouses = normalize_source_warehouses(warehouse_rows, source_id=source_id)
    events = normalize_logistics_events(event_rows, source_id=source_id)
    with session_factory() as session:
        try:
            warehouse_inserted, warehouse_updated, warehouse_unchanged = _upsert_rows(session, WarehouseSourceRecord, warehouses, _WAREHOUSE_UPDATE_FIELDS)
            event_inserted, event_updated, event_unchanged = _upsert_rows(session, TradeLogisticsEvent, events, _EVENT_UPDATE_FIELDS)
            if dry_run:
                session.rollback()
            else:
                session.commit()
        except Exception:
            session.rollback()
            raise
    return SourceSyncStats(
        source=_normal_text(source_id),
        warehouse_total=len(warehouses),
        warehouse_inserted=warehouse_inserted,
        warehouse_updated=warehouse_updated,
        warehouse_unchanged=warehouse_unchanged,
        event_total=len(events),
        event_inserted=event_inserted,
        event_updated=event_updated,
        event_unchanged=event_unchanged,
        dry_run=dry_run,
    )


def review_source_warehouses(
    external_ids: Iterable[str],
    *,
    source_id: str,
    status: str,
    reviewer: str,
    session_factory: Callable[[], Session],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Record an explicit human decision for staged source facilities."""
    normalized_status = _status(status, "candidate")
    if normalized_status not in {"confirmed", "rejected"}:
        raise WarehouseSourceError("来源仓库审核状态只能是 confirmed 或 rejected")
    reviewer_name = _normal_text(reviewer)
    if not reviewer_name:
        raise WarehouseSourceError("reviewer 不能为空")
    ids = [str(value).strip() for value in external_ids if str(value).strip()]
    if not ids:
        raise WarehouseSourceError("至少提供一个 external_id")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_factory() as session:
        rows = list(session.exec(select(WarehouseSourceRecord).where(
            WarehouseSourceRecord.source == _normal_text(source_id),
            WarehouseSourceRecord.external_id.in_(ids),
        )).all())
        found = {row.external_id for row in rows}
        missing = sorted(set(ids) - found)
        if missing:
            raise WarehouseSourceError(f"未知来源仓库 external_id：{', '.join(missing)}")
        for row in rows:
            if row.status == "applied" and normalized_status != "confirmed":
                raise WarehouseSourceError(f"来源仓库 {row.external_id} 已应用，不能改为 rejected")
            row.status = normalized_status
            row.reviewed_by = reviewer_name
            row.reviewed_at = now
            row.updated_at = now
            session.add(row)
        if dry_run:
            session.rollback()
        else:
            session.commit()
    return {"updated": len(rows), "status": normalized_status, "reviewer": reviewer_name, "dryRun": dry_run}


def promote_confirmed_source_warehouses(
    *,
    source_id: str | None = None,
    session_factory: Callable[[], Session],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Promote explicitly confirmed source facilities into the master table.

    Coordinates are taken from the WGS84-normalized staging columns, never
    from an unconverted GCJ-02/BD-09 value.  Rows without a canonical
    ``warehouse_id`` or usable coordinates remain outside the master and are
    reported for review.
    """
    with session_factory() as session:
        statement = select(WarehouseSourceRecord).where(WarehouseSourceRecord.status.in_(("confirmed", "applied")))
        if source_id:
            statement = statement.where(WarehouseSourceRecord.source == _normal_text(source_id))
        source_rows = list(session.exec(statement).all())
    master_rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    promoted_external_ids: set[str] = set()
    for row in source_rows:
        warehouse_id = _text_or_none(_value({"warehouse_id": row.warehouse_id}, "warehouse_id"))
        if not warehouse_id:
            skipped.append({"externalId": row.external_id, "reason": "canonical_warehouse_id_missing"})
            continue
        if row.normalized_longitude is None or row.normalized_latitude is None:
            skipped.append({"externalId": row.external_id, "reason": "wgs84_coordinates_missing"})
            continue
        master_rows.append({
            "warehouse_id": warehouse_id,
            "name": row.name or warehouse_id,
            "longitude": row.normalized_longitude,
            "latitude": row.normalized_latitude,
            "country_code": row.country_code or "156",
            "province_code": row.province_code,
            "province": row.province,
            "city": row.city,
            "category": row.category or "仓储节点",
            "active": row.active if row.active is not None else True,
            "source": f"{row.source}:{row.external_id}",
            "updated_at": row.updated_at or row.fetched_at,
        })
        promoted_external_ids.add(row.external_id)
    if master_rows:
        # Reuse the canonical warehouse importer for coordinate, uniqueness
        # and active-state validation.  Its allocation input is intentionally
        # empty: this command promotes master data only.
        import_stats = import_warehouse_rows(master_rows, [], session_factory=session_factory, dry_run=dry_run)
    else:
        import_stats = None
    if not dry_run and master_rows:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with session_factory() as session:
            for row in source_rows:
                if row.external_id not in promoted_external_ids:
                    continue
                row.status = "applied"
                row.updated_at = now
                session.add(row)
            session.commit()
    return {
        "source": _normal_text(source_id) if source_id else None,
        "sourceCount": len(source_rows),
        "promotedCount": len(master_rows),
        "skipped": skipped,
        "import": import_stats.as_dict() if import_stats is not None else None,
        "dryRun": dry_run,
    }


def _read_only_query(connection: Any, query: str) -> list[dict[str, Any]]:
    stripped = re.sub(r"^\s*(?:--[^\n]*\n|/\*.*?\*/\s*)*", "", query, flags=re.S).strip().casefold()
    if not (stripped.startswith("select ") or stripped.startswith("with ")):
        raise WarehouseSourceError("外部数据库查询只允许 SELECT/WITH 只读语句")
    if ";" in stripped.rstrip(";") or re.search(r"\binto\s+(?:outfile|dumpfile)\b|\bfor\s+update\b", stripped):
        raise WarehouseSourceError("外部数据库查询禁止多语句、文件写入和 FOR UPDATE")
    return [dict(row) for row in connection.execute(text(query)).mappings().all()]


def fetch_mysql_source_rows(source_url: str, *, warehouse_query: str | None = None, event_query: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read source rows from a separate database without any write statement."""
    if not _normal_text(source_url):
        raise WarehouseSourceError("source_url 不能为空")
    if not warehouse_query and not event_query:
        raise WarehouseSourceError("至少提供 warehouse_query 或 event_query")
    engine = create_engine(source_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            warehouses = _read_only_query(connection, warehouse_query) if warehouse_query else []
            events = _read_only_query(connection, event_query) if event_query else []
        return warehouses, events
    finally:
        engine.dispose()


def sync_mysql_source(
    config: SourceQueryConfig,
    *,
    session_factory: Callable[[], Session],
    dry_run: bool = False,
) -> SourceSyncStats:
    """Fetch a configured source read-only, then stage it transactionally."""
    config.validate()
    warehouses, events = fetch_mysql_source_rows(
        config.source_url,
        warehouse_query=config.warehouse_query,
        event_query=config.event_query,
    )
    return stage_source_records(
        warehouses,
        events,
        source_id=config.source_id,
        session_factory=session_factory,
        dry_run=dry_run,
    )


__all__ = [
    "SourceQueryConfig",
    "SourceSyncStats",
    "WarehouseSourceError",
    "fetch_mysql_source_rows",
    "normalize_logistics_events",
    "normalize_source_warehouses",
    "material_logistics_evidence_rows",
    "promote_confirmed_source_warehouses",
    "review_source_warehouses",
    "stage_source_records",
    "sync_mysql_source",
]
