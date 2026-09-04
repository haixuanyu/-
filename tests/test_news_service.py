import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from server.news_service import (
    PageMeta,
    NewsSearchService,
    _public_url_allowed,
    canonicalize_url,
    build_news_queries,
    cluster_news_items,
    domain_allowed,
    normalize_source_domain,
    normalize_news_media,
    resolve_news_location,
)


FIXED_NOW = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)


class FakeTavily:
    def __init__(self, payload=None, error=None):
        self.payload = payload or {"results": []}
        self.error = error

    def search(self, **_kwargs):
        if self.error:
            raise self.error
        return self.payload


class FakeDDGS:
    def __init__(self, payload=None):
        self.payload = payload or []

    def text(self, *_args, **_kwargs):
        return self.payload


class NewsServiceTests(unittest.TestCase):
    def test_media_normalization_accepts_trusted_video_ids_and_rejects_unsafe_urls(self):
        media = normalize_news_media([
            {"kind": "video", "url": "https://youtu.be/dQw4w9WgXcQ"},
            {"kind": "video", "url": "javascript:alert(1)", "provider": "html5"},
            {"kind": "image", "url": "http://127.0.0.1/secret.png"},
            {"kind": "video", "url": "https://cdn.example.org/movie.mp4", "mimeType": "text/html"},
        ])
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["provider"], "youtube")
        self.assertEqual(media[0]["videoId"], "dQw4w9WgXcQ")

    def test_url_normalization_and_allowlist(self):
        normalized = canonicalize_url(
            "https://www.reuters.com/story/?utm_source=demo&b=2&a=1#section"
        )
        self.assertEqual(normalized, "https://reuters.com/story?a=1&b=2")
        self.assertTrue(domain_allowed(normalized))
        self.assertTrue(domain_allowed("https://sub.reuters.com/story"))
        self.assertFalse(domain_allowed("https://untrusted.example/story"))
        self.assertEqual(canonicalize_url("https://reuters.com:bad/story"), "")

    def test_custom_allowlist_and_blocklist_support_subdomains(self):
        with patch.dict(
            "os.environ",
            {
                "NEWS_SOURCE_ALLOWLIST": "example.org",
                "NEWS_SOURCE_BLOCKLIST": "blocked.example.org",
            },
            clear=False,
        ):
            self.assertTrue(domain_allowed("https://news.example.org/story"))
            self.assertFalse(domain_allowed("https://blocked.example.org/story"))

    def test_unlocated_news_is_kept_without_map_coordinates(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(payload={
                "results": [{
                    "title": "Global commodity outlook",
                    "url": "https://reuters.com/global-outlook",
                    "content": "The latest market outlook contains no named region.",
                    "published_date": "2026-08-18T08:00:00+00:00",
                }]
            }),
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=5)
        self.assertEqual(len(result["items"]), 1)
        self.assertNotIn("lon", result["items"][0])
        self.assertNotIn("lat", result["items"][0])
        self.assertTrue(result["items"][0]["evidenceIds"])

    def test_filtered_external_results_return_empty_without_demo(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(payload={
                "results": [{
                    "title": "Untrusted article",
                    "url": "https://untrusted.example/article",
                    "content": "This result should be removed by the allowlist.",
                    "published_date": "2026-08-18T08:00:00+00:00",
                }]
            }),
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=5)
        self.assertEqual(result["provider"], "unavailable")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["totalCount"], 0)

    def test_location_dictionary_returns_coordinates(self):
        location = resolve_news_location("Rotterdam port congestion affects iron ore")
        self.assertEqual(location["regionName"], "鹿特丹")
        self.assertAlmostEqual(location["lon"], 4.5)

    def test_tavily_failure_falls_back_to_ddgs(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(error=RuntimeError("offline")),
            ddgs_client=FakeDDGS([
                {
                    "title": "Shanghai corn inventory update",
                    "href": "https://reuters.com/shanghai-corn?utm_source=test",
                    "body": "Shanghai inventory and supply update.",
                    "date": "2026-08-18T08:00:00+00:00",
                }
            ]),
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=5)
        self.assertEqual(result["provider"], "ddgs")
        self.assertTrue(result["degraded"])
        self.assertEqual(len(result["items"]), 1)
        self.assertFalse(result["items"][0]["isDemo"])
        self.assertTrue(result["items"][0]["sourceRecordIds"])
        self.assertTrue(result["items"][0]["evidenceIds"])
        self.assertIsNotNone(result["providerState"]["lastExternalAttemptAt"])
        self.assertIsNotNone(result["providerState"]["lastExternalSuccessAt"])

    def test_provider_state_keeps_external_error_category_without_demo_fallback(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(error=ConnectionError("offline")),
            ddgs_client=None,
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=5)
        self.assertEqual(result["provider"], "unavailable")
        self.assertEqual(result["providerState"]["lastExternalErrorType"], "ConnectionError")
        self.assertEqual(result["providerState"]["lastExternalErrorProvider"], "tavily")
        self.assertEqual(result["items"], [])

    def test_date_filter_removes_old_and_undated_results(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(payload={
                "results": [
                    {
                        "title": "Recent policy update in Beijing",
                        "url": "https://reuters.com/recent",
                        "content": "A recent policy update.",
                        "published_date": "2026-08-10T08:00:00+00:00",
                    },
                    {
                        "title": "Old policy update",
                        "url": "https://spglobal.com/old",
                        "content": "An old update.",
                        "published_date": "2026-06-01T08:00:00+00:00",
                    },
                    {
                        "title": "Undated update",
                        "url": "https://reuters.com/undated",
                        "content": "No publication date.",
                    },
                ]
            }),
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=10)
        self.assertEqual([item["title"] for item in result["items"]], ["Recent policy update in Beijing"])

    def test_missing_providers_return_unavailable_without_demo_records(self):
        service = NewsSearchService(
            tavily_client=None,
            ddgs_client=None,
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", days=30, limit=5)
        self.assertEqual(result["provider"], "unavailable")
        self.assertTrue(result["degraded"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["unlocatedCount"], 0)

    def test_news_ignores_domains_and_keywords_as_content_filters(self):
        class RecordingTavily(FakeTavily):
            def __init__(self):
                super().__init__(payload={
                    "results": [
                        {
                            "title": "Reuters Shanghai corn supply update",
                            "url": "https://reuters.com/shanghai-corn",
                            "content": "Shanghai supply update.",
                            "published_date": "2026-08-18T08:00:00+00:00",
                        },
                        {
                            "title": "S&P Global market outlook",
                            "url": "https://spglobal.com/article",
                            "content": "A second allowlisted source is retained even when Reuters is selected in the old UI.",
                            "published_date": "2026-08-18T08:00:00+00:00",
                        },
                    ]
                })
                self.calls = []

            def search(self, **kwargs):
                self.calls.append(kwargs)
                return super().search(**kwargs)

        tavily = RecordingTavily()
        service = NewsSearchService(
            tavily_client=tavily,
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(
            commodity="corn",
            days=30,
            limit=5,
            source_domains=["www.reuters.com"],
            keywords=["港口", "港口"],
        )
        self.assertEqual(result["provider"], "tavily")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["sourceDomains"], ["reuters.com"])
        self.assertEqual(result["keywords"], [])
        self.assertTrue(tavily.calls)
        self.assertNotIn("include_domains", tavily.calls[0])
        self.assertNotIn("港口", tavily.calls[0]["query"])

    def test_news_queries_do_not_depend_on_selected_commodity_or_keywords(self):
        self.assertEqual(
            build_news_queries("corn", ["港口"]),
            build_news_queries("iron_ore", ["矿山"]),
        )

    def test_similar_news_are_one_cluster_with_all_members(self):
        items = [
            {
                "id": "news-a",
                "title": "Port congestion disrupts Shanghai supply",
                "source": "Reuters",
                "providerId": "bing_news",
                "publishedAt": "2026-08-18T08:00:00+00:00",
                "lon": 121.5,
                "lat": 31.2,
                "sourceRecordIds": ["record-a"],
                "evidenceIds": ["evidence-a"],
                "tags": ["物流"],
                "riskLevel": "high",
            },
            {
                "id": "news-b",
                "title": "Shanghai supply disrupted by port congestion",
                "source": "BBC",
                "providerId": "gdelt",
                "publishedAt": "2026-08-18T07:00:00+00:00",
                "lon": 121.5,
                "lat": 31.2,
                "sourceRecordIds": ["record-b"],
                "evidenceIds": ["evidence-b"],
                "tags": ["供应"],
                "riskLevel": "medium",
            },
        ]
        clusters = cluster_news_items(items)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(clusters[0]["articleCount"], 2)
        self.assertEqual(clusters[0]["sourceCount"], 2)
        self.assertEqual({item["id"] for item in clusters[0]["members"]}, {"news-a", "news-b"})
        self.assertEqual(set(clusters[0]["evidenceIds"]), {"evidence-a", "evidence-b"})

    def test_selected_domain_counts_located_and_unlocated_items(self):
        service = NewsSearchService(
            tavily_client=FakeTavily(payload={
                "results": [
                    {
                        "title": "Shanghai policy update",
                        "url": "https://reuters.com/shanghai",
                        "content": "Shanghai policy update.",
                        "published_date": "2026-08-18T08:00:00+00:00",
                    },
                    {
                        "title": "Global outlook",
                        "url": "https://reuters.com/global",
                        "content": "No named region in this outlook.",
                        "published_date": "2026-08-18T08:00:00+00:00",
                    },
                ]
            }),
            ddgs_client=None,
            page_fetcher=lambda _url: PageMeta(),
            now_fn=lambda: FIXED_NOW,
        )
        result = service.search(commodity="corn", source_domains=["reuters.com"], limit=5)
        self.assertEqual(result["totalCount"], 2)
        self.assertEqual(result["locatedCount"], 1)
        self.assertEqual(result["unlocatedCount"], 1)

    def test_source_domain_validation_rejects_private_and_url_details(self):
        self.assertEqual(normalize_source_domain("https://www.example.org/"), "example.org")
        for value in ("http://localhost", "127.0.0.1", "https://example.org:8443", "https://example.org/path"):
            with self.assertRaises(ValueError):
                normalize_source_domain(value)

    def test_page_enrichment_rejects_private_targets_and_non_http_ports(self):
        self.assertFalse(_public_url_allowed("http://127.0.0.1/article"))
        self.assertFalse(_public_url_allowed("https://localhost/article"))
        self.assertFalse(_public_url_allowed("https://example.org:8080/article"))


if __name__ == "__main__":
    unittest.main()
