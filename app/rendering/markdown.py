from app.rendering.schemas import (
    BulletListBlock,
    ChartBlock,
    EvidenceBlock,
    HeadingBlock,
    KpiGridBlock,
    MarkdownChart,
    MarkdownReportResponse,
    ParagraphBlock,
    ReportIR,
    ReportRenderMeta,
)
from app.rendering.echarts import build_echarts_option
from app.rendering.evidence import is_safe_http_url


def _escape_markdown_text(value: str) -> str:
    """Keep model-generated text as text instead of executable Markdown syntax."""
    escaped = value.replace("\\", "\\\\")
    for token in ("*", "[", "]", "`", "#"):
        escaped = escaped.replace(token, f"\\{token}")
    return escaped


def _render_meta(meta: ReportRenderMeta) -> list[str]:
    data_as_of = meta.data_as_of.isoformat() if meta.data_as_of else "-"
    if meta.freshness.status == "fresh":
        freshness = "数据新鲜"
    elif meta.freshness.status == "stale":
        freshness = "数据已滞后"
    else:
        freshness = "新鲜度未知"

    if meta.freshness.age_days is not None:
        freshness = f"{freshness}，距今 {meta.freshness.age_days} 天"
    return [
        f"> 数据截至：{data_as_of}",
        f"> 简报生成：{meta.generated_at:%Y-%m-%d %H:%M}",
        f"> {freshness}",
    ]


def _render_block(block: object) -> list[str]:
    if isinstance(block, HeadingBlock):
        return [f"## {_escape_markdown_text(block.text)}"]

    if isinstance(block, ParagraphBlock):
        return [_escape_markdown_text(block.text)]

    if isinstance(block, KpiGridBlock):
        lines: list[str] = []
        for item in block.items:
            secondary = f"（{_escape_markdown_text(item.secondary)}）" if item.secondary else ""
            lines.append(
                f"- **{_escape_markdown_text(item.label)}**："
                f"{_escape_markdown_text(item.value)}{secondary}"
            )
        return lines

    if isinstance(block, BulletListBlock):
        return [f"- {_escape_markdown_text(item)}" for item in block.items]

    if isinstance(block, ChartBlock):
        return [
            f"> 图表：{_escape_markdown_text(block.title)}。"
            "将在 Markdown 正文播放完成后加载。"
        ]

    if isinstance(block, EvidenceBlock):
        return [
            f"- [{_escape_markdown_text(item.source_id)}] "
            f"[{_escape_markdown_text(item.title)}]({item.url})"
            f" · {_escape_markdown_text(item.source_domain)}"
            for item in block.items
            if is_safe_http_url(item.url)
        ]

    raise TypeError(f"Unsupported block: {type(block)}")


def render_report_markdown(report: ReportIR, meta: ReportRenderMeta) -> str:
    """Render a persisted ReportIR as portable, text-only Markdown."""
    lines = [f"# {_escape_markdown_text(report.title)}"]
    if report.subtitle:
        lines.extend(["", f"> {_escape_markdown_text(report.subtitle)}"])

    lines.extend(["", *_render_meta(meta)])
    for block in report.blocks:
        lines.extend(["", *_render_block(block)])
    return "\n".join(lines).strip() + "\n"


def build_markdown_report_response(
    report: ReportIR,
    meta: ReportRenderMeta,
) -> MarkdownReportResponse:
    return MarkdownReportResponse(
        markdown=render_report_markdown(report, meta),
        charts=[
            MarkdownChart(
                chart_id=block.chart_id,
                title=block.title,
                option=build_echarts_option(block),
            )
            for block in report.blocks
            if isinstance(block, ChartBlock)
        ],
    )
