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
from app.rendering.evidence import cited_evidence_items
from app.sources.epu.schemas import EpuReportResponse


def _format_change(value: float | None) -> str:
    return "-" if value is None else f"环比 {value:+.2f}%"


def map_epu_report(report: EpuReportResponse) -> ReportIR:
    global_stats = report.data.global_series.stats
    #Global EPU 趋势图
    global_chart = ChartBlock(
        chart_id="epu-global-trend-chart",
        title="Global EPU 指数近 13 个月走势",
        x_labels=[point.period.isoformat() for point in report.data.global_series.data],
        series=[
            ChartSeries(
                name="Global EPU",
                type="line",
                data=[point.value for point in report.data.global_series.data],
            )
        ],
        y_axis_name="EPU 指数",
    )
    #各国 EPU 横向比较
    comparison_chart = None
    if report.data.latest_country_snapshots:
        comparison_chart = ChartBlock(
            chart_id="epu-country-comparison-chart",
            title=f"{report.data.data_as_of:%Y-%m} 各国 EPU 指数比较",
            x_labels=[snapshot.country for snapshot in report.data.latest_country_snapshots],
            series=[
                ChartSeries(
                    name="EPU 指数",
                    type="bar",
                    data=[snapshot.value for snapshot in report.data.latest_country_snapshots],
                )
            ],
            y_axis_name="EPU 指数",
        )
    #核心 KPI
    blocks = [
        HeadingBlock(text="核心指标"),
        KpiGridBlock(
            items=[
                KpiItem(
                    label="Global EPU 指数",
                    value=f"{global_stats.latest_value:.1f}",
                    secondary=_format_change(global_stats.latest_change_pct),
                ),
                KpiItem(
                    label="近一年变化",
                    value=_format_change(global_stats.window_change_pct).replace("环比 ", ""),
                    secondary=f"自 {global_stats.window_start_period:%Y-%m} 起",
                ),
                KpiItem(
                    label="当月国家覆盖",
                    value=str(len(report.data.latest_country_snapshots)),
                    secondary=f"截至 {report.data.data_as_of:%Y-%m}",
                ),
            ]
        ),
        HeadingBlock(text="指数走势与比较"),
        global_chart,
        HeadingBlock(text="不确定性概览"),
        #总体概览
        # 全球不确定性判断
        # 国家差异分析
        ParagraphBlock(text=report.analysis.summary),
        ParagraphBlock(text=report.analysis.global_assessment),
        ParagraphBlock(text=report.analysis.country_comparison),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ]
    if comparison_chart is not None:
        blocks.insert(blocks.index(global_chart) + 1, comparison_chart)
    if report.analysis.external_findings:
        blocks.extend([
            HeadingBlock(text="外部背景"),
            BulletListBlock(items=[finding.claim for finding in report.analysis.external_findings]),
        ])

    evidence_items = cited_evidence_items(
        report.analysis.external_findings,
        report.search,
    )
    if evidence_items:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence_items)])

    return ReportIR(
        title="全球经济政策不确定性（EPU）简报",
        subtitle=f"数据截至 {report.data.data_as_of:%Y-%m}",
        blocks=blocks,
    )
