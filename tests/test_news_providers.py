import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from unittest.mock import patch

from server.news_provider_store import CredentialStoreUnavailable, NewsProviderStore
from server.news_service import (
    CHINA_DIRECT_RSS_FEEDS,
    CURATED_RSS_AUDIT_DATE,
    GLOBAL_DIRECT_RSS_FEEDS,
    NEWS_PROVIDER_CATALOG,
    PageMeta,
    NewsSearchService,
    RawNewsResult,
    RssFeedBatchError,
    normalize_feed_url,
)


FIXED_NOW = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)


class FakeKeyring:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def delete_password(self, service, username):
        self.values.pop((service, username), None)


class FailingKeyring:
    def get_password(self, _service, _username):
        raise RuntimeError("credential manager unavailable")

    def set_password(self, _service, _username, _password):
        raise RuntimeError("credential manager unavailable")

    def delete_password(self, _service, _username):
        raise RuntimeError("credential manager unavailable")


class FakeDDGS:
    def __init__(self, payload):
        self.payload = payload

    def text(self, *_args, **_kwargs):
        return self.payload


class FakeGDELT:
    def __init__(self, articles):
        self.articles = articles
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return {"articles": self.articles}


class FakeTavily:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return self.payload


class FakeGNews:
    def __init__(self, articles):
        self.articles = articles
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        return {"articles": self.articles}


