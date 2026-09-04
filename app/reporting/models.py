from datetime import datetime,date

from sqlalchemy import JSON
from sqlmodel import Field, SQLModel


class GeneratedReport(SQLModel, table=True):

    __tablename__ = "generated_reports"

    id: int | None = Field(
        default=None,
        primary_key=True,
    )

    source: str = Field(
        index=True,
        max_length=50,
    )

    data_as_of: date | None = Field(
        default=None,
        index=True,
    )

    source_revision: str | None = Field(
        default=None,
        max_length=64,
        index=True,
    )

    report_response: dict = Field(
        sa_type=JSON,
    )

    report_ir: dict = Field(
        sa_type=JSON,
    )

    generated_at: datetime = Field(
        index=True,
    )
