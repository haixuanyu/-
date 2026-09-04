from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class ShippingIndex(SQLModel, table=True):
    __tablename__ = "fact_shipping_indices"

    id: int | None = Field(default=None, primary_key=True)
    period: date = Field(index=True)
    scfi: Decimal | None = None
    ccfi: Decimal | None = None
    source: str | None = Field(default="GreenPacific")
