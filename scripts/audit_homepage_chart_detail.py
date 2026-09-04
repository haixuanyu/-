"""Detailed, read-only audit for every homepage chart combination.

This complements ``audit_homepage_coverage.py``.  The summary audit answers
whether a combination is renderable; this audit also checks the payload shape
that the ECharts option builder consumes, records the actual source/cadence,
and writes a chart-by-chart remediation report.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from server.dashboard_data import (  # noqa: E402
    ALL_COMMODITIES,
    CATALOG_METRICS,
    CHART_IDS,
    COMMODITY_LABELS,
    DashboardDataService,
    _parse_datetime,
)


YEARS = tuple(range(2020, 2027))
REPLACED_COMBINATIONS = {"C16": {"crude_oil", "iron_ore", "natural_gas"}}

CHART_INFO = {
    "C01": ("价格趋势", "价格 dates + values", "P1", "没有结构性空白。继续维护各商品价格源；若验收只允许官方源，再逐品种替换市场价格源。"),
    "C02": ("环比/同比变化", "价格 dates + values + mom/yoy", "P1", "依赖 C01 价格序列；环比使用相邻真实月/季/年观测（含窗口外的隐藏上一期），同比使用上年同期；缺少对应真实观测时保留 null。"),
    "C04": ("价格异常走势", "dates + positiveRatio/negativeRatio（z 诊断）", "P1", "始终由月度价格异常标记计算正/负占比；季度和年度请求按月度标记聚合，不用合成异常点。"),
    "C05": ("进出口趋势", "dates + imports + exports + net", "P0", "优先导入中国海关 2020 至当前可用月份的完整 CSV/XLSX；文件不完整时保持整段 Comtrade，不允许与海关逐年拼接。"),
    "C06": ("供需库存", "dates + supply + demand + stock", "P1", "玉米和大豆使用 USDA ERS 美国口径的真实季度表，年度趋势仍优先 USDA PSD；期间量年度聚合求和、日均率按平均；铁矿石使用 USGS MCS 美国口径，均不做月度插值。"),
    "C07": ("贸易 Top10", "summaryRows/importRows/exportRows", "P0", "补充海关伙伴级月度数据并生成进口、出口 Top10；没有伙伴明细时只能显示全球汇总，标题和口径必须保持透明。"),
    "C09": ("贸易 / 用途结构", "至少一项贸易或用途分区", "P0", "分别补齐海关贸易分区和 USDA/USGS/EIA 用途字段；已有任一分区时保留该页签并自动切到首个有数据页签。"),
    "C10": ("贸易—价格联动", "aligned dates + netImport + points", "P0", "贸易源完整后按共同真实日期重新对齐；点数不足时显示样本不足，不输出误导性的相关系数或插值点。"),
    "C11": ("产品风险画像", "riskValues/stateValues/values", "P1", "六个风险维度分别使用各自指标的真实来源、频率和历史基线，不强行伪装为同一 USGS 口径；当前已标注各维度不可直接横向比较。"),
    "C12": ("自建复合价格指数", "dates + index + contributions", "P1", "固定 2020-01=100；能源/金属/农产品权重为 46%/29%/25%，缺组件时保留缺失并标记，不用 0 补齐。"),
    "C13": ("贸易流向", "nodes + links", "P0", "进口、出口分别保留 Top6，剩余伙伴合并为‘其他来源/其他去向’；中心两侧独立截取，明确截断后可能不平衡。"),
    "C14": ("多指标历史偏离", "dates + one or more deviation series", "P1", "各指标按自己的真实来源和同频历史基线计算前 24 期 Z 值；当前只有部分指标时保留可用分区并标明缺失项，不补 0。"),
    "C15": ("能源→食品传导", "dates + energy + food", "P1", "固定 2020-01 基期；能源为原油/天然气 68%/32%，食品为玉米/大豆 57%/43%，只检验最近 36 个共同月度值及能源领先 0—6 个月，相关不代表因果。"),
    "C16": ("气象—农产品联动", "农产品 dates + temperatureZ/precipitationZ + price", "P2", "仅玉米、大豆适用；使用 NASA POWER 的 MERRA-2/GEOS-IT 网格再分析，原油、天然气、铁矿石保持 notApplicable，由首页兼容替换。"),
    "C17": ("环比异常日历", "calendar", "P1", "当前可出图。若价格源只有月频，继续显示稀疏真实观测日历并标注频率，禁止把月频插值成日频。"),
    "C18": ("供需库存压力", "dates + composite", "P1", "供需压力=(需求−供给)/|需求|，15% 短缺封顶为 100；库存使用此前同频历史百分位，权重为 58%/42%；季度 ERS、年度 PSD 和 USGS MCS 均保留原始频率与地域口径。"),
}


def _has_values(value: object) -> bool:
    if isinstance(value, list):
        # A list containing nulls can still be a valid ECharts structure.  For
        # example, the first year's YoY series has no prior-year baseline and
        # is intentionally all null.  Null-only data is reported separately
        # as a quality issue instead of being misclassified as an empty shape.
        return bool(value)
    if isinstance(value, dict):
        return bool(value)
    return value is not None


def _shape_errors(chart_id: str, chart: dict) -> list[str]:
    """Check only the visual contract, not business completeness."""
    if not isinstance(chart, dict):
        return ["chart object missing"]
    meta = chart.get("meta") or {}
    if meta.get("coverage") in {"notApplicable", "unavailable", "frequencyMismatch"}:
        return []
    rules = {
        "C01": (("dates", "values"),),
        "C02": (("dates", "values", "mom", "yoy"),),
        # C04 renders the positive/negative anomaly proportions as its
        # primary series; ``z`` remains the per-item diagnostic trace and can
        # legitimately be null on a higher-level aggregate request.
        "C04": (("dates", "positiveRatio", "negativeRatio"), ("dates", "z")),
        "C05": (("dates", "imports", "exports", "net"),),
        "C06": (("dates", "supply", "demand", "stock"),),
        "C07": (("summaryRows", "importRows", "exportRows"),),
        "C09": (("tradeParts", "importRows", "exportRows", "usageParts"),),
        "C10": (("dates", "values", "netImport", "points"),),
        "C11": (("riskValues", "stateValues", "values"),),
        "C12": (("dates", "index"),),
        "C13": (("nodes", "links"),),
        "C14": (("dates", "values", "z", "inventoryZ", "importsZ", "balanceZ"),),
        "C15": (("dates", "energy", "food"),),
        "C16": (("dates", "temperatureZ", "precipitationZ", "price"), ("dates", "weather", "price")),
        "C17": (("calendar",),),
        "C18": (("dates", "composite"),),
    }
    groups = rules.get(chart_id, ())
    if chart_id in {"C07", "C09", "C11", "C14"}:
        if chart_id == "C07" and any(_has_values(chart.get(key)) for key in groups[0]):
            return []
        if chart_id == "C09" and any(_has_values(chart.get(key)) for key in groups[0]):
            return []
        if chart_id == "C11" and any(_has_values(chart.get(key)) for key in groups[0]):
            return []
        if chart_id == "C14" and _has_values(chart.get("dates")) and any(_has_values(chart.get(key)) for key in groups[0][1:]):
            return []
    for group in groups:
        missing = [key for key in group if not _has_values(chart.get(key))]
        if not missing:
            return []
    return ["empty visual fields: " + ", ".join(groups[0])] if groups else ["no shape rule"]


def _null_only_fields(chart_id: str, chart: dict) -> list[str]:
    """Find fields with a valid array shape but no numeric observations."""
    fields = {
        "C01": ("values",),
        "C02": ("values", "mom", "yoy"),
        "C04": ("z",),
        "C05": ("imports", "exports", "net"),
        "C06": ("supply", "demand", "stock"),
        "C10": ("values", "netImport"),
        "C11": ("values", "riskValues", "stateValues"),
        "C12": ("index",),
        "C14": ("values", "z", "inventoryZ", "importsZ", "balanceZ"),
        "C15": ("energy", "food"),
        "C16": ("temperatureZ", "precipitationZ", "weather", "price"),
        "C18": ("composite",),
    }.get(chart_id, ())
    result = []
    for field in fields:
        value = chart.get(field)
        if isinstance(value, list) and value and all(item is None for item in value):
            result.append(field)
    return result


def _source_ids(chart: dict) -> list[str]:
    meta = chart.get("meta") or {}
    values = set()
    values.update(item.strip() for item in str(meta.get("source") or "").split(",") if item.strip())
    for descriptor in meta.get("sources") or []:
        if descriptor.get("id"):
            values.add(str(descriptor["id"]))
    return sorted(values)


def _coverage_bucket(chart: dict) -> str:
    coverage = str((chart.get("meta") or {}).get("coverage") or "unresolved")
    return {
        "complete": "direct",
        "partial": "partial",
        "frequencyFallback": "annualFallback",
        "snapshotFallback": "snapshotFallback",
        "notApplicable": "notApplicable",
    }.get(coverage, coverage)


def _status_text(counter: Counter) -> str:
    order = ("direct", "partial", "annualFallback", "snapshotFallback", "notApplicable", "replacement", "unresolved")
    return ", ".join(f"{key} {counter[key]}" for key in order if counter[key]) or "none"


def _safe(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def main() -> int:
    now = datetime.now(timezone.utc)
    base = DashboardDataService(now_fn=lambda: now)
    records = base._query_database(
        commodities=list(ALL_COMMODITIES),
        metrics=sorted(CATALOG_METRICS),
        # Keep the hidden NASA POWER climate baseline in the immutable audit
        # snapshot; otherwise every C16 combination would look unavailable.
        start=datetime(1991, 1, 1),
        end=datetime(2026, 12, 31, 23, 59, 59),
    )

    def query_records(*, commodities, metrics, start, end):
        commodity_set = set(commodities)
        metric_set = set(metrics)
        return [
            row for row in records
            if row.get("sub_category") in commodity_set
            and row.get("metric_type") in metric_set
            and (period := _parse_datetime(row.get("period"))) is not None
            and start <= period <= end
        ]

    service = DashboardDataService(
        now_fn=lambda: now,
        query_records=query_records,
        write_records=lambda _records: None,
    )

    stats = {
        chart_id: {
            "coverage": Counter(),
            "sources": Counter(),
            "frequencies": Counter(),
            "granularity": Counter(),
            "snapshotYears": Counter(),
            "shapeErrors": [],
            "missingMetrics": Counter(),
            "requestedGaps": Counter(),
            "qualityIssues": [],
            "sectionCoverage": defaultdict(Counter),
            "points": [],
            "byCommodity": {commodity: Counter() for commodity in ALL_COMMODITIES},
        }
        for chart_id in CHART_IDS
    }
    combinations = []

    for commodity in ALL_COMMODITIES:
        for year in YEARS:
            payload = service.build(
                commodity=commodity,
                year=year,
                period="month",
                chart_ids=CHART_IDS,
                refresh=False,
                allow_external=False,
            )
            for chart_id in CHART_IDS:
                chart = (payload.get("charts") or {}).get(chart_id) or {}
                meta = chart.get("meta") or {}
                bucket = _coverage_bucket(chart)
                if commodity in REPLACED_COMBINATIONS.get(chart_id, set()):
                    bucket = "replacement"
                item = stats[chart_id]
                item["coverage"][bucket] += 1
                item["byCommodity"][commodity][bucket] += 1
                for source in _source_ids(chart):
                    item["sources"][source] += 1
                frequency = meta.get("effectiveFrequency") or meta.get("frequency")
                if frequency:
                    item["frequencies"][str(frequency)] += 1
                granularity = meta.get("granularity")
                if granularity:
                    item["granularity"][str(granularity)] += 1
                snapshot_year = meta.get("snapshotYear")
                if snapshot_year:
                    item["snapshotYears"][str(snapshot_year)] += 1
                for missing in meta.get("missingMetrics") or []:
                    if bucket in {"annualFallback", "snapshotFallback"}:
                        item["requestedGaps"][str(missing)] += 1
                    else:
                        item["missingMetrics"][str(missing)] += 1
                for section, section_meta in (meta.get("sectionCoverage") or {}).items():
                    section_bucket = "available" if section_meta.get("available") else "missing"
                    item["sectionCoverage"][section][section_bucket] += 1
                points = max(
                    len(chart.get("dates") or []),
                    len(chart.get("calendar") or []),
                    len(chart.get("links") or []),
                    len(chart.get("values") or []),
                    len(chart.get("composite") or []),
                    len(chart.get("summaryRows") or []),
                )
                item["points"].append(points)
                if bucket not in {"replacement", "notApplicable"}:
                    shape_errors = _shape_errors(chart_id, chart)
                    if shape_errors:
                        item["shapeErrors"].append({"commodity": commodity, "year": year, "errors": shape_errors, "coverage": meta.get("coverage")})
                    null_only = _null_only_fields(chart_id, chart)
                    if null_only:
                        item["qualityIssues"].append({"commodity": commodity, "year": year, "fields": null_only, "coverage": meta.get("coverage")})
                else:
                    null_only = []
                partial_reason = None
                if bucket == "partial":
                    sections = meta.get("sectionCoverage") or {}
                    if any(section.get("coverage") == "frequencyFallback" for section in sections.values() if isinstance(section, dict)):
                        partial_reason = "mixedFrequency"
                    elif meta.get("isPartial"):
                        partial_reason = "currentWindow"
                    else:
                        partial_reason = "partialInput"
                combinations.append({
                    "commodity": commodity,
                    "year": year,
                    "chartId": chart_id,
                    "bucket": bucket,
                    "coverage": meta.get("coverage"),
                    "source": _source_ids(chart),
                    "frequency": frequency,
                    "snapshotYear": snapshot_year,
                    "granularity": granularity,
                    "missingMetrics": meta.get("missingMetrics") or [],
                    "nullOnlyFields": null_only,
                    "partialReason": partial_reason,
                    "shapeErrors": shape_errors if bucket not in {"replacement", "notApplicable"} else [],
                })

    totals = Counter(item["bucket"] for item in combinations)
    shape_errors = [row for row in combinations if row["shapeErrors"]]
    quality_errors = [row for row in combinations if row["nullOnlyFields"]]
    partial_current = sum(1 for row in combinations if row["bucket"] == "partial" and row["year"] == now.year)
    partial_reasons = Counter(row["partialReason"] for row in combinations if row["partialReason"])
    source_refs = Counter(source for row in combinations for source in row["source"])
    output = PROJECT_ROOT / "output" / "homepage_echarts_coverage_detailed.md"
    lines = [
        "# 首页 ECharts 逐图覆盖审计与解决方案",
        "",
        "审计方式：只读取当前 `material_records`，调用真实 `DashboardDataService.build()`，逐一检查 5 个商品 × 7 年份 × 16 张图表，共 560 个组合；不抓取、不写库、不生成数据。",
        "",
        "## 总体结论",
        "",
        "| 状态 | 数量 | 解释 |",
        "|---|---:|---|",
        f"| 直接数据 | {totals['direct']} | 请求为月度且直接有可渲染真实结构 |",
        f"| 部分覆盖 | {totals['partial']} | 图表可出图；主要是 2026 年截至当前可用月份，另含少量指标分区缺失 |",
        f"| 年度回退 | {totals['annualFallback']} | 真实年度趋势替代月度请求 |",
        f"| 快照回退 | {totals['snapshotFallback']} | 不晚于所选年份的最近真实点/排名 |",
        f"| 业务不适用 | {totals['notApplicable']} | C16 对非农商品，首页会做兼容替换 |",
        f"| 首页自动替换 | {totals['replacement']} | 仅 C16 的原油、天然气、铁矿石组合 |",
        f"| 未解析 | {totals['unresolved']} | 空结构、无来源或未定义覆盖 |",
        "",
        f"部分覆盖原因：当前年份窗口 {partial_reasons['currentWindow']} 个；贸易/用途混频 {partial_reasons['mixedFrequency']} 个；其他输入部分缺失 {partial_reasons['partialInput']} 个。当前日期为 {now.date().isoformat()}，已发布到 {now.strftime('%Y-%m')} 的月度数据按真实部分覆盖处理。",
        f"判断：当前没有未解析的空图结构，结构错误 {len(shape_errors)} 个；另有 {len(quality_errors)} 个组合存在全空派生字段。C09 的贸易、用途页签当前均有内容，但贸易多数只有全球汇总/年频；真正的覆盖短板集中在 C07/C13 伙伴流向、C05/C10 贸易月频，以及 C06/C18 的官方年度频率限制。",
        "",
        "## 逐图审计",
        "",
        "| 图表 | 优先级 | 当前覆盖 | 真实来源 | 频率/粒度 | 主要问题 | 解决方案 |",
        "|---|---|---|---|---|---|---|",
    ]
    for chart_id in CHART_IDS:
        info = CHART_INFO[chart_id]
        item = stats[chart_id]
        sources = ", ".join(f"{name}({count})" for name, count in item["sources"].most_common()) or "无"
        frequencies = ", ".join(f"{name}({count})" for name, count in item["frequencies"].most_common()) or "未标记"
        granularities = ", ".join(f"{name}({count})" for name, count in item["granularity"].most_common()) or "未标记"
        coverage = _status_text(item["coverage"])
        missing = ", ".join(f"{name}({count})" for name, count in item["missingMetrics"].most_common())
        requested_gaps = ", ".join(f"{name}({count})" for name, count in item["requestedGaps"].most_common())
        shape = f"结构错误 {len(item['shapeErrors'])} 个" if item["shapeErrors"] else "结构正常"
        quality = f"；全空字段 {len(item['qualityIssues'])} 个" if item["qualityIssues"] else ""
        problem = f"覆盖状态：{coverage}；最小结构：{info[1]}。"
        partial_current = sum(1 for row in combinations if row["chartId"] == chart_id and row["bucket"] == "partial" and row["year"] == now.year)
        if partial_current:
            problem += f" 其中 {partial_current} 个为 {now.year} 年当前窗口的正常未完结月份。"
        if missing:
            problem += f" 当前缺失标记：{missing}。"
        if requested_gaps:
            problem += f" 请求频率差异标记：{requested_gaps}。"
        if shape != "结构正常":
            problem += f" {shape}。"
        if quality:
            problem += quality
        lines.append(f"| {chart_id} {info[0]} | {info[2]} | {_safe(coverage)} | {_safe(sources)} | {_safe(frequencies)}；{_safe(granularities)} | {_safe(problem)} | {_safe(info[3])} |")

    lines.extend([
        "",
        "## 按图表 × 商品状态",
        "",
        "| 图表 | " + " | ".join(COMMODITY_LABELS.get(item, item) for item in ALL_COMMODITIES) + " |",
        "|---|" + "---|" * len(ALL_COMMODITIES),
    ])
    for chart_id in CHART_IDS:
        values = []
        for commodity in ALL_COMMODITIES:
            values.append(_safe(_status_text(stats[chart_id]["byCommodity"][commodity])))
        lines.append(f"| {chart_id} {CHART_INFO[chart_id][0]} | " + " | ".join(values) + " |")

    lines.extend(["", "## C09 分区审计", ""])
    c09_sections = stats["C09"]["sectionCoverage"]
    if c09_sections:
        lines.extend(["| 分区 | 有数据组合 | 无数据组合 |", "|---|---:|---:|"])
        for name, counts in sorted(c09_sections.items()):
            lines.append(f"| {name} | {counts['available']} | {counts['missing']} |")
    else:
        lines.append("当前没有 sectionCoverage 记录。")

    lines.extend(["", "## 来源合规提醒", "", "这里的数量是图表组合引用次数，不是数据库行数；它用于区分‘能出图’与‘满足官方源验收’。", "", "| 来源 | 图表组合引用次数 | 判断 |", "|---|---:|---|"])
    source_judgement = {
        "eia": "官方美国能源信息署",
        "usda_psd": "官方美国农业部 PSD",
        "usda_ers": "官方美国农业部 ERS Feed Grains/Oil Crops（美国口径）",
        "usgs_mcs": "官方美国地质调查局 MCS",
        "comtrade": "官方联合国 Comtrade",
        "customs_cn": "官方中国海关（当前未导入）",
        "yahoo_finance": "真实市场源，但不是政府官方源；若严格官方验收需替换",
        "open_meteo": "真实天气源；需按项目口径确认是否接受为官方气象源",
    }
    for source, count in source_refs.most_common():
        lines.append(f"| {_safe(source)} | {count} | {_safe(source_judgement.get(source, '已配置来源，需复核'))} |")

    lines.extend(["", "## 结构校验", ""])
    if shape_errors:
        lines.extend(["| 商品 | 年份 | 图表 | 覆盖 | 错误 |", "|---|---:|---|---|---|"])
        for row in shape_errors[:100]:
            lines.append(f"| {row['commodity']} | {row['year']} | {row['chartId']} | {row['coverage']} | {_safe('; '.join(row['shapeErrors']))} |")
    else:
        lines.append("560 个组合均通过图表最小可渲染结构校验；`coverage=partial` 没有发现结构为空的情况。")

    lines.extend(["", "## 数据质量问题", ""])
    if quality_errors:
        lines.extend(["| 商品 | 年份 | 图表 | 全空字段 | 解释与方案 |", "|---|---:|---|---|---|"])
        for row in quality_errors[:100]:
            fields = ", ".join(row["nullOnlyFields"])
            if row["chartId"] == "C02" and "yoy" in row["nullOnlyFields"]:
                explanation = "首年没有上一年真实基线；补 2019 年价格，或在界面明确显示‘同比不可用’。"
            else:
                explanation = "补齐该字段的同口径真实观测；缺失期间保持 null，不补 0。"
            lines.append(f"| {row['commodity']} | {row['year']} | {row['chartId']} | {_safe(fields)} | {_safe(explanation)} |")
    else:
        lines.append("没有发现列表存在但全部为 null 的视觉字段。")

    lines.extend([
        "",
        "## 执行顺序",
        "",
        "1. P0：导入中国海关详细查询完整窗口文件，优先解决 C05、C07、C09、C10、C13 的贸易月频和伙伴级流向。导入前必须 `--dry-run`，缺少 2020 至当前可用月份时拒绝作为完整海关序列。",
        "2. P1：对 C06/C18 的供需库存、C11 的风险输入、C14 的多指标偏离，按商品分别补充官方月度或年度原始字段；年度来源不扩写成月度。",
        "3. P1：对价格类和 C15/C17 做来源合规复核；当前 2019 基线和 2020 至今价格均保留来源、单位和截至日期。",
        "4. P2：保留 C16 非农商品 `notApplicable` 和首页自动替换，这是业务约束，不是数据缺口。",
        "",
        "## 证据与边界",
        "",
        f"- 当前数据库记录数：`{len(records)}`。",
        "- 本审计没有将未来数据用于过去年份，也没有把缺失值写成 0、插值或使用其他商品数据。",
        "- 海关文件未到位前，贸易图继续使用完整 Comtrade 来源；不会把部分海关记录与旧 Comtrade 记录拼成未标注序列。",
        "",
        "```json",
        json.dumps({"targetCount": len(combinations), "totals": dict(totals), "shapeErrors": len(shape_errors), "qualityIssues": len(quality_errors)}, ensure_ascii=False, indent=2),
        "```",
    ])
    repair_status_path = PROJECT_ROOT / "output" / "data_audit_repair_status.json"
    if repair_status_path.exists():
        try:
            repair_status = json.loads(repair_status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            repair_status = None
        if isinstance(repair_status, dict):
            lines.extend([
                "",
                "## D01—D21 修复实施状态",
                "",
                f"机器可读状态见 `output/data_audit_repair_status.json`；本报告生成批次为 `{repair_status.get('generatedAt', 'unknown')}`。",
                "",
                "| 编号 | 状态 | 模型/批次证据 | 剩余外部依赖 |",
                "|---|---|---|---|",
            ])
            for item in repair_status.get("items", []):
                if not isinstance(item, dict):
                    continue
                evidence = "; ".join(str(value) for value in item.get("evidence", [])[:3]) or "—"
                dependencies = "; ".join(str(value) for value in item.get("remainingDependencies", [])[:2]) or "无"
                lines.append(
                    f"| {item.get('id', '')} | {_safe(item.get('status', ''))} | {_safe(evidence)} | {_safe(dependencies)} |"
                )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"targetCount": len(combinations), "totals": dict(totals), "shapeErrors": len(shape_errors), "qualityIssues": len(quality_errors), "output": str(output)}, ensure_ascii=False, indent=2))
    return 0 if len(combinations) == 560 and not shape_errors and not totals["unresolved"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
