from html import escape
import json
from app.rendering.echarts import (
    build_echarts_option,
)
from app.rendering.evidence import is_safe_http_url
from app.rendering.schemas import (
    BulletListBlock,
    EvidenceBlock,
    HeadingBlock,
    KpiGridBlock,
    ParagraphBlock,
    ReportIR,
    ChartBlock,
    ReportRenderMeta
)


def render_report_html(
    report: ReportIR,
    meta: ReportRenderMeta,
) -> str:

    blocks = "\n".join(
        _render_block(block)
        for block in report.blocks
    )

    subtitle_html = ""

    if report.subtitle:
        subtitle_html = (
            '<div class="report-subtitle">'
            f'{escape(report.subtitle)}'
            '</div>'
        )

    meta_html = _render_meta(
        meta
    )

    return f"""
<section class="report">

    <header class="report-header">

        <h1>
            {escape(report.title)}
        </h1>

        {subtitle_html}

        {meta_html}

    </header>

    <main class="report-content">
        {blocks}
    </main>

</section>
""".strip()

def _render_block(block) -> str:

    if isinstance(
        block,
        HeadingBlock,
    ):
        return (
            '<h2 class="report-heading">'
            f'{escape(block.text)}'
            '</h2>'
        )

    if isinstance(
        block,
        ParagraphBlock,
    ):
        return (
            '<p class="report-paragraph">'
            f'{escape(block.text)}'
            '</p>'
        )

    if isinstance(
        block,
        KpiGridBlock,
    ):
        items = "".join(
            _render_kpi(item)
            for item in block.items
        )

        return (
            '<section class="report-kpi-grid">'
            f'{items}'
            '</section>'
        )

    if isinstance(
        block,
        BulletListBlock,
    ):
        items = "".join(
            f"<li>{escape(item)}</li>"
            for item in block.items
        )

        return (
            '<ul class="report-list">'
            f'{items}'
            '</ul>'
        )

    if isinstance(
        block,
        EvidenceBlock,
    ):
        items = "".join(
            _render_evidence(item)
            for item in block.items
            if is_safe_http_url(item.url)
        )

        return (
            '<section class="report-evidence">'
            f'{items}'
            '</section>'
        )
    if isinstance(
            block,
            ChartBlock,
    ):
        return _render_chart(block)

    raise TypeError(
        f"Unsupported block: {type(block)}"
    )
def _render_kpi(item) -> str:

    secondary = ""

    if item.secondary:
        secondary = (
            '<div class="report-kpi-secondary">'
            f'{escape(item.secondary)}'
            '</div>'
        )

    return (
        '<article class="report-kpi">'
        f'<div class="report-kpi-label">'
        f'{escape(item.label)}'
        f'</div>'
        f'<div class="report-kpi-value">'
        f'{escape(item.value)}'
        f'</div>'
        f'{secondary}'
        '</article>'
    )
def _render_evidence(item) -> str:

    return (
        '<article class="report-source">'
        f'<span class="report-source-id">'
        f'{escape(item.source_id)}'
        f'</span>'
        f'<a href="{escape(item.url, quote=True)}" '
        f'target="_blank" '
        f'rel="noopener noreferrer">'
        f'{escape(item.title)}'
        f'</a>'
        f'<span class="report-source-domain">'
        f'{escape(item.source_domain)}'
        f'</span>'
        '</article>'
    )
def _render_chart(
    block: ChartBlock,
) -> str:

    option = build_echarts_option(
        block
    )

    option_json = json.dumps(
        option,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    return (
        '<section class="report-chart-section">'

        '<h3 class="report-chart-title">'
        f'{escape(block.title)}'
        '</h3>'

        '<div '
        f'id="{escape(block.chart_id, quote=True)}" '
        'class="report-chart" '
        f'data-chart-option="'
        f'{escape(option_json, quote=True)}'
        '">'
        '</div>'

        '</section>'
    )

def _render_meta(
    meta: ReportRenderMeta,
) -> str:

    generated_at_text = (
        meta.generated_at.strftime(
            "%Y-%m-%d %H:%M"
        )
    )

    freshness = meta.freshness

    if freshness.status == "fresh":
        status_text = "数据新鲜"

    elif freshness.status == "stale":
        status_text = "数据已滞后"

    else:
        status_text = "新鲜度未知"

    age_text = ""

    if freshness.age_days is not None:
        age_text = (
            f" · 距今 {freshness.age_days} 天"
        )

    return (
        '<div class="report-meta">'

        '<span class="report-meta-item">'
        f'简报生成：{escape(generated_at_text)}'
        '</span>'

        f'<span class="report-freshness '
        f'report-freshness-{escape(freshness.status)}">'
        f'{escape(status_text + age_text)}'
        '</span>'

        '</div>'
    )
