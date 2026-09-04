import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.config import Settings
from server.event_store import EventStore
from server.news_analysis import NEWS_ANALYSIS_INPUT_LIMIT, NEWS_ANALYSIS_MAX_DOCUMENTS, NewsAnalysisResult, NewsAnalysisService, _prompt_items, news_analysis_cache_key, normalize_analysis


class FakeAgent:
    def __init__(self):
        self.prompts = []

    async def run(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(output=NewsAnalysisResult(
            overview="供应链关注度上升，价格与运输信号仍需观察。",
            themes=[{"title": "运输扰动", "summary": "多篇报道提到港口与航运变化。", "item_ids": ["a"]}],
            supply_chain_impacts=[{"subject": "原油", "direction": "不确定", "summary": "供给预期存在不确定性。", "item_ids": ["a", "missing"]}],
            watch_points=[{"text": "关注后续港口库存变化。", "item_ids": ["a"]}],
        ))


class DelayedAgent:
    def __init__(self, delay=0.04):
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self.prompts = []

    async def run(self, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
            return SimpleNamespace(output=NewsAnalysisResult(
                overview="当前窗口存在运输与价格变化，后续仍需观察。",
                themes=[{"title": "运输扰动", "summary": "港口和航运变化可能影响交付节奏。", "item_ids": ["n001"]}],
                supply_chain_impacts=[{"subject": "原油", "direction": "不确定", "summary": "供给预期仍存在不确定性。", "item_ids": ["n001"]}],
                watch_points=[{"text": "关注后续库存和运价变化。", "item_ids": ["n001"]}],
            ))
        finally:
            self.active -= 1


class NewsAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"id": "a", "title": "港口运输", "summary": "原油库存变化", "publishedAt": "2026-09-01T00:00:00Z"},
            {"id": "b", "title": "市场价格", "summary": "供应链观察", "publishedAt": "2026-09-01T01:00:00Z"},
        ]

    def test_cache_key_changes_with_content_and_is_stable(self):
        first = news_analysis_cache_key(self.items, days=2, limit=120, model="demo")
        self.assertEqual(first, news_analysis_cache_key(list(self.items), days=2, limit=120, model="demo"))
        changed = [*self.items]
        changed[0] = {**changed[0], "summary": "不同摘要"}
        self.assertNotEqual(first, news_analysis_cache_key(changed, days=2, limit=120, model="demo"))

    def test_cache_key_ignores_documents_outside_model_snapshot(self):
        items = [
            {"id": f"item-{index}", "title": f"标题 {index}", "summary": f"摘要 {index}"}
            for index in range(NEWS_ANALYSIS_MAX_DOCUMENTS + 2)
        ]
        first = news_analysis_cache_key(items, days=2, limit=120, model="demo")
        changed_tail = [*items]
        changed_tail[-1] = {**changed_tail[-1], "summary": "不参与分析的变化"}
        self.assertEqual(first, news_analysis_cache_key(changed_tail, days=2, limit=999, model="demo"))
        changed_head = [*items]
        changed_head[0] = {**changed_head[0], "summary": "参与分析的变化"}
        self.assertNotEqual(first, news_analysis_cache_key(changed_head, days=2, limit=120, model="demo"))

    def test_normalize_analysis_filters_unknown_evidence_ids(self):
        result = NewsAnalysisResult(
            overview="概览",
            themes=[{"title": "主题", "summary": "摘要", "item_ids": ["a", "a", "unknown"]}],
            supply_chain_impacts=[],
            watch_points=[],
        )
        normalized = normalize_analysis(result, self.items)
        self.assertEqual(normalized["themes"][0]["itemIds"], ["a"])

    def test_normalize_analysis_rejects_evidence_for_documents_not_sent(self):
        items = [
            {"id": f"item-{index}", "title": f"标题 {index}", "summary": f"摘要 {index}"}
            for index in range(20)
        ]
        result = NewsAnalysisResult(
            overview="概览",
            themes=[{"title": "越界主题", "summary": "不应引用未送入模型的资讯。", "item_ids": ["n017"]}],
            supply_chain_impacts=[{"subject": "越界物资", "direction": "不确定", "summary": "不应保留。", "item_ids": ["n020"]}],
            watch_points=[{"text": "越界关注点", "item_ids": ["n017"]}],
        )
        normalized = normalize_analysis(result, items)
        self.assertEqual(normalized["themes"], [])
        self.assertEqual(normalized["supplyChainImpacts"], [])
        self.assertEqual(normalized["watchPoints"], [])

    def test_normalize_analysis_caps_output_lengths_and_sections(self):
        long_text = "字" * 500
        result = NewsAnalysisResult(
            overview=long_text,
            themes=[{"title": f"主题 {index}", "summary": long_text, "item_ids": ["a"]} for index in range(5)],
            supply_chain_impacts=[{"subject": f"物资 {index}", "direction": "不确定", "summary": long_text, "item_ids": ["a"]} for index in range(5)],
            watch_points=[{"text": long_text, "item_ids": ["a"]} for _ in range(5)],
        )
        normalized = normalize_analysis(result, self.items)
        self.assertLessEqual(len(normalized["overview"]), 180)
        self.assertEqual(len(normalized["themes"]), 3)
        self.assertTrue(all(len(row["summary"]) <= 160 for row in normalized["themes"]))
        self.assertEqual(len(normalized["supplyChainImpacts"]), 3)
        self.assertTrue(all(len(row["summary"]) <= 160 for row in normalized["supplyChainImpacts"]))
        self.assertEqual(len(normalized["watchPoints"]), 3)
        self.assertTrue(all(len(row["text"]) <= 120 for row in normalized["watchPoints"]))

    def test_prompt_is_bounded_to_newest_documents(self):
        items = [
            {"id": f"item-{index}", "title": f"标题 {index}", "summary": "摘要"}
            for index in range(NEWS_ANALYSIS_MAX_DOCUMENTS + 7)
        ]
        prompt_rows = _prompt_items(items)
        self.assertEqual(len(prompt_rows), NEWS_ANALYSIS_MAX_DOCUMENTS)
        self.assertEqual(prompt_rows[0]["item_id"], "n001")
        self.assertEqual(prompt_rows[-1]["item_id"], f"n{NEWS_ANALYSIS_MAX_DOCUMENTS:03d}")
        self.assertLessEqual(len(json.dumps(prompt_rows, ensure_ascii=False, separators=(",", ":"))), NEWS_ANALYSIS_INPUT_LIMIT)

    def test_cache_key_is_stable_for_reordering_and_changes_with_analysis_config(self):
        first = news_analysis_cache_key(self.items, days=2, limit=120, model="demo")
        self.assertEqual(first, news_analysis_cache_key(list(reversed(self.items)), days=2, limit=120, model="demo"))
        self.assertNotEqual(first, news_analysis_cache_key(self.items, days=2, limit=120, model="other"))
        self.assertNotEqual(first, news_analysis_cache_key(self.items, days=2, limit=120, model="demo", max_output_tokens=900))

    def test_service_model_falls_back_to_agent_model_when_news_model_is_empty(self):
        settings = Settings(
            database_url="sqlite:///analysis-test.db",
            deepseek_api_key="test",
            agent_model="fallback-model",
            news_analysis_model="",
        )
        service = NewsAnalysisService(settings, object(), agent=FakeAgent())
        self.assertEqual(service.analysis_model, "fallback-model")

    def test_service_generates_and_reuses_persistent_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.sqlite3")
            agent = FakeAgent()
            settings = Settings(database_url="sqlite:///analysis-test.db", deepseek_api_key="test", agent_model="demo")
            service = NewsAnalysisService(settings, store, agent=agent)
            generated = asyncio.run(service.generate(self.items, days=2, limit=120))
            cached = service.cached_response(self.items, days=2, limit=120)
            self.assertEqual(generated["status"], "available")
            self.assertFalse(generated["cacheHit"])
            self.assertTrue(cached["cacheHit"])
            self.assertEqual(len(agent.prompts), 1)
            self.assertEqual(cached["analysis"]["themes"][0]["itemIds"], ["a"])

    def test_same_cache_key_concurrent_requests_call_model_once(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.sqlite3")
            agent = DelayedAgent()
            settings = Settings(database_url="sqlite:///analysis-test.db", deepseek_api_key="test", agent_model="demo")
            service = NewsAnalysisService(settings, store, agent=agent)

            async def run():
                return await asyncio.gather(*[
                    service.generate(self.items, days=2, limit=120, force=False)
                    for _ in range(5)
                ])

            results = asyncio.run(run())
            self.assertEqual(agent.calls, 1)
            self.assertTrue(all(result["status"] == "available" for result in results))

    def test_concurrent_force_requests_share_one_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.sqlite3")
            agent = DelayedAgent()
            settings = Settings(database_url="sqlite:///analysis-test.db", deepseek_api_key="test", agent_model="demo")
            service = NewsAnalysisService(settings, store, agent=agent)

            async def run():
                await service.generate(self.items, days=2, limit=120)
                return await asyncio.gather(*[
                    service.generate(self.items, days=2, limit=120, force=True)
                    for _ in range(4)
                ])

            results = asyncio.run(run())
            self.assertEqual(agent.calls, 2)
            self.assertTrue(all(result["cacheHit"] is False for result in results))

    def test_different_cache_keys_are_limited_to_two_model_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.sqlite3")
            agent = DelayedAgent(delay=0.06)
            settings = Settings(database_url="sqlite:///analysis-test.db", deepseek_api_key="test", agent_model="demo")
            service = NewsAnalysisService(settings, store, agent=agent)
            windows = [
                self.items,
                [{**row, "id": f"{row['id']}-b"} for row in self.items],
                [{**row, "id": f"{row['id']}-c"} for row in self.items],
            ]

            async def run():
                return await asyncio.gather(*[
                    service.generate(window, days=2, limit=120, force=True)
                    for window in windows
                ])

            results = asyncio.run(run())
            self.assertEqual(len(results), 3)
            self.assertEqual(agent.calls, 3)
            self.assertLessEqual(agent.max_active, 2)

    def test_cancelled_waiter_does_not_cancel_background_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.sqlite3")
            agent = DelayedAgent(delay=0.08)
            settings = Settings(database_url="sqlite:///analysis-test.db", deepseek_api_key="test", agent_model="demo")
            service = NewsAnalysisService(settings, store, agent=agent)

            async def run():
                waiter = asyncio.create_task(service.generate(self.items, days=2, limit=120, force=True))
                await asyncio.sleep(0.02)
                waiter.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiter
                await asyncio.sleep(0.12)
                return service.cached_response(self.items, days=2, limit=120)

            cached = asyncio.run(run())
            self.assertEqual(agent.calls, 1)
            self.assertIsNotNone(cached)

    def test_api_status_returns_stable_missing_and_unavailable_shapes(self):
        from server import main

        class StatusService:
            settings = SimpleNamespace(agent_model="demo")

            def cached_response(self, *_args, **_kwargs):
                return None

        async def run():
            with patch.object(main, "_read_news_analysis_window", return_value=self.items), patch.object(main, "get_news_analysis_service", return_value=StatusService()):
                missing = await main.news_analysis_status(days=2, limit=120)
            with patch.object(main, "_read_news_analysis_window", return_value=self.items), patch.object(main, "get_news_analysis_service", side_effect=RuntimeError("missing key")):
                unavailable = await main.news_analysis_status(days=2, limit=120)
            return missing, unavailable

        missing, unavailable = asyncio.run(run())
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(missing["documentCount"], 2)
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertIsNone(unavailable["analysis"])

    def test_api_generation_uses_current_window_and_returns_errors_as_http(self):
        from fastapi import HTTPException
        from server import main

        class GenerationService:
            async def generate(self, items, *, days, limit, force):
                self.args = (items, days, limit, force)
                return {"status": "available", "documentCount": len(items), "analysis": {"overview": "ok"}}

        service = GenerationService()

        async def run():
            with patch.object(main, "_read_news_analysis_window", return_value=self.items), patch.object(main, "get_news_analysis_service", return_value=service):
                return await main.generate_news_analysis(days=3, limit=10, force=True)

        payload = asyncio.run(run())
        self.assertEqual(payload["status"], "available")
        self.assertEqual(service.args[1:], (3, 10, True))

        class FailingService:
            async def generate(self, *_args, **_kwargs):
                raise TimeoutError()

        async def run_failed():
            with patch.object(main, "_read_news_analysis_window", return_value=self.items), patch.object(main, "get_news_analysis_service", return_value=FailingService()):
                return await main.generate_news_analysis(days=2, limit=120, force=False)

        with self.assertRaises(HTTPException) as failed:
            asyncio.run(run_failed())
        self.assertEqual(failed.exception.status_code, 504)

    def test_stream_endpoint_emits_tokens_and_final_payload(self):
        from server import main

        payload = {
            "status": "available",
            "documentCount": len(self.items),
            "cacheHit": False,
            "analysis": {"overview": "流式概览"},
        }

        class StreamService:
            async def generate(self, items, *, days, limit, force, on_text=None):
                self.args = (items, days, limit, force)
                await on_text("第一段")
                await on_text("第二段")
                return payload

        service = StreamService()

        async def collect():
            settings = SimpleNamespace(report_stream_heartbeat_seconds=0.01)
            with patch.object(main, "_read_news_analysis_window", return_value=self.items), patch.object(main, "get_news_analysis_service", return_value=service), patch.object(main, "get_report_settings", return_value=settings):
                response = await main.generate_news_analysis_stream(days=2, limit=10, force=True)
            return response, [chunk async for chunk in response.body_iterator]

        response, chunks = asyncio.run(collect())
        stream = "".join(chunks)
        self.assertEqual(response.media_type, "text/event-stream")
        self.assertIn('event: status', stream)
        self.assertIn('"text":"第一段"', stream)
        self.assertIn('"text":"第二段"', stream)
        self.assertIn('event: complete', stream)
        self.assertIn('"overview":"流式概览"', stream)
        self.assertIn('"phase":"cache_lookup"', stream)
        self.assertIn('"phase":"queued"', stream)
        self.assertIn('"analysisId":"na-', stream)
        self.assertIn('"elapsedMs":', stream)
        self.assertIn('"documentCount":2', stream)
        self.assertEqual(service.args[1:], (2, 10, True))

    def test_sse_disconnect_leaves_background_generation_running(self):
        from server import main

        class DisconnectService:
            stream_heartbeat_seconds = 0.01
            analysis_model = "demo"
            max_documents = 16

            def __init__(self):
                self.completed = asyncio.Event()

            async def generate(self, items, *, days, limit, force, on_text=None):
                await asyncio.sleep(0.04)
                self.completed.set()
                return {"status": "available", "cacheHit": False, "analysis": {"overview": "后台完成"}}

        async def run():
            service = DisconnectService()
            stream = main._stream_news_analysis(service, self.items, days=2, limit=10, force=True)
            await anext(stream)
            await anext(stream)
            await stream.aclose()
            await asyncio.wait_for(service.completed.wait(), timeout=1)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
