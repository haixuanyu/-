from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from app.config import Settings
from sqlmodel import SQLModel, Session, create_engine

from app.reporting.freshness import calculate_freshness
from app.sources.bdi.analytics import calculate_bdi_stats
from app.sources.bdi.models import BdiObservation
from app.sources.bdi.schemas import BdiBriefResult, BdiPoint
from app.sources.bdi.service import BdiReportService
from app.sources.comtrade.analytics import calculate_comtrade_stats
from app.sources.comtrade.mapper import map_comtrade_report
from app.sources.comtrade.models import ComtradeObservation
from app.sources.comtrade.repository import build_comtrade_report_input
from app.sources.comtrade.schemas import ComtradeBriefResult, ComtradePoint, ComtradeReportResponse
from app.sources.worldbank.analytics import calculate_price_stats
from app.sources.worldbank.models import WorldBankObservation
from app.sources.worldbank.repository import list_worldbank_prices
from app.sources.worldbank.schemas import WorldBankBriefResult, WorldBankPricePoint
from app.sources.worldbank.service import WorldBankReportService
from server.bdi_import import BdiImportValidationError, import_bdi_records, parse_bdi_csv
from app.scheduler.jobs import _selected_report_sources


class ExtendedReportAnalyticsTests(TestCase):
    def test_worldbank_single_point_and_zero_base_are_explicit(self):
        stats = calculate_price_stats([WorldBankPricePoint(period=date(2026, 1, 1), value=0)])
        self.assertIsNone(stats.latest_change_pct)
        self.assertIsNone(stats.window_change_pct)
        self.assertEqual(stats.window_min, 0)

    def test_bdi_stats_are_percentages_and_keep_single_point_safe(self):
        stats = calculate_bdi_stats([
            BdiPoint(period=date(2026, 8, 1), value=0),
            BdiPoint(period=date(2026, 8, 3), value=100),
        ])
        self.assertIsNone(stats.latest_change_pct)
        self.assertIsNone(stats.window_change_pct)
        self.assertEqual(calculate_bdi_stats([BdiPoint(period=date(2026, 8, 3), value=100)]).observation_count, 1)

    def test_comtrade_keeps_unit_and_frequency_groups_separate_and_sums_partners(self):
        observations = [
            ComtradeObservation(commodity="corn", period=date(2026, 1, 1), value=10, unit="metric_ton", flow="imports", measure="quantity", frequency="monthly", partner="巴西"),
            ComtradeObservation(commodity="corn", period=date(2026, 1, 1), value=20, unit="metric_ton", flow="imports", measure="quantity", frequency="monthly", partner="美国"),
            ComtradeObservation(commodity="corn", period=date(2026, 2, 1), value=200, unit="USD", flow="imports", measure="value", frequency="annual", partner="全球", is_world_total=True),
        ]
        report_input = build_comtrade_report_input(observations)
        self.assertIsNotNone(report_input)
        self.assertEqual(len(report_input.series), 2)
        quantity = next(item for item in report_input.series if item.measure == "quantity")
        self.assertEqual(quantity.data[0].value, 30)
        self.assertTrue(quantity.derived_totals)
        self.assertEqual(report_input.partner_snapshots[0].partners[0].partner, "美国")
        self.assertEqual(report_input.flow_totals[0].name, "全部商品")
        self.assertEqual(report_input.flow_totals[0].value, 30)
        self.assertEqual(calculate_comtrade_stats([ComtradePoint(period=date(2026, 1, 1), value=0)]).window_change_pct, None)

    def test_empty_comtrade_data_returns_no_report_input(self):
        self.assertIsNone(build_comtrade_report_input([]))


class ExtendedReportRepositoryTests(TestCase):
    def test_worldbank_repository_keeps_latest_24_actual_points(self):
        rows = [
            SimpleNamespace(sub_category="corn", period=date(2024, month, 1), value=float(month), unit="USD/ton", geo_scale="global", raw_metadata={})
            for month in range(1, 13)
        ] + [
            SimpleNamespace(sub_category="corn", period=date(2025, month, 1), value=float(12 + month), unit="USD/ton", geo_scale="global", raw_metadata={})
            for month in range(1, 13)
        ] + [
            SimpleNamespace(sub_category="corn", period=date(2023, 12, 1), value=99, unit="USD/ton", geo_scale="global", raw_metadata={})
        ]
        with patch("app.sources.worldbank.repository.list_material_records", return_value=rows):
            result = list_worldbank_prices(Mock(), limit_per_commodity=24)
        self.assertEqual(len(result["corn"]), 24)
        self.assertEqual(result["corn"][0].period, date(2024, 1, 1))
        self.assertEqual(result["corn"][-1].period, date(2025, 12, 1))


