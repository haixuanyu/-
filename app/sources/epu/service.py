from pydantic_ai import Agent
from sqlmodel import Session
from app.reporting.agent_stream import (
    TextStreamCallback,
    run_agent_with_text_stream,
)
from app.reporting.source import PreparedReport, ReportDataUnavailable

from app.search.client import DDGSSearchClient
from app.search.schemas import SearchEvidence
from app.search.tool import ReportAgentDeps
from app.sources.epu.analytics import calculate_index_stats
from app.sources.epu.prompt import build_epu_prompt
from app.sources.epu.repository import (
    get_latest_epu_period,
    list_current_epu_countries,
    list_epu_indices,
)
from app.sources.epu.schemas import (
    EpuCountrySeries,
    EpuCountrySnapshot,
    EpuIndexPoint,
    EpuReportInput,
    EpuReportResponse,
)

"""
查询最新月份
↓
查询当前月份有哪些国家有数据
↓
每个国家取最近13个月
↓
构造 EpuIndexPoint
↓
Analytics 计算
↓
构造 Global + 各国 Series
↓
构造国家最新 Snapshot
↓
EpuReportInput
↓
Agent + Web Search
↓
EpuReportResponse
"""
class EpuReportService:
    key = "epu"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        data_as_of = get_latest_epu_period(session)
        countries = list_current_epu_countries(session)
        rows_by_country = list_epu_indices(
            session,
            countries=countries,
            limit_per_country=13,
        )
        if data_as_of is None or not rows_by_country:
            raise ReportDataUnavailable("EPU 数据库没有可用于生成简报的数据")

        series_by_country: dict[str, EpuCountrySeries] = {}
        for country, rows in rows_by_country.items():
            points = [
                EpuIndexPoint(period=row.period, value=float(row.epu))
                for row in rows
                if row.period is not None and row.epu is not None
            ]
            if points:
                series_by_country[country] = EpuCountrySeries(
                    country=country,
                    data=points,
                    stats=calculate_index_stats(points),
                )

        global_series = series_by_country.get("Global")
        if global_series is None:
            raise ReportDataUnavailable("EPU 数据库没有 Global 指数序列")

        country_series = [
            series
            for country, series in series_by_country.items()
            if country != "Global"
        ]
        snapshots = sorted(
            [
                EpuCountrySnapshot(
                    country=series.country,
                    period=series.stats.latest_period,
                    value=series.stats.latest_value,
                    change_pct=series.stats.latest_change_pct,
                )
                for series in country_series
                if series.stats.latest_period == data_as_of
            ],
            key=lambda snapshot: snapshot.value,
            reverse=True,
        )
        report_input = EpuReportInput(
            data_as_of=data_as_of,
            global_series=global_series,
            country_series=country_series,
            latest_country_snapshots=snapshots,
        )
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
    ) -> EpuReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = EpuReportInput.model_validate(
            prepared_report.report_input
        )
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_epu_prompt(report_input)
        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )
        return EpuReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(used=deps.search_trace.used, calls=deps.search_trace.calls),
        )

    def extract_data_as_of(self, report: EpuReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_epu_period(session)
