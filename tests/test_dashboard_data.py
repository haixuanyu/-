import io
import unittest
import zipfile
from datetime import datetime, timezone
from unittest.mock import patch

import httpx

from server.dashboard_data import (
    CHART_IDS,
    DashboardDataService,
    _DashboardRecordIndex,
    _aggregate,
    _changes,
    _historical_stats,
    _inventory_pressure_score,
    _series_coherence_issues,
    _supply_gap_pressure,
    _weather_climate_anomalies,
    build_dashboard_coverage,
    _comtrade_partner_label,
    _normalized_record,
)


def make_price_records(commodity="corn"):
    return [
        _normalized_record(
            source="mysql",
            commodity=commodity,
            metric="price",
            period=datetime(2025, month, 1),
            value=220 + month,
            unit="USD/ton",
            region="global",
            source_url="https://example.test/material",
        )
        for month in range(1, 13)
    ]


def make_annual_price_records(commodity="corn", start_year=2020, end_year=2025):
    return [
        _normalized_record(
            source="mysql",
            commodity=commodity,
            metric="price",
            period=datetime(year, 1, 1),
            value=220 + year - start_year,
            unit="USD/ton",
            region="global",
            source_url="https://example.test/material",
            raw_metadata={"frequency": "annual"},
        )
        for year in range(start_year, end_year + 1)
    ]


class NoFetchService(DashboardDataService):
    def __init__(self, records, now_fn=None):
        self.records = records
        self.query_count = 0
        self.fetch_count = 0
        super().__init__(now_fn=now_fn or (lambda: datetime(2026, 8, 19, tzinfo=timezone.utc)), query_records=self.query, write_records=lambda _records: None)

    def query(self, **_kwargs):
        self.query_count += 1
        return list(self.records)

    def _fetch_for_commodity(self, *_args, **_kwargs):
        self.fetch_count += 1
        return [], []


class FetchPriceService(DashboardDataService):
    def __init__(self):
        self.written = []
        super().__init__(query_records=lambda **_kwargs: [], write_records=self.written.extend)

    def _fetch_for_commodity(self, commodity, metrics, start, end):
        if "price" not in metrics:
            return [], []
        return make_price_records(commodity), []


