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
from app.sources.worldbank.schemas import WorldBankReportResponse


def _change_label(value: float | None) -> str:
    return "较上期 -" if value is None else f"较上期 {value:+.2f}%"


def map_worldbank_report(report: WorldBankReportResponse) -> ReportIR:
    blocks = [HeadingBlock(text="核心指标")]
    blocks.append(KpiGridBlock(items=[
        KpiItem(
            label=series.name,
            value=f"{series.stats.latest_value:.4g} {series.unit}",
            secondary=_change_label(series.stats.latest_change_pct),
        )
        for series in report.data.series
    ]))
    blocks.append(HeadingBlock(text="商品价格走势"))
    for series in report.data.series:
        blocks.append(ChartBlock(
            chart_id=f"worldbank-{series.commodity}-price-chart",
            title=f"{series.name}价格趋势",
            x_labels=[point.period.isoformat() for point in series.data],
            series=[ChartSeries(
                name=series.name,
                type="line",
                data=[point.value for point in series.data],
            )],
            y_axis_name=series.unit,
        ))
    blocks.extend([
        HeadingBlock(text="市场概览"),
        ParagraphBlock(text=report.analysis.summary),
        ParagraphBlock(text=report.analysis.commodity_market_assessment),
        ParagraphBlock(text=report.analysis.cross_commodity_assessment),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ])
    if report.analysis.external_findings:
        blocks.extend([
            HeadingBlock(text="外部市场背景"),
            BulletListBlock(items=[item.claim for item in report.analysis.external_findings]),
        ])
    evidence = cited_evidence_items(report.analysis.external_findings, report.search)
    if evidence:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence)])
    return ReportIR(
        title="World Bank 商品价格简报",
        subtitle=f"数据截至 {report.data.data_as_of:%Y-%m-%d}",
        blocks=blocks,
    )

