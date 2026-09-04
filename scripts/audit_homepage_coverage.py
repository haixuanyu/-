"""Read-only coverage audit for the homepage ECharts matrix.

The audit evaluates the five production commodities, every year exposed by
the homepage, and all sixteen configurable charts.  It deliberately loads a
single immutable database snapshot and never invokes external adapters or
writes records.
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
    DashboardDataService,
    _parse_datetime,
)


YEARS = tuple(range(2020, 2027))
REPLACED_COMBINATIONS = {
    "C16": {"crude_oil", "iron_ore", "natural_gas"},
}
GLOBAL_FOCUS_FIELDS = {
    "C04": "selectedZ",
    "C12": "selectedCommodityIndex",
    "C15": "selectedCommodityIndex",
}


def _filter_contract_errors(chart_id: str, chart: dict, commodity: str, year: int, period: str) -> list[str]:
    meta = chart.get("meta") or {}
    errors = []
    if meta.get("requestedCommodity") != commodity or meta.get("requestedYear") != year or meta.get("requestedPeriod") != period:
        errors.append("request_context_mismatch")
    if meta.get("coverage") == "snapshotFallback" and not (meta.get("snapshotYear") is not None and meta.get("latestAvailableDate")):
        errors.append("unlabelled_snapshot_fallback")
    focus_field = GLOBAL_FOCUS_FIELDS.get(chart_id)
    if focus_field and len(chart.get(focus_field) or []) != len(chart.get("dates") or []):
        errors.append(f"{focus_field}_alignment")
    if chart_id in {"C02", "C14"}:
        ids = {str(row.get("id")) for row in chart.get("categoryRows") or []}
        excluded = {str(value) for value in meta.get("excludedCategories") or []}
        if commodity not in ids | excluded:
            errors.append("selected_category_unaccounted")
    if chart_id == "C13":
        centers = [node for node in chart.get("nodes") or [] if int(node.get("depth") or 0) == 1]
        if centers and centers[0].get("commodity") != commodity:
            errors.append("commodity_center_mismatch")
    return errors


def _classify(chart: dict) -> str:
    coverage = str((chart.get("meta") or {}).get("coverage") or "")
    if coverage == "frequencyFallback":
        return "annualFallback"
    if coverage == "snapshotFallback":
        return "snapshotFallback"
    if coverage in {"complete", "partial"}:
        return "direct"
    return "unresolved"


def _write_markdown(result: dict, path: Path) -> None:
    totals = result.get("totals") or {}
    lines = [
        "# 首页 ECharts 官方数据覆盖审计",
        "",
        "审计范围：`/screen` 月度、季度、年度请求，5 个正式商品、2020–2026、16 张图表，共 `1680` 个商品—年份—粒度—图表组合。",
        "数据只读取 `material_records`，不抓取、不写库；`annualFallback` 和 `snapshotFallback` 保留真实年份、来源和截至日期。",
        "",
        "## 总览",
        "",
        "| 直接数据 | 年度回退 | 快照回退 | 自动替换 | 未解析 | 合计 |",
        "|---:|---:|---:|---:|---:|---:|",
        f"| {totals.get('direct', 0)} | {totals.get('annualFallback', 0)} | {totals.get('snapshotFallback', 0)} | {totals.get('replacement', 0)} | {totals.get('unresolved', 0)} | {result.get('targetCount', 0)} |",
        "",
        "## 按图表",
        "",
        "| 图表 | 直接数据 | 年度回退 | 快照回退 | 自动替换 | 未解析 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for chart_id in CHART_IDS:
        counts = result.get("byChart", {}).get(chart_id, {})
        lines.append(
            f"| {chart_id} | {counts.get('direct', 0)} | {counts.get('annualFallback', 0)} | {counts.get('snapshotFallback', 0)} | {counts.get('replacement', 0)} | {counts.get('unresolved', 0)} |"
        )
    lines.extend(["", "## 按商品", "", "| 商品 | 直接数据 | 年度回退 | 快照回退 | 自动替换 | 未解析 |", "|---|---:|---:|---:|---:|---:|"])
    for commodity, counts in sorted((result.get("byCommodity") or {}).items()):
        lines.append(
            f"| {commodity} | {counts.get('direct', 0)} | {counts.get('annualFallback', 0)} | {counts.get('snapshotFallback', 0)} | {counts.get('replacement', 0)} | {counts.get('unresolved', 0)} |"
        )
    unresolved = result.get("unresolved") or []
    lines.extend(["", "## 结论", "", "- 自动替换仅保留 C16 对原油、天然气、铁矿石的业务不适用组合；C06/C11/C18 铁矿石使用 USGS MCS 美国口径年度数据。", "- 海关详细月度贸易文件尚未由管理员放入 manifest 时，贸易图继续使用完整的 Comtrade 来源，不与部分海关记录拼接。", f"- 当前数据库真实记录数：`{result.get('recordCount', 0)}`。"])
    if unresolved:
        lines.extend(["", "## 未解析组合", "", "```json", json.dumps(unresolved, ensure_ascii=False, indent=2), "```"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    now = datetime.now(timezone.utc)
    source = DashboardDataService(now_fn=lambda: now)
    records = source._query_database(
        commodities=list(ALL_COMMODITIES),
        metrics=sorted(CATALOG_METRICS),
        # C16 needs the complete 1991—2020 climate baseline even when the
        # visible homepage window starts in 2020.
        start=datetime(1991, 1, 1),
        end=datetime(2026, 12, 31, 23, 59, 59),
    )

    def query_records(*, commodities, metrics, start, end):
        commodity_set = set(commodities)
        metric_set = set(metrics)
        return [
            row
            for row in records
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
    by_commodity: dict[str, Counter] = defaultdict(Counter)
    by_chart: dict[str, Counter] = defaultdict(Counter)
    unresolved = []

    periods = ("month", "quarter", "year")
    for commodity in ALL_COMMODITIES:
        for year in YEARS:
            for period in periods:
                payload = service.build(
                    commodity=commodity,
                    year=year,
                    period=period,
                    chart_ids=CHART_IDS,
                    refresh=False,
                    allow_external=False,
                )
                for chart_id in CHART_IDS:
                    chart = (payload.get("charts") or {}).get(chart_id) or {}
                    meta = chart.get("meta") or {}
                    contract_errors = _filter_contract_errors(chart_id, chart, commodity, year, period)
                    if commodity in REPLACED_COMBINATIONS.get(chart_id, set()):
                        bucket = "replacement"
                    else:
                        bucket = _classify(chart) if not contract_errors else "unresolved"
                        if bucket == "unresolved":
                            unresolved.append({
                                "commodity": commodity,
                                "year": year,
                                "period": period,
                                "chartId": chart_id,
                                "coverage": meta.get("coverage"),
                                "missingMetrics": meta.get("missingMetrics") or [],
                                "contractErrors": contract_errors,
                            })
                    by_commodity[commodity][bucket] += 1
                    by_chart[chart_id][bucket] += 1

    totals = Counter()
    for counts in by_commodity.values():
        totals.update(counts)
    result = {
        "recordCount": len(records),
        "targetCount": len(ALL_COMMODITIES) * len(YEARS) * len(periods) * len(CHART_IDS),
        "totals": dict(totals),
        "byCommodity": {key: dict(value) for key, value in by_commodity.items()},
        "byChart": {key: dict(value) for key, value in by_chart.items()},
        "unresolved": unresolved,
    }
    _write_markdown(result, PROJECT_ROOT / "output" / "homepage_echarts_coverage.md")
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["targetCount"] == 1680 and not unresolved else 1


if __name__ == "__main__":
    raise SystemExit(main())
