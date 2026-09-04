"""Minimal database runtime used by the dashboard and backfill command."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from sqlalchemy import JSON, Double, Index, UniqueConstraint, func, inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, create_engine, select

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

PROJECT_ROOT = resource_root()
load_dotenv(PROJECT_ROOT / ".env")


class ConfigurationError(RuntimeError):
    """Required local configuration is missing."""


def require_database_url() -> str:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise ConfigurationError(
            "未检测到 DATABASE_URL。请在项目根目录 .env 中配置 MySQL 连接。"
        )
    return database_url


def _mysql_pool_options() -> dict[str, int]:
    def bounded(name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
        except (TypeError, ValueError):
            return default

    return {
        "pool_size": bounded("DATABASE_POOL_SIZE", 5, 1, 20),
        "max_overflow": bounded("DATABASE_MAX_OVERFLOW", 5, 0, 20),
        "pool_timeout": bounded("DATABASE_POOL_TIMEOUT_SECONDS", 10, 1, 120),
    }


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the process-local SQLAlchemy engine."""
    connect_args = {}
    engine_options = {
        "echo": False,
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "connect_args": connect_args,
    }
    database_url = require_database_url()
    if database_url.lower().startswith(("mysql://", "mysql+")):
        try:
            connect_timeout = max(1, min(30, int(os.getenv("DATABASE_CONNECT_TIMEOUT", "3"))))
        except (TypeError, ValueError):
            connect_timeout = 3
        connect_args = {"connect_timeout": connect_timeout}
        engine_options.update(_mysql_pool_options())
    engine_options["connect_args"] = connect_args
    return create_engine(database_url, **engine_options)


def get_session() -> Session:
    """Create a session bound to the configured dashboard database."""
    return Session(get_engine())


