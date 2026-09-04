"""Validate and idempotently import BDI observations from CSV.

The command only writes ``fact_bdi``. It never invokes the report model; the
normal report scheduler will notice a new source revision on its next cycle.
"""

from __future__ import annotations

import argparse
import csv
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO, Iterable

from dotenv import load_dotenv
from sqlmodel import Session, select

from app.sources.bdi.models import BdiObservation


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV_PATH = PROJECT_ROOT / "datasources" / "bdi.template.csv"
REQUIRED_COLUMNS = ("period", "value")


class BdiImportValidationError(ValueError):
    """The complete CSV was rejected before any database write."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("；".join(errors) or "BDI CSV 校验失败")


@dataclass(frozen=True)
class BdiImportRecord:
    period: date
    value: Decimal
    source: str = "manual_import"
    source_url: str | None = None
    release_date: date | None = None


@dataclass(frozen=True)
class BdiImportStats:
    total: int
    inserted: int
    updated: int
    unchanged: int
    errors: int = 0

    @property
    def rejected(self) -> int:
        return self.errors


def _parse_date(value: object, *, label: str) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} 必须是有效日期（YYYY-MM-DD）") from exc


def _parse_value(value: object) -> Decimal:
    text = str(value or "").strip().replace(",", "")
    if not text:
        raise ValueError("value 不能为空")
    try:
        parsed = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("value 必须是数字") from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError("value 必须是非负有限数")
    if not math.isfinite(float(parsed)):
        raise ValueError("value 超出可存储的有限数范围")
    return parsed


def _reader_for(source: str | Path | IO[str]):
    if hasattr(source, "read"):
        return csv.DictReader(source), None
    handle = Path(source).open("r", encoding="utf-8-sig", newline="")
    return csv.DictReader(handle), handle


def parse_bdi_csv(source: str | Path | IO[str]) -> list[BdiImportRecord]:
    """Parse and validate the entire BDI CSV without touching a database."""

    reader, handle = _reader_for(source)
    errors: list[str] = []
    records: list[BdiImportRecord] = []
    seen_periods: set[date] = set()
    try:
        raw_fieldnames = list(reader.fieldnames or [])
        fieldnames = [str(item or "").lstrip("\ufeff").strip() for item in raw_fieldnames]
        missing = [name for name in REQUIRED_COLUMNS if name not in fieldnames]
        if missing:
            raise BdiImportValidationError([f"缺少必需列：{', '.join(missing)}"])
        if len(fieldnames) != len(set(fieldnames)):
            raise BdiImportValidationError(["CSV 表头不能包含重复列名"])
        field_map = dict(zip(raw_fieldnames, fieldnames))
        for line_number, row in enumerate(reader, start=2):
            try:
                normalized_row = {field_map[key]: value for key, value in row.items() if key in field_map}
                period = _parse_date(normalized_row.get("period"), label=f"第 {line_number} 行 period")
                if period is None:
                    raise ValueError("period 不能为空")
                if period in seen_periods:
                    raise ValueError(f"文件内重复日期：{period.isoformat()}")
                seen_periods.add(period)
                value = _parse_value(normalized_row.get("value"))
                release_date = _parse_date(normalized_row.get("release_date"), label=f"第 {line_number} 行 release_date")
                source_name = str(normalized_row.get("source") or "").strip() or "manual_import"
                source_url = str(normalized_row.get("source_url") or "").strip() or None
                records.append(BdiImportRecord(period=period, value=value, source=source_name, source_url=source_url, release_date=release_date))
            except ValueError as exc:
                errors.append(str(exc))
    finally:
        if handle is not None:
            handle.close()
    if errors:
        raise BdiImportValidationError(errors)
    return records


def _same_record(row: BdiObservation, item: BdiImportRecord) -> bool:
    return row.period == item.period and Decimal(str(row.value)) == item.value and row.source == item.source and row.source_url == item.source_url and row.release_date == item.release_date


def _import_in_session(session: Session, records: list[BdiImportRecord], *, dry_run: bool) -> BdiImportStats:
    periods = [record.period for record in records]
    existing = {row.period: row for row in session.exec(select(BdiObservation).where(BdiObservation.period.in_(periods))).all()}
    inserted = updated = unchanged = 0
    for item in records:
        current = existing.get(item.period)
        if current is None:
            inserted += 1
            if not dry_run:
                session.add(BdiObservation(period=item.period, value=item.value, source=item.source, source_url=item.source_url, release_date=item.release_date))
            continue
        if _same_record(current, item):
            unchanged += 1
            continue
        updated += 1
        if not dry_run:
            current.value = item.value
            current.source = item.source
            current.source_url = item.source_url
            current.release_date = item.release_date
            current.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.add(current)
    if not dry_run:
        session.commit()
    return BdiImportStats(total=len(records), inserted=inserted, updated=updated, unchanged=unchanged)


def import_bdi_records(records: Iterable[BdiImportRecord], *, session: Session | None = None, session_factory=None, dry_run: bool = False) -> BdiImportStats:
    """Upsert records by period; callers can inject a test Session factory."""
    items = list(records)
    if session is not None:
        return _import_in_session(session, items, dry_run=dry_run)
    if session_factory is None:
        from server.material_store import get_session
        session_factory = get_session
    with session_factory() as owned_session:
        return _import_in_session(owned_session, items, dry_run=dry_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", nargs="?", type=Path, default=DEFAULT_CSV_PATH)
    parser.add_argument("--dry-run", action="store_true", help="只校验并统计，不写数据库")
    parser.add_argument("--yes", action="store_true", help="确认执行数据库导入")
    args = parser.parse_args(argv)
    if args.dry_run and args.yes:
        parser.error("--dry-run 与 --yes 不能同时使用")
    load_dotenv(PROJECT_ROOT / ".env")
    try:
        records = parse_bdi_csv(args.csv_path)
        stats = import_bdi_records(records, dry_run=not args.yes)
    except BdiImportValidationError as exc:
        print(f"BDI CSV 校验失败：{len(exc.errors)} 个错误")
        for error in exc.errors:
            print(f"- {error}")
        return 2
    print(f"BDI 导入{'预检' if not args.yes else '完成'}：总计 {stats.total}，插入 {stats.inserted}，更新 {stats.updated}，未变化 {stats.unchanged}，错误 {stats.errors}")
    if not args.yes:
        print("这是预检；确认后使用 --yes 写入数据库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
