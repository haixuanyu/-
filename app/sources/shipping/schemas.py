from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class ShippingIndexPoint(BaseModel):
    period: date
    value: float


class ShippingIndexStats(BaseModel):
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


class ShippingIndexSeries(BaseModel):
    code: Literal["scfi", "ccfi"]
    name: str
    data: list[ShippingIndexPoint]
    stats: ShippingIndexStats


class ShippingReportInput(BaseModel):
    data_as_of: date
    indices: list[ShippingIndexSeries]


class ShippingBriefResult(BaseModel):
    summary: str
    freight_market_assessment: str
    index_divergence_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class ShippingReportResponse(BaseModel):
    data: ShippingReportInput
    analysis: ShippingBriefResult
    search: SearchEvidence
