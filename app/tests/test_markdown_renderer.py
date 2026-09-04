from datetime import date, datetime
from unittest import TestCase

from app.rendering.markdown import (
    build_markdown_report_response,
    render_report_markdown,
)
from app.rendering.schemas import (
    BulletListBlock,
    ChartBlock,
    ChartSeries,
    EvidenceBlock,
    EvidenceItem,
    HeadingBlock,
    KpiGridBlock,
    KpiItem,
    ParagraphBlock,
    ReportIR,
    ReportRenderMeta,
)
from app.reporting.freshness import FreshnessInfo


class MarkdownRendererTests(TestCase):
    def test_renders_all_reportir_blocks_as_markdown(self) -> None:
        report = ReportIR(
            title="测试简报",
            subtitle="月度观察",
            blocks=[
                HeadingBlock(text="核心指标"),
                KpiGridBlock(items=[KpiItem(label="指数", value="100", secondary="环比 +2%")]),
                ParagraphBlock(text="正文内容。"),
                BulletListBlock(items=["观察一"]),
                ChartBlock(
                    chart_id="chart-1",
                    title="指数走势",
                    x_labels=["2026-01"],
                    series=[ChartSeries(name="指数", type="line", data=[100])],
                ),
                EvidenceBlock(items=[EvidenceItem(
                    source_id="1",
                    title="来源",
                    url="https://example.com",
                    source_domain="example.com",
                )]),
            ],
        )
        meta = ReportRenderMeta(
            data_as_of=date(2026, 6, 1),
            generated_at=datetime(2026, 8, 19, 10, 0),
            freshness=FreshnessInfo(status="fresh", age_days=3, threshold_days=90),
        )

        markdown = render_report_markdown(report, meta)

        self.assertIn("# 测试简报", markdown)
        self.assertIn("> 数据截至：2026-06-01", markdown)
        self.assertIn("- **指数**：100（环比 +2%）", markdown)
        self.assertIn("> 图表：指数走势。将在 Markdown 正文播放完成后加载。", markdown)
        self.assertIn("[来源](https://example.com)", markdown)

        payload = build_markdown_report_response(report, meta)
        self.assertEqual(payload.charts[0].chart_id, "chart-1")
        self.assertEqual(payload.charts[0].option["xAxis"]["data"], ["2026-01"])

    def test_escapes_model_text_markdown_tokens(self) -> None:
        report = ReportIR(
            title="测试",
            blocks=[ParagraphBlock(text="不要把 # 标题或 **粗体** 当作结构")],
        )
        meta = ReportRenderMeta(
            data_as_of=None,
            generated_at=datetime(2026, 8, 19, 10, 0),
            freshness=FreshnessInfo(status="unknown", age_days=None, threshold_days=None),
        )

        markdown = render_report_markdown(report, meta)

        self.assertIn("\\# 标题", markdown)
        self.assertIn("\\*\\*粗体\\*\\*", markdown)
