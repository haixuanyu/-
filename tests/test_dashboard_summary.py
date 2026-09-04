import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine

import server.main as main
import server.material_store as material_store
from server.dashboard_summary import (
    DEFAULT_SUMMARY_SCHEMA_VERSION,
    build_dashboard_summary_rows,
    compact_dashboard_payload,
)


class _FakeSummaryService:
    def __init__(self):
        self.calls = []

    def build(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "status": "mysql",
            "query": {
                "commodity": kwargs["commodity"],
                "year": kwargs["year"],
                "period": kwargs["period"],
                "chartIds": list(kwargs["chart_ids"]),
            },
            "dataWindow": {"latestAvailableDate": f"{kwargs['year']}-12-01"},
            "charts": {
                "C01": {
                    "dates": [f"{kwargs['year']}.01", f"{kwargs['year']}.02"],
                    "values": [1, 2],
                    "meta": {
                        "evidenceIds": ["evidence-1", "evidence-2"],
                        "sourceRecordIds": ["record-1", "record-2"],
                    },
                },
            },
            "warnings": [],
        }


class DashboardSummaryTests(unittest.TestCase):
    def test_compaction_is_render_only_and_detaches_trace(self):
        payload = {
            "status": "mysql",
            "charts": {
                "C01": {
                    "dates": ["2025.01"],
                    "values": [1],
                    "meta": {
                        "evidenceIds": [f"e-{index}" for index in range(8)],
                        "sourceRecordIds": [f"r-{index}" for index in range(8)],
                    },
                },
            },
        }
        compact, traces = compact_dashboard_payload(
            "corn|2025|month|C01|charts-v9",
            payload,
            datetime.now(timezone.utc),
        )

        meta = compact["charts"]["C01"]["meta"]
        self.assertNotIn("evidenceIds", meta)
        self.assertNotIn("sourceRecordIds", meta)
        self.assertEqual(meta["trace"]["evidenceCount"], 8)
        self.assertEqual(len(meta["trace"]["evidencePreview"]), 5)
        self.assertEqual(len(traces[0]["payload"]["evidenceIds"]), 8)
        self.assertTrue(compact["charts"]["C01"]["revision"])

    def test_compaction_keeps_sparse_aligned_period_points(self):
        payload = {
            "dataWindow": {"historyStart": "2020-01-01"},
            "charts": {
                "C01": {
                    "dates": [f"2025.{month:02d}" for month in range(1, 25)],
                    "values": list(range(24)),
                    "lower": list(range(100, 124)),
                    "meta": {},
                },
                "C17": {
                    "calendar": [[f"2025.{month:02d}", month] for month in range(1, 25)],
                    "meta": {},
                },
                "C13": {
                    "links": [{"source": "a", "target": "b", "value": 1}],
                    "nodes": [{"name": "a"}, {"name": "b"}],
                    "meta": {},
                },
            },
        }
        month, _ = compact_dashboard_payload(
            "corn|2025|month|C01,C13,C17|charts-v9",
            payload,
            datetime.now(timezone.utc),
        )
        self.assertEqual(len(month["charts"]["C01"]["dates"]), 12)
        self.assertEqual(len(month["charts"]["C01"]["values"]), 12)
        self.assertEqual(len(month["charts"]["C17"]["calendar"]), 12)
        self.assertEqual(len(month["charts"]["C13"]["links"]), 1)

        quarter, _ = compact_dashboard_payload(
            "corn|2025|quarter|C01|charts-v9",
            payload,
            datetime.now(timezone.utc),
        )
        self.assertEqual(len(quarter["charts"]["C01"]["dates"]), 4)

        annual_payload = {
            "dataWindow": {"historyStart": "2020-01-01"},
            "charts": {"C01": {
                "dates": [str(year) for year in range(2018, 2028)],
                "values": list(range(10)),
                "meta": {},
            }},
        }
        annual, _ = compact_dashboard_payload(
            "corn|2026|year|C01|charts-v9",
            annual_payload,
            datetime.now(timezone.utc),
        )
        self.assertEqual(annual["charts"]["C01"]["dates"], [str(year) for year in range(2020, 2027)])

        annual_calendar, _ = compact_dashboard_payload(
            "corn|2026|year|C17|charts-v9",
            {"dataWindow": {"historyStart": "2020-01-01"}, "charts": {"C17": payload["charts"]["C17"]}},
            datetime.now(timezone.utc),
        )
        self.assertEqual(len(annual_calendar["charts"]["C17"]["calendar"]), 12)

    def test_summary_matrix_builds_all_periods_without_writing(self):
        service = _FakeSummaryService()
        rows = build_dashboard_summary_rows(
            service=service,
            commodities=["corn"],
            from_year=2025,
            to_year=2025,
            schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION,
            concurrency=1,
        )

        self.assertEqual(len(rows), 3)
        self.assertEqual({row["period"] for row in rows}, {"month", "quarter", "year"})
        self.assertTrue(all(row["payload"]["charts"]["C01"]["meta"]["trace"]["truncated"] for row in rows))
        self.assertTrue(all(call["allow_external"] is False for call in service.calls))
        self.assertTrue(all(set(call["chart_ids"]) == set(main.CHART_IDS) for call in service.calls))

    def test_summary_store_round_trip_and_revision(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        material_store.ensure_dashboard_summary_schema(engine)
        generated_at = datetime(2026, 8, 29, tzinfo=timezone.utc)
        row = {
            "commodity": "corn",
            "year": 2026,
            "period": "month",
            "schema_version": DEFAULT_SUMMARY_SCHEMA_VERSION,
            "payload": {"charts": {"C01": {"dates": ["2026.01"], "values": [1]}}},
            "generated_at": generated_at,
            "record_watermark": generated_at,
        }
        with patch.object(material_store, "get_engine", return_value=engine):
            self.assertEqual(material_store.upsert_dashboard_chart_summaries([row]), 1)
            loaded = material_store.load_dashboard_chart_summary(
                commodity="corn",
                year=2026,
                period="month",
                schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION,
            )
            revision = material_store.dashboard_summary_revision(DEFAULT_SUMMARY_SCHEMA_VERSION)

        self.assertEqual(loaded["payload"]["charts"]["C01"]["values"], [1])
        self.assertEqual(loaded["generated_at"], generated_at)
        self.assertEqual(revision, generated_at)

    def test_summary_publication_snapshot_rolls_back_updates_and_inserts(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        material_store.ensure_dashboard_summary_schema(engine)
        first_time = datetime(2026, 8, 29, tzinfo=timezone.utc)
        second_time = datetime(2026, 8, 30, tzinfo=timezone.utc)
        first = {
            "commodity": "corn",
            "year": 2026,
            "period": "month",
            "schema_version": DEFAULT_SUMMARY_SCHEMA_VERSION,
            "payload": {"charts": {"C01": {"dates": ["2026.01"], "values": [1]}}},
            "generated_at": first_time,
            "record_watermark": first_time,
        }
        changed = {**first, "payload": {"charts": {"C01": {"dates": ["2026.01"], "values": [2]}}}, "generated_at": second_time, "record_watermark": second_time}
        inserted = {**first, "period": "quarter", "payload": {"charts": {"C01": {"dates": ["2026.Q1"], "values": [3]}}}}
        with patch.object(material_store, "get_engine", return_value=engine):
            material_store.upsert_dashboard_chart_summaries([first])
            material_store.upsert_dashboard_chart_summaries([changed, inserted], batch_id="summary-test-rollback")
            health = material_store.dashboard_summary_health_check([changed, inserted], expected_chart_ids=["C01"])
            restored = material_store.rollback_dashboard_summary_batch("summary-test-rollback")
            loaded = material_store.load_dashboard_chart_summary(
                commodity="corn", year=2026, period="month", schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION,
            )
            removed = material_store.load_dashboard_chart_summary(
                commodity="corn", year=2026, period="quarter", schema_version=DEFAULT_SUMMARY_SCHEMA_VERSION,
            )

        self.assertTrue(health["valid"])
        self.assertEqual(restored["status"], "rolled_back")
        self.assertEqual(loaded["payload"]["charts"]["C01"]["values"], [1])
        self.assertIsNone(removed)

    def test_dashboard_endpoint_reads_persisted_summary_after_memory_miss(self):
        main._DASHBOARD_RESPONSE_CACHE.clear()
        main._DASHBOARD_TRACE_CACHE.clear()
        previous_started_at = main._RUNTIME_STATE.get("startedAt")
        main._RUNTIME_STATE["startedAt"] = "test"
        persisted = {
            "payload": {
                "query": {"commodity": "corn", "year": 2026, "period": "month", "chartIds": list(main.CHART_IDS)},
                "charts": {"C01": {"dates": ["2026.01"], "values": [1], "meta": {}}},
                "warnings": [],
            },
            "generated_at": datetime.now(timezone.utc),
            "record_watermark": None,
        }
        with patch.object(main, "load_dashboard_chart_summary", return_value=persisted), \
             patch.object(main, "dashboard_summary_revision", return_value=None), \
             patch.object(main, "build_dashboard_payload", side_effect=AssertionError("raw build should not run")):
            response = asyncio.run(main.dashboard_charts(
                commodity="corn", year=2026, period="month", ids="C01", trace="summary",
            ))

        try:
            self.assertEqual(response["cache"]["status"], "summary-db")
            self.assertEqual(set(response["charts"]), {"C01"})
            self.assertEqual(response["query"]["chartIds"], ["C01"])
        finally:
            main._RUNTIME_STATE["startedAt"] = previous_started_at
            main._DASHBOARD_RESPONSE_CACHE.clear()
            main._DASHBOARD_TRACE_CACHE.clear()

    def test_readiness_reuses_persisted_summary_without_coverage_rebuild(self):
        main._DASHBOARD_RESPONSE_CACHE.clear()
        main._DASHBOARD_READINESS_CACHE.clear()
        previous_started_at = main._RUNTIME_STATE.get("startedAt")
        main._RUNTIME_STATE["startedAt"] = "test"
        persisted = {
            "payload": {
                "query": {"commodity": "corn", "year": 2026, "period": "month", "chartIds": list(main.CHART_IDS)},
                "charts": {
                    "C01": {
                        "dates": ["2026.01"],
                        "values": [1],
                        "meta": {"coverage": "complete", "qualityStatus": "valid"},
                    },
                },
                "warnings": [],
            },
            "generated_at": datetime.now(timezone.utc),
            "record_watermark": None,
        }
        try:
            with patch.object(main, "load_dashboard_chart_summary", return_value=persisted), \
                 patch.object(main, "dashboard_summary_revision", return_value=None), \
                 patch.object(main, "build_dashboard_coverage", side_effect=AssertionError("coverage rebuild should not run")):
                response = asyncio.run(main.dashboard_readiness(
                    commodity="corn", year=2026, period="month", ids="C01",
                ))
        finally:
            main._RUNTIME_STATE["startedAt"] = previous_started_at
            main._DASHBOARD_RESPONSE_CACHE.clear()
            main._DASHBOARD_READINESS_CACHE.clear()

        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["summary"]["totalCharts"], 1)

    def test_background_summary_commit_drops_raw_fallback_cache(self):
        main._DASHBOARD_RESPONSE_CACHE.clear()
        main._DASHBOARD_TRACE_CACHE.clear()
        main._DASHBOARD_READINESS_CACHE.clear()
        previous_started_at = main._RUNTIME_STATE.get("startedAt")
        main._RUNTIME_STATE["startedAt"] = "test"
        key = main._dashboard_cache_key(commodity="corn", year=2026, period="month", chart_ids=["C01"])
        main._put_dashboard_cache(key, {"charts": {"C01": {}}, "warnings": []})
        with patch.object(main, "rebuild_dashboard_summaries", return_value={"status": "completed"}):
            try:
                asyncio.run(main._rebuild_dashboard_summary_window(commodity="corn", year=2026))
            finally:
                main._RUNTIME_STATE["startedAt"] = previous_started_at
                main._DASHBOARD_RESPONSE_CACHE.clear()
                main._DASHBOARD_TRACE_CACHE.clear()
                main._DASHBOARD_READINESS_CACHE.clear()
        self.assertFalse(main._DASHBOARD_RESPONSE_CACHE)


if __name__ == "__main__":
    unittest.main()
