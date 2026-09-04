import os
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

import server.main as main
from server.data_runtime import verify_runtime_snapshot
from server.dashboard_data import CHART_IDS, DASHBOARD_CALCULATION_VERSION, build_c18_snapshot_from_c06
from server.runtime_snapshot import (
    chart_request_key,
    close_snapshot_readers,
    map_request_key,
    publish_snapshot,
)


class RuntimeFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.temp.name)
        main._DB_FAILURE_TIMES = []
        main._DB_CIRCUIT_OPEN_UNTIL = 0.0
        main._DASHBOARD_SUMMARY_BACKOFF_UNTIL = 0.0
        main._DASHBOARD_SUMMARY_FAILURES = 0

    def tearDown(self):
        close_snapshot_readers()
        main._DB_FAILURE_TIMES = []
        main._DB_CIRCUIT_OPEN_UNTIL = 0.0
        main._DASHBOARD_SUMMARY_BACKOFF_UNTIL = 0.0
        main._DASHBOARD_SUMMARY_FAILURES = 0
        self.temp.cleanup()

    def publish_chart(self):
        key = chart_request_key(
            commodity="corn", year=2025, period="month", chart_ids=["C01"], scope=None,
        )
        publish_snapshot(
            [{
                "kind": "chart",
                "requestKey": key,
                "payload": {
                    "query": {"commodity": "corn", "year": 2025, "period": "month", "chartIds": ["C01"]},
                    "status": "mysql",
                    "charts": {"C01": {"dates": ["2025.01"], "values": [12], "meta": {"coverage": "complete"}}},
                    "warnings": [],
                },
            }],
            snapshot_id="fallback-snapshot",
            root=self.runtime / "snapshots",
        )

    def publish_stale_full_chart(self):
        key = chart_request_key(
            commodity="corn", year=2025, period="month", chart_ids=CHART_IDS, scope=None,
        )
        publish_snapshot(
            [{
                "kind": "chart",
                "requestKey": key,
                "payload": {
                    "calculationVersion": "dashboard-calc-v2-old",
                    "query": {"commodity": "corn", "year": 2025, "period": "month", "chartIds": list(CHART_IDS)},
                    "status": "mixed",
                    "charts": {
                        "C01": {"dates": ["2025.01"], "values": [12], "meta": {"coverage": "complete"}},
                        "C18": {"dates": ["2025.01"], "values": [99], "meta": {"coverage": "complete"}},
                    },
                    "warnings": [],
                },
            }],
            snapshot_id="stale-full-snapshot",
            root=self.runtime / "snapshots",
        )

    def publish_stale_c18_with_c06_balance(self):
        key = chart_request_key(
            commodity="corn", year=2020, period="month", chart_ids=CHART_IDS, scope=None,
        )
        c06_meta = {
            "coverage": "snapshotFallback",
            "effectiveFrequency": "annual",
            "frequency": "annual",
            "source": "usda_psd",
            "selectedScope": "global",
            "availableScopes": ["global"],
            "sourceRecordIds": ["supply-2020", "demand-2020", "stock-2020"],
            "sources": [{"id": "usda_psd", "coverage": "snapshotFallback"}],
            "qualityStatus": "warning",
            "latestAvailableDate": "2020-01-01",
        }
        publish_snapshot(
            [{
                "kind": "chart",
                "requestKey": key,
                "payload": {
                    "calculationVersion": "dashboard-calc-v3-c18-stock-balance",
                    "query": {"commodity": "corn", "year": 2020, "period": "month", "chartIds": list(CHART_IDS)},
                    "status": "mixed",
                    "charts": {
                        "C06": {
                            "dates": ["2020"],
                            "supply": [120],
                            "demand": [100],
                            "stock": [40],
                            "flowUnit": "1000 MT",
                            "inventoryUnit": "1000 MT",
                            "meta": c06_meta,
                        },
                        "C18": {
                            "dates": [],
                            "values": [],
                            "composite": [],
                            "meta": {"coverage": "frequencyMismatch"},
                        },
                    },
                    "warnings": [],
                },
            }],
            snapshot_id="stale-c18-with-c06-snapshot",
            root=self.runtime / "snapshots",
        )

    async def test_chart_uses_exact_disk_snapshot_after_live_failure(self):
        self.publish_chart()
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_dashboard_charts_live", side_effect=HTTPException(status_code=503, detail="db")):
            payload = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01")
        self.assertEqual(payload["dataMode"], "local-snapshot")
        self.assertEqual(payload["cache"]["status"], "disk-snapshot")
        self.assertEqual(payload["charts"]["C01"]["values"], [12])
        self.assertEqual(payload["charts"]["C01"]["meta"]["snapshotId"], "fallback-snapshot")

    async def test_chart_timeout_uses_exact_disk_snapshot(self):
        self.publish_chart()

        async def slow_live(**_kwargs):
            await asyncio.sleep(0.05)

        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_dashboard_chart_timeout", return_value=0.001), \
             patch.object(main, "_dashboard_charts_live", side_effect=slow_live):
            payload = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01")
        self.assertEqual(payload["dataMode"], "local-snapshot")
        self.assertEqual(payload["cache"]["status"], "disk-snapshot")

    async def test_stale_version_degrades_only_incompatible_chart(self):
        self.publish_stale_full_chart()
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_dashboard_charts_live", side_effect=HTTPException(status_code=503, detail="db")):
            payload = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01,C18")
        self.assertEqual(payload["dataMode"], "local-snapshot")
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["charts"]["C01"]["values"], [12])
        self.assertTrue(payload["charts"]["C18"]["meta"]["snapshotUnavailable"])
        self.assertEqual(payload["charts"]["C18"]["meta"]["sourceCalculationVersion"], "dashboard-calc-v2-old")
        self.assertEqual(payload["charts"]["C18"]["meta"]["expectedCalculationVersion"], DASHBOARD_CALCULATION_VERSION)
        self.assertEqual(payload["unavailableCharts"], ["C18"])

    async def test_stale_c18_is_repaired_from_real_c06_balance_snapshot(self):
        self.publish_stale_c18_with_c06_balance()
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_dashboard_charts_live", side_effect=HTTPException(status_code=503, detail="db")):
            payload = await main.dashboard_charts(commodity="corn", year=2020, period="month", ids="C18")
        chart = payload["charts"]["C18"]
        self.assertEqual(chart["dates"], ["2020"])
        self.assertIsNotNone(chart["supplyGap"][0])
        self.assertIsNone(chart["composite"][0])
        self.assertEqual(chart["meta"]["coverage"], "snapshotFallback")
        self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
        self.assertEqual(chart["meta"]["missingMetrics"], [])
        self.assertEqual(chart["meta"]["snapshotRepair"], "c18_from_c06_balance_snapshot")
        self.assertNotIn("unavailableCharts", payload)
        self.assertTrue(any(item.get("code") == "C18_SNAPSHOT_REPAIRED" for item in payload["warnings"]))

    def test_stale_summary_c18_is_not_reused_after_calculation_rollout(self):
        persisted = {
            "payload": {
                "calculationVersion": "dashboard-calc-v3-c18-stock-balance",
                "charts": {"C18": {"dates": [], "meta": {"coverage": "frequencyMismatch"}}},
            },
            "generated_at": None,
            "record_watermark": None,
        }
        with patch.object(main, "_dashboard_runtime_started", return_value=True), \
             patch.object(main, "_dashboard_summary_enabled", return_value=True), \
             patch.object(main, "load_dashboard_chart_summary", return_value=persisted):
            self.assertIsNone(main._dashboard_summary_memory_entry(commodity="corn", year=2020, period="month"))

    def test_c18_snapshot_repair_supports_all_2020_annual_balance_sources(self):
        cases = (
            ("corn", "usda_psd", "global"),
            ("soybean", "usda_psd", "global"),
            ("iron_ore", "usgs_mcs", "US"),
        )
        for commodity, source, scope in cases:
            with self.subTest(commodity=commodity):
                chart = build_c18_snapshot_from_c06(
                    {
                        "dates": ["2020"],
                        "supply": [90],
                        "demand": [100],
                        "stock": [50],
                        "flowUnit": "1000 MT",
                        "inventoryUnit": "1000 MT",
                        "meta": {
                            "source": source,
                            "selectedScope": scope,
                            "effectiveFrequency": "annual",
                            "frequency": "annual",
                            "availableScopes": [scope],
                            "qualityStatus": "warning",
                        },
                    },
                    commodity=commodity,
                    year=2020,
                    period="month",
                    scope=scope,
                )
                self.assertIsNotNone(chart)
                self.assertEqual(chart["meta"]["missingMetrics"], [])
                self.assertEqual(chart["meta"]["effectiveFrequency"], "annual")
                self.assertIsNotNone(chart["supplyGap"][0])
                self.assertIsNone(chart["composite"][0])

    def test_runtime_snapshot_verification_checks_calculation_version(self):
        self.publish_chart()
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime)}, clear=False):
            result = verify_runtime_snapshot(root=self.runtime / "snapshots")
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "calculation_version_mismatch")
        self.assertEqual(result["expectedCalculationVersion"], DASHBOARD_CALCULATION_VERSION)

    async def test_map_timeout_uses_exact_disk_snapshot(self):
        key = map_request_key(layer_id="trade-route", commodity="corn", year=2025)
        publish_snapshot(
            [{
                "kind": "map",
                "requestKey": key,
                "payload": {
                    "layerId": "trade-route",
                    "provider": "mysql",
                    "status": "available",
                    "availability": "available",
                    "filters": {"commodity": "corn", "year": 2025},
                    "items": [],
                    "warnings": [],
                    "warningDetails": [],
                },
            }],
            snapshot_id="map-timeout-snapshot",
            root=self.runtime / "snapshots",
        )

        async def slow_live(**_kwargs):
            await asyncio.sleep(0.05)

        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_map_api_timeout", return_value=0.001), \
             patch.object(main, "_map_layer_live", side_effect=slow_live):
            payload = await main.map_layer("trade-route", commodity="corn", year=2025)
        self.assertEqual(payload["dataMode"], "local-snapshot")
        self.assertEqual(payload["provider"], "local-snapshot")
        self.assertEqual(payload["snapshotId"], "map-timeout-snapshot")

    async def test_map_uses_bundled_natural_gas_reference_when_live_layer_fails(self):
        key = map_request_key(layer_id="trade-route", commodity="natural_gas", year=2025)
        publish_snapshot(
            [{
                "kind": "map",
                "requestKey": key,
                "payload": {
                    "layerId": "trade-route",
                    "provider": "mysql",
                    "status": "available",
                    "availability": "available",
                    "filters": {"commodity": "natural_gas", "year": 2025},
                    "items": [],
                    "warnings": [],
                    "warningDetails": [],
                    "countryAggregate": True,
                    "detailAvailable": False,
                    "detailLevel": "country_aggregate",
                },
            }],
            snapshot_id="map-fallback-snapshot",
            root=self.runtime / "snapshots",
        )
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_map_layer_live", side_effect=HTTPException(status_code=503, detail="db")):
            payload = await main.map_layer("trade-route", commodity="natural_gas", year=2025)
        self.assertEqual(payload["provider"], "official-reference")
        self.assertEqual(payload["representation"], "pipeline_network")
        self.assertEqual(payload["pipelineStats"]["pipelineCount"], 12)
        self.assertNotIn("countryAggregate", payload)

    async def test_value_route_request_falls_back_to_verified_quantity_snapshot(self):
        key = map_request_key(
            layer_id="trade-route",
            commodity="corn",
            year=2025,
            measure="quantity",
        )
        publish_snapshot(
            [{
                "kind": "map",
                "requestKey": key,
                "payload": {
                    "layerId": "trade-route",
                    "provider": "mysql",
                    "status": "available",
                    "availability": "available",
                    "filters": {
                        "commodity": "corn",
                        "year": 2025,
                        "measure": "quantity",
                    },
                    "items": [{"id": "route-1", "measureType": "quantity"}],
                    "warnings": [],
                    "warningDetails": [],
                    "mappingStats": {"measure": "quantity"},
                },
            }],
            snapshot_id="map-measure-fallback-snapshot",
            root=self.runtime / "snapshots",
        )
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true"}, clear=False), \
             patch.object(main, "_map_layer_live", side_effect=HTTPException(status_code=503, detail="db")):
            payload = await main.map_layer("trade-route", commodity="corn", year=2025, measure="value")
        self.assertEqual(payload["provider"], "local-snapshot")
        self.assertEqual(payload["measureFallback"], "quantity")
        self.assertEqual(payload["mappingStats"]["requestedMeasure"], "value")
        self.assertEqual(payload["mappingStats"]["measure"], "quantity")
        self.assertEqual(payload["items"][0]["id"], "route-1")
        self.assertTrue(any("实物数量" in (item if isinstance(item, str) else item.get("message", "")) for item in payload["warnings"]))

    async def test_ready_is_200_degraded_when_snapshot_is_available(self):
        self.publish_chart()
        settings = SimpleNamespace(
            deepseek_api_key="",
            agent_protocol="openai",
            agent_model="test-model",
            report_scheduler_enabled=False,
        )
        with patch.dict(os.environ, {"WUZIDITU_RUNTIME_DIR": str(self.runtime), "RUNTIME_SNAPSHOT_ENABLED": "true", "REPORT_SCHEDULER_ENABLED": "false"}, clear=False), \
             patch.object(main, "_probe_database", return_value={"status": "error", "configured": True, "schemaReady": False}), \
             patch.object(main, "get_report_settings", return_value=settings):
            response = await main.health_ready()
        self.assertIsInstance(response, dict)
        self.assertEqual(response["mode"], "snapshot-read-only")
        self.assertTrue(response["coreDataAvailable"])

    def test_database_circuit_opens_after_two_failures_and_recovers_on_success(self):
        main._record_database_failure()
        self.assertFalse(main._database_circuit_open())
        main._record_database_failure()
        self.assertTrue(main._database_circuit_open())
        main._record_database_success()
        self.assertFalse(main._database_circuit_open())
        self.assertEqual(main._DB_FAILURE_TIMES, [])


if __name__ == "__main__":
    unittest.main()
