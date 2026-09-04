from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class GscpiPoint(BaseModel):
    period: date
    value: float


class GscpiStats(BaseModel):
    observation_count: int
    latest_period: date
    latest_value: float
    previous_period: date | None = None
    previous_value: float | None = None
    latest_change_points: float | None = None
    window_start_period: date
    window_start_value: float
    window_change_points: float
    window_min: float
    window_max: float
    positive_observation_count: int


class GscpiReportInput(BaseModel):
    data_as_of: date
    series: list[GscpiPoint]
    stats: GscpiStats


class GscpiBriefResult(BaseModel):
    summary: str
    pressure_assessment: str
    trend_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class GscpiReportResponse(BaseModel):
    data: GscpiReportInput
    analysis: GscpiBriefResult
    search: SearchEvidence
