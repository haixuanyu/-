"""Validate and import warehouse master/allocation spreadsheets.

The importer treats ordinary allocation files as a complete snapshot for every
``source_record_id`` present in it.  Rows carrying the unmapped-worklist
columns are incremental remainder assignments and preserve the existing
allocations for that source record.  Both modes are idempotent and prevent
stale allocations from silently remaining on a trade record.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlmodel import Session, select

try:
    from server.map_data import _is_active_warehouse, ensure_map_schema
    from server.material_store import (
        MaterialRecord,
        TradeWarehouseAllocation,
        WarehouseLocation,
        get_engine,
        get_session,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _is_active_warehouse, ensure_map_schema
    from material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation, get_engine, get_session


WAREHOUSE_FIELDS = (
    "warehouse_id", "name", "longitude", "latitude", "country_code",
    "province_code", "province", "city", "category", "active", "source", "updated_at",
)
ALLOCATION_FIELDS = (
    "source_record_id", "warehouse_id", "allocated_quantity", "unit", "source", "updated_at",
    "match_method", "confidence", "evidence_ids", "review_status", "reviewed_by", "reviewed_at",
)
REQUIRED_WAREHOUSE_FIELDS = {"warehouse_id", "name", "longitude", "latitude", "country_code", "category"}
REQUIRED_ALLOCATION_FIELDS = {"source_record_id", "warehouse_id", "allocated_quantity", "unit"}
IMPORT_WAREHOUSE_FIELDS = WAREHOUSE_FIELDS
IMPORT_ALLOCATION_FIELDS = ALLOCATION_FIELDS


@dataclass(frozen=True)
class WarehouseImportStats:
    warehouse_total: int
    warehouse_inserted: int
    warehouse_updated: int
    warehouse_unchanged: int
    allocation_total: int
    allocation_inserted: int
    allocation_updated: int
    allocation_unchanged: int
    allocation_deleted: int
    dry_run: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clean_header(value: Any) -> str:
    return str(value or "").strip().lstrip("\ufeff")


def _read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = [_clean_header(value) for value in (reader.fieldnames or [])]
        if not headers or any(not header for header in headers):
            raise ValueError(f"{path} 缺少表头")
        if len(headers) != len(set(headers)):
            raise ValueError(f"{path} 存在重复表头")
        rows: list[dict[str, Any]] = []
        for row_number, raw in enumerate(reader, start=2):
            values = {_clean_header(key): value for key, value in raw.items() if key is not None}
            if not any(str(value or "").strip() for value in values.values()):
                continue
            values["__row_number"] = row_number
            rows.append(values)
        return rows


def _read_xlsx(path: Path, sheet_name: str | None = None) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is pinned in requirements
        raise ValueError("解析 XLSX 需要 openpyxl") from exc
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name:
            if sheet_name not in workbook.sheetnames:
                raise ValueError(f"{path} 不存在工作表 {sheet_name!r}")
            sheet = workbook[sheet_name]
        else:
            sheet = workbook[workbook.sheetnames[0]]
        iterator = sheet.iter_rows(values_only=True)
        try:
            raw_headers = next(iterator)
        except StopIteration as exc:
            raise ValueError(f"{path} 没有数据行") from exc
        headers = [_clean_header(value) for value in raw_headers]
        if any(not header for header in headers):
            raise ValueError(f"{path} 存在空表头")
        if len(headers) != len(set(headers)):
            raise ValueError(f"{path} 存在重复表头")
        rows: list[dict[str, Any]] = []
        for row_number, values in enumerate(iterator, start=2):
            mapped = {headers[index]: value for index, value in enumerate(values) if index < len(headers)}
            if not any(value is not None and str(value).strip() for value in mapped.values()):
                continue
            mapped["__row_number"] = row_number
            rows.append(mapped)
        return rows
    finally:
        workbook.close()


def load_table(path: Path | str, *, sheet_name: str | None = None) -> list[dict[str, Any]]:
    """Load a CSV or the first/named sheet from an XLSX file."""
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"找不到导入文件：{resolved}")
    if resolved.suffix.casefold() == ".csv":
        return _read_csv(resolved)
    if resolved.suffix.casefold() in {".xlsx", ".xlsm"}:
        return _read_xlsx(resolved, sheet_name)
    raise ValueError(f"不支持的导入文件格式：{resolved.suffix}")


def _row_number(row: dict[str, Any]) -> Any:
    return row.get("__row_number", "?")


def _required(row: dict[str, Any], fields: set[str], label: str) -> None:
    missing = sorted(field for field in fields if row.get(field) is None or str(row.get(field)).strip() == "")
    if missing:
        raise ValueError(f"{label}第 {_row_number(row)} 行缺少必填字段：{', '.join(missing)}")


def _text(value: Any, *, label: str, row: dict[str, Any], required: bool = False) -> str | None:
    result = str(value or "").strip()
    if required and not result:
        raise ValueError(f"{label}第 {_row_number(row)} 行不能为空")
    return result or None


def _country_code(value: Any, *, label: str, row: dict[str, Any]) -> str:
    """Normalize an M49/ISO country token without changing ISO text codes."""
    result = _text(value, label=label, row=row, required=True)
    assert result is not None
    if result.endswith(".0") and result[:-2].isdigit():
        result = result[:-2]
    if result.isdigit():
        result = result.zfill(3)
    return result


def _float(value: Any, *, label: str, row: dict[str, Any]) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}第 {_row_number(row)} 行必须是数字") from exc
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError(f"{label}第 {_row_number(row)} 行必须是有限数字")
    return result


def _bool(value: Any, *, label: str, row: dict[str, Any]) -> bool:
    if value is None or str(value).strip() == "":
        return True
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().casefold()
    if normalized in {"1", "true", "yes", "y", "是", "启用", "active", "enabled", "enable"}:
        return True
    if normalized in {"0", "false", "no", "n", "否", "停用", "禁用", "inactive"}:
        return False
    raise ValueError(f"{label}第 {_row_number(row)} 行 active 必须是 true/false")


def _datetime(value: Any, *, label: str, row: dict[str, Any]) -> datetime | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{label}第 {_row_number(row)} 行 updated_at 必须是 ISO 日期时间") from exc
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _optional_float(value: Any, *, label: str, row: dict[str, Any], minimum: float | None = None, maximum: float | None = None) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    result = _float(value, label=label, row=row)
    if minimum is not None and result < minimum:
        raise ValueError(f"{label}第 {_row_number(row)} 行数值不能小于 {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{label}第 {_row_number(row)} 行数值不能大于 {maximum}")
    return result


def _evidence_ids(value: Any, *, label: str, row: dict[str, Any]) -> list[str] | None:
    """Normalize a provenance column accepted from CSV/XLSX exports."""
    if value is None or str(value).strip() == "":
        return None
    raw: Any = value
    if isinstance(value, str):
        text = value.strip()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            raw = [part.strip() for part in text.replace("；", ";").replace("，", ",").replace(";", ",").split(",")]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError(f"{label}第 {_row_number(row)} 行 evidence_ids 必须是 JSON 数组或逗号分隔文本")
    result = [str(item).strip() for item in raw if str(item).strip()]
    return result or None


def normalize_warehouses(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        coordinate_system_value = row.get("coordinate_system")
        if coordinate_system_value is None or str(coordinate_system_value).strip() == "":
            coordinate_system_value = row.get("coordinateSystem", row.get("坐标系"))
        coordinate_system = str(coordinate_system_value or "EPSG:4326").strip().upper().replace(" ", "")
        if coordinate_system not in {"EPSG:4326", "WGS84", "WGS1984"}:
            raise ValueError(f"仓库第 {_row_number(row)} 行坐标系必须是 EPSG:4326/WGS84")
        warehouse_value = row.get("warehouse_id")
        if warehouse_value is None or str(warehouse_value).strip() == "":
            warehouse_value = row.get("warehouseId", row.get("id"))
        name_value = row.get("name")
        if name_value is None or str(name_value).strip() == "":
            name_value = row.get("warehouse_name", row.get("warehouseName"))
        longitude_value = row.get("longitude")
        if longitude_value is None or str(longitude_value).strip() == "":
            longitude_value = row.get("lon")
        latitude_value = row.get("latitude")
        if latitude_value is None or str(latitude_value).strip() == "":
            latitude_value = row.get("lat")
        country_value = row.get("country_code")
        if country_value is None or str(country_value).strip() == "":
            country_value = row.get("countryCode", row.get("country"))
        province_code_value = row.get("province_code")
        if province_code_value is None or str(province_code_value).strip() == "":
            province_code_value = row.get("provinceCode", row.get("admin1Code"))
        province_value = row.get("province")
        if province_value is None or str(province_value).strip() == "":
            province_value = row.get("province_name", row.get("provinceName"))
        city_value = row.get("city")
        if city_value is None or str(city_value).strip() == "":
            city_value = row.get("city_name", row.get("cityName"))
        category_value = row.get("category")
        if category_value is None or str(category_value).strip() == "":
            category_value = row.get("warehouse_category", row.get("warehouseCategory", row.get("type")))
        active_value = row.get("active")
        if active_value is None or str(active_value).strip() == "":
            active_value = row.get("is_active", row.get("enabled", row.get("isEnabled", row.get("status"))))
        source_value = row.get("source")
        if source_value is None or str(source_value).strip() == "":
            source_value = row.get("data_source", row.get("dataSource"))
        updated_value = row.get("updated_at")
        if updated_value is None or str(updated_value).strip() == "":
            updated_value = row.get("updatedAt")
        required_row = dict(row)
        required_row.update({
            "warehouse_id": warehouse_value,
            "name": name_value,
            "longitude": longitude_value,
            "latitude": latitude_value,
            "country_code": country_value,
            "category": category_value,
        })
        _required(required_row, REQUIRED_WAREHOUSE_FIELDS, "仓库")
        warehouse_id = _text(warehouse_value, label="仓库", row=row, required=True)
        assert warehouse_id is not None
        identity_key = warehouse_id.casefold()
        if identity_key in seen:
            raise ValueError(f"仓库第 {_row_number(row)} 行 warehouse_id 重复：{warehouse_id}")
        seen.add(identity_key)
        longitude = _float(longitude_value, label="仓库", row=row)
        latitude = _float(latitude_value, label="仓库", row=row)
        if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
            raise ValueError(f"仓库第 {_row_number(row)} 行经纬度超出范围")
        normalized.append({
            "warehouse_id": warehouse_id,
            "name": _text(name_value, label="仓库", row=row, required=True),
            "longitude": longitude,
            "latitude": latitude,
            "country_code": _country_code(country_value, label="仓库", row=row),
            "province_code": _text(province_code_value, label="仓库", row=row),
            "province": _text(province_value, label="仓库", row=row),
            "city": _text(city_value, label="仓库", row=row),
            "category": _text(category_value, label="仓库", row=row, required=True),
            "active": _bool(active_value, label="仓库", row=row),
            "source": _text(source_value, label="仓库", row=row),
            "updated_at": _datetime(updated_value, label="仓库", row=row),
        })
    return normalized


def normalize_allocations(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        # The unmapped worklist intentionally contains one blank assignment
        # row per record.  Leaving a row untouched means “not mapped yet”, so
        # skip it; a partially filled row still goes through normal validation
        # and is rejected with a precise missing-field error.
        warehouse_hint = row.get("warehouse_id", row.get("warehouseId"))
        quantity_hint = row.get("allocated_quantity")
        if quantity_hint is None or str(quantity_hint).strip() == "":
            quantity_hint = row.get("allocatedQuantity", row.get("allocation_quantity", row.get("quantity")))
        if (
            (warehouse_hint is None or str(warehouse_hint).strip() == "")
            and (quantity_hint is None or str(quantity_hint).strip() == "")
        ):
            continue
        # ``source_record_id`` is the canonical import column.  Accept the
        # shorter ``record_id`` spelling as a backwards-compatible alias,
        # while rejecting a row that supplies conflicting values in both.
        source_value = row.get("source_record_id")
        for alias in ("sourceRecordId", "trade_record_id", "recordId"):
            if (source_value is None or str(source_value).strip() == "") and row.get(alias) is not None:
                source_value = row.get(alias)
        record_value = row.get("record_id")
        if (source_value is None or str(source_value).strip() == "") and record_value is not None:
            source_value = record_value
        elif (
            source_value is not None and str(source_value).strip()
            and record_value is not None and str(record_value).strip()
            and str(source_value).strip() != str(record_value).strip()
        ):
            raise ValueError(f"线路分配第 {_row_number(row)} 行 source_record_id 与 record_id 不一致")
        warehouse_value = row.get("warehouse_id")
        if warehouse_value is None or str(warehouse_value).strip() == "":
            warehouse_value = row.get("warehouseId")
        quantity_value = row.get("allocated_quantity")
        if quantity_value is None or str(quantity_value).strip() == "":
            quantity_value = row.get("allocatedQuantity", row.get("allocation_quantity", row.get("quantity")))
        unit_value = row.get("unit")
        if unit_value is None or str(unit_value).strip() == "":
            unit_value = row.get("allocation_unit")
        required_row = dict(row)
        required_row["source_record_id"] = source_value
        required_row["warehouse_id"] = warehouse_value
        required_row["allocated_quantity"] = quantity_value
        required_row["unit"] = unit_value
        _required(required_row, REQUIRED_ALLOCATION_FIELDS, "线路分配")
        source_record_id = _text(source_value, label="线路分配", row=row, required=True)
        warehouse_id = _text(warehouse_value, label="线路分配", row=row, required=True)
        assert source_record_id is not None and warehouse_id is not None
        key = (source_record_id.casefold(), warehouse_id.casefold())
        if key in seen:
            raise ValueError(f"线路分配第 {_row_number(row)} 行重复：{source_record_id}/{warehouse_id}")
        seen.add(key)
        allocated_quantity = _float(quantity_value, label="线路分配", row=row)
        if allocated_quantity < 0:
            raise ValueError(f"线路分配第 {_row_number(row)} 行 allocated_quantity 不能为负数")
        if allocated_quantity == 0:
            raise ValueError(f"线路分配第 {_row_number(row)} 行 allocated_quantity 必须大于 0")
        match_method = row.get("match_method")
        if match_method is None or str(match_method).strip() == "":
            match_method = row.get("matchMethod")
        confidence_value = row.get("confidence")
        evidence_value = row.get("evidence_ids")
        if evidence_value is None or str(evidence_value).strip() == "":
            evidence_value = row.get("evidenceIds")
        review_status = row.get("review_status")
        if review_status is None or str(review_status).strip() == "":
            review_status = row.get("reviewStatus")
        review_status = _text(review_status, label="线路分配", row=row) or "approved"
        if review_status.casefold() in {"pending", "rejected", "待审核", "已拒绝"}:
            raise ValueError(f"线路分配第 {_row_number(row)} 行 review_status 必须是 approved/applied")
        if review_status.casefold() not in {"approved", "applied", "已审核", "已应用"}:
            raise ValueError(f"线路分配第 {_row_number(row)} 行 review_status 不受支持：{review_status}")
        reviewed_by = row.get("reviewed_by")
        if reviewed_by is None or str(reviewed_by).strip() == "":
            reviewed_by = row.get("reviewedBy")
        reviewed_at = row.get("reviewed_at")
        if reviewed_at is None or str(reviewed_at).strip() == "":
            reviewed_at = row.get("reviewedAt")
        updated_value = row.get("updated_at")
        if updated_value is None or str(updated_value).strip() == "":
            updated_value = row.get("updatedAt")
        normalized.append({
            "source_record_id": source_record_id,
            "warehouse_id": warehouse_id,
            "allocated_quantity": allocated_quantity,
            "unit": _text(unit_value, label="线路分配", row=row, required=True),
            "source": _text(row.get("source"), label="线路分配", row=row),
            "updated_at": _datetime(updated_value, label="线路分配", row=row),
            "match_method": _text(match_method, label="线路分配", row=row),
            "confidence": _optional_float(confidence_value, label="线路分配", row=row, minimum=0.0, maximum=1.0),
            "evidence_ids": _evidence_ids(evidence_value, label="线路分配", row=row),
            "review_status": review_status,
            "reviewed_by": _text(reviewed_by, label="线路分配", row=row),
            "reviewed_at": _datetime(reviewed_at, label="线路分配", row=row),
            # Worklist exports contain the original mapped/remainder columns.
            # Their rows are incremental assignments: keep existing mappings
            # for the same source record when this marker is present.
            "__worklist": any(key in row for key in ("mapped_amount", "remaining_amount", "measure_type")),
        })
    return normalized


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _changed(existing: Any, incoming: dict[str, Any], fields: Iterable[str]) -> bool:
    return any(_row_value(existing, field) != incoming.get(field) for field in fields)


def _warehouse_coordinates_valid(warehouse: Any) -> bool:
    longitude = _row_value(warehouse, "longitude", "lon")
    latitude = _row_value(warehouse, "latitude", "lat")
    try:
        longitude_value = float(longitude)
        latitude_value = float(latitude)
    except (TypeError, ValueError):
        return False
    return (
        longitude_value == longitude_value and latitude_value == latitude_value
        and longitude_value not in (float("inf"), float("-inf"))
        and latitude_value not in (float("inf"), float("-inf"))
        and -180 <= longitude_value <= 180
        and -90 <= latitude_value <= 90
    )


def _query_in_batches(session: Session, model: Any, field: Any, values: list[str]) -> list[Any]:
    rows: list[Any] = []
    for offset in range(0, len(values), 1000):
        batch = values[offset:offset + 1000]
        if batch:
            rows.extend(session.exec(select(model).where(field.in_(batch))).all())
    return rows


def import_warehouse_rows(
    warehouse_rows: Iterable[dict[str, Any]],
    allocation_rows: Iterable[dict[str, Any]],
    *,
    session_factory: Callable[[], Session] = get_session,
    dry_run: bool = False,
) -> WarehouseImportStats:
    warehouses = normalize_warehouses(warehouse_rows)
    allocations = normalize_allocations(allocation_rows)
    warehouse_by_id = {row["warehouse_id"].casefold(): row for row in warehouses}
    source_ids = sorted({row["source_record_id"] for row in allocations})
    worklist_source_ids = {
        row["source_record_id"]
        for row in allocations
        if row.get("__worklist")
    }
    with session_factory() as session:
        # Complete preflight occurs before any mutation.  Existing warehouse
        # rows may satisfy an allocation reference when they are not in this
        # particular master-data file.
        # ``warehouse_by_id`` is keyed by case-folded identifiers for the
        # importer’s case-insensitive matching.  The database lookup itself
        # must use the original identifiers: SQLite/MySQL collations are not
        # guaranteed to make ``WH-SH`` match a bound ``wh-sh`` value.
        warehouse_ids = [row["warehouse_id"] for row in warehouses]
        existing_warehouses = _query_in_batches(
            session,
            WarehouseLocation,
            WarehouseLocation.warehouse_id,
            warehouse_ids,
        )
        existing_warehouse_by_id = {
            str(_row_value(row, "warehouse_id")).casefold(): row for row in existing_warehouses
        }
        allocation_warehouse_ids = sorted({row["warehouse_id"] for row in allocations})
        if {warehouse_id.casefold() for warehouse_id in allocation_warehouse_ids} - set(warehouse_by_id):
            additional = _query_in_batches(
                session,
                WarehouseLocation,
                WarehouseLocation.warehouse_id,
                allocation_warehouse_ids,
            )
            existing_warehouses.extend(additional)
            existing_warehouse_by_id = {
                str(_row_value(row, "warehouse_id")).casefold(): row for row in existing_warehouses
            }
        effective_warehouses = {**existing_warehouse_by_id, **{key: value for key, value in warehouse_by_id.items()}}
        for allocation in allocations:
            warehouse = effective_warehouses.get(allocation["warehouse_id"].casefold())
            if warehouse is None:
                raise ValueError(f"线路分配引用未知仓库：{allocation['warehouse_id']}")
            active = warehouse.get("active", True) if isinstance(warehouse, dict) else getattr(warehouse, "active", True)
            if not _is_active_warehouse(active):
                raise ValueError(f"线路分配引用停用仓库：{allocation['warehouse_id']}")
            if not _warehouse_coordinates_valid(warehouse):
                raise ValueError(f"线路分配引用仓库坐标无效：{allocation['warehouse_id']}")

        existing_records = _query_in_batches(session, MaterialRecord, MaterialRecord.record_id, source_ids)
        records_by_id = {str(_row_value(row, "record_id")): row for row in existing_records}
        allocations_by_record: dict[str, list[dict[str, Any]]] = {}
        for allocation in allocations:
            allocations_by_record.setdefault(allocation["source_record_id"], []).append(allocation)
        for source_id, source_allocations in allocations_by_record.items():
            record = records_by_id.get(source_id)
            if record is None:
                raise ValueError(f"线路分配引用未知贸易记录：{source_id}")
            if str(_row_value(record, "metric_type") or "") != "trade_flow":
                raise ValueError(f"线路分配记录 {source_id} 不是 trade_flow")
            record_value = _float(_row_value(record, "value"), label="贸易记录", row={"__row_number": source_id})
            record_unit = str(_row_value(record, "unit") or "").strip()
            if not record_unit:
                raise ValueError(f"贸易记录 {source_id} 缺少单位，无法校验仓储分配")
            total = 0.0
            for allocation in source_allocations:
                if allocation["unit"].casefold() != record_unit.casefold():
                    raise ValueError(f"线路分配记录 {source_id} 与贸易记录单位不一致")
                total += allocation["allocated_quantity"]
            if total > record_value + 1e-9:
                raise ValueError(f"线路分配记录 {source_id} 超过贸易记录数量")

        existing_allocations = _query_in_batches(
            session,
            TradeWarehouseAllocation,
            TradeWarehouseAllocation.source_record_id,
            source_ids,
        )
        existing_allocation_by_key = {
            (
                str(_row_value(row, "source_record_id")).casefold(),
                str(_row_value(row, "warehouse_id")).casefold(),
            ): row
            for row in existing_allocations
        }
        # A worklist row represents an incremental remainder assignment. Load
        # the warehouses used by the already-mapped portion as well, so those
        # rows can be validated and retained during the same import.
        existing_allocation_warehouse_ids = sorted({
            str(_row_value(row, "warehouse_id") or "").strip()
            for row in existing_allocations
            if str(_row_value(row, "warehouse_id") or "").strip()
        })
        missing_existing_warehouse_ids = [
            warehouse_id
            for warehouse_id in existing_allocation_warehouse_ids
            if warehouse_id.casefold() not in effective_warehouses
        ]
        if missing_existing_warehouse_ids:
            additional = _query_in_batches(
                session,
                WarehouseLocation,
                WarehouseLocation.warehouse_id,
                missing_existing_warehouse_ids,
            )
            for row in additional:
                warehouse_id = str(_row_value(row, "warehouse_id") or "").strip()
                if warehouse_id:
                    effective_warehouses[warehouse_id.casefold()] = row
        incoming_keys = {
            (row["source_record_id"].casefold(), row["warehouse_id"].casefold())
            for row in allocations
        }
        worklist_source_keys = {source_id.casefold() for source_id in worklist_source_ids}
        existing_for_snapshot = {
            key: row for key, row in existing_allocation_by_key.items()
            if key[0] in {source_id.casefold() for source_id in source_ids}
        }

        # Validate the complete effective allocation for incremental worklist
        # rows. Ordinary allocation imports remain complete snapshots and only
        # validate the rows present in the submitted file.
        for source_id in worklist_source_ids:
            record = records_by_id.get(source_id)
            if record is None:
                raise ValueError(f"线路分配引用未知贸易记录：{source_id}")
            record_value = _float(_row_value(record, "value"), label="贸易记录", row={"__row_number": source_id})
            record_unit = str(_row_value(record, "unit") or "").strip()
            total = sum(
                allocation["allocated_quantity"]
                for allocation in allocations_by_record.get(source_id, [])
            )
            for key, existing in existing_for_snapshot.items():
                if key[0] != source_id.casefold():
                    continue
                existing_warehouse_id = str(_row_value(existing, "warehouse_id") or "").strip()
                existing_warehouse = effective_warehouses.get(existing_warehouse_id.casefold())
                if existing_warehouse is None:
                    raise ValueError(f"线路分配引用未知仓库：{existing_warehouse_id}")
                active = (
                    existing_warehouse.get("active", True)
                    if isinstance(existing_warehouse, dict)
                    else getattr(existing_warehouse, "active", True)
                )
                if not _is_active_warehouse(active):
                    raise ValueError(f"线路分配引用停用仓库：{existing_warehouse_id}")
                if not _warehouse_coordinates_valid(existing_warehouse):
                    raise ValueError(f"线路分配引用仓库坐标无效：{existing_warehouse_id}")
                existing_unit = str(_row_value(existing, "unit") or "").strip()
                if not existing_unit or existing_unit.casefold() != record_unit.casefold():
                    raise ValueError(f"线路分配记录 {source_id} 与贸易记录单位不一致")
                existing_amount = _float(
                    _row_value(existing, "allocated_quantity"),
                    label="线路分配",
                    row={"__row_number": source_id},
                )
                if existing_amount <= 0:
                    raise ValueError(f"线路分配记录 {source_id} 的已有分配数量无效")
                total += existing_amount
            if total > record_value + 1e-9:
                raise ValueError(f"线路分配记录 {source_id} 超过贸易记录数量")

        warehouse_inserted = warehouse_updated = warehouse_unchanged = 0
        allocation_inserted = allocation_updated = allocation_unchanged = allocation_deleted = 0
        try:
            for incoming in warehouses:
                existing = existing_warehouse_by_id.get(incoming["warehouse_id"].casefold())
                if existing is None:
                    warehouse_inserted += 1
                    if not dry_run:
                        session.add(WarehouseLocation(**incoming))
                elif _changed(existing, incoming, IMPORT_WAREHOUSE_FIELDS):
                    warehouse_updated += 1
                    if not dry_run:
                        for field in IMPORT_WAREHOUSE_FIELDS:
                            setattr(existing, field, incoming[field])
                        session.add(existing)
                else:
                    warehouse_unchanged += 1

            incoming_by_key = {
                (row["source_record_id"].casefold(), row["warehouse_id"].casefold()): row
                for row in allocations
            }
            for key, incoming in incoming_by_key.items():
                existing = existing_allocation_by_key.get(key)
                if existing is None:
                    allocation_inserted += 1
                    if not dry_run:
                        session.add(TradeWarehouseAllocation(**{
                            field: incoming[field] for field in IMPORT_ALLOCATION_FIELDS
                        }))
                elif incoming.get("__worklist"):
                    # A worklist row is an incremental remainder, not a
                    # replacement snapshot.  Even when its quantity happens
                    # to equal the existing row, it must be added so a same-
                    # warehouse split cannot be silently dropped by the
                    # ordinary idempotency comparison.
                    allocation_updated += 1
                    if not dry_run:
                        incoming_values = {
                            field: incoming[field] for field in IMPORT_ALLOCATION_FIELDS
                        }
                        # Worklist rows describe the still-unmapped remainder.
                        # If the operator chooses a warehouse that already has
                        # an allocation, add the remainder instead of
                        # replacing the prior amount.
                        incoming_values["allocated_quantity"] = (
                            float(_row_value(existing, "allocated_quantity") or 0)
                            + incoming["allocated_quantity"]
                        )
                        # Optional provenance columns are normally absent in
                        # an Excel worklist.  Keep the existing evidence
                        # envelope unless the operator explicitly supplied a
                        # replacement value.
                        for field in ("source", "match_method", "confidence", "evidence_ids", "reviewed_by", "reviewed_at"):
                            if incoming_values.get(field) is None:
                                incoming_values[field] = _row_value(existing, field)
                        if incoming_values.get("review_status") in (None, "approved") and _row_value(existing, "review_status"):
                            incoming_values["review_status"] = _row_value(existing, "review_status")
                        for field in IMPORT_ALLOCATION_FIELDS:
                            setattr(existing, field, incoming_values[field])
                        session.add(existing)
                elif _changed(existing, incoming, IMPORT_ALLOCATION_FIELDS):
                    allocation_updated += 1
                    if not dry_run:
                        incoming_values = {
                            field: incoming[field] for field in IMPORT_ALLOCATION_FIELDS
                        }
                        for field in IMPORT_ALLOCATION_FIELDS:
                            setattr(existing, field, incoming_values[field])
                        session.add(existing)
                else:
                    allocation_unchanged += 1
            for key, existing in existing_for_snapshot.items():
                if key in incoming_keys or key[0] in worklist_source_keys:
                    continue
                allocation_deleted += 1
                if not dry_run:
                    session.delete(existing)
            if dry_run:
                session.rollback()
            else:
                session.commit()
        except Exception:
            session.rollback()
            raise
    return WarehouseImportStats(
        warehouse_total=len(warehouses),
        warehouse_inserted=warehouse_inserted,
        warehouse_updated=warehouse_updated,
        warehouse_unchanged=warehouse_unchanged,
        allocation_total=len(allocations),
        allocation_inserted=allocation_inserted,
        allocation_updated=allocation_updated,
        allocation_unchanged=allocation_unchanged,
        allocation_deleted=allocation_deleted,
        dry_run=dry_run,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入仓储主数据与贸易线路分配")
    parser.add_argument("--warehouses", required=True, type=Path, help="仓储 CSV/XLSX 文件")
    parser.add_argument("--allocations", required=True, type=Path, help="线路分配 CSV/XLSX 文件")
    parser.add_argument("--warehouse-sheet", help="仓储 XLSX 工作表名称")
    parser.add_argument("--allocation-sheet", help="线路分配 XLSX 工作表名称")
    parser.add_argument("--dry-run", action="store_true", help="只校验并统计，不写入数据")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        warehouses = load_table(args.warehouses, sheet_name=args.warehouse_sheet)
        allocations = load_table(args.allocations, sheet_name=args.allocation_sheet)
        # The app performs this check during startup; the CLI does it
        # explicitly so a first import can be run before the API process is
        # launched.
        ensure_map_schema(get_engine())
        stats = import_warehouse_rows(warehouses, allocations, dry_run=args.dry_run)
    except ValueError as exc:
        raise SystemExit(f"导入失败：{exc}") from None
    print(json.dumps(stats.as_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
