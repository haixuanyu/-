from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from app.api.reports import generate_report
from app.rendering.registry import get_report_mapper
from app.reporting.freshness import calculate_freshness
from app.reporting.generation import GenerationResult
from app.reporting.registry import create_report_registry
from app.config import Settings
from app.sources.openmeteo.analytics import (
    calculate_land_forecast_stats,
    calculate_marine_forecast_stats,
)
from app.sources.openmeteo.mapper import map_openmeteo_report
from app.sources.openmeteo.models import (
    OpenMeteoLandForecast,
    OpenMeteoLandObservation,
    OpenMeteoMarineForecast,
    OpenMeteoMarineObservation,
)
from app.sources.openmeteo.schemas import (
    LandWeatherDay,
    MarineWeatherDay,
    OpenMeteoBriefResult,
)
from app.sources.openmeteo.service import OpenMeteoReportService


def land_observation() -> OpenMeteoLandObservation:
    return OpenMeteoLandObservation(
        location_code="shang", location_name="上海", latitude=Decimal("31.2"), longitude=Decimal("121.5"),
        period=date(2026, 8, 5), t_mean=Decimal("30.5"), t_max=Decimal("34.1"),
        t_min=Decimal("27.7"), precip=Decimal("7.7"), wind_max=Decimal("11.7"),
    )


def land_forecast(period: date) -> OpenMeteoLandForecast:
    return OpenMeteoLandForecast(
        location_code="shang", location_name="上海", latitude=Decimal("31.2"), longitude=Decimal("121.5"),
        period=period, fetched_at=date(2026, 8, 10), t_mean=Decimal("27.0"),
        t_max=Decimal("31.0"), t_min=Decimal("24.0"), precip=Decimal("2.0"), wind_max=Decimal("15.0"),
    )


def marine_observation() -> OpenMeteoMarineObservation:
    return OpenMeteoMarineObservation(
        location_code="cape", location_name="好望角", latitude=Decimal("-34.3"), longitude=Decimal("18.5"),
        period=date(2026, 8, 10), wave_height=Decimal("3.5"), wave_period=Decimal("9.1"),
        swell_wave_height=Decimal("3.0"), sst=Decimal("15.2"),
    )


def marine_forecast(period: date) -> OpenMeteoMarineForecast:
    return OpenMeteoMarineForecast(
        location_code="cape", location_name="好望角", latitude=Decimal("-34.3"), longitude=Decimal("18.5"),
        period=period, fetched_at=date(2026, 8, 10), wave_height=Decimal("3.4"),
        wave_period=Decimal("9.0"), swell_wave_height=Decimal("3.0"), sst=Decimal("15.3"),
    )


class FakeAgent:
    async def run(self, prompt: str, *, deps: object) -> SimpleNamespace:
        self.prompt = prompt
        self.deps = deps
        return SimpleNamespace(
            output=OpenMeteoBriefResult(
                summary="简报覆盖陆域和海洋地点。",
                land_weather_assessment="陆域预报包含温度、降水和风速。",
                marine_weather_assessment="海洋预报包含波高和海表温度。",
                key_points=["预报数据来自同一抓取快照。"],
            )
        )


class OpenMeteoAnalyticsTests(TestCase):
    def test_calculates_land_forecast_statistics(self) -> None:
        stats = calculate_land_forecast_stats([
            LandWeatherDay(period=date(2026, 8, 10), t_mean=20, precip=2, wind_max=10),
            LandWeatherDay(period=date(2026, 8, 11), t_mean=24, precip=3, wind_max=12),
        ])
        self.assertEqual(stats.mean_temperature, 22)
        self.assertEqual(stats.total_precipitation, 5)
        self.assertEqual(stats.max_wind, 12)

    def test_calculates_marine_forecast_statistics(self) -> None:
        stats = calculate_marine_forecast_stats([
            MarineWeatherDay(period=date(2026, 8, 10), wave_height=1.2, sst=22),
            MarineWeatherDay(period=date(2026, 8, 11), wave_height=2.4, sst=24),
        ])
        self.assertEqual(stats.max_wave_height, 2.4)
        self.assertEqual(stats.mean_sst, 23)


class OpenMeteoServiceTests(IsolatedAsyncioTestCase):
    async def test_service_builds_observations_forecasts_and_report_ir(self) -> None:
        agent = FakeAgent()
        with (
            patch("app.sources.openmeteo.service.list_latest_land_observations", return_value=[land_observation()]),
            patch("app.sources.openmeteo.service.list_latest_marine_observations", return_value=[marine_observation()]),
            patch("app.sources.openmeteo.service.list_latest_land_forecasts", return_value=[land_forecast(date(2026, 8, 10)), land_forecast(date(2026, 8, 11))]),
            patch("app.sources.openmeteo.service.list_latest_marine_forecasts", return_value=[marine_forecast(date(2026, 8, 10)), marine_forecast(date(2026, 8, 11))]),
            patch("app.sources.openmeteo.service.get_latest_openmeteo_data_as_of", return_value=date(2026, 8, 10)),
        ):
            response = await OpenMeteoReportService(agent).generate_report(Mock())

        self.assertIn("OPENMETEO_FACTS_JSON", agent.prompt)
        self.assertEqual(response.data.data_as_of, date(2026, 8, 10))
        self.assertEqual(response.data.land_forecasts[0].stats.total_precipitation, 4)
        self.assertFalse(response.search.used)
        self.assertIsNotNone(agent.deps.search_trace)
        chart_ids = [
            block.chart_id for block in map_openmeteo_report(response).blocks
            if getattr(block, "type", None) == "chart"
        ]
        self.assertEqual(chart_ids, ["openmeteo-land-temperature-chart", "openmeteo-marine-wave-chart"])


class OpenMeteoRegistrationTests(TestCase):
    def test_registers_mapper_and_daily_freshness(self) -> None:
        fake_agent = Mock()
        fake_agent.output_validator = Mock()
        settings = Settings(database_url="mysql+pymysql://unused:unused@localhost:3306/unused", deepseek_api_key="test-key")
        with patch("app.reporting.registry.create_agent", return_value=fake_agent):
            registry = create_report_registry(settings)

        self.assertEqual(registry.get("openmeteo").key, "openmeteo")
        self.assertIs(get_report_mapper("openmeteo"), map_openmeteo_report)
        freshness = calculate_freshness(source="openmeteo", data_as_of=date(2026, 8, 10), today=date(2026, 8, 12))
        self.assertEqual(freshness.status, "fresh")
        self.assertEqual(freshness.threshold_days, 2)


class OpenMeteoApiContractTests(IsolatedAsyncioTestCase):
    async def test_generic_generate_endpoint_accepts_openmeteo_source(self) -> None:
        expected = GenerationResult(source="openmeteo", status="generated", message="简报生成成功", report_id=10)
        with patch("app.api.reports.generate_report_if_needed", new=AsyncMock(return_value=expected)):
            result = await generate_report("openmeteo", session=Mock())

        self.assertEqual(result, expected)
