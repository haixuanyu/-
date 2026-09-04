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
from app.sources.gscpi.analytics import calculate_gscpi_stats
from app.sources.gscpi.prompt import build_gscpi_prompt
from app.sources.gscpi.repository import (
    get_latest_gscpi_period,
    list_gscpi_observations,
)
from app.sources.gscpi.schemas import (
    GscpiPoint,
    GscpiReportInput,
    GscpiReportResponse,
)


class GscpiReportService:
    key = "gscpi"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        rows = list_gscpi_observations(session, limit=25)
        points = [
            GscpiPoint(period=row.period, value=float(row.gscpi))
            for row in rows
            if row.period is not None and row.gscpi is not None
        ]
        if not points:
            raise ReportDataUnavailable("GSCPI 数据库没有可用于生成简报的数据")

        stats = calculate_gscpi_stats(points)
        report_input = GscpiReportInput(
            data_as_of=stats.latest_period,
            series=points,
            stats=stats,
        )
        return PreparedReport.from_input(
            source=self.key,
            report_input=report_input,
            data_as_of=stats.latest_period,
        )

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> GscpiReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = GscpiReportInput.model_validate(
            prepared_report.report_input
        )
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_gscpi_prompt(report_input)
        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )
        return GscpiReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    def extract_data_as_of(self, report: GscpiReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_gscpi_period(session)
