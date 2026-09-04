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
from app.sources.openmeteo.schemas import (
    LandForecastSeries,
    MarineForecastSeries,
    OpenMeteoReportResponse,
)


def _common_periods(series: list[object], attribute: str) -> list[object]:
    if not series:
        return []
    common = {
        day.period
        for day in series[0].data
        if getattr(day, attribute) is not None
    }
    for item in series[1:]:
        common &= {
            day.period
            for day in item.data
            if getattr(day, attribute) is not None
        }
    return sorted(common)


def _value_at(series: object, period: object, attribute: str) -> float:
    return next(
        getattr(day, attribute)
        for day in series.data
        if day.period == period
    )


def _land_chart(series: list[LandForecastSeries]) -> ChartBlock | None:
    periods = _common_periods(series, "t_mean")
    if not series or not periods:
        return None
    return ChartBlock(
        chart_id="openmeteo-land-temperature-chart",
        title="陆域未来七日日均温预报",
        x_labels=[period.isoformat() for period in periods],
        series=[
            ChartSeries(
                name=item.location.name,
                type="line",
                data=[_value_at(item, period, "t_mean") for period in periods],
            )
            for item in series
        ],
        y_axis_name="°C",
    )


def _marine_chart(series: list[MarineForecastSeries]) -> ChartBlock | None:
    periods = _common_periods(series, "wave_height")
    if not series or not periods:
        return None
    return ChartBlock(
        chart_id="openmeteo-marine-wave-chart",
        title="海洋未来七日波高预报",
        x_labels=[period.isoformat() for period in periods],
        series=[
            ChartSeries(
                name=item.location.name,
                type="line",
                data=[_value_at(item, period, "wave_height") for period in periods],
            )
            for item in series
        ],
        y_axis_name="m",
    )


def _max_with_location(series: list[object], attribute: str) -> tuple[float | None, str]:
    candidates = [
        (getattr(item.stats, attribute), item.location.name)
        for item in series
        if getattr(item.stats, attribute) is not None
    ]
    return max(candidates, default=(None, "-"))


def map_openmeteo_report(report: OpenMeteoReportResponse) -> ReportIR:
    land = report.data.land_forecasts
    marine = report.data.marine_forecasts
    max_wind, wind_location = _max_with_location(land, "max_wind")
    max_precip, precip_location = _max_with_location(land, "total_precipitation")
    max_wave, wave_location = _max_with_location(marine, "max_wave_height")

    blocks = [
        HeadingBlock(text="预报核心指标"),
        KpiGridBlock(
            items=[
                KpiItem(
                    label="陆域预报最高风速",
                    value=f"{max_wind:.1f} km/h" if max_wind is not None else "-",
                    secondary=wind_location,
                ),
                KpiItem(
                    label="陆域七日累计降水",
                    value=f"{max_precip:.1f} mm" if max_precip is not None else "-",
                    secondary=precip_location,
                ),
                KpiItem(
                    label="海洋预报最高波高",
                    value=f"{max_wave:.2f} m" if max_wave is not None else "-",
                    secondary=wave_location,
                ),
            ]
        ),
        HeadingBlock(text="预报趋势"),
        HeadingBlock(text="天气概览"),
        ParagraphBlock(text=report.analysis.summary),
        HeadingBlock(text="陆域天气"),
        ParagraphBlock(text=report.analysis.land_weather_assessment),
        HeadingBlock(text="海洋天气"),
        ParagraphBlock(text=report.analysis.marine_weather_assessment),
        HeadingBlock(text="关键观察"),
        BulletListBlock(items=report.analysis.key_points),
    ]
    land_chart = _land_chart(land)
    marine_chart = _marine_chart(marine)
    trend_heading_index = next(
        index
        for index, block in enumerate(blocks)
        if getattr(block, "text", None) == "天气概览"
    )
    for chart in reversed([land_chart, marine_chart]):
        if chart is not None:
            blocks.insert(trend_heading_index, chart)

    if report.analysis.external_findings:
        blocks.extend([
            HeadingBlock(text="外部天气与海况背景"),
            BulletListBlock(items=[finding.claim for finding in report.analysis.external_findings]),
        ])

    evidence_items = cited_evidence_items(
        report.analysis.external_findings,
        report.search,
    )
    if evidence_items:
        blocks.extend([HeadingBlock(text="参考来源"), EvidenceBlock(items=evidence_items)])

    return ReportIR(
        title="Open-Meteo 全球天气与海况简报",
        subtitle=f"数据/预报快照截至 {report.data.data_as_of:%Y-%m-%d}",
        blocks=blocks,
    )
