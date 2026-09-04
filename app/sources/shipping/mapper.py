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
from app.sources.shipping.schemas import ShippingReportResponse


def _format_change(value: float | None) -> str:
    return "较上期 -" if value is None else f"较上期 {value:+.2f}%"


def map_shipping_report(report: ShippingReportResponse) -> ReportIR:
    blocks = [HeadingBlock(text="核心指标")]
    blocks.append(
        KpiGridBlock(
            items=[
                KpiItem(
                    label=series.code.upper(),
                    value=f"{series.stats.latest_value:.2f}",
                    secondary=_format_change(series.stats.latest_change_pct),
                )
                for series in report.data.indices
            ]
        )
    )
    blocks.append(HeadingBlock(text="近期走势"))
    for series in report.data.indices:
        blocks.append(
            ChartBlock(
                chart_id=f"shipping-{series.code}-trend-chart",
                title=f"{series.code.upper()} 近期走势",
                x_labels=[point.period.isoformat() for point in series.data],
                series=[
                    ChartSeries(
                        name=series.code.upper(),
                        type="line",
                        data=[point.value for point in series.data],
                    )
                ],
                y_axis_name="指数点",
            )
        )

    blocks.extend(
        [
            HeadingBlock(text="航运市场概览"),
            ParagraphBlock(text=report.analysis.summary),
            ParagraphBlock(text=report.analysis.freight_market_assessment),
            ParagraphBlock(text=report.analysis.index_divergence_assessment),
            HeadingBlock(text="关键观察"),
            BulletListBlock(items=report.analysis.key_points),
        ]
    )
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
        title="全球集装箱航运指数简报",
        subtitle=f"数据截至 {report.data.data_as_of:%Y-%m-%d}",
        blocks=blocks,
    )
