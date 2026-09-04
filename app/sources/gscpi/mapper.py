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
from app.sources.gscpi.schemas import GscpiReportResponse


def _format_point_change(value: float | None) -> str:
    return "较上月 -" if value is None else f"较上月 {value:+.2f} 点"


def map_gscpi_report(report: GscpiReportResponse) -> ReportIR:
    stats = report.data.stats
    blocks = [
        HeadingBlock(text="核心指标"),
        KpiGridBlock(
            items=[
                KpiItem(
                    label="最新 GSCPI",
                    value=f"{stats.latest_value:.2f}",
                    secondary=_format_point_change(stats.latest_change_points),
                ),
                KpiItem(
                    label="窗口变化",
                    value=f"{stats.window_change_points:+.2f} 点",
                    secondary=f"自 {stats.window_start_period:%Y-%m} 起",
                ),
                KpiItem(
                    label="窗口区间",
                    value=f"{stats.window_min:.2f} 至 {stats.window_max:.2f}",
                    secondary=f"{stats.observation_count} 个月观察",
                ),
            ]
        ),
        HeadingBlock(text="供应链压力走势"),
        ChartBlock(
            chart_id="gscpi-trend-chart",
            title="GSCPI 近 25 个月走势",
            x_labels=[point.period.isoformat() for point in report.data.series],
            series=[
                ChartSeries(
                    name="GSCPI",
                    type="line",
                    data=[point.value for point in report.data.series],
                )
            ],
            y_axis_name="Z-score",
        ),
        HeadingBlock(text="压力概览"),
        ParagraphBlock(text=report.analysis.summary),
        ParagraphBlock(text=report.analysis.pressure_assessment),
        ParagraphBlock(text=report.analysis.trend_assessment),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ]
    if report.analysis.external_findings:
        blocks.extend(
            [
                HeadingBlock(text="外部背景"),
                BulletListBlock(
                    items=[finding.claim for finding in report.analysis.external_findings]
                ),
            ]
        )

    evidence_items = cited_evidence_items(
        report.analysis.external_findings,
        report.search,
    )
    if evidence_items:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence_items)])

    return ReportIR(
        title="全球供应链压力指数（GSCPI）简报",
        subtitle=f"数据截至 {report.data.data_as_of:%Y-%m}",
        blocks=blocks,
    )