class NewsProviderTests(unittest.TestCase):
    def test_bing_news_remains_available_but_is_not_default(self):
        bing = next(provider for provider in NEWS_PROVIDER_CATALOG if provider["id"] == "bing_news")
        self.assertFalse(bing["defaultEnabled"])
        self.assertIn("news", bing["capabilities"])

    def make_store(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        keyring = FakeKeyring()
        return NewsProviderStore(Path(directory.name) / "state.sqlite3", keyring_module=keyring), keyring

    @staticmethod
    def ddgs_item(title, url, body="Shanghai supply update."):
        return {
            "title": title,
            "href": url,
            "body": body,
            "date": "2026-08-18T08:00:00+00:00",
        }

    @staticmethod
    def article(title, url, description="Shanghai policy update."):
        return {
            "title": title,
            "url": url,
            "content": description,
            "published_date": "2026-08-18T08:00:00+00:00",
        }

    def test_explicit_provider_order_uses_free_sources_before_paid_sources(self):
        store, _keyring = self.make_store()
        gdelt = FakeGDELT([{
            "title": "GDELT Beijing supply update",
            "url": "https://spglobal.com/gdelt-update",
            "seendescription": "Beijing supply update.",
            "seendate": "20260818T080000Z",
            "domain": "spglobal.com",
        }])
        tavily = FakeTavily({"results": [self.article("Tavily Shanghai policy", "https://reuters.com/tavily-policy")]})
        gnews = FakeGNews([{
            "title": "GNews global outlook",
            "url": "https://reuters.com/gnews-outlook",
            "description": "Global market outlook.",
            "publishedAt": "2026-08-18T08:00:00+00:00",
            "source": {"name": "Reuters"},
        }])
        service = NewsSearchService(
            ddgs_client=FakeDDGS([self.ddgs_item("DDGS Shanghai inventory", "https://reuters.com/ddgs-inventory")]),
            gdelt_client=gdelt,
            tavily_client=tavily,
            gnews_client=gnews,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(
            commodity="corn",
            days=30,
            limit=30,
            source_domains=["reuters.com", "spglobal.com"],
            provider_ids=["ddgs", "gdelt", "tavily", "gnews"],
            paid_trigger=15,
        )
        self.assertEqual([run["providerId"] for run in result["providerState"]["runs"]], ["ddgs", "gdelt", "tavily", "gnews"])
        self.assertTrue(result["providerState"]["paidTriggered"])
        self.assertEqual(result["totalCount"], 4)
        covered_providers = {
            provider_id
            for item in result["items"]
            for provider_id in item.get("providerIds", [item["providerId"]])
        }
        self.assertEqual(covered_providers, {"ddgs", "gdelt", "tavily", "gnews"})
        self.assertEqual(len(tavily.calls), 6)
        self.assertEqual(len(gnews.calls), 6)

    def test_bing_news_rss_returns_direct_allowlisted_articles(self):
        xml = b'''<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0" xmlns:News="https://www.bing.com/news/search">
          <channel><item>
            <title>Corn supply outlook improves</title>
            <link>http://www.bing.com/news/apiclick.aspx?url=https%3A%2F%2Fwww.reuters.com%2Fmarkets%2Fcorn-outlook</link>
            <description>Reuters reports a new corn supply outlook.</description>
            <pubDate>Tue, 18 Aug 2026 08:00:00 GMT</pubDate>
            <News:Source>Reuters</News:Source>
          </item></channel>
        </rss>'''
        response = SimpleNamespace(
            content=xml,
            raise_for_status=lambda: None,
        )
        service = NewsSearchService(
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        with patch("server.news_service.httpx.get", return_value=response):
            result = service.search(
                commodity="corn",
                days=30,
                limit=5,
                source_domains=["reuters.com"],
                provider_ids=["bing_news"],
            )
        self.assertEqual(result["provider"], "bing_news")
        self.assertEqual(result["totalCount"], 1)
        self.assertEqual(result["items"][0]["providerId"], "bing_news")
        self.assertEqual(result["items"][0]["url"], "https://reuters.com/markets/corn-outlook")

    def test_free_results_above_threshold_do_not_call_paid_provider(self):
        store, _keyring = self.make_store()
        free_items = [self.ddgs_item(f"DDGS item {index}", f"https://reuters.com/ddgs-{index}") for index in range(2)]
        tavily = FakeTavily({"results": [self.article("Paid item", "https://reuters.com/paid")]})
        service = NewsSearchService(
            ddgs_client=FakeDDGS(free_items),
            gdelt_client=None,
            tavily_client=tavily,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(
            source_domains=["reuters.com"],
            provider_ids=["ddgs", "tavily"],
            paid_trigger=2,
            limit=10,
        )
        self.assertFalse(result["providerState"]["paidTriggered"])
        self.assertFalse(tavily.calls)
        self.assertEqual(result["totalCount"], 2)

    def test_quota_is_atomic_and_persists_across_store_instances(self):
        store, keyring = self.make_store()
        store.set_daily_limit("tavily", 1)
        first = store.reserve_call("tavily")
        second = store.reserve_call("tavily")
        self.assertEqual(first.used, 1)
        self.assertIsNone(second)
        reopened = NewsProviderStore(store.path, keyring_module=keyring)
        usage = reopened.usage("tavily")
        self.assertEqual(usage.used, 1)
        self.assertEqual(usage.remaining, 0)

    def test_quota_resets_on_the_next_utc_calendar_day(self):
        current = [FIXED_NOW]
        store, _keyring = self.make_store()
        store.set_daily_limit("tavily", 1)
        self.assertIsNotNone(store.reserve_call("tavily"))
        current[0] = FIXED_NOW + timedelta(days=1)
        next_day = NewsProviderStore(store.path, keyring_module=_keyring, now_fn=lambda: current[0])
        self.assertEqual(next_day.usage("tavily").used, 0)
        self.assertIsNotNone(next_day.reserve_call("tavily"))

    def test_paid_provider_is_skipped_before_request_when_quota_is_exhausted(self):
        store, _keyring = self.make_store()
        store.set_daily_limit("tavily", 1)
        tavily = FakeTavily({"results": [self.article("Paid item", "https://reuters.com/paid") ]})
        service = NewsSearchService(
            ddgs_client=FakeDDGS([]),
            tavily_client=tavily,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(
            source_domains=["reuters.com"],
            provider_ids=["ddgs", "tavily"],
            limit=5,
        )
        tavily_run = next(run for run in result["providerState"]["runs"] if run["providerId"] == "tavily")
        self.assertEqual(tavily_run["status"], "quota")
        self.assertFalse(tavily.calls)

    def test_aggregate_is_capped_at_thirty_results(self):
        store, _keyring = self.make_store()
        items = [self.ddgs_item(f"DDGS item {index}", f"https://reuters.com/ddgs-{index}") for index in range(40)]
        service = NewsSearchService(
            ddgs_client=FakeDDGS(items),
            gdelt_client=None,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(source_domains=["reuters.com"], provider_ids=["ddgs"], limit=30)
        self.assertEqual(result["totalCount"], 30)

    def test_results_are_deduplicated_across_free_providers(self):
        store, _keyring = self.make_store()
        ddgs_item = self.ddgs_item("Shared Reuters supply update", "https://reuters.com/shared?utm_source=ddgs")
        gdelt = FakeGDELT([{
            "title": "Shared Reuters supply update",
            "url": "https://www.reuters.com/shared",
            "seendescription": "Shanghai supply update.",
            "seendate": "20260818T080000Z",
            "domain": "reuters.com",
        }])
        service = NewsSearchService(
            ddgs_client=FakeDDGS([ddgs_item]),
            gdelt_client=gdelt,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(source_domains=["reuters.com"], provider_ids=["ddgs", "gdelt"], limit=30)
        self.assertEqual(result["totalCount"], 1)

    def test_credential_manager_failure_never_falls_back_to_plaintext_storage(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        with patch.dict("os.environ", {"GNEWS_API_KEY": "environment-key"}, clear=False):
            store = NewsProviderStore(Path(directory.name) / "state.sqlite3", keyring_module=FailingKeyring())
            status = store.credential_status("gnews")
            self.assertTrue(status["configured"])
            self.assertEqual(status["source"], "environment")
            self.assertFalse(status["secureStorageAvailable"])
            with self.assertRaises(CredentialStoreUnavailable):
                store.set_credential("gnews", "secret-key")

    def test_secure_credential_status_never_returns_key_value(self):
        store, keyring = self.make_store()
        store.set_credential("gnews", "secret-gnews-key")
        status = store.credential_status("gnews")
        self.assertTrue(status["configured"])
        self.assertEqual(status["source"], "secure_store")
        self.assertNotIn("secret-gnews-key", status.values())

    def test_rss_url_normalization_rejects_internal_targets(self):
        self.assertEqual(normalize_feed_url("https://example.org/feed.xml#latest"), "https://example.org/feed.xml")
        self.assertEqual(normalize_feed_url("http://localhost/feed.xml"), "")
        self.assertEqual(normalize_feed_url("https://example.org:8443/feed.xml"), "")
        self.assertEqual(normalize_feed_url("http://127.0.0.1/feed.xml"), "")

    def test_rss_results_are_normalized_and_can_be_unlocated(self):
        store, _keyring = self.make_store()

        def rss_fetcher(feed, _keywords, _deadline):
            return [RawNewsResult(
                title="Global RSS commodity outlook",
                url=feed["url"].replace("feed.xml", "outlook"),
                snippet="No named location.",
                source=feed["name"],
                published_at=FIXED_NOW,
                score=None,
                provider="rss",
                query="RSS / Atom",
            )]

        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=rss_fetcher,
            provider_store=store,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(
            source_domains=None,
            provider_ids=["rss"],
            rss_feeds=[{"name": "Example Feed", "url": "https://example.org/feed.xml"}],
            limit=5,
        )
        self.assertEqual(result["totalCount"], 1)
        self.assertEqual(result["unlocatedCount"], 1)
        self.assertEqual(result["items"][0]["providerId"], "rss")
        self.assertFalse(result["items"][0]["isLocated"])

    def test_one_malformed_rss_feed_does_not_hide_other_curated_sources(self):
        def rss_fetcher(feed, _keywords, _deadline):
            if feed["name"] == "Broken Feed":
                raise ValueError("malformed XML")
            return [RawNewsResult(
                title="Healthy direct headline",
                url="https://example.org/healthy",
                snippet="A recent direct RSS headline.",
                source=feed["source"],
                published_at=FIXED_NOW,
                score=None,
                provider="rss",
                query=feed["query"],
            )]

        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=rss_fetcher,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        service._search_china_rss = lambda limit, deadline: service._search_rss(
            [
                {"name": "Broken Feed", "source": "Broken", "url": "https://example.org/broken", "query": "Broken"},
                {"name": "Healthy Feed", "source": "Healthy", "url": "https://example.org/healthy", "query": "Healthy"},
            ],
            commodity="all",
            keywords=[],
            limit=5,
            deadline=deadline,
            provider_id="china_rss",
            max_per_feed=2,
        )
        results = service._search_china_rss(5, None)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].source, "Healthy")

    def test_all_failed_rss_feeds_are_reported_as_error_not_empty(self):
        def rss_fetcher(_feed, _keywords, _deadline):
            raise TimeoutError("feed timed out")

        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=rss_fetcher,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        with self.assertRaisesRegex(RssFeedBatchError, "全部直连 RSS"):
            service._search_rss(
                [{"name": "A"}, {"name": "B"}], commodity="all", keywords=[], limit=5,
                deadline=None, provider_id="china_rss", max_per_feed=2,
            )
        result = service.search(provider_ids=["china_rss"], days=30, limit=5)
        self.assertEqual(result["providerState"]["runs"][0]["status"], "error")
        self.assertIn("连接失败或超时", result["providerState"]["runs"][0]["reason"])

    def test_successfully_parsed_empty_rss_feed_remains_empty(self):
        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=lambda _feed, _keywords, _deadline: [],
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service._search_rss(
            [{"name": "Empty"}], commodity="all", keywords=[], limit=5,
            deadline=None, provider_id="rss",
        )
        self.assertEqual(result, [])

    def test_curated_rss_retries_through_configured_proxy_after_direct_failure(self):
        routes = []

        def rss_fetcher(feed, _keywords, _deadline):
            routes.append(bool(feed.get("_bypassProxy")))
            if feed.get("_bypassProxy"):
                raise OSError("direct outbound blocked")
            return [RawNewsResult(
                title="Proxy fallback headline", url="https://example.org/proxy", snippet="Recent.",
                source="Example", published_at=FIXED_NOW, score=None, provider="rss", query="fallback",
            )]

        service = NewsSearchService(ddgs_client=None, gdelt_client=None, rss_fetcher=rss_fetcher, now_fn=lambda: FIXED_NOW)
        service.news_proxy = "socks5://127.0.0.1:1080"
        result = service._search_rss(
            [{"name": "Direct", "_bypassProxy": True}], commodity="all", keywords=[], limit=5,
            deadline=None, provider_id="china_rss", max_per_feed=2,
        )
        self.assertEqual(routes, [True, False])
        self.assertEqual(len(result), 1)

    def test_all_selected_free_providers_start_without_pool_starvation(self):
        service = NewsSearchService(ddgs_client=object(), gdelt_client=object(), now_fn=lambda: FIXED_NOW)
        barrier = threading.Barrier(5)

        def run_provider(*_args, **_kwargs):
            barrier.wait(timeout=1)
            return []

        service._run_provider = run_provider
        service.free_provider_wait = 2
        result = service.search(
            provider_ids=["bing_news", "ddgs", "gdelt", "china_rss", "global_rss"],
            days=30,
            limit=5,
        )
        self.assertTrue(all(run["status"] == "empty" for run in result["providerState"]["runs"]))

    def test_china_direct_rss_provider_keeps_multiple_curated_sources(self):
        def rss_fetcher(feed, _keywords, _deadline):
            return [RawNewsResult(
                title=f"{feed['name']} direct headline",
                url=f"{feed['url']}/article",
                snippet="A recent direct RSS headline.",
                source=feed["source"],
                published_at=FIXED_NOW,
                score=None,
                provider="rss",
                query=feed["query"],
            )]

        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=rss_fetcher,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(provider_ids=["china_rss"], days=30, limit=30)
        self.assertEqual(result["provider"], "china_rss")
        self.assertEqual(result["totalCount"], len(CHINA_DIRECT_RSS_FEEDS))
        self.assertEqual({item["providerId"] for item in result["items"]}, {"china_rss"})
        source_names = {
            source
            for item in result["items"]
            for source in item.get("sourceNames", [item.get("source")])
            if source
        }
        self.assertEqual(source_names, {"国家统计局", "中新网"})
        self.assertEqual(len(CHINA_DIRECT_RSS_FEEDS), 3)
        self.assertTrue(all(feed["qualityTier"] in {"official", "editorial"} for feed in CHINA_DIRECT_RSS_FEEDS))
        self.assertTrue(all(feed["qualityBasis"] and feed["verifiedAt"] for feed in CHINA_DIRECT_RSS_FEEDS))

    def test_global_direct_rss_provider_keeps_multiple_curated_sources(self):
        def rss_fetcher(feed, _keywords, _deadline):
            return [RawNewsResult(
                title=f"{feed['name']} {feed['query']} global headline",
                url=f"{feed['url']}/article",
                snippet="A recent international direct RSS headline.",
                source=feed["source"],
                published_at=FIXED_NOW,
                score=None,
                provider="rss",
                query=feed["query"],
            )]

        service = NewsSearchService(
            ddgs_client=None,
            gdelt_client=None,
            rss_fetcher=rss_fetcher,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(provider_ids=["global_rss"], days=30, limit=30)
        self.assertEqual(result["provider"], "global_rss")
        self.assertEqual(result["totalCount"], len(GLOBAL_DIRECT_RSS_FEEDS))
        self.assertEqual({item["providerId"] for item in result["items"]}, {"global_rss"})
        source_names = {
            source
            for item in result["items"]
            for source in item.get("sourceNames", [item.get("source")])
            if source
        }
        self.assertGreaterEqual(len(source_names), 6)
        self.assertEqual(len(GLOBAL_DIRECT_RSS_FEEDS), 14)
        self.assertEqual(len({feed["url"] for feed in GLOBAL_DIRECT_RSS_FEEDS}), 14)
        self.assertTrue(all(feed["qualityTier"] in {"official", "editorial"} for feed in GLOBAL_DIRECT_RSS_FEEDS))
        self.assertTrue(all(feed["qualityBasis"] and feed["verifiedAt"] for feed in GLOBAL_DIRECT_RSS_FEEDS))

    def test_new_international_feeds_have_quality_audit_metadata(self):
        expected = {
            "https://www.aljazeera.com/xml/rss/all.xml": "editorial",
            "https://feeds.bbci.co.uk/news/world/rss.xml": "editorial",
            "https://feeds.bbci.co.uk/news/business/rss.xml": "editorial",
            "https://www.theguardian.com/world/rss": "editorial",
            "https://news.un.org/feed/subscribe/en/news/all/rss.xml": "official",
            "https://www.iaea.org/feeds/news": "official",
            "https://www.cisa.gov/cybersecurity-advisories/all.xml": "official",
            "https://www.eia.gov/rss/todayinenergy.xml": "official",
            "https://www.eia.gov/rss/press_rss.xml": "official",
            "https://www.federalreserve.gov/feeds/press_monetary.xml": "official",
            "https://www.who.int/rss-feeds/news-english.xml": "official",
        }
        feeds = {feed["url"]: feed for feed in GLOBAL_DIRECT_RSS_FEEDS}
        self.assertTrue(set(expected).issubset(feeds))
        for url, tier in expected.items():
            feed = feeds[url]
            self.assertEqual(feed["qualityTier"], tier)
            self.assertEqual(feed["verifiedAt"], CURATED_RSS_AUDIT_DATE)
            self.assertTrue(feed["qualityBasis"])
            self.assertTrue(feed["_bypassProxy"])

    def test_curated_rss_removes_low_relevance_and_duplicate_feeds(self):
        urls = {feed["url"] for feed in (*CHINA_DIRECT_RSS_FEEDS, *GLOBAL_DIRECT_RSS_FEEDS)}
        removed = {
            "https://www.chinanews.com.cn/rss/scroll-news.xml",
            "https://www.chinanews.com.cn/rss/world.xml",
            "https://www.france24.com/en/rss",
            "https://feeds.npr.org/1001/rss.xml",
            "https://rss.dw.com/rdf/rss-en-all",
            "https://feeds.skynews.com/feeds/rss/world.xml",
            "https://www.aa.com.tr/en/rss/default?cat=world",
            "https://www.nasa.gov/rss/dyn/breaking_news.rss",
            "https://tass.com/rss/v2.xml",
            "https://feeds.abcnews.com/abcnews/internationalheadlines",
            "https://www.eia.gov/about/new/WNtest3.php",
            "https://www.federalreserve.gov/feeds/press_all.xml",
            "https://www.sec.gov/news/pressreleases.rss",
        }
        self.assertTrue(removed.isdisjoint(urls))

    def test_namespaced_rss_items_are_parsed(self):
        xml = b'''<?xml version="1.0"?>
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns="http://purl.org/rss/1.0/">
            <item>
              <title>International policy update</title>
              <link>https://example.org/story</link>
              <description>Recent international news.</description>
              <dc:date xmlns:dc="http://purl.org/dc/elements/1.1/">2026-08-19T08:00:00Z</dc:date>
            </item>
          </rdf:RDF>'''
        response = SimpleNamespace(
            content=xml,
            headers={"content-type": "application/rss+xml"},
            is_redirect=False,
            url="https://rss.example.org/feed.xml",
            raise_for_status=lambda: None,
        )
        service = NewsSearchService(ddgs_client=None)
        with patch("server.news_service._public_url_allowed", return_value=True), patch(
            "server.news_service.httpx.get", return_value=response
        ):
            results = service._fetch_rss_feed({"name": "RDF Feed", "url": "https://rss.example.org/feed.xml"}, [], None)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "International policy update")

    def test_curated_rss_feed_explicitly_bypasses_configured_proxy(self):
        xml = b'''<?xml version="1.0"?><rss version="2.0"><channel><item>
          <title>Direct source update</title>
          <link>https://www.ithome.com/0/1/1.htm</link>
          <description>Recent direct source update.</description>
          <publishTime>2026-8-18 08:00:00</publishTime>
        </item></channel></rss>'''
        response = SimpleNamespace(
            content=xml,
            headers={"content-type": "application/rss+xml"},
            is_redirect=False,
            url="https://www.ithome.com/rss/",
            raise_for_status=lambda: None,
        )
        service = NewsSearchService(ddgs_client=None)
        service.news_proxy = "socks5://127.0.0.1:1080"
        with patch("server.news_service._public_url_allowed", return_value=True), patch(
            "server.news_service.httpx.get", return_value=response
        ) as fetch:
            results = service._fetch_rss_feed({
                "name": "IT之家",
                "url": "https://www.ithome.com/rss/",
                "_bypassProxy": True,
            }, [], None)
        self.assertIsNone(fetch.call_args.kwargs["proxy"])
        self.assertFalse(fetch.call_args.kwargs["trust_env"])
        self.assertEqual(results[0].published_at, datetime(2026, 8, 18, 8, tzinfo=timezone.utc))

    def test_rss_media_thumbnail_enclosure_and_youtube_id_are_extracted(self):
        xml = b'''<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:yt="http://www.youtube.com/xml/schemas/2015"><channel><item>
          <title>Video update</title><link>https://example.org/story</link><pubDate>Tue, 18 Aug 2026 08:00:00 GMT</pubDate>
          <media:thumbnail url="https://cdn.example.org/cover.jpg" width="1280" height="720" />
          <media:content url="https://cdn.example.org/clip.mp4" type="video/mp4" medium="video" />
          <yt:videoId>dQw4w9WgXcQ</yt:videoId>
          <description><![CDATA[<p>Video summary</p><iframe src="//player.bilibili.com/player.html?bvid=BV1xx411c7mD"></iframe>]]></description>
        </item></channel></rss>'''
        response = SimpleNamespace(content=xml, headers={"content-type": "application/rss+xml"}, is_redirect=False, url="https://example.org/feed.xml", raise_for_status=lambda: None)
        service = NewsSearchService(ddgs_client=None)
        with patch("server.news_service._public_url_allowed", return_value=True), patch("server.news_service.httpx.get", return_value=response):
            results = service._fetch_rss_feed({"name": "Video Feed", "url": "https://example.org/feed.xml"}, [], None)
        self.assertEqual({item["kind"] for item in results[0].media}, {"image", "video"})
        self.assertTrue(any(item.get("provider") == "youtube" for item in results[0].media))
        self.assertTrue(any(item.get("provider") == "html5" for item in results[0].media))
        self.assertTrue(any(item.get("provider") == "bilibili" for item in results[0].media))
        self.assertEqual(results[0].snippet, "Video summary")

    def test_page_open_graph_and_json_ld_video_are_extracted_without_iframe_html(self):
        html = '''<html><head><meta property="og:title" content="Media story"><meta property="og:image" content="/cover.jpg">
          <script type="application/ld+json">{"@type":"VideoObject","contentUrl":"https://cdn.example.org/video.mp4","thumbnailUrl":"/video.jpg","encodingFormat":"video/mp4"}</script>
        </head></html>'''
        response = SimpleNamespace(text=html, headers={"content-type": "text/html"}, is_redirect=False, url="https://example.org/story", raise_for_status=lambda: None)
        service = NewsSearchService(ddgs_client=None)
        with patch("server.news_service._public_url_allowed", return_value=True), patch("server.news_service.httpx.get", return_value=response):
            page = service._fetch_page("https://example.org/story")
        self.assertEqual(page.title, "Media story")
        self.assertEqual({item["kind"] for item in page.media}, {"image", "video"})
        self.assertNotIn("iframe", str(page.media).lower())


if __name__ == "__main__":
    unittest.main()
