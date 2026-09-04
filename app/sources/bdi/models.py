from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utc_now() -> datetime:
    # MySQL DATETIME is timezone-naive in this project; store UTC without
    # relying on the deprecated datetime.utcnow() constructor.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class BdiObservation(SQLModel, table=True):
    """One idempotent daily Baltic Dry Index observation."""

    __tablename__ = "fact_bdi"
    __table_args__ = (
        UniqueConstraint("period", name="uq_fact_bdi_period"),
    )

    id: int | None = Field(default=None, primary_key=True)
    period: date = Field(index=True)
    value: Decimal = Field(sa_column=Column(Numeric(12, 4), nullable=False))
    source: str = Field(default="manual_import", max_length=128)
    source_url: str | None = Field(default=None, max_length=1024)
    release_date: date | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


BdiIndex = BdiObservation
