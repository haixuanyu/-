from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class WorldBankPricePoint(BaseModel):
    period: date
    value: float


class WorldBankPriceStats(BaseModel):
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


class WorldBankPriceSeries(BaseModel):
    commodity: str
    name: str
    unit: str
    data: list[WorldBankPricePoint]
    stats: WorldBankPriceStats


class WorldBankReportInput(BaseModel):
    data_as_of: date
    series: list[WorldBankPriceSeries]


class WorldBankBriefResult(BaseModel):
    summary: str
    commodity_market_assessment: str
    cross_commodity_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class WorldBankReportResponse(BaseModel):
    data: WorldBankReportInput
    analysis: WorldBankBriefResult
    search: SearchEvidence

