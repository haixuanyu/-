"""Canonical mineral facts and read APIs for imported USGS-style datasets.

The attachment SQL files are treated as data containers only.  Their DDL is
never executed; :mod:`server.mineral_import` parses rows into the additive
``mineral_facts`` table defined here.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy import Double, Index, UniqueConstraint, func, inspect
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, select

try:
    from server.material_store import get_engine, get_session
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import get_engine, get_session


# The dashboard currently has a compact, two-year mineral read window.  Keep
# older facts in the serving table for provenance/re-import compatibility, but
# do not make them part of normal catalog, summary, or record reads.
MINERAL_READ_YEARS = (2025, 2026)


class MineralFact(SQLModel, table=True):
    """One country/commodity/year mineral production and reserve observation."""

    __tablename__ = "mineral_facts"
    __table_args__ = (
        UniqueConstraint("record_key", name="uq_mineral_facts_record_key"),
        Index("idx_mineral_lookup", "commodity", "year", "country"),
        Index("idx_mineral_source", "source", "year"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    record_key: str = Field(index=True, max_length=64)
    source_record_id: Optional[str] = Field(default=None, index=True, max_length=96)
    year: int = Field(index=True)
    report_year: Optional[int] = Field(default=None, index=True)
    commodity: str = Field(index=True, max_length=160)
    country: str = Field(index=True, max_length=160)
    metric_type: str = Field(default="value", max_length=20)
    production: Optional[float] = Field(default=None, sa_type=Double)
    production_unit: Optional[str] = Field(default=None, max_length=160)
    reserves: Optional[float] = Field(default=None, sa_type=Double)
    reserves_unit: Optional[str] = Field(default=None, max_length=160)
    source: str = Field(max_length=255)
    source_type: Optional[str] = Field(default=None, max_length=60)
    source_detail: Optional[str] = Field(default=None, max_length=500)
    extraction_method: Optional[str] = Field(default=None, max_length=60)
    confidence: Optional[str] = Field(default=None, max_length=20)
    issue_note: Optional[str] = Field(default=None, max_length=500)
    source_file: Optional[str] = Field(default=None, max_length=512)
    source_created_at: Optional[datetime] = None
    source_updated_at: Optional[datetime] = None
    ingested_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


def ensure_mineral_schema(engine: Engine | None = None) -> bool:
    """Create only the additive mineral serving table, if needed."""

    target = engine or get_engine()
    existed = bool(inspect(target).has_table(MineralFact.__tablename__))
    MineralFact.__table__.create(bind=target, checkfirst=True)
    return existed


def _scalar(value):
    if isinstance(value, tuple):
        return value[0]
    try:
        return value[0]
    except (TypeError, KeyError):
        return value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _fact_payload(row: MineralFact) -> dict:
    return {
        "recordKey": row.record_key,
        "sourceRecordId": row.source_record_id,
        "year": row.year,
        "reportYear": row.report_year,
        "commodity": row.commodity,
        "country": row.country,
        "metricType": row.metric_type,
        "production": row.production,
        "productionUnit": row.production_unit,
        "reserves": row.reserves,
        "reservesUnit": row.reserves_unit,
        "source": row.source,
        "sourceType": row.source_type,
        "sourceDetail": row.source_detail,
        "extractionMethod": row.extraction_method,
        "confidence": row.confidence,
        "issueNote": row.issue_note,
        "sourceFile": row.source_file,
        "sourceCreatedAt": _iso(row.source_created_at),
        "sourceUpdatedAt": _iso(row.source_updated_at),
        "updatedAt": _iso(row.updated_at),
    }


def _normalize_country_code(value) -> str:
    """Normalize mineral source country names/codes to the map's M49 key."""
    token = str(value or "").strip()
    if not token:
        return ""
    try:
        from server.map_data import _trade_country_code
    except ImportError:  # pragma: no cover - supports direct script execution
        from map_data import _trade_country_code
    return str(_trade_country_code(token)).strip().upper()


