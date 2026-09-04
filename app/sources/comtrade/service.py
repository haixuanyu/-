from pydantic_ai import Agent
from sqlmodel import Session

from app.reporting.agent_stream import TextStreamCallback, run_agent_with_text_stream
from app.reporting.source import PreparedReport, ReportDataUnavailable
from app.search.client import DDGSSearchClient
from app.search.schemas import SearchEvidence
from app.search.tool import ReportAgentDeps
from app.sources.comtrade.prompt import build_comtrade_prompt
from app.sources.comtrade.repository import build_comtrade_report_input, get_latest_comtrade_period, list_comtrade_observations
from app.sources.comtrade.schemas import ComtradeReportInput, ComtradeReportResponse


class ComtradeReportService:
    key = "comtrade"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(self, session: Session) -> PreparedReport:
        report_input = build_comtrade_report_input(list_comtrade_observations(session), limit_per_group=12)
        if report_input is None:
            raise ReportDataUnavailable("UN Comtrade 数据库没有可用于生成简报的有效数据")
        return PreparedReport.from_input(source=self.key, report_input=report_input, data_as_of=report_input.data_as_of)

    async def generate_report(self, session: Session, on_text: TextStreamCallback | None = None, *, prepared: PreparedReport | None = None) -> ComtradeReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = ComtradeReportInput.model_validate(prepared_report.report_input)
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_comtrade_prompt(report_input)
        result = await self.agent.run(prompt, deps=deps) if on_text is None else await run_agent_with_text_stream(self.agent, prompt, deps=deps, on_text=on_text)
        return ComtradeReportResponse(data=report_input, analysis=result.output, search=SearchEvidence(used=deps.search_trace.used, calls=deps.search_trace.calls))

    def extract_data_as_of(self, report: ComtradeReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_comtrade_period(session)
