from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class FaoFoodPriceIndex(SQLModel, table=True):
    __tablename__ = "fao_food_price_indices"

    id: int | None = Field(default=None, primary_key=True)
    period: date | None = Field(default=None, index=True)

    food_index: Decimal | None = None
    meat_index: Decimal | None = None
    dairy_index: Decimal | None = None
    cereals_index: Decimal | None = None
    oils_index: Decimal | None = None
    sugar_index: Decimal | None = None

    source: str | None = Field(default="FAO")