from pathlib import Path
from unittest import TestCase


class StaticPreviewTests(TestCase):
    def test_preview_exposes_web_search_priority_and_saved_search_summary(self) -> None:
        page = Path("app/static/index.html").read_text(encoding="utf-8")

        self.assertEqual(page.count("Web Search 优先"), 10)
        self.assertIn('data-source-card="shipping"', page)
        self.assertIn('data-source-card="gscpi"', page)
        self.assertIn('data-source-card="worldbank"', page)
        self.assertIn('data-source-card="bdi"', page)
        self.assertIn('data-source-card="comtrade"', page)
        self.assertIn("SCFI/CCFI 航运指数与 GSCPI 简报", page)
        self.assertIn("World Bank、BDI 与 UN Comtrade 十类简报", page)
        self.assertIn("appendSearchSummary", page)
        self.assertIn("dataset.searchSummary", page)
        self.assertIn("/api/reports/${source}/latest", page)

    def test_preview_exposes_historical_report_archive(self) -> None:
        page = Path("app/static/index.html").read_text(encoding="utf-8")

        self.assertEqual(page.count('<button data-action="history"'), 10)
        self.assertIn('id="history-panel"', page)
        self.assertIn("loadReportHistory(source)", page)
        self.assertIn("loadHistoricalReport(source, reportId)", page)
        self.assertIn("/api/reports/${source}/history?offset=0&limit=12", page)
        self.assertIn("/api/reports/${source}/history/${reportId}/render", page)
