from pydantic_ai import Agent
from sqlmodel import Session
from datetime import date
from app.reporting.agent_stream import (
    TextStreamCallback,
    run_agent_with_text_stream,
)
from app.reporting.source import PreparedReport, ReportDataUnavailable
from app.sources.eia.prompt import build_eia_prompt
from app.sources.eia.repository import (
    list_henry_hub_prices,
    list_wti_prices,
    get_latest_series_period
)
from app.sources.eia.schemas import (
    EiaBriefResult,
    EiaReportInput,
    EiaReportResponse,
    PricePoint,
    PriceSeries,
)
from app.sources.eia.analytics import (
    calculate_price_stats,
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
"""
                  EiaReportService

                         │

              ┌──────────┴──────────┐
              ↓                     ↓

       list_wti_prices()    list_natural_gas_prices()

              ↓                     ↓

         eia_data               eia_data

              ↓                     ↓

        最近16周WTI           最近24月天然气

              └──────────┬──────────┘

                         ↓

                  EiaReportInput

                         ↓

                  build_eia_prompt()

                         ↓

                       Agent

                         ↓

                     DeepSeek

                         ↓

                  EiaBriefResult

                         ↓

                EiaReportResponse
                ┌────────┴────────┐
                ↓                 ↓
              data             analysis

"""

class EiaReportService:
    key = "eia"
    def __init__(
        self,
        agent: Agent,
    ):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        wti_rows = list_wti_prices(session)
        henry_hub_rows = list_henry_hub_prices(session)

        if not wti_rows:
            raise ReportDataUnavailable("没有找到 WTI 数据")
        if not henry_hub_rows:
            raise ReportDataUnavailable("没有找到天然气数据")

        wti_points = [
            PricePoint(
                period=row.period,
                value=float(row.value),
                unit=row.units or "",
            )
            for row in wti_rows
            if row.value is not None
        ]
        henry_hub_points = [
            PricePoint(
                period=row.period,
                value=float(row.value),
                unit=row.units or "",
            )
            for row in henry_hub_rows
            if row.value is not None
        ]

        if not wti_points or not henry_hub_points:
            raise ReportDataUnavailable("EIA 数据中没有可用的价格观测")

        report_input = EiaReportInput(
            wti=PriceSeries(
                name="WTI原油日度现货价格",
                frequency="daily",
                data=wti_points,
                stats=calculate_price_stats(wti_points),
            ),
            henry_hub=PriceSeries(
                name="Henry Hub天然气现货价格",
                frequency="daily",
                data=henry_hub_points,
                stats=calculate_price_stats(henry_hub_points),
            ),
        )
        return PreparedReport.from_input(
            source=self.key,
            report_input=report_input,
            data_as_of=max(
                report_input.wti.stats.latest_period,
                report_input.henry_hub.stats.latest_period,
            ),
        )

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> EiaReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = EiaReportInput.model_validate(
            prepared_report.report_input
        )

        # ================================================
        # 3. Prompt
        # ================================================

        prompt = build_eia_prompt(
            report_input
        )

        # ================================================
        # 4、创建本次 Run 的依赖：
        # ================================================
        deps = ReportAgentDeps(
            search_client=DDGSSearchClient(
                max_results=5,
            )
        )
        # ================================================
        # 5. Agent
        # ================================================

        if on_text is None:
            result = await self.agent.run(
                prompt,
                deps=deps,
            )
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )

        analysis: EiaBriefResult = (
            result.output
        )

        # ================================================
        # 6. 最终返回
        # ================================================

        return EiaReportResponse(
            data=report_input,
            analysis=analysis,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    def extract_data_as_of(
            self,
            report: EiaReportResponse,
    ) -> date:
        #两个系列最新日期里的最大值
        return max(
            report.data.wti.stats.latest_period,
            report.data.henry_hub.stats.latest_period,
        )

    def get_current_data_as_of(
            self,
            session: Session,
    ) -> date | None:

        wti_latest = get_latest_series_period(
            session,
            series_id="PET.RWTC.D",
        )

        gas_latest = get_latest_series_period(
            session,
            series_id="NG.RNGWHHD.D",
        )

        periods = [
            period
            for period in (
                wti_latest,
                gas_latest,
            )
            if period is not None
        ]

        if not periods:
            return None

        return max(periods)
