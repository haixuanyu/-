from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class BdiPoint(BaseModel):
    period: date
    value: float


class BdiStats(BaseModel):
    observation_count: int
    latest_period: date
    latest_value: float
    previous_period: date | None = None
    previous_value: float | None = None
    latest_change_pct: float | None = None
    window_start_period: date
    window_start_value: float
    window_change_pct: float | None = None
    window_min: float
    window_max: float


class BdiReportInput(BaseModel):
    data_as_of: date
    series: list[BdiPoint]
    stats: BdiStats


class BdiBriefResult(BaseModel):
    summary: str
    dry_bulk_market_assessment: str
    trend_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class BdiReportResponse(BaseModel):
    data: BdiReportInput
    analysis: BdiBriefResult
    search: SearchEvidence
