from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from app.config import Settings
from app.reporting.freshness import calculate_freshness
from app.reporting.registry import create_report_registry
from app.rendering.registry import get_report_mapper
from app.sources.gscpi.analytics import calculate_gscpi_stats
from app.sources.gscpi.mapper import map_gscpi_report
from app.sources.gscpi.models import GscpiObservation
from app.sources.gscpi.schemas import GscpiBriefResult, GscpiPoint
from app.sources.gscpi.service import GscpiReportService
from app.sources.shipping.analytics import calculate_index_stats
from app.sources.shipping.mapper import map_shipping_report
from app.sources.shipping.models import ShippingIndex
from app.sources.shipping.schemas import ShippingBriefResult, ShippingIndexPoint
from app.sources.shipping.service import ShippingReportService


class FakeShippingAgent:
    def __init__(self) -> None:
        self.prompt = ""

    async def run(self, prompt: str, *, deps: object) -> SimpleNamespace:
        self.prompt = prompt
        return SimpleNamespace(
            output=ShippingBriefResult(
                summary="两项航运指数均以数据库记录为准。",
                freight_market_assessment="SCFI 反映近期上海出口市场变化。",
                index_divergence_assessment="SCFI 与 CCFI 的水平不可直接互换。",
                key_points=["继续观察后续周度变化。"],
            )
        )


class FakeGscpiAgent:
    def __init__(self) -> None:
        self.prompt = ""

    async def run(self, prompt: str, *, deps: object) -> SimpleNamespace:
        self.prompt = prompt
        return SimpleNamespace(
            output=GscpiBriefResult(
                summary="全球供应链压力高于历史平均水平。",
                pressure_assessment="最新值为正，应按 Z-score 解读。",
                trend_assessment="月度变化使用点数表示。",
                key_points=["不得把点数变化写成百分比。"],
            )
        )


class SupplyChainAnalyticsTests(TestCase):
    def test_shipping_calculates_percentage_changes_and_range(self) -> None:
        stats = calculate_index_stats(
            [
                ShippingIndexPoint(period=date(2026, 7, 31), value=1000),
                ShippingIndexPoint(period=date(2026, 8, 7), value=1100),
                ShippingIndexPoint(period=date(2026, 8, 14), value=1210),
            ]
        )

        self.assertEqual(stats.latest_change_pct, 10)
        self.assertEqual(stats.window_change_pct, 21)
        self.assertEqual((stats.window_min, stats.window_max), (1000, 1210))

    def test_gscpi_uses_point_changes_for_z_score(self) -> None:
        stats = calculate_gscpi_stats(
            [
                GscpiPoint(period=date(2026, 5, 31), value=-0.2),
                GscpiPoint(period=date(2026, 6, 30), value=1.2),
                GscpiPoint(period=date(2026, 7, 31), value=0.8),
            ]
        )

        self.assertEqual(stats.latest_change_points, -0.4)
        self.assertEqual(stats.window_change_points, 1.0)
        self.assertEqual(stats.positive_observation_count, 2)


class SupplyChainServiceTests(IsolatedAsyncioTestCase):
    async def test_shipping_builds_both_series_and_two_charts(self) -> None:
        rows = [
            ShippingIndex(
                period=date(2026, 8, 7),
                scfi=Decimal("3276.14"),
                ccfi=Decimal("1839.61"),
            ),
            ShippingIndex(
                period=date(2026, 8, 14),
                scfi=Decimal("3355.24"),
                ccfi=Decimal("1846.96"),
            ),
        ]
        agent = FakeShippingAgent()
        with patch(
            "app.sources.shipping.service.list_shipping_indices",
            return_value=rows,
        ):
            response = await ShippingReportService(agent).generate_report(Mock())

        self.assertIn("SHIPPING_FACTS_JSON", agent.prompt)
        self.assertEqual(response.data.data_as_of, date(2026, 8, 14))
        self.assertEqual([series.code for series in response.data.indices], ["scfi", "ccfi"])
        chart_ids = [
            block.chart_id
            for block in map_shipping_report(response).blocks
            if getattr(block, "type", None) == "chart"
        ]
        self.assertEqual(
            chart_ids,
            ["shipping-scfi-trend-chart", "shipping-ccfi-trend-chart"],
        )

    async def test_gscpi_builds_monthly_series_and_chart(self) -> None:
        rows = [
            GscpiObservation(
                period=date(2026, 6, 30),
                gscpi=Decimal("1.19"),
            ),
            GscpiObservation(
                period=date(2026, 7, 31),
                gscpi=Decimal("0.79"),
            ),
        ]
        agent = FakeGscpiAgent()
        with patch(
            "app.sources.gscpi.service.list_gscpi_observations",
            return_value=rows,
        ):
            response = await GscpiReportService(agent).generate_report(Mock())

        self.assertIn("GSCPI_FACTS_JSON", agent.prompt)
        self.assertEqual(response.data.stats.latest_change_points, -0.4)
        chart_ids = [
            block.chart_id
            for block in map_gscpi_report(response).blocks
            if getattr(block, "type", None) == "chart"
        ]
        self.assertEqual(chart_ids, ["gscpi-trend-chart"])


class SupplyChainRegistrationTests(TestCase):
    def test_registry_mappers_and_freshness_cover_ten_sources(self) -> None:
        fake_agent = Mock()
        fake_agent.output_validator = Mock()
        settings = Settings(
            database_url="mysql+pymysql://unused:unused@localhost:3306/unused",
            deepseek_api_key="test-key",
        )
        with patch("app.reporting.registry.create_agent", return_value=fake_agent):
            registry = create_report_registry(settings)

        self.assertEqual(
            registry.keys(),
            ["eia", "gdacs", "fao", "openmeteo", "epu", "shipping", "gscpi", "worldbank", "bdi", "comtrade"],
        )
        self.assertIs(get_report_mapper("shipping"), map_shipping_report)
        self.assertIs(get_report_mapper("gscpi"), map_gscpi_report)
        self.assertEqual(
            calculate_freshness(
                source="shipping",
                data_as_of=date(2026, 8, 14),
                today=date(2026, 8, 25),
            ).threshold_days,
            14,
        )
        self.assertEqual(
            calculate_freshness(
                source="gscpi",
                data_as_of=date(2026, 7, 31),
                today=date(2026, 8, 25),
            ).threshold_days,
            45,
        )
