import hashlib
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException

from server import main
from server.event_store import EventStore
from server.news_translation import (
    BAIDU_TRANSLATE_ENDPOINT,
    NewsTranslationService,
    TranslationInputTooLong,
    TranslationNotConfigured,
    TranslationRateLimited,
    TranslationUpstreamError,
    is_likely_chinese,
)


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class NewsTranslationServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = EventStore(Path(self.temp_dir.name) / "events.sqlite3")
        self.env = patch.dict(
            os.environ,
            {
                "BAIDU_TRANSLATE_APP_ID": "test-app-id",
                "BAIDU_TRANSLATE_SECRET": "test-secret",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def test_signature_and_multiline_result_are_parsed(self):
        calls = []

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse({
                "from": "en",
                "to": "zh",
                "trans_result": [
                    {"src": "Global market", "dst": "全球市场"},
                    {"src": "Summary", "dst": "摘要"},
                ],
            })

        service = NewsTranslationService(store=self.store, request_fn=request, min_interval_seconds=0)
        result = service.translate(title="Global market", summary="Summary")
        data = calls[0][1]["data"]
        expected_sign = hashlib.md5(
            f"test-app-id{data['q']}{data['salt']}test-secret".encode("utf-8")
        ).hexdigest()
        self.assertEqual(calls[0][0], BAIDU_TRANSLATE_ENDPOINT)
        self.assertEqual(data["from"], "auto")
        self.assertEqual(data["to"], "zh")
        self.assertEqual(data["sign"], expected_sign)
        self.assertEqual(result["translatedTitle"], "全球市场")
        self.assertEqual(result["translatedSummary"], "摘要")
        self.assertFalse(result["cacheHit"])

    def test_persistent_cache_is_used_by_a_new_service_instance(self):
        calls = []

        def request(_url, **_kwargs):
            calls.append(True)
            return FakeResponse({
                "from": "en",
                "trans_result": [
                    {"src": "Oil", "dst": "石油"},
                    {"src": "Update", "dst": "更新"},
                ],
            })

        first = NewsTranslationService(store=self.store, request_fn=request, min_interval_seconds=0)
        first.translate(title="Oil", summary="Update")
        second = NewsTranslationService(store=self.store, request_fn=request, min_interval_seconds=0)
        result = second.translate(title="Oil", summary="Update")
        self.assertTrue(result["cacheHit"])
        self.assertEqual(len(calls), 1)

    def test_summary_only_requests_keep_the_translation_in_the_summary(self):
        calls = []

        def request(_url, **kwargs):
            calls.append(kwargs)
            return FakeResponse({
                "from": "en",
                "trans_result": [{"src": "Summary", "dst": "摘要"}],
            })

        service = NewsTranslationService(
            store=self.store,
            request_fn=request,
            min_interval_seconds=0,
        )
        result = service.translate(title="", summary="Summary")
        self.assertEqual(calls[0]["data"]["q"], "Summary")
        self.assertEqual(result["translatedTitle"], "")
        self.assertEqual(result["translatedSummary"], "摘要")

    def test_concurrent_same_content_requests_are_deduplicated(self):
        calls = []

        def request(_url, **_kwargs):
            calls.append(True)
            time.sleep(0.03)
            return FakeResponse({
                "from": "en",
                "trans_result": [
                    {"src": "Headline", "dst": "标题"},
                    {"src": "Summary", "dst": "摘要"},
                ],
            })

        service = NewsTranslationService(store=self.store, request_fn=request, min_interval_seconds=0)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda _index: service.translate(title="Headline", summary="Summary"),
                range(2),
            ))
        self.assertEqual(len(calls), 1)
        self.assertCountEqual([result["cacheHit"] for result in results], [False, True])

    def test_chinese_content_does_not_need_credentials_or_provider_call(self):
        with patch.dict(os.environ, {"BAIDU_TRANSLATE_APP_ID": "", "BAIDU_TRANSLATE_SECRET": ""}, clear=False):
            service = NewsTranslationService(store=self.store, request_fn=lambda *_a, **_k: self.fail("provider called"), min_interval_seconds=0)
            result = service.translate(title="国际市场最新消息", summary="供应链运行平稳。")
        self.assertTrue(result["alreadyTargetLanguage"])
        self.assertEqual(result["provider"], "local")

    def test_short_chinese_titles_are_not_sent_to_provider(self):
        with patch.dict(os.environ, {"BAIDU_TRANSLATE_APP_ID": "", "BAIDU_TRANSLATE_SECRET": ""}, clear=False):
            service = NewsTranslationService(store=self.store, request_fn=lambda *_a, **_k: self.fail("provider called"), min_interval_seconds=0)
            result = service.translate(title="中国", summary="市场")
        self.assertTrue(result["alreadyTargetLanguage"])

    def test_missing_credentials_and_input_length_are_safe_errors(self):
        with patch.dict(os.environ, {"BAIDU_TRANSLATE_APP_ID": "", "BAIDU_TRANSLATE_SECRET": ""}, clear=False):
            service = NewsTranslationService(store=self.store, request_fn=lambda *_a, **_k: None, min_interval_seconds=0)
            with self.assertRaises(TranslationNotConfigured):
                service.translate(title="Foreign headline", summary="A short summary")
        service = NewsTranslationService(store=self.store, request_fn=lambda *_a, **_k: None, min_interval_seconds=0)
        with self.assertRaises(TranslationInputTooLong):
            service.translate(title="x" * 1001, summary="")

    def test_rate_limit_and_quota_error_codes_are_mapped(self):
        for error_code in ("54003", "54004", "54005", "59004"):
            service = NewsTranslationService(
                store=self.store,
                request_fn=lambda *_a, code=error_code, **_k: FakeResponse({"error_code": code}),
                min_interval_seconds=0,
            )
            with self.subTest(error_code=error_code), self.assertRaises(TranslationRateLimited):
                service.translate(title="Foreign headline", summary="A short summary")

    def test_timeout_and_transport_exceptions_are_safe_upstream_errors(self):
        def timeout(_url, **_kwargs):
            raise httpx.TimeoutException("timed out")

        service = NewsTranslationService(store=self.store, request_fn=timeout, min_interval_seconds=0)
        with self.assertRaises(TranslationUpstreamError):
            service.translate(title="Foreign headline", summary="A short summary")

    def test_cache_is_bounded(self):
        from server import event_store

        with patch.object(event_store, "NEWS_TRANSLATION_CACHE_LIMIT", 2):
            for index in range(3):
                self.store.save_news_translation(
                    cache_key=f"key-{index}", source_title=str(index), source_summary="",
                    translated_title=str(index), translated_summary="", source_language="en",
                    target_language="zh", provider="baidu-general-v1",
                )
        with self.store.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM news_translations").fetchone()[0]
        self.assertEqual(count, 2)


class NewsTranslationApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_does_not_expose_secret(self):
        class FakeService:
            def status(self):
                return {"configured": True, "provider": "baidu-general-v1", "targetLanguage": "zh"}

        with patch.object(main, "get_news_translation_service", return_value=FakeService()):
            result = await main.news_translation_status()
        self.assertTrue(result["configured"])
        self.assertNotIn("secret", result)

    async def test_translation_errors_map_to_http_statuses(self):
        class FakeService:
            def translate(self, **_kwargs):
                raise TranslationNotConfigured("not configured")

        with patch.object(main, "get_news_translation_service", return_value=FakeService()):
            with self.assertRaises(HTTPException) as context:
                await main.news_translate({"title": "Foreign", "summary": "Summary"})
        self.assertEqual(context.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
