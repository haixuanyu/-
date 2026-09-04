import os
import unittest
from datetime import datetime
from unittest.mock import patch

from server.backfill_dashboard_data import run_backfill
from server.dashboard_data import _normalized_record


class FakeBackfillService:
    def __init__(self):
        self.records = []
        self.fetch_calls = []

    def query_records(self, **_kwargs):
        return list(self.records)

    def _missing_window_pairs(self, records, commodities, metrics, **_kwargs):
        return [(commodity, metric) for commodity in commodities for metric in metrics]

    def _stale_pairs(self, _records):
        return []

    def _fetch_missing(self, commodities, metrics, start, end, missing):
        self.fetch_calls.append((set(commodities), set(metrics), start, end, missing))
        return [
            _normalized_record(
                source="test_source",
                commodity=next(iter(commodities)),
                metric="price",
                period=datetime(2025, 1, 1),
                value=100,
                unit="USD/ton",
            )
        ], ["测试来源不可用"]

    @staticmethod
    def _dedupe_records(records):
        return records


class DashboardBackfillTests(unittest.TestCase):
    def test_backfill_continues_and_imports_fetched_records(self):
        service = FakeBackfillService()
        imported = []
        with patch.dict(os.environ, {"DATABASE_URL": "mysql://test"}, clear=False), patch(
            "server.backfill_dashboard_data.import_records",
            side_effect=lambda records, dry_run=False: imported.append((records, dry_run)) or type(
                "Stats", (), {"inserted": len(records), "updated": 0, "unchanged": 0}
            )(),
        ):
            summary = run_backfill(
                commodities=["corn"],
                from_year=2020,
                to_date=datetime(2026, 8, 20),
                service=service,
            )

        self.assertEqual(summary.fetched, 1)
        self.assertEqual(summary.inserted, 1)
        self.assertEqual(len(imported), 1)
        self.assertEqual(len(summary.results[0].warnings), 1)
        self.assertEqual(service.fetch_calls[0][4][0][0], "corn")
        self.assertEqual(summary.results[0].checkpoints[0]["source"], "test_source")
        self.assertEqual(summary.results[0].checkpoints[0]["period"], "2025-01")

    def test_dry_run_passes_through_without_write(self):
        service = FakeBackfillService()
        imported = []
        with patch.dict(os.environ, {"DATABASE_URL": "mysql://test"}, clear=False), patch(
            "server.backfill_dashboard_data.import_records",
            side_effect=lambda records, dry_run=False: imported.append(dry_run) or type(
                "Stats", (), {"inserted": 0, "updated": 0, "unchanged": len(records)}
            )(),
        ):
            summary = run_backfill(
                commodities=["corn"],
                from_year=2020,
                to_date=datetime(2026, 8, 20),
                dry_run=True,
                service=service,
            )

        self.assertEqual(imported, [True])
        self.assertTrue(summary.dry_run)


if __name__ == "__main__":
    unittest.main()
