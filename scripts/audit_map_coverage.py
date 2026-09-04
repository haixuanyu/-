"""Read-only audit for the homepage map request matrix.

The map contract has eight business layers (trade-route, price,
supply-demand, inventory, production, risk, weather and label).  This audit
executes every commodity/year/layer combination against the same database
projection used by the API, records explicit empty/disabled reasons, and
fails only for request/contract errors.  It never invokes an upstream
adapter, writes database rows, or turns a missing layer into a zero-valued
observation.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from server.map_data import MAP_LAYER_CATALOG, MapDataService  # noqa: E402


COMMODITIES = ("crude_oil", "soybean", "corn", "iron_ore", "natural_gas")
YEARS = tuple(range(2020, 2027))
LAYER_IDS = tuple(
    item["id"]
    for item in MAP_LAYER_CATALOG
    if item["id"] not in {"base"}
)


def _finite_coordinate(value: object, lower: float, upper: float) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and lower <= number <= upper


def _warning_codes(payload: dict) -> list[str]:
    details = payload.get("warningDetails") or []
    codes = []
    for item in details:
        if isinstance(item, dict) and item.get("code"):
            codes.append(str(item["code"]))
    return sorted(set(codes))


def _empty_reason(payload: dict) -> str:
    disabled_reason = payload.get("disabledReason")
    if disabled_reason:
        return str(disabled_reason)
    codes = _warning_codes(payload)
    if codes:
        return ",".join(codes)
    return "no_items"


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[rank], 2)


def _item_has_valid_coordinates(item: dict, layer_id: str) -> bool:
    """Validate the coordinate shape used by each map representation.

    Point and country-aggregate route records expose a top-level ``lon`` /
    ``lat`` pair.  The official natural-gas network is intentionally a
    multi-point line and exposes its geometry in ``path`` instead; treating
    that representation as a point would report every valid pipeline as a
    false coordinate error.
    """
    if layer_id == "trade-route" and item.get("entityType") == "pipeline":
        path = item.get("path")
        if not isinstance(path, list) or len(path) < 2:
            return False
        return all(
            isinstance(node, dict)
            and _finite_coordinate(node.get("lon", node.get("longitude")), -180, 180)
            and _finite_coordinate(node.get("lat", node.get("latitude")), -90, 90)
            for node in path
        )
    return (
        _finite_coordinate(item.get("lon"), -180, 180)
        and _finite_coordinate(item.get("lat"), -90, 90)
    )


def _record_summary(commodity: str, year: int, layer_id: str, payload: dict) -> dict:
    items = payload.get("items") or []
    coordinate_errors = []
    non_finite_values = []
    units = set()
    sources = set()
    source_ids = set(payload.get("sourceRecordIds") or [])
    for item in items:
        if not _item_has_valid_coordinates(item, layer_id):
            coordinate_errors.append(str(item.get("recordId") or item.get("id") or "unknown"))
        if item.get("value") is not None:
            try:
                if not math.isfinite(float(item["value"])):
                    non_finite_values.append(str(item.get("recordId") or item.get("id") or "unknown"))
            except (TypeError, ValueError):
                non_finite_values.append(str(item.get("recordId") or item.get("id") or "unknown"))
        if item.get("unit"):
            units.add(str(item["unit"]))
        if item.get("source"):
            sources.add(str(item["source"]))
        source_ids.update(str(value) for value in item.get("sourceRecordIds") or [])

    status = str(payload.get("status") or payload.get("availability") or "unknown")
    warning_codes = _warning_codes(payload)
    warnings = [str(value) for value in payload.get("warnings") or []]
    row = {
        "commodity": commodity,
        "year": year,
        "layerId": layer_id,
        "status": status,
        "availability": payload.get("availability"),
        "disabledReason": payload.get("disabledReason"),
        "itemCount": len(items),
        "sourceRecordCount": len(source_ids),
        "sourceRecordIds": sorted(source_ids)[:200],
        "updatedAt": payload.get("updatedAt"),
        "provider": payload.get("provider"),
        "detailLevel": payload.get("detailLevel"),
        "representation": payload.get("representation"),
        "selectedMetric": payload.get("selectedMetric"),
        "legend": payload.get("legend"),
        "countryAggregate": payload.get("countryAggregate"),
        "detailAvailable": payload.get("detailAvailable"),
        "coordinateBasis": payload.get("coordinateBasis"),
        "warningCodes": warning_codes,
        "warnings": warnings,
        "units": sorted(units),
        "sources": sorted(sources),
        "coordinateErrors": coordinate_errors,
        "nonFiniteValues": non_finite_values,
    }
    if status in {"empty", "disabled", "unavailable"}:
        row["emptyReason"] = _empty_reason(payload)
    return row


def _contract_issues(row: dict) -> list[dict]:
    issues = []
    commodity = row["commodity"]
    year = row["year"]
    layer_id = row["layerId"]
    if row["coordinateErrors"]:
        issues.append({"code": "INVALID_ITEM_COORDINATES", "message": "返回项含无效经纬度"})
    if row["nonFiniteValues"]:
        issues.append({"code": "NON_FINITE_VALUE", "message": "返回项含非有限数值"})
    if layer_id == "production" and row["status"] in {"empty", "disabled"}:
        if row.get("disabledReason") != "no_geocoded_production_nodes":
            issues.append({"code": "UNEXPLAINED_PRODUCTION_EMPTY", "message": "生产层空结果未带 no_geocoded_production_nodes"})
    if layer_id == "trade-route" and commodity == "natural_gas":
        # The current service uses an official multi-point pipeline reference
        # (schematic_pipeline).  Keep the older country-aggregate fallback
        # contract valid as well, because a database-backed deployment may
        # still return that representation when the reference is unavailable.
        pipeline_contract = (
            row.get("representation") == "pipeline_network"
            and row.get("detailAvailable") is True
            and row.get("detailLevel") == "schematic_pipeline"
        )
        aggregate_contract = (
            row.get("countryAggregate") is True
            and row.get("detailAvailable") is False
            and row.get("detailLevel") == "country_aggregate"
        )
        if not pipeline_contract and not aggregate_contract:
            issues.append({"code": "NATURAL_GAS_DETAIL_CONTRACT", "message": "天然气贸易层未明确管网示意或国家级汇总表示"})
    if layer_id == "weather":
        if row.get("selectedMetric") != "temperature":
            issues.append({"code": "WEATHER_METRIC_CONTEXT", "message": "默认气象审计请求未返回 temperature"})
        legend = row.get("legend") or {}
        if legend.get("unit") != "°C":
            issues.append({"code": "WEATHER_LEGEND_UNIT", "message": "温度地图图例单位不是 °C"})
    return [
        {"commodity": commodity, "year": year, "layerId": layer_id, **issue}
        for issue in issues
    ]


def _run_audit() -> dict:
    service = MapDataService()
    rows = []
    errors = []
    request_durations = []
    started = perf_counter()
    for commodity in COMMODITIES:
        for year in YEARS:
            for layer_id in LAYER_IDS:
                request_started = perf_counter()
                try:
                    payload = service.get_layer(
                        layer_id,
                        commodity=commodity,
                        year=year,
                        measure="quantity",
                        weather_metric="temperature",
                    )
                    row = _record_summary(commodity, year, layer_id, payload)
                    elapsed_ms = round((perf_counter() - request_started) * 1000, 2)
                    row["elapsedMs"] = elapsed_ms
                    request_durations.append(elapsed_ms)
                    rows.append(row)
                    errors.extend(_contract_issues(row))
                except Exception as exc:  # pragma: no cover - live DB/provider dependent
                    elapsed_ms = round((perf_counter() - request_started) * 1000, 2)
                    request_durations.append(elapsed_ms)
                    errors.append({
                        "commodity": commodity,
                        "year": year,
                        "layerId": layer_id,
                        "code": "API_ERROR",
                        "message": f"{type(exc).__name__}: {exc}",
                        "elapsedMs": elapsed_ms,
                    })

    status_counts = Counter(row["status"] for row in rows)
    layer_summary = {}
    warning_counts = Counter()
    empty_reason_counts = Counter()
    for layer_id in LAYER_IDS:
        layer_rows = [row for row in rows if row["layerId"] == layer_id]
        layer_status = Counter(row["status"] for row in layer_rows)
        layer_warnings = Counter(code for row in layer_rows for code in row["warningCodes"])
        layer_empty = Counter(row.get("emptyReason") for row in layer_rows if row.get("emptyReason"))
        warning_counts.update(layer_warnings)
        empty_reason_counts.update(layer_empty)
        layer_summary[layer_id] = {
            "requestCount": len(layer_rows),
            "statusCounts": dict(sorted(layer_status.items())),
            "warningCounts": dict(sorted(layer_warnings.items())),
            "emptyReasonCounts": dict(sorted(layer_empty.items())),
            "itemCount": sum(row["itemCount"] for row in layer_rows),
        }

    return {
        "reportVersion": "map-coverage-audit-v1",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "readOnly": True,
        "scope": {
            "commodities": list(COMMODITIES),
            "years": list(YEARS),
            "layers": list(LAYER_IDS),
            "weatherMetric": "temperature",
        },
        "targetCount": len(COMMODITIES) * len(YEARS) * len(LAYER_IDS),
        "resultCount": len(rows),
        "apiErrorCount": sum(1 for issue in errors if issue.get("code") == "API_ERROR"),
        "contractIssueCount": len(errors),
        "statusCounts": dict(sorted(status_counts.items())),
        "warningCounts": dict(sorted(warning_counts.items())),
        "emptyReasonCounts": dict(sorted(empty_reason_counts.items())),
        "layerSummary": layer_summary,
        "requestP95Ms": _p95(request_durations),
        "elapsedSeconds": round(perf_counter() - started, 3),
        "pass": len(rows) == len(COMMODITIES) * len(YEARS) * len(LAYER_IDS) and not errors,
        "issues": errors,
        "requests": rows,
    }


def _write_markdown(report: dict, path: Path) -> None:
    scope = report["scope"]
    lines = [
        "# 地图数据层覆盖审计",
        "",
        "审计方式：只读取当前数据库投影，逐一执行 5 个商品 × 7 个年份 × 8 个业务数据层，共 280 个请求；不抓取、不写库、不用缺失值替代真实记录。默认天气指标为 temperature。",
        "",
        "## 总览",
        "",
        f"- 结果：`{report['resultCount']}/{report['targetCount']}` 个请求完成；API 错误 `{report['apiErrorCount']}`；契约问题 `{report['contractIssueCount']}`；通过：`{report['pass']}`。",
        f"- 请求耗时 p95：`{report['requestP95Ms']} ms`（包含成功和错误请求，用于与接口基线比较）。",
        f"- 状态分布：`{json.dumps(report['statusCounts'], ensure_ascii=False, sort_keys=True)}`。",
        f"- 空/禁用原因：`{json.dumps(report['emptyReasonCounts'], ensure_ascii=False, sort_keys=True)}`。",
        f"- 结构化 warning：`{json.dumps(report['warningCounts'], ensure_ascii=False, sort_keys=True)}`。",
        "",
        "## 按图层",
        "",
        "| 图层 | 请求数 | 状态 | 空/禁用原因 | warning | 返回项数 |",
        "|---|---:|---|---|---|---:|",
    ]
    for layer_id, summary in report["layerSummary"].items():
        lines.append(
            f"| {layer_id} | {summary['requestCount']} | "
            f"{json.dumps(summary['statusCounts'], ensure_ascii=False, sort_keys=True)} | "
            f"{json.dumps(summary['emptyReasonCounts'], ensure_ascii=False, sort_keys=True)} | "
            f"{json.dumps(summary['warningCounts'], ensure_ascii=False, sort_keys=True)} | "
            f"{summary['itemCount']} |"
        )
    lines.extend(["", "## 未通过项", ""])
    if report["issues"]:
        lines.extend([
            "| 商品 | 年份 | 图层 | 代码 | 说明 |",
            "|---|---:|---|---|---|",
        ])
        for issue in report["issues"]:
            lines.append(
                f"| {issue.get('commodity', '')} | {issue.get('year', '')} | "
                f"{issue.get('layerId', '')} | {issue.get('code', '')} | "
                f"{str(issue.get('message', '')).replace('|', '\\|')} |"
            )
    else:
        lines.append("280 个地图请求均返回可审计状态；生产层缺口按 `no_geocoded_production_nodes` 明确禁用，未计为 API 错误。")
    lines.extend([
        "",
        "## 约束",
        "",
        "- 生产层没有真实经纬度节点时必须禁用；不得以国家或省份中心生成生产点。",
        "- 天然气贸易层必须明确表示方式：官方 `pipeline_network`/`schematic_pipeline` 管网示意，或回退时的国家级汇总 `countryAggregate=true`/`detailAvailable=false`。",
        "- GDACS、天气指标和逐层 warning 以 API 返回的结构化字段为准；空结果不是零值。",
        "",
        "```json",
        json.dumps({
            "targetCount": report["targetCount"],
            "resultCount": report["resultCount"],
            "apiErrorCount": report["apiErrorCount"],
            "contractIssueCount": report["contractIssueCount"],
            "statusCounts": report["statusCounts"],
            "emptyReasonCounts": report["emptyReasonCounts"],
            "pass": report["pass"],
        }, ensure_ascii=False, indent=2),
        "```",
    ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "output" / "map_coverage_audit.json")
    parser.add_argument("--markdown", type=Path, default=PROJECT_ROOT / "output" / "map_coverage_audit.md")
    args = parser.parse_args()
    report = _run_audit()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_markdown(report, args.markdown)
    print(json.dumps({
        "targetCount": report["targetCount"],
        "resultCount": report["resultCount"],
        "apiErrorCount": report["apiErrorCount"],
        "contractIssueCount": report["contractIssueCount"],
        "statusCounts": report["statusCounts"],
        "emptyReasonCounts": report["emptyReasonCounts"],
        "pass": report["pass"],
        "output": str(args.output),
        "markdown": str(args.markdown),
    }, ensure_ascii=False, indent=2))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
