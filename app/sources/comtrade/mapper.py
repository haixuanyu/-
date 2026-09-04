import re

from app.rendering.evidence import cited_evidence_items
from app.rendering.schemas import BulletListBlock, ChartBlock, ChartSeries, EvidenceBlock, HeadingBlock, KpiGridBlock, KpiItem, ParagraphBlock, ReportIR
from app.sources.comtrade.schemas import ComtradeReportResponse


def _safe_id(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-") or "data"


def _format_measure(measure: str) -> str:
    return "重量" if measure == "quantity" else "金额"


def map_comtrade_report(report: ComtradeReportResponse) -> ReportIR:
    totals = [*report.data.flow_totals, *report.data.latest_totals]
    blocks = [HeadingBlock(text="核心贸易指标"), KpiGridBlock(items=[KpiItem(label=f"{item.name}·{item.flow}·{_format_measure(item.measure)}", value=f"{item.value:,.4g} {item.unit}", secondary=f"{item.period:%Y-%m-%d} · {item.frequency}") for item in totals[:8]])]
    blocks.append(HeadingBlock(text="贸易总量走势"))
    for series in report.data.series:
        blocks.append(ChartBlock(chart_id=f"comtrade-{_safe_id(series.series_id)}-chart", title=f"{series.name} {series.flow}（{_format_measure(series.measure)} · {series.unit} · {series.frequency}）", x_labels=[point.period.isoformat() for point in series.data], series=[ChartSeries(name=f"{series.name} {series.flow}", type="line", data=[point.value for point in series.data])], y_axis_name=series.unit))
    for snapshot in report.data.partner_snapshots:
        if snapshot.partners:
            blocks.append(ChartBlock(chart_id=f"comtrade-partners-{_safe_id(snapshot.commodity)}-{snapshot.flow}-{snapshot.measure}-{snapshot.frequency}", title=f"{snapshot.commodity} {snapshot.flow} 主要伙伴（{snapshot.period:%Y-%m-%d}）", x_labels=[item.partner for item in snapshot.partners], series=[ChartSeries(name=snapshot.unit, type="bar", data=[item.value for item in snapshot.partners])], y_axis_name=snapshot.unit))
    blocks.append(HeadingBlock(text="商品结构"))
    for flow, measure, unit, frequency in sorted({(item.flow, item.measure, item.unit, item.frequency) for item in report.data.commodity_structure}):
        items = [item for item in report.data.commodity_structure if (item.flow, item.measure, item.unit, item.frequency) == (flow, measure, unit, frequency)]
        latest_period = max(item.period for item in items)
        items = [item for item in items if item.period == latest_period]
        blocks.append(ChartBlock(chart_id=f"comtrade-structure-{flow}-{measure}-{_safe_id(unit)}-{frequency}", title=f"{flow} 商品结构（{_format_measure(measure)} · {unit} · {frequency}）", x_labels=[item.name for item in items], series=[ChartSeries(name=unit, type="bar", data=[item.value for item in items])], y_axis_name=unit))
    blocks.extend([HeadingBlock(text="国际贸易概览"), ParagraphBlock(text=report.analysis.summary), ParagraphBlock(text=report.analysis.trade_momentum_assessment), ParagraphBlock(text=report.analysis.country_commodity_assessment), HeadingBlock(text="关键观察"), BulletListBlock(items=report.analysis.key_points)])
    if report.analysis.external_findings:
        blocks.extend([HeadingBlock(text="外部背景"), BulletListBlock(items=[item.claim for item in report.analysis.external_findings])])
    evidence = cited_evidence_items(report.analysis.external_findings, report.search)
    if evidence:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence)])
    return ReportIR(title="UN Comtrade 国际贸易简报", subtitle=f"数据截至 {report.data.data_as_of:%Y-%m-%d}", blocks=blocks)
