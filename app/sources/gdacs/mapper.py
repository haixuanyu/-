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
from app.rendering.schemas import (
    ChartBlock,
    ChartSeries,
)
from app.sources.gdacs.schemas import (
    GdacsReportResponse,
)


def map_gdacs_report(
    report: GdacsReportResponse,
) -> ReportIR:

    stats = report.data.statistics
    alert_levels = [
        "GREEN",
        "YELLOW",
        "ORANGE",
        "RED",
    ]
    alert_levels_with_data = [
        level
        for level in alert_levels
        if stats.alert_level_counts.get(level, 0) > 0
    ]
    alert_chart = None
    if alert_levels_with_data:
        alert_chart = ChartBlock(
            chart_id="gdacs-alert-chart",
            title="预警等级分布",
            x_labels=alert_levels_with_data,
            series=[
                ChartSeries(
                    name="事件数量",
                    type="bar",
                    data=[stats.alert_level_counts[level] for level in alert_levels_with_data],
                )
            ],
            y_axis_name="事件数",
        )
    EVENT_TYPE_LABELS = {
        "EQ": "地震",
        "FL": "洪水",
        "TC": "热带气旋",
        "DR": "干旱",
        "WF": "野火",
    }
    event_types = [
        event_type
        for event_type
        in EVENT_TYPE_LABELS
        if stats.event_type_counts.get(
            event_type,
            0,
        ) > 0
    ]
    event_type_chart = None
    if event_types:
        event_type_chart = ChartBlock(
            chart_id="gdacs-event-type-chart",
            title="灾害类型分布",
            x_labels=[EVENT_TYPE_LABELS[event_type] for event_type in event_types],
            series=[
                ChartSeries(
                    name="事件数量",
                    type="bar",
                    data=[stats.event_type_counts[event_type] for event_type in event_types],
                )
            ],
            y_axis_name="事件数",
        )

    blocks = [
        HeadingBlock(
            text="灾害态势"
        ),

        KpiGridBlock(
            items=[
                KpiItem(
                    label="灾害事件",
                    value=str(
                        stats.unique_events
                    ),
                ),

                KpiItem(
                    label="涉及国家",
                    value=str(
                        stats.affected_country_count
                    ),
                ),

                KpiItem(
                    label="最高预警",
                    value=(
                        stats.highest_alert_level
                        or "-"
                    ),
                ),
            ]
        ),

        HeadingBlock(
            text="态势概览"
        ),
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
    if alert_chart is not None:
        blocks.insert(blocks.index(ParagraphBlock(text=report.analysis.summary)), alert_chart)
    if event_type_chart is not None:
        anchor = alert_chart if alert_chart is not None else next(
            block for block in blocks if isinstance(block, ParagraphBlock)
        )
        blocks.insert(blocks.index(anchor), event_type_chart)

    if report.analysis.external_findings:
        blocks.extend([
            HeadingBlock(text="外部灾害背景"),
            BulletListBlock(items=[finding.claim for finding in report.analysis.external_findings]),
        ])

    evidence_items = cited_evidence_items(
        report.analysis.external_findings,
        report.search,
    )
    if evidence_items:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence_items)])

    return ReportIR(
        title="GDACS 全球灾害简报",
        subtitle=(
            f"数据截至 "
            f"{report.data.data_as_of:%Y-%m-%d}"
        ),
        blocks=blocks,
    )
