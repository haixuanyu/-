from pydantic_ai import Agent
from sqlmodel import Session
from datetime import date
from app.reporting.agent_stream import (
    TextStreamCallback,
    run_agent_with_text_stream,
)
from app.reporting.source import PreparedReport, ReportDataUnavailable
from app.sources.gdacs.prompt import (
    build_gdacs_prompt,
)
from app.sources.gdacs.repository import (
    list_recent_disasters,
    get_latest_event_date
)
from app.sources.gdacs.schemas import (
    GdacsEventInput,
    GdacsReportInput,
    GdacsReportResponse,
)
from app.sources.gdacs.analytics import (
    calculate_gdacs_statistics,
)
from app.search.client import (
    DDGSSearchClient,
)

from app.search.schemas import (
    SearchEvidence,
)

from app.search.tool import (
    ReportAgentDeps,
)

class GdacsReportService:

    key = "gdacs"

    def __init__(
        self,
        agent: Agent,
    ):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        latest_date = get_latest_event_date(session)
        if latest_date is None:
            raise ReportDataUnavailable("GDACS数据库没有事件数据")

        rows = list_recent_disasters(session, window_days=7, limit=30)
        events = [
            GdacsEventInput(
                event_id=row.eventid,
                event_type=row.eventtype,
                name=row.eventname or row.name,
                country=row.country,
                affected_country=row.affected_country_name,
                alert_level=row.alertlevel,
                alert_score=(
                    float(row.alertscore)
                    if row.alertscore is not None
                    else None
                ),
                severity=(
                    float(row.severity)
                    if row.severity is not None
                    else None
                ),
                severity_text=row.severity_text,
                severity_unit=row.severity_unit,
                from_date=row.fromdate,
                to_date=row.todate,
                is_current=row.iscurrent,
                latitude=(
                    float(row.latitude)
                    if row.latitude is not None
                    else None
                ),
                longitude=(
                    float(row.longitude)
                    if row.longitude is not None
                    else None
                ),
                description=row.description,
            )
            for row in rows
        ]
        if not events:
            raise ReportDataUnavailable("GDACS数据库没有可用于生成简报的近期事件")

        report_input = GdacsReportInput(
            window_days=7,
            data_as_of=latest_date,
            statistics=calculate_gdacs_statistics(events),
            events=events,
        )
        return PreparedReport.from_input(
            source=self.key,
            report_input=report_input,
            data_as_of=latest_date.date(),
        )

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> GdacsReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = GdacsReportInput.model_validate(
            prepared_report.report_input
        )
        prompt = build_gdacs_prompt(report_input)
        deps = ReportAgentDeps(
            search_client=DDGSSearchClient(max_results=5)
        )

        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )

        return GdacsReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    def extract_data_as_of(
            self,
            report: GdacsReportResponse,
    ) -> date:
        return report.data.data_as_of.date()

    def get_current_data_as_of(
            self,
            session: Session,
    ) -> date | None:

        latest = get_latest_event_date(
            session
        )

        if latest is None:
            return None

        return latest.date()
