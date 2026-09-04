from datetime import date
from decimal import Decimal

from sqlmodel import Field, SQLModel


class EiaData(SQLModel, table=True):

    __tablename__ = "eia_data"

    id: int | None = Field(
        default=None,
        primary_key=True,
    )

    series_id: str

    period: date

    value: Decimal | None = None

    units: str | None = None

    duoarea: str | None = None

    area_name: str | None = None

    product: str | None = None

    product_name: str | None = None

    process: str | None = None

    process_name: str | None = None

    series: str | None = None

    series_description: str | None = None