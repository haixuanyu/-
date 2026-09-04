from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class EconomicPolicyUncertainty(SQLModel, table=True):
    __tablename__ = "fact_epu"

    id: int | None = Field(default=None, primary_key=True)
    period: date | None = Field(default=None, index=True)
    country: str | None = Field(default=None, index=True)
    epu: Decimal | None = None
    source: str | None = None