class ExtendedReportServiceTests(IsolatedAsyncioTestCase):
    async def test_worldbank_service_uses_db_facts_without_upstream_fetch(self):
        rows = {"corn": [WorldBankObservation(commodity="corn", period=date(2026, 7, 1), value=220, unit="USD/ton")]}
        agent = Mock()
        agent.run = Mock(return_value=None)
        async def run(prompt, *, deps):
            self.assertIn("WORLD_BANK_FACTS_JSON", prompt)
            return SimpleNamespace(output=WorldBankBriefResult(summary="x", commodity_market_assessment="x", cross_commodity_assessment="x", key_points=[], external_findings=[]))

        agent.run = run
        with patch("app.sources.worldbank.service.list_worldbank_prices", return_value=rows):
            response = await WorldBankReportService(agent).generate_report(Mock())
        self.assertEqual(response.data.data_as_of, date(2026, 7, 1))

    async def test_bdi_service_builds_recent_series_and_chart_contract(self):
        class Agent:
            async def run(self, prompt, *, deps):
                return SimpleNamespace(output=BdiBriefResult(summary="s", dry_bulk_market_assessment="m", trend_assessment="t", key_points=[]))

        rows = [BdiObservation(period=date(2026, 8, 3), value=Decimal("120"))]
        with patch("app.sources.bdi.service.list_bdi_observations", return_value=rows):
            response = await BdiReportService(Agent()).generate_report(Mock())
        self.assertEqual(response.data.stats.latest_value, 120)


class BdiImportTests(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_csv_rejects_duplicate_dates_and_invalid_values(self):
        with self.assertRaises(BdiImportValidationError):
            parse_bdi_csv(StringIO("period,value\n2026-08-01,100\n2026-08-01,101\n"))
        with self.assertRaises(BdiImportValidationError):
            parse_bdi_csv(StringIO("period,value\n2026-08-02,-1\n"))

    def test_csv_accepts_bom_and_whitespace_in_headers(self):
        records = parse_bdi_csv(StringIO("\ufeff period , value \n2026-08-03,101\n"))
        self.assertEqual(records[0].period, date(2026, 8, 3))
        self.assertEqual(records[0].value, Decimal("101"))

    def test_import_is_idempotent_and_updates_same_period(self):
        first = parse_bdi_csv(StringIO("period,value,source,source_url,release_date\n2026-08-01,100,feed,,2026-08-02\n"))
        with Session(self.engine) as session:
            self.assertEqual(import_bdi_records(first, session=session).inserted, 1)
        with Session(self.engine) as session:
            self.assertEqual(import_bdi_records(first, session=session).unchanged, 1)
        revised = parse_bdi_csv(StringIO("period,value,source,source_url,release_date\n2026-08-01,105,feed,,2026-08-02\n"))
        with Session(self.engine) as session:
            self.assertEqual(import_bdi_records(revised, session=session).updated, 1)
            self.assertEqual(session.get(BdiObservation, 1).value, Decimal("105"))

    def test_migration_and_template_cover_fact_table(self):
        self.assertIn("fact_bdi.sql", __import__("server.migrate_reports", fromlist=["SQL_FILES"]).SQL_FILES)
        self.assertEqual(Path("datasources/bdi.template.csv").read_text(encoding="utf-8").strip(), "period,value,source,source_url,release_date")


class SchedulerSelectionTests(TestCase):
    def test_blank_scheduler_allowlist_defaults_to_all_sources(self):
        settings = Settings(
            database_url="sqlite:///reports-test.db",
            report_scheduler_sources="   ",
        )
        self.assertIsNone(settings.get_report_scheduler_sources())

    def test_scheduler_allowlist_deduplicates_and_skips_unknown_sources(self):
        registry = SimpleNamespace(keys=lambda: ["eia", "bdi"])
        with self.assertLogs("app.scheduler.jobs", level="WARNING") as logs:
            selected = _selected_report_sources(registry, ("bdi", "unknown", "bdi"))
        self.assertEqual(selected, ["bdi"])
        self.assertIn("Unknown report scheduler source skipped", "".join(logs.output))

    def test_new_source_freshness_thresholds_match_the_data_cadence(self):
        expected = {"worldbank": 45, "bdi": 7, "comtrade": 75}
        for source, threshold in expected.items():
            info = calculate_freshness(
                source=source,
                data_as_of=date(2026, 8, 1),
                today=date(2026, 8, 1) + timedelta(days=threshold),
            )
            self.assertEqual(info.threshold_days, threshold)
            self.assertEqual(info.status, "fresh")


class ComtradeMapperTests(TestCase):
    def test_mapper_creates_chart_blocks_for_comtrade_series(self):
        from app.sources.comtrade.schemas import ComtradeBriefResult, ComtradeReportInput, ComtradeSeries, ComtradeStats

        stats = ComtradeStats(observation_count=1, latest_period=date(2026, 1, 1), latest_value=10, window_start_period=date(2026, 1, 1), window_start_value=10, window_min=10, window_max=10)
        data = ComtradeReportInput(data_as_of=date(2026, 1, 1), series=[ComtradeSeries(series_id="corn-imports-quantity-metric-ton-monthly", commodity="corn", name="玉米", flow="imports", measure="quantity", unit="metric_ton", frequency="monthly", data=[ComtradePoint(period=date(2026, 1, 1), value=10)], stats=stats)])
        report = ComtradeReportResponse(data=data, analysis=ComtradeBriefResult(summary="s", trade_momentum_assessment="m", country_commodity_assessment="c", key_points=[]), search={"used": False, "calls": []})
        self.assertTrue(any(getattr(block, "type", None) == "chart" for block in map_comtrade_report(report).blocks))
