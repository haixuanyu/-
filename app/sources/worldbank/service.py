from pydantic_ai import Agent
from sqlmodel import Session

from app.reporting.agent_stream import TextStreamCallback, run_agent_with_text_stream
from app.reporting.source import PreparedReport, ReportDataUnavailable
from app.search.client import DDGSSearchClient
from app.search.schemas import SearchEvidence
from app.search.tool import ReportAgentDeps
from app.sources.material_records import REPORT_COMMODITY_LABELS
from app.sources.worldbank.analytics import calculate_price_stats
from app.sources.worldbank.prompt import build_worldbank_prompt
from app.sources.worldbank.repository import get_latest_worldbank_period, list_worldbank_prices
from app.sources.worldbank.schemas import (
    WorldBankBriefResult,
    WorldBankPricePoint,
    WorldBankPriceSeries,
    WorldBankReportInput,
    WorldBankReportResponse,
)


class WorldBankReportService:
    key = "worldbank"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(self, session: Session) -> PreparedReport:
        grouped = list_worldbank_prices(session, limit_per_commodity=24)
        if not grouped:
            raise ReportDataUnavailable("World Bank 数据库没有可用于生成简报的全球商品价格")

        series: list[WorldBankPriceSeries] = []
        for commodity, observations in grouped.items():
            points = [
                WorldBankPricePoint(period=item.period, value=item.value)
                for item in observations
            ]
            if not points:
                continue
            units = {item.unit for item in observations if item.unit}
            unit = sorted(units)[0] if units else "provider"
            series.append(WorldBankPriceSeries(
                commodity=commodity,
                name=REPORT_COMMODITY_LABELS.get(commodity, commodity),
                unit=unit,
                data=points,
                stats=calculate_price_stats(points),
            ))
        if not series:
            raise ReportDataUnavailable("World Bank 数据库没有有效的全球商品价格序列")

        data_as_of = max(item.stats.latest_period for item in series)
        report_input = WorldBankReportInput(data_as_of=data_as_of, series=series)
        return PreparedReport.from_input(
            source=self.key,
            report_input=report_input,
            data_as_of=data_as_of,
        )

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> WorldBankReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = WorldBankReportInput.model_validate(prepared_report.report_input)
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_worldbank_prompt(report_input)
        result = (
            await self.agent.run(prompt, deps=deps)
            if on_text is None
            else await run_agent_with_text_stream(self.agent, prompt, deps=deps, on_text=on_text)
        )
        return WorldBankReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(used=deps.search_trace.used, calls=deps.search_trace.calls),
        )

    def extract_data_as_of(self, report: WorldBankReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_worldbank_period(session)

