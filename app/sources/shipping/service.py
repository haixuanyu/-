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
from app.sources.shipping.analytics import calculate_index_stats
from app.sources.shipping.prompt import build_shipping_prompt
from app.sources.shipping.repository import (
    get_latest_shipping_period,
    list_shipping_indices,
)
from app.sources.shipping.schemas import (
    ShippingIndexPoint,
    ShippingIndexSeries,
    ShippingReportInput,
    ShippingReportResponse,
)


INDEX_FIELDS = (
    ("scfi", "SCFI（上海出口集装箱运价指数）"),
    ("ccfi", "CCFI（中国出口集装箱运价综合指数）"),
)


class ShippingReportService:
    key = "shipping"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        rows = list_shipping_indices(session, limit=26)
        if not rows:
            raise ReportDataUnavailable("航运指数数据库没有可用于生成简报的数据")

        indices: list[ShippingIndexSeries] = []
        for code, name in INDEX_FIELDS:
            points = [
                ShippingIndexPoint(period=row.period, value=float(value))
                for row in rows
                if (value := getattr(row, code)) is not None
            ]
            if points:
                indices.append(
                    ShippingIndexSeries(
                        code=code,
                        name=name,
                        data=points,
                        stats=calculate_index_stats(points),
                    )
                )

        if not indices:
            raise ReportDataUnavailable("航运指数数据库没有有效的 SCFI 或 CCFI 序列")

        data_as_of = max(series.stats.latest_period for series in indices)
        report_input = ShippingReportInput(
            data_as_of=data_as_of,
            indices=indices,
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
    ) -> ShippingReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = ShippingReportInput.model_validate(
            prepared_report.report_input
        )
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_shipping_prompt(report_input)
        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )
        return ShippingReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    def extract_data_as_of(self, report: ShippingReportResponse):
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session):
        return get_latest_shipping_period(session)