class MineralDataService:
    """Small query service that keeps unlike mineral units separated."""

    def __init__(self, session_factory: Callable[[], Session] = get_session):
        self.session_factory = session_factory

    @staticmethod
    def _read_window_filter():
        return MineralFact.year.in_(MINERAL_READ_YEARS)

    @staticmethod
    def _read_window_payload() -> dict:
        return {
            "years": list(MINERAL_READ_YEARS),
            "label": "仅读取 2025、2026 数据年度",
        }

    def catalog(self) -> dict:
        with self.session_factory() as session:
            commodity_rows = session.exec(
                select(
                    MineralFact.commodity,
                    func.count(MineralFact.id),
                    func.min(MineralFact.year),
                    func.max(MineralFact.year),
                )
                .where(self._read_window_filter())
                .group_by(MineralFact.commodity)
                .order_by(MineralFact.commodity)
            ).all()
            source_rows = session.exec(
                select(MineralFact.source, func.count(MineralFact.id))
                .where(self._read_window_filter())
                .group_by(MineralFact.source)
                .order_by(func.count(MineralFact.id).desc())
            ).all()
            total = int(_scalar(
                session.exec(select(func.count(MineralFact.id)).where(self._read_window_filter())).one()
            ) or 0)
            available_years = [int(value) for value in session.exec(
                select(MineralFact.year)
                .where(self._read_window_filter())
                .distinct()
                .order_by(MineralFact.year.desc())
            ).all()]

        commodities = [
            {
                "id": str(name),
                "label": str(name),
                "recordCount": int(count or 0),
                "yearStart": int(year_start) if year_start is not None else None,
                "yearEnd": int(year_end) if year_end is not None else None,
            }
            for name, count, year_start, year_end in commodity_rows
        ]
        return {
            "status": "available" if total else "empty",
            "version": "mineral-facts-v2",
            "totalCount": total,
            "readWindow": self._read_window_payload(),
            "availableYears": available_years,
            "yearRange": {
                "start": MINERAL_READ_YEARS[0],
                "end": MINERAL_READ_YEARS[-1],
            },
            "commodities": commodities,
            "sources": [
                {"name": str(name), "recordCount": int(count or 0)}
                for name, count in source_rows
            ],
        }

    def summary(
        self,
        *,
        commodity: str,
        year: int | None = None,
        metric: str = "production",
        country: str | None = None,
        country_code: str | None = None,
        unit: str | None = None,
        limit: int = 20,
    ) -> dict:
        metric = str(metric or "production").strip().casefold()
        if metric not in {"production", "reserves"}:
            raise ValueError("metric must be production or reserves")
        normalized_commodity = str(commodity or "").strip().upper()
        if not normalized_commodity:
            raise ValueError("commodity is required")
        limit = max(1, min(200, int(limit)))
        value_field = MineralFact.production if metric == "production" else MineralFact.reserves
        unit_field = MineralFact.production_unit if metric == "production" else MineralFact.reserves_unit
        filters = [
            self._read_window_filter(),
            func.upper(MineralFact.commodity) == normalized_commodity,
            value_field.is_not(None),
        ]
        if country:
            filters.append(func.lower(MineralFact.country) == str(country).strip().casefold())
        if unit:
            filters.append(func.lower(unit_field) == str(unit).strip().casefold())

        with self.session_factory() as session:
            selected_year = year
            if selected_year is None:
                if country_code:
                    candidate_rows = session.exec(select(MineralFact).where(*filters)).all()
                    target_code = _normalize_country_code(country_code)
                    matching_years = [
                        int(row.year)
                        for row in candidate_rows
                        if _normalize_country_code(row.country) == target_code
                    ]
                    selected_year = max(matching_years) if matching_years else None
                else:
                    selected_year = _scalar(
                        session.exec(select(func.max(MineralFact.year)).where(*filters)).one()
                    )
            if selected_year is None:
                return {
                    "status": "empty",
                    "query": {
                        "commodity": normalized_commodity,
                        "year": year,
                        "metric": metric,
                        "country": country,
                        "countryCode": country_code,
                        "unit": unit,
                        "readWindow": self._read_window_payload(),
                    },
                    "groups": [],
                    "items": [],
                    "warnings": [],
                }
            selected_year = int(selected_year)
            rows = session.exec(
                select(MineralFact)
                .where(*filters, MineralFact.year == selected_year)
                .order_by(value_field.desc(), MineralFact.country)
            ).all()

        if country_code:
            target_code = _normalize_country_code(country_code)
            rows = [row for row in rows if _normalize_country_code(row.country) == target_code]

        grouped: dict[str, list[MineralFact]] = defaultdict(list)
        for row in rows:
            grouped[str(getattr(row, f"{metric}_unit") or "unknown")].append(row)

        groups = []
        for group_unit, group_rows in grouped.items():
            ranked = []
            for rank, row in enumerate(group_rows[:limit], start=1):
                ranked.append({
                    "rank": rank,
                    "country": row.country,
                    "value": getattr(row, metric),
                    "unit": group_unit,
                    "record": _fact_payload(row),
                })
            groups.append({
                "unit": group_unit,
                "recordCount": len(group_rows),
                "total": sum(float(getattr(row, metric)) for row in group_rows),
                "items": ranked,
            })
        groups.sort(key=lambda item: (item["unit"] == "unknown", -item["recordCount"], item["unit"]))

        warnings = []
        if len(groups) > 1:
            warnings.append("同一筛选结果包含多种单位，已按单位分组，未进行跨单位汇总。")
        if any(item["unit"].casefold() == "unknown" for item in groups):
            warnings.append("部分记录的单位为 unknown，展示数值但不建议直接横向比较。")
        return {
            "status": "available" if groups else "empty",
            "query": {
                "commodity": normalized_commodity,
                "year": selected_year,
                "metric": metric,
                "country": country,
                "countryCode": country_code,
                "unit": unit,
                "limit": limit,
                "readWindow": self._read_window_payload(),
            },
            "groups": groups,
            "items": groups[0]["items"] if groups else [],
            "warnings": warnings,
        }

    def records(
        self,
        *,
        commodity: str | None = None,
        year: int | None = None,
        country: str | None = None,
        source: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict:
        offset = max(0, int(offset))
        limit = max(1, min(500, int(limit)))
        filters = [self._read_window_filter()]
        if commodity:
            filters.append(func.upper(MineralFact.commodity) == str(commodity).strip().upper())
        if year is not None:
            filters.append(MineralFact.year == int(year))
        if country:
            filters.append(func.lower(MineralFact.country) == str(country).strip().casefold())
        if source:
            filters.append(func.lower(MineralFact.source) == str(source).strip().casefold())
        with self.session_factory() as session:
            total = int(_scalar(
                session.exec(select(func.count(MineralFact.id)).where(*filters)).one()
            ) or 0)
            rows = session.exec(
                select(MineralFact)
                .where(*filters)
                .order_by(MineralFact.year.desc(), MineralFact.commodity, MineralFact.country)
                .offset(offset)
                .limit(limit)
            ).all()
        return {
            "status": "available" if rows else "empty",
            "totalCount": total,
            "offset": offset,
            "limit": limit,
            "readWindow": self._read_window_payload(),
            "items": [_fact_payload(row) for row in rows],
        }


__all__ = [
    "MINERAL_READ_YEARS",
    "MineralDataService",
    "MineralFact",
    "ensure_mineral_schema",
]
