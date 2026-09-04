from datetime import datetime
from decimal import Decimal

from sqlmodel import Field, SQLModel


class GdacsDisaster(SQLModel, table=True):

    __tablename__ = "fact_gdacs_disasters"

    id: int | None = Field(
        default=None,
        primary_key=True,
    )

    eventtype: str | None = None

    eventid: int | None = None

    episodeid: int | None = None

    eventname: str | None = None

    name: str | None = None

    description: str | None = None

    alertlevel: str | None = None

    alertscore: Decimal | None = None

    iscurrent: bool | None = None

    country: str | None = None

    affected_country_name: str | None = None

    fromdate: datetime | None = None

    todate: datetime | None = None

    iso3: str | None = None

    severity: Decimal | None = None

    severity_text: str | None = None

    severity_unit: str | None = None

    longitude: Decimal | None = None

    latitude: Decimal | None = None