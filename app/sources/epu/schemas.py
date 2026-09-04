from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class EpuIndexPoint(BaseModel):
    """表示某个国家某个月的一条 EPU 数据"""
    period: date
    value: float


class EpuIndexStats(BaseModel):
    """负责保存单个国家的确定性统计："""
    observation_count: int                  #数据条数
    latest_period: date                     #
    latest_value: float                     #最新 EPU
    previous_period: date | None = None     #上一期 EPU
    previous_value: float | None = None
    latest_change_pct: float | None = None  #环比变化
    window_start_period: date               #当前窗口起点
    window_start_value: float
    window_change_pct: float | None = None


class EpuCountrySeries(BaseModel):
    """代表一个国家完整的数据：
    China
    ├── 13个月时间序列
    └── 确定性统计
    """
    country: str
    data: list[EpuIndexPoint]
    stats: EpuIndexStats


class EpuCountrySnapshot(BaseModel):
    """
    保留每个国家最新状态。
        China          210.5   +12.3%
        United States  175.2   -4.1%
        Japan          132.8   +2.3%
    """
    country: str
    period: date
    value: float
    change_pct: float | None = None


class EpuReportInput(BaseModel):
    """EPU 的确定性输入
    EpuReportInput
    ├── data_as_of
    ├── global_series
    │   └── 全球 EPU
    ├── country_series
    │   └── 各国历史走势
    └── latest_country_snapshots
        └── 各国当前横向比较
    """
    data_as_of: date
    global_series: EpuCountrySeries
    country_series: list[EpuCountrySeries]
    latest_country_snapshots: list[EpuCountrySnapshot]


class EpuBriefResult(BaseModel):
    """
    summary
    → 总体摘要

    global_assessment
    → 全球政策不确定性判断

    country_comparison
    → 国家之间差异分析

    key_points
    → 关键观察

    external_findings
    → Web Search 背景
    """
    summary: str
    global_assessment: str
    country_comparison: str
    key_points: list[str]
    external_findings: list[EvidenceFinding] = Field(default_factory=list)


class EpuReportResponse(BaseModel):
    """
    data
    → 确定性数据

    analysis
    → LLM分析

    search
    → Web Search证据
    """
    data: EpuReportInput
    analysis: EpuBriefResult
    search: SearchEvidence
