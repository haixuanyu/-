"""Shared read helpers for report sources backed by ``material_records``.

The dashboard already owns the normalized World Bank and UN Comtrade rows.
Report adapters deliberately read that serving table instead of downloading
providers from an HTTP request or maintaining a second copy of the facts.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

from sqlmodel import Session, select

try:
    from server.material_store import MaterialRecord
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import MaterialRecord


REPORT_COMMODITIES = (
    "corn",
    "soybean",
    "crude_oil",
    "natural_gas",
    "iron_ore",
)

REPORT_COMMODITY_LABELS = {
    "corn": "玉米",
    "soybean": "大豆",
    "crude_oil": "原油",
    "natural_gas": "天然气",
    "iron_ore": "铁矿石",
}

GLOBAL_VALUES = frozenset({
    "global",
    "world",
    "world area",
    "全球",
    "世界",
    "all",
})


def record_value(record: Any, field: str, default: Any = None) -> Any:
    """Read a field from either a SQLModel row or a test/dry-run mapping."""

    if isinstance(record, dict):
        return record.get(field, default)
    return getattr(record, field, default)


def record_metadata(record: Any) -> dict[str, Any]:
    value = record_value(record, "raw_metadata", {})
    return dict(value) if isinstance(value, dict) else {}


def to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def is_global_record(record: Any) -> bool:
    metadata = record_metadata(record)
    if bool(metadata.get("isWorldTotal")) or bool(metadata.get("is_world_total")):
        return True
    candidates = (
        record_value(record, "geo_scale"),
        record_value(record, "region"),
        metadata.get("geoScope"),
        metadata.get("geo_scope"),
        metadata.get("partner"),
        metadata.get("partnerName"),
    )
    normalized = {str(item or "").strip().lower() for item in candidates if item not in (None, "")}
    return bool(normalized & GLOBAL_VALUES)


def normalize_frequency(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"m", "month", "monthly"}:
        return "monthly"
    if normalized in {"a", "annual", "annually", "year", "yearly"}:
        return "annual"
    if normalized in {"d", "day", "daily"}:
        return "daily"
    if normalized in {"w", "week", "weekly"}:
        return "weekly"
    return normalized or "unknown"


def list_material_records(
    session: Session,
    *,
    source: str,
    metric_types: Iterable[str],
    commodities: Iterable[str] | None = None,
) -> list[MaterialRecord]:
    metrics = tuple(dict.fromkeys(str(item).strip() for item in metric_types if str(item).strip()))
    if not metrics:
        return []
    statement = select(MaterialRecord).where(
        MaterialRecord.source == source,
        MaterialRecord.metric_type.in_(metrics),
    )
    selected_commodities = tuple(
        dict.fromkeys(str(item).strip() for item in (commodities or ()) if str(item).strip())
    )
    if selected_commodities:
        statement = statement.where(MaterialRecord.sub_category.in_(selected_commodities))
    statement = statement.order_by(MaterialRecord.period, MaterialRecord.id)
    return list(session.exec(statement).all())

