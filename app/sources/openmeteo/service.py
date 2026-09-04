from collections import defaultdict
from datetime import date

from pydantic_ai import Agent
from sqlmodel import Session
from app.reporting.agent_stream import (
    TextStreamCallback,
    run_agent_with_text_stream,
)
from app.reporting.source import PreparedReport, ReportDataUnavailable

from app.search.schemas import SearchEvidence
from app.search.client import DDGSSearchClient
from app.search.tool import ReportAgentDeps
from app.sources.openmeteo.analytics import (
    calculate_land_forecast_stats,
    calculate_marine_forecast_stats,
)
from app.sources.openmeteo.prompt import build_openmeteo_prompt
from app.sources.openmeteo.repository import (
    get_latest_openmeteo_data_as_of,
    list_latest_land_forecasts,
    list_latest_land_observations,
    list_latest_marine_forecasts,
    list_latest_marine_observations,
)
from app.sources.openmeteo.schemas import (
    LandForecastSeries,
    LandObservation,
    LandWeatherDay,
    MarineForecastSeries,
    MarineObservation,
    MarineWeatherDay,
    OpenMeteoReportInput,
    OpenMeteoReportResponse,
    WeatherLocation,
)


def _value(value: object) -> float | None:
    return float(value) if value is not None else None


def _location(row: object) -> WeatherLocation:
    return WeatherLocation(
        code=row.location_code,
        name=row.location_name,
        latitude=float(row.latitude),
        longitude=float(row.longitude),
    )


def _land_day(row: object) -> LandWeatherDay:
    return LandWeatherDay(
        period=row.period,
        t_mean=_value(row.t_mean),
        t_max=_value(row.t_max),
        t_min=_value(row.t_min),
        precip=_value(row.precip),
        wind_max=_value(row.wind_max),
        sunshine_duration=_value(row.sunshine_duration),
    )


def _marine_day(row: object) -> MarineWeatherDay:
    return MarineWeatherDay(
        period=row.period,
        wave_height=_value(row.wave_height),
        wave_period=_value(row.wave_period),
        swell_wave_height=_value(row.swell_wave_height),
        sst=_value(row.sst),
    )


def _has_land_values(day: LandWeatherDay) -> bool:
    return any(
        value is not None
        for value in (
            day.t_mean,
            day.t_max,
            day.t_min,
            day.precip,
            day.wind_max,
            day.sunshine_duration,
        )
    )


def _has_marine_values(day: MarineWeatherDay) -> bool:
    return any(
        value is not None
        for value in (
            day.wave_height,
            day.wave_period,
            day.swell_wave_height,
            day.sst,
        )
    )


class OpenMeteoReportService:
    key = "openmeteo"

    def __init__(self, agent: Agent):
        self.agent = agent

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport:
        land_observation_rows = list_latest_land_observations(session)
        marine_observation_rows = list_latest_marine_observations(session)
        land_forecast_rows = list_latest_land_forecasts(session, horizon_days=7)
        marine_forecast_rows = list_latest_marine_forecasts(session, horizon_days=7)
        data_as_of = get_latest_openmeteo_data_as_of(session)

        if data_as_of is None:
            raise ReportDataUnavailable("Open-Meteo数据库没有可用于生成简报的数据")

        land_observations = []
        for row in land_observation_rows:
            day = _land_day(row)
            if _has_land_values(day):
                land_observations.append(
                    LandObservation(location=_location(row), data=day)
                )

        marine_observations = []
        for row in marine_observation_rows:
            day = _marine_day(row)
            if _has_marine_values(day):
                marine_observations.append(
                    MarineObservation(location=_location(row), data=day)
                )

        land_forecasts = self._build_land_forecasts(land_forecast_rows)
        marine_forecasts = self._build_marine_forecasts(marine_forecast_rows)

        if not (
            land_observations
            or marine_observations
            or land_forecasts
            or marine_forecasts
        ):
            raise ReportDataUnavailable("Open-Meteo数据库没有可读取的观测或预报数据")

        report_input = OpenMeteoReportInput(
            data_as_of=data_as_of,
            land_observations=land_observations,
            marine_observations=marine_observations,
            land_forecasts=land_forecasts,
            marine_forecasts=marine_forecasts,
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
    ) -> OpenMeteoReportResponse:
        prepared_report = prepared or self.prepare_report(session)
        report_input = OpenMeteoReportInput.model_validate(
            prepared_report.report_input
        )
        deps = ReportAgentDeps(search_client=DDGSSearchClient(max_results=5))
        prompt = build_openmeteo_prompt(report_input)
        if on_text is None:
            result = await self.agent.run(prompt, deps=deps)
        else:
            result = await run_agent_with_text_stream(
                self.agent,
                prompt,
                deps=deps,
                on_text=on_text,
            )
        return OpenMeteoReportResponse(
            data=report_input,
            analysis=result.output,
            search=SearchEvidence(
                used=deps.search_trace.used,
                calls=deps.search_trace.calls,
            ),
        )

    @staticmethod
    def _build_land_forecasts(rows: list[object]) -> list[LandForecastSeries]:
        grouped: dict[str, list[object]] = defaultdict(list)
        for row in rows:
            day = _land_day(row)
            if _has_land_values(day):
                grouped[row.location_code].append(row)
        return [
            LandForecastSeries(
                location=_location(group_rows[0]),
                fetched_at=group_rows[0].fetched_at,
                data=[_land_day(row) for row in group_rows],
                stats=calculate_land_forecast_stats([_land_day(row) for row in group_rows]),
            )
            for group_rows in grouped.values()
        ]

    @staticmethod
    def _build_marine_forecasts(rows: list[object]) -> list[MarineForecastSeries]:
        grouped: dict[str, list[object]] = defaultdict(list)
        for row in rows:
            day = _marine_day(row)
            if _has_marine_values(day):
                grouped[row.location_code].append(row)
        return [
            MarineForecastSeries(
                location=_location(group_rows[0]),
                fetched_at=group_rows[0].fetched_at,
                data=[_marine_day(row) for row in group_rows],
                stats=calculate_marine_forecast_stats([_marine_day(row) for row in group_rows]),
            )
            for group_rows in grouped.values()
        ]

    def extract_data_as_of(self, report: OpenMeteoReportResponse) -> date:
        return report.data.data_as_of

    def get_current_data_as_of(self, session: Session) -> date | None:
        return get_latest_openmeteo_data_as_of(session)
