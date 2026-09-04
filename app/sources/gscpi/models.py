from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class GscpiObservation(SQLModel, table=True):
    __tablename__ = "fact_gscpi"

    id: int | None = Field(default=None, primary_key=True)
    period: date | None = Field(default=None, index=True)
    gscpi: Decimal | None = None
    source: str | None = Field(default="NY_Fed")
