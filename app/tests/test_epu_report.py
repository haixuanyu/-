from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from app.api.reports import generate_report
from app.config import Settings
from app.reporting.freshness import calculate_freshness
from app.reporting.generation import GenerationResult
from app.reporting.registry import create_report_registry
from app.rendering.registry import get_report_mapper
from app.sources.epu.analytics import calculate_index_stats
from app.sources.epu.mapper import map_epu_report
from app.sources.epu.models import EconomicPolicyUncertainty
from app.sources.epu.schemas import EpuBriefResult, EpuIndexPoint
from app.sources.epu.service import EpuReportService


def build_row(country: str, period: date, value: str) -> EconomicPolicyUncertainty:
    return EconomicPolicyUncertainty(country=country, period=period, epu=Decimal(value))


class FakeAgent:
    async def run(self, prompt: str, deps: object) -> SimpleNamespace:
        self.prompt = prompt
        return SimpleNamespace(
            output=EpuBriefResult(
                summary="全球政策不确定性指数按月更新。",
                global_assessment="Global 指数走势以数据库输入为准。",
                country_comparison="各国横向比较仅覆盖同月更新的序列。",
                key_points=["指数越高表示文本所反映的不确定性越高。"],
            )
        )


class EpuAnalyticsTests(TestCase):
    def test_calculates_monthly_and_window_changes(self) -> None:
        stats = calculate_index_stats([
            EpuIndexPoint(period=date(2026, 4, 1), value=100),
            EpuIndexPoint(period=date(2026, 5, 1), value=125),
            EpuIndexPoint(period=date(2026, 6, 1), value=150),
        ])
        self.assertEqual(stats.latest_change_pct, 20)
        self.assertEqual(stats.window_change_pct, 50)


class EpuServiceTests(IsolatedAsyncioTestCase):
    async def test_service_builds_global_and_country_comparison(self) -> None:
        rows = {
            "Global": [
                build_row("Global", date(2026, 5, 1), "250"),
                build_row("Global", date(2026, 6, 1), "275"),
            ],
            "US": [
                build_row("US", date(2026, 5, 1), "200"),
                build_row("US", date(2026, 6, 1), "240"),
            ],
            "China": [
                build_row("China", date(2026, 5, 1), "280"),
                build_row("China", date(2026, 6, 1), "260"),
            ],
        }
        agent = FakeAgent()
        with (
            patch("app.sources.epu.service.get_latest_epu_period", return_value=date(2026, 6, 1)),
            patch("app.sources.epu.service.list_current_epu_countries", return_value=list(rows)),
            patch("app.sources.epu.service.list_epu_indices", return_value=rows),
        ):
            response = await EpuReportService(agent).generate_report(Mock())

        self.assertEqual(response.data.data_as_of, date(2026, 6, 1))
        self.assertEqual(len(response.data.latest_country_snapshots), 2)
        self.assertIn("EPU_FACTS_JSON", agent.prompt)
        chart_ids = [
            block.chart_id
            for block in map_epu_report(response).blocks
            if getattr(block, "type", None) == "chart"
        ]
        self.assertEqual(chart_ids, ["epu-global-trend-chart", "epu-country-comparison-chart"])


class EpuRegistrationTests(TestCase):
    def test_registers_epu_mapper_and_monthly_freshness(self) -> None:
        fake_agent = Mock()
        fake_agent.output_validator = Mock()
        settings = Settings(
            database_url="mysql+pymysql://unused:unused@localhost:3306/unused",
            deepseek_api_key="test-key",
        )
        with patch("app.reporting.registry.create_agent", return_value=fake_agent):
            registry = create_report_registry(settings)

        self.assertEqual(registry.get("epu").key, "epu")
        self.assertIs(get_report_mapper("epu"), map_epu_report)
        freshness = calculate_freshness(
            source="epu", data_as_of=date(2026, 6, 1), today=date(2026, 8, 18)
        )
        self.assertEqual(freshness.status, "fresh")
        self.assertEqual(freshness.threshold_days, 90)


class EpuApiContractTests(IsolatedAsyncioTestCase):
    async def test_generic_generate_endpoint_accepts_epu_source(self) -> None:
        expected = GenerationResult(source="epu", status="generated", message="简报生成成功", report_id=11)
        with patch("app.api.reports.generate_report_if_needed", new=AsyncMock(return_value=expected)):
            result = await generate_report("epu", session=Mock())

        self.assertEqual(result, expected)
