from datetime import date, datetime
from unittest import TestCase

from app.rendering.html import render_report_html
from app.rendering.schemas import ParagraphBlock, ReportIR, ReportRenderMeta
from app.reporting.freshness import FreshnessInfo


class HtmlRendererTests(TestCase):
    def test_does_not_repeat_data_as_of_when_subtitle_already_displays_it(self) -> None:
        report = ReportIR(
            title="EIA 能源价格简报",
            subtitle="数据截至 2026-08-03",
            blocks=[ParagraphBlock(text="正文")],
        )
        meta = ReportRenderMeta(
            data_as_of=date(2026, 8, 3),
            generated_at=datetime(2026, 8, 17, 17, 2),
            freshness=FreshnessInfo(status="stale", age_days=17, threshold_days=7),
        )

        html = render_report_html(report, meta)

        self.assertEqual(html.count("数据截至"), 1)
        self.assertIn("简报生成：2026-08-17 17:02", html)
        self.assertIn("数据已滞后 · 距今 17 天", html)
