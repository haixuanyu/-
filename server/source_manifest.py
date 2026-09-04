"""Official file manifest validation and parsers for dashboard backfills.

The dashboard API remains database-only.  This module is used by the manual
backfill command to turn administrator-provided official CSV/XLSX exports into
the same normalized ``material_records`` dictionaries used by the live
adapters.  It deliberately does not scrape an interactive table: a manifest
must point at a local export or an official ScienceBase item.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import httpx

try:  # The module is also importable when server/ is put directly on sys.path.
    from .dashboard_data import (
        COMMODITY_LABELS,
        COMTRADE_CODES,
        _normalized_record,
        _number,
        _parse_datetime,
    )
except ImportError:  # pragma: no cover - direct script compatibility
    from dashboard_data import COMMODITY_LABELS, COMTRADE_CODES, _normalized_record, _number, _parse_datetime


HISTORY_START_YEAR = 2020
CUSTOMS_SOURCE = "customs_cn"
USGS_SOURCE = "usgs_mcs"
SUPPORTED_SOURCES = frozenset({CUSTOMS_SOURCE, USGS_SOURCE, "usgs"})
SUPPORTED_SUFFIXES = frozenset({".csv", ".xlsx", ".xlsm", ".xls"})

DEFAULT_SOURCE_URLS = {
    CUSTOMS_SOURCE: "https://english.customs.gov.cn/Statistics/Statistics",
    USGS_SOURCE: "https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information",
}

HS_TO_COMMODITY = {value: key for key, value in COMTRADE_CODES.items()}


class SourceManifestError(ValueError):
    """Raised when a source manifest or official file fails preflight."""


@dataclass(frozen=True)
class ManifestItem:
    source: str
    source_url: str
    release_date: str
    geo_scope: str
    path: Path | None = None
    item_id: str | None = None
    expected_sha256: str | None = None
    coverage_start: str | None = None
    coverage_end: str | None = None


@dataclass
class ManifestResult:
    records: list[dict[str, Any]]
    items: list[dict[str, Any]]

    def to_report(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "recordCount": len(self.records),
            "sourceCounts": _count_by(self.records, "source"),
            "metricCounts": _count_by(self.records, "metric_type"),
            "periods": sorted({str(row.get("period"))[:10] for row in self.records if row.get("period")}),
        }


def _count_by(rows: Iterable[dict[str, Any]], key: str) -> dict[str, int]:
    counts: defaultdict[str, int] = defaultdict(int)
    for row in rows:
        value = str(row.get(key) or "unknown")
        counts[value] += 1
    return dict(sorted(counts.items()))


def _normal_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _column_key(value: Any) -> str:
    text = _normal_text(value).lower()
    text = text.replace("（", "(").replace("）", ")")
    return re.sub(r"[\s_\-:/\\.,;，。:：()\[\]{}]+", "", text)


def _value(row: dict[str, Any], *aliases: str, contains: bool = False) -> Any:
    keyed = {_column_key(key): value for key, value in row.items()}
    for alias in aliases:
        key = _column_key(alias)
        if key in keyed and keyed[key] not in (None, ""):
            return keyed[key]
    if contains:
        for key, value in keyed.items():
            if value in (None, ""):
                continue
            if any(_column_key(alias) in key for alias in aliases):
                return value
    return None


def _header_for(row: dict[str, Any], *aliases: str) -> str | None:
    for original in row:
        if _column_key(original) in {_column_key(alias) for alias in aliases}:
            return str(original)
    return None


def _parse_release_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    parsed = _parse_datetime(value)
    if parsed is None:
        raise SourceManifestError(f"releaseDate 无法解析：{value}")
    return parsed.date().isoformat()


def _official_url(url: str, source: str) -> bool:
    hostname = (urlparse(url).hostname or "").lower().rstrip(".")
    if not hostname:
        return False
    if source == CUSTOMS_SOURCE:
        return hostname == "customs.gov.cn" or hostname.endswith(".customs.gov.cn")
    # ScienceBase downloads may be served from an AWS bucket owned by USGS.
    return (
        hostname == "usgs.gov"
        or hostname.endswith(".usgs.gov")
        or hostname == "sciencebase.gov"
        or hostname.endswith(".sciencebase.gov")
        or hostname.endswith(".s3.us-west-2.amazonaws.com")
    )


def _manifest_items(manifest_path: str | Path) -> list[ManifestItem]:
    path = Path(manifest_path).expanduser().resolve()
    if not path.is_file():
        raise SourceManifestError(f"Manifest 不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise SourceManifestError(f"Manifest JSON 解析失败：{type(exc).__name__}") from exc
    raw_items = payload.get("sources") if isinstance(payload, dict) else payload
    if not isinstance(raw_items, list) or not raw_items:
        raise SourceManifestError("Manifest 必须是非空数组，或包含 sources 数组")

    result: list[ManifestItem] = []
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise SourceManifestError(f"Manifest 第 {index} 项必须是对象")
        source = _normal_text(raw.get("source")).lower()
        if source not in SUPPORTED_SOURCES:
            raise SourceManifestError(f"Manifest 第 {index} 项 source 不支持：{source}")
        canonical_source = USGS_SOURCE if source == "usgs" else source
        source_url = _normal_text(raw.get("sourceUrl") or raw.get("source_url") or DEFAULT_SOURCE_URLS[canonical_source])
        if not _official_url(source_url, canonical_source):
            raise SourceManifestError(f"Manifest 第 {index} 项不是允许的官方来源 URL：{source_url}")
        release_date = _parse_release_date(raw.get("releaseDate") or raw.get("release_date"))
        geo_scope = _normal_text(raw.get("geoScope") or raw.get("geo_scope"))
        if not geo_scope:
            raise SourceManifestError(f"Manifest 第 {index} 项缺少 geoScope")
        raw_path = raw.get("path") or raw.get("file")
        item_id = _normal_text(raw.get("itemId") or raw.get("item_id")) or None
        resolved_path: Path | None = None
        if raw_path:
            resolved_path = (path.parent / str(raw_path)).resolve()
            if not resolved_path.is_file():
                raise SourceManifestError(f"Manifest 第 {index} 项文件不存在：{resolved_path}")
            if resolved_path.suffix.lower() not in SUPPORTED_SUFFIXES:
                raise SourceManifestError(f"Manifest 第 {index} 项文件格式不支持：{resolved_path.suffix}")
        if not resolved_path and not item_id:
            raise SourceManifestError(f"Manifest 第 {index} 项必须提供 path/file 或 itemId")
        expected_hash = _normal_text(raw.get("sha256") or raw.get("fileHash") or raw.get("file_hash")).lower() or None
        if expected_hash and not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise SourceManifestError(f"Manifest 第 {index} 项 SHA-256 格式错误")
        result.append(ManifestItem(
            source=canonical_source,
            source_url=source_url,
            release_date=release_date,
            geo_scope=geo_scope,
            path=resolved_path,
            item_id=item_id,
            expected_sha256=expected_hash,
            coverage_start=_normal_text(raw.get("coverageStart") or raw.get("coverage_start")) or None,
            coverage_end=_normal_text(raw.get("coverageEnd") or raw.get("coverage_end")) or None,
        ))
    return result


def _read_csv(content: bytes) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "gb18030", "utf-16", "cp1252"):
        try:
            text = content.decode(encoding)
            sample = text[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
            except csv.Error:
                dialect = csv.excel
            rows = [
                {str(key).strip(): value for key, value in row.items() if key is not None}
                for row in csv.DictReader(io.StringIO(text), dialect=dialect)
            ]
            if rows or text.strip():
                return rows
        except Exception as exc:  # pragma: no cover - only alternate encodings
            last_error = exc
    raise SourceManifestError(f"CSV 解析失败：{type(last_error).__name__ if last_error else 'unknown'}")


def _read_xlsx(content: bytes) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ModuleNotFoundError as exc:
        raise SourceManifestError("解析 XLSX 需要 openpyxl；请先安装 server/requirements.txt") from exc
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise SourceManifestError(f"XLSX 解析失败：{type(exc).__name__}") from exc

    rows: list[dict[str, Any]] = []
    for sheet in workbook.worksheets:
        values = list(sheet.iter_rows(values_only=True))
        if not values:
            continue
        header_index = _find_header_row(values)
        headers = [str(cell or "").strip() for cell in values[header_index]]
        if not any(headers):
            continue
        for values_row in values[header_index + 1:]:
            if not any(cell not in (None, "") for cell in values_row):
                continue
            row = {
                headers[index]: values_row[index] if index < len(values_row) else None
                for index in range(len(headers))
                if headers[index]
            }
            row["__sheet"] = sheet.title
            rows.append(row)
    return rows


def _find_header_row(values: list[tuple[Any, ...]]) -> int:
    known = {
        "year", "period", "date", "month", "月份", "year", "hs", "hscode",
        "production", "imports", "exports", "consumption", "stocks", "unit", "单位",
    }
    best_index = 0
    best_score = -1
    for index, row in enumerate(values[:40]):
        score = sum(1 for cell in row if _column_key(cell) in known)
        if score > best_score:
            best_index, best_score = index, score
    return best_index


def _read_rows(content: bytes, suffix: str) -> list[dict[str, Any]]:
    if suffix.lower() == ".csv":
        return _read_csv(content)
    if suffix.lower() in {".xlsx", ".xlsm", ".xls"}:
        if suffix.lower() == ".xls":
            raise SourceManifestError("不支持旧式 .xls；请从官方表格导出 CSV 或 XLSX")
        return _read_xlsx(content)
    raise SourceManifestError(f"不支持的文件格式：{suffix}")


def _fetch_sciencebase_file(item: ManifestItem, *, timeout: float = 30.0) -> tuple[bytes, str, str]:
    if not item.item_id:
        raise SourceManifestError("ScienceBase itemId 为空")
    api_url = f"https://www.sciencebase.gov/catalog/item/{item.item_id}"
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            response = client.get(api_url, params={"format": "json"}, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
            files = payload.get("files") or payload.get("webLinks") or []
            candidates: list[tuple[int, str, str]] = []
            for file_item in files:
                if not isinstance(file_item, dict):
                    continue
                url = _normal_text(file_item.get("url") or file_item.get("uri") or file_item.get("webLink"))
                name = _normal_text(file_item.get("name") or url)
                if url and (
                    Path(urlparse(url).path).suffix.lower() in {".csv", ".xlsx", ".xlsm"}
                    or Path(name).suffix.lower() in {".csv", ".xlsx", ".xlsm"}
                ):
                    lowered_name = name.lower()
                    score = 0
                    # The 2026 item publishes several tables.  The
                    # consolidated commodities CSV is the only one with the
                    # exact Section/Country/Statistics_detail fields used by
                    # the fail-closed iron-ore parser.
                    if "commodities_data" in lowered_name:
                        score += 200
                    elif "salient" in lowered_name:
                        score += 100
                    if "iron" in lowered_name:
                        score += 50
                    candidates.append((score, url, name))
            if not candidates:
                raise SourceManifestError(f"ScienceBase item {item.item_id} 没有 CSV/XLSX 数据文件")
            _, file_url, name = max(candidates, key=lambda item: (item[0], item[2]))
            if not _official_url(file_url, USGS_SOURCE):
                raise SourceManifestError(f"ScienceBase 文件 URL 非 USGS 官方域名：{file_url}")
            file_response = client.get(file_url, headers={"Accept": "text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"})
            file_response.raise_for_status()
            return file_response.content, file_url, name
    except SourceManifestError:
        raise
    except Exception as exc:
        raise SourceManifestError(f"ScienceBase 文件下载失败：{type(exc).__name__}") from exc


def _load_item_bytes(item: ManifestItem) -> tuple[bytes, str, str]:
    if item.path is not None:
        content = item.path.read_bytes()
        return content, item.source_url, item.path.suffix.lower()
    content, file_url, name = _fetch_sciencebase_file(item)
    suffix = Path(urlparse(file_url).path).suffix.lower() or Path(name).suffix.lower()
    return content, file_url, suffix


def _hash_content(content: bytes, expected: str | None) -> str:
    digest = hashlib.sha256(content).hexdigest()
    if expected and digest != expected:
        raise SourceManifestError(f"文件 SHA-256 不匹配：期望 {expected}，实际 {digest}")
    return digest


def _parse_month(value: Any) -> datetime | None:
    text = _normal_text(value)
    if not text:
        return None
    text = text.replace("年", "-").replace("月", "").replace("/", "-").replace(".", "-")
    match = re.search(r"(\d{4})-(\d{1,2})", text)
    if match:
        try:
            return datetime(int(match.group(1)), int(match.group(2)), 1)
        except ValueError:
            return None
    parsed = _parse_datetime(value)
    if parsed is not None and re.search(r"[-/]\d{1,2}(?:[-/]\d{1,2})?$", text):
        return datetime(parsed.year, parsed.month, 1)
    return None


def _parse_year(value: Any) -> datetime | None:
    text = _normal_text(value)
    match = re.search(r"(\d{4})", text)
    if match:
        try:
            return datetime(int(match.group(1)), 1, 1)
        except ValueError:
            return None
    parsed = _parse_datetime(value)
    return datetime(parsed.year, 1, 1) if parsed else None


def _flow(value: Any) -> str | None:
    text = _normal_text(value).lower()
    if text in {"m", "i", "import", "imports", "inbound", "进口", "进口额", "进口量", "进口数量"} or "进口" in text or "import" in text:
        return "imports"
    if text in {"x", "e", "export", "exports", "outbound", "出口", "出口额", "出口量", "出口数量"} or "出口" in text or "export" in text:
        return "exports"
    return None


def _is_cumulative(row: dict[str, Any]) -> bool:
    marker = _value(
        row,
        "period_type", "periodType", "time_type", "timeType", "statistic_type", "统计类型",
        "累计", "是否累计", "累计标识", "data_type", "数据类型",
    )
    text = _normal_text(marker).lower()
    if text in {"1", "true", "yes", "y", "是", "累计"}:
        return True
    return any(token in text for token in ("累计", "cumulative", "accumulated", "year-to-date", "ytd"))


def _partner_info(row: dict[str, Any]) -> tuple[str, str, bool]:
    code = _normal_text(_value(row, "partnerCode", "partner_code", "partner id", "伙伴代码", "国家地区代码", "国家/地区代码"))
    name = _normal_text(_value(
        row,
        "partner", "partnerName", "partnerDesc", "partner_name", "伙伴", "伙伴名称", "国家/地区", "国家地区",
        "来源国", "目的国", "国家", "地区",
    ))
    normalized = (code or name).lower()
    is_global = normalized in {"", "0", "0.0", "world", "global", "world area", "全球", "合计", "total", "all"} or "合计" in name
    if is_global:
        return "0", "全球", True
    if not code:
        code = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "unknown"
    return code, name or code, False


# These fields are not used to invent a warehouse route.  They are retained
# as auditable evidence so a later WMS/TMS/customs bridge can match a detailed
# event to a canonical ``material_records.record_id``.  The customs export is
# often aggregated by partner, therefore collapsing them into a single
# ``domesticDestination`` value would lose information; each distinct evidence
# object is kept in the normalized record envelope instead.
_CUSTOMS_LOGISTICS_FIELDS: dict[str, tuple[str, ...]] = {
    "declarationNo": (
        "declaration_no", "declarationNo", "customs_declaration_no", "customsDeclarationNo",
        "报关单号", "申报单号", "报关单编号",
    ),
    "enterprise": (
        "enterprise", "enterpriseName", "company", "companyName", "consignee", "shipper",
        "企业名称", "收发货人", "经营单位",
    ),
    "importer": ("importer", "importerName", "进口商", "境内收货人"),
    "exporter": ("exporter", "exporterName", "出口商", "境外发货人"),
    "domesticDestination": (
        "domestic_destination", "domesticDestination", "domestic_dest", "国内目的地",
        "境内目的地", "最终目的地", "收货地",
    ),
    "domesticOrigin": (
        "domestic_origin", "domesticOrigin", "domestic_source", "国内来源地",
        "境内发货地", "发货地",
    ),
    # The public customs query can group by the declarant/consignee's
    # registered location in addition to the domestic destination/source.
    # Preserve both the raw label and the province/city split as evidence so
    # an operator can resolve it to a reviewed warehouse or UN/LOCODE node.
    "registeredLocation": (
        "registered_location", "registeredLocation", "registration_location",
        "收发货人注册地", "注册地", "经营单位注册地",
    ),
    "registeredProvince": (
        "registered_province", "registeredProvince", "注册省", "注册地省份",
    ),
    "registeredCity": (
        "registered_city", "registeredCity", "注册市", "注册地城市",
    ),
    "customsDistrict": (
        "customs_district", "customsDistrict", "customs_area", "customsArea",
        "海关关区", "申报地海关", "进境关别",
    ),
    "transportMode": (
        "transport_mode", "transportMode", "transport", "mode", "运输方式", "成交方式",
    ),
    "portCode": (
        "port_code", "portCode", "unlocode", "UNLOCODE", "port", "portName", "装卸港",
        "进出境口岸", "口岸代码", "口岸名称",
    ),
    "billNo": ("bill_no", "billNo", "bill_of_lading", "提单号", "提运单号"),
    "orderNo": ("order_no", "orderNo", "purchase_order", "订单号", "采购订单号"),
    "warehouseId": ("warehouse_id", "warehouseId", "warehouse_code", "warehouseCode", "仓库编码"),
    "warehouseAddress": ("warehouse_address", "warehouseAddress", "仓库地址", "收货仓地址"),
    # A customs detail export may carry a quantity/value for each declaration
    # in addition to the aggregate quantity used for the material record.
    # Keep these aliases deliberately declaration-specific.  We must not
    # mistake a top-level monthly/partner ``数量`` column for an amount that
    # can be attached to every retained logistics evidence object.
    "declaredQuantity": (
        "declaration_quantity", "declarationQuantity", "declared_quantity", "declaredQuantity",
        "declaration_qty", "declarationQty", "line_quantity", "lineQuantity",
        "报关数量", "申报数量", "单票数量", "明细数量",
    ),
    "declaredValue": (
        "declaration_value", "declarationValue", "declared_value", "declaredValue",
        "line_value", "lineValue", "报关金额", "申报金额", "单票金额", "明细金额", "货值",
    ),
    "declaredUnit": (
        "declaration_unit", "declarationUnit", "declared_unit", "declaredUnit",
        "line_unit", "lineUnit", "报关单位", "申报单位", "单票单位", "数量单位",
    ),
}


def _customs_logistics_evidence(
    row: dict[str, Any],
    *,
    normalized_value: float | None = None,
    normalized_unit: str | None = None,
) -> dict[str, str]:
    evidence: dict[str, str] = {}
    for field, aliases in _CUSTOMS_LOGISTICS_FIELDS.items():
        value = _value(row, *aliases)
        if value in (None, ""):
            # Fuzzy fallback is limited to distinctive aliases.  Broad terms
            # such as ``port`` would otherwise match ``transport_mode`` and
            # turn a transport value into a false port code.
            distinctive = tuple(alias for alias in aliases if len(_column_key(alias)) >= 6)
            value = _value(row, *distinctive, contains=True) if distinctive else None
        normalized = _normal_text(value)
        if normalized:
            evidence[field] = normalized
    # A declaration/bill/order number is the minimum stable bridge from a
    # detail row to the aggregate material record.  Only in that case is it
    # safe to carry the row's normalized quantity forward to an event.  This
    # prevents an aggregate customs row from being copied to every port or
    # warehouse evidence object.
    has_detail_identity = any(evidence.get(field) for field in ("declarationNo", "billNo", "orderNo"))
    if has_detail_identity and normalized_value is not None:
        evidence.setdefault("declaredQuantity", _normal_text(normalized_value))
        if normalized_unit:
            evidence.setdefault("declaredUnit", _normal_text(normalized_unit))
    return evidence


def _quantity_factor(unit: Any, header: str | None = None) -> tuple[float, str]:
    text = f"{_normal_text(unit)} {_normal_text(header)}".lower()
    if not text.strip():
        raise SourceManifestError("贸易数量缺少单位")
    if "万吨" in text or "10000" in text or "10,000" in text:
        return 10000.0, "10000 metric_ton"
    if "千吨" in text or "thousand" in text or "1000" in text:
        return 1000.0, "1000 metric_ton"
    if re.search(r"\bkg\b|千克|公斤", text):
        return 0.001, "metric_ton"
    if "磅" in text or re.search(r"\blb\b|pound", text):
        return 0.00045359237, "metric_ton"
    if "metric" in text or "tonne" in text or "吨" in text or re.search(r"\btons?\b|\bt\b", text):
        return 1.0, "metric_ton"
    raise SourceManifestError(f"不支持的贸易数量单位：{unit}")


def _customs_coverage(
    periods: set[datetime],
    item: ManifestItem,
    *,
    require_continuous_window: bool = False,
) -> tuple[bool, str, str]:
    if not periods:
        raise SourceManifestError("中国海关文件没有有效月度记录")
    first = min(periods)
    last = max(periods)
    start = _parse_month(item.coverage_start) if item.coverage_start else datetime(HISTORY_START_YEAR, 1, 1)
    if item.coverage_end:
        end = _parse_month(item.coverage_end)
    else:
        release = _parse_month(item.release_date) or datetime.now(timezone.utc).replace(tzinfo=None).replace(day=1)
        end = datetime(release.year, release.month, 1)
        if end > datetime(HISTORY_START_YEAR, 1, 1):
            end = datetime(end.year - 1, 12, 1) if end.month == 1 else datetime(end.year, end.month - 1, 1)
    start = start or datetime(HISTORY_START_YEAR, 1, 1)
    end = end or last
    complete = first <= start and last >= end
    if require_continuous_window and complete:
        expected: set[tuple[int, int]] = set()
        cursor = datetime(start.year, start.month, 1)
        final = datetime(end.year, end.month, 1)
        while cursor <= final:
            expected.add((cursor.year, cursor.month))
            if cursor.month == 12:
                cursor = datetime(cursor.year + 1, 1, 1)
            else:
                cursor = datetime(cursor.year, cursor.month + 1, 1)
        actual = {(value.year, value.month) for value in periods}
        complete = expected.issubset(actual)
    return complete, first.date().isoformat(), last.date().isoformat()


def parse_customs_rows(
    rows: Iterable[dict[str, Any]],
    *,
    item: ManifestItem,
    file_hash: str,
    require_complete_window: bool = True,
    require_continuous_window: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse GACC detail exports into monthly totals and partner flow rows."""
    observations: list[dict[str, Any]] = []
    rejected_cumulative = 0
    for row in rows:
        if not isinstance(row, dict) or _is_cumulative(row):
            if isinstance(row, dict) and _is_cumulative(row):
                rejected_cumulative += 1
            continue
        hs_value = _normal_text(_value(row, "hs_code", "hsCode", "hs", "cmdCode", "商品编码", "税则号列", "HS编码"))
        hs_digits = re.sub(r"\D", "", hs_value)
        commodity = HS_TO_COMMODITY.get(hs_digits[:4]) if len(hs_digits) >= 4 else None
        if commodity is None:
            commodity_name = _normal_text(_value(row, "commodity", "commodityName", "name", "商品名称", "商品"))
            lowered = commodity_name.lower()
            commodity = next((key for key, label in COMMODITY_LABELS.items() if label.lower() in lowered or key in lowered), None)
        if commodity is None:
            continue
        flow = _flow(_value(row, "flow", "trade_flow", "direction", "tradeDirection", "进出口", "贸易方向", "流向", "类型"))
        if flow is None:
            # Some exports have one quantity column for each direction.
            if _value(row, "进口量", "进口数量", "importQuantity", "import_qty") not in (None, ""):
                flow = "imports"
            elif _value(row, "出口量", "出口数量", "exportQuantity", "export_qty") not in (None, ""):
                flow = "exports"
        if flow is None:
            continue
        period = _parse_month(_value(row, "period", "date", "month", "月份", "日期", "统计月份", "年月"))
        if period is None:
            continue
        quantity_header = _header_for(
            row,
            "quantity", "qty", "netWgt", "netWeight", "volume", "数量", "数量(吨)", "进口量", "出口量",
            "importQuantity", "exportQuantity",
        )
        quantity = _value(
            row,
            "quantity", "qty", "netWgt", "netWeight", "volume", "数量", "数量(吨)", "进口量", "出口量",
            "importQuantity", "exportQuantity",
        )
        if quantity in (None, ""):
            quantity = _value(row, "进口量" if flow == "imports" else "出口量")
        value = _number(quantity)
        if value is None:
            continue
        unit = _value(row, "unit", "units", "单位", "计量单位")
        factor, normalized_unit = _quantity_factor(unit, quantity_header)
        partner_code, partner_name, is_global = _partner_info(row)
        logistics_evidence = _customs_logistics_evidence(
            row,
            normalized_value=value * factor,
            normalized_unit=normalized_unit,
        )
        observations.append({
            "commodity": commodity,
            "period": period,
            "flow": flow,
            "partnerCode": partner_code,
            "partner": partner_name,
            "isGlobal": is_global,
            "value": value * factor,
            "unit": "metric_ton",
            "sourceUnit": _normal_text(unit),
            "conversionFactor": factor,
            "hsCode": hs_digits or None,
            "logisticsEvidence": logistics_evidence,
        })
    if not observations:
        if rejected_cumulative:
            raise SourceManifestError("中国海关文件只包含累计值；累计值不得作为单月值入库")
        raise SourceManifestError("中国海关文件没有可识别的 HS、月份、方向和数量列")

    periods = {item["period"] for item in observations}
    complete, first_period, last_period = _customs_coverage(
        periods,
        item,
        require_continuous_window=require_continuous_window,
    )
    if require_complete_window and not complete:
        raise SourceManifestError(
            f"中国海关文件覆盖不完整：实际 {first_period} 至 {last_period}，要求至少覆盖 {HISTORY_START_YEAR}-01 至 releaseDate 前的可用月份"
        )

    grouped: defaultdict[tuple[str, datetime, str, str, bool], dict[str, Any]] = defaultdict(lambda: {
        "value": 0.0, "unit": "metric_ton", "sourceUnit": set(), "conversionFactor": set(), "hsCodes": set(),
        "logisticsEvidence": {},
    })
    for observation in observations:
        key = (
            observation["commodity"], observation["period"], observation["flow"],
            observation["partnerCode"], observation["isGlobal"],
        )
        target = grouped[key]
        target["value"] += observation["value"]
        if observation["sourceUnit"]:
            target["sourceUnit"].add(observation["sourceUnit"])
        target["conversionFactor"].add(observation["conversionFactor"])
        if observation["hsCode"]:
            target["hsCodes"].add(observation["hsCode"])
        evidence = observation.get("logisticsEvidence") or {}
        if evidence:
            evidence_key = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            target["logisticsEvidence"][evidence_key] = evidence

    by_period_flow: defaultdict[tuple[str, datetime, str], list[tuple[tuple[str, datetime, str, str, bool], dict[str, Any]]]] = defaultdict(list)
    for key, value in grouped.items():
        by_period_flow[key[:3]].append((key, value))

    records: list[dict[str, Any]] = []

    def metadata(
        *,
        commodity: str,
        period: datetime,
        flow: str,
        partner_code: str,
        partner_name: str,
        is_global: bool,
        values: dict[str, Any],
        trade_metric: str,
        derived: bool = False,
        formula: str | None = None,
    ) -> dict[str, Any]:
        origin = partner_code if flow == "imports" else "156"
        destination = "156" if flow == "imports" else partner_code
        return {
            "dataset": "China Customs detailed query export",
            "frequency": "monthly",
            "geoScope": item.geo_scope,
            "releaseDate": item.release_date,
            "sourceUrl": item.source_url,
            "fileHash": file_hash,
            "derived": derived,
            "formula": formula,
            "flow": flow,
            "tradeMetric": trade_metric,
            "partnerCode": partner_code,
            "partner": partner_name,
            "origin": origin,
            "destination": destination,
            "globalAggregate": is_global,
            "hsCodes": sorted(values["hsCodes"]),
            "sourceUnit": ", ".join(sorted(values["sourceUnit"])),
            "conversionFactor": sorted(values["conversionFactor"])[0] if values["conversionFactor"] else 1.0,
            "coverageWindowStart": first_period,
            "coverageWindowEnd": last_period,
            "coverageWindowComplete": complete,
            "coverageWindowContinuous": bool(require_continuous_window),
            "cumulative": False,
            "rejectedCumulativeRows": rejected_cumulative,
            "logisticsEvidence": list(values.get("logisticsEvidence", {}).values()),
            "logisticsEvidenceCount": len(values.get("logisticsEvidence", {})),
        }

    for (commodity, period, flow), entries in sorted(by_period_flow.items(), key=lambda item: item[0]):
        global_entries = [entry for entry in entries if entry[0][4]]
        detail_entries = [entry for entry in entries if not entry[0][4]]
        total_entry = max(global_entries, key=lambda entry: entry[1]["value"]) if global_entries else None
        if total_entry is None:
            total_value = sum(entry[1]["value"] for entry in detail_entries)
            total_values = detail_entries[0][1] if detail_entries else entries[0][1]
        else:
            total_value = total_entry[1]["value"]
            total_values = total_entry[1]
        # The synthetic all-partner total is a derived aggregate.  Do not
        # attach a detailed declaration/warehouse evidence object copied from
        # one partner row to that different record identity.
        total_metadata_values = dict(total_values)
        total_metadata_values["logisticsEvidence"] = {}
        total_metadata = metadata(
            commodity=commodity,
            period=period,
            flow=flow,
            partner_code="0",
            partner_name="全球",
            is_global=True,
            values=total_metadata_values,
            trade_metric=flow,
            derived=total_entry is None,
            formula="sum_partner_rows" if total_entry is None else None,
        )
        for metric in (flow,):
            records.append(_normalized_record(
                source=CUSTOMS_SOURCE,
                commodity=commodity,
                metric=metric,
                period=period,
                value=total_value,
                unit="metric_ton",
                region="China",
                source_url=item.source_url,
                raw_metadata=total_metadata,
                geo_ref={"country_code": "156", "scope": item.geo_scope},
            ))

        flow_entries = detail_entries or ([total_entry] if total_entry else [])
        for key, values in flow_entries:
            partner_code = key[3]
            partner_name = next(
                (
                    observation["partner"]
                    for observation in observations
                    if observation["commodity"] == commodity
                    and observation["period"] == period
                    and observation["flow"] == flow
                    and observation["partnerCode"] == partner_code
                ),
                "全球" if key[4] else partner_code,
            )
            row_metadata = metadata(
                commodity=commodity,
                period=period,
                flow=flow,
                partner_code=partner_code,
                partner_name=partner_name,
                is_global=key[4],
                values=values,
                trade_metric="trade_flow",
            )
            records.append(_normalized_record(
                source=CUSTOMS_SOURCE,
                commodity=commodity,
                metric="trade_flow",
                period=period,
                value=values["value"],
                unit="metric_ton",
                region="China",
                source_url=item.source_url,
                raw_metadata=row_metadata,
                geo_ref={"country_code": "156", "scope": item.geo_scope},
            ))

    # Attach the generated Evidence ID inside the provenance envelope too.  The
    # top-level field remains the backwards-compatible canonical location.
    for record in records:
        record["raw_metadata"]["evidenceId"] = record["evidence_id"]
    return records, {
        "source": CUSTOMS_SOURCE,
        "sourceUrl": item.source_url,
        "releaseDate": item.release_date,
        "geoScope": item.geo_scope,
        "fileHash": file_hash,
        "coverageWindowStart": first_period,
        "coverageWindowEnd": last_period,
        "coverageWindowComplete": complete,
        "coverageWindowContinuous": bool(require_continuous_window),
        "rejectedCumulativeRows": rejected_cumulative,
        "recordCount": len(records),
    }


