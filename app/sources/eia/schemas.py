from datetime import date

from pydantic import BaseModel,Field
from app.search.schemas import (
    SearchEvidence,
)
from app.search.schemas import EvidenceFinding
"""
AGENT的输入
EiaReportInput
│
├── wti
│   ├── name
│   ├── frequency = weekly
│   └── data[]
│
└── henry_hub
    ├── name
    ├── frequency = monthly
    └── data[]
"""

class PricePoint(BaseModel):
    period: date
    value: float
    unit: str


class PriceSeriesStats(BaseModel):
    observation_count: int

    latest_period: date
    latest_value: float

    previous_period: date | None = None
    previous_value: float | None = None
    latest_change_pct: float | None = None

    window_start_period: date
    window_start_value: float
    window_change_pct: float | None = None

    min_period: date
    min_value: float

    max_period: date
    max_value: float


"""
PriceSeries
│
├── data[]       → 画图
│
└── stats        → KPI + LLM分析依据
"""
class PriceSeries(BaseModel):
    name: str
    frequency: str
    data: list[PricePoint]
    stats: PriceSeriesStats

class EiaReportInput(BaseModel):
    wti: PriceSeries
    henry_hub: PriceSeries

# ============================
# AGEHNT输出
# ============================
class EiaBriefResult(BaseModel):
    #不让 LLM 返回 WTI 价格和天然气价格。
    summary: str

    wti_analysis: str

    henry_hub_analysis: str

    key_points: list[str]

    external_findings: list[
        EvidenceFinding
    ] = Field(
        default_factory=list
    )

class EiaReportResponse(BaseModel):
    data: EiaReportInput
    analysis: EiaBriefResult
    search: SearchEvidence
#
#           EiaReportResponse
#                  │
#         ┌────────┴─────────┐
#         ↓                  ↓
#       data              analysis
#         ↓                  ↓
#    数据库事实            LLM解释
#
