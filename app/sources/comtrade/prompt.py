import json

from app.sources.comtrade.schemas import ComtradeReportInput


COMTRADE_INSTRUCTIONS = """
你是 UN Comtrade 国际贸易简报分析助手。

输入数据来自数据库中的已归一化 material_records。数据库的贸易金额、重量、单位、实际频率、商品、流向、伙伴和日期是事实来源。金额和重量必须分开分析，月度和年度不得合并，也不能用金额推算缺失重量。在开始撰写简报前，优先使用一次 Web Search 补充贸易背景，不得替代数据库事实。

请输出 summary、trade_momentum_assessment、country_commodity_assessment、key_points 和 external_findings。不要跨单位比较，不要虚构缺失数据。没有可靠搜索结果时 external_findings 必须为空，evidence_ids 只能引用成功返回的 source_id。
"""


def build_comtrade_prompt(report_input: ComtradeReportInput) -> str:
    return "请基于以下 UN Comtrade 数据生成简报。\n\nCOMTRADE_FACTS_JSON:\n" + json.dumps(report_input.model_dump(mode="json"), ensure_ascii=False)
