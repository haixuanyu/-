from app.rendering.evidence import cited_evidence_items
from app.rendering.schemas import (
    BulletListBlock,
    ChartBlock,
    ChartSeries,
    EvidenceBlock,
    HeadingBlock,
    KpiGridBlock,
    KpiItem,
    ParagraphBlock,
    ReportIR,
)
from app.sources.bdi.schemas import BdiReportResponse


def _format_change(value: float | None) -> str:
    return "较前一交易日 -" if value is None else f"较前一交易日 {value:+.2f}%"


def map_bdi_report(report: BdiReportResponse) -> ReportIR:
    stats = report.data.stats
    blocks = [
        HeadingBlock(text="核心指标"),
        KpiGridBlock(items=[
            KpiItem(label="最新 BDI", value=f"{stats.latest_value:.2f}", secondary=_format_change(stats.latest_change_pct)),
            KpiItem(label="区间变化", value="-" if stats.window_change_pct is None else f"{stats.window_change_pct:+.2f}%", secondary=f"自 {stats.window_start_period:%Y-%m-%d}"),
            KpiItem(label="区间范围", value=f"{stats.window_min:.2f} 至 {stats.window_max:.2f}", secondary=f"{stats.observation_count} 个交易日"),
        ]),
        HeadingBlock(text="BDI 趋势"),
        ChartBlock(
            chart_id="bdi-trend-chart",
            title="BDI 最近 30 个有效交易日",
            x_labels=[point.period.isoformat() for point in report.data.series],
            series=[ChartSeries(name="BDI", type="line", data=[point.value for point in report.data.series])],
            y_axis_name="指数点",
        ),
        HeadingBlock(text="干散货市场概览"),
        ParagraphBlock(text=report.analysis.summary),
        ParagraphBlock(text=report.analysis.dry_bulk_market_assessment),
        ParagraphBlock(text=report.analysis.trend_assessment),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ]
    if report.analysis.external_findings:
        blocks.extend([
            HeadingBlock(text="外部背景"),
            BulletListBlock(items=[item.claim for item in report.analysis.external_findings]),
        ])
    evidence = cited_evidence_items(report.analysis.external_findings, report.search)
    if evidence:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence)])
    return ReportIR(title="波罗的海干散货指数（BDI）简报", subtitle=f"数据截至 {report.data.data_as_of:%Y-%m-%d}", blocks=blocks)