class DashboardDataTests(unittest.TestCase):
    def test_changes_uses_hidden_adjacent_period_and_does_not_bridge_gaps(self):
        mom, yoy = _changes(
            [120.0, 130.0],
            ["2025.01", "2025.03"],
            ["2024.12", "2025.01", "2025.03"],
            [100.0, 120.0, 130.0],
        )
        self.assertEqual(mom, [20.0, None])
        self.assertEqual(yoy, [None, None])

    def test_rate_flow_aggregation_preserves_daily_rate_units(self):
        self.assertEqual(_aggregate([10.0, 20.0, 30.0], "imports", "MBBL/D"), 20.0)
        self.assertEqual(_aggregate([10.0, 20.0, 30.0], "exports", "MMCF"), 60.0)
        self.assertEqual(_aggregate([10.0, 20.0, 30.0], "demand", "million_m3"), 60.0)
        self.assertEqual(_aggregate([10.0, 20.0, 30.0], "usage", "1000 MT"), 60.0)
        self.assertEqual(_aggregate([1.0, 2.0, 3.0], "weather_precipitation", "mm/day"), 6.0)

    def test_c05_yearly_eia_daily_rates_are_averaged_not_summed(self):
        records = []
        for month in range(1, 13):
            for metric, value in (("imports", 100.0 + month), ("exports", 20.0 + month)):
                records.append(_normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=value,
                    unit="MBBL/D",
                    region="US",
                    raw_metadata={"frequency": "monthly", "geoScope": "US"},
                ))
        chart = NoFetchService(records).build(
            commodity="crude_oil", year=2025, period="year", chart_ids=["C05"], scope="US",
        )["charts"]["C05"]
        self.assertEqual(chart["unit"], "MBBL/D")
        self.assertAlmostEqual(chart["imports"][0], 106.5, places=4)
        self.assertAlmostEqual(chart["exports"][0], 26.5, places=4)
        self.assertAlmostEqual(chart["net"][0], 80.0, places=4)

    def test_overview_scope_returns_all_available_periods(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric="price",
                period=datetime(year, month, 1),
                value=220 + (year - 2024) * 10 + month,
                unit="USD/ton",
                region="global",
                source_url="https://example.test/material",
            )
            for year in (2024, 2025)
            for month in (1, 2)
        ]
        chart = NoFetchService(records).build(
            commodity="corn", year="all", period="month", chart_ids=["C01"],
        )["charts"]["C01"]

        self.assertEqual(chart["dates"], ["2024.01", "2024.02", "2025.01", "2025.02"])
        self.assertEqual(chart["values"], [221.0, 222.0, 231.0, 232.0])
        self.assertTrue(chart["meta"]["isOverview"])

    def test_supply_chain_pressure_is_unit_invariant_and_inventory_is_inverse(self):
        small_rate, small_score = _supply_gap_pressure(90, 100)
        large_rate, large_score = _supply_gap_pressure(900_000, 1_000_000)
        self.assertEqual(small_rate, 10.0)
        self.assertEqual(small_rate, large_rate)
        self.assertEqual(small_score, large_score)
        self.assertAlmostEqual(small_score, 66.6667, places=4)
        self.assertEqual(_supply_gap_pressure(110, 100), (-10.0, 0.0))
        self.assertEqual(_inventory_pressure_score(-2), 80.0)
        self.assertEqual(_inventory_pressure_score(2), 20.0)
        self.assertIsNone(_inventory_pressure_score(None))

    def test_c18_eia_uses_net_trade_before_scoring_supply_pressure(self):
        records = []
        for month, values in {
            1: {"supply": 100, "demand": 110, "inventory": 50, "imports": 20, "exports": 10},
            2: {"supply": 95, "demand": 110, "inventory": 48, "imports": 25, "exports": 10},
        }.items():
            for metric, value in values.items():
                records.append(_normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=value,
                    unit="MBBL/D" if metric != "inventory" else "MBBL",
                    region="US",
                    raw_metadata={"frequency": "monthly", "geoScope": "US"},
                ))

        chart = NoFetchService(records).build(
            commodity="crude_oil", year=2025, period="month", chart_ids=["C18"],
        )["charts"]["C18"]

        self.assertEqual(chart["supplyGapRateBasis"], "supply_plus_net_trade_minus_demand")
        self.assertEqual(chart["supplyGapScoreMethod"], ["net_supply_balance", "net_supply_balance"])
        self.assertEqual(chart["supplyGapRate"], [0.0, 0.0])
        self.assertEqual(chart["supplyGap"], [0.0, 0.0])
        self.assertEqual(
            chart["meta"]["method"]["supplyBalanceFormula"],
            "(demand-(supply+imports-exports))/absolute_demand",
        )

    def test_c18_short_inventory_history_keeps_real_supply_component_only(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric=metric,
                period=datetime(2025, 1, 1),
                value=value,
                unit="metric_ton",
                region="global",
                raw_metadata={"frequency": "annual", "geoScope": "global"},
            )
            for metric, value in (("supply", 90), ("demand", 100), ("inventory", 20))
        ]
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="year", chart_ids=["C18"],
        )["charts"]["C18"]
        self.assertEqual(chart["supplyGapRate"], [10.0])
        self.assertIsNone(chart["composite"][0])
        self.assertIsNotNone(chart["supplyGap"][0])
        self.assertEqual(chart["inventoryPressure"], [None])
        self.assertTrue(chart["meta"]["isPartial"])
        self.assertIn("inventory_history", chart["meta"]["partialMetrics"])
        self.assertEqual(chart["meta"]["scoreVersion"], "pressure-v3-provisional")
        self.assertEqual(chart["meta"]["method"]["gapRateUnit"], "percent")

    def test_c18_annual_fallback_does_not_report_available_metrics_as_missing(self):
        records = []
        for year in range(2020, 2026):
            records.extend([
                _normalized_record(
                    source="usda_psd",
                    commodity="corn",
                    metric=metric,
                    period=datetime(year, 1, 1),
                    value=value + year - 2020,
                    unit="1000 MT",
                    region="global",
                    raw_metadata={"frequency": "annual", "geoScope": "global"},
                )
                for metric, value in (("supply", 110), ("demand", 100), ("inventory", 40))
            ])

        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C18"],
        )["charts"]["C18"]

        self.assertEqual(chart["meta"]["coverage"], "frequencyFallback")
        self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
        self.assertEqual(chart["meta"]["missingMetrics"], [])
        self.assertTrue(all(
            item["coverage"] == "available"
            for item in chart["meta"]["metricCoverage"].values()
        ))

    def test_c18_annual_fallback_keeps_supply_pressure_for_every_public_year(self):
        """A low-frequency source must remain drawable for every year, not only 2020."""
        source_by_commodity = {
            "crude_oil": ("eia", "MBBL/D", "US"),
            "natural_gas": ("eia", "MMCF", "US"),
            "soybean": ("usda_psd", "1000 MT", "global"),
            "corn": ("usda_psd", "1000 MT", "global"),
            "iron_ore": ("usgs_mcs", "metric_ton", "US"),
        }
        records = []
        for commodity, (source, unit, region) in source_by_commodity.items():
            for year in range(2020, 2027):
                for metric, value in (
                    ("supply", 100 + year - 2020),
                    ("demand", 90 + year - 2020),
                    ("inventory", 40 + (year - 2020) * 2),
                ):
                    records.append(_normalized_record(
                        source=source,
                        commodity=commodity,
                        metric=metric,
                        period=datetime(year, 1, 1),
                        value=value,
                        unit=unit,
                        region=region,
                        raw_metadata={"frequency": "annual", "geoScope": region},
                    ))

        service = NoFetchService(records)
        for commodity in source_by_commodity:
            for year in range(2020, 2027):
                chart = service.build(
                    commodity=commodity,
                    year=year,
                    period="month",
                    chart_ids=["C18"],
                )["charts"]["C18"]
                self.assertTrue(chart["dates"], f"{commodity}/{year} missing dates")
                self.assertTrue(
                    any(value is not None for value in chart["supplyGap"]),
                    f"{commodity}/{year} missing supply pressure",
                )
                self.assertNotEqual(chart["meta"].get("coverage"), "unavailable")

    def test_c16_keeps_global_price_with_representative_grid_weather(self):
        records = []
        # World Bank is the global official price benchmark, while NASA POWER
        # rows carry the crop-region grid provenance.  The two scopes are
        # intentionally independent inputs to C16.
        for month in range(1, 4):
            records.append(_normalized_record(
                source="world_bank",
                commodity="corn",
                metric="price",
                period=datetime(2025, month, 1),
                value=220 + month,
                unit="USD/ton",
                region="global",
                source_url="https://example.test/world-bank",
                raw_metadata={"frequency": "monthly", "geoScope": "global"},
            ))
        for year in range(1991, 2026):
            for month in range(1, 13):
                for metric, value in (("weather_temperature", 18 + month / 10), ("weather_precipitation", 40 + month)):
                    records.append(_normalized_record(
                        source="nasa_power",
                        commodity="corn",
                        metric=metric,
                        period=datetime(year, month, 1),
                        value=value + (year - 1991) / 100,
                        unit="°C" if metric == "weather_temperature" else "mm",
                        region="crop-region",
                        source_url="https://example.test/nasa-power",
                        raw_metadata={
                            "frequency": "monthly",
                            "geoScope": "crop-region",
                            "latitude": 41.9,
                            "longitude": -93.5,
                            "responseHash": "hash-corn",
                            "dataVersion": "POWER-test-v1",
                        },
                        geo_ref={"lat": 41.9, "lon": -93.5},
                    ))

        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C16"],
        )["charts"]["C16"]

        self.assertEqual(chart["dates"], ["2025.01", "2025.02", "2025.03"])
        self.assertEqual(len(chart["price"]), 3)
        self.assertEqual(len(chart["temperatureZ"]), 3)
        self.assertEqual(len(chart["precipitationZ"]), 3)
        self.assertEqual(chart["gridPoints"], [{"latitude": 41.9, "longitude": -93.5, "basis": "representative_crop_grid"}])
        self.assertEqual(chart["meta"]["selectedScope"], "independent_sections")
        self.assertEqual(chart["meta"]["sectionScopes"], {"weather": "crop-region", "price": "global"})

        annual = NoFetchService(records).build(
            commodity="corn", year=2025, period="year", chart_ids=["C16"],
        )["charts"]["C16"]
        self.assertEqual(annual["dates"], ["2025"])
        self.assertEqual(len(annual["temperatureZ"]), 1)
        self.assertEqual(len(annual["precipitationZ"]), 1)
        self.assertNotEqual(annual["meta"]["coverage"], "unavailable")

        overview = NoFetchService(records).build(
            commodity="corn", year="all", period="month", chart_ids=["C16"],
        )["charts"]["C16"]
        self.assertEqual(overview["dates"], ["2025.01", "2025.02", "2025.03"])
        self.assertTrue(all(value is not None for value in overview["temperatureZ"]))
        self.assertTrue(all(value is not None for value in overview["precipitationZ"]))
        self.assertNotEqual(overview["meta"]["qualityStatus"], "invalid")

    def test_c18_supply_pressure_is_not_a_binary_alarm(self):
        records = []
        for year, supply in zip(range(2020, 2026), (100, 95, 90, 85, 80, 75)):
            for metric, value in (("supply", supply), ("demand", 100), ("inventory", 20 + year - 2020)):
                records.append(_normalized_record(
                    source="mysql",
                    commodity="corn",
                    metric=metric,
                    period=datetime(year, 1, 1),
                    value=value,
                    unit="metric_ton",
                    region="global",
                    raw_metadata={"frequency": "annual", "geoScope": "global"},
                ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="year", chart_ids=["C18"],
        )["charts"]["C18"]
        scores = [value for value in chart["supplyGap"] if value is not None]
        self.assertGreater(len(set(scores)), 2)
        self.assertTrue(any(0 < value < 100 for value in scores))
        self.assertEqual(chart["meta"]["scoreVersion"], "pressure-v3-provisional")

    def test_c18_psd_uses_stock_depletion_and_is_batch_invariant(self):
        records = []
        values = {
            "supply": (1_634_095, 1_702_283, 1_652_402, 1_732_981, 1_734_155, 1_823_856, 1_801_434),
            "demand": (1_154_185, 1_181_965, 1_168_291, 1_226_394, 1_249_871, 1_304_298, 1_316_289),
            "inventory": (296_931, 313_333, 303_718, 313_842, 296_701, 298_830, 274_661),
        }
        for metric, series in values.items():
            for year, value in zip(range(2020, 2027), series):
                records.append(_normalized_record(
                    source="usda_psd",
                    commodity="corn",
                    metric=metric,
                    period=datetime(year, 1, 1),
                    value=value,
                    unit="1000 MT",
                    region="WORLD",
                    raw_metadata={"frequency": "annual", "geoScope": "global"},
                ))

        service = NoFetchService(records)
        single = service.build(
            commodity="corn", year=2026, period="month", chart_ids=["C18"],
        )["charts"]["C18"]
        batch = service.build(
            commodity="corn", year=2026, period="month", chart_ids=["C06", "C18"],
        )["charts"]["C18"]

        self.assertEqual(single["supplyGapRateBasis"], "ending_inventory_depletion_over_demand")
        self.assertEqual(single["inventoryBasis"], "stock_to_use_ratio")
        self.assertAlmostEqual(single["supplyGapRate"][-1], 1.83614693, places=6)
        self.assertNotAlmostEqual(single["supplyGapRate"][-1], -36.8570276, places=3)
        self.assertEqual(single["meta"]["geoScope"], "global")
        self.assertEqual(single["meta"]["scoreVersion"], "pressure-v3-provisional")
        self.assertEqual(single["composite"], batch["composite"])
        self.assertEqual(single["supplyGapRate"], batch["supplyGapRate"])
        self.assertEqual(single["inventoryPressure"], batch["inventoryPressure"])

    def test_balance_charts_allow_flow_and_stock_units_without_mixing_them(self):
        records = []
        for month in (1, 2, 3):
            for metric, value, unit in (
                ("supply", 13_000 + month, "MBBL/D"),
                ("demand", 16_000 + month, "MBBL/D"),
                ("inventory", 780_000 + month, "MBBL"),
            ):
                records.append(_normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=value,
                    unit=unit,
                    region="US",
                    raw_metadata={"frequency": "monthly", "geoScope": "US"},
                ))

        payload = NoFetchService(records).build(
            commodity="crude_oil", year=2025, period="month", chart_ids=["C06", "C18"],
        )
        c06 = payload["charts"]["C06"]
        c18 = payload["charts"]["C18"]
        for chart in (c06, c18):
            self.assertNotEqual(chart["meta"]["qualityStatus"], "invalid")
            self.assertNotEqual(chart["meta"]["coverage"], "unavailable")
            self.assertTrue(chart["dates"])
        self.assertEqual(c06["flowUnit"], "MBBL/D")
        self.assertEqual(c06["inventoryUnit"], "MBBL")
        self.assertEqual(c18["flowUnit"], "MBBL/D")
        self.assertEqual(c18["inventoryUnit"], "MBBL")
        self.assertTrue(c06["supply"] and c06["demand"])
        self.assertTrue(all(value is None for value in c18["composite"]))
        self.assertTrue(any(value is not None for value in c18["supplyGap"]))
        self.assertTrue(all(value is None for value in c18["inventoryPressure"]))

        mismatched_demand = dict(records[1])
        mismatched_demand["unit"] = "metric_ton"
        series_items = [
            {"metric": metric, "records": [row]}
            for metric, row in (
                ("supply", records[0]),
                ("demand", mismatched_demand),
                ("inventory", records[2]),
            )
        ]
        issues = _series_coherence_issues(*series_items)
        self.assertTrue(any(issue["code"] == "UNIT_MISMATCH" for issue in issues))

    def test_historical_stats_excludes_current_and_requires_twelve_prior_samples(self):
        values = [float(item) for item in range(30)]
        stats = _historical_stats(values)
        self.assertEqual(stats["z"][:12], [None] * 12)
        prior = values[:12]
        average = sum(prior) / len(prior)
        deviation = (sum((item - average) ** 2 for item in prior) / (len(prior) - 1)) ** 0.5
        self.assertAlmostEqual(stats["z"][12], (values[12] - average) / deviation, places=4)

    def test_historical_stats_handles_constant_and_missing_history_without_fake_anomalies(self):
        constant = _historical_stats([10.0] * 14)
        self.assertEqual(constant["z"][:12], [None] * 12)
        self.assertEqual(constant["z"][12:], [0.0, 0.0])
        missing = _historical_stats([float(index) if index != 4 else None for index in range(28)])
        self.assertIsNone(missing["z"][4])
        self.assertIsNone(missing["z"][12])
        self.assertIsNotNone(missing["z"][-1])

    def test_annual_fallback_only_queries_history_before_primary_window(self):
        query_windows = []

        def query(**kwargs):
            query_windows.append((kwargs["start"], kwargs["end"]))
            return []

        service = DashboardDataService(query_records=query, write_records=lambda _records: None)
        service.build(commodity="corn", year=2025, period="month", chart_ids=["C11"])

        self.assertEqual(len(query_windows), 2)
        primary_start, primary_end = query_windows[0]
        history_start, history_end = query_windows[1]
        self.assertEqual(primary_start.year, 2024)
        self.assertEqual(primary_end.year, 2025)
        self.assertEqual(history_start.year, 2020)
        self.assertLess(history_end, primary_start)

    def test_annual_fallback_query_only_requests_metrics_for_fallback_charts(self):
        queries = []

        def query(**kwargs):
            queries.append(kwargs)
            return []

        service = DashboardDataService(query_records=query, write_records=lambda _records: None)
        service.build(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C11", "C15"],
        )

        self.assertEqual(len(queries), 2)
        self.assertEqual(queries[1]["commodities"], ["corn"])
        self.assertEqual(queries[1]["metrics"], ["imports", "inventory", "price"])

    def test_planned_database_query_keeps_climate_baseline_isolated(self):
        service = DashboardDataService()
        planned = []
        service._query_database_pairs = lambda pairs: (planned.extend(pairs) or [])

        service._query_database_planned(
            commodity="corn",
            requested=["C14", "C15", "C16", "C17", "C18", "C04"],
            query_start=datetime(1991, 1, 1),
            history_start=datetime(2020, 1, 1),
            start=datetime(2026, 1, 1),
            end=datetime(2026, 12, 31),
            year=2026,
        )

        weather_pairs = [
            item for item in planned
            if any(metric.startswith("weather_") for metric in item[1])
        ]
        self.assertTrue(weather_pairs)
        self.assertTrue(all(item[0] == {"corn"} for item in weather_pairs))
        self.assertTrue(all(item[2] == datetime(1991, 1, 1) for item in weather_pairs))
        self.assertTrue(any(
            len(item[0]) > 1 and item[1] == {"price"}
            for item in planned
        ))
        # No broad all-commodity query may carry the selected product's
        # supply/inventory metrics or the climate baseline.
        self.assertFalse(any(
            len(item[0]) > 1 and set(item[1]) & {"supply", "demand", "inventory", "weather_temperature", "weather_precipitation"}
            for item in planned
        ))

    def test_planned_query_retains_prior_year_for_first_public_yoy_window(self):
        service = DashboardDataService()
        planned = []
        service._query_database_pairs = lambda pairs: (planned.extend(pairs) or [])

        service._query_database_planned(
            commodity="corn",
            requested=["C02"],
            query_start=datetime(2019, 1, 1),
            history_start=datetime(2020, 1, 1),
            start=datetime(2019, 1, 1),
            end=datetime(2020, 12, 31),
            year=2020,
        )

        price_pairs = [item for item in planned if "price" in item[1]]
        self.assertTrue(price_pairs)
        self.assertTrue(any(item[2] <= datetime(2019, 1, 1) for item in price_pairs))

    def test_planned_c15_query_keeps_selected_non_food_price_base(self):
        service = DashboardDataService()
        planned = []
        service._query_database_pairs = lambda pairs: (planned.extend(pairs) or [])

        service._query_database_planned(
            commodity="iron_ore",
            requested=["C15"],
            query_start=datetime(2024, 1, 1),
            history_start=datetime(2020, 1, 1),
            start=datetime(2025, 1, 1),
            end=datetime(2025, 12, 31),
            year=2025,
        )

        self.assertTrue(any(
            "iron_ore" in item[0] and "price" in item[1] and item[2] == datetime(2020, 1, 1)
            for item in planned
        ))

    def test_planned_annual_query_keeps_complete_public_history(self):
        service = DashboardDataService()
        planned = []
        service._query_database_pairs = lambda pairs: (planned.extend(pairs) or [])

        service._query_database_planned(
            commodity="corn",
            requested=["C01"],
            query_start=datetime(2020, 1, 1),
            history_start=datetime(2020, 1, 1),
            start=datetime(2020, 1, 1),
            end=datetime(2025, 12, 31),
            year=2025,
            period="year",
        )

        self.assertTrue(any(
            "corn" in item[0] and "price" in item[1] and item[2] == datetime(2020, 1, 1)
            for item in planned
        ))

    def test_planned_annual_c18_query_reads_hidden_pre_2020_baseline(self):
        service = DashboardDataService()
        planned = []
        service._query_database_pairs = lambda pairs: (planned.extend(pairs) or [])

        service._query_database_planned(
            commodity="soybean",
            requested=["C18"],
            query_start=datetime(2016, 1, 1),
            history_start=datetime(2020, 1, 1),
            start=datetime(2020, 1, 1),
            end=datetime(2020, 12, 31),
            year=2020,
            period="year",
        )

        balance_pairs = [
            item for item in planned
            if set(item[1]) & {"supply", "demand", "inventory"}
        ]
        self.assertTrue(balance_pairs)
        self.assertTrue(all(item[2] == datetime(2016, 1, 1) for item in balance_pairs))

    def test_record_index_matches_legacy_scan_for_all_chart_types(self):
        records = []
        commodities = ["crude_oil", "natural_gas", "corn", "soybean", "iron_ore"]
        for commodity_index, commodity in enumerate(commodities):
            for month in range(1, 7):
                for metric_index, metric in enumerate(("price", "imports", "exports", "supply", "demand", "inventory")):
                    records.append(_normalized_record(
                        source="mysql",
                        commodity=commodity,
                        metric=metric,
                        period=datetime(2025, month, 1),
                        value=100 + commodity_index * 10 + metric_index * 3 + month,
                        unit="USD/ton" if metric == "price" else "metric_ton",
                        region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
            if commodity in {"corn", "soybean"}:
                for month in range(1, 7):
                    records.append(_normalized_record(
                        source="open_meteo",
                        commodity=commodity,
                        metric="weather_anomaly",
                        period=datetime(2025, month, 1),
                        value=(month - 3) / 2,
                        unit="Z-score",
                        raw_metadata={"frequency": "monthly"},
                    ))

        for flow, partner, value in (("imports", "巴西", 80), ("exports", "韩国", 30)):
            records.append(_normalized_record(
                source="comtrade",
                commodity="corn",
                metric="trade_flow",
                period=datetime(2025, 1, 1),
                value=value,
                unit="USD",
                region=partner,
                raw_metadata={"frequency": "monthly", "flow": flow, "origin": partner, "destination": partner},
            ))
        records.extend([
            _normalized_record(
                source="usda_psd",
                commodity="corn",
                metric="usage",
                period=datetime(2025, 1, 1),
                value=value,
                unit="1000 MT",
                region="WORLD",
                raw_metadata={"frequency": "monthly", "attribute": attribute},
            )
            for attribute, value in (("Feed and Residual", 70), ("FSI Consumption", 30))
        ])

        service = NoFetchService(records)
        deduped = service._dedupe_records(records)
        indexed = service._build_charts(
            commodity="corn",
            year=2025,
            period="month",
            requested=list(CHART_IDS),
            records=deduped,
            record_index=_DashboardRecordIndex(deduped),
        )
        legacy = service._build_charts(
            commodity="corn",
            year=2025,
            period="month",
            requested=list(CHART_IDS),
            records=deduped,
            record_index=False,
        )
        self.assertEqual(indexed, legacy)

    def test_comtrade_partner_codes_are_rendered_as_readable_labels(self):
        self.assertEqual(_comtrade_partner_label("M49 76"), "巴西")
        self.assertEqual(_comtrade_partner_label("M49 699"), "印度")
        self.assertEqual(_comtrade_partner_label("490"), "亚洲其他地区")
        self.assertEqual(_comtrade_partner_label("M49 999"), "地区 999")

    def test_default_payload_contains_all_chart_ids_and_explicit_unavailable_metadata(self):
        with patch.dict("os.environ", {"DATABASE_URL": "", "MARKET_PRICE_PROVIDER": "off", "CHART_EXTERNAL_FETCH": "off", "CHART_DEMO_FALLBACK": "true"}, clear=False):
            service = DashboardDataService()
            payload = service.build(commodity="corn", year=2025, period="month")
        self.assertEqual(payload["status"], "unavailable")
        self.assertEqual(set(payload["charts"]), set(CHART_IDS))
        for chart in payload["charts"].values():
            self.assertIn("meta", chart)
            self.assertFalse(chart["meta"]["isDemo"])
            self.assertEqual(chart["meta"]["coverage"], "unavailable")
            self.assertEqual(chart["meta"]["sourceRecordIds"], [])
            self.assertEqual(chart["meta"]["evidenceIds"], [])

    def test_coverage_matrix_reuses_chart_metadata(self):
        payload = build_dashboard_coverage(
            commodity="corn",
            year=2025,
            periods=["month"],
            service=NoFetchService([]),
        )
        self.assertEqual(payload["year"], 2025)
        self.assertEqual(len(payload["items"]), len(CHART_IDS))
        self.assertTrue(all("requestedFrequency" in item for item in payload["items"]))
        self.assertTrue(all("missingMetrics" in item for item in payload["items"]))

    def test_real_source_metadata_exposes_label_window_and_unit(self):
        service = NoFetchService(make_price_records())
        payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C01"])
        source = payload["charts"]["C01"]["meta"]["sources"][0]
        self.assertEqual(source["id"], "mysql")
        self.assertEqual(source["label"], "内部数据仓库")
        self.assertEqual(source["dataAsOf"], "2025-12-01")
        self.assertEqual(source["unit"], "USD/ton")
        self.assertEqual(source["coverage"], "complete")

    def test_mysql_records_are_used_without_fetching(self):
        service = NoFetchService(make_price_records())
        payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C01"])
        self.assertEqual(service.fetch_count, 0)
        self.assertEqual(payload["status"], "mysql")
        self.assertFalse(payload["charts"]["C01"]["meta"]["isDemo"])
        self.assertEqual(len(payload["charts"]["C01"]["values"]), 12)
        self.assertEqual(len(payload["charts"]["C01"]["ma"]), 12)

    def test_derived_chart_with_missing_inputs_is_unavailable(self):
        service = NoFetchService(make_price_records())
        payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C11"])
        chart = payload["charts"]["C11"]
        self.assertEqual(chart["meta"]["coverage"], "unavailable")
        self.assertEqual(chart["dates"], [])
        self.assertIn("inventory", chart["meta"]["missingMetrics"])

    def test_annual_history_window_starts_at_2020(self):
        service = NoFetchService(make_annual_price_records())
        payload = service.build(commodity="corn", year=2025, period="year", chart_ids=["C01"])
        self.assertEqual(payload["dataWindow"]["historyStart"], "2020-01-01")
        self.assertEqual(payload["dataWindow"]["start"], "2020-01-01")
        self.assertEqual(payload["charts"]["C01"]["dates"], ["2020", "2021", "2022", "2023", "2024", "2025"])
        self.assertEqual(payload["charts"]["C01"]["meta"]["historyStart"], "2020-01-01")

    def test_current_year_is_marked_partial_without_forward_filling(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric="price",
                period=datetime(year, month, 1),
                value=220 + month,
                unit="USD/ton",
                raw_metadata={"frequency": "monthly"},
            )
            for year, last_month in ((2025, 12), (2026, 8))
            for month in range(1, last_month + 1)
        ]
        service = NoFetchService(records)
        payload = service.build(commodity="corn", year=2026, period="month", chart_ids=["C01"])
        self.assertTrue(payload["dataWindow"]["isPartial"])
        self.assertEqual(payload["dataWindow"]["end"], "2026-08-19")
        self.assertEqual(payload["charts"]["C01"]["dates"][-1], "2026.08")
        self.assertEqual(len(payload["charts"]["C01"]["dates"]), 8)
        self.assertEqual(payload["charts"]["C01"]["meta"]["coverage"], "partial")

    def test_2020_yoy_uses_hidden_2019_warmup_data(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric="price",
                period=datetime(year, month, 1),
                value=(200 if year == 2019 else 220) + month,
                unit="USD/ton",
                raw_metadata={"frequency": "monthly"},
            )
            for year in (2019, 2020)
            for month in range(1, 13)
        ]
        service = NoFetchService(records, now_fn=lambda: datetime(2021, 1, 1, tzinfo=timezone.utc))
        payload = service.build(commodity="corn", year=2020, period="month", chart_ids=["C02"])
        self.assertEqual(payload["dataWindow"]["start"], "2020-01-01")
        self.assertEqual(payload["charts"]["C02"]["dates"][0], "2020.01")
        self.assertIsNotNone(payload["charts"]["C02"]["yoy"][0])

    def test_2020_annual_c18_uses_hidden_baseline_for_affected_commodities(self):
        cases = (
            ("crude_oil", "eia", "US", "MBBL"),
            ("iron_ore", "usgs_mcs", "US", "metric_ton"),
            ("soybean", "usda_psd", "global", "1000 MT"),
            ("corn", "usda_psd", "global", "1000 MT"),
        )
        for commodity, source, region, unit in cases:
            with self.subTest(commodity=commodity):
                records = []
                for row_year in range(2016, 2021):
                    for metric, value in (
                        ("supply", 90),
                        ("demand", 100),
                        ("inventory", 50 - (row_year - 2016) * 2),
                    ):
                        records.append(_normalized_record(
                            source=source,
                            commodity=commodity,
                            metric=metric,
                            period=datetime(row_year, 1, 1),
                            value=value,
                            unit=unit,
                            region=region,
                            raw_metadata={"frequency": "annual", "geoScope": region},
                        ))

                query_windows = []

                def query(**kwargs):
                    query_windows.append(kwargs)
                    return [
                        row for row in records
                        if kwargs["start"] <= row["period"] <= kwargs["end"]
                    ]

                service = DashboardDataService(
                    now_fn=lambda: datetime(2021, 1, 1, tzinfo=timezone.utc),
                    query_records=query,
                    write_records=lambda _records: None,
                )
                chart = service.build(
                    commodity=commodity,
                    year=2020,
                    period="year",
                    chart_ids=["C18"],
                )["charts"]["C18"]

                self.assertEqual(query_windows[0]["start"], datetime(2016, 1, 1))
                self.assertEqual(chart["dates"], ["2020"])
                self.assertIsNotNone(chart["supplyGap"][0])
                self.assertIsNotNone(chart["inventoryPressure"][0])
                self.assertIsNotNone(chart["composite"][0])

    def test_2020_monthly_c18_falls_back_to_first_low_frequency_supply_value(self):
        cases = (
            ("crude_oil", "eia", "US", "MBBL/D"),
            ("iron_ore", "usgs_mcs", "US", "metric_ton"),
            ("soybean", "usda_psd", "global", "1000 MT"),
            ("corn", "usda_psd", "global", "1000 MT"),
        )
        for commodity, source, region, unit in cases:
            with self.subTest(commodity=commodity):
                records = [
                    _normalized_record(
                        source=source,
                        commodity=commodity,
                        metric=metric,
                        period=datetime(2020, 1, 1),
                        value=value,
                        unit=unit,
                        region=region,
                        raw_metadata={"frequency": "annual", "geoScope": region},
                    )
                    for metric, value in (
                        ("supply", 90),
                        ("demand", 100),
                        ("inventory", 50),
                    )
                ]

                def query(**kwargs):
                    return [
                        row for row in records
                        if kwargs["start"] <= row["period"] <= kwargs["end"]
                    ]

                service = DashboardDataService(
                    now_fn=lambda: datetime(2021, 1, 1, tzinfo=timezone.utc),
                    query_records=query,
                    write_records=lambda _records: None,
                )
                chart = service.build(
                    commodity=commodity,
                    year=2020,
                    period="month",
                    chart_ids=["C18"],
                )["charts"]["C18"]

                self.assertEqual(chart["meta"]["coverage"], "snapshotFallback")
                self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
                self.assertEqual(chart["meta"]["missingMetrics"], [])
                self.assertEqual(chart["dates"], ["2020"])
                self.assertIsNotNone(chart["supplyGap"][0])
                self.assertIsNone(chart["composite"][0])

    def test_2020_price_anomaly_uses_hidden_pre_period_warmup_data(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric="price",
                period=datetime(year, month, 1),
                value=(200 if year == 2019 else 220) + month,
                unit="USD/ton",
                raw_metadata={"frequency": "monthly"},
            )
            for year in (2019, 2020)
            for month in range(1, 13)
        ]
        query_windows = []

        def query(**kwargs):
            query_windows.append(kwargs)
            return [
                row for row in records
                if kwargs["start"] <= row["period"] <= kwargs["end"]
            ]

        service = DashboardDataService(
            now_fn=lambda: datetime(2021, 1, 1, tzinfo=timezone.utc),
            query_records=query,
            write_records=lambda _records: None,
        )
        payload = service.build(commodity="corn", year=2020, period="month", chart_ids=["C04"])
        chart = payload["charts"]["C04"]

        self.assertEqual(query_windows[0]["start"], datetime(2018, 1, 1))
        self.assertEqual(chart["dates"], [f"2020.{month:02d}" for month in range(1, 13)])
        self.assertEqual(len(chart["z"]), 12)
        self.assertEqual(chart["selectedZ"], chart["z"])
        self.assertEqual(chart["meta"]["selectedCommodity"], "corn")
        self.assertTrue(all(value is not None for value in chart["z"]))
        self.assertEqual(chart["unit"], "Z-score")
        self.assertNotIn("positiveRatio", chart)
        self.assertNotIn("negativeRatio", chart)
        self.assertEqual(chart["meta"]["coverage"], "complete")
        self.assertEqual(chart["meta"]["historyStart"], "2020-01-01")

    def test_missing_price_is_fetched_and_written_back(self):
        service = FetchPriceService()
        payload = service.build(commodity="crude_oil", year=2025, period="month", chart_ids=["C01"], allow_external=True)
        self.assertEqual(payload["status"], "fetched")
        self.assertEqual(len(service.written), 12)
        self.assertEqual(payload["charts"]["C01"]["meta"]["source"], "mysql")
        self.assertFalse(payload["charts"]["C01"]["meta"]["isDemo"])

    def test_record_id_is_idempotent_for_same_source_dimensions(self):
        first = make_price_records("corn")[0]
        second = make_price_records("corn")[0]
        self.assertEqual(first["record_id"], second["record_id"])
        self.assertEqual(first["evidence_id"], second["evidence_id"])

    def test_annual_source_is_not_split_into_months(self):
        annual = _normalized_record(
            source="fao",
            commodity="corn",
            metric="price",
            period=datetime(2025, 1, 1),
            value=240,
            unit="USD/ton",
            raw_metadata={"frequency": "annual"},
        )
        service = NoFetchService([annual])
        payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C01"])
        self.assertEqual(payload["charts"]["C01"]["dates"], [])
        self.assertEqual(payload["charts"]["C01"]["meta"]["coverage"], "frequencyMismatch")

    def test_older_annual_release_is_labelled_as_a_real_snapshot(self):
        annual = _normalized_record(
            source="comtrade",
            commodity="corn",
            metric="imports",
            period=datetime(2024, 1, 1),
            value=240,
            unit="USD",
            raw_metadata={"frequency": "annual"},
        )
        annual_export = _normalized_record(
            source="comtrade",
            commodity="corn",
            metric="exports",
            period=datetime(2024, 1, 1),
            value=120,
            unit="USD",
            raw_metadata={"frequency": "annual"},
        )
        with patch.dict("os.environ", {"CHART_DEMO_FALLBACK": "false"}, clear=False):
            service = NoFetchService([annual, annual_export])
            payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C05"])
        chart = payload["charts"]["C05"]
        self.assertEqual(chart["dates"], ["2024"])
        self.assertEqual(chart["meta"]["coverage"], "snapshotFallback")
        self.assertEqual(chart["meta"]["snapshotYear"], 2024)
        self.assertEqual(chart["meta"]["requestedFrequency"], "monthly")

    def test_annual_fallback_never_uses_a_future_release(self):
        records = []
        for release_year in (2024, 2026):
            records.extend([
                _normalized_record(
                    source="comtrade",
                    commodity="corn",
                    metric=metric,
                    period=datetime(release_year, 1, 1),
                    value=value,
                    unit="USD",
                    raw_metadata={"frequency": "annual"},
                )
                for metric, value in (("imports", 100 + release_year), ("exports", 60 + release_year))
            ])
        chart = NoFetchService(records).build(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C05"],
        )["charts"]["C05"]
        self.assertEqual(chart["meta"]["snapshotYear"], 2024)
        self.assertEqual(chart["dates"], ["2024"])

    def test_month_request_uses_multi_year_annual_fallback_without_fake_months(self):
        records = []
        for year in range(2020, 2026):
            records.extend([
                _normalized_record(
                    source="comtrade",
                    commodity="corn",
                    metric="imports",
                    period=datetime(year, 1, 1),
                    value=100 + year,
                    unit="metric_ton",
                    raw_metadata={"frequency": "annual"},
                ),
                _normalized_record(
                    source="comtrade",
                    commodity="corn",
                    metric="exports",
                    period=datetime(year, 1, 1),
                    value=50 + year,
                    unit="metric_ton",
                    raw_metadata={"frequency": "annual"},
                ),
            ])
        service = NoFetchService(records)
        payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C05"])
        chart = payload["charts"]["C05"]
        self.assertEqual(chart["dates"], ["2020", "2021", "2022", "2023", "2024", "2025"])
        self.assertEqual(chart["meta"]["coverage"], "frequencyFallback")
        self.assertEqual(chart["meta"]["requestedFrequency"], "monthly")
        self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
        self.assertEqual(chart["meta"]["fallbackReason"], "requested frequency has no same-frequency observations; using annual public release")

    def test_single_annual_release_is_retained_as_a_real_snapshot(self):
        records = [
            _normalized_record(
                source="usda_psd",
                commodity="corn",
                metric=metric,
                period=datetime(2025, 1, 1),
                value=value,
                unit="1000 MT",
                raw_metadata={"frequency": "annual"},
            )
            for metric, value in (("price", 230), ("inventory", 540), ("imports", 120))
        ]
        chart = NoFetchService(records).build(commodity="corn", year=2025, period="month", chart_ids=["C11"])["charts"]["C11"]
        self.assertTrue(chart["values"])
        self.assertEqual(chart["meta"]["coverage"], "snapshotFallback")
        self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
        self.assertIn("latest real snapshot", chart["meta"]["fallbackReason"])

    def test_c11_partial_dimensions_are_warning_not_quality_block(self):
        records = []
        for month in range(1, 13):
            for metric, unit in (("price", "USD/ton"), ("inventory", "metric_ton"), ("imports", "metric_ton")):
                records.append(_normalized_record(
                    source="mysql",
                    commodity="corn",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=220 + month,
                    unit=unit,
                    region="global",
                    raw_metadata={"frequency": "monthly", "geoScope": "global"},
                ))
        indicators = ["异常波动", "价格压力", "来源集中", "外部扰动", "库存脆弱", "传导风险"]
        partial_values = [25.0, 40.0, None, None, None, None]
        details = [
            {"name": name, "current": value, "previous": None, "sampleCount": 12}
            for name, value in zip(indicators, partial_values)
        ]
        with patch.object(
            DashboardDataService,
            "_risk_dimensions",
            return_value=(partial_values, partial_values, [20.0, 35.0, None, None, None, None], indicators, details),
        ):
            chart = NoFetchService(records).build(
                commodity="corn", year=2025, period="month", chart_ids=["C11"],
            )["charts"]["C11"]

        self.assertEqual(chart["availableDimensions"], 2)
        self.assertEqual(chart["riskValues"][:2], [25.0, 40.0])
        self.assertEqual(chart["meta"]["qualityStatus"], "warning")
        issue = next(item for item in chart["meta"]["qualityIssues"] if item["code"] == "INSUFFICIENT_BASELINE")
        self.assertEqual(issue["severity"], "warning")

    def test_c11_partial_vector_survives_missing_input_guard(self):
        records = []
        for month in range(1, 13):
            for metric, unit in (("price", "USD/ton"), ("inventory", "metric_ton")):
                records.append(_normalized_record(
                    source="mysql",
                    commodity="corn",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=220 + month,
                    unit=unit,
                    region="global",
                    raw_metadata={"frequency": "monthly", "geoScope": "global"},
                ))
        indicators = ["异常波动", "价格压力", "来源集中", "外部扰动", "库存脆弱", "传导风险"]
        partial_values = [25.0, 40.0, None, None, None, None]
        details = [
            {"name": name, "current": value, "previous": None, "sampleCount": 12}
            for name, value in zip(indicators, partial_values)
        ]
        with patch.object(
            DashboardDataService,
            "_risk_dimensions",
            return_value=(partial_values, partial_values, [20.0, 35.0, None, None, None, None], indicators, details),
        ):
            chart = NoFetchService(records).build(
                commodity="corn", year=2025, period="month", chart_ids=["C11"],
            )["charts"]["C11"]

        self.assertEqual(chart["riskValues"][:2], [25.0, 40.0])
        self.assertEqual(chart["meta"]["qualityStatus"], "warning")
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertIn("imports", chart["meta"]["missingMetrics"])

    def test_c09_keeps_usage_section_when_trade_section_is_missing(self):
        usage = [
            _normalized_record(
                source="usda_psd",
                commodity="corn",
                metric="usage",
                period=datetime(year, 1, 1),
                value=100 + year,
                unit="1000 MT",
                raw_metadata={"frequency": "annual", "usage": "饲料加工"},
            )
            for year in range(2020, 2026)
        ]
        chart = NoFetchService(usage).build(commodity="corn", year=2025, period="year", chart_ids=["C09"])["charts"]["C09"]
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertIn("usage", chart["meta"]["sectionCoverage"])
        self.assertTrue(chart["usageParts"])
        self.assertIn("trade_flow", chart["meta"]["missingMetrics"])

    def test_c09_can_keep_monthly_trade_and_annual_usage_separately(self):
        records = []
        for month in range(1, 4):
            records.append(_normalized_record(
                source="comtrade",
                commodity="corn",
                metric="trade_flow",
                period=datetime(2025, month, 1),
                value=100 + month,
                unit="metric_ton",
                region="巴西",
                raw_metadata={"frequency": "monthly", "flow": "imports", "origin": "巴西"},
            ))
        records.append(_normalized_record(
            source="usda_psd",
            commodity="corn",
            metric="usage",
            period=datetime(2025, 1, 1),
            value=100,
            unit="1000 MT",
            raw_metadata={"frequency": "annual", "usage": "饲料加工"},
        ))
        chart = NoFetchService(records).build(commodity="corn", year=2025, period="month", chart_ids=["C09"])["charts"]["C09"]
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertEqual(chart["meta"]["sectionCoverage"]["trade"]["effectiveFrequency"], "monthly")
        self.assertEqual(chart["meta"]["sectionCoverage"]["usage"]["coverage"], "frequencyFallback")
        self.assertTrue(chart["importRows"])
        self.assertTrue(chart["usageParts"])

    def test_c09_uses_independent_real_years_for_trade_and_usage_sections(self):
        records = [
            _normalized_record(
                source="comtrade", commodity="corn", metric="trade_flow",
                period=datetime(2024, 1, 1), value=value, unit="USD", region="全球",
                raw_metadata={"frequency": "annual", "flow": flow, "origin": "全球" if flow == "imports" else "中国", "destination": "中国" if flow == "imports" else "全球"},
            )
            for flow, value in (("imports", 100), ("exports", 20))
        ]
        records.extend([
            _normalized_record(
                source="usda_psd", commodity="corn", metric="usage",
                period=datetime(2026, 1, 1), value=value, unit="1000 MT", region="WORLD",
                raw_metadata={"frequency": "annual", "attribute": attribute},
            )
            for attribute, value in (("Feed and Residual", 60), ("FSI Consumption", 40))
        ])
        chart = NoFetchService(records).build(
            commodity="corn", year=2026, period="month", chart_ids=["C09"],
        )["charts"]["C09"]
        self.assertTrue(chart["tradeParts"])
        self.assertTrue(chart["usageParts"])
        self.assertEqual(chart["meta"]["sectionCoverage"]["trade"]["snapshotYear"], 2024)
        self.assertEqual(chart["meta"]["sectionCoverage"]["usage"]["snapshotYear"], 2026)

    def test_trade_flow_uses_global_snapshot_when_partner_detail_is_absent(self):
        records = [
            _normalized_record(
                source="comtrade",
                commodity="corn",
                metric="trade_flow",
                period=datetime(2024, 1, 1),
                value=value,
                unit="metric_ton",
                raw_metadata={"frequency": "annual", "flow": flow, "origin": "0", "destination": "0"},
            )
            for flow, value in (("imports", 100), ("exports", 60))
        ]
        charts = NoFetchService(records).build(
            commodity="corn",
            year=2026,
            period="month",
            chart_ids=["C07", "C13"],
        )["charts"]
        self.assertEqual(charts["C07"]["meta"]["coverage"], "snapshotFallback")
        self.assertEqual(charts["C07"]["meta"]["snapshotYear"], 2024)
        self.assertEqual(charts["C07"]["meta"]["granularity"], "global")
        self.assertEqual([row["name"] for row in charts["C07"]["summaryRows"]], ["进口数量", "出口数量"])
        self.assertEqual([row["value"] for row in charts["C07"]["summaryRows"]], [100.0, 60.0])
        self.assertEqual(charts["C13"]["meta"]["displayTitle"], "贸易流向（全球汇总 · 数量）")
        self.assertTrue(charts["C13"]["links"])
        self.assertEqual(len({node["name"] for node in charts["C13"]["nodes"]}), len(charts["C13"]["nodes"]))
        self.assertEqual([node["displayName"] for node in charts["C13"]["nodes"]], ["全球来源", "玉米", "全球去向"])
        self.assertEqual(charts["C13"]["nodes"][1]["commodity"], "corn")
        self.assertEqual(len({node["displayName"] for node in charts["C13"]["nodes"]}), len(charts["C13"]["nodes"]))

    def test_calendar_keeps_real_monthly_points_as_sparse_dates(self):
        records = [
            _normalized_record(
                source="mysql",
                commodity="corn",
                metric="price",
                period=datetime(2025, month, 1),
                value=220 + month,
                unit="USD/ton",
                raw_metadata={"frequency": "monthly"},
            )
            for month in (1, 3, 7)
        ]
        chart = NoFetchService(records).build(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C17"],
        )["charts"]["C17"]
        self.assertEqual(len(chart["calendar"]), 3)
        self.assertEqual(chart["calendar"][0][0], "2025.01")
        self.assertEqual(chart["calendar"][-1][0], "2025.07")
        self.assertEqual([row[1] for row in chart["calendar"]], [None, None, None])

    def test_c12_contributions_use_group_weight_times_relative_base_change(self):
        records = []
        commodities = ("crude_oil", "natural_gas", "corn", "soybean", "iron_ore")
        for commodity in commodities:
            for year in range(2020, 2026):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql",
                        commodity=commodity,
                        metric="price",
                        period=datetime(year, month, 1),
                        value=100 + month if commodity != "crude_oil" else 100 + month * 2,
                        unit="USD/ton",
                        region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        service = NoFetchService(records)
        chart = service.build(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C12"],
        )["charts"]["C12"]
        self.assertEqual(chart["index"][0], 100.0)
        self.assertEqual(chart["energyContribution"][0], 0.0)
        self.assertEqual(chart["metalsContribution"][0], 0.0)
        self.assertEqual(chart["agricultureContribution"][0], 0.0)
        self.assertEqual(len(chart["selectedCommodityIndex"]), len(chart["dates"]))
        self.assertTrue(all(value is not None for value in chart["selectedCommodityIndex"]))
        self.assertEqual(chart["meta"]["selectedCommodity"], "corn")
        self.assertIn("weight × (value / value_2020-01 - 1)", chart["meta"]["method"]["formula"])
        crude_chart = service.build(
            commodity="crude_oil",
            year=2025,
            period="month",
            chart_ids=["C12"],
        )["charts"]["C12"]
        prior_year_chart = service.build(
            commodity="corn",
            year=2024,
            period="month",
            chart_ids=["C12"],
        )["charts"]["C12"]
        self.assertNotEqual(chart["selectedCommodityIndex"], crude_chart["selectedCommodityIndex"])
        self.assertNotEqual(chart["dates"], prior_year_chart["dates"])

    def test_anomaly_chart_stays_scoped_to_selected_product(self):
        records = []
        for commodity_index, commodity in enumerate(("crude_oil", "natural_gas", "soybean", "iron_ore")):
            for item_year in range(2023, 2026):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql", commodity=commodity, metric="price",
                        period=datetime(item_year, month, 1),
                        value=100 + commodity_index * 20 + (item_year - 2023) * 7 + month,
                        unit="USD/ton", region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C04"],
        )["charts"]["C04"]
        self.assertEqual(chart["dates"], [])
        self.assertEqual(chart["z"], [])
        self.assertNotIn("positiveRatio", chart)
        self.assertNotIn("negativeRatio", chart)
        self.assertTrue(all(value is None for value in chart["selectedZ"]))
        self.assertFalse(chart["meta"]["selectedFocusAvailable"])
        self.assertEqual(chart["meta"]["coverage"], "unavailable")

    def test_cross_category_snapshot_fallback_exposes_actual_period(self):
        records = []
        for commodity_index, commodity in enumerate(("crude_oil", "natural_gas", "corn", "soybean", "iron_ore")):
            for item_year in (2023, 2024):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql", commodity=commodity, metric="price",
                        period=datetime(item_year, month, 1),
                        value=100 + commodity_index * 10 + (item_year - 2023) * (commodity_index + 2) + month,
                        unit="USD/ton", region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C02"],
        )["charts"]["C02"]
        self.assertEqual(chart["meta"]["coverage"], "snapshotFallback")
        self.assertEqual(chart["meta"]["snapshotYear"], 2024)
        self.assertEqual(chart["meta"]["comparisonMonth"], "2024.12")
        self.assertEqual(chart["meta"]["latestAvailableDate"], "2024-12-01")
        self.assertEqual(chart["meta"]["requestedCommodity"], "corn")
        self.assertEqual(chart["meta"]["requestedYear"], 2025)
        self.assertEqual(chart["meta"]["requestedPeriod"], "month")

    def test_c15_keeps_global_indices_and_changes_selected_product_focus(self):
        records = []
        commodities = ("crude_oil", "natural_gas", "corn", "soybean", "iron_ore")
        for commodity_index, commodity in enumerate(commodities):
            for item_year in range(2020, 2026):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql", commodity=commodity, metric="price",
                        period=datetime(item_year, month, 1),
                        value=100 + commodity_index * 20 + (item_year - 2020) * (commodity_index + 1) * 4 + month,
                        unit="USD/ton", region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        service = NoFetchService(records)
        corn = service.build(commodity="corn", year=2025, period="quarter", chart_ids=["C15"])["charts"]["C15"]
        iron = service.build(commodity="iron_ore", year=2025, period="year", chart_ids=["C15"])["charts"]["C15"]
        self.assertEqual(corn["dates"], iron["dates"])
        self.assertEqual(corn["energy"], iron["energy"])
        self.assertEqual(corn["food"], iron["food"])
        self.assertNotEqual(corn["selectedCommodityIndex"], iron["selectedCommodityIndex"])
        self.assertEqual(corn["meta"]["effectiveFrequency"], "monthly")
        self.assertIn("固定月频", corn["meta"]["displayTitle"])
        self.assertIn("firstDifference", corn["meta"]["sensitivity"])
        self.assertEqual(corn["differenceDiagnostics"]["sampleCount"], 36)

    def test_c14_category_rows_share_one_comparison_period(self):
        records = []
        for commodity_index, commodity in enumerate(("crude_oil", "natural_gas", "corn", "soybean", "iron_ore")):
            for item_year in range(2023, 2026):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql", commodity=commodity, metric="price",
                        period=datetime(item_year, month, 1),
                        value=100 + commodity_index * 12 + (item_year - 2023) * (commodity_index + 2) + month,
                        unit="USD/ton", region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C14"],
        )["charts"]["C14"]
        comparison = chart["meta"]["comparisonPeriod"]
        self.assertEqual(comparison, "2025.12")
        self.assertTrue(chart["categoryRows"])
        self.assertEqual({row["zDate"] for row in chart["categoryRows"]}, {comparison})

    def test_c14_keeps_partial_categories_when_selected_releases_have_no_common_period(self):
        records = []
        # Give both crops enough history for a real rolling baseline, but let
        # the selected year contain different release months.  There is no
        # common visible date, so the old all-or-nothing intersection returned
        # an empty ranking even though one category had a valid same-period
        # Z-score.  The snapshot should retain that calculable subset and
        # account for every other category in excludedCategories.
        for commodity, selected_month in (("corn", 11), ("soybean", 12)):
            for item_year in range(2019, 2026):
                months = range(1, 13) if item_year < 2025 else (selected_month,)
                for month in months:
                    records.append(_normalized_record(
                        source="mysql",
                        commodity=commodity,
                        metric="price",
                        period=datetime(item_year, month, 1),
                        value=100 + (item_year - 2019) * 3 + month + (20 if commodity == "soybean" else 0),
                        unit="USD/ton",
                        region="global",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="month", chart_ids=["C14"],
        )["charts"]["C14"]
        self.assertEqual(chart["meta"]["comparisonPeriod"], "2025.12")
        self.assertEqual([row["id"] for row in chart["categoryRows"]], ["soybean"])
        self.assertIn("corn", chart["meta"]["excludedCategories"])
        self.assertTrue(all(row["zDate"] == "2025.12" for row in chart["categoryRows"]))

    def test_c14_keeps_in_scope_categories_when_selected_product_frequency_is_missing(self):
        records = []
        # Iron ore has no monthly release in this fixture, while the two
        # in-scope energy categories do. C14 should keep their valid monthly
        # ranking instead of replacing it with an empty annual fallback for
        # the selected product.
        for commodity, offset in (("crude_oil", 0), ("natural_gas", 20)):
            for item_year in range(2019, 2026):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql",
                        commodity=commodity,
                        metric="price",
                        period=datetime(item_year, month, 1),
                        value=70 + offset + (item_year - 2019) * 2 + month,
                        unit="USD/ton",
                        region="US",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="iron_ore", year=2025, period="month", chart_ids=["C14"],
        )["charts"]["C14"]
        self.assertEqual({row["id"] for row in chart["categoryRows"]}, {"crude_oil", "natural_gas"})
        self.assertTrue(all(row["z"] is not None for row in chart["categoryRows"]))
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertIn("iron_ore", chart["meta"]["excludedCategories"])

    def test_c14_uses_monthly_subset_when_quarterly_baseline_is_too_short(self):
        records = []
        # The first configured year has only four quarterly observations, so
        # a quarterly rolling baseline cannot reach the documented 12-point
        # minimum. The same real releases are sufficient at monthly cadence;
        # keep that drawable subset visible instead of falling back to an
        # empty annual snapshot for the selected product.
        for commodity, offset in (("crude_oil", 0), ("natural_gas", 20)):
            for item_year in range(2019, 2021):
                for month in range(1, 13):
                    records.append(_normalized_record(
                        source="mysql",
                        commodity=commodity,
                        metric="price",
                        period=datetime(item_year, month, 1),
                        value=70 + offset + (item_year - 2019) * 2 + month,
                        unit="USD/ton",
                        region="US",
                        raw_metadata={"frequency": "monthly"},
                    ))
        chart = NoFetchService(records).build(
            commodity="iron_ore", year=2020, period="quarter", chart_ids=["C14"],
        )["charts"]["C14"]
        self.assertEqual({row["id"] for row in chart["categoryRows"]}, {"crude_oil", "natural_gas"})
        self.assertEqual(chart["meta"]["categoryFrequency"], "monthly")
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertFalse(chart["meta"]["categoryCoverage"]["selectedAvailable"])

    def test_empty_structures_are_not_reported_as_partial_coverage(self):
        charts = NoFetchService([]).build(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C07", "C09", "C13", "C17"],
        )["charts"]
        for chart_id, field in (("C07", "importRows"), ("C09", "usageParts"), ("C13", "links"), ("C17", "calendar")):
            self.assertEqual(charts[chart_id]["meta"]["coverage"], "unavailable")
            self.assertFalse(charts[chart_id][field])

    def test_c14_renders_available_subsections_without_filling_missing_inputs(self):
        records = []
        for year in range(2020, 2026):
            records.extend([
                _normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric="price",
                    period=datetime(year, 1, 1),
                    value=70 + year - 2020,
                    unit="USD/barrel",
                    raw_metadata={"frequency": "annual"},
                ),
                _normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric="inventory",
                    period=datetime(year, 1, 1),
                    value=500 + year,
                    unit="MBBL",
                    raw_metadata={"frequency": "annual"},
                ),
            ])
        chart = NoFetchService(records).build(commodity="crude_oil", year=2025, period="year", chart_ids=["C14"])["charts"]["C14"]
        self.assertEqual(chart["meta"]["coverage"], "partial")
        self.assertTrue(chart["dates"])
        # Annual data has fewer than the 12 observations required by the
        # monthly historical baseline, so anomaly fields remain explicit
        # nulls instead of producing an under-sampled score.
        self.assertTrue(all(value is None for value in chart["z"]))
        self.assertTrue(all(value is None for value in chart["inventoryZ"]))
        self.assertTrue(all(value is None for value in chart["importsZ"]))
        self.assertIn("imports", chart["meta"]["missingMetrics"])
        self.assertIn("supply", chart["meta"]["missingMetrics"])

    def test_usda_rest_adapter_is_preferred_before_soap(self):
        service = DashboardDataService()
        requests = []

        def fake_json(url, params):
            requests.append((url, params))
            return {"data": [{
                "marketYear": "2025",
                "attributeDescription": "Total Supply",
                "unitDescription": "(1000 MT)",
                "value": 1234,
            }]}, None

        service._request_json = fake_json
        service._request_xml = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("REST 成功后不应调用 SOAP"))
        with patch.dict("os.environ", {
            "USDA_PSD_API_KEY": "test-key",
            "USDA_PSD_API_BASE": "https://api.data.gov/usda/fas",
        }, clear=False):
            records, warning = service._fetch_usda_psd(
                "corn",
                {"supply"},
                datetime(2025, 1, 1),
                datetime(2025, 12, 31),
            )
        self.assertIsNone(warning)
        self.assertEqual(len(requests), 1)
        self.assertIn("/api/psd/commodity/0440000/country/all/year/2025", requests[0][0])
        self.assertEqual(records[0]["metric_type"], "supply")
        self.assertEqual(records[0]["raw_metadata"]["frequency"], "annual")

    def test_usda_psd_rest_does_not_double_count_beginning_stocks_or_trade_year(self):
        service = DashboardDataService()

        def fake_json(_url, _params):
            return {"data": [
                {"marketYear": "2025", "attributeDescription": "Beginning Stocks", "unitDescription": "(1000 MT)", "value": 90},
                {"marketYear": "2025", "attributeDescription": "Ending Stocks", "unitDescription": "(1000 MT)", "value": 40},
                {"marketYear": "2025", "attributeDescription": "MY Imports", "unitDescription": "(1000 MT)", "value": 100},
                {"marketYear": "2025", "attributeDescription": "TY Imports", "unitDescription": "(1000 MT)", "value": 900},
                {"marketYear": "2025", "attributeDescription": "MY Exports", "unitDescription": "(1000 MT)", "value": 80},
                {"marketYear": "2025", "attributeDescription": "TY Exports", "unitDescription": "(1000 MT)", "value": 800},
            ]}, None

        service._request_json = fake_json
        service._request_xml = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("REST 成功后不应调用 SOAP"))
        with patch.dict("os.environ", {
            "USDA_PSD_API_KEY": "test-key",
            "USDA_PSD_API_BASE": "https://api.data.gov/usda/fas",
        }, clear=False):
            records, warning = service._fetch_usda_psd(
                "corn",
                {"imports", "exports", "inventory"},
                datetime(2025, 1, 1),
                datetime(2025, 12, 31),
            )

        self.assertIsNone(warning)
        by_metric = {row["metric_type"]: row for row in records}
        self.assertEqual(set(by_metric), {"imports", "exports", "inventory"})
        self.assertEqual(by_metric["imports"]["value"], 100.0)
        self.assertEqual(by_metric["exports"]["value"], 80.0)
        self.assertEqual(by_metric["inventory"]["value"], 40.0)

    def test_trade_chart_keeps_one_provider_and_unit(self):
        records = []
        for year in (2024, 2025):
            records.extend([
                _normalized_record(
                    source="comtrade",
                    commodity="corn",
                    metric="imports",
                    period=datetime(year, 1, 1),
                    value=100 + year,
                    unit="USD",
                    raw_metadata={"frequency": "annual"},
                ),
                _normalized_record(
                    source="comtrade",
                    commodity="corn",
                    metric="exports",
                    period=datetime(year, 1, 1),
                    value=50 + year,
                    unit="USD",
                    raw_metadata={"frequency": "annual"},
                ),
                _normalized_record(
                    source="usda_psd",
                    commodity="corn",
                    metric="imports",
                    period=datetime(year, 1, 1),
                    value=10 + year,
                    unit="1000 MT",
                    raw_metadata={"frequency": "annual"},
                ),
                _normalized_record(
                    source="usda_psd",
                    commodity="corn",
                    metric="exports",
                    period=datetime(year, 1, 1),
                    value=5 + year,
                    unit="1000 MT",
                    raw_metadata={"frequency": "annual"},
                ),
            ])
        service = NoFetchService(records)
        payload = service.build(commodity="corn", year=2025, period="year", chart_ids=["C05"])
        chart = payload["charts"]["C05"]
        self.assertEqual(chart["unit"], "USD")
        self.assertEqual(chart["dates"], ["2024", "2025"])
        self.assertEqual(chart["meta"]["source"], "comtrade")

    def test_monthly_trade_prefers_compatible_eia_over_annual_comtrade(self):
        records = []
        for metric, value in (("imports", 1000), ("exports", 400)):
            records.append(_normalized_record(
                source="comtrade",
                commodity="crude_oil",
                metric=metric,
                period=datetime(2025, 1, 1),
                value=value,
                unit="USD",
                region="全球",
                raw_metadata={"frequency": "annual", "flow": metric},
            ))
        for month in range(1, 4):
            for metric, value in (("imports", 60 + month), ("exports", 30 + month)):
                records.append(_normalized_record(
                    source="eia",
                    commodity="crude_oil",
                    metric=metric,
                    period=datetime(2025, month, 1),
                    value=value,
                    unit="MBBL/D",
                    region="US",
                    raw_metadata={"frequency": "monthly"},
                ))
        chart = NoFetchService(records).build(
            commodity="crude_oil", year=2025, period="month", chart_ids=["C05"], scope="US",
        )["charts"]["C05"]
        self.assertEqual(chart["dates"], ["2025.01", "2025.02", "2025.03"])
        self.assertEqual(chart["imports"], [61.0, 62.0, 63.0])
        self.assertEqual(chart["unit"], "MBBL/D")
        self.assertEqual(chart["meta"]["source"], "eia")

    def test_trade_totals_deduplicate_revisions_and_do_not_mix_units(self):
        records = []
        for metric, value in (("imports", 100), ("exports", 20)):
            old = _normalized_record(
                source="comtrade", commodity="corn", metric=metric,
                period=datetime(2024, 1, 1), value=value, unit="USD", region="156",
                raw_metadata={"frequency": "annual", "flow": metric, "origin": "156", "destination": "全球"},
            )
            old["fetched_at"] = datetime(2026, 8, 19)
            new = _normalized_record(
                source="comtrade", commodity="corn", metric=metric,
                period=datetime(2024, 1, 1), value=value, unit="USD", region="全球" if metric == "imports" else "中国",
                raw_metadata={"frequency": "annual", "flow": metric, "origin": "全球" if metric == "imports" else "中国", "destination": "中国" if metric == "imports" else "全球"},
            )
            new["fetched_at"] = datetime(2026, 8, 20)
            records.extend([old, new])
        records.append(_normalized_record(
            source="comtrade", commodity="corn", metric="exports",
            period=datetime(2024, 1, 1), value=3.5, unit="metric_ton", region="中国",
            raw_metadata={"frequency": "annual", "flow": "exports", "origin": "中国", "destination": "全球"},
        ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2024, period="year", chart_ids=["C05"],
        )["charts"]["C05"]
        self.assertEqual(chart["imports"], [100.0])
        self.assertEqual(chart["exports"], [20.0])
        self.assertEqual(chart["net"], [80.0])
        self.assertEqual(chart["unit"], "USD")

    def test_c09_uses_real_usage_attribute_instead_of_world_region(self):
        records = [
            _normalized_record(
                source="usda_psd", commodity="corn", metric="usage",
                period=datetime(2025, 1, 1), value=value, unit="1000 MT", region="WORLD",
                raw_metadata={"frequency": "annual", "attribute": attribute},
            )
            for attribute, value in (("Feed and Residual", 70), ("FSI Consumption", 30))
        ]
        chart = NoFetchService(records).build(
            commodity="corn", year=2025, period="year", chart_ids=["C09"],
        )["charts"]["C09"]
        self.assertEqual([row["name"] for row in chart["usageParts"]], ["饲料及损耗", "食品、种用及工业消费"])
        self.assertEqual([row["value"] for row in chart["usageParts"]], [70.0, 30.0])
        self.assertEqual(chart["meta"]["displayTitle"], "用途结构")

    def test_c09_marks_aggregate_only_usage_as_not_a_breakdown(self):
        records = [
            _normalized_record(
                source="eia", commodity=commodity, metric="usage",
                period=datetime(2025, 1, 1), value=100, unit="MBBL/D", region="US",
                raw_metadata={"frequency": "monthly", "geoScope": "US"},
            )
            for commodity in ("crude_oil", "iron_ore")
        ]
        for commodity in ("crude_oil", "iron_ore"):
            chart = NoFetchService([row for row in records if row["sub_category"] == commodity]).build(
                commodity=commodity, year=2025, period="month", chart_ids=["C09"], scope="US",
            )["charts"]["C09"]
            self.assertFalse(chart["usageBreakdownAvailable"], commodity)
            self.assertEqual(chart["usageBreakdownReason"], "only_total_consumption", commodity)
            usage_section = chart["meta"]["sectionCoverage"]["usage"]
            self.assertFalse(usage_section["available"], commodity)
            self.assertFalse(usage_section["breakdownAvailable"], commodity)
            self.assertIn("usage_breakdown", chart["meta"]["missingMetrics"], commodity)

    def test_c10_fallback_labels_the_latest_aligned_trade_year(self):
        records = make_annual_price_records("corn", 2020, 2026)
        for release_year in range(2020, 2025):
            for metric, value in (("imports", 100 + release_year), ("exports", 40 + release_year)):
                records.append(_normalized_record(
                    source="comtrade", commodity="corn", metric=metric,
                    period=datetime(release_year, 1, 1), value=value, unit="USD",
                    region="全球", raw_metadata={"frequency": "annual", "flow": metric},
                ))
        chart = NoFetchService(records).build(
            commodity="corn", year=2026, period="month", chart_ids=["C10"],
        )["charts"]["C10"]
        self.assertEqual(chart["dates"][-1], "2024")
        self.assertEqual(chart["tradeUnit"], "USD")
        self.assertEqual(chart["meta"]["snapshotYear"], 2024)
        self.assertEqual(chart["meta"]["latestAvailableDate"], "2024-01-01")

    def test_trade_regression_keeps_small_nonzero_slope_for_raw_usd_values(self):
        x = [2_476_814_376, 8_022_663_740, 7_099_904_541, 9_009_616_898, 3_751_806_581]
        y = [143.0372, 229.1182, 273.1716, 221.9224, 166.8529]
        slope, intercept = DashboardDataService._regression(x, y)
        self.assertNotEqual(slope, 0)
        self.assertAlmostEqual(slope * min(x) + intercept, 152.7650, places=3)
        self.assertAlmostEqual(slope * max(x) + intercept, 250.9846, places=3)

    def test_c10_direct_view_labels_last_aligned_trade_month(self):
        records = [
            _normalized_record(
                source="eia", commodity="crude_oil", metric="price",
                period=datetime(2026, month, 1), value=70 + month,
                unit="USD/barrel", region="US",
                raw_metadata={"frequency": "monthly"},
            )
            for month in range(1, 9)
        ]
        records.extend([
            _normalized_record(
                source="eia", commodity="crude_oil", metric=metric,
                period=datetime(2026, month, 1), value=value + month,
                unit="MBBL/D", region="US",
                raw_metadata={"frequency": "monthly"},
            )
            for month in range(1, 6)
            for metric, value in (("imports", 60), ("exports", 30))
        ])
        chart = NoFetchService(records).build(
            commodity="crude_oil", year=2026, period="month", chart_ids=["C10"],
        )["charts"]["C10"]
        self.assertEqual(chart["dates"][-1], "2026.05")
        self.assertEqual(chart["meta"]["latestAvailableDate"], "2026-05-01")
        self.assertTrue(all(source["dataAsOf"] == "2026-05-01" for source in chart["meta"]["sources"]))

    def test_backend_derived_fields_are_present(self):
        with patch.dict("os.environ", {"MARKET_PRICE_PROVIDER": "off", "CHART_EXTERNAL_FETCH": "off"}, clear=False):
            payload = NoFetchService(make_price_records("soybean")).build(commodity="soybean", year=2025, period="quarter", chart_ids=["C02", "C04", "C05", "C10", "C12", "C14", "C15", "C16", "C17", "C18"])
        self.assertIn("mom", payload["charts"]["C02"])
        self.assertIn("yoy", payload["charts"]["C02"])
        self.assertIn("categoryRows", payload["charts"]["C02"])
        self.assertIn("z", payload["charts"]["C04"])
        self.assertNotIn("positiveRatio", payload["charts"]["C04"])
        self.assertNotIn("negativeRatio", payload["charts"]["C04"])
        self.assertIn("net", payload["charts"]["C05"])
        self.assertIn("correlation", payload["charts"]["C10"])
        self.assertIn("tradeAmount", payload["charts"]["C10"])
        self.assertTrue(all(len(point) == 4 for point in payload["charts"]["C10"]["points"]))
        self.assertIn("energyContribution", payload["charts"]["C12"])
        self.assertIn("inventoryZ", payload["charts"]["C14"])
        self.assertIn("categoryRows", payload["charts"]["C14"])
        self.assertIn("rollingCorrelation", payload["charts"]["C15"])
        self.assertTrue(payload["charts"]["C17"]["calendar"])
        self.assertIn("composite", payload["charts"]["C18"])
        self.assertIn("supplyGapRate", payload["charts"]["C18"])
        self.assertIn("inventoryZ", payload["charts"]["C18"])

    def test_public_market_price_is_normalised_and_traced(self):
        timestamps = [
            int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp()),
            int(datetime(2025, 1, 31, tzinfo=timezone.utc).timestamp()),
            int(datetime(2025, 2, 3, tzinfo=timezone.utc).timestamp()),
        ]
        response_payload = {
            "chart": {
                "result": [{
                    "meta": {"symbol": "ZC=F"},
                    "timestamp": timestamps,
                    "indicators": {"quote": [{"close": [500, 510, 520]}]},
                }],
                "error": None,
            },
        }

        def client_factory(**kwargs):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json=response_payload))
            return httpx.Client(transport=transport, **kwargs)

        written = []
        with patch.dict("os.environ", {"MARKET_PRICE_PROVIDER": "yahoo"}, clear=False):
            service = DashboardDataService(
                query_records=lambda **_kwargs: [],
                write_records=written.extend,
                http_client_factory=client_factory,
            )
            payload = service.build(commodity="corn", year=2025, period="month", chart_ids=["C01"], allow_external=True)

        self.assertEqual(payload["status"], "unavailable")
        self.assertNotEqual(payload["charts"]["C01"]["meta"]["source"], "yahoo_finance")
        self.assertEqual(payload["charts"]["C01"]["meta"]["coverage"], "unavailable")
        self.assertIn("OFFICIAL_PRICE_SOURCE_REQUIRED", {
            gap.get("code") for gap in payload["charts"]["C01"]["meta"]["acceptedGaps"]
        })
        self.assertFalse(payload["charts"]["C01"]["meta"]["isDemo"])
        self.assertEqual(len(written), 3)
        self.assertAlmostEqual(written[0]["value"], 500 * 0.393684, places=5)

    def test_usda_psd_xml_is_mapped_to_real_balance_metrics(self):
        payload = b"""
        <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
          <soap:Body>
            <getWorldDatabyCommodityResponse>
              <getWorldDatabyCommodityResult>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>Total Supply</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>1200</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>Total Consumption</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>1100</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>Ending Stocks</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>300</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>Beginning Stocks</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>900</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>MY Imports</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>100</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>TY Imports</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>900</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>MY Exports</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>80</Value>
                </Commodity>
                <Commodity>
                  <Commodity_code>0440000</Commodity_code>
                  <Country_Code>00</Country_Code><Country_Name>WORLD</Country_Name>
                  <Market_Year>2025</Market_Year><Calendar_Year>2026</Calendar_Year>
                  <Attribute_Description>TY Exports</Attribute_Description>
                  <Unit_Description>(1000 MT)</Unit_Description><Value>800</Value>
                </Commodity>
              </getWorldDatabyCommodityResult>
            </getWorldDatabyCommodityResponse>
          </soap:Body>
        </soap:Envelope>
        """
        service = DashboardDataService()
        service._request_xml = lambda *_args, **_kwargs: (payload, None)
        with patch.dict("os.environ", {
            "USDA_PSD_API_KEY": "",
            "USDA_API_KEY": "",
            "API_DATA_GOV_KEY": "",
        }, clear=False):
            records, warning = service._fetch_usda_psd(
                "corn",
                {"supply", "demand", "inventory", "imports", "exports"},
                datetime(2025, 1, 1),
                datetime(2025, 12, 31),
            )
        self.assertIsNone(warning)
        self.assertEqual({row["metric_type"] for row in records}, {"supply", "demand", "inventory", "imports", "exports"})
        by_metric = {row["metric_type"]: row for row in records}
        self.assertEqual(by_metric["imports"]["value"], 100.0)
        self.assertEqual(by_metric["exports"]["value"], 80.0)
        self.assertTrue(all(row["raw_metadata"]["frequency"] == "annual" for row in records))

    def test_comtrade_preview_creates_import_export_and_trace_rows(self):
        service = DashboardDataService()
        requested = []

        def fake_json(url, params):
            requested.append((url, dict(params)))
            flow = params["flowCode"]
            return {
                "data": [{
                    "refYear": int(params["period"]),
                    "flowCode": flow,
                    "reporterCode": 156,
                    "partnerCode": 0,
                    "primaryValue": 100 if flow == "M" else 60,
                    "netWgt": 1000 if flow == "M" else 600,
                }],
            }, None

        service._request_json = fake_json
        checkpoints = []
        with patch.dict("os.environ", {
            "COMTRADE_API_KEY": "",
            # The copied deployment example uses M for the keyed endpoint;
            # the no-key preview must still stay on its official annual path.
            "COMTRADE_FREQUENCY": "M",
            "COMTRADE_PUBLIC_BASE_URL": "https://comtradeapi.un.org/public/v1/preview/C/A/HS",
        }, clear=False):
            records, warning = service._fetch_comtrade(
                "corn",
                datetime(2025, 1, 1),
                datetime(2025, 12, 31),
                {"imports", "exports", "trade_flow"},
            )
        self.assertIsNone(warning)
        self.assertEqual({row["metric_type"] for row in records}, {"imports", "exports", "trade_flow"})
        self.assertTrue(all(row["raw_metadata"]["frequency"] == "annual" for row in records))
        self.assertTrue(all(row["evidence_id"].startswith("evidence-") for row in records))
        self.assertTrue(requested)
        self.assertTrue(all("/C/A/HS" in url for url, _params in requested))
        self.assertTrue(all(params["period"] == "2025" for _url, params in requested))

    def test_comtrade_keyed_path_fetches_months_as_metric_tons(self):
        service = DashboardDataService()

        def fake_json(_url, params):
            return {
                "data": [{
                    "period": params["period"],
                    "reporterCode": 156,
                    "partnerCode": 0,
                    "netWgt": 2500,
                    "primaryValue": 999,
                }],
            }, None

        service._request_json = fake_json
        checkpoints = []
        with patch.dict("os.environ", {
            "COMTRADE_API_KEY": "test-key",
            "COMTRADE_FREQUENCY": "M",
            "COMTRADE_MIN_INTERVAL_SECONDS": "0",
            "COMTRADE_PERIOD_BATCH_SIZE": "1",
        }, clear=False):
            records, warning = service._fetch_comtrade(
                "corn",
                datetime(2025, 1, 1),
                datetime(2025, 2, 28),
                {"imports", "exports", "trade_flow"},
                batch_writer=lambda batch: checkpoints.append(batch),
            )
        self.assertIsNone(warning)
        self.assertTrue(records)
        self.assertTrue(all(row["unit"] == "metric_ton" for row in records))
        self.assertTrue(all(row["raw_metadata"]["frequency"] == "monthly" for row in records))
        self.assertTrue(all(row["value"] == 2.5 for row in records))
        self.assertEqual(len(checkpoints), 2)

    def test_eia_series_maps_configured_balance_metric(self):
        service = DashboardDataService()

        def fake_json(_url, _params):
            return {"response": {"data": [{"period": "2025-01", "value": "123", "units": "1000 barrels"}]}}, None

        service._request_json = fake_json
        with patch.dict("os.environ", {
            "EIA_API_KEY": "test-key",
            "EIA_SERIES_CRUDE_OIL_INVENTORY": "PET.TEST.M",
        }, clear=False):
            records, warning = service._fetch_eia(
                "crude_oil",
                datetime(2025, 1, 1),
                datetime(2025, 2, 28),
                {"inventory"},
            )
        self.assertIsNone(warning)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["metric_type"], "inventory")
        self.assertEqual(records[0]["unit"], "1000 barrels")
        self.assertEqual(records[0]["raw_metadata"]["rawUnit"], "1000 barrels")
        self.assertEqual(records[0]["raw_metadata"]["frequency"], "monthly")

    def test_eia_series_suffix_preserves_weekly_frequency_for_date_rows(self):
        service = DashboardDataService()

        def fake_json(_url, _params):
            return {"response": {"data": [{"period": "2025-01-03", "value": "76.5", "units": "USD/barrel"}]}}, None

        service._request_json = fake_json
        with patch.dict("os.environ", {
            "EIA_API_KEY": "test-key",
            "EIA_SERIES_CRUDE_OIL": "PET.RWTC.W",
        }, clear=False):
            records, warning = service._fetch_eia(
                "crude_oil",
                datetime(2025, 1, 1),
                datetime(2025, 1, 31),
                {"price"},
            )
        self.assertIsNone(warning)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["raw_metadata"]["frequency"], "weekly")

    def test_world_bank_csv_maps_iron_ore_monthly_price(self):
        body = b'date,"Iron Ore, cfr spot"\n2025-01-01,101.5\n'

        def client_factory(**kwargs):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
            return httpx.Client(transport=transport, **kwargs)

        service = DashboardDataService(http_client_factory=client_factory)
        with patch.dict("os.environ", {"WORLD_BANK_DATA_URL": "https://example.test/pink.csv"}, clear=False):
            records, warning = service._fetch_world_bank("iron_ore", datetime(2025, 1, 1), datetime(2025, 12, 31))
        self.assertIsNone(warning)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source"], "world_bank")
        self.assertEqual(records[0]["unit"], "USD/dmt")
        self.assertEqual(records[0]["raw_metadata"]["sourceUnit"], "$/dmt")
        self.assertEqual(records[0]["raw_metadata"]["frequency"], "monthly")

    def test_usgs_csv_maps_wide_annual_balance_metrics(self):
        body = (
            b"Year,Production,Apparent Consumption,Imports,Exports,Stocks\n"
            b"2025,100,80,20,10,5\n"
        )

        def client_factory(**kwargs):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
            return httpx.Client(transport=transport, **kwargs)

        service = DashboardDataService(http_client_factory=client_factory)
        with patch.dict("os.environ", {"USGS_IRON_ORE_DATA_URL": "https://example.test/iron.csv"}, clear=False):
            records, warning = service._fetch_usgs_iron_ore(
                "iron_ore",
                {"supply", "demand", "inventory", "imports", "exports"},
                datetime(2025, 1, 1),
                datetime(2025, 12, 31),
            )
        self.assertIsNone(warning)
        self.assertEqual({row["metric_type"] for row in records}, {"supply", "demand", "inventory", "imports", "exports"})
        self.assertTrue(all(row["raw_metadata"]["frequency"] == "annual" for row in records))

    def test_usgs_historical_window_uses_ds140_when_no_override_is_configured(self):
        body = (
            b"Year,Production,Apparent Consumption,Imports,Exports,Stocks\n"
            b"2019,100,80,20,10,5\n"
        )
        requested_urls = []

        def client_factory(**kwargs):
            def handler(request):
                requested_urls.append(str(request.url))
                return httpx.Response(200, content=body)

            transport = httpx.MockTransport(handler)
            return httpx.Client(transport=transport, **kwargs)

        service = DashboardDataService(http_client_factory=client_factory)
        with patch.dict("os.environ", {
            "USGS_MCS_DATA_URL": "",
            "USGS_IRON_ORE_DATA_URL": "",
            "USGS_MCS_RELEASE_DATE": "",
        }, clear=False), patch(
            "server.dashboard_data.USGS_IRON_ORE_DATA_URL",
            "https://example.test/ds140.csv",
        ):
            records, warning = service._fetch_usgs_iron_ore(
                "iron_ore",
                {"supply", "demand", "inventory"},
                datetime(2016, 1, 1),
                datetime(2019, 12, 31),
            )
        self.assertIsNone(warning)
        self.assertTrue(records)
        self.assertEqual(requested_urls, ["https://example.test/ds140.csv"])
        self.assertEqual(records[0]["raw_metadata"]["releaseDate"], "2024-06-04")

    def test_iron_balance_and_risk_use_one_usgs_mcs_scope(self):
        records = []
        # C18 inventory pressure deliberately needs three prior observations
        # before it can form a historical deviation score.
        for year in range(2022, 2026):
            for metric, value in (
                ("price", 95 + year - 2024),
                ("imports", 20),
                ("supply", 120),
                ("demand", 90),
                ("inventory", 5),
                ("usage", 80),
            ):
                records.append(_normalized_record(
                    source="usgs_mcs",
                    commodity="iron_ore",
                    metric=metric,
                    period=datetime(year, 1, 1),
                    value=value,
                    unit="USD/metric_ton" if metric == "price" else "metric_ton",
                    region="US",
                    source_url="https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information",
                    raw_metadata={"frequency": "annual", "geoScope": "US", "releaseDate": "2025-02-01", "fileHash": "e" * 64},
                ))
        service = NoFetchService(records)
        payload = service.build(
            commodity="iron_ore",
            year=2025,
            period="month",
            chart_ids=["C06", "C11", "C18"],
        )
        for chart_id in ("C06", "C11", "C18"):
            chart = payload["charts"][chart_id]
            self.assertTrue(chart["meta"]["source"].startswith("usgs_mcs"))
            self.assertIn(chart["meta"]["coverage"], {"frequencyFallback", "snapshotFallback"})
            self.assertEqual(chart["meta"]["sources"][0]["geoScope"], "US")
        self.assertTrue(payload["charts"]["C06"]["supply"])
        self.assertTrue(payload["charts"]["C11"]["riskValues"])
        self.assertTrue(payload["charts"]["C18"]["composite"])

    def test_open_meteo_keeps_reanalysis_and_precipitation_metadata(self):
        service = DashboardDataService()
        service._request_json = lambda *_args, **_kwargs: ({
            "daily": {
                "time": ["2025-01-01", "2025-01-02"],
                "temperature_2m_mean": [10, 12],
                "precipitation_sum": [2, 6],
            },
        }, None)
        records, warning = service._fetch_open_meteo("corn", datetime(2025, 1, 1), datetime(2025, 1, 2))
        self.assertIsNone(warning)
        self.assertEqual(len(records), 4)
        self.assertTrue(all(record["raw_metadata"]["dataset"] == "Open-Meteo ERA5/ERA5-Land reanalysis" for record in records))
        self.assertEqual({record["metric_type"] for record in records}, {"weather_temperature", "weather_precipitation"})
        precipitation = [record for record in records if record["metric_type"] == "weather_precipitation"]
        self.assertEqual(precipitation[-1]["value"], 6)

    def test_climate_baseline_excludes_selected_observation_inside_reference_window(self):
        labels = [f"{year:04d}.01" for year in range(1991, 2021)]
        values = [float(year - 1990) for year in range(1991, 2021)]
        temperature = {"dates": labels, "values": values}
        precipitation = {"dates": labels, "values": values}
        result = _weather_climate_anomalies(
            {"dates": ["2020.01"], "values": [1000.0]},
            {"dates": ["2020.01"], "values": [1000.0]},
            temperature,
            precipitation,
            period="month",
        )
        self.assertEqual(result["climateBaseline"]["temperatureSamples"]["01"], 29)
        self.assertEqual(result["climateBaseline"]["precipitationSamples"]["01"], 29)
        self.assertIsNotNone(result["temperatureZ"][0])
        self.assertIsNotNone(result["precipitationZ"][0])

    def test_jodi_cache_keeps_balance_rows_when_trade_is_fetched_first(self):
        csv_payload = (
            "REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE\n"
            "CN,2025-01,CRUDEOIL,TOTIMPSB,KTONS,10,1\n"
            "CN,2025-01,CRUDEOIL,INDPROD,KTONS,20,1\n"
            "CN,2025-01,CRUDEOIL,REFINOBS,KTONS,999,1\n"
            "CN,2025-01,CRUDEOIL,TOTDEMO,KTONS,30,1\n"
            "CN,2025-01,CRUDEOIL,DIRECUSE,KTONS,5,1\n"
        ).encode()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            handle.writestr("world.csv", csv_payload)
        service = DashboardDataService(allowed_sources={"jodi"})
        service._request_bytes = lambda *_args, **_kwargs: (archive.getvalue(), None)

        imports, warning = service._fetch_jodi(
            "crude_oil", {"imports"}, datetime(2025, 1, 1), datetime(2025, 1, 31)
        )
        supply, second_warning = service._fetch_jodi(
            "crude_oil", {"supply"}, datetime(2025, 1, 1), datetime(2025, 1, 31)
        )
        demand, third_warning = service._fetch_jodi(
            "crude_oil", {"demand"}, datetime(2025, 1, 1), datetime(2025, 1, 31)
        )
        usage, fourth_warning = service._fetch_jodi(
            "crude_oil", {"usage"}, datetime(2025, 1, 1), datetime(2025, 1, 31)
        )
        self.assertIsNone(warning)
        self.assertIsNone(second_warning)
        self.assertIsNone(third_warning)
        self.assertIsNone(fourth_warning)
        self.assertEqual(len(imports), 1)
        self.assertEqual(imports[0]["value"], 10000.0)
        self.assertEqual(len(supply), 1)
        self.assertEqual(supply[0]["value"], 20000.0)
        self.assertEqual(len(demand), 1)
        self.assertEqual(demand[0]["value"], 30000.0)
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage[0]["value"], 5000.0)

    def test_jodi_gas_uses_gas_flow_codes_and_one_demand_definition(self):
        csv_payload = (
            "REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE,ASSESSMENT_CODE\n"
            "CN,2025-01,NATGASCM,INSDPROD,M3,100,1\n"
            "CN,2025-01,NATGASCM,TOTDEMC,M3,200,1\n"
            "CN,2025-01,NATGASCM,TOTDEMO,M3,180,1\n"
            "CN,2025-01,NATGASCM,CLOSTLV,M3,50,1\n"
            "CN,2025-01,NATGASCM,TOTIMPSB,M3,10,1\n"
            "CN,2025-01,NATGASCM,TOTEXPSB,M3,4,1\n"
        ).encode()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            handle.writestr("gas.csv", csv_payload)
        service = DashboardDataService(allowed_sources={"jodi"})
        service._request_bytes = lambda *_args, **_kwargs: (archive.getvalue(), None)

        records, warning = service._fetch_jodi(
            "natural_gas",
            {"supply", "demand", "usage", "inventory", "imports", "exports"},
            datetime(2025, 1, 1),
            datetime(2025, 1, 31),
        )

        self.assertIsNone(warning)
        by_metric = {row["metric_type"]: row for row in records}
        self.assertEqual(set(by_metric), {"supply", "demand", "usage", "inventory", "imports", "exports"})
        self.assertEqual(by_metric["supply"]["value"], 100.0)
        self.assertEqual(by_metric["demand"]["value"], 180.0)
        self.assertEqual(by_metric["usage"]["value"], 180.0)
        self.assertEqual(by_metric["inventory"]["value"], 50.0)
        self.assertEqual(by_metric["demand"]["raw_metadata"]["flow"], "TOTDEMO")

    def test_nasa_power_preserves_daily_anomaly_provenance(self):
        service = DashboardDataService(allowed_sources={"nasa_power"})
        requested = {}
        def request_json(_url, params):
            requested.update(params)
            return ({
                "properties": {
                    "parameter": {
                        "T2M": {"20250101": 10, "20250102": 12},
                        "PRECTOTCORR": {"20250101": 2, "20250102": 6},
                    },
                },
            }, None)
        service._request_json = request_json
        records, warning = service._fetch_nasa_power(
            "corn", datetime(2025, 1, 1), datetime(2025, 1, 2)
        )
        self.assertIsNone(warning)
        self.assertEqual(len(records), 4)
        self.assertEqual(requested["time-standard"], "UTC")
        self.assertTrue(all(record["raw_metadata"]["dataset"] == "NASA POWER Daily API" for record in records))
        self.assertTrue(all(record["raw_metadata"]["dataVersion"] == "NASA-POWER-Daily-UTC-v1" for record in records))
        self.assertEqual({record["metric_type"] for record in records}, {"weather_temperature", "weather_precipitation"})
        precipitation = [record for record in records if record["metric_type"] == "weather_precipitation"]
        self.assertEqual(precipitation[-1]["value"], 6.0)

    def test_fao_requires_explicit_elements_and_normalises_quantity_units(self):
        service = DashboardDataService(allowed_sources={"fao"})
        service._request_json = lambda *_args, **_kwargs: ({
            "data": [
                {"year": 2025, "Element": "Production", "Value": 2_000_000, "Unit": "t", "Area": "World"},
                {"year": 2025, "Element": "Import Quantity", "Value": 3_000, "Unit": "t", "Area": "China"},
                {"year": 2025, "Element": "Import Value", "Value": 99, "Unit": "1000 USD", "Area": "China"},
                {"year": 2025, "Element": "Stock Variation", "Value": 10_000, "Unit": "t", "Area": "World"},
            ]
        }, None)

        records, warning = service._fetch_fao(
            "corn", {"production", "imports", "inventory"}, datetime(2025, 1, 1), datetime(2025, 12, 31)
        )

        by_metric = {record["metric_type"]: record for record in records}
        self.assertEqual(set(by_metric), {"production", "imports"})
        self.assertEqual(by_metric["production"]["unit"], "1000 MT")
        self.assertEqual(by_metric["production"]["value"], 2000.0)
        self.assertEqual(by_metric["imports"]["value"], 3.0)
        self.assertIn("跳过", warning or "")

    def test_record_id_is_stable_across_provider_revisions(self):
        from server.dashboard_data import _normalized_record

        base = {
            "source": "eia",
            "commodity": "crude_oil",
            "metric": "inventory",
            "period": datetime(2025, 1, 1),
            "value": 100.0,
            "unit": "provider",
            "region": "US",
        }
        first = _normalized_record(
            **base,
            raw_metadata={"series": "PET.TEST.M", "frequency": "monthly"},
        )
        revised = _normalized_record(
            **{**base, "value": 101.0, "unit": "MBBL"},
            raw_metadata={"series": "PET.TEST.M", "frequency": "monthly", "rawUnit": "MBBL"},
        )
        self.assertEqual(first["record_id"], revised["record_id"])
        self.assertEqual(first["evidence_id"], revised["evidence_id"])


if __name__ == "__main__":
    unittest.main()
