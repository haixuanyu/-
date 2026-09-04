import asyncio
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import server.main as main
import server.material_store as material_store
from server.dashboard_summary import DEFAULT_SUMMARY_SCHEMA_VERSION
from server.runtime_snapshot import bundle_request_key
from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine


def _window(year, chart_ids=("C01", "C02")):
    return {
        "query": {"commodity": "corn", "year": year, "period": "month", "chartIds": list(chart_ids)},
        "charts": {
            chart_id: {
                "dates": [f"{year}.01"],
                "values": [1],
                "meta": {"trace": {"evidenceCount": 1, "sourceRecordCount": 1}},
            }
            for chart_id in chart_ids
        },
        "warnings": [],
    }


class DashboardBundleTests(unittest.TestCase):
    def setUp(self):
        self.previous_snapshot_env = os.environ.get("RUNTIME_SNAPSHOT_ENABLED")
        os.environ["RUNTIME_SNAPSHOT_ENABLED"] = "false"
        main._DASHBOARD_BUNDLE_CACHE.clear()
        for task in list(main._DASHBOARD_BUNDLE_BUILD_TASKS.values()):
            task.cancel()
        main._DASHBOARD_BUNDLE_BUILD_TASKS.clear()

    def tearDown(self):
        main._DASHBOARD_BUNDLE_CACHE.clear()
        for task in list(main._DASHBOARD_BUNDLE_BUILD_TASKS.values()):
            task.cancel()
        main._DASHBOARD_BUNDLE_BUILD_TASKS.clear()
        if self.previous_snapshot_env is None:
            os.environ.pop("RUNTIME_SNAPSHOT_ENABLED", None)
        else:
            os.environ["RUNTIME_SNAPSHOT_ENABLED"] = self.previous_snapshot_env

    def test_hot_bundle_reads_one_row_and_slices_requested_charts(self):
        payload = {
            "query": {"commodity": "corn", "period": "month", "chartIds": list(main.CHART_IDS)},
            "availableYears": ["2025", "2026", "all"],
            "windows": {"2025": _window(2025), "2026": _window(2026), "all": _window("all")},
            "cache": {"status": "bundle-summary"},
        }
        persisted = {"payload": payload, "generated_at": datetime.now(timezone.utc), "record_watermark": None}
        with patch.object(main, "load_dashboard_chart_bundle", return_value=persisted) as loader, \
             patch.object(main, "build_dashboard_payload", side_effect=AssertionError("bundle hot path must not rebuild")):
            response = asyncio.run(main.dashboard_chart_bundle(
                commodity="corn", period="month", ids="C01",
            ))

        loader.assert_called_once()
        self.assertEqual(response["availableYears"], ["2025", "2026", "all"])
        self.assertEqual(set(response["windows"]["2025"]["charts"]), {"C01"})
        self.assertNotIn("evidenceIds", response["windows"]["2025"]["charts"]["C01"].get("meta", {}))

    def test_missing_bundle_builds_all_years_once_and_keeps_compact_windows(self):
        calls = []

        def build(**kwargs):
            calls.append(kwargs)
            year = kwargs["year"]
            return {"query": {"commodity": "corn", "year": year, "period": "month"}, "charts": {"C01": {"dates": [f"{year}.01"], "values": [1], "meta": {}}}, "warnings": []}

        with patch.object(main, "load_dashboard_chart_bundle", return_value=None), \
             patch.object(main, "load_dashboard_chart_summary", return_value=None), \
             patch.object(main, "build_dashboard_payload", side_effect=build), \
             patch.object(main, "upsert_dashboard_chart_bundles", return_value=1):
            response = asyncio.run(main.dashboard_chart_bundle(commodity="corn", period="month", ids="C01"))

        self.assertEqual(len(calls), main.chart_current_year() - main.chart_history_start_year() + 2)
        self.assertIn("all", response["availableYears"])
        self.assertNotIn("evidenceIds", response["windows"]["all"]["charts"]["C01"].get("meta", {}))

    def test_bundle_store_round_trip_is_atomic_row(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        material_store.ensure_dashboard_summary_schema(engine)
        generated = datetime(2026, 8, 30, tzinfo=timezone.utc)
        row = {
            "commodity": "corn", "period": "month", "scope_key": "", "schema_version": DEFAULT_SUMMARY_SCHEMA_VERSION,
            "payload": {"availableYears": ["2026", "all"], "windows": {"2026": _window(2026), "all": _window("all")}},
            "generated_at": generated,
        }
        with patch.object(material_store, "get_engine", return_value=engine):
            self.assertEqual(material_store.upsert_dashboard_chart_bundles([row]), 1)
            loaded = material_store.load_dashboard_chart_bundle(commodity="corn", period="month", schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION)
        self.assertEqual(loaded["payload"]["availableYears"], ["2026", "all"])
        self.assertEqual(loaded["generated_at"], generated)

    def test_bundle_snapshot_key_excludes_year(self):
        first = bundle_request_key(commodity="corn", period="month", chart_ids=["C01"])
        second = bundle_request_key(commodity="corn", period="month", chart_ids=["C01"])
        self.assertEqual(first, second)

    def test_unavailable_live_bundle_falls_back_to_snapshot(self):
        live_payload = {
            "query": {"commodity": "corn", "period": "month", "chartIds": ["C01"]},
            "availableYears": ["2025", "all"],
            "windows": {
                "2025": {"status": "unavailable", "charts": {"C01": {"dates": [], "values": []}}},
                "all": {"status": "unavailable", "charts": {"C01": {"dates": [], "values": []}}},
            },
        }
        snapshot_payload = {
            "dataMode": "local-snapshot",
            "query": {"commodity": "corn", "period": "month", "chartIds": ["C01"]},
            "availableYears": ["2025", "all"],
            "windows": {"2025": _window(2025), "all": _window("all")},
        }
        with patch.dict(os.environ, {"RUNTIME_SNAPSHOT_ENABLED": "true"}), \
             patch.object(main, "_publication_in_progress", return_value=False), \
             patch.object(main, "_database_circuit_open", return_value=False), \
             patch.object(main, "_dashboard_chart_bundle_live", return_value=live_payload), \
             patch.object(main, "_read_bundle_snapshot", return_value=snapshot_payload) as read_snapshot, \
             patch.object(main, "_record_database_failure") as record_failure, \
             patch.object(main, "_record_database_success") as record_success:
            response = asyncio.run(main.dashboard_chart_bundle(commodity="corn", period="month", ids="C01"))

        self.assertIs(response, snapshot_payload)
        read_snapshot.assert_called_once_with(
            commodity="corn", period="month", chart_ids=["C01"], scope=None,
        )
        record_failure.assert_called_once()
        record_success.assert_not_called()


if __name__ == "__main__":
    unittest.main()
