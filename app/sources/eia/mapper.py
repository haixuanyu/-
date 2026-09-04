from app.rendering.schemas import (
    BulletListBlock,
    EvidenceBlock,
    HeadingBlock,
    KpiGridBlock,
    KpiItem,
    ParagraphBlock,
    ReportIR,
)
from app.rendering.evidence import cited_evidence_items

from app.sources.eia.schemas import (
    EiaReportResponse,
)
from app.rendering.schemas import (
    ChartBlock,
    ChartSeries,
)


def _format_change(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}%"

"""
EIA 能源价格简报
│
├── 核心指标
│   ├── WTI
│   └── Henry Hub
│
├── 市场概览
│
├── 关键观察
│
├── 外部市场背景
│
└── 参考来源
"""
def map_eia_report(
    report: EiaReportResponse,
) -> ReportIR:

    wti = report.data.wti
    gas = report.data.henry_hub

    wti_chart = ChartBlock(
        chart_id="eia-wti-chart",

        title="WTI原油价格趋势",

        x_labels=[
            point.period.isoformat()
            for point in wti.data
        ],

        series=[
            ChartSeries(
                name="WTI",
                type="line",
                data=[
                    point.value
                    for point in wti.data
                ],
            )
        ],

        y_axis_name="$/BBL",
    )
    gas_chart = ChartBlock(
        chart_id="eia-henry-hub-chart",

        title="Henry Hub天然气价格趋势",

        x_labels=[
            point.period.isoformat()
            for point in gas.data
        ],

        series=[
            ChartSeries(
                name="Henry Hub",
                type="line",
                data=[
                    point.value
                    for point in gas.data
                ],
            )
        ],

        y_axis_name="$/MMBTU",
    )

    blocks = [
        HeadingBlock(
            text="核心指标"
        ),

        KpiGridBlock(
            items=[
                KpiItem(
                    label="WTI原油",
                    value=(
                        f"${wti.stats.latest_value:.2f}"
                    ),
                    secondary=(
                        f"区间变化 "
                        f"{_format_change(wti.stats.window_change_pct)}"
                    ),
                ),

                KpiItem(
                    label="Henry Hub天然气",
                    value=(
                        f"${gas.stats.latest_value:.2f}"
                    ),
                    secondary=(
                        f"区间变化 "
                        f"{_format_change(gas.stats.window_change_pct)}"
                    ),
                ),
            ]
        ),

        HeadingBlock(
            text="市场概览"
        ),

        wti_chart,

        gas_chart,
        ParagraphBlock(
            text=report.analysis.summary
        ),


        HeadingBlock(
            text="关键观察"
        ),

        BulletListBlock(
            items=report.analysis.key_points
        ),
    ]
    if report.analysis.external_findings:
        blocks.append(
            HeadingBlock(
                text="外部市场背景"
            )
        )

        blocks.append(
            BulletListBlock(
                items=[
                    finding.claim
                    for finding
                    in report.analysis.external_findings
                ]
            )
        )
    evidence_items = cited_evidence_items(
        report.analysis.external_findings,
        report.search,
    )
    if evidence_items:
        blocks.append(
            HeadingBlock(
                text="参考来源"
            )
        )

        blocks.append(
            EvidenceBlock(
                items=evidence_items
            )
        )


    return ReportIR(
        title="EIA 能源价格简报",
        subtitle="WTI原油与Henry Hub天然气现货价格",
        blocks=blocks,
    )
