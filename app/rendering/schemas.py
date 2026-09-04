from typing import Any, Literal
from datetime import date, datetime

from app.reporting.freshness import (
    FreshnessInfo,
)

from pydantic import BaseModel, Field, model_validator


class KpiItem(BaseModel):
    label: str
    value: str
    secondary: str | None = None


class HeadingBlock(BaseModel):
    type: Literal["heading"] = "heading"

    text: str


class KpiGridBlock(BaseModel):
    type: Literal["kpi_grid"] = "kpi_grid"

    items: list[KpiItem]


class ParagraphBlock(BaseModel):
    type: Literal["paragraph"] = "paragraph"

    text: str


class BulletListBlock(BaseModel):
    type: Literal["bullet_list"] = "bullet_list"

    items: list[str]


class EvidenceItem(BaseModel):
    source_id: str
    title: str
    url: str
    source_domain: str


class EvidenceBlock(BaseModel):
    type: Literal["evidence"] = "evidence"

    items: list[EvidenceItem]

class ChartSeries(BaseModel):
    name: str

    type: Literal[
        "line",
        "bar",
    ]

    data: list[float | int]


class ChartBlock(BaseModel):
    type: Literal["chart"] = "chart"

    chart_id: str

    title: str

    x_labels: list[str]

    series: list[ChartSeries]

    y_axis_name: str | None = None

    @model_validator(mode="after")
    def validate_series_lengths(self) -> "ChartBlock":
        label_count = len(self.x_labels)
        for series in self.series:
            if len(series.data) != label_count:
                raise ValueError(
                    f"图表 {self.chart_id} 的横轴与数据长度不一致"
                )
        return self


ReportBlock = (
    HeadingBlock
    | KpiGridBlock
    | ParagraphBlock
    | BulletListBlock
    | EvidenceBlock
    | ChartBlock
)


class ReportIR(BaseModel):
    title: str

    subtitle: str | None = None

    blocks: list[ReportBlock] = Field(
        default_factory=list
    )



class ReportRenderMeta(BaseModel):

    data_as_of: date | None

    generated_at: datetime

    freshness: FreshnessInfo


class MarkdownChart(BaseModel):
    chart_id: str
    title: str
    option: dict[str, Any]


class MarkdownReportResponse(BaseModel):
    markdown: str
    charts: list[MarkdownChart] = Field(default_factory=list)
