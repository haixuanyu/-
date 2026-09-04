from pydantic_ai import Agent
from sqlmodel import Session

from app.reporting.agent_stream import TextStreamCallback, run_agent_with_text_stream
from app.reporting.source import PreparedReport, ReportDataUnavailable
from app.search.client import DDGSSearchClient
from app.search.schemas import SearchEvidence
from app.search.tool import ReportAgentDeps
from app.sources.bdi.analytics import calculate_bdi_stats
from app.sources.bdi.prompt import build_bdi_prompt
from app.sources.bdi.repository import get_latest_bdi_period, list_bdi_observations
from app.sources.bdi.schemas import BdiPoint, BdiReportInput, BdiReportResponse


class BdiReportService:
    key = "bdi"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(self, session: Session) -> PreparedReport:
        rows = list_bdi_observations(session, limit=30)
        points = [
            BdiPoint(period=row.period, value=float(row.value))
            for row in rows
            if row.period is not None and row.value is not None
        ]
        if not points:
            raise ReportDataUnavailable("BDI 数据库没有可用于生成简报的数据")
        stats = calculate_bdi_stats(points)
        report_input = BdiReportInput(data_as_of=stats.latest_period, series=points, stats=stats)
        return PreparedReport.from_input(source=self.key, report_input=report_input, data_as_of=stats.latest_period)

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> BdiReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = BdiReportInput.model_validate(prepared_report.report_input)
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_bdi_prompt(report_input)
        result = (
            await self.agent.run(prompt, deps=deps)
            if on_text is None
            else await run_agent_with_text_stream(self.agent, prompt, deps=deps, on_text=on_text)
        )
        return BdiReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(used=deps.search_trace.used, calls=deps.search_trace.calls),
        )

    def extract_data_as_of(self, report: BdiReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_bdi_period(session)