USGS_FIELD_ALIASES = {
    "production": ("production", "mine production", "usable ore production", "usprod_ore", "usprod_metallics", "ore production", "产量"),
    "imports": ("imports", "imports for consumption", "import", "进口"),
    "exports": ("exports", "export", "出口"),
    "apparent_consumption": (
        "apparent consumption", "apparent_consumption", "apparent domestic consumption", "consump_reported_kt", "consump reported",
        "consumption (apparent)", "consumption", "表观消费", "表观消费量",
    ),
    "ending_stocks": ("ending stocks", "yearend stocks", "year-end stocks", "stocks", "stock", "库存", "年末库存"),
    "unit_value": ("reported unit value", "unit value", "unit_value", "value per ton", "$/ton", "price_apparent_dt", "price apparent", "单位价值", "price"),
}

# The consolidated MCS release contains several rows that intentionally share
# a canonical word (for example ``Production: Iron metallics`` and the world
# total).  Those rows are useful to USGS, but are not interchangeable with the
# US iron-ore balance used by this dashboard.  Keep the selectors explicit and
# fail closed when the official table is ambiguous.
USGS_MCS_EXACT_FIELDS = {
    "production": {
        "statistics": "production",
        "detail": "production: iron ore",
        "units": "quantity",
    },
    "imports": {
        "statistics": "import",
        "detail": "imports for consumption",
        "units": "quantity",
    },
    "exports": {
        "statistics": "export",
        "detail": "exports",
        "units": "quantity",
    },
    "apparent_consumption": {
        "statistics": "consumption",
        "detail": "consumption, apparent",
        "units": "quantity",
    },
    "ending_stocks": {
        "statistics": "stock",
        "detail": "stocks, mine, dock, and consuming plant, yearend",
        "units": "quantity",
    },
    "unit_value": {
        "statistics": "price",
        "detail": "price, average unit value reported by mines",
        "units": "price",
    },
}


