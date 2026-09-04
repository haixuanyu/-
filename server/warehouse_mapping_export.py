"""Export a reviewable worklist for trade records without a warehouse map.

The output is deliberately a UTF-8-SIG CSV so it opens cleanly in Excel while
keeping identifiers, quantities, units and source record IDs auditable.  It
never invents a warehouse assignment: operators fill the blank warehouse
columns and submit the file to :mod:`server.warehouse_import`.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Callable

from sqlmodel import Session, select

try:
    from server.map_data import (
        _as_dict,
        _country,
        _is_export_flow,
        _normalize_trade_measure,
        _number,
        _trade_endpoints,
        _trade_measure_type,
        _year_bounds,
    )
    from server.material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation, get_session
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _as_dict, _country, _is_export_flow, _normalize_trade_measure, _number, _trade_endpoints, _trade_measure_type, _year_bounds
    from material_store import MaterialRecord, TradeWarehouseAllocation, WarehouseLocation, get_session


WORKLIST_FIELDS = (
    "source_record_id",
    "commodity",
    "year",
    "flow",
    "foreign_country_code",
    "foreign_country_name",
    "amount",
    "unit",
    "measure_type",
    "mapped_amount",
    "remaining_amount",
    "warehouse_id",
    "allocated_quantity",
    "allocation_unit",
    "source",
    "updated_at",
)


def _row_value(row: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if isinstance(row, dict):
            value = row.get(key)
        else:
            value = getattr(row, key, None)
        if value is not None:
            return value
    return default


def _query_in_batches(session: Session, model: Any, field: Any, values: list[str]) -> list[Any]:
    rows: list[Any] = []
    for offset in range(0, len(values), 1000):
        batch = values[offset:offset + 1000]
        if batch:
            rows.extend(session.exec(select(model).where(field.in_(batch))).all())
    return rows


def _raw_foreign_code(metadata: dict[str, Any], is_export: bool) -> Any:
    explicit_origin = metadata.get("originCode") or metadata.get("origin_code")
    explicit_destination = metadata.get("destinationCode") or metadata.get("destination_code")
    partner_code = metadata.get("partnerCode") or metadata.get("partner_code")
    reporter_code = metadata.get("reporterCode") or metadata.get("reporter_code")
    if is_export:
        return explicit_destination or partner_code or metadata.get("destination")
    return explicit_origin or partner_code or metadata.get("origin")


def _warehouse_is_active(rows: dict[str, Any], warehouse_id: str) -> bool:
    warehouse = rows.get(warehouse_id.casefold())
    if warehouse is None:
        return False
    value = _row_value(warehouse, "active", True)
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().casefold() not in {"0", "false", "no", "n", "inactive", "disabled", "停用", "禁用"}


def _warehouse_is_usable(rows: dict[str, Any], warehouse_id: str) -> bool:
    """Match the map renderer's active-and-valid warehouse contract."""
    if not _warehouse_is_active(rows, warehouse_id):
        return False
    warehouse = rows.get(warehouse_id.casefold())
    longitude = _number(_row_value(warehouse, "longitude", "lon"))
    latitude = _number(_row_value(warehouse, "latitude", "lat"))
    return (
        longitude is not None and latitude is not None
        and -180 <= longitude <= 180
        and -90 <= latitude <= 90
    )


