from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class ComtradePoint(BaseModel):
    period: date
    value: float


class ComtradeStats(BaseModel):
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


class ComtradeSeries(BaseModel):
    series_id: str
    commodity: str
    name: str
    flow: str
    measure: str
    unit: str
    frequency: str
    data: list[ComtradePoint]
    stats: ComtradeStats
    derived_totals: bool = False


class ComtradeTotal(BaseModel):
    commodity: str
    name: str
    period: date
    value: float
    flow: str
    measure: str
    unit: str
    frequency: str
    derived: bool = False


class ComtradePartnerValue(BaseModel):
    partner: str
    value: float


class ComtradePartnerSnapshot(BaseModel):
    commodity: str
    period: date
    flow: str
    measure: str
    unit: str
    frequency: str
    partners: list[ComtradePartnerValue]


class ComtradeCommoditySnapshot(BaseModel):
    commodity: str
    name: str
    period: date
    value: float
    flow: str
    measure: str
    unit: str
    frequency: str


class ComtradeReportInput(BaseModel):
    data_as_of: date
    series: list[ComtradeSeries]
    latest_totals: list[ComtradeTotal] = Field(default_factory=list)
    flow_totals: list[ComtradeTotal] = Field(default_factory=list)
    partner_snapshots: list[ComtradePartnerSnapshot] = Field(default_factory=list)
    commodity_structure: list[ComtradeCommoditySnapshot] = Field(default_factory=list)


class ComtradeBriefResult(BaseModel):
    summary: str
    trade_momentum_assessment: str
    country_commodity_assessment: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class ComtradeReportResponse(BaseModel):
    data: ComtradeReportInput
    analysis: ComtradeBriefResult
    search: SearchEvidence
