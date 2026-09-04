"""Country-level read model assembled from the existing map, mineral, and news services.

The endpoint deliberately does not introduce a new persistence model.  Each
module is queried independently so a missing mineral table or a warming news
snapshot cannot turn otherwise valid trade data into a fake all-zero card.
"""

from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from typing import Any, Callable

try:
    from server.map_data import _country, _trade_country_code
except ImportError:  # pragma: no cover - supports direct script execution
    from map_data import _country, _trade_country_code

try:
    from server.news_service import NEWS_REGION_COUNTRY_CODES, resolve_news_location
except ImportError:  # pragma: no cover - supports direct script execution
    from news_service import NEWS_REGION_COUNTRY_CODES, resolve_news_location


COUNTRY_COVERAGE_WARNING = "资讯覆盖可能不完整：仅展示已明确定位到该国的资讯。"
TRADE_MEASURE_LABELS = {
    "quantity": "实物数量",
    "value": "贸易金额",
}


def _dedupe(values: list[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def normalize_country_code(value: Any) -> str:
    """Return a canonical upper-case M49/legacy-compatible country key."""
    token = str(value or "").strip()
    if not token:
        return ""
    if token.endswith(".0") and token[:-2].isdigit():
        token = token[:-2]
    try:
        normalized = _trade_country_code(token)
    except Exception:  # pragma: no cover - defensive around external aliases
        normalized = token
    normalized = str(normalized or token).strip().upper()
    return normalized.zfill(3) if normalized.isdigit() else normalized


def resolve_country_identity(country_code: Any, atlas_name: Any = None) -> dict[str, Any]:
    """Resolve M49, ISO aliases, or a Chinese/English country name."""
    raw_code = str(country_code or "").strip()
    raw_name = str(atlas_name or "").strip()
    resolved = _country(raw_code, raw_name) or _country(raw_name)
    if resolved:
        return {
            "code": normalize_country_code(resolved.get("code")),
            "name": resolved.get("name") or raw_name or raw_code,
            "atlasName": raw_name or resolved.get("name") or raw_code,
            "lon": resolved.get("lon"),
            "lat": resolved.get("lat"),
        }
    normalized = normalize_country_code(raw_code or raw_name)
    return {
        "code": normalized,
        "name": raw_name or normalized or "未知国家",
        "atlasName": raw_name or normalized or "未知国家",
        "lon": None,
        "lat": None,
    }


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _item_amount(item: dict[str, Any], measure: str) -> float | None:
    keys = (
        ("quantity", "volume", "amount", "value")
        if measure == "quantity"
        else ("tradeValue", "amount", "value")
    )
    for key in keys:
        value = _number(item.get(key))
        if value is not None:
            return value
    return None


def _flow_label(item: dict[str, Any]) -> str:
    values = item.get("flows")
    if not isinstance(values, list):
        values = [item.get("flow"), item.get("direction")]
    for value in values:
        token = str(value or "").strip().casefold()
        if token in {"imports", "import", "inbound", "进口", "入境"}:
            return "imports"
        if token in {"exports", "export", "outbound", "出口", "出境"}:
            return "exports"
    return "other"


def aggregate_trade_payload(payload: dict[str, Any], measure: str) -> dict[str, Any]:
    """Aggregate one map response without ever adding unlike units."""
    items = [item for item in (payload.get("items") or []) if isinstance(item, dict)]
    groups: dict[str, dict[str, Any]] = {}
    for item in items:
        unit = str(item.get("unit") or "unknown").strip() or "unknown"
        group = groups.setdefault(unit, {
            "measure": measure,
            "measureLabel": TRADE_MEASURE_LABELS[measure],
            "unit": unit,
            "imports": None,
            "exports": None,
            "other": None,
            "routeCount": 0,
            "routes": [],
        })
        group["routeCount"] += 1
        amount = _item_amount(item, measure)
        flow = _flow_label(item)
        if amount is not None:
            group[flow] = round(float(group[flow] or 0) + amount, 6)
        group["routes"].append({
            "name": item.get("name") or "贸易线路",
            "direction": flow,
            "amount": amount,
            "unit": unit,
            "source": item.get("source"),
            "sourceUrl": item.get("sourceUrl"),
            "recordId": item.get("recordId"),
        })

    output_groups = []
    for group in groups.values():
        routes = sorted(
            group.pop("routes"),
            key=lambda item: item.get("amount") if item.get("amount") is not None else -1,
            reverse=True,
        )
        output_groups.append({**group, "routes": routes[:6]})
    output_groups.sort(key=lambda item: (item["unit"] == "unknown", item["unit"]))
    if payload.get("status") == "unavailable":
        status = "unavailable"
    elif items:
        status = "available"
    else:
        status = "empty"
    return {
        "status": status,
        "measure": measure,
        "measureLabel": TRADE_MEASURE_LABELS[measure],
        "routeCount": len(items),
        "groups": output_groups,
        "mappingStats": payload.get("mappingStats"),
        "representation": payload.get("representation"),
        "updatedAt": payload.get("updatedAt"),
        "warnings": list(payload.get("warnings") or []),
    }


def _news_country_code(item: dict[str, Any]) -> str:
    for key in ("countryCode", "country_code", "country", "countryName", "country_name"):
        value = item.get(key)
        if value:
            normalized = normalize_country_code(value)
            if normalized:
                return normalized
    region = str(item.get("regionName") or item.get("region") or "").strip()
    mapped = NEWS_REGION_COUNTRY_CODES.get(region)
    if mapped:
        return normalize_country_code(mapped)
    text = " ".join(str(item.get(key) or "") for key in ("title", "name", "summary", "snippet", "regionName"))
    location = resolve_news_location(text)
    return normalize_country_code(location.get("countryCode")) if location and location.get("countryCode") else ""


def filter_news_for_country(items: list[dict[str, Any]], country_code: Any, limit: int = 8) -> list[dict[str, Any]]:
    """Flatten clustered news, keep only explicitly country-located articles."""
    target = normalize_country_code(country_code)
    if not target:
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cluster in items if isinstance(items, list) else []:
        if not isinstance(cluster, dict):
            continue
        members = cluster.get("members")
        members = members if isinstance(members, list) and members else [cluster]
        cluster_fallback_code = _news_country_code(cluster) if len(members) == 1 else ""
        for member in members:
            if not isinstance(member, dict):
                continue
            code = _news_country_code(member) or cluster_fallback_code
            if code != target:
                continue
            item = {**cluster, **member}
            item["countryCode"] = code
            item["lon"] = member.get("lon", member.get("longitude", cluster.get("lon", cluster.get("longitude"))))
            item["lat"] = member.get("lat", member.get("latitude", cluster.get("lat", cluster.get("latitude"))))
            key = str(item.get("id") or item.get("url") or item.get("sourceUrl") or item.get("title") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            result.append(item)
    result.sort(key=lambda item: str(item.get("publishedAt") or item.get("period") or ""), reverse=True)
    return result[:max(1, min(50, int(limit)))]


def _module_status(values: list[str]) -> str:
    normalized = [str(value or "").strip().casefold() for value in values]
    if "available" in normalized or "partial" in normalized:
        return "available"
    if "empty" in normalized:
        return "empty"
    return "unavailable"


class CountryOverviewService:
    """Build a country read model from the existing data services."""

    def __init__(
        self,
        *,
        map_service: Any,
        mineral_service: Any,
        news_reader: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.map_service = map_service
        self.mineral_service = mineral_service
        self.news_reader = news_reader

    def _trade(self, country: dict[str, Any], commodity: str, year: int) -> dict[str, Any]:
        commodity_value = str(commodity or "corn").strip() or "corn"
        measures = ["quantity", "value"]
        measure_results: list[dict[str, Any]] = []
        warnings: list[str] = []
        representation = None
        if commodity_value.casefold() in {"natural_gas", "天然气"}:
            measures = ["value"]
        for measure in measures:
            try:
                payload = self.map_service.get_layer(
                    "trade-route",
                    commodity=commodity_value,
                    year=year,
                    country=country["code"],
                    measure=measure,
                    include_unmapped=False,
                    include_route_metrics=True,
                )
                if isinstance(payload, dict):
                    representation = representation or payload.get("representation")
                    result = aggregate_trade_payload(payload, measure)
                    if payload.get("representation") == "pipeline_network":
                        result["pipelineCount"] = len(payload.get("items") or [])
                    measure_results.append(result)
                    warnings.extend(payload.get("warnings") or [])
                else:
                    measure_results.append({"status": "unavailable", "measure": measure, "groups": [], "routeCount": 0, "warnings": ["贸易接口返回格式无效"]})
            except Exception as exc:  # pragma: no cover - database dependent
                measure_results.append({
                    "status": "unavailable",
                    "measure": measure,
                    "measureLabel": TRADE_MEASURE_LABELS[measure],
                    "routeCount": 0,
                    "groups": [],
                    "warnings": [f"贸易数据暂时不可用：{type(exc).__name__}"],
                })

        measure_groups = [
            {**group, "measure": result["measure"], "measureLabel": result["measureLabel"]}
            for result in measure_results
            for group in result.get("groups") or []
        ]
        statuses = [result.get("status", "unavailable") for result in measure_results]
        if any(status == "unavailable" for status in statuses) and any(status == "available" for status in statuses):
            warnings.append("贸易数量和金额模块部分可用，已分别标注状态。")
        if any(group.get("unit") == "unknown" for group in measure_groups):
            warnings.append("部分贸易记录缺少单位，未进行跨单位汇总。")
        return {
            "status": _module_status(statuses),
            "query": {"commodity": commodity_value, "year": year, "countryCode": country["code"]},
            "representation": representation,
            "routeCount": max((int(result.get("routeCount") or 0) for result in measure_results), default=0),
            "measureStatuses": measure_results,
            "measureGroups": measure_groups,
            "warnings": _dedupe(warnings),
        }

    def _mineral_metric(self, commodity: str, year: int | None, country_code: str, metric: str) -> dict[str, Any]:
        try:
            result = self.mineral_service.summary(
                commodity=commodity,
                year=year,
                metric=metric,
                country_code=country_code,
                limit=50,
            )
            if not isinstance(result, dict):
                raise ValueError("矿产接口返回格式无效")
            query = result.get("query") or {}
            groups = result.get("groups") if isinstance(result.get("groups"), list) else []
            return {
                "status": result.get("status") if result.get("status") in {"available", "empty", "unavailable"} else "empty" if not groups else "available",
                "year": query.get("year"),
                "groups": groups,
                "items": result.get("items") if isinstance(result.get("items"), list) else [],
                "recordCount": sum(int(group.get("recordCount") or 0) for group in groups if isinstance(group, dict)),
                "warnings": list(result.get("warnings") or []),
            }
        except Exception as exc:  # pragma: no cover - database dependent
            return {
                "status": "unavailable",
                "year": year,
                "groups": [],
                "items": [],
                "recordCount": None,
                "warnings": [f"{metric} 数据暂时不可用：{type(exc).__name__}"],
            }

    def _mineral(self, country: dict[str, Any], commodity: str | None, year: int | None) -> dict[str, Any]:
        warnings: list[str] = []
        try:
            catalog = self.mineral_service.catalog()
            options = catalog.get("commodities") if isinstance(catalog, dict) else []
            options = [item for item in options if isinstance(item, dict)] if isinstance(options, list) else []
        except Exception as exc:  # pragma: no cover - database dependent
            return {
                "status": "unavailable",
                "options": [],
                "query": {"commodity": commodity, "year": year},
                "production": {"status": "unavailable", "groups": [], "items": [], "year": year},
                "reserves": {"status": "unavailable", "groups": [], "items": [], "year": year},
                "recordCount": None,
                "warnings": [f"矿产目录暂时不可用：{type(exc).__name__}"],
            }
        if not options:
            return {
                "status": "empty",
                "options": [],
                "query": {"commodity": commodity, "year": year},
                "production": {"status": "empty", "groups": [], "items": [], "year": year},
                "reserves": {"status": "empty", "groups": [], "items": [], "year": year},
                "recordCount": 0,
                "warnings": ["当前没有可用矿产目录。"],
            }

        option_by_key = {str(item.get("id") or "").casefold(): item for item in options if str(item.get("id") or "").strip()}
        requested = str(commodity or "").strip()
        selected = option_by_key.get(requested.casefold()) if requested else None
        if selected is None:
            if requested:
                warnings.append(f"未找到矿产品种“{requested}”，已尝试使用该国最新可用品种。")
            selected = sorted(
                options,
                key=lambda item: (int(item.get("yearEnd") or 0), str(item.get("id") or "")),
                reverse=True,
            )[0]
        selected_commodity = str(selected.get("id") or "").strip()
        production = None
        reserves = None
        if not requested:
            # Catalog order is global. Probe the country against newest catalog
            # years first so a country with only (for example) copper facts is
            # not presented with an unrelated first-alphabetical commodity.
            candidates = sorted(
                options,
                key=lambda item: (int(item.get("yearEnd") or 0), str(item.get("id") or "")),
                reverse=True,
            )
            for candidate in candidates:
                candidate_id = str(candidate.get("id") or "").strip()
                candidate_production = self._mineral_metric(candidate_id, year, country["code"], "production")
                candidate_reserves = self._mineral_metric(candidate_id, year, country["code"], "reserves")
                if "available" in {candidate_production.get("status"), candidate_reserves.get("status")}:
                    selected = candidate
                    selected_commodity = candidate_id
                    production = candidate_production
                    reserves = candidate_reserves
                    break
        if production is None:
            production = self._mineral_metric(selected_commodity, year, country["code"], "production")
            reserves = self._mineral_metric(selected_commodity, year, country["code"], "reserves")
        selected_year = year
        if selected_year is None:
            years = [
                int(value)
                for value in (production.get("year"), reserves.get("year"))
                if value is not None and str(value).isdigit()
            ]
            selected_year = max(years) if years else None
            if selected_year is not None and {production.get("year"), reserves.get("year")} != {selected_year}:
                production = self._mineral_metric(selected_commodity, selected_year, country["code"], "production")
                reserves = self._mineral_metric(selected_commodity, selected_year, country["code"], "reserves")
        warnings.extend(production.get("warnings") or [])
        warnings.extend(reserves.get("warnings") or [])
        statuses = [production.get("status", "unavailable"), reserves.get("status", "unavailable")]
        return {
            "status": _module_status(statuses),
            "options": options,
            "readWindow": catalog.get("readWindow") if isinstance(catalog, dict) else None,
            "query": {"commodity": selected_commodity, "year": selected_year},
            "production": production,
            "reserves": reserves,
            "recordCount": sum(int(value or 0) for value in (production.get("recordCount"), reserves.get("recordCount")) if value is not None),
            "warnings": _dedupe(warnings),
        }

    def _news(self, country: dict[str, Any], days: int, limit: int) -> dict[str, Any]:
        warnings = [COUNTRY_COVERAGE_WARNING]
        if self.news_reader is None:
            return {
                "status": "unavailable",
                "items": [],
                "matchedCount": None,
                "updatedAt": None,
                "window": None,
                "warnings": [*warnings, "资讯快照读取器未配置。"],
            }
        try:
            payload = self.news_reader(days=days, limit=max(1, min(200, int(limit))))
            if not isinstance(payload, dict):
                raise ValueError("资讯快照返回格式无效")
            items = filter_news_for_country(payload.get("items") or [], country["code"], limit)
            provider_status = str(payload.get("status") or "").casefold()
            status = "available" if items else "unavailable" if provider_status in {"unavailable", "warming", "failed"} else "empty"
            warnings.extend(payload.get("warnings") or [])
            return {
                "status": status,
                "items": items,
                "matchedCount": len(items),
                "snapshotItemCount": len(payload.get("items") or []),
                "updatedAt": payload.get("lastSuccessAt") or payload.get("updatedAt") or (payload.get("window") or {}).get("end"),
                "window": payload.get("window"),
                "warnings": _dedupe(warnings),
                "provider": payload.get("provider"),
            }
        except Exception as exc:  # pragma: no cover - provider/cache dependent
            return {
                "status": "unavailable",
                "items": [],
                "matchedCount": None,
                "updatedAt": None,
                "window": None,
                "warnings": [*warnings, f"资讯快照暂时不可用：{type(exc).__name__}"],
            }

    def _trade_latest(self, country: dict[str, Any], commodity: str) -> tuple[int, dict[str, Any]]:
        """Use the first non-empty annual map response when no year is selected."""
        current_year = datetime.now(timezone.utc).year
        first_result = self._trade(country, commodity, current_year)
        if first_result.get("status") != "empty":
            return current_year, first_result
        for candidate_year in range(current_year - 1, max(1899, current_year - 20), -1):
            result = self._trade(country, commodity, candidate_year)
            if result.get("status") != "empty":
                return candidate_year, result
        return current_year, first_result

    def overview(
        self,
        country_code: Any,
        *,
        atlas_name: Any = None,
        commodity: str = "corn",
        year: int | None = None,
        mineral_commodity: str | None = None,
        mineral_year: int | None = None,
        news_days: int = 2,
        news_limit: int = 8,
    ) -> dict[str, Any]:
        country = resolve_country_identity(country_code, atlas_name)
        if year is None:
            trade_year, trade = self._trade_latest(country, commodity)
        else:
            trade_year = int(year)
            trade = self._trade(country, commodity, trade_year)
        mineral = self._mineral(country, mineral_commodity, mineral_year)
        news = self._news(country, max(1, min(365, int(news_days))), max(1, min(50, int(news_limit))))
        statuses = [trade.get("status", "unavailable"), mineral.get("status", "unavailable"), news.get("status", "unavailable")]
        overall_status = _module_status(statuses)
        warnings = _dedupe([
            *trade.get("warnings", []),
            *mineral.get("warnings", []),
            *news.get("warnings", []),
        ])
        metrics = [
            {
                "key": "tradeRoutes",
                "label": "贸易线路",
                "value": trade.get("routeCount") if trade.get("status") == "available" else None,
                "unit": "条",
                "detail": f"{commodity} · {trade_year}",
            },
            {
                "key": "mineralRecords",
                "label": "矿产记录",
                "value": mineral.get("recordCount") if mineral.get("status") == "available" else None,
                "unit": "条",
                "detail": mineral.get("query", {}).get("year") or "最新可用",
            },
            {
                "key": "locatedNews",
                "label": "已定位资讯",
                "value": news.get("matchedCount") if news.get("status") == "available" else None,
                "unit": "篇",
                "detail": f"近 {news_days} 天",
            },
        ]
        return {
            "country": country,
            "overview": {
                "status": overall_status,
                "metrics": metrics,
                "latest": {
                    "tradeYear": trade_year if trade.get("status") == "available" else None,
                    "mineralYear": mineral.get("query", {}).get("year"),
                    "newsUpdatedAt": news.get("updatedAt"),
                },
            },
            "trade": trade,
            "mineral": mineral,
            "news": news,
            "status": overall_status,
            "warnings": warnings,
        }


__all__ = [
    "COUNTRY_COVERAGE_WARNING",
    "CountryOverviewService",
    "aggregate_trade_payload",
    "filter_news_for_country",
    "normalize_country_code",
    "resolve_country_identity",
]