def _usgs_text_key(value: Any) -> str:
    """Normalise prose labels without re-introducing fuzzy field matching."""
    text = _normal_text(value).lower()
    text = text.replace("—", "-").replace("–", "-").replace("−", "-")
    text = re.sub(r"\s*-\s*", " - ", text)
    return re.sub(r"\s+", " ", text).strip()


def _usgs_mcs_exact_field(row: dict[str, Any]) -> str | None:
    """Return the exact target field for a consolidated 2026 MCS row."""
    section = _usgs_text_key(_value(row, "section", "Section"))
    country = _usgs_text_key(_value(row, "country", "Country"))
    commodity = _usgs_text_key(_value(row, "commodity", "Commodity", "mineral commodity"))
    # Do not let a commodity-name match accidentally admit World Mine
    # Production and Reserves or another country's row.
    if section != "salient statistics - united states" or country != "united states" or (commodity and commodity not in {"iron ore", "iron ore, concentrate"}):
        return None
    statistics = _usgs_text_key(_value(row, "statistics", "Statistics"))
    detail = _usgs_text_key(_value(row, "statistics_detail", "Statistics_detail", "statistics detail"))
    for field, selector in USGS_MCS_EXACT_FIELDS.items():
        if statistics != selector["statistics"]:
            continue
        expected = selector["detail"]
        if field == "unit_value":
            if not detail.startswith(expected):
                continue
        elif detail != expected:
            continue
        return field
    return None


