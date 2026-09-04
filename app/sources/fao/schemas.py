from datetime import date

from pydantic import BaseModel, Field

from app.search.schemas import EvidenceFinding, SearchEvidence


class FaoIndexPoint(BaseModel):
    """用于趋势图"""
    period: date
    value: float


class FaoIndexStats(BaseModel):
    """单个指数的确定性统计结果"""
    observation_count: int                  #有多少条数据
    latest_period: date                     #最新月份
    latest_value: float                     #最新指数
    previous_period: date | None = None     #上一期月份
    previous_value: float | None = None     #上一期指数
    latest_change_pct: float | None = None  #环比变化
    yoy_change_pct: float | None = None     #与上年同月相比的变化
    z_score: float | None = None            #最新值相对当前查询窗口的标准分数
    window_start_period: date               #当前查询窗口起点
    window_start_value: float               #窗口起点值
    window_change_pct: float | None = None  #整个窗口涨跌幅


class FaoIndexSeries(BaseModel):
    """
    meat
    ├── code = "meat"
    ├── name = "肉类价格指数"
    ├── data = 每个月数据
    └── stats = 统计结果
    """
    code: str
    name: str
    data: list[FaoIndexPoint]
    stats: FaoIndexStats


class FaoReportInput(BaseModel):
    """
    提供给 LLM 的确定性数据输入。
    FaoReportInput
    ├── data_as_of
    └── indices
        ├── food
        ├── meat
        ├── dairy
        ├── cereals
        ├── oils
        └── sugar
    """
    data_as_of: date
    indices: list[FaoIndexSeries]


class FaoBriefResult(BaseModel):
    """LLM 真正负责生成的内容："""
    summary: str                #总体摘要
    food_price_analysis: str    #食品价格走势分析
    key_points: list[str]       #关键观察
    external_findings: list[EvidenceFinding] = Field(default_factory=list)  # Web Search 得到的外部背景结论


class FaoReportResponse(BaseModel):
    """
    data
        → 数据库 + Analytics 的确定性事实

    analysis
        → LLM 分析

    search
        → Web Search 证据
    """
    data: FaoReportInput
    analysis: FaoBriefResult
    search: SearchEvidence
