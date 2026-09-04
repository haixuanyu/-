from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from app.config import Settings
from app.api.reports import generate_report
from app.rendering.registry import get_report_mapper
from app.reporting.freshness import calculate_freshness
from app.reporting.generation import GenerationResult
from app.reporting.registry import create_report_registry
from app.sources.fao.analytics import calculate_index_stats
from app.sources.fao.mapper import map_fao_report
from app.sources.fao.models import FaoFoodPriceIndex
from app.sources.fao.schemas import FaoBriefResult, FaoIndexPoint
from app.sources.fao.service import FaoReportService


def build_row(period: date, food_index: str, oils_index: str) -> FaoFoodPriceIndex:
    return FaoFoodPriceIndex(
        period=period,
        food_index=Decimal(food_index),
        meat_index=Decimal("120.0"),
        dairy_index=Decimal("110.0"),
        cereals_index=Decimal("115.0"),
        oils_index=Decimal(oils_index),
        sugar_index=Decimal("90.0"),
    )


class FakeAgent:
    def __init__(self) -> None:
        self.prompt = ""

    async def run(self, prompt: str, *, deps: object) -> SimpleNamespace:
        self.prompt = prompt
        return SimpleNamespace(
            output=FaoBriefResult(
                summary="食品价格总指数温和上升。",
                food_price_analysis="植物油指数高于其他分项。",
                key_points=["总指数较上月上升。"],
            )
        )


class FaoAnalyticsTests(TestCase):
    def test_calculates_monthly_changes(self) -> None:
        stats = calculate_index_stats(
            [
                FaoIndexPoint(period=date(2026, 6, 1), value=100.0),
                FaoIndexPoint(period=date(2026, 7, 1), value=105.0),
            ]
        )

        self.assertEqual(stats.latest_value, 105.0)
        self.assertEqual(stats.latest_change_pct, 5.0)
        self.assertIsNone(stats.yoy_change_pct)
        self.assertEqual(stats.z_score, 1.0)
        self.assertEqual(stats.window_change_pct, 5.0)

    def test_calculates_same_month_year_over_year_change_and_z_score(self) -> None:
        points = [
            FaoIndexPoint(period=date(2025, month, 1), value=100.0 + month)
            for month in range(1, 13)
        ]
        points.append(FaoIndexPoint(period=date(2026, 1, 1), value=130.0))

        stats = calculate_index_stats(points)

        self.assertEqual(stats.yoy_change_pct, 28.71)
        self.assertIsNotNone(stats.z_score)
        self.assertGreater(stats.z_score, 2.0)

    def test_returns_none_for_unavailable_yoy_or_zero_variance_z_score(self) -> None:
        points = [
            FaoIndexPoint(period=date(2025, month, 1), value=100.0)
            for month in range(2, 13)
        ]
        points.append(FaoIndexPoint(period=date(2026, 1, 1), value=100.0))

        stats = calculate_index_stats(points)

        self.assertIsNone(stats.yoy_change_pct)
        self.assertIsNone(stats.z_score)


class FaoServiceAndRenderingTests(IsolatedAsyncioTestCase):
    async def test_service_builds_all_available_index_series_and_render_ir(self) -> None:
        agent = FakeAgent()
        rows = [
            build_row(date(2026, 6, 1), "130.3", "192.0"),
            build_row(date(2026, 7, 1), "131.1", "195.7"),
        ]

        with patch(
            "app.sources.fao.service.list_fao_food_price_indices",
            return_value=rows,
        ):
            response = await FaoReportService(agent).generate_report(session=Mock())

        self.assertIn("FAO_FACTS_JSON", agent.prompt)
        self.assertEqual(response.data.data_as_of, date(2026, 7, 1))
        self.assertEqual([series.code for series in response.data.indices], [
            "food", "meat", "dairy", "cereals", "oils", "sugar"
        ])
        self.assertEqual(response.data.indices[0].stats.latest_change_pct, 0.61)

        report_ir = map_fao_report(response)
        chart_ids = [
            block.chart_id
            for block in report_ir.blocks
            if getattr(block, "type", None) == "chart"
        ]
        self.assertEqual(chart_ids, ["fao-food-index-chart", "fao-component-index-chart"])
        self.assertEqual(report_ir.title, "FAO 全球食品价格简报")


class FaoRegistrationTests(TestCase):
    def test_registry_and_mapper_register_fao(self) -> None:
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
        self.assertEqual(registry.get("fao").key, "fao")
        self.assertIs(get_report_mapper("fao"), map_fao_report)

    def test_fao_uses_a_monthly_freshness_threshold(self) -> None:
        freshness = calculate_freshness(
            source="fao",
            data_as_of=date(2026, 7, 1),
            today=date(2026, 8, 15),
        )

        self.assertEqual(freshness.threshold_days, 45)
        self.assertEqual(freshness.status, "fresh")


class FaoApiContractTests(IsolatedAsyncioTestCase):
    async def test_generic_generate_endpoint_accepts_fao_source(self) -> None:
        expected = GenerationResult(
            source="fao",
            status="generated",
            message="简报生成成功",
            report_id=9,
        )

        with patch(
            "app.api.reports.generate_report_if_needed",
            new=AsyncMock(return_value=expected),
        ):
            result = await generate_report("fao", session=Mock())

        self.assertEqual(result, expected)