def _validate_usgs_mcs_unit(field: str, unit: Any) -> tuple[float, str, str]:
    raw = _normal_text(unit)
    lowered = raw.lower()
    if field == "unit_value":
        legal_price_unit = (
            ("dollar" in lowered or "usd" in lowered or "$" in lowered)
            and "ton" in lowered
            and "short" not in lowered
            and "long" not in lowered
        )
        if not legal_price_unit:
            raise SourceManifestError(
                f"USGS MCS unit_value 单位非法：{raw or '缺失'}；拒绝把 percent/number 读成价格"
            )
        return 1.0, "USD/metric_ton", raw
    if not ("thousand" in lowered or "1000" in lowered or "千吨" in lowered or "kt" in lowered) or "metric" not in lowered and "吨" not in lowered:
        raise SourceManifestError(
            f"USGS MCS {field} 单位非法：{raw or '缺失'}；仅接受 thousand metric tons"
        )
    return 1_000.0, "metric_ton", raw


def _canonical_usgs_field(text: Any) -> str | None:
    key = _column_key(text)
    for field, aliases in USGS_FIELD_ALIASES.items():
        for alias in aliases:
            alias_key = _column_key(alias)
            if key == alias_key or alias_key in key:
                return field
    return None


def _usgs_unit(text: Any, *, header: str = "", price: bool = False) -> tuple[float, str, str]:
    raw = _normal_text(text) or _normal_text(header)
    lowered = f"{raw} {_normal_text(header)}".lower()
    if price or any(token in lowered for token in ("unit value", "$/ton", "dollar per ton", "usd/ton", "单位价值")):
        return 1.0, "USD/metric_ton", raw or "USD/metric_ton"
    if "million" in lowered or "百万" in lowered:
        return 1_000_000.0, "metric_ton", raw or "million metric tons"
    if "thousand" in lowered or "1000" in lowered or "千吨" in lowered or re.search(r"(?:^|[_\s(])kt(?:$|[_\s)])", lowered) or lowered.endswith("kt"):
        return 1_000.0, "metric_ton", raw or "1000 metric tons"
    if "short ton" in lowered:
        return 0.90718474, "metric_ton", raw or "short tons"
    if "kg" in lowered or "千克" in lowered:
        return 0.001, "metric_ton", raw or "kg"
    return 1.0, "metric_ton", raw or "metric tons"


