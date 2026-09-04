from datetime import date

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
from app.sources.fao.analytics import calculate_index_stats
from app.sources.fao.prompt import build_fao_prompt
from app.sources.fao.repository import (
    FAO_INDEX_FIELDS,
    get_latest_fao_period,
    list_fao_food_price_indices,
)
from app.sources.fao.schemas import (
    FaoIndexPoint,
    FaoIndexSeries,
    FaoReportInput,
    FaoReportResponse,
)


class FaoReportService:
    key = "fao"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        rows = list_fao_food_price_indices(session, limit=13)
        if not rows:
            raise ReportDataUnavailable("FAO数据库没有食品价格指数数据")

        indices: list[FaoIndexSeries] = []
        for code, name, field_name in FAO_INDEX_FIELDS:
            points = [
                FaoIndexPoint(period=row.period, value=float(value))
                for row in rows
                if row.period is not None
                and (value := getattr(row, field_name)) is not None
            ]
            if points:
                indices.append(
                    FaoIndexSeries(
                        code=code,
                        name=name,
                        data=points,
                        stats=calculate_index_stats(points),
                    )
                )

        if not any(index.code == "food" for index in indices):
            raise ReportDataUnavailable("FAO数据库没有食品价格总指数数据")

        data_as_of = max(index.stats.latest_period for index in indices)
        report_input = FaoReportInput(data_as_of=data_as_of, indices=indices)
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
    ) -> FaoReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = FaoReportInput.model_validate(
            prepared_report.report_input
        )
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_fao_prompt(report_input)
        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )

        return FaoReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    def extract_data_as_of(self, report: FaoReportResponse) -> date:
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session) -> date | None:
        return get_latest_fao_period(session)
