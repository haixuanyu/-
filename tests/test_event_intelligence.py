import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from server.event_intelligence import explain_anomalies, infer_event_impacts, merge_anomaly_windows, parse_gdacs, parse_nga_warnings, parse_ucdp_rows, parse_usgs, robust_anomalies, score_event
from server.event_store import EventStore
from server.news_runtime import NewsRuntime


class EventStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = EventStore(Path(self.temp.name) / "events.sqlite3")
        self.event = {
            "sourceId": "gdacs", "externalId": "EQ-1", "eventType": "disaster:earthquake",
            "title": "Earthquake near export port", "summary": "Port closure and oil tanker disruption",
            "publishedAt": "2024-01-01T00:00:00+00:00", "severity": "Orange", "sourceQuality": 1.0,
            "sourceUrl": "https://example.test/event", "rawPayload": {"version": 1},
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_backfill_is_idempotent_and_revision_is_preserved(self):
        first = self.store.upsert_events([self.event])
        second = self.store.upsert_events([self.event])
        changed = {**self.event, "rawPayload": {"version": 2}, "summary": "Revised evidence"}
        third = self.store.upsert_events([changed])
        self.assertEqual(first["accepted"], 1)
        self.assertEqual(second["unchanged"], 1)
        self.assertEqual(third["revisions"], 1)
        self.assertEqual(self.store.list_events()[0]["revision"], 2)

    def test_three_failures_open_circuit_and_last_success_is_retained(self):
        self.store.record_source_success("test", latency_ms=10, candidate_count=3, accepted_count=2, route="direct")
        for _ in range(3):
            self.store.record_source_failure("test", latency_ms=20, route="direct", error=TimeoutError("late"))
        health = self.store.get_source_health("test")
        self.assertEqual(health["status"], "circuit_open")
        self.assertTrue(health["lastSuccessAt"])
        self.assertTrue(self.store.circuit_open("test"))

    def test_last_known_good_news_snapshot(self):
        self.store.save_news_snapshot({"items": [{"id": "one"}]})
        payload, success = self.store.load_news_snapshot()
        self.assertEqual(payload["items"][0]["id"], "one")
        self.assertTrue(success)

    def test_windowed_event_query_keeps_historical_evidence(self):
        old_event = {**self.event, "externalId": "old", "publishedAt": "2022-03-01T00:00:00+00:00", "title": "Black Sea oil route warning"}
        recent_event = {**self.event, "externalId": "recent", "publishedAt": "2026-08-01T00:00:00+00:00", "title": "Recent earthquake"}
        self.store.upsert_events([old_event, recent_event])
        rows = self.store.list_events_for_windows(
            [("2022-02-15T00:00:00+00:00", "2022-04-15T00:00:00+00:00")],
            search_terms=("black sea", "oil"),
            limit=10,
        )
        self.assertEqual([row["externalId"] for row in rows], ["old"])

    def test_news_read_is_local_and_below_two_seconds(self):
        published_at = datetime.now(timezone.utc).isoformat()
        self.store.save_news_snapshot({"items": [
            {"id": "one", "url": "https://www.reuters.com/world/test", "publishedAt": published_at, "articleCount": 1},
            {"id": "retired", "url": "https://www.ithome.com/0/000/000.htm", "publishedAt": published_at, "articleCount": 1},
        ], "providerState": {}})
        runtime = NewsRuntime(self.store)
        started = time.monotonic()
        payload = runtime.read(days=2, limit=20)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(payload["items"][0]["id"], "one")
        self.assertEqual(payload["totalCount"], 1)
        self.assertEqual(payload["provider"], "persistent-cache")

    @patch("server.news_runtime.search_news")
    def test_empty_news_probe_is_recorded_as_success(self, search_news):
        search_news.return_value = {
            "items": [],
            "providerRuns": [
                {"providerId": "china_rss", "status": "empty", "resultCount": 0},
                {"providerId": "global_rss", "status": "empty", "resultCount": 0},
            ],
            "providerState": {},
        }
        runtime = NewsRuntime(self.store)
        self.assertEqual(runtime.refresh()["status"], "empty")
        self.assertEqual(search_news.call_args.kwargs["provider_ids"], ["china_rss", "global_rss"])
        self.assertEqual(self.store.get_source_health("china_rss")["status"], "normal")


class AdapterAndAttributionTests(unittest.TestCase):
    def test_official_geojson_parsers_preserve_evidence_fields(self):
        gdacs = parse_gdacs({"features": [{"id": "FL-1", "geometry": {"coordinates": [10, 20]}, "properties": {"eventtype": "FL", "name": "Flood", "fromdate": "2024-01-01T00:00:00Z", "alertlevel": "Red", "url": "https://gdacs.example/1"}}]})
        usgs = parse_usgs({"features": [{"id": "eq-1", "geometry": {"coordinates": [30, 40, 5]}, "properties": {"title": "M 6.0", "time": 1704067200000, "mag": 6.0, "url": "https://usgs.example/1"}}]})
        self.assertEqual(gdacs[0]["longitude"], 10.0)
        self.assertEqual(gdacs[0]["severity"], "Red")
        self.assertEqual(usgs[0]["eventType"], "disaster:earthquake")
        self.assertEqual(usgs[0]["latitude"], 40.0)

    def test_nga_structured_warning_parser_keeps_coordinate_and_issue_time(self):
        rows = [["P", 1571, 2024, "75", "BASS STRAIT.\nUNDERWATER OPERATIONS 37-57.00S 148-13.00E.", "101515Z MAY 2024"]]
        parsed = parse_nga_warnings(rows)
        self.assertEqual(parsed[0]["sourceId"], "nga_navwarnings")
        self.assertAlmostEqual(parsed[0]["latitude"], -37.95, places=2)
        self.assertAlmostEqual(parsed[0]["longitude"], 148.2167, places=2)
        self.assertTrue(parsed[0]["publishedAt"].startswith("2024-05-10"))

    def test_route_mapping_uses_coordinates_as_a_candidate_hint(self):
        impacts = infer_event_impacts({
            "eventType": "disaster:earthquake", "title": "Magnitude 6 earthquake",
            "summary": "Earthquake near shipping channel", "longitude": 32.2, "latitude": 30.5,
        })
        crude = next(item for item in impacts if item["commodity"] == "crude_oil")
        self.assertIn("suez", crude["routes"])

    def test_ucdp_versioned_rows_are_date_bounded_and_normalized(self):
        rows = parse_ucdp_rows([
            {"id": "ged-old", "date_start": "2020-12-31", "country": "Ukraine"},
            {"id": "ged-new", "date_start": "2022-03-01", "country": "Ukraine", "type_of_violence": "State-based", "latitude": "49.0", "longitude": "32.0", "best": "12"},
        ], date(2021, 1, 1), date(2022, 12, 31))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["externalId"], "ged-new")
        self.assertEqual(rows[0]["sourceUrl"], "https://ucdp.uu.se/downloads/ged/ged251.pdf")

    def test_overlapping_anomaly_windows_are_merged_but_keep_history_floor(self):
        merged = merge_anomaly_windows([
            {"period": "2021-01-02T00:00:00+00:00"},
            {"period": "2021-02-01T00:00:00+00:00"},
            {"period": "2024-01-01T00:00:00+00:00"},
        ])
        self.assertEqual(len(merged), 2)
        self.assertTrue(merged[0][0].startswith("2021-01-01"))

    def test_mad_detection_requires_24_records(self):
        rows = [{"period": f"2024-{index + 1:02d}-01", "value": 10} for index in range(23)]
        rows.append({"period": "2025-12-01", "value": 100})
        anomalies = robust_anomalies(rows)
        self.assertTrue(any(row["value"] == 100 for row in anomalies))

    def test_score_threshold_and_official_precise_gate(self):
        event = {
            "eventId": "one", "sourceId": "gdacs", "sourceQuality": 1.0,
            "title": "Red Sea oil tanker route blocked", "summary": "Suez closure and shipping disruption",
            "publishedAt": "2024-01-03T00:00:00+00:00", "sourceUrl": "https://example.test/evidence",
        }
        anomaly = {"period": "2024-01-05T00:00:00+00:00", "value": 100, "direction": "up"}
        scored = score_event(event, anomaly, commodity="crude_oil", independent_sources=1)
        self.assertIsNotNone(scored)
        self.assertGreaterEqual(scored["score"], 0.72)
        result = explain_anomalies([event], [anomaly], "crude_oil")
        self.assertEqual(result[0]["explanationStatus"], "evidence_found")

    def test_reliable_media_alone_cannot_form_high_confidence_explanation(self):
        media_event = {"eventId": "media", "sourceId": "media", "sourceQuality": 0.65, "title": "Red Sea oil tanker disruption", "summary": "shipping route blocked", "publishedAt": "2024-01-03T00:00:00+00:00"}
        anomaly = {"period": "2024-01-04T00:00:00+00:00", "value": 99}
        self.assertIsNone(score_event(media_event, anomaly, commodity="crude_oil", independent_sources=1))

    def test_known_disruption_cases_clear_threshold_with_independent_evidence(self):
        cases = [
            ("2021-03-25", "Suez canal blocked shipping iron ore", "iron_ore"),
            ("2022-03-01", "Black Sea war grain corn export closure", "corn"),
            ("2022-09-01", "Europe natural gas pipeline sanctions supply disruption", "natural_gas"),
            ("2023-10-01", "Panama canal drought shipping corn restrictions", "corn"),
            ("2024-01-15", "Red Sea Bab el-Mandeb oil tanker attacks", "crude_oil"),
        ]
        for index, (period, title, commodity) in enumerate(cases):
            with self.subTest(title=title):
                event = {"eventId": str(index), "sourceId": "official", "sourceQuality": 0.85, "title": title, "summary": title, "publishedAt": f"{period}T00:00:00+00:00", "sourceUrl": "https://example.gov/evidence"}
                scored = score_event(event, {"period": f"{period}T00:00:00+00:00", "value": 1}, commodity=commodity, independent_sources=2)
                self.assertIsNotNone(scored)
                self.assertGreaterEqual(scored["score"], 0.72)


if __name__ == "__main__":
    unittest.main()
