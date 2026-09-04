from datetime import datetime

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding
from app.search.schemas import (
    SearchEvidence,
)
"""
现在给 LLM 的数据:
{
  "window_days": 7,
  "events": [
    {
      "event_id": 123,
      "event_type": "EQ",
      "name": "Earthquake ...",
      "country": "...",
      "alert_level": "ORANGE",
      "severity": 6.8,
      "severity_unit": "M",
      "from_date": "...",
      "is_current": true
    }
  ]
}
"""
class GdacsEventInput(BaseModel):
    #GDACS 数据库数据进入 Agent 后应该长什么样。
    event_id: int | None = None

    event_type: str | None = None

    name: str | None = None

    country: str | None = None

    affected_country: str | None = None

    alert_level: str | None = None

    alert_score: float | None = None

    severity: float | None = None

    severity_text: str | None = None

    severity_unit: str | None = None

    from_date: datetime | None = None

    to_date: datetime | None = None

    is_current: bool | None = None

    latitude: float | None = None

    longitude: float | None = None

    description: str | None = None


class GdacsStatistics(BaseModel):

    total_records: int

    unique_events: int

    current_events: int

    affected_country_count: int

    highest_alert_level: str | None

    alert_level_counts: dict[str, int]

    event_type_counts: dict[str, int]

"""
GdacsReportInput
│
├── window_days
├── data_as_of
│
├── statistics
│   ├── unique_events
│   ├── current_events
│   ├── alert_level_counts
│   ├── event_type_counts
│   └── ...
│
└── events[]
"""
class GdacsReportInput(BaseModel):

    window_days: int

    data_as_of: datetime

    statistics: GdacsStatistics

    events: list[GdacsEventInput]

"""
GdacsReportResponse
       │
       ├── data
       │    ↓
       │  数据库真实灾害
       │
       └── analysis
            ↓
          LLM解释
"""
class GdacsBriefResult(BaseModel):
    summary: str

    situation_assessment: str

    key_points: list[str]

    external_findings: list[
        EvidenceFinding
    ] = Field(
        default_factory=list
    )

class GdacsReportResponse(BaseModel):

    data: GdacsReportInput

    analysis: GdacsBriefResult
    search: SearchEvidence
