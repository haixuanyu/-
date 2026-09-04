import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import server.news_word_cloud as word_cloud
from server.news_word_cloud import build_news_word_cloud, canonical_news_url, tokenize_news_text


class NewsWordCloudTests(unittest.TestCase):
    def test_tokenizer_keeps_bilingual_terms_and_removes_boilerplate(self):
        tokens = tokenize_news_text("最新 全球市场 supply outlook https://example.test/story")
        self.assertIn("全球", tokens)
        self.assertIn("市场", tokens)
        self.assertIn("supply", tokens)
        self.assertIn("outlook", tokens)
        self.assertNotIn("最新", tokens)
        self.assertNotIn("the", tokenize_news_text("the market"))

    def test_versioned_bilingual_lists_filter_country_names_and_protect_domain_terms(self):
        self.assertIn("the", word_cloud.STOPWORDS)
        self.assertIn("报道", word_cloud.STOPWORDS)
        self.assertGreaterEqual(len(word_cloud.COUNTRY_REGION_NAMES), 249)
        for country in ("china", "russia", "united states", "united kingdom", "中国", "俄罗斯", "中国香港特别行政区"):
            self.assertIn(country, word_cloud.STOPWORDS | word_cloud.COUNTRY_REGION_NAMES)
        self.assertNotIn("market", word_cloud.STOPWORDS)
        self.assertNotIn("supply", word_cloud.STOPWORDS)
        self.assertNotIn("市场", word_cloud.STOPWORDS)
        self.assertIn("outlook", tokenize_news_text("the market supply outlook"))
        self.assertIn("market", tokenize_news_text("the market supply outlook"))

    def test_country_region_names_are_filtered_as_single_words_and_phrases(self):
        tokens = tokenize_news_text(
            "United States United Kingdom South Korea China Hong Kong Russia "
            "美国 中国香港特别行政区 俄罗斯 市场 supply"
        )
        for word in ("united", "states", "kingdom", "south", "korea", "china", "hong", "kong", "russia", "美国", "中国香港特别行政区", "俄罗斯"):
            self.assertNotIn(word, tokens)
        self.assertIn("市场", tokens)
        self.assertIn("supply", tokens)

    def test_news_noise_is_filtered_but_entities_and_domain_terms_survive(self):
        noisy_english = tokenize_news_text(
            "President said new year August people time global attack CVE "
            "russian Trump Iran Germany market supply"
        )
        for word in (
            "president", "said", "new", "year", "august", "people", "time", "global", "attack", "cve",
            "ceo", "continue", "summary", "versions", "hold", "levels", "meeting", "house", "secretary",
            "agency", "aug",
        ):
            self.assertNotIn(word, noisy_english)
        for word in ("russian", "trump", "market", "supply"):
            self.assertIn(word, noisy_english)
        for word in ("iran", "germany"):
            self.assertNotIn(word, noisy_english)
        self.assertNotIn("agency", tokenize_news_text("agency's agency aug"))

        noisy_chinese = tokenize_news_text(
            "日电 中新网 中新社 发展 合作 时间 组织 国家 中国 北京 市场 供应"
        )
        for word in (
            "日电", "中新网", "中新社", "发展", "合作", "时间", "组织", "国家", "持续", "发布会", "正式", "举行",
            "回答", "实施", "宣布", "开展", "总统", "提问", "企业", "发言人", "推动", "造成", "引发",
        ):
            self.assertNotIn(word, noisy_chinese)
        for word in ("中国", "俄罗斯"):
            self.assertNotIn(word, noisy_chinese)
        for word in ("北京", "市场", "供应"):
            self.assertIn(word, noisy_chinese)

    def test_stopword_loader_normalizes_deduplicates_and_falls_back(self):
        with TemporaryDirectory() as directory:
            resource_dir = Path(directory)
            (resource_dir / "zh.txt").write_text(" 的\n市场\n市场\n", encoding="utf-8")
            (resource_dir / "en.txt").write_text(" The\nＴＨＥ\nMarket\n", encoding="utf-8")
            loaded = word_cloud._load_stopwords(resource_dir)
            self.assertIn("the", loaded)
            self.assertNotIn("市场", loaded)
            self.assertNotIn("market", loaded)

        fallback = word_cloud._load_stopwords(Path("does-not-exist"))
        self.assertIn("said", fallback)
        self.assertNotIn("outlook", fallback)

    def test_url_normalization_removes_tracking_parameters(self):
        self.assertEqual(
            canonical_news_url("https://News.Example.test/story/?utm_source=wire&ref=home"),
            "https://news.example.test/story",
        )

    def test_word_cloud_deduplicates_documents_and_keeps_cluster_associations(self):
        payload = build_news_word_cloud([
            {
                "id": "cluster-a",
                "members": [
                    {"url": "https://news.test/story?utm_source=a", "title": "全球市场供应", "summary": "港口运输"},
                    {"url": "https://news.test/other", "title": "全球市场供应", "summary": "港口运输"},
                ],
            },
            {
                "id": "cluster-b",
                "members": [
                    # Same canonical story is syndicated into another cluster
                    # and must not increase document frequency or association.
                    {"url": "https://news.test/story?utm_medium=b", "title": "全球市场供应", "summary": "港口运输"},
                    {"url": "https://news.test/third", "title": "全球市场价格", "summary": "能源市场"},
                ],
            },
        ])
        self.assertEqual(payload["status"], "available")
        self.assertEqual(payload["documentCount"], 3)
        terms = {term["text"]: term for term in payload["terms"]}
        self.assertEqual(terms["全球"]["count"], 3)
        self.assertEqual(terms["全球"]["itemIds"], ["cluster-a", "cluster-b"])
        self.assertEqual(len(terms["全球"]["articleIds"]), 3)
        self.assertEqual(terms["港口"]["count"], 2)
        self.assertEqual(terms["港口"]["itemIds"], ["cluster-a"])
        self.assertEqual(len(terms["港口"]["articleIds"]), 2)

    def test_word_cloud_is_stably_sorted_and_capped(self):
        items = [
            {"id": f"item-{index}", "title": f"term{index:03d}", "summary": "supply"}
            for index in range(60)
        ]
        payload = build_news_word_cloud(items)
        self.assertEqual(len(payload["terms"]), 40)
        self.assertEqual(payload["terms"][0]["text"], "supply")
        self.assertEqual(
            [term["text"] for term in payload["terms"][1:]],
            sorted(term["text"] for term in payload["terms"][1:]),
        )

    def test_empty_and_unextractable_inputs_have_stable_status(self):
        self.assertEqual(build_news_word_cloud([]), {"status": "empty", "documentCount": 0, "terms": []})
        result = build_news_word_cloud([{"id": "one", "title": "2026", "summary": "!!!"}])
        self.assertEqual(result["status"], "no_terms")
        self.assertEqual(result["documentCount"], 1)
        self.assertEqual(result["terms"], [])


if __name__ == "__main__":
    unittest.main()
