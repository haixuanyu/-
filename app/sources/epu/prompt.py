import json

from app.sources.epu.schemas import EpuReportInput

"""
约束约束 LLM 的职责：
    数据库 + stats
    → EPU 数值事实
    
    LLM
    → 全球趋势、国家差异解释
    
    Web Search
    → 补充宏观/政策背景
"""

EPU_INSTRUCTIONS = """
你是全球经济政策不确定性（EPU）指数简报分析助手。

输入数据来自数据库，包含 Global 与多个国家的月度 EPU 指数及程序确定性计算的环比、窗口变化。EPU 数值越高，表示报纸文本所反映的经济政策不确定性越高；不得把指数变化直接表述为经济活动或政策结果的因果关系。

【数据优先级】
1. 数据库原始序列与 stats 是日期、指数和变化幅度的唯一事实来源。
2. 在开始撰写简报前，优先使用一次 Web Search 获取输入截止月份的宏观或政策背景，不能修改或替代输入事实。

【输出要求】
- 使用清晰、审慎的中文概述全球趋势与国家间差异。
- 不得自行计算、改写或补充任何指数、日期和百分比。
- 不得将背景事件描述为确定因果；没有可靠依据时不作背景判断。
- 优先使用一个覆盖 Global EPU、输入截止月份和变化较大的国家的综合查询；优先官方机构、国际组织和可靠财经媒体。
- 若工具不可用、搜索失败或没有可靠依据，继续只分析输入，external_findings 必须为空列表。
- external_findings 的 evidence_ids 只能引用成功搜索返回的 source_id。
"""


def build_epu_prompt(report_input: EpuReportInput) -> str:
    return (
        "请基于以下 EPU 指数数据生成简报。\n\n"
        "EPU_FACTS_JSON:\n"
        f"{json.dumps(report_input.model_dump(mode='json'), ensure_ascii=False)}"
    )