def _usgs_tidy_measure(row: dict[str, Any]) -> tuple[str | None, Any, str]:
    measure = _value(row, "metric", "measure", "series", "category", "statistics", "statistic", "description", "指标", "项目")
    value = _value(row, "value", "quantity", "amount", "数值", "值")
    unit = _value(row, "unit", "units", "Unit", "单位")
    return _canonical_usgs_field(measure), value, _normal_text(unit)


def parse_usgs_mcs_rows(
    rows: Iterable[dict[str, Any]],
    *,
    item: ManifestItem,
    file_hash: str,
    start: datetime | None = None,
    end: datetime | None = None,
    requested_metrics: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse official USGS annual MCS/DS140-style rows.

    Raw MCS fields remain in ``rawFields``.  Only the two explicitly requested
    arithmetic relationships are derived; missing operands skip the derived
    year instead of silently treating a missing value as zero.
    """
    requested = set(requested_metrics or {"supply", "demand", "inventory", "usage", "imports", "exports", "price"})
    source_rows = [row for row in rows if isinstance(row, dict)]
    # A consolidated release is recognisable by the explicit MCS tidy schema.
    # Once present, never fall back to the legacy fuzzy parser: doing so is how
    # metallics, world totals and percentage rows previously entered the DB.
    consolidated = any(
        _value(row, "section", "Section") not in (None, "")
        and _value(row, "statistics", "Statistics") not in (None, "")
        and _value(row, "statistics_detail", "Statistics_detail", "statistics detail") not in (None, "")
        for row in source_rows
    )
    annual: defaultdict[datetime, dict[str, dict[str, Any]]] = defaultdict(dict)
    candidates: defaultdict[tuple[datetime, str], list[dict[str, Any]]] = defaultdict(list)
    if consolidated:
        for row in source_rows:
            field = _usgs_mcs_exact_field(row)
            if not field:
                continue
            period = _parse_year(_value(row, "year", "period", "date", "Year", "年份"))
            if period is None or (start and period < datetime(start.year, 1, 1)) or (end and period > datetime(end.year, 12, 31)):
                continue
            raw_value = _value(row, "value", "Value", "quantity", "amount", "数值", "值")
            numeric = _number(raw_value)
            if numeric is None:
                raise SourceManifestError(f"USGS MCS {period.year} {field} 数值非法：{raw_value!r}")
            unit = _value(row, "unit", "Unit", "units", "单位")
            multiplier, canonical_unit, source_unit = _validate_usgs_mcs_unit(field, unit)
            candidates[(period, field)].append({
                "value": numeric if field == "unit_value" else numeric * multiplier,
                "rawValue": numeric,
                "unit": canonical_unit,
                "sourceUnit": source_unit,
                "header": "Statistics_detail",
                "statistics": _normal_text(_value(row, "statistics", "Statistics")),
                "statisticsDetail": _normal_text(_value(row, "statistics_detail", "Statistics_detail", "statistics detail")),
                "section": _normal_text(_value(row, "section", "Section")),
                "country": _normal_text(_value(row, "country", "Country")),
                "rawRow": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
            })
        target_fields = tuple(USGS_MCS_EXACT_FIELDS)
        years = sorted({period for period, _field in candidates})
        if not years:
            raise SourceManifestError("USGS MCS 文件在查询窗口内没有匹配 Salient Statistics–United States 铁矿石目标行")
        for period in years:
            for field in target_fields:
                matches = candidates.get((period, field), [])
                if len(matches) != 1:
                    count = len(matches)
                    raise SourceManifestError(
                        f"USGS MCS {period.year} {field} 目标行必须恰好 1 条，实际 {count} 条；拒绝继续导入"
                    )
                annual[period][field] = matches[0]
    else:
        for row in source_rows:
            # Older DS140/MCS files do not always carry a commodity column and
            # remain supported through their explicit wide/tidy headers.
            commodity_name = _normal_text(_value(row, "commodity", "commodity name", "mineral commodity"))
            chapter_name = _normal_text(_value(row, "mcs chapter", "chapter"))
            if commodity_name and "iron ore" not in commodity_name.lower():
                continue
            if not commodity_name and chapter_name and "iron ore" not in chapter_name.lower():
                continue
            period = _parse_year(_value(row, "year", "period", "date", "Year", "年份"))
            if period is None or (start and period < datetime(start.year, 1, 1)) or (end and period > datetime(end.year, 12, 31)):
                continue
            tidy_field, tidy_value, tidy_unit = _usgs_tidy_measure(row)
            if tidy_field and tidy_value not in (None, ""):
                header = _header_for(row, "metric", "measure", "series", "category", "statistics", "statistic", "description", "指标", "项目") or tidy_field
                numeric = _number(tidy_value)
                if numeric is not None:
                    multiplier, canonical_unit, source_unit = _usgs_unit(tidy_unit, header=header, price=tidy_field == "unit_value")
                    annual[period][tidy_field] = {
                        "value": numeric * multiplier if tidy_field != "unit_value" else numeric,
                        "rawValue": numeric,
                        "unit": canonical_unit,
                        "sourceUnit": source_unit,
                        "header": header,
                        "rawRow": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
                    }
                continue
            row_unit = _value(row, "unit", "units", "Unit", "单位")
            for header, raw_value in row.items():
                field = _canonical_usgs_field(header)
                if not field or raw_value in (None, ""):
                    continue
                numeric = _number(raw_value)
                if numeric is None:
                    continue
                multiplier, canonical_unit, source_unit = _usgs_unit(row_unit, header=str(header), price=field == "unit_value")
                if field in annual[period]:
                    continue
                annual[period][field] = {
                    "value": numeric * multiplier if field != "unit_value" else numeric,
                    "rawValue": numeric,
                    "unit": canonical_unit,
                    "sourceUnit": source_unit,
                    "header": str(header),
                    "rawRow": {str(key): value for key, value in row.items() if not str(key).startswith("__")},
                }

    if not annual:
        raise SourceManifestError("USGS MCS 文件没有可识别的年度记录")

    records: list[dict[str, Any]] = []

    def append(metric: str, period: datetime, value: float, unit: str, *, derived: bool, formula: str | None, raw_fields: dict[str, Any], source_units: dict[str, str]) -> None:
        raw_metadata = {
            "dataset": "USGS Mineral Commodity Summaries / Iron Ore",
            "frequency": "annual",
            "geoScope": item.geo_scope,
            "scope": item.geo_scope,
            "releaseDate": item.release_date,
            "sourceUrl": item.source_url,
            "fileHash": file_hash,
            "derived": derived,
            "formula": formula,
            "rawFields": raw_fields,
            "sourceUnits": source_units,
            "reportedYear": period.year,
        }
        # Consolidated MCS provenance is intentionally verbose enough to
        # reproduce a value from the source row without reopening the file.
        if raw_fields:
            first_raw = next(iter(raw_fields.values()))
            if isinstance(first_raw, dict) and first_raw.get("rawRow"):
                raw_metadata["rawRow"] = first_raw["rawRow"]
                raw_metadata["section"] = first_raw.get("section")
                raw_metadata["country"] = first_raw.get("country")
                raw_metadata["statistics"] = first_raw.get("statistics")
                raw_metadata["statisticsDetail"] = first_raw.get("statisticsDetail")
        record = _normalized_record(
            source=USGS_SOURCE,
            commodity="iron_ore",
            metric=metric,
            period=period,
            value=value,
            unit=unit,
            region="US",
            source_url=item.source_url,
            raw_metadata=raw_metadata,
            geo_ref={"country_code": "US", "scope": item.geo_scope},
        )
        record["raw_metadata"]["evidenceId"] = record["evidence_id"]
        records.append(record)

    for period, fields in sorted(annual.items()):
        def field_value(name: str) -> float | None:
            entry = fields.get(name)
            return float(entry["value"]) if entry is not None else None

        def field_unit(name: str) -> str:
            return str(fields.get(name, {}).get("unit") or "metric_ton")

        quantity_units = {
            name: str(fields[name].get("sourceUnit") or fields[name].get("unit") or "")
            for name in ("production", "imports", "exports", "apparent_consumption", "ending_stocks")
            if name in fields
        }
        for field, metric in (("imports", "imports"), ("exports", "exports"), ("ending_stocks", "inventory"), ("apparent_consumption", "usage"), ("unit_value", "price")):
            if metric not in requested:
                continue
            value = field_value(field)
            if value is None:
                continue
            entry = fields[field]
            append(
                metric,
                period,
                value,
                field_unit(field),
                derived=False,
                formula=None,
                raw_fields={field: dict(entry)},
                source_units={field: str(entry.get("sourceUnit") or entry.get("unit") or "")},
            )

        production = field_value("production")
        imports = field_value("imports")
        if "supply" in requested and production is not None and imports is not None:
            append(
                "supply",
                period,
                production + imports,
                "metric_ton",
                derived=True,
                formula="production + imports",
                raw_fields={"production": dict(fields["production"]), "imports": dict(fields["imports"])},
                source_units=quantity_units,
            )
        apparent = field_value("apparent_consumption")
        exports = field_value("exports")
        if "demand" in requested and apparent is not None and exports is not None:
            append(
                "demand",
                period,
                apparent + exports,
                "metric_ton",
                derived=True,
                formula="apparent_consumption + exports",
                raw_fields={"apparent_consumption": dict(fields["apparent_consumption"]), "exports": dict(fields["exports"])},
                source_units=quantity_units,
            )
    if not records:
        raise SourceManifestError("USGS MCS 文件在查询窗口内没有完整原始字段可映射")
    return records, {
        "source": USGS_SOURCE,
        "sourceUrl": item.source_url,
        "releaseDate": item.release_date,
        "geoScope": item.geo_scope,
        "fileHash": file_hash,
        "years": sorted(period.year for period in annual),
        "recordCount": len(records),
    }


def load_source_manifest(
    manifest_path: str | Path,
    *,
    require_complete_customs: bool = True,
    strict_customs: bool = False,
    start: datetime | None = None,
    end: datetime | None = None,
) -> ManifestResult:
    """Validate, hash and parse every item in a manifest."""
    records: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    for item in _manifest_items(manifest_path):
        content, actual_url, suffix = _load_item_bytes(item)
        file_hash = _hash_content(content, item.expected_sha256)
        rows = _read_rows(content, suffix)
        effective_item = ManifestItem(
            source=item.source,
            source_url=item.source_url or actual_url,
            release_date=item.release_date,
            geo_scope=item.geo_scope,
            path=item.path,
            item_id=item.item_id,
            expected_sha256=item.expected_sha256,
            coverage_start=item.coverage_start,
            coverage_end=item.coverage_end,
        )
        if effective_item.source == CUSTOMS_SOURCE:
            parsed, report = parse_customs_rows(
                rows,
                item=effective_item,
                file_hash=file_hash,
                require_complete_window=require_complete_customs,
                require_continuous_window=strict_customs,
            )
        else:
            parsed, report = parse_usgs_mcs_rows(
                rows,
                item=effective_item,
                file_hash=file_hash,
                start=start,
                end=end,
            )
        records.extend(parsed)
        report["path"] = str(item.path) if item.path else None
        report["itemId"] = item.item_id
        report["fileSuffix"] = suffix
        report["fileHash"] = file_hash
        reports.append(report)
    return ManifestResult(records=records, items=reports)