def _utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _utc_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class MaterialRecord(SQLModel, table=True):
    __tablename__ = "material_records"
    __table_args__ = (
        Index("idx_dashboard_lookup", "sub_category", "metric_type", "period"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    record_id: str = Field(index=True, unique=True)
    category: Optional[str] = None
    sub_category: Optional[str] = Field(default=None, index=True)
    region: Optional[str] = None
    metric_type: Optional[str] = None
    value: Optional[float] = None
    unit: Optional[str] = None
    period: Optional[datetime] = Field(default=None, index=True)
    source: Optional[str] = None
    source_url: Optional[str] = None
    confidence: Optional[str] = None
    geo_scale: Optional[str] = None
    mom_change: Optional[float] = None
    yoy_change: Optional[float] = None
    fetched_at: Optional[datetime] = None
    raw_metadata: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    geo_ref: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class MaterialImportBatch(SQLModel, table=True):
    """Auditable envelope for staged material-record imports.

    ``material_records`` remains the serving table for backwards
    compatibility.  The batch tables provide the missing provenance and
    rollback boundary around source-window repairs without requiring callers
    to trust an opaque direct upsert.
    """

    __tablename__ = "material_import_batches"
    __table_args__ = (
        UniqueConstraint("source", "file_hash", name="uq_material_import_source_hash"),
        Index("idx_material_import_batch_status", "status"),
        Index("idx_material_import_batch_source", "source", "created_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: str = Field(index=True, unique=True, max_length=128)
    source: str = Field(max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    release_date: Optional[str] = Field(default=None, max_length=32)
    file_hash: Optional[str] = Field(default=None, max_length=128)
    parser_version: str = Field(default="unknown", max_length=64)
    definition_version: str = Field(default="unknown", max_length=64)
    geo_scope: Optional[str] = Field(default=None, max_length=128)
    time_basis: Optional[str] = Field(default=None, max_length=64)
    coverage_start: Optional[datetime] = None
    coverage_end: Optional[datetime] = None
    status: str = Field(default="staged", index=True, max_length=32)
    record_count: int = 0
    inserted_count: int = 0
    updated_count: int = 0
    deleted_count: int = 0
    validation_report: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    replacement_scope: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    activated_at: Optional[datetime] = None
    rolled_back_at: Optional[datetime] = None


class MaterialRecordStage(SQLModel, table=True):
    """Normalized records waiting for a material import batch promotion."""

    __tablename__ = "material_record_stage"
    __table_args__ = (
        UniqueConstraint("batch_id", "record_id", name="uq_material_stage_record"),
        UniqueConstraint("batch_id", "natural_key_hash", name="uq_material_stage_natural_key"),
        Index("idx_material_stage_batch", "batch_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: str = Field(index=True, max_length=128)
    record_id: str = Field(index=True, max_length=255)
    natural_key_hash: str = Field(max_length=64)
    record_hash: str = Field(max_length=64)
    payload: dict[str, Any] = Field(sa_type=JSON)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class MaterialRecordRevision(SQLModel, table=True):
    """Before/after snapshots used to reverse a promoted import batch."""

    __tablename__ = "material_record_revisions"
    __table_args__ = (
        Index("idx_material_revision_batch", "batch_id"),
        Index("idx_material_revision_record", "record_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: str = Field(index=True, max_length=128)
    record_id: str = Field(index=True, max_length=255)
    operation: str = Field(max_length=16)
    before_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    after_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    created_at: datetime = Field(default_factory=datetime.utcnow)


def ensure_material_import_schema(engine: Engine | None = None) -> bool:
    """Create the import/revision tables without touching serving data."""

    target = engine or get_engine()
    existed = bool(inspect(target).has_table(MaterialImportBatch.__tablename__))
    for model in (MaterialImportBatch, MaterialRecordStage, MaterialRecordRevision):
        model.__table__.create(bind=target, checkfirst=True)
    return existed


class DashboardChartSummary(SQLModel, table=True):
    """Persisted, render-ready dashboard payload for one data window.

    The raw ``material_records`` table remains the source of truth.  This
    table deliberately stores only the compact chart payload used by the
    dashboard, so a service restart never needs to rebuild charts before the
    first paint.  ``schema_version`` makes an algorithm/payload change a
    safe cache miss instead of serving an incompatible old response.
    """

    __tablename__ = "dashboard_chart_summaries"
    __table_args__ = (
        UniqueConstraint(
            "commodity",
            "year",
            "period",
            "schema_version",
            name="uq_dashboard_chart_summary_window",
        ),
        Index("idx_dashboard_chart_summary_revision", "schema_version", "generated_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    commodity: str = Field(index=True, max_length=64)
    year: int = Field(index=True)
    period: str = Field(index=True, max_length=16)
    schema_version: str = Field(index=True, max_length=64)
    payload: dict[str, Any] = Field(sa_type=JSON)
    generated_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    record_watermark: Optional[datetime] = None


class DashboardChartBundle(SQLModel, table=True):
    """Persisted render summaries for every year in one commodity window.

    A bundle is deliberately separate from ``DashboardChartSummary``.  The
    legacy table has an integer year contract which is still consumed by the
    old endpoint; keeping the all-years payload in its own row lets both
    contracts coexist during rolling deployments and makes the bundle
    publication a single atomic database write.
    """

    __tablename__ = "dashboard_chart_bundles"
    __table_args__ = (
        UniqueConstraint(
            "commodity",
            "period",
            "scope_key",
            "schema_version",
            name="uq_dashboard_chart_bundle_window",
        ),
        Index("idx_dashboard_chart_bundle_revision", "schema_version", "generated_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    commodity: str = Field(index=True, max_length=64)
    period: str = Field(index=True, max_length=16)
    scope_key: str = Field(default="", index=True, max_length=32)
    schema_version: str = Field(index=True, max_length=64)
    payload: dict[str, Any] = Field(sa_type=JSON)
    generated_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    record_watermark: Optional[datetime] = None


class DashboardChartSummaryRevision(SQLModel, table=True):
    """Before/after snapshots for one render-summary publication batch."""

    __tablename__ = "dashboard_chart_summary_revisions"
    __table_args__ = (
        UniqueConstraint(
            "batch_id",
            "commodity",
            "year",
            "period",
            "schema_version",
            name="uq_dashboard_chart_summary_revision_batch_window",
        ),
        Index("idx_dashboard_chart_summary_revision_batch", "batch_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: str = Field(index=True, max_length=128)
    commodity: str = Field(index=True, max_length=64)
    year: int = Field(index=True)
    period: str = Field(index=True, max_length=16)
    schema_version: str = Field(index=True, max_length=64)
    operation: str = Field(max_length=16)
    before_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    before_generated_at: Optional[datetime] = None
    before_record_watermark: Optional[datetime] = None
    after_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    after_generated_at: Optional[datetime] = None
    after_record_watermark: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


def _migrate_dashboard_summary_column_lengths(target: Engine, inspector=None) -> None:
    """Keep MySQL summary unique keys below InnoDB's 3072-byte limit."""
    if str(target.dialect.name).lower() not in {"mysql", "mariadb"}:
        return
    inspector = inspector or inspect(target)
    table_lengths = {
        DashboardChartSummary.__tablename__: {
            "commodity": 64,
            "period": 16,
            "schema_version": 64,
        },
        DashboardChartSummaryRevision.__tablename__: {
            "batch_id": 128,
            "commodity": 64,
            "period": 16,
            "schema_version": 64,
        },
        DashboardChartBundle.__tablename__: {
            "commodity": 64,
            "period": 16,
            "scope_key": 32,
            "schema_version": 64,
        },
    }
    alterations: list[tuple[str, str, int, bool]] = []
    for table_name, lengths in table_lengths.items():
        if not inspector.has_table(table_name):
            continue
        columns = {
            str(item.get("name")): item
            for item in inspector.get_columns(table_name)
            if item.get("name")
        }
        for column_name, maximum in lengths.items():
            column = columns.get(column_name)
            if not column:
                continue
            current_length = getattr(column.get("type"), "length", None)
            if current_length is None or int(current_length) > maximum:
                alterations.append((table_name, column_name, maximum, bool(column.get("nullable"))))
    if not alterations:
        return
    with target.begin() as connection:
        for table_name, column_name, maximum, nullable in alterations:
            # Names and lengths come exclusively from the constants above;
            # quoting still keeps the migration safe for reserved words.
            connection.execute(text(
                f"ALTER TABLE `{table_name}` MODIFY COLUMN `{column_name}` "
                f"VARCHAR({maximum}) {'NULL' if nullable else 'NOT NULL'}"
            ))


def ensure_dashboard_summary_schema(engine: Engine | None = None) -> bool:
    """Create the dashboard summary table if it is not present.

    This is intentionally idempotent and only touches the dedicated summary
    table.  It is safe to call during application startup and from the
    standalone summary rebuild command.
    """
    target = engine or get_engine()
    inspector = inspect(target)
    existed = bool(inspector.has_table(DashboardChartSummary.__tablename__))
    _migrate_dashboard_summary_column_lengths(target, inspector)
    for model in (DashboardChartSummary, DashboardChartBundle, DashboardChartSummaryRevision):
        model.__table__.create(bind=target, checkfirst=True)

    # ``Table.create(checkfirst=True)`` intentionally does not reconcile
    # indexes when a table was created by an older deployment.  Re-check the
    # dedicated indexes so an interrupted/manual migration still converges to
    # the lookup contract on the next startup.
    try:
        inspector = inspect(target)
        existing_names = {
            str(item.get("name"))
            for item in inspector.get_indexes(DashboardChartSummary.__tablename__)
            if item.get("name")
        }
        existing_names.update(
            str(item.get("name"))
            for item in inspector.get_unique_constraints(DashboardChartSummary.__tablename__)
            if item.get("name")
        )
        for index in DashboardChartSummary.__table__.indexes:
            if index.name and index.name not in existing_names:
                index.create(bind=target, checkfirst=True)
        unique_name = "uq_dashboard_chart_summary_window"
        if unique_name not in existing_names:
            Index(
                unique_name,
                DashboardChartSummary.commodity,
                DashboardChartSummary.year,
                DashboardChartSummary.period,
                DashboardChartSummary.schema_version,
                unique=True,
            ).create(bind=target, checkfirst=True)
        bundle_existing_names = {
            str(item.get("name"))
            for item in inspect(target).get_indexes(DashboardChartBundle.__tablename__)
            if item.get("name")
        }
        bundle_existing_names.update(
            str(item.get("name"))
            for item in inspect(target).get_unique_constraints(DashboardChartBundle.__tablename__)
            if item.get("name")
        )
        for index in DashboardChartBundle.__table__.indexes:
            if index.name and index.name not in bundle_existing_names:
                index.create(bind=target, checkfirst=True)
        bundle_unique_name = "uq_dashboard_chart_bundle_window"
        if bundle_unique_name not in bundle_existing_names:
            Index(
                bundle_unique_name,
                DashboardChartBundle.commodity,
                DashboardChartBundle.period,
                DashboardChartBundle.scope_key,
                DashboardChartBundle.schema_version,
                unique=True,
            ).create(bind=target, checkfirst=True)
    except Exception:
        # Schema checks are best-effort at startup; callers retain the raw
        # fallback when a managed database user cannot alter indexes.
        if not existed:
            raise
    return not existed


def load_dashboard_chart_summary(
    *,
    commodity: str,
    year: int,
    period: str,
    schema_version: str,
) -> dict[str, Any] | None:
    """Read one persisted render summary without touching raw records."""
    try:
        with get_session() as session:
            row = session.exec(
                select(DashboardChartSummary).where(
                    DashboardChartSummary.commodity == commodity,
                    DashboardChartSummary.year == int(year),
                    DashboardChartSummary.period == period,
                    DashboardChartSummary.schema_version == schema_version,
                )
            ).first()
            if row is None:
                return None
            return {
                "commodity": row.commodity,
                "year": row.year,
                "period": row.period,
                "schema_version": row.schema_version,
                "payload": dict(row.payload or {}),
                "generated_at": _utc_aware(row.generated_at),
                "record_watermark": _utc_aware(row.record_watermark),
            }
    except Exception:
        # Summary storage is an optimisation.  A missing/unavailable table
        # must leave the existing raw-record fallback usable.
        return None


def load_dashboard_chart_bundle(
    *,
    commodity: str,
    period: str,
    scope: str | None = None,
    schema_version: str,
) -> dict[str, Any] | None:
    """Read one persisted all-years render bundle without touching records."""
    try:
        with get_session() as session:
            row = session.exec(
                select(DashboardChartBundle).where(
                    DashboardChartBundle.commodity == str(commodity),
                    DashboardChartBundle.period == str(period),
                    DashboardChartBundle.scope_key == str(scope or ""),
                    DashboardChartBundle.schema_version == str(schema_version),
                )
            ).first()
            if row is None:
                return None
            return {
                "commodity": row.commodity,
                "period": row.period,
                "scope": row.scope_key or None,
                "schema_version": row.schema_version,
                "payload": dict(row.payload or {}),
                "generated_at": _utc_aware(row.generated_at),
                "record_watermark": _utc_aware(row.record_watermark),
            }
    except Exception:
        # Bundle storage is an optimisation; callers retain the local/raw
        # fallback when the optional table is unavailable.
        return None


def upsert_dashboard_chart_bundles(rows: list[dict[str, Any]]) -> int:
    """Atomically publish complete bundle rows, preserving old rows on error."""
    if not rows:
        return 0
    ensure_dashboard_summary_schema()
    with get_session() as session:
        candidate_keys: set[tuple[str, str, str, str]] = set()
        for item in rows:
            key = (
                str(item["commodity"]),
                str(item["period"]),
                str(item.get("scope_key") or item.get("scope") or ""),
                str(item["schema_version"]),
            )
            if key in candidate_keys:
                raise ValueError(f"图表 bundle 发布批次存在重复窗口：{key}")
            candidate_keys.add(key)
        existing_rows = session.exec(
            select(DashboardChartBundle).where(
                DashboardChartBundle.schema_version.in_({key[3] for key in candidate_keys}),
            )
        ).all()
        existing = {
            (row.commodity, row.period, row.scope_key or "", row.schema_version): row
            for row in existing_rows
        }
        count = 0
        for item in rows:
            key = (
                str(item["commodity"]),
                str(item["period"]),
                str(item.get("scope_key") or item.get("scope") or ""),
                str(item["schema_version"]),
            )
            generated_at = _utc_naive(item.get("generated_at")) or datetime.utcnow()
            values = {
                "commodity": key[0],
                "period": key[1],
                "scope_key": key[2],
                "schema_version": key[3],
                "payload": dict(item.get("payload") or {}),
                "generated_at": generated_at,
                "record_watermark": _utc_naive(item.get("record_watermark")),
            }
            target = existing.get(key)
            if target is None:
                target = DashboardChartBundle(**values)
                session.add(target)
                existing[key] = target
            else:
                for field, value in values.items():
                    setattr(target, field, value)
            count += 1
        session.commit()
        return count


def dashboard_summary_revision(schema_version: str) -> datetime | None:
    """Return the newest summary timestamp for cheap cache invalidation."""
    try:
        with get_session() as session:
            value = session.exec(
                select(func.max(DashboardChartSummary.generated_at)).where(
                    DashboardChartSummary.schema_version == schema_version,
                )
            ).one()
            return _utc_aware(value)
    except Exception:
        return None


def dashboard_bundle_revision(schema_version: str) -> datetime | None:
    """Return the newest published bundle timestamp for cache invalidation."""
    try:
        with get_session() as session:
            value = session.exec(
                select(func.max(DashboardChartBundle.generated_at)).where(
                    DashboardChartBundle.schema_version == schema_version,
                )
            ).one()
            return _utc_aware(value)
    except Exception:
        return None


def upsert_dashboard_chart_summaries(
    rows: list[dict[str, Any]],
    *,
    batch_id: str | None = None,
) -> int:
    """Atomically replace summary windows and optionally snapshot the before-image."""
    if not rows:
        return 0
    ensure_dashboard_summary_schema()
    with get_session() as session:
        schema_versions = {str(row.get("schema_version") or "") for row in rows}
        candidate_keys: set[tuple[str, int, str, str]] = set()
        for item in rows:
            candidate_key = (
                str(item["commodity"]),
                int(item["year"]),
                str(item["period"]),
                str(item["schema_version"]),
            )
            if candidate_key in candidate_keys:
                raise ValueError(f"摘要发布批次存在重复窗口：{candidate_key}")
            candidate_keys.add(candidate_key)
        existing_rows = session.exec(
            select(DashboardChartSummary).where(
                DashboardChartSummary.schema_version.in_(schema_versions),
            )
        ).all()
        existing = {
            (row.commodity, int(row.year), row.period, row.schema_version): row
            for row in existing_rows
        }
        revisions: dict[tuple[str, int, str, str], DashboardChartSummaryRevision] = {}
        if batch_id:
            revisions = {
                (row.commodity, int(row.year), row.period, row.schema_version): row
                for row in session.exec(
                    select(DashboardChartSummaryRevision).where(
                        DashboardChartSummaryRevision.batch_id == str(batch_id),
                    )
                ).all()
            }
        count = 0
        for item in rows:
            key = (
                str(item["commodity"]),
                int(item["year"]),
                str(item["period"]),
                str(item["schema_version"]),
            )
            generated_at = _utc_naive(item.get("generated_at")) or datetime.utcnow()
            values = {
                "commodity": key[0],
                "year": key[1],
                "period": key[2],
                "schema_version": key[3],
                "payload": dict(item.get("payload") or {}),
                "generated_at": generated_at,
                "record_watermark": _utc_naive(item.get("record_watermark")),
            }
            target = existing.get(key)
            if batch_id:
                revision = revisions.get(key)
                if revision is None:
                    session.add(DashboardChartSummaryRevision(
                        batch_id=str(batch_id),
                        commodity=key[0],
                        year=key[1],
                        period=key[2],
                        schema_version=key[3],
                        operation="insert" if target is None else "update",
                        before_payload=dict(target.payload or {}) if target is not None else None,
                        before_generated_at=_utc_naive(target.generated_at) if target is not None else None,
                        before_record_watermark=_utc_naive(target.record_watermark) if target is not None else None,
                        after_payload=dict(values["payload"]),
                        after_generated_at=generated_at,
                        after_record_watermark=values["record_watermark"],
                    ))
                elif (
                    revision.after_payload != values["payload"]
                    or _utc_naive(revision.after_generated_at) != generated_at
                    or _utc_naive(revision.after_record_watermark) != values["record_watermark"]
                ):
                    raise ValueError(f"摘要批次内容与已存在快照不一致：{batch_id}/{key}")
            if target is None:
                target = DashboardChartSummary(**values)
                session.add(target)
                existing[key] = target
            else:
                for field, value in values.items():
                    setattr(target, field, value)
            count += 1
        session.commit()
        return count


def dashboard_summary_health_check(
    rows: list[dict[str, Any]],
    *,
    expected_chart_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Verify that every candidate summary is durably readable and renderable."""
    expected = {str(item).upper() for item in (expected_chart_ids or [])}
    issues: list[dict[str, Any]] = []
    checked = 0
    try:
        with get_session() as session:
            for item in rows:
                key = (
                    str(item["commodity"]),
                    int(item["year"]),
                    str(item["period"]),
                    str(item["schema_version"]),
                )
                current = session.exec(
                    select(DashboardChartSummary).where(
                        DashboardChartSummary.commodity == key[0],
                        DashboardChartSummary.year == key[1],
                        DashboardChartSummary.period == key[2],
                        DashboardChartSummary.schema_version == key[3],
                    )
                ).first()
                checked += 1
                if current is None:
                    issues.append({"key": key, "code": "SUMMARY_MISSING"})
                    continue
                if dict(current.payload or {}) != dict(item.get("payload") or {}):
                    issues.append({"key": key, "code": "SUMMARY_PAYLOAD_MISMATCH"})
                    continue
                charts = current.payload.get("charts") if isinstance(current.payload, dict) else None
                if not isinstance(charts, dict):
                    issues.append({"key": key, "code": "SUMMARY_CHARTS_MISSING"})
                    continue
                missing = sorted(expected - {str(chart_id).upper() for chart_id in charts})
                if missing:
                    issues.append({"key": key, "code": "SUMMARY_CHART_IDS_MISSING", "chartIds": missing})
    except Exception as exc:
        return {
            "valid": False,
            "checked": checked,
            "issues": [{"code": "SUMMARY_HEALTH_CHECK_ERROR", "message": f"{type(exc).__name__}: {exc}"}],
        }
    return {"valid": not issues and checked == len(rows), "checked": checked, "issues": issues[:200]}


def rollback_dashboard_summary_batch(batch_id: str) -> dict[str, Any]:
    """Restore or remove the exact summary windows changed by a publication batch."""
    ensure_dashboard_summary_schema()
    with get_session() as session:
        revisions = session.exec(
            select(DashboardChartSummaryRevision).where(
                DashboardChartSummaryRevision.batch_id == str(batch_id),
            )
        ).all()
        if not revisions:
            return {"batchId": str(batch_id), "status": "not_found", "idempotent": True}
        restored = removed = unchanged = 0

        def current_matches(
            current: DashboardChartSummary | None,
            payload: dict[str, Any] | None,
            generated_at: datetime | None,
            record_watermark: datetime | None,
        ) -> bool:
            return current is not None and dict(current.payload or {}) == dict(payload or {}) and _utc_naive(current.generated_at) == _utc_naive(generated_at) and _utc_naive(current.record_watermark) == _utc_naive(record_watermark)

        for revision in revisions:
            current = session.exec(
                select(DashboardChartSummary).where(
                    DashboardChartSummary.commodity == revision.commodity,
                    DashboardChartSummary.year == revision.year,
                    DashboardChartSummary.period == revision.period,
                    DashboardChartSummary.schema_version == revision.schema_version,
                )
            ).first()
            before_exists = revision.before_payload is not None
            if before_exists:
                if current_matches(current, revision.before_payload, revision.before_generated_at, revision.before_record_watermark):
                    unchanged += 1
                    continue
                if current is not None and not current_matches(current, revision.after_payload, revision.after_generated_at, revision.after_record_watermark):
                    raise RuntimeError(f"摘要回滚冲突：{batch_id}/{revision.commodity}/{revision.year}/{revision.period}")
                if current is None:
                    current = DashboardChartSummary(
                        commodity=revision.commodity,
                        year=revision.year,
                        period=revision.period,
                        schema_version=revision.schema_version,
                        payload=dict(revision.before_payload or {}),
                        generated_at=_utc_naive(revision.before_generated_at) or datetime.utcnow(),
                        record_watermark=_utc_naive(revision.before_record_watermark),
                    )
                    session.add(current)
                else:
                    current.payload = dict(revision.before_payload or {})
                    current.generated_at = _utc_naive(revision.before_generated_at) or datetime.utcnow()
                    current.record_watermark = _utc_naive(revision.before_record_watermark)
                    session.add(current)
                restored += 1
            else:
                if current is None:
                    unchanged += 1
                    continue
                if not current_matches(current, revision.after_payload, revision.after_generated_at, revision.after_record_watermark):
                    raise RuntimeError(f"摘要删除回滚冲突：{batch_id}/{revision.commodity}/{revision.year}/{revision.period}")
                session.delete(current)
                removed += 1
        session.commit()
        return {
            "batchId": str(batch_id),
            "status": "rolled_back",
            "revisionCount": len(revisions),
            "restored": restored,
            "removed": removed,
            "unchanged": unchanged,
            "idempotent": restored == 0 and removed == 0,
        }


class WarehouseLocation(SQLModel, table=True):
    """Canonical warehouse master data used by map route endpoints.

    Warehouse identifiers are deliberately separate from the country-level
    coordinates used by the Comtrade projection.  This lets a route point at
    a real operational facility without changing the source trade record.
    """

    __tablename__ = "warehouse_locations"
    __table_args__ = (
        Index("idx_warehouse_active_country", "active", "country_code"),
        Index("idx_warehouse_province", "country_code", "province_code"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    warehouse_id: str = Field(index=True, unique=True)
    name: str
    longitude: float
    latitude: float
    country_code: str = Field(default="156", index=True)
    province_code: Optional[str] = None
    province: Optional[str] = None
    city: Optional[str] = None
    category: str = Field(default="仓储节点")
    active: bool = Field(default=True, index=True)
    source: Optional[str] = None
    updated_at: Optional[datetime] = None


class TradeWarehouseAllocation(SQLModel, table=True):
    """A validated allocation of one normalized trade row to a warehouse."""

    __tablename__ = "trade_warehouse_allocations"
    __table_args__ = (
        UniqueConstraint(
            "source_record_id",
            "warehouse_id",
            name="uq_trade_warehouse_source_facility",
        ),
        Index("idx_trade_warehouse_source", "source_record_id"),
        Index("idx_trade_warehouse_facility", "warehouse_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source_record_id: str = Field(index=True)
    warehouse_id: str = Field(index=True)
    allocated_quantity: float = Field(sa_type=Double)
    unit: str
    source: Optional[str] = None
    updated_at: Optional[datetime] = None

    # Provenance is optional for backwards compatibility with the original
    # manually-maintained allocation sheet.  New allocations promoted from a
    # reviewed match candidate carry the evidence and review envelope here so
    # a route can always be traced back to the source that justified it.
    match_method: Optional[str] = None
    confidence: Optional[float] = None
    evidence_ids: Optional[list[str]] = Field(default=None, sa_type=JSON)
    review_status: Optional[str] = Field(default="approved", index=True)
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None


class WarehouseSourceRecord(SQLModel, table=True):
    """An idempotently staged warehouse record from an external source.

    This is deliberately not the canonical warehouse master.  A source can
    report a facility, address or coordinate without proving that it is the
    business warehouse used by a particular trade row.  Operators promote a
    reviewed record into :class:`WarehouseLocation` through the normal import
    workflow.
    """

    __tablename__ = "warehouse_source_records"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_warehouse_source_external"),
        Index("idx_warehouse_source_status", "status"),
        Index("idx_warehouse_source_warehouse", "warehouse_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str = Field(index=True)
    external_id: str = Field(index=True)
    warehouse_id: Optional[str] = Field(default=None, index=True)
    name: Optional[str] = None
    address: Optional[str] = None
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    normalized_longitude: Optional[float] = None
    normalized_latitude: Optional[float] = None
    coordinate_system: str = Field(default="EPSG:4326")
    country_code: Optional[str] = None
    province_code: Optional[str] = None
    province: Optional[str] = None
    city: Optional[str] = None
    category: Optional[str] = None
    active: Optional[bool] = None
    source_url: Optional[str] = Field(default=None, max_length=1024)
    fetched_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    content_hash: Optional[str] = None
    status: str = Field(default="candidate", index=True)
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class TradeLogisticsEvent(SQLModel, table=True):
    """A shipment/declaration/receipt fact used to explain a match.

    ``source_record_id`` is optional because a detailed source may not expose
    the dashboard's aggregated ``material_records.record_id``.  The matcher
    only bridges such rows when commodity, period, direction, partner and unit
    form a unique deterministic match; it never guesses by distance alone.
    """

    __tablename__ = "trade_logistics_events"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_trade_logistics_source_external"),
        Index("idx_trade_logistics_record", "source_record_id"),
        Index("idx_trade_logistics_warehouse", "warehouse_id"),
        Index("idx_trade_logistics_event_time", "event_time"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str = Field(index=True)
    external_id: str = Field(index=True)
    source_record_id: Optional[str] = Field(default=None, index=True)
    document_type: Optional[str] = None
    document_id: Optional[str] = None
    flow: Optional[str] = Field(default=None, index=True)
    commodity: Optional[str] = Field(default=None, index=True)
    hs_code: Optional[str] = None
    foreign_country_code: Optional[str] = None
    foreign_country_name: Optional[str] = None
    warehouse_id: Optional[str] = Field(default=None, index=True)
    external_warehouse_ref: Optional[str] = None
    amount: Optional[float] = Field(default=None, sa_type=Double)
    unit: Optional[str] = None
    measure_type: Optional[str] = None
    event_time: Optional[datetime] = Field(default=None, index=True)
    domestic_location: Optional[str] = None
    customs_district: Optional[str] = None
    port_code: Optional[str] = None
    transport_mode: Optional[str] = None
    source_url: Optional[str] = Field(default=None, max_length=1024)
    evidence_hash: Optional[str] = None
    fetched_at: Optional[datetime] = None
    status: str = Field(default="staged", index=True)
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class TradeWarehouseMatchCandidate(SQLModel, table=True):
    """A reviewable, evidence-backed warehouse match proposal."""

    __tablename__ = "trade_warehouse_match_candidates"
    __table_args__ = (
        UniqueConstraint(
            "source_record_id",
            "warehouse_id",
            "unit",
            "match_method",
            name="uq_trade_warehouse_match_candidate",
        ),
        Index("idx_trade_match_review", "review_status"),
        Index("idx_trade_match_record", "source_record_id"),
        Index("idx_trade_match_warehouse", "warehouse_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # Keep the composite unique key below the 3072-byte InnoDB limit when the
    # database uses utf8mb4.  These lengths match SQL/warehouses.sql.
    source_record_id: str = Field(index=True, max_length=255)
    warehouse_id: str = Field(index=True, max_length=128)
    suggested_amount: float = Field(sa_type=Double)
    unit: str = Field(max_length=64)
    measure_type: str = Field(max_length=32)
    match_method: str = Field(max_length=128)
    confidence: float
    evidence_ids: list[str] = Field(default_factory=list, sa_type=JSON)
    explanation: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    review_status: str = Field(default="pending", index=True)
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class UNLocodeLocation(SQLModel, table=True):
    """A release-pinned UN/LOCODE location master row.

    UN/LOCODE identifies trade and transport locations (ports, airports,
    rail/road hubs and inland clearance depots).  It is intentionally kept
    separate from ``WarehouseLocation``: a public location code proves where
    a city or port is, but it does not prove that a particular trade record
    was received by an operational warehouse.
    """

    __tablename__ = "unlocode_locations"
    __table_args__ = (
        UniqueConstraint("locode", name="uq_unlocode_locations_locode"),
        Index("idx_unlocode_country_subdivision", "country_code", "subdivision"),
        Index("idx_unlocode_usable_category", "is_usable", "category"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    locode: str = Field(index=True, max_length=5)
    country_code: str = Field(index=True, max_length=2)
    location_code: str = Field(max_length=3)
    name: str = Field(max_length=255)
    name_without_diacritics: Optional[str] = Field(default=None, max_length=255)
    subdivision: Optional[str] = Field(default=None, max_length=8)
    function: Optional[str] = Field(default=None, max_length=16)
    status: Optional[str] = Field(default=None, max_length=8)
    location_date: Optional[str] = Field(default=None, max_length=8)
    iata: Optional[str] = Field(default=None, max_length=8)
    coordinate_text: Optional[str] = Field(default=None, max_length=32)
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    coordinate_system: str = Field(default="EPSG:4326", max_length=32)
    is_usable: bool = Field(default=False, index=True)
    category: str = Field(default="city", max_length=32)
    source: str = Field(default="UN/LOCODE", max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    release: Optional[str] = Field(default=None, max_length=32)
    fetched_at: Optional[datetime] = None
    content_hash: Optional[str] = Field(default=None, max_length=128)
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class TradeLocationProvenance(SQLModel, table=True):
    """Evidence-backed city/port association for one trade aggregate.

    A row is only a candidate until its source evidence is reviewed.  The map
    service renders approved rows with an explicit location amount; it never
    turns a country-only trade aggregate into a city route by inference.
    """

    __tablename__ = "trade_location_provenance"
    __table_args__ = (
        UniqueConstraint(
            "source_record_id",
            "locode",
            "role",
            "unit",
            "source",
            name="uq_trade_location_provenance_snapshot",
        ),
        Index("idx_trade_location_provenance_record", "source_record_id"),
        Index("idx_trade_location_provenance_locode", "locode"),
        Index("idx_trade_location_provenance_review", "review_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source_record_id: str = Field(index=True, max_length=255)
    locode: str = Field(index=True, max_length=5)
    role: str = Field(max_length=16)
    amount: float = Field(sa_type=Double)
    unit: str = Field(max_length=64)
    measure_type: str = Field(max_length=32)
    source: str = Field(default="manual", max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    evidence_id: Optional[str] = Field(default=None, max_length=255)
    confidence: Optional[float] = None
    review_status: str = Field(default="pending", index=True, max_length=32)
    reviewed_by: Optional[str] = Field(default=None, max_length=128)
    reviewed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class TradeRouteImportBatch(SQLModel, table=True):
    """An idempotent import envelope for customs-port route facts.

    A batch remains ``pending`` until a reviewer explicitly approves it.  The
    map projection only reads approved facts, which makes a dry-run or a
    partially reviewed spreadsheet safe to load into the production database.
    """

    __tablename__ = "trade_route_import_batches"
    __table_args__ = (
        UniqueConstraint("file_hash", name="uq_trade_route_import_batch_file_hash"),
        Index("idx_trade_route_batch_status", "status"),
        Index("idx_trade_route_batch_source", "source"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_id: str = Field(index=True, unique=True, max_length=128)
    file_hash: str = Field(index=True, max_length=128)
    file_name: Optional[str] = Field(default=None, max_length=255)
    source: str = Field(default="customs_port", max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    status: str = Field(default="pending", index=True, max_length=32)
    row_count: int = 0
    fact_count: int = 0
    rejected_count: int = 0
    unresolved_port_count: int = 0
    pending_review_count: int = 0
    stats: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
    reviewer: Optional[str] = Field(default=None, max_length=128)
    reviewed_by: Optional[str] = Field(default=None, max_length=128)
    reviewed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class TradeLocationAlias(SQLModel, table=True):
    """Reviewed mapping from a customs port identifier to UN/LOCODE."""

    __tablename__ = "trade_location_aliases"
    __table_args__ = (
        UniqueConstraint(
            "source",
            "external_code",
            "external_name",
            name="uq_trade_location_alias_source_key",
        ),
        Index("idx_trade_location_alias_lookup", "source", "external_code"),
        Index("idx_trade_location_alias_name", "external_name"),
        Index("idx_trade_location_alias_review", "review_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str = Field(default="customs_port", max_length=128)
    external_code: Optional[str] = Field(default=None, index=True, max_length=64)
    external_name: Optional[str] = Field(default=None, index=True, max_length=255)
    locode: str = Field(max_length=5, index=True)
    country_code: str = Field(default="CN", max_length=2)
    review_status: str = Field(default="pending", index=True, max_length=32)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    evidence_id: Optional[str] = Field(default=None, max_length=255)
    reviewed_by: Optional[str] = Field(default=None, max_length=128)
    reviewed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)


class TradeRouteFact(SQLModel, table=True):
    """A Customs route fact used as an evidence-backed route endpoint.

    Unlike ``material_records`` (which is a country/month aggregate), this
    table preserves the source row and endpoint identity.  Port rows keep a
    UN/LOCODE; aggregate Customs rows may use ``registered_province`` and the
    Chinese registered province as the domestic endpoint.  Quantity rows are
    normalized to metric tonnes; value rows retain their original currency.
    """

    __tablename__ = "trade_route_facts"
    __table_args__ = (
        UniqueConstraint("route_fact_id", name="uq_trade_route_fact_id"),
        Index("idx_trade_route_fact_slice", "commodity", "period", "flow", "measure_type"),
        Index("idx_trade_route_fact_partner", "foreign_country_code"),
        Index("idx_trade_route_fact_port", "locode"),
        Index("idx_trade_route_fact_region", "domestic_region_code"),
        Index("idx_trade_route_fact_review", "review_status"),
        Index("idx_trade_route_fact_batch", "batch_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    route_fact_id: str = Field(index=True, max_length=128)
    batch_id: str = Field(index=True, max_length=128)
    source: str = Field(default="customs_port", max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    source_row: Optional[str] = Field(default=None, max_length=128)
    period: datetime = Field(index=True)
    commodity: str = Field(index=True, max_length=64)
    hs_code: Optional[str] = Field(default=None, max_length=32)
    flow: str = Field(index=True, max_length=16)
    foreign_country_code: str = Field(index=True, max_length=16)
    foreign_country_name: Optional[str] = Field(default=None, max_length=255)
    port_external_code: Optional[str] = Field(default=None, max_length=64)
    port_external_name: Optional[str] = Field(default=None, max_length=255)
    # Short aliases used by the Customs spreadsheet and by downstream tools.
    # The external_* columns remain for backwards-compatible provenance.
    port_code: Optional[str] = Field(default=None, max_length=64)
    port_name: Optional[str] = Field(default=None, max_length=255)
    # Port facts use a five-character UN/LOCODE.  Province-level aggregate
    # facts deliberately leave it empty and use the fields below instead.
    locode: Optional[str] = Field(default=None, index=True, max_length=5)
    location_type: str = Field(default="port", index=True, max_length=32)
    domestic_region_code: Optional[str] = Field(default=None, index=True, max_length=32)
    domestic_region_name: Optional[str] = Field(default=None, max_length=128)
    domestic_longitude: Optional[float] = Field(default=None, sa_type=Double)
    domestic_latitude: Optional[float] = Field(default=None, sa_type=Double)
    amount: float = Field(sa_type=Double)
    unit: str = Field(max_length=64)
    measure_type: str = Field(index=True, max_length=16)
    evidence_id: Optional[str] = Field(default=None, max_length=255)
    confidence: Optional[float] = None
    review_status: str = Field(default="pending", index=True, max_length=32)
    reviewed_by: Optional[str] = Field(default=None, max_length=128)
    reviewed_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    raw_payload: Optional[dict[str, Any]] = Field(default=None, sa_type=JSON)
