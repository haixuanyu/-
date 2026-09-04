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
from app.sources.fao.schemas import FaoIndexSeries, FaoReportResponse


def _format_change(value: float | None) -> str:
    return "-" if value is None else f"环比 {value:+.2f}%"


def _series_by_code(report: FaoReportResponse) -> dict[str, FaoIndexSeries]:
    return {series.code: series for series in report.data.indices}


def map_fao_report(report: FaoReportResponse) -> ReportIR:
    series_by_code = _series_by_code(report)
    food = series_by_code["food"]
    components = [
        series
        for series in report.data.indices
        if series.code != "food"
    ]
    #总指数趋势图
    total_chart = ChartBlock(
        chart_id="fao-food-index-chart",
        title="FAO 食品价格总指数走势",
        x_labels=[point.period.isoformat() for point in food.data],
        series=[
            ChartSeries(
                name=food.name,
                type="line",
                data=[point.value for point in food.data],
            )
        ],
        y_axis_name="指数（2014-2016=100）",
    )
    component_periods = []
    if components:
        common_periods = {
            point.period
            for point in components[0].data
        }
        for series in components[1:]:
            common_periods &= {point.period for point in series.data}
        component_periods = sorted(common_periods)

    component_chart = None
    if components and component_periods:
        component_chart = ChartBlock(
            chart_id="fao-component-index-chart",
            title="FAO 食品价格分项指数走势",
            x_labels=[period.isoformat() for period in component_periods],
            series=[
                ChartSeries(
                    name=series.name,
                    type="line",
                    data=[
                        next(
                            point.value
                            for point in series.data
                            if point.period == period
                        )
                        for period in component_periods
                    ],
                )
                for series in components
            ],
            y_axis_name="指数（2014-2016=100）",
        )

    blocks = [
        HeadingBlock(text="核心指标"),
        KpiGridBlock(
            items=[
                KpiItem(
                    label="食品价格总指数",
                    value=f"{food.stats.latest_value:.1f}",
                    secondary=_format_change(food.stats.latest_change_pct),
                ),
                KpiItem(
                    label="近一年变化",
                    value=_format_change(food.stats.window_change_pct).replace("环比 ", ""),
                    secondary=(
                        f"自 {food.stats.window_start_period:%Y-%m} 起"
                    ),
                ),
                KpiItem(
                    label="分项覆盖",
                    value=str(len(components)),
                    secondary=f"可用分项 {len(components)}/5",
                ),
            ]
        ),
        HeadingBlock(text="指数走势"),
        total_chart,
        HeadingBlock(text="市场概览"),
        ParagraphBlock(text=report.analysis.summary),
        ParagraphBlock(text=report.analysis.food_price_analysis),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ]
    if component_chart is not None:
        blocks.insert(
            blocks.index(HeadingBlock(text="市场概览")),
            component_chart,
        )

    if report.analysis.external_findings:
        blocks.extend(
            [
                HeadingBlock(text="外部市场背景"),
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
        title="FAO 全球食品价格简报",
        subtitle=f"数据截至 {report.data.data_as_of:%Y-%m}",
        blocks=blocks,
    )