def export_unmapped_worklist(
    output: Path | str,
    *,
    commodity: str,
    year: int,
    measure: str = "quantity",
    session_factory: Callable[[], Session] = get_session,
) -> dict[str, Any]:
    """Write one blank assignment row for every remaining selected record."""
    measure = _normalize_trade_measure(measure)
    output_path = Path(output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    start, end = _year_bounds(int(year))
    warnings: list[str] = []
    with session_factory() as session:
        records = list(session.exec(select(MaterialRecord).where(
            MaterialRecord.sub_category == commodity,
            MaterialRecord.metric_type == "trade_flow",
            MaterialRecord.period >= start,
            MaterialRecord.period < end,
        )).all())
        valid_records: list[MaterialRecord] = []
        skipped_records = 0
        for record in records:
            amount = _number(record.value)
            metadata = _as_dict(record.raw_metadata)
            if amount is None or amount < 0:
                warnings.append(f"记录 {record.record_id} 数值无效，未导出")
                skipped_records += 1
                continue
            record_measure = _trade_measure_type(record.unit, metadata)
            if record_measure is None:
                warnings.append(f"记录 {record.record_id} 的单位无法识别为数量或金额，未导出")
                skipped_records += 1
                continue
            if record_measure != measure:
                continue
            valid_records.append(record)

        record_ids = [record.record_id for record in valid_records]
        allocations: list[Any] = []
        if record_ids:
            try:
                allocations = _query_in_batches(
                    session,
                    TradeWarehouseAllocation,
                    TradeWarehouseAllocation.source_record_id,
                    record_ids,
                )
            except Exception as exc:  # pragma: no cover - deployment schema dependent
                warnings.append(f"仓储线路关联表不可用，按未映射记录导出（{type(exc).__name__}）")
        allocation_by_record: dict[str, list[Any]] = {}
        warehouse_ids = sorted({
            str(_row_value(allocation, "warehouse_id", "") or "").strip()
            for allocation in allocations
            if str(_row_value(allocation, "warehouse_id", "") or "").strip()
        })
        for allocation in allocations:
            source_id = str(_row_value(allocation, "source_record_id", "") or "").strip()
            if source_id:
                allocation_by_record.setdefault(source_id, []).append(allocation)
        warehouse_rows: list[Any] = []
        if warehouse_ids:
            try:
                warehouse_rows = _query_in_batches(
                    session,
                    WarehouseLocation,
                    WarehouseLocation.warehouse_id,
                    warehouse_ids,
                )
            except Exception as exc:  # pragma: no cover - deployment schema dependent
                warnings.append(f"仓储主数据表不可用，按未映射记录导出（{type(exc).__name__}）")
        warehouses = {
            str(_row_value(row, "warehouse_id", "") or "").casefold(): row
            for row in warehouse_rows
            if str(_row_value(row, "warehouse_id", "") or "").strip()
        }

        rows: list[dict[str, Any]] = []
        mapped_records = 0
        total_unmapped = 0.0
        units: dict[str, str] = {}
        unmapped_by_unit: dict[str, float] = {}
        for record in valid_records:
            amount = _number(record.value) or 0.0
            unit = str(record.unit or "").strip()
            units.setdefault(unit.casefold(), unit)
            mapped_amount = 0.0
            for allocation in allocation_by_record.get(record.record_id, []):
                allocation_amount = _number(_row_value(allocation, "allocated_quantity", "allocatedQuantity", "quantity"))
                allocation_unit = str(_row_value(allocation, "unit", "") or "").strip()
                warehouse_id = str(_row_value(allocation, "warehouse_id", "warehouseId", "") or "").strip()
                review_status = str(_row_value(allocation, "review_status", "reviewStatus", default="approved") or "approved").strip().casefold()
                review_is_approved = review_status in {"approved", "applied", "已审核", "已应用", "确认", "已确认", "通过"}
                if (
                    allocation_amount is not None
                    and allocation_amount > 0
                    and allocation_unit.casefold() == unit.casefold()
                    and review_is_approved
                    and _warehouse_is_usable(warehouses, warehouse_id)
                ):
                    mapped_amount += allocation_amount
            if mapped_amount > amount + 1e-9:
                warnings.append(f"记录 {record.record_id} 的现有仓储分配超过贸易数值，按未映射导出")
                mapped_amount = 0.0
            remaining = max(amount - mapped_amount, 0.0)
            if mapped_amount > 0:
                mapped_records += 1
            if remaining <= 1e-9:
                continue
            metadata = _as_dict(record.raw_metadata)
            is_export = _is_export_flow(
                metadata.get("flow") or metadata.get("tradeFlow") or metadata.get("trade_flow")
                or metadata.get("direction") or metadata.get("tradeDirection")
                or metadata.get("tradeMetric") or metadata.get("trade_metric") or metadata.get("进出口")
            )
            origin, destination = _trade_endpoints(metadata, is_export)
            foreign = destination if is_export else origin
            foreign_code = foreign.get("code") if foreign else _raw_foreign_code(metadata, is_export)
            foreign_name = foreign.get("name") if foreign else (_raw_foreign_code(metadata, is_export) or "未解析国家")
            rows.append({
                "source_record_id": record.record_id,
                "commodity": commodity,
                "year": int(year),
                "flow": "exports" if is_export else "imports",
                "foreign_country_code": foreign_code or "",
                "foreign_country_name": foreign_name or "",
                "amount": amount,
                "unit": unit,
                "measure_type": measure,
                "mapped_amount": mapped_amount,
                "remaining_amount": remaining,
                "warehouse_id": "",
                "allocated_quantity": "",
                "allocation_unit": unit,
                "source": record.source or "",
                "updated_at": record.period.isoformat() if record.period else "",
            })
            total_unmapped += remaining
            unit_key = unit.casefold() or "unknown"
            unmapped_by_unit[unit_key] = unmapped_by_unit.get(unit_key, 0.0) + remaining

        with output_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=WORKLIST_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    if len(units) == 1:
        unit: str | None = next(iter(units.values()))
    elif len(units) > 1:
        unit = "mixed"
    else:
        unit = None
    if len(units) > 1:
        warnings.insert(0, f"{measure}口径包含多个未换算单位，未映射数量按单位分别统计")
    unmapped_amount: float | None = round(total_unmapped, 4) if len(units) <= 1 else None
    return {
        "output": str(output_path),
        "commodity": commodity,
        "year": int(year),
        "measure": measure,
        "totalRecords": len(records),
        "selectedRecords": len(valid_records),
        "exportedRecords": len(rows),
        "mappedRecords": mapped_records,
        "skippedRecords": skipped_records,
        "unmappedAmount": unmapped_amount,
        "unmappedAmountByUnit": {
            units.get(unit_key, unit_key): round(amount, 4)
            for unit_key, amount in unmapped_by_unit.items()
        },
        "unit": unit,
        "warnings": list(dict.fromkeys(warnings))[:20],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导出未映射贸易记录的仓储分配工作表")
    parser.add_argument("--commodity", required=True, help="商品编码，如 corn")
    parser.add_argument("--year", required=True, type=int, help="贸易年份")
    parser.add_argument("--measure", choices=("quantity", "value"), default="quantity", help="数量或金额口径")
    parser.add_argument("--output", required=True, type=Path, help="输出 CSV 文件")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = export_unmapped_worklist(
        args.output,
        commodity=args.commodity,
        year=args.year,
        measure=args.measure,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
