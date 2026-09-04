from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from app.reporting.freshness import (
    FreshnessInfo,
)


class SavedReportResponse(BaseModel):

    id: int

    source: str

    data_as_of: date | None

    generated_at: datetime

    freshness: FreshnessInfo

    report: dict[str, Any]


class ReportHistoryResponse(BaseModel):
    source: str

    total: int

    offset: int

    limit: int

    items: list[SavedReportResponse]
