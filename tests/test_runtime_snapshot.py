import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from server.runtime_snapshot import (
    PublicationActive,
    SnapshotError,
    activate_snapshot,
    chart_request_key,
    bundle_request_key,
    close_snapshot_readers,
    load_current_snapshot,
    map_request_key,
    publication_guard,
    read_snapshot_response,
    read_publication_state,
    snapshot_age,
    verify_snapshot,
    publish_snapshot,
)


class RuntimeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "snapshots"

    def tearDown(self):
        close_snapshot_readers()
        self.temp.cleanup()

    def chart_key(self, scope=None):
        return chart_request_key(
            commodity="corn",
            year=2025,
            period="month",
            chart_ids=["C01"],
            scope=scope,
        )

    def test_candidate_is_not_served_until_atomic_activation(self):
        key = self.chart_key("US")
        candidate = publish_snapshot(
            [{"kind": "chart", "requestKey": key, "payload": {"charts": {"C01": {"meta": {}}}}}],
            snapshot_id="run-one-snapshot",
            root=self.root,
            activate=False,
        )
        self.assertIsNone(load_current_snapshot(root=self.root))
        activated = activate_snapshot(candidate, root=self.root)
        self.assertEqual(activated["snapshotId"], "run-one-snapshot")
        self.assertEqual(read_snapshot_response("chart", key, root=self.root)["charts"]["C01"], {"meta": {}})
        self.assertTrue(verify_snapshot(root=self.root)["valid"])

    def test_duplicate_conflict_keeps_previous_pointer(self):
        key = self.chart_key()
        publish_snapshot(
            [{"kind": "chart", "requestKey": key, "payload": {"charts": {"C01": {"value": 1}}}}],
            snapshot_id="stable-snapshot",
            root=self.root,
        )
        with self.assertRaises(SnapshotError):
            publish_snapshot(
                [
                    {"kind": "chart", "requestKey": key, "payload": {"charts": {"C01": {"value": 1}}}},
                    {"kind": "chart", "requestKey": key, "payload": {"charts": {"C01": {"value": 2}}}},
                ],
                snapshot_id="conflicting-snapshot",
                root=self.root,
            )
        self.assertEqual(load_current_snapshot(root=self.root)["snapshotId"], "stable-snapshot")
        self.assertEqual(read_snapshot_response("chart", key, root=self.root)["charts"]["C01"]["value"], 1)

    def test_scope_and_weather_metric_are_exact_dimensions(self):
        self.assertNotEqual(self.chart_key("US"), self.chart_key("global"))
        self.assertNotEqual(
            map_request_key(layer_id="weather", commodity="corn", year=2025, weather_metric="temperature"),
            map_request_key(layer_id="weather", commodity="corn", year=2025, weather_metric="precipitation"),
        )

    def test_bundle_key_omits_year_and_changes_with_period_or_scope(self):
        month = bundle_request_key(commodity="corn", period="month", chart_ids=["C01"])
        month_again = bundle_request_key(commodity="corn", period="month", chart_ids=["C01"])
        quarter = bundle_request_key(commodity="corn", period="quarter", chart_ids=["C01"])
        self.assertEqual(month, month_again)
        self.assertNotEqual(month, quarter)

    def test_hash_damage_fails_verification(self):
        key = self.chart_key()
        snapshot = publish_snapshot(
            [{"kind": "chart", "requestKey": key, "payload": {"charts": {"C01": {"value": 1}}}}],
            snapshot_id="tamper-snapshot",
            root=self.root,
        )
        database_path = Path(snapshot["sqlitePath"])
        database_path.write_bytes(database_path.read_bytes() + b"tampered")
        with self.assertRaises(SnapshotError):
            verify_snapshot(root=self.root)

    def test_snapshot_age_levels(self):
        now = datetime(2026, 8, 30, tzinfo=timezone.utc)
        base = {"createdAt": (now - timedelta(hours=23)).isoformat()}
        self.assertEqual(snapshot_age(base, now=now)["warningLevel"], "normal")
        base["createdAt"] = (now - timedelta(hours=25)).isoformat()
        self.assertEqual(snapshot_age(base, now=now)["warningLevel"], "warning")
        base["createdAt"] = (now - timedelta(hours=73)).isoformat()
        self.assertEqual(snapshot_age(base, now=now)["warningLevel"], "critical")

    def test_publication_guard_rejects_parallel_run(self):
        with publication_guard("run-a", root=Path(self.temp.name)):
            with self.assertRaises(PublicationActive):
                with publication_guard("run-b", root=Path(self.temp.name)):
                    pass

    def test_publication_guard_records_failure_before_releasing_lock(self):
        with self.assertRaises(RuntimeError):
            with publication_guard("run-failed", root=Path(self.temp.name)):
                raise RuntimeError("candidate audit failed")
        state = read_publication_state(root=Path(self.temp.name))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["failureType"], "RuntimeError")
        self.assertFalse((Path(self.temp.name) / "state" / "publication.lock").exists())


if __name__ == "__main__":
    unittest.main()
