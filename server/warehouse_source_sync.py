"""CLI for staging external warehouse/logistics evidence.

Examples::

    python -m server.warehouse_source_sync --source-id wms \
      --warehouse-file wms-warehouses.xlsx --event-file wms-movements.csv --dry-run

    python -m server.warehouse_source_sync --source-id customs_detail \
      --source-url mysql+pymysql://readonly:***@host/db \
      --warehouse-query-file warehouse.sql --event-query-file movements.sql

The source connection is used only for SELECT/WITH statements.  The target
dashboard database is changed only after validation and when ``--dry-run`` is
omitted.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlmodel import select

try:
    from server.map_data import ensure_map_schema
    from server.material_store import MaterialRecord, get_engine, get_session
    from server.warehouse_sources import (
        WarehouseSourceError,
        fetch_mysql_source_rows,
        material_logistics_evidence_rows,
        promote_confirmed_source_warehouses,
        review_source_warehouses,
        stage_source_records,
    )
    from server.warehouse_import import load_table
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import ensure_map_schema
    from material_store import MaterialRecord, get_engine, get_session
    from warehouse_sources import WarehouseSourceError, fetch_mysql_source_rows, material_logistics_evidence_rows, promote_confirmed_source_warehouses, review_source_warehouses, stage_source_records
    from warehouse_import import load_table


def _query_file(path: Path | None) -> str | None:
    if path is None:
        return None
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise WarehouseSourceError(f"找不到查询文件：{resolved}")
    query = resolved.read_text(encoding="utf-8-sig")
    return query if query.strip() else None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="暂存外部仓库主数据与物流事件证据")
    parser.add_argument("--source-id", required=True, help="来源标识，如 wms、erp、customs_detail")
    parser.add_argument("--warehouse-file", type=Path, help="仓库来源 CSV/XLSX/XLSM 文件")
    parser.add_argument("--event-file", type=Path, help="物流事件 CSV/XLSX/XLSM 文件")
    parser.add_argument("--warehouse-sheet", help="仓库来源工作表名称")
    parser.add_argument("--event-sheet", help="物流事件工作表名称")
    parser.add_argument("--source-url", help="外部只读数据库连接 URL")
    parser.add_argument("--warehouse-query", help="外部数据库仓库 SELECT/WITH 查询")
    parser.add_argument("--event-query", help="外部数据库物流事件 SELECT/WITH 查询")
    parser.add_argument("--warehouse-query-file", type=Path, help="外部数据库仓库查询文件")
    parser.add_argument("--event-query-file", type=Path, help="外部数据库物流事件查询文件")
    parser.add_argument("--dry-run", action="store_true", help="只校验并统计，不写入目标数据库")
    parser.add_argument("--promote-confirmed", action="store_true", help="将已确认且坐标可用的来源仓库写入正式主数据")
    parser.add_argument("--confirm-external-ids", help="逗号分隔的来源仓库 external_id，标记为 confirmed")
    parser.add_argument("--reject-external-ids", help="逗号分隔的来源仓库 external_id，标记为 rejected")
    parser.add_argument("--reviewer", help="来源仓库审核人")
    parser.add_argument("--customs-evidence", action="store_true", help="从 material_records.raw_metadata.logisticsEvidence 暂存海关凭证")
    parser.add_argument("--commodity", help="--customs-evidence 可选的商品筛选")
    parser.add_argument("--year", type=int, help="--customs-evidence 可选的年份筛选")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.confirm_external_ids and args.reject_external_ids:
            raise WarehouseSourceError("不能同时确认和拒绝来源仓库")
        if args.confirm_external_ids or args.reject_external_ids:
            ensure_map_schema(get_engine())
            ids = (args.confirm_external_ids or args.reject_external_ids or "").split(",")
            result = review_source_warehouses(
                ids,
                source_id=args.source_id,
                status="confirmed" if args.confirm_external_ids else "rejected",
                reviewer=args.reviewer or "cli",
                session_factory=get_session,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 0
        if args.promote_confirmed:
            ensure_map_schema(get_engine())
            result = promote_confirmed_source_warehouses(
                source_id=args.source_id,
                session_factory=get_session,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, ensure_ascii=False, default=str))
            return 0
        warehouse_query = args.warehouse_query or _query_file(args.warehouse_query_file)
        event_query = args.event_query or _query_file(args.event_query_file)
        warehouse_rows = load_table(args.warehouse_file, sheet_name=args.warehouse_sheet) if args.warehouse_file else []
        event_rows = load_table(args.event_file, sheet_name=args.event_sheet) if args.event_file else []
        if args.customs_evidence:
            with get_session() as session:
                statement = select(MaterialRecord)
                if args.commodity:
                    statement = statement.where(MaterialRecord.sub_category == args.commodity)
                if args.year is not None:
                    from datetime import datetime
                    statement = statement.where(
                        MaterialRecord.period >= datetime(args.year, 1, 1),
                        MaterialRecord.period < datetime(args.year + 1, 1, 1),
                    )
                event_rows.extend(material_logistics_evidence_rows(session.exec(statement).all(), source_id=args.source_id))
        if args.source_url:
            source_warehouses, source_events = fetch_mysql_source_rows(
                args.source_url,
                warehouse_query=warehouse_query,
                event_query=event_query,
            )
            warehouse_rows.extend(source_warehouses)
            event_rows.extend(source_events)
        elif warehouse_query or event_query:
            raise WarehouseSourceError("提供查询语句时必须同时提供 --source-url")
        # ``--customs-evidence`` is a valid read-only source even when the
        # selected material records contain no per-declaration logistics
        # envelope.  Return a zero-row staging report so the operator can see
        # that the source was checked, instead of treating the absence of
        # evidence as a missing command argument.
        if not warehouse_rows and not event_rows and not args.customs_evidence:
            raise WarehouseSourceError("至少提供仓库来源文件、物流事件文件或只读数据库查询")
        # Ensure the additive target tables exist before staging.  The source
        # database, if any, is never passed to this initializer.
        ensure_map_schema(get_engine())
        stats = stage_source_records(
            warehouse_rows,
            event_rows,
            source_id=args.source_id,
            session_factory=get_session,
            dry_run=args.dry_run,
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(f"来源暂存失败：{exc}") from None
    print(json.dumps(stats.as_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
