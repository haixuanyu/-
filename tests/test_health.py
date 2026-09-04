import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from server import main


class HealthEndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._runtime_snapshot_env = patch.dict(
            os.environ,
            {"RUNTIME_SNAPSHOT_ENABLED": "false"},
            clear=False,
        )
        self._runtime_snapshot_env.start()
        self.addCleanup(self._runtime_snapshot_env.stop)

    def settings(self, *, key="demo-key"):
        return SimpleNamespace(
            deepseek_api_key=key,
            agent_protocol="openai",
            agent_model="demo-model",
            report_scheduler_enabled=False,
        )

    async def test_health_uses_real_database_probe(self):
        with patch.dict(os.environ, {"REPORT_SCHEDULER_ENABLED": "false"}, clear=False), \
             patch.object(main, "_probe_database", return_value={"status": "error", "configured": True, "schemaReady": False}), \
             patch.object(main, "get_report_settings", return_value=self.settings()):
            payload = await main.health()
        self.assertEqual(payload["status"], "unavailable")
        self.assertFalse(payload["database"])
        self.assertFalse(payload["agent_available"])
        self.assertIn("database_unavailable_or_schema_missing", payload["degradedReasons"])

    async def test_ready_returns_503_when_database_is_unavailable(self):
        with patch.dict(os.environ, {"REPORT_SCHEDULER_ENABLED": "false"}, clear=False), \
             patch.object(main, "_probe_database", return_value={"status": "error", "configured": True, "schemaReady": False}), \
             patch.object(main, "get_report_settings", return_value=self.settings()):
            response = await main.health_ready()
        self.assertEqual(response.status_code, 503)

    async def test_ready_keeps_optional_news_degradation_visible(self):
        with patch.dict(os.environ, {"REPORT_SCHEDULER_ENABLED": "false", "TAVILY_API_KEY": ""}, clear=False), \
             patch.object(main, "_probe_database", return_value={"status": "ok", "configured": True, "schemaReady": True}), \
             patch.object(main, "get_report_settings", return_value=self.settings()):
            payload = await main.health_ready()
        self.assertEqual(payload["status"], "degraded")
        self.assertTrue(payload["database"])
        self.assertIn("external_news_search_unconfigured", payload["degradedReasons"])

    async def test_news_endpoint_preserves_provider_degradation_metadata(self):
        response_payload = {
            "provider": "unavailable",
            "degraded": True,
            "providerState": {
                "selected": "unavailable",
                "lastExternalErrorType": "ConnectError",
                "lastExternalErrorProvider": "tavily",
                "lastExternalSuccessAt": None,
            },
            "warnings": ["外部检索不可用：ConnectError"],
            "items": [],
            "totalCount": 0,
            "locatedCount": 0,
            "unlocatedCount": 0,
        }
        with patch.object(main, "search_news", return_value=response_payload):
            payload = await main.news_search(commodity="corn", days=30, limit=5)
        self.assertEqual(payload["provider"], "unavailable")
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["providerState"]["lastExternalErrorType"], "ConnectError")
        self.assertEqual(payload["wordCloud"], {"status": "empty", "documentCount": 0, "terms": []})

    async def test_news_endpoint_attaches_word_cloud_to_normal_results(self):
        response_payload = {
            "provider": "bing_news",
            "status": "available",
            "items": [{"id": "story-1", "title": "Global market supply", "summary": "Port logistics"}],
        }
        with patch.object(main, "search_news", return_value=response_payload):
            payload = await main.news_search(commodity="all", days=2, limit=5)
        self.assertEqual(payload["wordCloud"]["status"], "available")
        self.assertEqual(payload["wordCloud"]["documentCount"], 1)
        self.assertIn("market", [term["text"] for term in payload["wordCloud"]["terms"]])


class DashboardReadinessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._runtime_snapshot_env = patch.dict(
            os.environ,
            {"RUNTIME_SNAPSHOT_ENABLED": "false"},
            clear=False,
        )
        self._runtime_snapshot_env.start()
        self.addCleanup(self._runtime_snapshot_env.stop)

    async def test_readiness_returns_compact_coverage_summary(self):
        coverage = {
            "items": [
                {
                    "chartId": "C01",
                    "coverage": "partial",
                    "requestedFrequency": "monthly",
                    "effectiveFrequency": "monthly",
                    "latestAvailableDate": "2026-07-01",
                    "qualityStatus": "warning",
                    "missingMetrics": [],
                    "fallbackReason": None,
                    "staleness": {"status": "stale", "ageDays": 58},
                },
            ],
        }
        with patch.object(main, "build_dashboard_coverage", return_value=coverage):
            payload = await main.dashboard_readiness(commodity="corn", year=2026, period="month")
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["summary"]["partialCharts"], 1)
        self.assertEqual(payload["items"][0]["staleness"]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
