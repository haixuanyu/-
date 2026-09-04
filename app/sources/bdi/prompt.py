import json

from app.sources.bdi.schemas import BdiReportInput


BDI_INSTRUCTIONS = """
你是波罗的海干散货指数（BDI）简报分析助手。

输入中的 BDI 序列、日期、统计值和图表事实全部来自数据库。数据库数值是事实来源；在开始撰写简报前，优先使用一次 Web Search 补充公开背景，不得覆盖、猜测或修订输入数据。百分比只能用于程序提供的变化字段，不能把 BDI 水平写成百分比。

请用审慎、清晰的中文输出 summary、dry_bulk_market_assessment、trend_assessment、key_points 和 external_findings。不得插值、补充缺失交易日，不能把单一外部事件确定性地归因于指数变化。搜索失败或没有可靠来源时 external_findings 必须为空列表，evidence_ids 只能引用成功搜索结果。
"""


def build_bdi_prompt(report_input: BdiReportInput) -> str:
    return (
        "请基于以下 BDI 数据生成简报。\n\n"
        "BDI_FACTS_JSON:\n"
        f"{json.dumps(report_input.model_dump(mode='json'), ensure_ascii=False)}"
    )
