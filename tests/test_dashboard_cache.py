import unittest
import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx

import server.main as main


class DashboardResponseCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._runtime_snapshot_env = patch.dict(
            os.environ,
            {"RUNTIME_SNAPSHOT_ENABLED": "false"},
            clear=False,
        )
        self._runtime_snapshot_env.start()
        main._DASHBOARD_RESPONSE_CACHE.clear()
        for task in list(main._DASHBOARD_REFRESH_TASKS.values()):
            task.cancel()
        main._DASHBOARD_REFRESH_TASKS.clear()
        for task in list(main._DASHBOARD_BUILD_TASKS.values()):
            task.cancel()
        main._DASHBOARD_BUILD_TASKS.clear()
        main._DASHBOARD_BUILD_SEMAPHORES.clear()
        main._DASHBOARD_TRACE_CACHE.clear()
        main._DASHBOARD_READINESS_CACHE.clear()

    async def asyncTearDown(self):
        for task in list(main._DASHBOARD_REFRESH_TASKS.values()):
            task.cancel()
        main._DASHBOARD_REFRESH_TASKS.clear()
        for task in list(main._DASHBOARD_BUILD_TASKS.values()):
            task.cancel()
        main._DASHBOARD_BUILD_TASKS.clear()
        main._DASHBOARD_BUILD_SEMAPHORES.clear()
        main._DASHBOARD_TRACE_CACHE.clear()
        main._DASHBOARD_READINESS_CACHE.clear()
        main._DASHBOARD_RESPONSE_CACHE.clear()
        self._runtime_snapshot_env.stop()

    @staticmethod
    def traced_payload(chart_ids=("C01",)):
        charts = {}
        for chart_id in chart_ids:
            charts[chart_id] = {
                "dates": ["2025.01", "2025.02"],
                "values": [1, 2],
                "unit": "USD/ton",
                "meta": {
                    "source": "mysql",
                    "sources": [{"id": "mysql", "label": "内部数据仓库"}],
                    "evidenceIds": [f"evidence-{chart_id}-{index}" for index in range(8)],
                    "sourceRecordIds": [f"record-{chart_id}-{index}" for index in range(8)],
                },
            }
        return {"status": "mysql", "charts": charts, "warnings": []}

    async def test_cold_request_returns_snapshot_then_reuses_fresh_cache(self):
        calls = []

        def fake_build(**kwargs):
            calls.append(kwargs)
            return {
                "status": "mysql",
                "charts": {"C01": {"dates": ["2025.01"], "values": [1]}},
                "warnings": [],
            }

        with patch.dict("os.environ", {
            "CHART_EXTERNAL_FETCH": "off",
            "CHART_RESPONSE_FRESH_TTL": "300",
            "CHART_RESPONSE_STALE_TTL": "86400",
        }, clear=False), patch.object(main, "build_dashboard_payload", side_effect=fake_build):
            first = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01")
            second = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01")

        self.assertEqual(len(calls), 1)
        self.assertEqual(first["cache"]["status"], "miss")
        self.assertFalse(first["cache"]["refreshing"])
        self.assertEqual(second["cache"]["status"], "fresh")
        self.assertFalse(main._DASHBOARD_REFRESH_TASKS)

    async def test_stale_snapshot_is_returned_while_database_refresh_runs(self):
        key = main._dashboard_cache_key(commodity="corn", year=2025, period="month", chart_ids=["C01"])
        self.assertTrue(key.endswith(f"|{main._DASHBOARD_PAYLOAD_SCHEMA_VERSION}"))
        entry = main._put_dashboard_cache(key, {"status": "mysql", "charts": {"C01": {}}, "warnings": []})
        entry["generated_at"] = datetime.now(timezone.utc) - timedelta(seconds=301)

        with patch.dict("os.environ", {
            "CHART_EXTERNAL_FETCH": "off",
            "CHART_RESPONSE_FRESH_TTL": "300",
            "CHART_RESPONSE_STALE_TTL": "86400",
        }, clear=False):
            payload = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01")

        self.assertEqual(payload["cache"]["status"], "stale")
        self.assertTrue(payload["cache"]["refreshing"])

    async def test_old_c18_process_cache_is_discarded_after_calculation_upgrade(self):
        key = main._dashboard_cache_key(
            commodity="corn", year=2026, period="month", chart_ids=["C18"],
        )
        main._put_dashboard_cache(key, {
            "status": "mysql",
            "charts": {"C18": {"dates": ["2026"], "composite": [39], "meta": {}}},
            "warnings": [],
        })

        self.assertIsNone(main._get_dashboard_cache(key))
        self.assertNotIn(key, main._DASHBOARD_RESPONSE_CACHE)

    async def test_legacy_c11_baseline_block_is_repaired_for_each_year_window(self):
        indicators = ["异常波动", "价格压力", "来源集中", "外部扰动", "库存脆弱", "传导风险"]

        def legacy_window(value):
            return {
                "charts": {
                    "C11": {
                        "indicators": indicators,
                        "riskValues": [],
                        "stateValues": [],
                        "previous": [],
                        "dimensionDetails": [
                            {"name": indicators[0], "current": value, "previous": value - 1, "sampleCount": 24},
                            {"name": indicators[1], "current": value + 10, "previous": value + 9, "sampleCount": 12},
                            {"name": indicators[2], "current": None, "previous": None, "sampleCount": 0},
                            {"name": indicators[3], "current": None, "previous": None, "sampleCount": 0},
                            {"name": indicators[4], "current": None, "previous": None, "sampleCount": 0},
                            {"name": indicators[5], "current": None, "previous": None, "sampleCount": 0},
                        ],
                        "meta": {
                            "qualityStatus": "invalid",
                            "coverage": "frequencyMismatch",
                            "qualityIssues": [{"code": "INSUFFICIENT_BASELINE", "severity": "error"}],
                            "sources": [{
                                "id": "legacy",
                                "qualityStatus": "invalid",
                                "qualityIssues": [{"code": "INSUFFICIENT_BASELINE", "severity": "error"}],
                            }],
                        },
                    },
                },
            }

        payload = {"windows": {"2020": legacy_window(25), "2021": legacy_window(30), "2026": legacy_window(35)}}
        repaired = main._repair_snapshot_c11_bundle_payload(payload)

        self.assertIsNot(repaired, payload)
        self.assertEqual(repaired["warnings"][0]["code"], "C11_SNAPSHOT_REPAIRED")
        for window in repaired["windows"].values():
            chart = window["charts"]["C11"]
            self.assertEqual(chart["meta"]["qualityStatus"], "warning")
            self.assertEqual(chart["meta"]["visualForm"], "metricCards")
            self.assertEqual(chart["availableDimensions"], 2)
            self.assertEqual(chart["riskValues"][:2], [chart["dimensionDetails"][0]["current"], chart["dimensionDetails"][1]["current"]])
            self.assertEqual(chart["meta"]["sources"][0]["qualityStatus"], "warning")

    async def test_other_legacy_c11_quality_errors_remain_blocking(self):
        chart = {
            "riskValues": [],
            "dimensionDetails": [{"name": "异常波动", "current": 30, "previous": 20}],
            "meta": {
                "qualityStatus": "invalid",
                "qualityIssues": [{"code": "SOURCE_CONFLICT", "severity": "error"}],
            },
        }

        self.assertIs(main._repair_snapshot_c11_chart(chart), chart)

    async def test_all_history_cache_compaction_preserves_overview_trace_scope(self):
        key = main._dashboard_cache_key(
            commodity="corn", year="all", period="month", chart_ids=["C01"],
        )
        payload = self.traced_payload()
        payload["query"] = {
            "commodity": "corn",
            "year": "all",
            "period": "month",
            "scope": "global",
        }

        main._put_dashboard_cache(key, payload)

        trace_key = main._dashboard_trace_key(
            commodity="corn",
            year="all",
            period="month",
            chart_id="C01",
            scope="global",
        )
        trace_entry = main._get_dashboard_trace(trace_key)
        self.assertIsNotNone(trace_entry)
        self.assertEqual(trace_entry["payload"]["query"]["year"], "all")
        self.assertEqual(trace_entry["payload"]["query"]["scope"], "global")

    async def test_subset_request_reuses_cached_superset_snapshot(self):
        calls = []

        def build_superset(**kwargs):
            calls.append(kwargs)
            chart_ids = kwargs.get("chart_ids") or []
            return self.traced_payload(chart_ids)

        with patch.object(main, "build_dashboard_payload", side_effect=build_superset):
            superset = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01,C02", trace="summary",
            )
            subset = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01", trace="summary",
            )

        self.assertEqual(len(calls), 1)
        self.assertEqual(set(superset["charts"]), {"C01", "C02"})
        self.assertEqual(set(subset["charts"]), {"C01"})
        self.assertEqual(subset["query"]["chartIds"], ["C01"])
        self.assertEqual(subset["cache"]["status"], "shared")

    async def test_selected_readiness_reuses_chart_metadata_without_rebuilding_coverage(self):
        payload = self.traced_payload(("C01",))
        payload["charts"]["C01"]["meta"].update({
            "coverage": "complete",
            "qualityStatus": "valid",
            "latestAvailableDate": "2025.02",
        })
        with patch.object(main, "build_dashboard_payload", return_value=payload):
            await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01", trace="summary",
            )
            with patch.object(main, "build_dashboard_coverage", side_effect=AssertionError("full coverage rebuild")):
                readiness = await main.dashboard_readiness(
                    commodity="corn", year=2025, period="month", ids="C01",
                )

        self.assertEqual(readiness["summary"]["totalCharts"], 1)
        self.assertEqual(readiness["items"][0]["chartId"], "C01")

    async def test_selected_readiness_can_slice_a_cached_superset(self):
        payload = self.traced_payload(("C01", "C02"))
        for chart in payload["charts"].values():
            chart["meta"].update({"coverage": "complete", "qualityStatus": "valid"})
        with patch.object(main, "build_dashboard_payload", return_value=payload):
            await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01,C02", trace="summary",
            )
            with patch.object(main, "build_dashboard_coverage", side_effect=AssertionError("full coverage rebuild")):
                readiness = await main.dashboard_readiness(
                    commodity="corn", year=2025, period="month", ids="C01",
                )

        self.assertEqual(readiness["summary"]["totalCharts"], 1)
        self.assertEqual(readiness["items"][0]["chartId"], "C01")

    async def test_refresh_parameter_rebuilds_from_database_without_external_fetch(self):
        calls = []

        def fake_build(**kwargs):
            calls.append(kwargs)
            return {"status": "unavailable", "charts": {"C01": {"meta": {"coverage": "unavailable"}}}, "warnings": []}

        with patch.object(main, "build_dashboard_payload", side_effect=fake_build):
            payload = await main.dashboard_charts(commodity="corn", year=2025, period="month", ids="C01", refresh=True)

        self.assertEqual(payload["cache"]["status"], "refreshed")
        self.assertTrue(calls)
        self.assertTrue(all(call.get("allow_external") is False for call in calls))

    async def test_dashboard_response_is_gzipped_for_large_payloads(self):
        main._DASHBOARD_RESPONSE_CACHE.clear()
        payload = {
            "status": "mysql",
            "charts": {"C01": {"dates": [str(index) for index in range(800)], "values": list(range(800))}},
            "warnings": [],
        }
        with patch.object(main, "build_dashboard_payload", return_value=payload):
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/dashboard/charts?commodity=corn&year=2024&period=month&ids=C01",
                    headers={"Accept-Encoding": "gzip"},
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("content-encoding"), "gzip")
        self.assertEqual(response.json()["charts"]["C01"]["values"][0], 0)

    async def test_summary_trace_is_compact_and_full_contract_is_preserved(self):
        with patch.object(main, "build_dashboard_payload", return_value=self.traced_payload()):
            summary = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01", trace="summary",
            )
            full = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01", trace="full",
            )

        summary_chart = summary["charts"]["C01"]
        summary_meta = summary_chart["meta"]
        self.assertNotIn("evidenceIds", summary_meta)
        self.assertNotIn("sourceRecordIds", summary_meta)
        self.assertEqual(summary_meta["trace"]["evidenceCount"], 8)
        self.assertEqual(summary_meta["trace"]["sourceRecordCount"], 8)
        self.assertEqual(len(summary_meta["trace"]["evidencePreview"]), 5)
        self.assertTrue(summary_meta["trace"]["truncated"])
        self.assertTrue(summary_chart["revision"])
        self.assertEqual(len(full["charts"]["C01"]["meta"]["evidenceIds"]), 8)
        self.assertEqual(len(full["charts"]["C01"]["meta"]["sourceRecordIds"]), 8)

    async def test_full_trace_is_loaded_on_demand_from_detached_cache(self):
        with patch.object(main, "build_dashboard_payload", return_value=self.traced_payload()):
            await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids="C01", trace="summary",
            )
            trace = await main.dashboard_chart_trace(
                "C01", commodity="corn", year=2025, period="month",
            )

        self.assertEqual(trace["chartId"], "C01")
        self.assertEqual(len(trace["evidenceIds"]), 8)
        self.assertEqual(len(trace["sourceRecordIds"]), 8)
        self.assertEqual(trace["cache"]["status"], "fresh")

    def test_chart_record_scope_uses_all_dependencies_without_a_time_filter(self):
        self.assertEqual(main._dashboard_record_scope("C01", "corn"), (["corn"], ["price"]))
        commodities, metrics = main._dashboard_record_scope("C02", "corn")
        self.assertEqual(commodities, sorted(main.ALL_COMMODITIES))
        self.assertEqual(metrics, ["price"])

    async def test_chart_record_endpoint_uses_paginated_all_history_contract(self):
        payload = {
            "chartId": "C01", "records": [], "total": 0,
            "page": 1, "pageSize": 50, "totalPages": 1,
        }
        with patch.object(main, "_query_dashboard_records", return_value=payload) as query:
            result = await main.dashboard_chart_records("C01", commodity="corn")

        self.assertEqual(result["chartId"], payload["chartId"])
        self.assertEqual(result["records"], payload["records"])
        self.assertEqual(result["total"], payload["total"])
        self.assertEqual(result["page"], payload["page"])
        self.assertEqual(result["pageSize"], payload["pageSize"])
        self.assertEqual(result["totalPages"], payload["totalPages"])
        self.assertEqual(result["dataMode"], "live")
        self.assertEqual(result["warningLevel"], "normal")
        query.assert_called_once_with(chart_id="C01", commodity="corn", page=1, page_size=50)

    async def test_chart_revision_ignores_source_only_changes(self):
        first = {"dates": ["2025.01"], "values": [1], "meta": {"source": "a"}}
        second = {"dates": ["2025.01"], "values": [1], "meta": {"source": "b"}}
        changed = {"dates": ["2025.01"], "values": [2], "meta": {"source": "a"}}
        self.assertEqual(main._chart_render_revision(first), main._chart_render_revision(second))
        self.assertNotEqual(main._chart_render_revision(first), main._chart_render_revision(changed))

    async def test_identical_cold_requests_use_one_server_build(self):
        calls = []

        def slow_build(**kwargs):
            calls.append(kwargs)
            time.sleep(0.05)
            return self.traced_payload()

        with patch.object(main, "build_dashboard_payload", side_effect=slow_build):
            first, second, third = await asyncio.gather(*[
                main.dashboard_charts(
                    commodity="corn", year=2025, period="month", ids="C01", trace="summary",
                )
                for _ in range(3)
            ])

        self.assertEqual(len(calls), 1)
        self.assertEqual(first["charts"], second["charts"])
        self.assertEqual(second["charts"], third["charts"])

    async def test_different_cold_requests_are_limited_by_build_concurrency(self):
        active = 0
        peak = 0

        def bounded_build(**kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            time.sleep(0.04)
            active -= 1
            return self.traced_payload(tuple(kwargs.get("chart_ids") or ("C01",)))

        with patch.dict("os.environ", {"CHART_BUILD_CONCURRENCY": "2"}, clear=False), \
             patch.object(main, "build_dashboard_payload", side_effect=bounded_build):
            results = await asyncio.gather(*[
                main.dashboard_charts(
                    commodity="corn", year=2025, period="month", ids=chart_id, trace="summary",
                )
                for chart_id in ("C01", "C02", "C04", "C05", "C06")
            ])

        self.assertEqual(len(results), 5)
        self.assertLessEqual(peak, 2)

    async def test_dashboard_headers_report_timing_and_cache_status(self):
        def timed_build(**kwargs):
            kwargs["timings"]["db"] = 1.25
            return self.traced_payload()

        with patch.object(main, "build_dashboard_payload", side_effect=timed_build):
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get(
                    "/api/dashboard/charts?commodity=corn&year=2025&period=month&ids=C01&trace=summary"
                )

        self.assertEqual(response.status_code, 200)
        self.assertIn("total;dur=", response.headers.get("server-timing", ""))
        self.assertIn("db;dur=", response.headers.get("server-timing", ""))
        self.assertIn("build;dur=", response.headers.get("server-timing", ""))
        self.assertEqual(response.headers.get("x-dashboard-cache"), "miss")

    async def test_dashboard_snapshot_uses_etag_and_returns_not_modified(self):
        with patch.object(main, "build_dashboard_payload", return_value=self.traced_payload()):
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = await client.get(
                    "/api/dashboard/charts?commodity=corn&year=2025&period=month&ids=C01&trace=summary"
                )
                etag = first.headers.get("etag")
                self.assertTrue(etag)
                self.assertIn("max-age=30", first.headers.get("cache-control", ""))
                second = await client.get(
                    "/api/dashboard/charts?commodity=corn&year=2025&period=month&ids=C01&trace=summary",
                    headers={"If-None-Match": etag},
                )

        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.headers.get("etag"), etag)
        self.assertEqual(second.content, b"")

    async def test_summary_payloads_stay_within_response_budgets(self):
        def oversized_trace_payload(**kwargs):
            chart_ids = kwargs.get("chart_ids") or list(main.CHART_IDS)
            payload = self.traced_payload(chart_ids)
            for chart in payload["charts"].values():
                chart["dates"] = [f"2025.{index:02d}" for index in range(1, 25)]
                chart["values"] = list(range(24))
                chart["meta"]["evidenceIds"] = [f"evidence-{index:04d}" for index in range(1000)]
                chart["meta"]["sourceRecordIds"] = [f"record-{index:04d}" for index in range(1000)]
            return payload

        six = list(main.CHART_IDS)[:6]
        with patch.object(main, "build_dashboard_payload", side_effect=oversized_trace_payload):
            six_payload = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids=",".join(six), trace="summary",
            )
            all_payload = await main.dashboard_charts(
                commodity="corn", year=2025, period="month", ids=",".join(main.CHART_IDS), trace="summary",
            )

        compact_size = lambda payload: len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.assertLessEqual(compact_size(six_payload), 40 * 1024)
        self.assertLessEqual(compact_size(all_payload), 80 * 1024)


if __name__ == "__main__":
    unittest.main()
