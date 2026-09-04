"""Backend data service for the dashboard's structured chart payloads.

The service deliberately keeps ECharts out of the backend.  It returns small,
JSON-serialisable chart data objects and trace metadata.  MySQL is queried
first.  The HTTP layer always uses database-only mode; configured source
adapters are invoked by the manual backfill command and their normalised
records are written back to ``material_records``.

The external adapters are intentionally conservative: credentials and source
endpoints are opt-in through environment variables.  Missing records remain
explicitly unavailable instead of being replaced with synthetic chart values.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx

try:
    from server.material_store import MaterialRecord
except ImportError:  # pragma: no cover - supports direct script execution
    from material_store import MaterialRecord

logger = logging.getLogger(__name__)


CHART_IDS = (
    "C01", "C02", "C04", "C05", "C06", "C07", "C09", "C10",
    "C11", "C12", "C13", "C14", "C15", "C16", "C17", "C18",
)

# These charts are driven by trade or balance-sheet releases whose public
# cadence is often annual.  A monthly/quarterly request may therefore be
# perfectly valid while the requested cadence is not available.  The chart
# API uses an annual snapshot only for this allow-list and records the change
# in ``meta``; it never relabels an annual row as a month or quarter.
ANNUAL_FALLBACK_CHART_IDS = frozenset({
    "C05", "C06", "C07", "C09", "C10", "C11", "C13", "C14", "C18",
})
# Kept as a named compatibility set for callers that imported the old
# constant. Snapshot selection is now performed independently for every
# annual-capable chart, so a chart is not excluded merely because it was not
# in this original subset.
SNAPSHOT_FALLBACK_CHART_IDS = frozenset(ANNUAL_FALLBACK_CHART_IDS)
RECOMMENDED_ALTERNATIVES = {
    "C01": "C04 价格异常",
    "C02": "C01 价格趋势",
    "C04": "C01 价格趋势",
    "C05": "C07 贸易排名或 C13 贸易流向",
    "C06": "C18 综合压力",
    "C07": "C13 贸易流向",
    "C09": "C07 贸易排名",
    "C10": "C01 价格趋势",
    "C11": "C04 价格异常",
    "C12": "C01 价格趋势",
    "C13": "C07 贸易排名",
    "C14": "C01 价格趋势",
    "C15": "C01 价格趋势",
    "C16": "C04 价格异常",
    "C17": "C04 价格异常",
    "C18": "C06 供需平衡",
}

COMMODITY_LABELS = {
    "crude_oil": "原油",
    "soybean": "大豆",
    "corn": "玉米",
    "iron_ore": "铁矿石",
    "natural_gas": "天然气",
}

COMMODITY_UNITS = {
    "crude_oil": "USD/barrel",
    "soybean": "USD/ton",
    "corn": "USD/ton",
    "iron_ore": "USD/ton",
    "natural_gas": "USD/MMBtu",
}

ENERGY_COMMODITIES = ("crude_oil", "natural_gas")
CROP_COMMODITIES = ("corn", "soybean")
ALL_COMMODITIES = tuple(COMMODITY_LABELS)
# This marker is copied into every dashboard payload.  The HTTP cache and the
# disk snapshot reader use it to reject a payload built before a calculation
# contract change (otherwise a stale C18 summary can survive a restart).
DASHBOARD_CALCULATION_VERSION = "dashboard-calc-v6-c18-net-trade-balance"
# USDA PSD/ERS and USGS MCS expose a balance-sheet style supply/demand/stock
# set.  Their total-supply fields include opening stocks and their consumption
# fields are not guaranteed to include every trade flow, so direct subtraction
# is not a valid shortage signal.  C18 uses ending-stock depletion for these
# sources instead.
C18_STOCK_BALANCE_SOURCES = frozenset({"usda_psd", "usda_ers", "usgs_mcs", "usgs"})
# EIA/JODI expose production, demand, imports and exports as separate
# source-native flow series.  For these providers a production-versus-demand
# subtraction alone mistakes normal net imports for a shortage.  C18 can use
# the net-flow balance when all four series are present in the same source,
# scope, frequency and unit.
C18_NET_FLOW_SOURCES = frozenset({"eia", "jodi"})
C18_ANNUAL_BASELINE_SAMPLES = 4
TRADE_METRICS = frozenset({"imports", "exports", "trade_flow"})
WEATHER_METRICS = frozenset({"weather_temperature", "weather_precipitation"})
# Public Yahoo chart rows may be retained as audit evidence, but they are not
# eligible to become the dashboard's accepted price source.  A compliant
# official replacement is required; otherwise the chart remains an explicit
# gap instead of silently presenting a public-feed value as an official one.
AUDIT_ONLY_SOURCES = frozenset({"yahoo", "yahoo_finance", "yahoo-finance"})

# Geographic scope is a first-class calculation dimension.  The aliases are
# intentionally conservative: an unrecognised value remains ``None`` rather
# than being guessed as a country or a global total.
SCOPE_ALIASES = {
    "us": "US",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "美国": "US",
    "world": "global",
    "global": "global",
    "worldwide": "global",
    "全球": "global",
    "world total": "global",
    "china": "China",
    "cn": "China",
    "中国": "China",
    "crop-region": "crop-region",
    "crop region": "crop-region",
    "产区代表区": "crop-region",
}


def normalize_scope(value: Any) -> str | None:
    """Normalize a public scope without inventing a missing geography."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return SCOPE_ALIASES.get(text.casefold(), text)


def record_scope(record: dict[str, Any]) -> str | None:
    metadata = record.get("raw_metadata") or {}
    explicit = (
        metadata.get("geoScope")
        or metadata.get("geo_scope")
        or (record.get("geo_ref") or {}).get("scope")
    )
    if explicit:
        return normalize_scope(explicit)
    # A trade row's ``region`` is normally the partner, not the reporter
    # geography. Never classify a China trade row as Brazil/Argentina merely
    # because that partner was stored in the legacy region column.
    if str(record.get("metric_type") or "").strip().lower() in TRADE_METRICS:
        source = str(record.get("source") or "").strip().lower()
        reporter = metadata.get("reporterCode") or metadata.get("reporter_code") or metadata.get("reporter") or metadata.get("reporterName")
        reporter_text = str(reporter or "").strip().lower()
        if source in {"customs_cn", "jodi"}:
            return "China"
        if source == "eia":
            return "US"
        if reporter_text in {"156", "156.0", "china", "中国"}:
            return "China"
        if reporter_text in {"840", "840.0", "us", "usa", "united states", "美国"}:
            return "US"
        if reporter_text in {"0", "00", "world", "global", "全球"}:
            return "global"
        return None
    candidate = record.get("region")
    return normalize_scope(candidate)


def filter_records_by_scope(records: Iterable[dict[str, Any]], scope: str | None) -> tuple[list[dict[str, Any]], int]:
    """Keep only records with the requested known scope.

    Rows without an auditable scope are retained only when the candidate set
    has no known scopes at all, preserving compatibility with old imports
    while preventing an unscoped row from being mixed into a known US/global/
    China calculation. They are counted so the response can surface the
    provenance gap and are never relabelled as the selected scope.
    """
    selected = normalize_scope(scope)
    source_rows = list(records)
    if not selected:
        return source_rows, 0
    known_scopes = {
        observed
        for row in source_rows
        for observed in [record_scope(row)]
        if observed
    }
    result: list[dict[str, Any]] = []
    unknown = 0
    for row in source_rows:
        observed = record_scope(row)
        if observed is None:
            unknown += 1
            if not known_scopes:
                result.append(row)
        elif observed == selected:
            result.append(row)
    return result, unknown


def default_scope_for_chart(chart_id: str, commodity: str) -> str | None:
    """Return the documented default scope for a chart's homogeneous inputs."""
    chart = str(chart_id or "").upper()
    if chart in {"C05", "C07", "C13"}:
        return "China"
    if chart == "C09":
        # C09 intentionally has two independent sections: trade defaults to
        # China while PSD/ERS usage retains its own declared scope. A single
        # chart-wide scope would erase one section or invite a false total.
        return None
    if chart in {"C06", "C11", "C14", "C18"}:
        return "global" if commodity in CROP_COMMODITIES else "US"
    if chart == "C16":
        # C16 deliberately combines two independent, source-native scopes:
        # NASA POWER weather comes from the selected crop representative grid
        # while the comparable commodity price is the World Bank global
        # benchmark.  Returning ``crop-region`` here used to filter the
        # global price rows before the chart was built, leaving the otherwise
        # valid weather series with no aligned dates.  Keep the chart in the
        # unfiltered group and expose both section scopes in its metadata.
        return None
    # Price monitoring and cross-market diagnostics retain each source's own
    # scope and therefore expose the observed scope instead of asserting one.
    return None

# UN Comtrade's partner reference table is mostly aligned with UN M49, but it
# also keeps a few trade-specific area codes (for example 699 for India and
# 490 for Asia, nes). Provider rows sometimes omit ``partnerDesc`` and leave
# only that numeric code. Keep the user-facing label in one place so charts,
# Sankey nodes, and future records do not leak labels such as ``M49 76``.
COMTRADE_PARTNER_LABELS = {
    "0": "全球",
    "1": "全球",
    "24": "安哥拉",
    "32": "阿根廷",
    "36": "澳大利亚",
    "50": "孟加拉国",
    "76": "巴西",
    "100": "保加利亚",
    "104": "缅甸",
    "116": "柬埔寨",
    "120": "喀麦隆",
    "124": "加拿大",
    "140": "中非共和国",
    "144": "斯里兰卡",
    "152": "智利",
    "156": "中国",
    "158": "中国台湾",
    "170": "哥伦比亚",
    "178": "刚果共和国",
    "180": "刚果民主共和国",
    "188": "哥斯达黎加",
    "191": "克罗地亚",
    "192": "古巴",
    "203": "捷克",
    "204": "贝宁",
    "208": "丹麦",
    "218": "厄瓜多尔",
    "231": "埃塞俄比亚",
    "232": "厄立特里亚",
    "242": "斐济",
    "246": "芬兰",
    "250": "法国",
    "251": "法国",  # Comtrade's trade-area code used by some legacy rows.
    "262": "吉布提",
    "266": "加蓬",
    "268": "格鲁吉亚",
    "270": "冈比亚",
    "275": "巴勒斯坦",
    "276": "德国",
    "288": "加纳",
    "300": "希腊",
    "320": "危地马拉",
    "324": "几内亚",
    "328": "圭亚那",
    "332": "海地",
    "340": "洪都拉斯",
    "344": "中国香港",
    "348": "匈牙利",
    "352": "冰岛",
    "356": "印度",
    "360": "印度尼西亚",
    "364": "伊朗",
    "368": "伊拉克",
    "372": "爱尔兰",
    "376": "以色列",
    "380": "意大利",
    "384": "科特迪瓦",
    "388": "牙买加",
    "392": "日本",
    "398": "哈萨克斯坦",
    "400": "约旦",
    "404": "肯尼亚",
    "408": "朝鲜",
    "410": "韩国",
    "414": "科威特",
    "417": "吉尔吉斯斯坦",
    "418": "老挝",
    "422": "黎巴嫩",
    "426": "莱索托",
    "428": "拉脱维亚",
    "430": "利比里亚",
    "434": "利比亚",
    "440": "立陶宛",
    "442": "卢森堡",
    "446": "中国澳门",
    "450": "马达加斯加",
    "454": "马拉维",
    "458": "马来西亚",
    "462": "马尔代夫",
    "466": "马里",
    "470": "马耳他",
    "478": "毛里塔尼亚",
    "480": "毛里求斯",
    "484": "墨西哥",
    "490": "亚洲其他地区",
    "492": "摩纳哥",
    "496": "蒙古",
    "498": "摩尔多瓦",
    "504": "摩洛哥",
    "508": "莫桑比克",
    "512": "阿曼",
    "516": "纳米比亚",
    "524": "尼泊尔",
    "528": "荷兰",
    "531": "库拉索",
    "533": "阿鲁巴",
    "548": "瓦努阿图",
    "554": "新西兰",
    "558": "尼加拉瓜",
    "562": "尼日尔",
    "566": "尼日利亚",
    "568": "欧洲其他地区",
    "570": "纽埃",
    "577": "非洲其他地区",
    "578": "挪威",
    "579": "挪威",
    "586": "巴基斯坦",
    "591": "巴拿马",
    "598": "巴布亚新几内亚",
    "600": "巴拉圭",
    "604": "秘鲁",
    "608": "菲律宾",
    "616": "波兰",
    "620": "葡萄牙",
    "624": "几内亚比绍",
    "626": "东帝汶",
    "630": "波多黎各",
    "634": "卡塔尔",
    "642": "罗马尼亚",
    "643": "俄罗斯",
    "646": "卢旺达",
    "654": "圣赫勒拿",
    "659": "圣基茨和尼维斯",
    "662": "圣卢西亚",
    "663": "圣马丁",
    "666": "圣皮埃尔和密克隆",
    "670": "圣文森特和格林纳丁斯",
    "674": "圣马力诺",
    "678": "圣多美和普林西比",
    "682": "沙特阿拉伯",
    "686": "塞内加尔",
    "688": "塞尔维亚",
    "690": "塞舌尔",
    "694": "塞拉利昂",
    "699": "印度",  # UN Comtrade's trade-area code for India.
    "702": "新加坡",
    "703": "斯洛伐克",
    "704": "越南",
    "705": "斯洛文尼亚",
    "706": "索马里",
    "710": "南非",
    "716": "津巴布韦",
    "724": "西班牙",
    "728": "南苏丹",
    "729": "苏丹",
    "740": "苏里南",
    "748": "斯威士兰",
    "752": "瑞典",
    "756": "瑞士",
    "760": "叙利亚",
    "762": "塔吉克斯坦",
    "764": "泰国",
    "768": "多哥",
    "776": "汤加",
    "780": "特立尼达和多巴哥",
    "784": "阿联酋",
    "788": "突尼斯",
    "792": "土耳其",
    "795": "土库曼斯坦",
    "800": "乌干达",
    "804": "乌克兰",
    "807": "北马其顿",
    "818": "埃及",
    "826": "英国",
    "834": "坦桑尼亚",
    "840": "美国",
    "842": "美国",  # Comtrade's trade-area code for the United States.
    "854": "布基纳法索",
    "858": "乌拉圭",
    "860": "乌兹别克斯坦",
    "862": "委内瑞拉",
    "887": "也门",
    "894": "赞比亚",
    "899": "未特别说明地区",
}

COMTRADE_PARTNER_ALIASES = {
    "world": "全球",
    "global": "全球",
    "world area": "全球",
    "china": "中国",
    "brazil": "巴西",
    "india": "印度",
    "united states": "美国",
    "united states of america": "美国",
    "russia": "俄罗斯",
    "russian federation": "俄罗斯",
    "canada": "加拿大",
    "other asia, nes": "亚洲其他地区",
    "asia, nes": "亚洲其他地区",
    "areas, nes": "未特别说明地区",
}


def _comtrade_partner_label(value: Any, fallback: str = "全球") -> str:
    """Return a readable Chinese label for a Comtrade partner value.

    Comtrade responses are inconsistent across endpoints: some return a
    description, some return a numeric partner code, and some cached rows
    already contain the ``M49 076`` fallback emitted by older code. Numeric
    labels are resolved here at read time so existing database rows are fixed
    without a destructive data migration.
    """
    text = str(value or "").strip()
    if not text:
        return fallback or "全球"
    normalized = re.sub(r"\s+", " ", text).strip().lower()
    if normalized in COMTRADE_PARTNER_ALIASES:
        return COMTRADE_PARTNER_ALIASES[normalized]
    code_match = re.fullmatch(r"(?:m49\s*)?(\d{1,3})(?:\.0+)?", normalized)
    if code_match:
        code = str(int(code_match.group(1)))
        if code in COMTRADE_PARTNER_LABELS:
            return COMTRADE_PARTNER_LABELS[code]
        return f"地区 {code.zfill(3)}"
    return text

DEFAULT_CHART_HISTORY_START_YEAR = 2020
OVERVIEW_YEAR_VALUE = "all"


def chart_history_start_year() -> int:
    """Return the first year exposed by the dashboard chart API.

    Read the setting lazily because ``server.main`` loads ``.env`` after the
    dashboard module is imported.  Keeping the lookup lazy also makes the
    history window easy to override in tests and one-off data backfills.
    """
    try:
        value = int(os.getenv("CHART_HISTORY_START_YEAR", str(DEFAULT_CHART_HISTORY_START_YEAR)))
    except (TypeError, ValueError):
        value = DEFAULT_CHART_HISTORY_START_YEAR
    return max(1900, min(value, 2100))


def chart_current_year(now: datetime | None = None) -> int:
    current = _utc_naive(now or datetime.now(timezone.utc))
    return current.year


def is_dashboard_overview_year(value: Any) -> bool:
    """Return whether a dashboard time selection requests all history."""
    return str(value or "").strip().casefold() in {OVERVIEW_YEAR_VALUE, "overview"}


def chart_http_timeout() -> httpx.Timeout:
    """Return separate connect/read limits for offline provider backfills."""
    try:
        connect = max(1.0, float(os.getenv("CHART_FETCH_CONNECT_TIMEOUT", "20")))
    except (TypeError, ValueError):
        connect = 20.0
    try:
        read = max(1.0, float(os.getenv("CHART_FETCH_READ_TIMEOUT", os.getenv("CHART_FETCH_TIMEOUT", "20"))))
    except (TypeError, ValueError):
        read = 20.0
    return httpx.Timeout(connect=connect, read=read, write=read, pool=connect)


def _init_socks4_connection(stream: Any, *, host: bytes, port: int) -> None:
    """Perform a SOCKS4A CONNECT handshake on an httpcore stream.

    HTTPX/httpcore currently accepts SOCKS5 URLs only, while the local
    workstation proxy is SOCKS4.  ``socksio`` already contains the protocol
    codec, so the small adapter below keeps the existing HTTPX retry/timeout
    behaviour without adding a second HTTP client implementation.
    """
    import socksio
    import httpcore

    # SOCKS4 requires a user-id field even for unauthenticated proxies; an
    # opaque local identifier is sufficient and contains no application data.
    connection = socksio.socks4.SOCKS4Connection(user_id=b"codex")
    connection.send(
        socksio.socks4.SOCKS4ARequest.from_address(
            socksio.socks4.SOCKS4Command.CONNECT,
            (host, port),
        )
    )
    stream.write(connection.data_to_send())
    reply = connection.receive_data(stream.read(max_bytes=4096))
    if reply.reply_code != socksio.socks4.SOCKS4ReplyCode.REQUEST_GRANTED:
        raise httpcore.ProxyError(f"SOCKS4 proxy rejected connection: {reply.reply_code!s}")


class _Socks4Connection:  # pragma: no cover - exercised by live provider probes
    """httpcore connection that is identical to Socks5Connection after setup."""

    def __init__(
        self,
        proxy_origin: Any,
        remote_origin: Any,
        proxy_auth: Any = None,
        ssl_context: Any = None,
        keepalive_expiry: float | None = None,
        http1: bool = True,
        http2: bool = False,
        network_backend: Any = None,
    ) -> None:
        from httpcore._sync.socks_proxy import Socks5Connection

        # Reuse httpcore's connection state and lifecycle methods.  Only the
        # request handshake differs between SOCKS4 and SOCKS5.
        self._delegate = Socks5Connection(
            proxy_origin=proxy_origin,
            remote_origin=remote_origin,
            proxy_auth=proxy_auth,
            ssl_context=ssl_context,
            keepalive_expiry=keepalive_expiry,
            http1=http1,
            http2=http2,
            network_backend=network_backend,
        )

    def handle_request(self, request: Any) -> Any:
        import httpcore
        from httpcore._ssl import default_ssl_context
        from httpcore._sync.http11 import HTTP11Connection
        from httpcore._trace import Trace

        delegate = self._delegate
        timeouts = request.extensions.get("timeout", {})
        sni_hostname = request.extensions.get("sni_hostname", None)
        with delegate._connect_lock:
            if delegate._connection is None:
                try:
                    timeout = timeouts.get("connect", None)
                    kwargs = {
                        "host": delegate._proxy_origin.host.decode("ascii"),
                        "port": delegate._proxy_origin.port,
                        "timeout": timeout,
                    }
                    stream = delegate._network_backend.connect_tcp(**kwargs)
                    _init_socks4_connection(
                        stream,
                        host=delegate._remote_origin.host,
                        port=delegate._remote_origin.port,
                    )
                    if delegate._remote_origin.scheme == b"https":
                        ssl_context = (
                            default_ssl_context()
                            if delegate._ssl_context is None
                            else delegate._ssl_context
                        )
                        ssl_context.set_alpn_protocols(
                            ["http/1.1", "h2"] if delegate._http2 else ["http/1.1"]
                        )
                        stream = stream.start_tls(
                            ssl_context=ssl_context,
                            server_hostname=sni_hostname
                            or delegate._remote_origin.host.decode("ascii"),
                            timeout=timeout,
                        )
                    ssl_object = stream.get_extra_info("ssl_object")
                    http2_negotiated = (
                        ssl_object is not None
                        and ssl_object.selected_alpn_protocol() == "h2"
                    )
                    if http2_negotiated or (delegate._http2 and not delegate._http1):
                        from httpcore._sync.http2 import HTTP2Connection

                        delegate._connection = HTTP2Connection(
                            origin=delegate._remote_origin,
                            stream=stream,
                            keepalive_expiry=delegate._keepalive_expiry,
                        )
                    else:
                        delegate._connection = HTTP11Connection(
                            origin=delegate._remote_origin,
                            stream=stream,
                            keepalive_expiry=delegate._keepalive_expiry,
                        )
                except Exception:
                    delegate._connect_failed = True
                    raise
            elif not delegate._connection.is_available():
                raise httpcore.ConnectionNotAvailable()
        return delegate._connection.handle_request(request)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


class _Socks4Proxy:  # pragma: no cover - exercised by live provider probes
    """ConnectionPool-compatible SOCKS4 proxy for the synchronous HTTPX path."""

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        import httpcore

        proxy_url = kwargs.pop("proxy_url")

        class Socks4ProxyPool(httpcore.ConnectionPool):
            def create_connection(self, origin: Any) -> Any:
                return _Socks4Connection(
                    proxy_origin=self._proxy_url.origin,
                    remote_origin=origin,
                    proxy_auth=None,
                    ssl_context=self._ssl_context,
                    keepalive_expiry=self._keepalive_expiry,
                    http1=self._http1,
                    http2=self._http2,
                    network_backend=self._network_backend,
                )

        pool = Socks4ProxyPool(*args, **kwargs)
        pool._proxy_url = proxy_url
        return pool


class _Socks4HTTPTransport(httpx.HTTPTransport):  # pragma: no cover - live path
    def __init__(self, *, proxy_url: str, **kwargs: Any) -> None:
        import httpcore

        # Build a normal pool first so certificate and limit settings follow
        # the current HTTPX defaults, then swap only its connection pool.
        super().__init__(trust_env=False, **kwargs)
        base_pool = self._pool
        parsed = httpx.URL(proxy_url)
        proxy = httpcore.URL(
            # httpcore's Origin helper only knows SOCKS5 as a proxy scheme;
            # the custom pool performs the actual SOCKS4 handshake below.
            scheme=b"socks5",
            host=parsed.raw_host,
            port=parsed.port,
            target=parsed.raw_path,
        )
        self._pool = _Socks4Proxy(
            proxy_url=proxy,
            ssl_context=base_pool._ssl_context,
            max_connections=base_pool._max_connections,
            max_keepalive_connections=base_pool._max_keepalive_connections,
            keepalive_expiry=base_pool._keepalive_expiry,
            http1=base_pool._http1,
            http2=base_pool._http2,
            retries=base_pool._retries,
            network_backend=base_pool._network_backend,
        )
        base_pool.close()


def chart_http_client(**kwargs: Any) -> httpx.Client:
    """Create the provider client, including the configured SOCKS4 proxy."""
    proxy_url = (os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY") or "").strip()
    if proxy_url.lower().startswith("socks4://"):
        return httpx.Client(
            transport=_Socks4HTTPTransport(proxy_url=proxy_url),
            **kwargs,
        )
    return httpx.Client(**kwargs)


def chart_demo_fallback_enabled() -> bool:
    # Dashboard charts must never disguise a missing database record as a
    # real observation.  Keep the helper for compatibility with older callers
    # but make the policy unconditional; the environment variable is now
    # informational only.
    return False


@lru_cache(maxsize=4)
def _dashboard_database_engine(database_url: str) -> Any:
    """Reuse one SQLAlchemy engine per configured database URL.

    Chart requests are deliberately read-only, but constructing a new engine
    for every six-chart request adds avoidable connection-pool and handshake
    overhead.  The cache remains process-local and needs no new service.
    """
    from sqlmodel import create_engine

    connect_args: dict[str, Any] = {}
    engine_options: dict[str, Any] = {
        "echo": False,
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "connect_args": connect_args,
    }
    if database_url.lower().startswith(("mysql://", "mysql+")):
        # Keep cold dashboard/readiness requests bounded when a local MySQL
        # service is stopped.  The API coroutine timeout cannot interrupt a
        # driver-level connect that is still blocked in its worker thread.
        try:
            connect_timeout = max(1, min(30, int(os.getenv("DATABASE_CONNECT_TIMEOUT", "3"))))
        except (TypeError, ValueError):
            connect_timeout = 3
        connect_args = {"connect_timeout": connect_timeout}
        def bounded(name: str, default: int, minimum: int, maximum: int) -> int:
            try:
                return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
            except (TypeError, ValueError):
                return default

        engine_options.update({
            "pool_size": bounded("DATABASE_POOL_SIZE", 5, 1, 20),
            "max_overflow": bounded("DATABASE_MAX_OVERFLOW", 5, 0, 20),
            "pool_timeout": bounded("DATABASE_POOL_TIMEOUT_SECONDS", 10, 1, 120),
        })
    engine_options["connect_args"] = connect_args
    return create_engine(database_url, **engine_options)

CHART_METRICS = {
    "C01": {"price"},
    "C02": {"price"},
    "C04": {"price"},
    "C05": {"imports", "exports"},
    "C06": {"supply", "demand", "inventory"},
    "C07": {"trade_flow"},
    "C09": {"trade_flow", "usage"},
    "C10": {"price", "imports", "exports"},
    # Weather is only an input to C16.  C11 is a product-risk profile built
    # from price, inventory and imports; requiring weather here made every
    # energy/metal record look incomplete even though the chart never used it.
    "C11": {"price", "inventory", "imports"},
    "C12": {"price"},
    "C13": {"trade_flow"},
    "C14": {"price", "inventory", "imports", "supply", "demand"},
    "C15": {"price"},
    # C16 consumes raw NASA observations and computes its own fixed-baseline
    # anomaly.  ``weather_anomaly`` remains a read-only compatibility alias
    # for old records, but is no longer a source contract.
    "C16": {"price", "weather_temperature", "weather_precipitation"},
    "C17": {"price"},
    # EIA/JODI pressure uses production + imports - exports.  Keep the trade
    # rows in the C18 query plan so a standalone pressure-card request does
    # not silently fall back to production-minus-demand merely because C05
    # was not requested in the same batch.
    "C18": {"supply", "demand", "inventory", "imports", "exports"},
}

CHART_DEPENDENCIES = {
    # Cross-category comparisons must query every configured commodity so a
    # single selected product cannot become the denominator for a ranking or
    # index that is explicitly defined over the whole portfolio.  C04 is a
    # selected-product anomaly chart and therefore has no extra dependency.
    "C02": set(ALL_COMMODITIES),
    "C12": set(ALL_COMMODITIES),
    "C15": set(ENERGY_COMMODITIES + CROP_COMMODITIES),
    "C16": set(CROP_COMMODITIES),
}

CATALOG_METRICS = {
    "price", "imports", "exports", "supply", "demand", "inventory",
    "production", "usage", "weather_temperature", "weather_precipitation", "trade_flow",
}

DEFAULT_SOURCE_URLS = {
    "eia": "https://www.eia.gov/opendata/documentation.php",
    "usda_psd": "https://stgapps.fas.usda.gov/opendatawebv2/",
    "usda_ers": "https://www.ers.usda.gov/data-products/feed-grains-database/feed-grains-yearbook-tables",
    "fao": "https://www.fao.org/faostat/en/",
    "yahoo_finance": "https://finance.yahoo.com/",
    "comtrade": "https://unstats.un.org/unsd/api/",
    "comtrade_monthly": "https://comtradeapi.un.org/data/v1/get/C/M/HS",
    "customs_cn": "https://english.customs.gov.cn/",
    "usgs": "https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information",
    "usgs_mcs": "https://www.usgs.gov/centers/national-minerals-information-center/iron-ore-statistics-and-information",
    "world_bank": "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/world-bank-commodities-price-data-the-pink-sheet",
    "open_meteo": "https://open-meteo.com/en/docs/historical-weather-api",
    "nasa_power": "https://power.larc.nasa.gov/docs/services/api/temporal/daily/",
    "jodi": "https://www.jodidata.org/",
}

# A single source registry keeps the provenance shown by the UI consistent
# with the source IDs stored in ``material_records``.  The existing wire
# fields (``source`` and ``sourceUrls``) remain unchanged; consumers that need
# human-readable provenance can use ``meta.sources``.
SOURCE_REGISTRY = {
    "yahoo_finance": {
        "label": "Yahoo Finance",
        "type": "market",
        "frequency": "daily",
        "methodology": "公开市场期货收盘价，按图表统一单位换算",
        "url": DEFAULT_SOURCE_URLS["yahoo_finance"],
    },
    "eia": {
        "label": "美国能源信息署 EIA · 美国口径",
        "type": "official",
        "frequency": "weekly/monthly",
        "methodology": "EIA 美国能源市场代理口径；价格、供需、消费、进出口和库存按官方发布频率保留原始观测，不代表中国或全球总量",
        "url": DEFAULT_SOURCE_URLS["eia"],
    },
    "usda_psd": {
        "label": "美国农业部 USDA PSD",
        "type": "official",
        "frequency": "annual",
        "methodology": "全球供需平衡表年度值，不向月度插值",
        "url": DEFAULT_SOURCE_URLS["usda_psd"],
    },
    "usda_ers": {
        "label": "美国农业部 USDA ERS 年鉴",
        "type": "official",
        "frequency": "annual/quarterly",
        "methodology": "USDA ERS Feed Grains/Oil Crops 年鉴的美国口径原始表；营销年度季度值按表内季度起始月落位，严禁把季度值插值为月度",
        "url": DEFAULT_SOURCE_URLS["usda_ers"],
    },
    "fao": {
        "label": "联合国粮农组织 FAOSTAT",
        "type": "official",
        "frequency": "annual",
        "methodology": "FAOSTAT 公布的周期性农产品统计",
        "url": DEFAULT_SOURCE_URLS["fao"],
    },
    "comtrade": {
        "label": "UN Comtrade",
        "type": "official",
        "frequency": "monthly/annual",
        "methodology": "按报告国、伙伴国和贸易方向汇总的货值/重量",
        "url": DEFAULT_SOURCE_URLS["comtrade"],
    },
    "customs_cn": {
        "label": "中国海关总署",
        "type": "official",
        "frequency": "monthly",
        "methodology": "中国海关详细查询导出的月度进出口及伙伴流向；累计值不入库，原始单位统一换算为 metric_ton",
        "url": DEFAULT_SOURCE_URLS["customs_cn"],
    },
    "world_bank": {
        "label": "世界银行 Pink Sheet",
        "type": "official",
        "frequency": "monthly",
        "methodology": "世界银行商品价格月度序列",
        "url": DEFAULT_SOURCE_URLS["world_bank"],
    },
    "open_meteo": {
        "label": "Open-Meteo",
        "type": "weather",
        "frequency": "daily",
        "methodology": "仅作为 NASA POWER 的独立质量对照源；不与正式 NASA 序列按日期平均或拼接",
        "url": DEFAULT_SOURCE_URLS["open_meteo"],
    },
    "nasa_power": {
        "label": "NASA POWER",
        "type": "official",
        "frequency": "daily",
        "methodology": "正式气象主源：NASA POWER 基于 MERRA-2/GEOS-IT 网格再分析的固定产区日均温度（°C）与日降水（mm）；按 1991—2020 同期基准计算异常 Z-score",
        "url": DEFAULT_SOURCE_URLS["nasa_power"],
    },
    "jodi": {
        "label": "JODI Oil/Gas World Database",
        "type": "official",
        "frequency": "monthly",
        "methodology": "JODI 参与经济体月度油气生产、需求、库存和进出口；按选定国家/地区保留原始发布频率和单位，不将国家值冒充全球总量",
        "url": DEFAULT_SOURCE_URLS["jodi"],
    },
    "usgs": {
        "label": "美国地质调查局 USGS",
        "type": "official",
        "frequency": "annual",
        "methodology": "铁矿石年度生产、表观消费、进出口和库存统计",
        "url": DEFAULT_SOURCE_URLS["usgs"],
    },
    "usgs_mcs": {
        "label": "美国地质调查局 USGS MCS · 美国口径",
        "type": "official",
        "frequency": "annual",
        "methodology": "USGS Mineral Commodity Summaries 铁矿石年度美国生产、进出口、表观消费、年末库存和单位价值；供需指标仅按同一年度原始字段透明算术推导",
        "url": DEFAULT_SOURCE_URLS["usgs_mcs"],
    },
    "mysql": {
        "label": "内部数据仓库",
        "type": "warehouse",
        "frequency": "provider",
        "methodology": "读取已归一化并带证据编号的物资数据记录",
        "url": None,
    },
    "demo": {
        "label": "本地演示数据",
        "type": "demo",
        "frequency": "synthetic",
        "methodology": "仅用于接口不可用时的界面演示，不代表真实观测",
        "url": None,
    },
}

# Yahoo Finance's public chart endpoint supplies daily futures closes without a
# separate API key.  Agricultural futures are quoted in US cents per bushel;
# the factors below convert them to the dashboard's USD/metric-ton unit.
MARKET_PRICE_SPECS = {
    "corn": {
        "symbol": "ZC=F",
        "market": "CBOT",
        "source_unit": "US cents/bushel",
        "conversion_factor": 0.393684,
    },
    "soybean": {
        "symbol": "ZS=F",
        "market": "CBOT",
        "source_unit": "US cents/bushel",
        "conversion_factor": 0.367437,
    },
    "crude_oil": {
        "symbol": "CL=F",
        "market": "NYMEX",
        "source_unit": "USD/barrel",
        "conversion_factor": 1.0,
    },
    "natural_gas": {
        "symbol": "NG=F",
        "market": "NYMEX",
        "source_unit": "USD/MMBtu",
        "conversion_factor": 1.0,
    },
    "iron_ore": {
        "symbol": "TIO=F",
        "market": "CME",
        "source_unit": "USD/ton",
        "conversion_factor": 1.0,
    },
}

# The USDA PSD REST endpoint is preferred when an api.data.gov key is
# configured.  The legacy SOAP endpoint remains the no-key/back-up path.
# Codes are PSD commodity codes, not HS trade codes.
USDA_PSD_URL = "https://apps.fas.usda.gov/PSDExternalAPIService/svcPSD_AMIS.asmx"
USDA_PSD_API_BASE = "https://api.data.gov/usda/fas"
USDA_PSD_CODES = {
    "corn": "0440000",
    "soybean": "2222000",
}

# USDA ERS publishes machine-readable annual files behind the public data
# product pages.  These are intentionally separate from PSD: PSD is the
# global annual balance-sheet source, while ERS provides a US-only quarterly
# series that fills the cadence gap without changing the geographic meaning.
USDA_ERS_FEED_GRAINS_URL = "https://www.ers.usda.gov/media/5766/feed-grains-yearbook-tables-all-years.csv?v=32619"
USDA_ERS_OIL_CROPS_URL = "https://www.ers.usda.gov/media/5218/all-tables-oil-crops-yearbook.csv?v=88306"
USDA_ERS_BUSHEL_TO_KG = {
    "corn": 25.401172,
    "soybean": 27.215542,
}

# Direct Pink Sheet workbook.  Deployments can override it, but a missing
# environment variable must not silently disable the official iron-ore price
# adapter.
WORLD_BANK_DATA_URL = "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx"
USGS_IRON_ORE_DATA_URL = "https://d9-wret.s3.us-west-2.amazonaws.com/assets/palladium/production/s3fs-public/media/files/ds140-iron_ore-2021.xlsx"
USGS_IRON_ORE_HISTORICAL_RELEASE_DATE = "2024-06-04"
USGS_MCS_ITEM_ID = "696a75d5d4be0228872d3bf8"
USGS_MCS_DEFAULT_RELEASE_DATE = "2026-02-06"
USGS_SCIENCEBASE_API = "https://www.sciencebase.gov/catalog/item"
JODI_OIL_CSV_URL = "https://www.jodidata.org/_resources/files/downloads/oil-data/world_primary_csv.zip?iid=180"
JODI_GAS_CSV_URL = "https://www.jodidata.org/jodi-publisher/gas/25/GAS_world_NewFormat.zip"
NASA_POWER_BASE_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"

# UN Comtrade preview is public and is sufficient for the dashboard's annual
# import/export and trade-flow views.  The optional subscription key can still
# be supplied for the higher-volume endpoint.
COMTRADE_CODES = {
    "corn": "1005",
    "soybean": "1201",
    "crude_oil": "2709",
    "natural_gas": "2711",
    "iron_ore": "2601",
}

# The official World Bank Pink Sheet workbook publishes these monthly price
# columns in the ``Monthly Prices`` sheet.  Keep the aliases here because the
# workbook header is a provider label, not our internal commodity id.
WORLD_BANK_PRICE_COLUMNS = {
    "crude_oil": ("Crude oil, average", "Crude oil, Brent", "Crude oil, WTI"),
    "natural_gas": ("Natural gas, US", "Natural gas index"),
    "soybean": ("Soybeans", "Soybean"),
    "corn": ("Maize", "Corn"),
    "iron_ore": ("Iron ore, cfr spot", "Iron Ore, cfr spot", "Iron Ore"),
}

# Pink Sheet prices are kept in the provider's published basis where that
# basis carries material meaning.  In particular, iron ore is quoted in
# dollars per dry metric ton (dmt), not an unspecified generic ton.  The
# remaining dashboard units stay compatible with the historical public
# contract while the exact provider unit is retained in raw_metadata.
WORLD_BANK_PRICE_UNITS = {
    "crude_oil": "USD/barrel",
    "natural_gas": "USD/MMBtu",
    "soybean": "USD/ton",
    "corn": "USD/ton",
    "iron_ore": "USD/dmt",
}
WORLD_BANK_SOURCE_UNITS = {
    "crude_oil": "$/bbl",
    "natural_gas": "$/mmbtu",
    "soybean": "$/mt",
    "corn": "$/mt",
    "iron_ore": "$/dmt",
}

# Data contracts used by the backfill planner.  The chart API remains
# database-only; this table only decides which external adapter is allowed to
# run when an administrator invokes the backfill command.  ``frequency`` is
# the provider's real cadence and is never used to manufacture observations at
# a finer cadence.
DATA_SOURCE_RULES: dict[str, dict[str, dict[str, Any]]] = {
    "corn": {
        "price": {"source": "world_bank", "fallback": [], "frequency": "monthly", "unit": COMMODITY_UNITS["corn"]},
        "imports": {"source": "comtrade", "fallback": ["customs_cn"], "frequency": "monthly/annual", "unit": "metric_ton"},
        "exports": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
        "trade_flow": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
        "supply": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "demand": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "inventory": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "usage": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "weather_temperature": {"source": "nasa_power", "fallback": [], "frequency": "daily", "unit": "°C"},
        "weather_precipitation": {"source": "nasa_power", "fallback": [], "frequency": "daily", "unit": "mm"},
    },
    "soybean": {
        "price": {"source": "world_bank", "fallback": [], "frequency": "monthly", "unit": COMMODITY_UNITS["soybean"]},
        "imports": {"source": "comtrade", "fallback": ["customs_cn"], "frequency": "monthly/annual", "unit": "metric_ton"},
        "exports": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
        "trade_flow": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
        "supply": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "demand": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "inventory": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "usage": {"source": "usda_psd", "fallback": ["usda_ers"], "frequency": "annual", "unit": "1000 MT"},
        "weather_temperature": {"source": "nasa_power", "fallback": [], "frequency": "daily", "unit": "°C"},
        "weather_precipitation": {"source": "nasa_power", "fallback": [], "frequency": "daily", "unit": "mm"},
    },
}
for _energy in ENERGY_COMMODITIES:
    _price_source = "world_bank" if _energy == "crude_oil" else "eia"
    _price_fallback = ["eia"] if _energy == "crude_oil" else ["world_bank"]
    DATA_SOURCE_RULES[_energy] = {
        "price": {"source": _price_source, "fallback": _price_fallback, "frequency": "monthly", "unit": COMMODITY_UNITS[_energy]},
        "imports": {"source": "eia", "fallback": ["jodi", "comtrade", "customs_cn"], "frequency": "monthly", "unit": "provider"},
        "exports": {"source": "eia", "fallback": ["jodi", "comtrade"], "frequency": "monthly", "unit": "provider"},
        "trade_flow": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
        "supply": {"source": "eia", "fallback": ["jodi", "usda_psd"], "frequency": "monthly", "unit": "provider"},
        "demand": {"source": "eia", "fallback": ["jodi", "usda_psd"], "frequency": "monthly", "unit": "provider"},
        "inventory": {"source": "eia", "fallback": ["jodi"], "frequency": "weekly/monthly", "unit": "provider"},
        "usage": {"source": "eia", "fallback": ["jodi"], "frequency": "monthly", "unit": "provider"},
    }
DATA_SOURCE_RULES["iron_ore"] = {
    "price": {"source": "world_bank", "fallback": [], "frequency": "monthly", "unit": WORLD_BANK_PRICE_UNITS["iron_ore"]},
    "imports": {"source": "comtrade", "fallback": ["customs_cn"], "frequency": "monthly/annual", "unit": "metric_ton"},
    "exports": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
    "trade_flow": {"source": "comtrade", "fallback": [], "frequency": "monthly/annual", "unit": "metric_ton"},
    "supply": {"source": "usgs_mcs", "fallback": ["usgs"], "frequency": "annual", "unit": "metric_ton"},
    "demand": {"source": "usgs_mcs", "fallback": ["usgs"], "frequency": "annual", "unit": "metric_ton"},
    "inventory": {"source": "usgs_mcs", "fallback": ["usgs"], "frequency": "annual", "unit": "metric_ton"},
    "usage": {"source": "usgs_mcs", "fallback": ["usgs"], "frequency": "annual", "unit": "metric_ton"},
}

NOT_APPLICABLE_METRICS = {
    (commodity, metric)
    for commodity in ALL_COMMODITIES
    if commodity not in CROP_COMMODITIES
    for metric in ("weather_temperature", "weather_precipitation", "weather_anomaly")
}

_FETCH_LOCK = threading.RLock()
_CATALOG_LOCK = threading.RLock()
_CATALOG_CACHE: list[dict[str, Any]] = []
_CATALOG_CACHE_AT: datetime | None = None
_CATALOG_TTL_SECONDS = 1800


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _external_fetch_enabled() -> bool:
    return os.getenv("CHART_EXTERNAL_FETCH", "true").strip().lower() not in {
        "0", "false", "no", "off", "disabled",
    }


def metric_is_applicable(commodity: str, metric: str) -> bool:
    """Return whether a metric is meaningful for a commodity.

    Applicability is separate from availability: a non-crop weather metric is
    not a failed fetch and must not be retried on every incremental run.
    """
    return (str(commodity), str(metric)) not in NOT_APPLICABLE_METRICS


def source_rule(commodity: str, metric: str) -> dict[str, Any]:
    return dict(DATA_SOURCE_RULES.get(str(commodity), {}).get(str(metric), {}))


def _utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _utc_naive(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        return _utc_naive(datetime.fromisoformat(text))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:10], fmt)
        except ValueError:
            continue
    return None


def _number(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        value = value.replace(",", "").strip()
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _sha256(value: Any) -> str:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _record_id(source: str, commodity: str, metric: str, period: datetime, dimensions: Any = "") -> str:
    key = "|".join((source, commodity, metric, period.isoformat(), json.dumps(dimensions, ensure_ascii=False, sort_keys=True, default=str)))
    return _sha256(key)[:32]


def _stable_record_dimensions(region: str | None, raw_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Return only identity dimensions that survive upstream revisions.

    Values, units, release metadata and conversion details are deliberately
    excluded: changing any of those should update the existing observation,
    not create a second record and a new Evidence ID.
    """
    metadata = raw_metadata or {}
    dimensions: dict[str, Any] = {"region": region}
    for key in (
        "reporterCode",
        "partnerCode",
        "originCode",
        "destinationCode",
        "flow",
        "cmdCode",
        "motCode",
        "country_code",
        "attribute",
        "usage",
        "segment",
        # Weather natural keys must remain distinct when a provider changes
        # model, timezone or grid point.  Revisions to the value itself still
        # update the same observation.
        "latitude",
        "longitude",
        "timezone",
        "model",
    ):
        value = metadata.get(key)
        if value not in (None, ""):
            dimensions[key] = str(value)
    return dimensions


def _trade_measure_key(unit: Any, raw_metadata: dict[str, Any] | None = None) -> str:
    """Classify a trade observation as a value or a physical quantity.

    Comtrade exposes both ``primaryValue`` (money) and net weight (quantity),
    while older dashboard imports stored both under the same metric name.  The
    measure is part of the observation identity so the two cannot be treated
    as revisions of one another or be added together.
    """
    metadata = raw_metadata or {}
    explicit = metadata.get("tradeMeasure") or metadata.get("trade_measure") or metadata.get("measure")
    explicit_text = str(explicit or "").strip().lower()
    if explicit_text:
        if any(token in explicit_text for token in ("value", "amount", "usd", "dollar", "金额", "价值")):
            return "value"
        if any(token in explicit_text for token in ("quantity", "weight", "ton", "kg", "数量", "重量")):
            return "quantity"
    if metadata.get("quantityField") or str(metadata.get("sourceUnit") or "").strip().lower() in {
        "kg", "kgs", "kilogram", "kilograms", "metric_ton", "metric ton", "ton", "tons",
    }:
        return "quantity"
    unit_text = str(unit or "").strip().lower()
    if unit_text in {"usd", "$", "dollar", "us dollar", "us dollars"} or unit_text.startswith("usd/"):
        return "value"
    return "quantity"


def _trade_frequency_key(source_url: Any, raw_metadata: dict[str, Any] | None = None) -> str:
    """Return a stable cadence dimension for legacy and current trade rows."""
    metadata = raw_metadata or {}
    frequency = str(metadata.get("frequency") or "").strip().lower()
    if frequency in {"daily", "weekly", "monthly", "quarterly", "annual", "yearly", "year"}:
        return "annual" if frequency in {"yearly", "year"} else frequency
    url = str(source_url or "").upper()
    if "/C/M/" in url or "/M/HS" in url:
        return "monthly"
    if "/C/A/" in url or "/A/HS" in url:
        return "annual"
    return "provider"


def _record_identity_dimensions(
    *,
    source: Any,
    metric: Any,
    unit: Any,
    region: str | None,
    source_url: Any,
    raw_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    dimensions = _stable_record_dimensions(region, raw_metadata)
    if str(metric or "").strip().lower() in TRADE_METRICS:
        dimensions.update({
            "tradeFrequency": _trade_frequency_key(source_url, raw_metadata),
            "tradeMeasure": _trade_measure_key(unit, raw_metadata),
            "tradeUnit": str(unit or "").strip().lower(),
        })
    return dimensions


def _evidence_id(record_id: str) -> str:
    return f"evidence-{_sha256(record_id)[:24]}"


def _first_value(row: dict[str, Any], *names: str) -> Any:
    lowered = {str(key).lower(): value for key, value in row.items()}
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
        if name.lower() in lowered and lowered[name.lower()] not in (None, ""):
            return lowered[name.lower()]
    return None


def _period_points(year: int, period: str) -> list[str]:
    if period == "year":
        return [str(item) for item in range(chart_history_start_year(), year + 1)]
    if period == "quarter":
        return [f"{year}.Q{index}" for index in range(1, 5)]
    return [f"{year}.{index:02d}" for index in range(1, 13)]


def _period_label(period_value: datetime, frequency: str) -> str:
    if frequency == "year":
        return str(period_value.year)
    if frequency == "quarter":
        return f"{period_value.year}.Q{((period_value.month - 1) // 3) + 1}"
    return f"{period_value.year}.{period_value.month:02d}"


def _marketing_year_bounds(value: Any) -> tuple[int, int] | None:
    text = re.sub(r"\s+", "", str(value or ""))
    match = re.search(r"((?:19|20)\d{2})(?:/((?:19|20)?\d{2}))?", text)
    if not match:
        return None
    start = int(match.group(1))
    raw_end = match.group(2)
    if raw_end:
        end = int(raw_end) if len(raw_end) == 4 else (start // 100) * 100 + int(raw_end)
    else:
        end = start + 1
    return start, end


def _marketing_year_label(value: Any) -> str | None:
    """Return an ERS marketing-year label without converting it to a CY label."""
    bounds = _marketing_year_bounds(value)
    if not bounds:
        return None
    start, end = bounds
    return f"MY {start}/{end % 100:02d}"


def _marketing_year_quarter(metadata: dict[str, Any], period_value: datetime) -> int | None:
    text = str(metadata.get("providerPeriod") or metadata.get("timeperiod") or "").lower()
    match = re.search(r"\bq\s*([1-4])\b", text)
    if match:
        return int(match.group(1))
    for token, quarter in (("sep", 1), ("sept", 1), ("dec", 2), ("mar", 3), ("june", 4), ("jun", 4)):
        if token in text:
            return quarter
    if period_value.month in {9, 10, 11}:
        return 1
    if period_value.month in {12, 1, 2}:
        return 2
    if period_value.month in {3, 4, 5}:
        return 3
    if period_value.month in {6, 7, 8}:
        return 4
    return None


def _ers_period_label(row: dict[str, Any], period_value: datetime, requested_period: str) -> str | None:
    if str(row.get("source") or "").strip().lower() != "usda_ers":
        return None
    metadata = row.get("raw_metadata") or {}
    market_year = metadata.get("marketingYear") or metadata.get("marketing_year")
    label = _marketing_year_label(market_year)
    if not label:
        return None
    frequency = str(metadata.get("frequency") or "").lower()
    if requested_period == "quarter" and frequency in {"quarter", "quarterly"}:
        quarter = _marketing_year_quarter(metadata, period_value)
        return f"{label} Q{quarter}" if quarter else label
    return label


def _window(year: int, period: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    current = _utc_naive(now or datetime.now(timezone.utc))
    if year == current.year:
        end = current.replace(microsecond=0)
    else:
        end = datetime(year, 12, 31, 23, 59, 59)
    if period == "year":
        return datetime(chart_history_start_year(), 1, 1), end
    # One previous year is retained so the backend can calculate a true YoY
    # value for the selected year without asking the frontend for hidden data.
    return datetime(year - 1, 1, 1), end


def _date_in_selected_year(value: datetime, year: int, period: str) -> bool:
    if period == "year":
        # Annual views expose the configured public history window.  Older
        # observations may be present solely as a hidden statistical warm-up
        # and must not leak into chart dates when selected_only=True.
        return chart_history_start_year() <= value.year <= year
    return value.year == year


def _is_rate_unit(unit: str | None) -> bool:
    """Return whether a unit describes a rate rather than a period total.

    Several EIA series are published as ``MBBL/D`` (daily barrels).  Adding
    twelve daily rates and still labelling the result ``MBBL/D`` would inflate
    an annual point by roughly twelve times.  Keep this deliberately narrow:
    units such as ``USD/barrel`` and ``MMCF`` are not rates merely because
    they contain a slash or represent a flow concept.
    """
    normalized = re.sub(r"[\s_]+", "", str(unit or "").upper())
    return "/D" in normalized or "/DAY" in normalized or "PERDAY" in normalized or normalized.endswith("DAILY")


def _aggregate(values: list[float], metric: str, unit: str | None = None) -> float:
    if not values:
        return 0.0
    if metric in {
        "imports",
        "exports",
        "production",
        "trade_flow",
        "supply",
        "demand",
        "usage",
        "weather_precipitation",
    }:
        if metric != "weather_precipitation" and _is_rate_unit(unit):
            return sum(values) / len(values)
        return sum(values)
    if metric == "inventory":
        return values[-1]
    return sum(values) / len(values)


def _rolling_stats(values: list[float], period: int = 5) -> dict[str, list[float]]:
    ma: list[float] = []
    upper: list[float] = []
    lower: list[float] = []
    z: list[float] = []
    for index, value in enumerate(values):
        sample = values[max(0, index - period + 1): index + 1]
        average = sum(sample) / max(len(sample), 1)
        variance = sum((item - average) ** 2 for item in sample) / max(len(sample), 1)
        deviation = math.sqrt(variance)
        ma.append(round(average, 4))
        upper.append(round(average + deviation * 2, 4))
        lower.append(round(average - deviation * 2, 4))
        z.append(round((value - average) / deviation, 4) if deviation > 1e-9 else 0.0)
    return {"ma": ma, "upper": upper, "lower": lower, "z": z}


def _historical_stats(
    values: list[float | None],
    *,
    window: int = 24,
    min_samples: int = 12,
    threshold: float = 2.0,
) -> dict[str, list[float | None]]:
    """Calculate a historical, pre-period deviation score.

    The dashboard's A1/A4 definition uses the observations *before* the
    current point, rather than allowing the current value to influence its
    own baseline.  Values before the minimum sample count remain null so a
    short history cannot manufacture an apparent anomaly.
    """
    means: list[float | None] = []
    stds: list[float | None] = []
    upper: list[float | None] = []
    lower: list[float | None] = []
    zscores: list[float | None] = []
    for index, value in enumerate(values):
        current_value = values[index]
        if current_value is None or not math.isfinite(float(current_value)):
            means.append(None)
            stds.append(None)
            upper.append(None)
            lower.append(None)
            zscores.append(None)
            continue
        sample = [
            float(item)
            for item in values[max(0, index - window):index]
            if item is not None and math.isfinite(float(item))
        ]
        if len(sample) < min_samples:
            means.append(None)
            stds.append(None)
            upper.append(None)
            lower.append(None)
            zscores.append(None)
            continue
        average = sum(sample) / len(sample)
        variance = sum((item - average) ** 2 for item in sample) / max(len(sample) - 1, 1)
        deviation = math.sqrt(variance)
        means.append(round(average, 4))
        stds.append(round(deviation, 4))
        upper.append(round(average + deviation * threshold, 4))
        lower.append(round(average - deviation * threshold, 4))
        zscores.append(round((float(current_value) - average) / deviation, 4) if deviation > 1e-9 else 0.0)
    return {"ma": means, "upper": upper, "lower": lower, "z": zscores}


def _changes(values: list[float], dates: list[str], full_dates: list[str], full_values: list[float]) -> tuple[list[float | None], list[float | None]]:
    previous_by_date = {str(item): value for item, value in zip(full_dates, full_values)}

    def previous_period_key(text: str) -> str | None:
        month_match = re.match(r"^(\d{4})\.(\d{2})$", text)
        if month_match:
            item_year, item_month = int(month_match.group(1)), int(month_match.group(2))
            if item_month == 1:
                return f"{item_year - 1}.12"
            return f"{item_year}.{item_month - 1:02d}"
        quarter_match = re.match(r"^(\d{4})\.Q([1-4])$", text)
        if quarter_match:
            item_year, quarter = int(quarter_match.group(1)), int(quarter_match.group(2))
            return f"{item_year - 1}.Q4" if quarter == 1 else f"{item_year}.Q{quarter - 1}"
        if text.isdigit():
            return str(int(text) - 1)
        return None

    mom: list[float | None] = []
    yoy: list[float | None] = []
    for index, value in enumerate(values):
        text = str(dates[index])
        previous = previous_by_date.get(previous_period_key(text))
        mom.append(round((value / previous - 1) * 100, 4) if previous not in (None, 0) else None)
        match = re.match(r"^(\d{4})\.(\d{2}|Q\d)$", text)
        prior_key = None
        if match:
            prior_key = f"{int(match.group(1)) - 1}.{match.group(2)}"
        elif text.isdigit():
            prior_key = str(int(text) - 1)
        prior = previous_by_date.get(prior_key) if prior_key else None
        yoy.append(round((value / prior - 1) * 100, 4) if prior not in (None, 0) else None)
    return mom, yoy


def _pearson(left: list[float], right: list[float]) -> float:
    count = min(len(left), len(right))
    if count < 2:
        return 0.0
    x = left[-count:]
    y = right[-count:]
    mean_x = sum(x) / count
    mean_y = sum(y) / count
    numerator = sum((a - mean_x) * (b - mean_y) for a, b in zip(x, y))
    denominator_x = math.sqrt(sum((a - mean_x) ** 2 for a in x))
    denominator_y = math.sqrt(sum((b - mean_y) ** 2 for b in y))
    return numerator / (denominator_x * denominator_y) if denominator_x and denominator_y else 0.0


def _rank_values(values: list[float]) -> list[float]:
    ordered = sorted(enumerate(values), key=lambda item: item[1])
    ranks = [0.0] * len(values)
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][1] == ordered[index][1]:
            end += 1
        rank = (index + 1 + end) / 2
        for position in range(index, end):
            ranks[ordered[position][0]] = rank
        index = end
    return ranks


def _spearman(left: list[float], right: list[float]) -> float:
    count = min(len(left), len(right))
    if count < 2:
        return 0.0
    return _pearson(_rank_values(left[-count:]), _rank_values(right[-count:]))


def _normal_two_sided_pvalue(correlation: float, sample_count: int) -> float | None:
    if sample_count < 3 or not math.isfinite(float(correlation)):
        return None
    absolute = min(0.999999, abs(float(correlation)))
    fisher_z = math.atanh(absolute) * math.sqrt(max(sample_count - 3, 1))
    return round(math.erfc(fisher_z / math.sqrt(2)), 6)


def _lagged_pair(left: list[float], right: list[float], lag: int) -> tuple[list[float], list[float]]:
    if lag < 0:
        return left[-lag:], right[:lag]
    if lag > 0:
        return left[:-lag], right[lag:]
    return left, right


def _block_bootstrap_interval(
    left: list[float],
    right: list[float],
    *,
    statistic: Callable[[list[float], list[float]], float],
    seed: int,
    iterations: int = 300,
) -> dict[str, Any] | None:
    """Return a deterministic moving-block bootstrap 95% interval."""
    count = min(len(left), len(right))
    if count < 3:
        return None
    x = left[-count:]
    y = right[-count:]
    block_length = max(2, min(8, count // 4 or 2))
    randomizer = random.Random(seed)
    estimates: list[float] = []
    starts = list(range(max(1, count - block_length + 1)))
    if not starts:
        starts = [0]
    for _ in range(max(50, int(iterations))):
        indices: list[int] = []
        while len(indices) < count:
            start = randomizer.choice(starts)
            indices.extend((start + offset) % count for offset in range(block_length))
        indices = indices[:count]
        sample_x = [x[index] for index in indices]
        sample_y = [y[index] for index in indices]
        if len(set(sample_x)) < 2 or len(set(sample_y)) < 2:
            continue
        estimate = statistic(sample_x, sample_y)
        if math.isfinite(float(estimate)):
            estimates.append(float(estimate))
    if not estimates:
        return None
    estimates.sort()
    low = estimates[max(0, int((len(estimates) - 1) * 0.025))]
    high = estimates[min(len(estimates) - 1, int((len(estimates) - 1) * 0.975))]
    return {
        "level": 0.95,
        "lower": round(low, 4),
        "upper": round(high, 4),
        "method": "moving_block_bootstrap",
        "blockLength": block_length,
        "resamples": len(estimates),
    }


def _correlation_diagnostics(left: list[float], right: list[float], *, max_lag: int = 3, seed: int = 17) -> dict[str, Any]:
    pairs: list[tuple[float, float]] = []
    for x, y in zip(left, right):
        try:
            left_value, right_value = float(x), float(y)
        except (TypeError, ValueError):
            continue
        if math.isfinite(left_value) and math.isfinite(right_value):
            pairs.append((left_value, right_value))
    sample_count = len(pairs)
    result: dict[str, Any] = {
        "sampleCount": sample_count,
        "minSamples": 12,
        "pearson": None,
        "spearman": None,
        "correlation": None,
        "lag": None,
        "pValue": None,
        "confidenceInterval": None,
        "multiLag": [],
        "status": "insufficient_samples" if sample_count < 12 else "insufficient_variance",
        "method": "first_difference_or_log_return; Pearson/Spearman; moving-block-bootstrap-95%",
    }
    if sample_count < 12:
        return result
    x = [item[0] for item in pairs]
    y = [item[1] for item in pairs]
    if len(set(x)) < 2 or len(set(y)) < 2:
        return result
    usable_lag = min(max(0, int(max_lag)), max(0, sample_count - 12))
    lag_results: list[dict[str, Any]] = []
    for lag in range(-usable_lag, usable_lag + 1):
        lag_x, lag_y = _lagged_pair(x, y, lag)
        if len(lag_x) < 12 or len(set(lag_x)) < 2 or len(set(lag_y)) < 2:
            continue
        pearson = round(_pearson(lag_x, lag_y), 4)
        spearman = round(_spearman(lag_x, lag_y), 4)
        lag_results.append({
            "lag": lag,
            "sampleCount": len(lag_x),
            "pearson": pearson,
            "spearman": spearman,
            "pValue": _normal_two_sided_pvalue(pearson, len(lag_x)),
        })
    if not lag_results:
        return result
    correction_count = len(lag_results)
    for item in lag_results:
        if item.get("pValue") is not None:
            item["pValueAdjusted"] = round(min(1.0, float(item["pValue"]) * correction_count), 6)
    best = max(lag_results, key=lambda item: abs(float(item["pearson"])))
    lag_x, lag_y = _lagged_pair(x, y, int(best["lag"]))
    result.update({
        "pearson": best["pearson"],
        "spearman": best["spearman"],
        "correlation": best["pearson"],
        "lag": best["lag"],
        "pValue": best.get("pValueAdjusted"),
        "confidenceInterval": {
            "pearson": _block_bootstrap_interval(lag_x, lag_y, statistic=_pearson, seed=seed),
            "spearman": _block_bootstrap_interval(lag_x, lag_y, statistic=_spearman, seed=seed + 1),
        },
        "multiLag": lag_results,
        "status": "computed",
    })
    return result


def _log_return_series(values: list[float]) -> list[float | None]:
    """Return percentage log returns without filling invalid observations."""
    result: list[float | None] = [None]
    for previous, current in zip(values, values[1:]):
        if (
            previous is None
            or current is None
            or not math.isfinite(float(previous))
            or not math.isfinite(float(current))
            or float(previous) <= 0
            or float(current) <= 0
        ):
            result.append(None)
        else:
            result.append(round(math.log(float(current) / float(previous)) * 100, 8))
    return result


def _difference_series(values: list[float]) -> list[float | None]:
    """Return first differences without bridging missing observations."""
    result: list[float | None] = [None]
    for previous, current in zip(values, values[1:]):
        if (
            previous is None
            or current is None
            or not math.isfinite(float(previous))
            or not math.isfinite(float(current))
        ):
            result.append(None)
        else:
            result.append(round(float(current) - float(previous), 8))
    return result


def _best_lag(
    left: list[float],
    right: list[float],
    max_lag: int = 3,
    *,
    min_lag: int | None = None,
    min_samples: int = 3,
) -> dict[str, float | int]:
    """Return the strongest lagged Pearson relationship.

    ``min_lag`` lets callers constrain the direction of a lead/lag test.  C15
    uses ``0..6`` because only energy-leading-food relationships are in scope;
    the default keeps the historical symmetric behaviour used by C10.
    ``min_samples`` prevents a high correlation from being selected from a
    tiny overlap after shifting the two series.
    """
    lower_lag = -max_lag if min_lag is None else max(-max_lag, int(min_lag))
    upper_lag = max_lag
    best: dict[str, float | int] = {"lag": 0, "r": _pearson(left, right)}
    for lag in range(lower_lag, upper_lag + 1):
        if lag < 0:
            x, y = left[-lag:], right[:lag]
        elif lag > 0:
            x, y = left[:-lag], right[lag:]
        else:
            x, y = left, right
        if min(len(x), len(y)) < min_samples:
            continue
        relation = _pearson(x, y)
        if abs(relation) > abs(float(best["r"])):
            best = {"lag": lag, "r": relation}
    return {"lag": int(best["lag"]), "r": round(float(best["r"]), 4)}


def _weather_climate_anomalies(
    current_temperature: dict[str, Any],
    current_precipitation: dict[str, Any],
    full_temperature: dict[str, Any],
    full_precipitation: dict[str, Any],
    *,
    period: str,
    baseline_start: int = 1991,
    baseline_end: int = 2020,
    min_years: int = 20,
    overview: bool = False,
) -> dict[str, Any]:
    """Compute temperature and precipitation anomalies from fixed history.

    The aggregation is already performed by ``_series`` at the requested
    frequency.  Baselines are grouped by calendar month/quarter for monthly
    and quarterly views; annual views use the annual distribution.  The
    current observation is never included in its own baseline.  For an
    all-history overview, each displayed reference-year observation gets its
    own leave-one-out baseline instead of excluding the whole reference window.
    """
    def finite_map(item: dict[str, Any]) -> dict[str, float]:
        return {
            str(date): float(value)
            for date, value in zip(item.get("dates", []), item.get("values", []))
            if value is not None and math.isfinite(float(value))
        }

    temp_full = finite_map(full_temperature)
    rain_full = finite_map(full_precipitation)
    temp_current = [str(value) for value in current_temperature.get("dates", [])]
    rain_current = [str(value) for value in current_precipitation.get("dates", [])]
    dates = [value for value in temp_current if value in rain_current]
    # Keep a temperature-only date when precipitation is unavailable; the
    # frontend renders the missing precipitation bar as a gap instead of 0.
    dates = temp_current or rain_current

    def period_bucket(label: str) -> str | None:
        match = re.match(r"^(\d{4})\.(\d{2}|Q[1-4])$", label)
        if not match:
            match = re.match(r"^(\d{4})$", label)
        if not match:
            return None
        if period == "month":
            return match.group(2) if match.lastindex and match.group(2) else None
        if period == "quarter":
            token = match.group(2) if match.lastindex and match.group(2) else None
            return token if token and token.startswith("Q") else None
        return "year"

    def baseline(
        values: dict[str, float],
        exclude_labels: set[str],
    ) -> tuple[dict[str, tuple[float, float, int]], bool]:
        buckets: defaultdict[str, list[float]] = defaultdict(list)
        for label, value in values.items():
            # A selected observation can fall inside the 1991—2020 reference
            # window (notably when the selected year is 2020).  Exclude it so
            # the anomaly is not partially normalized by its own value.
            if label in exclude_labels:
                continue
            match = re.match(r"^(\d{4})(?:\.(\d{2}|Q[1-4]))?$", label)
            if not match:
                continue
            year_value = int(match.group(1))
            if not baseline_start <= year_value <= baseline_end:
                continue
            bucket = period_bucket(label)
            if bucket:
                buckets[bucket].append(value)
        result: dict[str, tuple[float, float, int]] = {}
        sufficient = True
        for bucket, sample in buckets.items():
            if len(sample) < min_years:
                sufficient = False
                continue
            mean = sum(sample) / len(sample)
            std = math.sqrt(sum((item - mean) ** 2 for item in sample) / max(len(sample) - 1, 1))
            result[bucket] = (mean, std, len(sample))
        return result, sufficient

    def baseline_samples(values: dict[str, float]) -> dict[str, list[tuple[str, float]]]:
        """Group fixed-reference observations while retaining their labels.

        An all-history request uses the same series for both the displayed
        observations and the reference window.  Retaining labels lets that
        path exclude only the observation currently being normalised instead
        of accidentally excluding the complete 1991—2020 window at once.
        """
        buckets: defaultdict[str, list[tuple[str, float]]] = defaultdict(list)
        for label, value in values.items():
            match = re.match(r"^(\d{4})(?:\.(\d{2}|Q[1-4]))?$", str(label))
            if not match:
                continue
            year_value = int(match.group(1))
            if not baseline_start <= year_value <= baseline_end:
                continue
            bucket = period_bucket(str(label))
            if bucket:
                buckets[bucket].append((str(label), value))
        return buckets

    def baseline_stats(sample: list[float]) -> tuple[float, float, int] | None:
        if len(sample) < min_years:
            return None
        mean = sum(sample) / len(sample)
        std = math.sqrt(sum((item - mean) ** 2 for item in sample) / max(len(sample) - 1, 1))
        return mean, std, len(sample)

    def annual_baseline(
        values: dict[str, float],
        label: str,
    ) -> tuple[float, float, int] | None:
        """Build the annual reference for one displayed year.

        For an annual view ``_series`` returns the complete historical
        sequence so the chart can show every available year.  Reusing the
        monthly/quarterly ``exclude_labels`` set in that case would remove
        *all* 1991--2020 observations from the fixed baseline.  Exclude only
        the observation represented by the current label, preserving the
        promised no-self-normalisation rule while keeping annual C16
        renderable.
        """
        sample = []
        for candidate, value in values.items():
            match = re.match(r"^(\d{4})(?:\.(?:\d{2}|Q[1-4]))?$", str(candidate))
            if not match:
                continue
            candidate_year = int(match.group(1))
            if baseline_start <= candidate_year <= baseline_end and str(candidate) != str(label):
                sample.append(value)
        if len(sample) < min_years:
            return None
        mean = sum(sample) / len(sample)
        std = math.sqrt(sum((item - mean) ** 2 for item in sample) / max(len(sample) - 1, 1))
        return mean, std, len(sample)

    temp_map = finite_map(current_temperature)
    rain_map = finite_map(current_precipitation)
    annual_temperature_baseline: dict[str, tuple[float, float, int]] = {}
    annual_precipitation_baseline: dict[str, tuple[float, float, int]] = {}
    overview_temperature_baseline: dict[str, tuple[float, float, int]] = {}
    overview_precipitation_baseline: dict[str, tuple[float, float, int]] = {}
    if period == "year":
        annual_temperature_baseline = {
            label: entry
            for label in dates
            if (entry := annual_baseline(temp_full, label)) is not None
        }
        annual_precipitation_baseline = {
            label: entry
            for label in dates
            if (entry := annual_baseline(rain_full, label)) is not None
        }
        # Keep the existing bucket-shaped metadata contract.  The actual
        # annual calculations below use the per-label entries so each year
        # excludes its own observation when it falls inside the baseline.
        temp_base = {"year": next(iter(annual_temperature_baseline.values()))} if annual_temperature_baseline else {}
        rain_base = {"year": next(iter(annual_precipitation_baseline.values()))} if annual_precipitation_baseline else {}
        temp_sufficient = not temp_map or len(annual_temperature_baseline) == len({label for label in dates if label in temp_map})
        rain_sufficient = not rain_map or len(annual_precipitation_baseline) == len({label for label in dates if label in rain_map})
    elif overview:
        # In an all-history view every reference-year label is also visible.
        # Build the shared metadata from the complete fixed window, then use
        # a per-label sample for the actual Z-score so only that observation
        # is removed from its own calendar bucket.
        temp_samples = baseline_samples(temp_full)
        rain_samples = baseline_samples(rain_full)

        def overview_baseline(
            samples: dict[str, list[tuple[str, float]]],
        ) -> tuple[
            dict[str, tuple[float, float, int]],
            bool,
            dict[str, tuple[float, float, int]],
        ]:
            base: dict[str, tuple[float, float, int]] = {}
            by_label: dict[str, tuple[float, float, int]] = {}
            sufficient = True
            for bucket, entries in samples.items():
                stats = baseline_stats([value for _, value in entries])
                if stats is None:
                    sufficient = False
                    continue
                base[bucket] = stats
            for label in dates:
                bucket = period_bucket(label)
                if not bucket or bucket not in samples:
                    continue
                sample = [
                    value
                    for candidate, value in samples[bucket]
                    if candidate != label
                ]
                stats = baseline_stats(sample)
                if stats is not None:
                    by_label[label] = stats
            return base, sufficient, by_label

        temp_base, temp_sufficient, overview_temperature_baseline = overview_baseline(temp_samples)
        rain_base, rain_sufficient, overview_precipitation_baseline = overview_baseline(rain_samples)
    else:
        temp_base, temp_sufficient = baseline(temp_full, set(temp_current))
        rain_base, rain_sufficient = baseline(rain_full, set(rain_current))
    temperature_z: list[float | None] = []
    precipitation_z: list[float | None] = []
    required_temp_buckets = {period_bucket(label) for label in dates if period_bucket(label) and label in temp_map}
    required_rain_buckets = {period_bucket(label) for label in dates if period_bucket(label) and label in rain_map}
    for label in dates:
        bucket = period_bucket(label)
        temp_entry = (
            annual_temperature_baseline.get(label)
            if period == "year"
            else overview_temperature_baseline.get(label)
            if overview
            else temp_base.get(bucket)
            if bucket
            else None
        )
        rain_entry = (
            annual_precipitation_baseline.get(label)
            if period == "year"
            else overview_precipitation_baseline.get(label)
            if overview
            else rain_base.get(bucket)
            if bucket
            else None
        )
        temperature_z.append(
            round((temp_map[label] - temp_entry[0]) / temp_entry[1], 4)
            if label in temp_map and temp_entry and temp_entry[1] > 1e-9 else None
        )
        precipitation_z.append(
            round((rain_map[label] - rain_entry[0]) / rain_entry[1], 4)
            if label in rain_map and rain_entry and rain_entry[1] > 1e-9 else None
        )
    issues = []
    if not temp_sufficient:
        issues.append({"code": "INSUFFICIENT_BASELINE", "severity": "error", "message": "温度 1991—2020 基准样本不足 20 年"})
    if not rain_sufficient:
        issues.append({"code": "INSUFFICIENT_BASELINE", "severity": "error", "message": "降水 1991—2020 基准样本不足 20 年"})
    if required_temp_buckets - set(temp_base):
        issues.append({"code": "INSUFFICIENT_BASELINE", "severity": "error", "message": "当前温度统计期缺少 1991—2020 同期基准"})
    if required_rain_buckets - set(rain_base):
        issues.append({"code": "INSUFFICIENT_BASELINE", "severity": "error", "message": "当前降水统计期缺少 1991—2020 同期基准"})
    return {
        "dates": dates,
        "temperatureZ": temperature_z,
        "precipitationZ": precipitation_z,
        "extremeCount": sum(
            1 for left, right in zip(temperature_z, precipitation_z)
            if (left is not None and abs(left) >= 2) or (right is not None and abs(right) >= 2)
        ),
        "climateBaseline": {
            "start": baseline_start,
            "end": baseline_end,
            "minYears": min_years,
            "frequency": period,
            "temperatureSamples": {key: value[2] for key, value in temp_base.items()},
            "precipitationSamples": {key: value[2] for key, value in rain_base.items()},
        },
        "qualityIssues": issues,
    }


def _clamp(value: float, low: float = 0, high: float = 100) -> float:
    return round(min(high, max(low, value)), 4)


def _supply_gap_pressure(supply: float | None, demand: float | None) -> tuple[float | None, float | None]:
    """Return the comparable deficit rate and its 0-100 pressure score.

    A relative deficit is unit invariant: a 10% shortage has the same meaning
    whether the provider reports tonnes or barrels. Demand is the reference
    requirement, so the signed rate is ``(demand - supply) / |demand|`` and is
    returned in percentage points. Fifteen percent shortage maps to full
    pressure; a surplus contributes no shortage pressure and remains visible
    through the signed rate.
    """
    if supply is None or demand is None:
        return None, None
    supply_value = float(supply)
    demand_value = float(demand)
    if not math.isfinite(supply_value) or not math.isfinite(demand_value):
        return None, None
    denominator = abs(demand_value) if abs(demand_value) > 1e-9 else abs(supply_value)
    if denominator <= 1e-9:
        return None, None
    gap_ratio = (demand_value - supply_value) / denominator
    pressure = _clamp(max(gap_ratio, 0.0) / 0.15 * 100)
    return round(gap_ratio * 100, 8), pressure


def _unit_key(value: Any) -> str:
    return re.sub(r"[\s_]+", "", str(value or "").strip().casefold())


def _same_measurement_unit(left: Any, right: Any) -> bool:
    left_key = _unit_key(left)
    right_key = _unit_key(right)
    return bool(left_key and right_key and left_key == right_key)


def _period_ordinal(label: Any) -> tuple[str, int] | None:
    """Return a comparable ordinal for the dashboard's time labels."""
    text = str(label or "").strip()
    month = re.match(r"^(\d{4})\.(\d{2})$", text)
    if month:
        return "month", int(month.group(1)) * 12 + int(month.group(2))
    quarter = re.match(r"^(\d{4})\.Q([1-4])$", text, re.IGNORECASE)
    if quarter:
        return "quarter", int(quarter.group(1)) * 4 + int(quarter.group(2))
    marketing_quarter = re.match(r"^MY\s+(\d{4})/\d{2}\s+Q([1-4])$", text, re.IGNORECASE)
    if marketing_quarter:
        return "marketing_quarter", int(marketing_quarter.group(1)) * 4 + int(marketing_quarter.group(2))
    marketing_year = re.match(r"^MY\s+(\d{4})/\d{2}$", text, re.IGNORECASE)
    if marketing_year:
        return "marketing_year", int(marketing_year.group(1))
    if re.match(r"^\d{4}$", text):
        return "year", int(text)
    return None


def _adjacent_period(previous: Any, current: Any) -> bool:
    previous_ordinal = _period_ordinal(previous)
    current_ordinal = _period_ordinal(current)
    return bool(
        previous_ordinal
        and current_ordinal
        and previous_ordinal[0] == current_ordinal[0]
        and current_ordinal[1] == previous_ordinal[1] + 1
    )


def _c18_inventory_basis(
    stocks: list[float | None],
    demand: list[float | None],
    *,
    inventory_unit: str | None,
    flow_unit: str | None,
) -> tuple[list[float | None], str]:
    """Choose a stock basis without comparing incompatible physical units.

    When ending stocks and demand are the same period-total unit, the
    stock-to-use ratio is the stable cross-year quantity.  Daily flow rates
    and stock levels are deliberately not divided even if a provider happens
    to reuse a textual unit, so an unsafe rate/stock ratio cannot enter C18.
    """
    comparable = _same_measurement_unit(inventory_unit, flow_unit) and not _is_rate_unit(flow_unit)
    basis: list[float | None] = []
    for stock, required in zip(stocks, demand):
        stock_value = _number(stock)
        required_value = _number(required)
        if stock_value is None:
            basis.append(None)
        elif comparable:
            basis.append(
                stock_value / abs(required_value)
                if required_value is not None and abs(required_value) > 1e-9
                else None
            )
        else:
            basis.append(stock_value)
    return basis, "stock_to_use_ratio" if comparable else "inventory_level"


def _c18_supply_pressure_series(
    source: str | None,
    dates: list[str],
    supply: list[float | None],
    demand: list[float | None],
    stock: list[float | None],
    *,
    min_samples: int,
    imports: list[float | None] | None = None,
    exports: list[float | None] | None = None,
) -> tuple[list[float | None], list[float | None], list[str | None], str]:
    """Build C18's supply component with source-aware balance semantics.

    A PSD/ERS/MCS total-supply number includes opening stock while its
    consumption number may omit exports.  Calling their difference a shortage
    would manufacture a structural surplus.  For those balance-sheet sources
    use the adjacent-period fall in ending stocks relative to demand.  Other
    sources keep the explicit relative supply-minus-demand fallback.  EIA/JODI
    production and demand rows can additionally use same-source imports and
    exports when supplied, so ordinary net imports are not misclassified as a
    shortage.  If the first retained balance-sheet observation has no
    preceding stock, expose a one-point relative-gap fallback and leave
    inventory pressure unavailable.
    """
    source_key = str(source or "").strip().lower()
    use_stock_depletion = source_key in C18_STOCK_BALANCE_SOURCES
    use_net_trade = (
        source_key in C18_NET_FLOW_SOURCES
        and isinstance(imports, list)
        and isinstance(exports, list)
    )
    used_net_trade = False
    gap_rate: list[float | None] = []
    direct_score: list[float | None] = []
    methods: list[str | None] = []
    previous_stock: float | None = None
    previous_date: str | None = None
    for index, (label, left, right, current_stock) in enumerate(zip(dates, supply, demand, stock)):
        if use_net_trade:
            supply_value = _number(left)
            import_value = _number(imports[index]) if index < len(imports) else None
            export_value = _number(exports[index]) if index < len(exports) else None
            if supply_value is not None and import_value is not None and export_value is not None:
                rate, score = _supply_gap_pressure(
                    supply_value + import_value - export_value,
                    right,
                )
                gap_rate.append(rate)
                direct_score.append(score)
                methods.append("net_supply_balance" if score is not None else None)
                used_net_trade = used_net_trade or score is not None
                continue

        if not use_stock_depletion:
            rate, score = _supply_gap_pressure(left, right)
            gap_rate.append(rate)
            direct_score.append(score)
            methods.append("relative_gap" if score is not None else None)
            continue

        stock_value = _number(current_stock)
        rate = None
        score = None
        method = None
        if (
            stock_value is not None
            and previous_stock is not None
            and previous_date is not None
            and _adjacent_period(previous_date, label)
        ):
            demand_value = _number(right)
            if demand_value is not None and abs(demand_value) > 1e-9:
                rate = round((previous_stock - stock_value) / abs(demand_value) * 100, 8)
                score = _clamp(max(rate, 0.0) / 15.0 * 100)
                method = "inventory_depletion_relative" if score is not None else None
        elif stock_value is not None and previous_stock is None:
            # The first public annual release may have no preceding stock in
            # the retained source window (the configured history begins at
            # 2020 for the bundled PSD/MCS data).  Keep the chart useful by
            # exposing a clearly labelled, one-point supply/demand fallback;
            # inventory pressure remains unavailable until a real prior-only
            # baseline exists.  This branch is never used after a valid stock
            # observation, so it cannot replace an ordinary depletion series.
            rate, score = _supply_gap_pressure(left, right)
            method = "relative_gap_initial" if score is not None else None
        gap_rate.append(rate)
        direct_score.append(score)
        methods.append(method)
        if stock_value is None:
            previous_stock = None
            previous_date = None
        else:
            previous_stock = stock_value
            previous_date = str(label)

    positive_rates = [rate if rate is not None and rate > 0 else None for rate in gap_rate]
    historical_scores = _prior_percentile_series(positive_rates, min_samples=min_samples)
    scores: list[float | None] = []
    resolved_methods: list[str | None] = []
    for rate, direct, historical, method in zip(gap_rate, direct_score, historical_scores, methods):
        if rate is not None and rate > 0 and historical is not None:
            scores.append(historical)
            resolved_methods.append("historical_percentile")
        else:
            scores.append(direct)
            resolved_methods.append(method)
    rate_basis = (
        "supply_plus_net_trade_minus_demand"
        if used_net_trade
        else "ending_inventory_depletion_over_demand" if use_stock_depletion else "supply_minus_demand"
    )
    return gap_rate, scores, resolved_methods, rate_basis


def _inventory_pressure_score(zscore: float | None) -> float | None:
    """Map inventory deviation to pressure with the economically correct sign."""
    if zscore is None or not math.isfinite(float(zscore)):
        return None
    # Low inventory (negative Z) raises pressure; high inventory lowers it.
    # Two standard deviations below history therefore maps to 80/100.
    return _clamp(50 - float(zscore) * 15)


def _empirical_percentile(value: float | None, history: Iterable[float | None]) -> float | None:
    """Percentile rank against prior observations, invariant to units.

    Use a mid-rank plotting position instead of returning literal 0/100 for
    the smallest/largest history value.  The adjustment is still an empirical
    percentile, but keeps a short valid baseline from manufacturing saturated
    pressure scores that look like hard alarms merely because of rank ties.
    """
    if value is None or not math.isfinite(float(value)):
        return None
    sample = sorted(float(item) for item in history if item is not None and math.isfinite(float(item)))
    if not sample:
        return None
    less = sum(item < float(value) for item in sample)
    equal = sum(item == float(value) for item in sample)
    plotting_position = (less + equal * 0.5 + 0.5) / (len(sample) + 1)
    return round(min(99.99, max(0.01, plotting_position * 100)), 4)


def _prior_percentile_series(values: list[float | None], *, min_samples: int) -> list[float | None]:
    result: list[float | None] = []
    for index, value in enumerate(values):
        history = values[:index]
        valid = [item for item in history if item is not None and math.isfinite(float(item))]
        result.append(_empirical_percentile(value, valid) if len(valid) >= min_samples else None)
    return result


def _normalize_index(values: list[float], base: float = 100) -> list[float]:
    first = next((value for value in values if math.isfinite(value) and value != 0), 1)
    return [round(value / first * base, 4) for value in values]


def _frequency_label(value: Any) -> str:
    frequency = str(value or "").strip().lower()
    return {
        "daily": "日度",
        "weekly": "周度",
        "monthly": "月度",
        "quarterly": "季度",
        "annual": "年度",
        "yearly": "年度",
        "year": "年度",
        "provider": "提供方频率",
        "synthetic": "演示",
    }.get(frequency, str(value or "提供方频率"))


def _c18_snapshot_frequency(value: Any) -> str:
    """Normalize a C06 snapshot cadence for the C18 repair path."""
    frequency = str(value or "").strip().lower()
    if frequency in {"annual", "yearly", "year"}:
        return "year"
    if frequency in {"quarterly", "quarter"}:
        return "quarter"
    if frequency in {"monthly", "month"}:
        return "month"
    return "month"


def _c18_snapshot_metric_values(values: Any, length: int) -> list[float | None]:
    """Return a numeric array aligned to a snapshot's date labels."""
    raw = values if isinstance(values, list) else []
    return [
        _number(raw[index]) if index < len(raw) else None
        for index in range(max(0, int(length)))
    ]


def build_c18_snapshot_from_c06(
    c06_chart: dict[str, Any] | None,
    *,
    commodity: str,
    year: int | str,
    period: str,
    scope: str | None = None,
) -> dict[str, Any] | None:
    """Recalculate C18 from a real C06 balance snapshot.

    Older desktop snapshots contain the source-backed C06 supply/demand/
    ending-stock arrays but an empty C18 payload from the pre-v5 calculator.
    This adapter lets the API repair that narrow compatibility gap without
    treating annual observations as monthly values.  It deliberately keeps
    the inventory component ``None`` until a prior same-cadence baseline is
    present, while exposing a one-point supply score for the first release.
    """
    if not isinstance(c06_chart, dict):
        return None
    source_meta = dict(c06_chart.get("meta") or {})
    if source_meta.get("isDemo") or source_meta.get("qualityStatus") == "invalid":
        return None
    dates_raw = c06_chart.get("dates")
    if not isinstance(dates_raw, list) or not dates_raw:
        return None
    dates = [str(item) for item in dates_raw]
    length = len(dates)
    supply = _c18_snapshot_metric_values(c06_chart.get("supply"), length)
    demand = _c18_snapshot_metric_values(c06_chart.get("demand"), length)
    stock = _c18_snapshot_metric_values(c06_chart.get("stock"), length)
    if not any(value is not None for values in (supply, demand, stock) for value in values):
        return None

    effective_frequency = str(
        source_meta.get("effectiveFrequency")
        or source_meta.get("frequency")
        or "",
    ).strip().lower()
    calculation_period = _c18_snapshot_frequency(effective_frequency)
    min_samples = {
        "month": 24,
        "quarter": 8,
        "year": C18_ANNUAL_BASELINE_SAMPLES,
    }[calculation_period]
    source = str(source_meta.get("source") or "").strip().lower()
    if not source:
        source = next(
            (
                str(item.get("id") or "").strip().lower()
                for item in (source_meta.get("sources") or [])
                if isinstance(item, dict) and item.get("id")
            ),
            "",
        )
    gap_rate, gap_score, gap_method, gap_rate_basis = _c18_supply_pressure_series(
        source,
        dates,
        supply,
        demand,
        stock,
        min_samples=min_samples,
    )
    flow_unit = str(c06_chart.get("flowUnit") or c06_chart.get("unit") or "")
    inventory_unit = str(c06_chart.get("inventoryUnit") or "")
    inventory_basis_full, inventory_basis = _c18_inventory_basis(
        stock,
        demand,
        inventory_unit=inventory_unit,
        flow_unit=flow_unit,
    )
    inventory_percentile = _prior_percentile_series(
        inventory_basis_full,
        min_samples=min_samples,
    )
    inventory_stats = _historical_stats(
        inventory_basis_full,
        window=24,
        min_samples=min_samples,
    )
    inventory_z = list(inventory_stats.get("z") or [])
    if len(inventory_z) < length:
        inventory_z.extend([None] * (length - len(inventory_z)))
    inventory_pressure = [
        round(100 - float(value), 4) if value is not None else None
        for value in inventory_percentile
    ]
    composite = [
        round(float(gap) * 0.58 + float(inventory) * 0.42, 4)
        if gap is not None and inventory is not None else None
        for gap, inventory in zip(gap_score, inventory_pressure)
    ]

    requested_frequency = {
        "month": "monthly",
        "quarter": "quarterly",
        "year": "annual",
    }.get(period, "monthly")
    effective_frequency_label = {
        "month": "monthly",
        "quarter": "quarterly",
        "year": "annual",
    }[calculation_period]
    frequency_matches = calculation_period == ("year" if period == "year" else period)
    metric_values = {"supply": supply, "demand": demand, "inventory": stock}
    missing_metrics = sorted(
        metric
        for metric, values in metric_values.items()
        if not any(value is not None for value in values)
    )
    available_dates = [
        date
        for date, values in zip(dates, zip(supply, demand, stock))
        if any(value is not None for value in values)
    ]
    latest_date = source_meta.get("latestAvailableDate") or (available_dates[-1] if available_dates else None)
    snapshot_meta = dict(source_meta)
    snapshot_meta.update({
        "calculationVersion": DASHBOARD_CALCULATION_VERSION,
        "requestedCommodity": str(commodity),
        "requestedYear": year,
        "requestedPeriod": period,
        "requestedFrequency": requested_frequency,
        "effectiveFrequency": effective_frequency_label,
        "frequency": effective_frequency_label,
        "timeBasis": effective_frequency_label,
        "coverage": "complete" if frequency_matches and not missing_metrics else "snapshotFallback",
        "fallbackReason": (
            None
            if frequency_matches and not missing_metrics
            else "requested frequency has no same-frequency observations; using annual public release"
            if calculation_period == "year"
            else "C18 snapshot recalculated with the current pressure model"
        ),
        "missingMetrics": missing_metrics,
        "qualityStatus": "warning",
        "isDemo": False,
        "isPartial": bool(source_meta.get("isPartial")),
        "snapshotRepair": "c18_from_c06_balance_snapshot",
        "snapshotYear": str(year) if calculation_period == "year" and len(dates) == 1 else source_meta.get("snapshotYear"),
        "effectiveDataPeriod": str(latest_date) if latest_date is not None else None,
        "latestAvailableDate": latest_date,
        "granularity": effective_frequency_label,
        "selectedScope": source_meta.get("selectedScope") or scope,
        "scopeApplied": bool(source_meta.get("scopeApplied") or scope),
        "availableScopes": list(source_meta.get("availableScopes") or []),
        "recommendedAlternative": RECOMMENDED_ALTERNATIVES.get("C18"),
        "sampleCount": len(available_dates),
        "modelVersion": "pressure-v3-provisional",
        "scoreVersion": "pressure-v3-provisional",
        "modelStatus": "provisional",
        "modelApprovalRequired": True,
        "parameterState": "provisional_unreviewed",
        "weights": {"supplyGap": 0.58, "inventory": 0.42},
        "methodology": "资产负债表型来源使用相邻期末库存下降/需求计算供给侧压力；首个观测缺少上一期库存时保留明确标记的供需缺口回退；其他来源使用同单位供需相对缺口；库存基准不足时综合分数为 null",
        "method": {
            "baseline": "prior_same_frequency",
            "minSamples": min_samples,
            "weights": {"supplyGap": 0.58, "inventory": 0.42},
            "gapRateDenominator": "absolute_demand",
            "gapRateUnit": "percent",
            "gapRateBasis": gap_rate_basis,
            "supplyBalanceSources": sorted(C18_STOCK_BALANCE_SOURCES),
            "supplyBalanceFormula": "(prior_ending_inventory-current_ending_inventory)/absolute_demand" if gap_rate_basis == "ending_inventory_depletion_over_demand" else "(demand-supply)/absolute_demand",
            "supplyFallback": "relative_gap_initial_when_prior_ending_inventory_missing" if gap_rate_basis == "ending_inventory_depletion_over_demand" else "relative_gap_score",
            "initialObservationFallback": "relative_gap_when_no_prior_ending_inventory",
            "inventoryBasis": inventory_basis,
            "inventoryPressureFormula": "1-prior_percentile(ending_inventory/demand)" if inventory_basis == "stock_to_use_ratio" else "1-prior_percentile(ending_inventory)",
            "missingInventoryComposite": "null",
            "weightsAreProvisional": True,
            "shortageCap": 0.15,
            "shortageCapStatus": "provisional",
            "flowUnit": flow_unit,
            "inventoryUnit": inventory_unit,
            "unitPolicy": "supply_demand_same_flow_unit; same_unit_inventory_uses_stock_to_use_ratio; otherwise_inventory_percentile_only",
            "scoreVersion": "pressure-v3-provisional",
        },
    })
    quality_issues = list(snapshot_meta.get("qualityIssues") or [])
    quality_issues.append(_quality_issue(
        "C18_SNAPSHOT_REPAIRED",
        "C18 已依据同一真实供需/库存快照重新计算；库存基准不足时仅展示供需压力",
        severity="warning",
    ))
    snapshot_meta["qualityIssues"] = _merge_quality_issues(quality_issues)
    source_ids = list(snapshot_meta.get("sourceRecordIds") or [])
    snapshot_meta["metricCoverage"] = {
        f"{commodity}.{metric}": {
            "coverage": "available" if values and any(value is not None for value in values) else "unavailable",
            "frequency": effective_frequency_label if values and any(value is not None for value in values) else None,
            "latestAvailableDate": latest_date if values and any(value is not None for value in values) else None,
            "tradeMeasure": None,
        }
        for metric, values in metric_values.items()
    }
    snapshot_meta["sources"] = [
        {
            **item,
            "coverage": snapshot_meta["coverage"],
            "qualityStatus": "warning",
            "qualityIssues": snapshot_meta["qualityIssues"],
        }
        for item in (source_meta.get("sources") or [])
        if isinstance(item, dict)
    ]
    if not snapshot_meta["sources"] and source:
        snapshot_meta["sources"] = [{"id": source, "coverage": snapshot_meta["coverage"], "qualityStatus": "warning", "qualityIssues": snapshot_meta["qualityIssues"]}]
    return {
        "dates": dates,
        "values": composite,
        "composite": composite,
        "supplyGap": gap_score,
        "supplyGapRate": gap_rate,
        "supplyGapScoreMethod": gap_method,
        "supplyGapRateBasis": gap_rate_basis,
        "inventoryPressure": inventory_pressure,
        "inventoryZ": inventory_z,
        "inventoryBasis": inventory_basis,
        "unit": "/ 100",
        "flowUnit": flow_unit,
        "inventoryUnit": inventory_unit,
        "meta": snapshot_meta,
        "sourceRecordIds": source_ids,
    }


def _source_descriptor(source: str, rows: list[dict[str, Any]], *, coverage: str) -> dict[str, Any]:
    unique_rows: list[dict[str, Any]] = []
    seen_records: set[str] = set()
    for row in rows:
        record_id = str(row.get("record_id") or "")
        if record_id and record_id in seen_records:
            continue
        if record_id:
            seen_records.add(record_id)
        unique_rows.append(row)
    rows = unique_rows
    config = SOURCE_REGISTRY.get(source, {
        "label": source,
        "type": "external",
        "frequency": "provider",
        "methodology": "来源元数据由数据记录提供",
        "url": DEFAULT_SOURCE_URLS.get(source),
    })
    periods = [_parse_datetime(row.get("period")) for row in rows]
    periods = [item for item in periods if item is not None]
    fetched = [_parse_datetime(row.get("fetched_at")) for row in rows]
    fetched = [item for item in fetched if item is not None]
    frequencies = {
        _trade_frequency_key(row.get("source_url"), row.get("raw_metadata") or {})
        if str(row.get("metric_type") or "").strip().lower() in TRADE_METRICS
        else str((row.get("raw_metadata") or {}).get("frequency") or config.get("frequency") or "provider")
        for row in rows
    }
    frequency_order = ("daily", "weekly", "monthly", "quarterly", "annual", "yearly", "year", "provider", "synthetic")
    selected_frequency = next(
        (item for item in frequency_order if item in frequencies),
        config.get("frequency"),
    )
    urls = [str(row.get("source_url")) for row in rows if row.get("source_url")]
    units = [str(row.get("unit")) for row in rows if row.get("unit")]
    provenance = [row.get("raw_metadata") or {} for row in rows]
    # Legacy database rows may have ``region=WORLD`` but a stale
    # ``geo_scale=country`` value.  Prefer the normalized scope resolver so
    # provenance cards describe the same geography used by the calculation.
    geo_scopes = sorted({record_scope(row) for row in rows if record_scope(row)})
    trade_measures = sorted({
        _trade_measure_key(row.get("unit"), row.get("raw_metadata") or {})
        for row in rows
        if str(row.get("metric_type") or "").strip().lower() in TRADE_METRICS
    })
    release_dates = sorted({str(item.get("releaseDate") or item.get("release_date") or "").strip() for item in provenance if item.get("releaseDate") or item.get("release_date")})
    formulas = sorted({str(item.get("formula") or "").strip() for item in provenance if item.get("formula")})
    file_hashes = sorted({str(item.get("fileHash") or item.get("file_hash") or "").strip() for item in provenance if item.get("fileHash") or item.get("file_hash")})
    derived = any(bool(item.get("derived")) for item in provenance)
    data_as_of = max(periods).date().isoformat() if periods else None
    retrieved_at = max(fetched).isoformat() if fetched else None
    return {
        "id": source,
        "label": config.get("label", source),
        "url": next(iter(dict.fromkeys(urls)), config.get("url")),
        "type": config.get("type", "external"),
        "frequency": _frequency_label(selected_frequency),
        "unit": next(iter(dict.fromkeys(units)), None),
        "dataAsOf": data_as_of,
        "retrievedAt": retrieved_at,
        "coverage": coverage,
        "methodology": config.get("methodology", "来源元数据由数据记录提供"),
        "recordCount": len(rows),
        # Additive provenance fields.  Keep them on each source descriptor so
        # a chart with several independent sections can explain each scope
        # without changing the legacy source/sourceUrls fields.
        "geoScope": ", ".join(geo_scopes) if geo_scopes else None,
        "tradeMeasure": trade_measures[0] if len(trade_measures) == 1 else "mixed" if trade_measures else None,
        "releaseDate": max(release_dates, default=None),
        "derived": derived,
        "formula": "; ".join(formulas) if formulas else None,
        "fileHash": ", ".join(file_hashes) if file_hashes else None,
    }


QUALITY_ERROR_CODES = frozenset({
    "INVALID_PROVIDER_VALUE",
    "AMBIGUOUS_SOURCE_ROW",
    "UNIT_MISMATCH",
    "DUPLICATE_NATURAL_KEY",
    "INSUFFICIENT_BASELINE",
    "MIXED_GEO_SCOPE",
    "SOURCE_MISMATCH",
    "MISSING_REQUIRED_METRIC",
})


def _quality_issue(
    code: str,
    message: str,
    *,
    severity: str = "error",
    row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "message": message,
        "sourceIds": [str(row.get("source"))] if row and row.get("source") else [],
        "metricIds": [str(row.get("metric_type"))] if row and row.get("metric_type") else [],
        "recordIds": [str(row.get("record_id"))] if row and row.get("record_id") else [],
    }


def _record_quality_issues(row: dict[str, Any]) -> list[dict[str, Any]]:
    metadata = row.get("raw_metadata") or {}
    metric = str(row.get("metric_type") or "").strip().lower()
    issues: list[dict[str, Any]] = []
    ignored_legacy_trade_unit_issue = False
    raw_issues = metadata.get("qualityIssues") or metadata.get("quality_issues") or []
    if isinstance(raw_issues, dict):
        raw_issues = [raw_issues]
    for issue in raw_issues:
        if isinstance(issue, dict):
            code = str(issue.get("code") or "INVALID_PROVIDER_VALUE")
            message = str(issue.get("message") or "来源记录质量校验失败")
            # Older versions grouped annual/monthly Comtrade rows and USD/kg
            # rows under one natural key, then persisted this error on the
            # surviving row.  Trade measure and cadence are now identity
            # dimensions, so that legacy marker is no longer a reason to drop
            # an otherwise finite, traceable observation.
            if (
                metric in TRADE_METRICS
                and code == "UNIT_MISMATCH"
                and any(token in message.lower() for token in ("自然键", "natural key", "同一指标", "多个单位"))
            ):
                ignored_legacy_trade_unit_issue = True
                continue
            issues.append({
                "code": code,
                "severity": str(issue.get("severity") or "error"),
                "message": message,
                "sourceIds": list(issue.get("sourceIds") or ([str(row.get("source"))] if row.get("source") else [])),
                "metricIds": list(issue.get("metricIds") or ([str(row.get("metric_type"))] if row.get("metric_type") else [])),
                "recordIds": list(issue.get("recordIds") or ([str(row.get("record_id"))] if row.get("record_id") else [])),
            })
    if str(metadata.get("qualityStatus") or "").lower() == "invalid" and not issues and not ignored_legacy_trade_unit_issue:
        issues.append(_quality_issue("INVALID_PROVIDER_VALUE", "来源记录被标记为 invalid", row=row))
    value = _number(row.get("value"))
    if row.get("value") is not None and value is None:
        issues.append(_quality_issue("INVALID_PROVIDER_VALUE", "记录值不是有限数字", row=row))
    if metric in {"imports", "exports", "trade_flow"} and value is not None and value < 0:
        issues.append(_quality_issue("INVALID_PROVIDER_VALUE", "进出口原始量必须为非负值；镜像方向仅由图表绘制", row=row))
    if metric == "weather_temperature":
        raw = metadata.get("rawValue", metadata.get("rawTemperature", row.get("value")))
        numeric = _number(raw)
        if numeric is None or numeric == -999 or not -90 <= numeric <= 60:
            issues.append(_quality_issue("INVALID_PROVIDER_VALUE", "气温缺测码或超出 [-90, 60]°C", row=row))
    elif metric == "weather_precipitation":
        raw = metadata.get("rawValue", metadata.get("rawPrecipitation", row.get("value")))
        numeric = _number(raw)
        if numeric is None or numeric == -999 or numeric < 0:
            issues.append(_quality_issue("INVALID_PROVIDER_VALUE", "降水缺测码或小于 0", row=row))
    # Keep issue codes unique per record while preserving the first message.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for issue in issues:
        unique.setdefault((str(issue.get("code")), str(issue.get("message"))), issue)
    return list(unique.values())


def _merge_quality_issues(*issues: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for group in issues:
        for issue in group:
            if not isinstance(issue, dict):
                continue
            key = (str(issue.get("code") or ""), str(issue.get("message") or ""))
            existing = merged.get(key)
            if existing is None:
                merged[key] = {**issue, "sourceIds": list(issue.get("sourceIds") or []), "metricIds": list(issue.get("metricIds") or []), "recordIds": list(issue.get("recordIds") or [])}
            else:
                for field in ("sourceIds", "metricIds", "recordIds"):
                    existing[field] = sorted(set(existing.get(field) or []) | set(issue.get(field) or []))
    return list(merged.values())


def _series_coherence_issues(*items: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate source/units/geography/frequency before balance arithmetic.

    Supply and demand are flow series and must use the same unit because the
    balance is calculated by subtraction.  Inventory is a stock series: its
    unit is expected to differ from a flow unit and it is only used for a
    percentile/pressure score, never added to or subtracted from supply or
    demand.  All populated series still need the same release scope so the
    renderer does not mix a global balance with a country inventory.
    """
    populated = [item for item in items if item.get("records")]
    if len(populated) < 2:
        return []

    def values(item: dict[str, Any], key: str) -> set[str]:
        result: set[str] = set()
        for row in item.get("records", []):
            metadata = row.get("raw_metadata") or {}
            if key == "geo":
                value = record_scope(row)
            elif key == "frequency":
                value = metadata.get("frequency")
            else:
                value = row.get(key)
            if value not in (None, ""):
                result.add(normalize_scope(value).casefold() if key == "geo" and normalize_scope(value) else str(value).strip().lower())
        return result

    issues: list[dict[str, Any]] = []
    source_sets = [values(item, "source") for item in populated]
    source_union = set().union(*source_sets)
    if len(source_union) > 1:
        issues.append(_quality_issue(
            "SOURCE_MISMATCH",
            f"供需库存来源不一致：{'、'.join(sorted(source_union))}",
            row=next((row for item in populated for row in item.get("records", [])), None),
        ))
    metric_by_item = {
        id(item): str(item.get("metric") or "").strip().lower()
        for item in populated
    }
    flow_items = [
        item for item in populated
        if metric_by_item[id(item)] in {"supply", "demand"}
    ]
    inventory_items = [
        item for item in populated
        if metric_by_item[id(item)] == "inventory"
    ]

    def unit_union(series_items: list[dict[str, Any]]) -> set[str]:
        return set().union(*(values(item, "unit") for item in series_items)) if series_items else set()

    flow_unit_union = unit_union(flow_items)
    inventory_unit_union = unit_union(inventory_items)
    if len(flow_unit_union) > 1:
        issues.append(_quality_issue(
            "UNIT_MISMATCH",
            f"供给与需求流量单位不一致：{'、'.join(sorted(flow_unit_union))}",
            row=next((row for item in flow_items for row in item.get("records", [])), None),
        ))
    if len(inventory_unit_union) > 1:
        issues.append(_quality_issue(
            "UNIT_MISMATCH",
            f"库存序列内部存在多个单位：{'、'.join(sorted(inventory_unit_union))}",
            row=next((row for item in inventory_items for row in item.get("records", [])), None),
        ))
    # Keep the conservative legacy check for any future balance input that
    # does not identify itself as supply, demand, or inventory.
    if not flow_items and not inventory_items:
        unit_union = set().union(*(values(item, "unit") for item in populated))
        if len(unit_union) > 1:
            issues.append(_quality_issue(
                "UNIT_MISMATCH",
                f"平衡序列单位不一致：{'、'.join(sorted(unit_union))}",
                row=next((row for item in populated for row in item.get("records", [])), None),
            ))
    geo_sets = [values(item, "geo") for item in populated]
    geo_union = set().union(*geo_sets)
    if len(geo_union) > 1:
        issues.append(_quality_issue(
            "MIXED_GEO_SCOPE",
            f"供需库存地域口径不一致：{'、'.join(sorted(geo_union))}",
            row=next((row for item in populated for row in item.get("records", [])), None),
        ))
    frequency_sets = [values(item, "frequency") for item in populated]
    frequency_union = set().union(*frequency_sets)
    if len(frequency_union) > 1:
        issues.append(_quality_issue(
            "SOURCE_MISMATCH",
            f"供需库存发布频率不一致：{'、'.join(sorted(frequency_union))}",
            row=next((row for item in populated for row in item.get("records", [])), None),
        ))
    return issues


def _source_meta(records: Iterable[dict[str, Any]], demo_key: str, is_demo: bool, quality_issues: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    rows = list(records)
    source_names = sorted({str(row.get("source")) for row in rows if row.get("source")})
    source_urls = sorted({str(row.get("source_url")) for row in rows if row.get("source_url")})
    record_ids = sorted({str(row.get("record_id")) for row in rows if row.get("record_id")})
    if is_demo and not record_ids:
        record_ids = [f"demo-dashboard-{_sha256(demo_key)[:24]}"]
    evidence_ids = sorted({str(row.get("evidence_id") or _evidence_id(str(row.get("record_id")))) for row in rows if row.get("record_id")})
    if is_demo and not evidence_ids:
        evidence_ids = [f"evidence-demo-{_sha256(demo_key)[:24]}"]
    retrieved = [row.get("fetched_at") for row in rows if row.get("fetched_at")]
    retrieved_at = max((str(item) for item in retrieved), default=_now().isoformat())
    if is_demo and not source_names:
        source_names = ["demo"]
    grouped = {
        source: [row for row in rows if str(row.get("source") or "") == source]
        for source in source_names
    }
    source_coverage = "demo" if is_demo else "available" if record_ids else "unavailable"
    issue_list = _merge_quality_issues(quality_issues)
    # Severity is authoritative.  A code such as INSUFFICIENT_BASELINE is
    # warning-level for an annual/frequency fallback and error-level when a
    # fixed base is required; treating every occurrence of the code as an
    # error would make valid fallback payloads look blocked.
    has_error = any(str(item.get("severity") or "error").lower() == "error" for item in issue_list)
    return {
        "source": ",".join(source_names) if source_names else ("demo" if is_demo else "unavailable"),
        "sourceUrls": source_urls,
        "sourceRecordIds": record_ids,
        "evidenceIds": evidence_ids,
        "retrievedAt": retrieved_at,
        "isDemo": bool(is_demo),
        "coverage": "demo" if is_demo else "complete" if record_ids else "unavailable",
        "qualityStatus": "invalid" if has_error else "warning" if issue_list else "valid",
        "qualityIssues": issue_list,
        # Additive fields: older clients can ignore them while newer clients
        # can explain an annual/snapshot fallback without guessing the year.
        "snapshotYear": None,
        "granularity": None,
        "displayTitle": None,
        "sources": [
            _source_descriptor(source, grouped.get(source, []), coverage=source_coverage)
            for source in source_names
        ],
    }


def _normalized_record(
    *,
    source: str,
    commodity: str,
    metric: str,
    period: datetime,
    value: float,
    unit: str,
    region: str | None = None,
    source_url: str | None = None,
    raw_metadata: dict[str, Any] | None = None,
    geo_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    metadata = raw_metadata or {}
    geo_hint = (
        metadata.get("geoScope")
        or metadata.get("geo_scope")
        or (geo_ref or {}).get("scope")
        or region
    )
    normalized_geo = normalize_scope(geo_hint)
    if normalized_geo == "global":
        geo_scale = "global"
    elif normalized_geo == "crop-region":
        geo_scale = "region"
    elif normalized_geo:
        geo_scale = "country"
    else:
        geo_scale = "country" if region else None
    dimensions = _record_identity_dimensions(
        source=source,
        metric=metric,
        unit=unit,
        region=region,
        source_url=source_url or DEFAULT_SOURCE_URLS.get(source),
        raw_metadata=metadata,
    )
    record_id = _record_id(source, commodity, metric, period, dimensions)
    return {
        "record_id": record_id,
        "category": "energy" if commodity in ENERGY_COMMODITIES else "agriculture" if commodity in CROP_COMMODITIES else "metal",
        "sub_category": commodity,
        "region": region,
        "metric_type": metric,
        "value": float(value),
        "unit": unit,
        "period": _utc_naive(period),
        "source": source,
        "source_url": source_url or DEFAULT_SOURCE_URLS.get(source),
        "confidence": "official_periodic",
        "geo_scale": geo_scale,
        "mom_change": None,
        "yoy_change": None,
        "fetched_at": _utc_naive(_now()),
        "raw_metadata": metadata,
        "geo_ref": geo_ref or {},
        "evidence_id": _evidence_id(record_id),
    }


class _DashboardRecordIndex:
    """Per-build lookup that avoids reparsing and rescanning every record."""

    def __init__(self, records: Iterable[dict[str, Any]]) -> None:
        self.by_pair: defaultdict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.by_pair_source: defaultdict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        self.parsed: dict[int, tuple[datetime | None, float | None, str]] = {}
        for row in records:
            commodity = str(row.get("sub_category") or "")
            metric = str(row.get("metric_type") or "")
            source = str(row.get("source") or "").lower()
            self.by_pair[(commodity, metric)].append(row)
            self.by_pair_source[(commodity, metric, source)].append(row)
            self.parsed[id(row)] = (
                _parse_datetime(row.get("period")),
                _number(row.get("value")),
                _trade_frequency_key(row.get("source_url"), row.get("raw_metadata") or {})
                if metric.lower() in TRADE_METRICS
                else str((row.get("raw_metadata") or {}).get("frequency") or "").lower(),
            )

    def rows(self, commodity: str, metric: str, source: str | None = None) -> list[dict[str, Any]]:
        if source:
            return self.by_pair_source.get((commodity, metric, source.lower()), [])
        return self.by_pair.get((commodity, metric), [])

    def rows_for_metrics(self, commodity: str, metrics: Iterable[str]) -> list[dict[str, Any]]:
        return [row for metric in metrics for row in self.by_pair.get((commodity, metric), [])]

    def values(self, row: dict[str, Any]) -> tuple[datetime | None, float | None, str]:
        return self.parsed.get(id(row), (None, None, ""))


class DashboardDataService:
    """Load, normalise, compute and trace chart data."""

    def __init__(
        self,
        *,
        now_fn: Callable[[], datetime] = _now,
        query_records: Callable[..., list[dict[str, Any]]] | None = None,
        write_records: Callable[[list[dict[str, Any]]], None] | None = None,
        http_client_factory: Callable[..., httpx.Client] = chart_http_client,
        allowed_sources: set[str] | None = None,
    ) -> None:
        self.now_fn = now_fn
        self.query_records = query_records or self._query_database
        self._database_backed = query_records is None
        self.write_records = write_records or self._write_database
        self.http_client_factory = http_client_factory
        self.allowed_sources = {str(item).strip().lower() for item in (allowed_sources or set()) if str(item).strip()}
        # C16 needs a fixed 1991--2020 weather baseline.  Keep the already
        # projected baseline rows in this process so changing the visible
        # year/period does not make MySQL stream the same daily observations
        # again.  A short TTL lets a manual weather backfill become visible
        # without making the cache part of the data contract.
        self._weather_baseline_cache: dict[
            tuple[str, str],
            tuple[float, datetime, datetime, list[dict[str, Any]]],
        ] = {}
        self._weather_baseline_cache_lock = threading.RLock()
        self._last_json_response_hash: str | None = None
        # JODI publishes one compressed world file per commodity family.  A
        # backfill groups trade and balance metrics separately, so keep the
        # filtered country rows in-process and avoid downloading the same file
        # twice in one run.
        self._jodi_rows_cache: dict[str, tuple[list[dict[str, Any]], str, str | None]] = {}

    def _source_allowed(self, source: str) -> bool:
        return not self.allowed_sources or str(source).strip().lower() in self.allowed_sources

    def build(
        self,
        *,
        commodity: str,
        year: int | str,
        period: str,
        chart_ids: Iterable[str] | None = None,
        scope: str | None = None,
        refresh: bool = False,
        allow_external: bool = False,
        timings: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        build_started = time.perf_counter()
        commodity = str(commodity or "").strip() or "corn"
        period = period if period in {"month", "quarter", "year"} else "month"
        scope = normalize_scope(scope)
        if scope and scope not in {"US", "China", "global", "crop-region"}:
            raise ValueError(f"不支持的地域口径：{scope}")
        overview = is_dashboard_overview_year(year)
        try:
            year = int(year)
        except (TypeError, ValueError):
            year = chart_current_year(self.now_fn())
        year = max(chart_history_start_year(), year)
        requested = self._normalise_chart_ids(chart_ids)
        start, end = _window(year, period, self.now_fn())
        history_start = datetime(chart_history_start_year(), 1, 1)
        if overview:
            # The overview is a real all-history scope, not an alias for the
            # latest year. Keep the selected cadence so a monthly overview
            # shows every available month (and similarly for quarter/year).
            start = history_start
            display_start = history_start
        else:
            display_start = history_start if period == "year" else datetime(year, 1, 1)
        # Deviation and pressure charts need a full pre-period baseline.
        # Extend only their read window; the display window and annual fallback
        # semantics remain unchanged for every other chart. ``history_start``
        # is the public chart boundary (currently 2020), so it must not cap
        # this hidden warm-up read: the first visible year still needs the
        # preceding price observations to calculate a genuine Z-score.
        query_start = start
        if period in {"month", "quarter"} and set(requested) & {"C04", "C14", "C17", "C18"}:
            query_start = datetime(year - 2, 1, 1)
        if "C02" in requested:
            # The common-month ranking needs the prior-year observation even
            # when the selected view is the first configured history year.
            query_start = min(query_start, datetime(year - 1, 1, 1))
        if period == "year" and set(requested) & {"C04", "C17"}:
            # Annual pages still compute monthly anomaly/heatmap statistics;
            # retain the preceding warm-up months for a genuine baseline.
            query_start = min(query_start, datetime(year - 2, 1, 1))
        if set(requested) & {"C12", "C15"}:
            # C12 and C15 both use the fixed 2020-01 base.  Read the complete
            # base window before slicing the visible request; using the first
            # point in a filtered window would make the same month depend on
            # the user's query start.
            query_start = min(query_start, history_start)
        if "C18" in requested and period in {"month", "quarter"}:
            # Pressure percentiles exclude the current point and need at least
            # 24 monthly / 8 quarterly prior observations.
            query_start = min(query_start, datetime(year - 2, 1, 1))
        if "C18" in requested and period == "year":
            # Annual C18 pages visibly start at the configured public history
            # boundary.  Read four hidden years before that boundary so the
            # first visible point has the documented prior-only inventory
            # percentile; balance-sheet sources also need the immediately
            # preceding ending stock for their depletion calculation.
            query_start = min(
                query_start,
                datetime(history_start.year - C18_ANNUAL_BASELINE_SAMPLES, 1, 1),
            )
        if "C18" in requested and period in {"month", "quarter"}:
            # The annual fallback below needs enough pre-boundary annual
            # observations to score the first public year when such releases
            # exist.  Keep this hidden warm-up even for a monthly/quarterly
            # request; the visible cadence remains unchanged until fallback
            # explicitly selects the annual candidate.
            query_start = min(
                query_start,
                datetime(history_start.year - C18_ANNUAL_BASELINE_SAMPLES, 1, 1),
            )
        if "C16" in requested:
            # C16 uses a fixed 1991--2020 climate baseline.  Read the hidden
            # baseline window even when the visible chart is a single year.
            query_start = min(query_start, datetime(1991, 1, 1))
        if overview:
            # The specialised baseline rules above may widen the read, but
            # they must never narrow an all-history request back to a recent
            # two-year window.
            query_start = min(query_start, history_start)
        required_commodities = {commodity}
        required_metrics: set[str] = set()
        for chart_id in requested:
            required_metrics.update(CHART_METRICS.get(chart_id, set()))
            required_commodities.update(CHART_DEPENDENCIES.get(chart_id, set()))
        # Do not query or retry metrics that are structurally inapplicable to
        # one of the requested commodities (for example weather for energy).
        required_metrics = {
            metric
            for metric in required_metrics
            if any(metric_is_applicable(item, metric) for item in required_commodities)
        }

        query_started = time.perf_counter()
        if self._database_backed and not allow_external:
            records = self._query_database_planned(
                commodity=commodity,
                requested=requested,
                query_start=query_start,
                history_start=history_start,
                start=start,
                end=end,
                year=year,
                period=period,
                overview=overview,
            )
        else:
            records = self.query_records(
                commodities=sorted(required_commodities),
                metrics=sorted(required_metrics),
                start=query_start,
                end=end,
            )
        records, scope_unknown_count = filter_records_by_scope(records, scope)
        if timings is not None:
            timings["db"] = timings.get("db", 0.0) + (time.perf_counter() - query_started) * 1000
        warnings: list[str] = []
        fetched_records: list[dict[str, Any]] = []
        missing = self._missing_window_pairs(
            records,
            required_commodities,
            required_metrics,
            start=query_start,
            end=end,
            year=year,
            period=period,
        )
        missing = sorted(set(missing + self._stale_pairs(records)))
        # External adapters are only enabled by the manual backfill command.
        # HTTP and direct service callers remain database-only by default.
        if (refresh or missing) and allow_external is True:
            with _FETCH_LOCK:
                if refresh:
                    fetched_records, fetch_warnings = self._fetch_missing(
                        required_commodities, required_metrics, query_start, end,
                    )
                else:
                    query_started = time.perf_counter()
                    latest = self.query_records(
                        commodities=sorted(required_commodities),
                        metrics=sorted(required_metrics),
                        start=query_start,
                        end=end,
                    )
                    if timings is not None:
                        timings["db"] = timings.get("db", 0.0) + (time.perf_counter() - query_started) * 1000
                    missing = sorted(set(
                        self._missing_window_pairs(
                            latest,
                            required_commodities,
                            required_metrics,
                            start=query_start,
                            end=end,
                            year=year,
                            period=period,
                        )
                        + self._stale_pairs(latest)
                    ))
                    records = latest
                    records, scope_unknown_count = filter_records_by_scope(records, scope)
                    fetched_records, fetch_warnings = self._fetch_missing(
                        required_commodities, required_metrics, query_start, end, missing,
                    )
                warnings.extend(fetch_warnings)
                if fetched_records:
                    self.write_records(fetched_records)
                    records.extend(fetched_records)
                    records, scope_unknown_count = filter_records_by_scope(records, scope)

        records = self._dedupe_records(records)
        record_index = _DashboardRecordIndex(records)
        charts = self._build_charts(
            commodity=commodity,
            year=year,
            period=period,
            requested=requested,
            records=records,
            record_index=record_index,
            overview=overview,
            scope=scope,
        )
        self._apply_coverage_metadata(
            charts,
            records,
            history_start=history_start,
            display_start=display_start,
            end=end,
            year=year,
            period=period,
        )
        if period != "year":
            self._apply_annual_fallback(
                charts,
                commodity=commodity,
                year=year,
                requested=requested,
                records=records,
                history_start=history_start,
                primary_start=start,
                end=end,
                period=period,
                required_commodities=required_commodities,
                required_metrics=required_metrics,
                timings=timings,
                overview=overview,
                scope=scope,
            )
        audit_only_price_rows = [
            row for row in records
            if str(row.get("metric_type") or "").strip().lower() == "price"
            and str(row.get("source") or "").strip().lower() in AUDIT_ONLY_SOURCES
        ]
        if audit_only_price_rows:
            excluded_by_source = defaultdict(int)
            for row in audit_only_price_rows:
                excluded_by_source[str(row.get("source") or "unknown").strip().lower()] += 1
            official_price_rows = [
                row for row in records
                if str(row.get("metric_type") or "").strip().lower() == "price"
                and str(row.get("source") or "").strip().lower() not in AUDIT_ONLY_SOURCES
            ]
            for chart_id, chart in charts.items():
                if "price" not in CHART_METRICS.get(chart_id, set()):
                    continue
                price_commodities = {commodity}
                price_commodities.update(CHART_DEPENDENCIES.get(chart_id, set()))
                meta = chart.setdefault("meta", {})
                meta["officialAcceptance"] = {
                    "excludedSources": sorted(excluded_by_source),
                    "excludedRecordCount": sum(excluded_by_source.values()),
                    "reason": "public market feed is audit-only and cannot be the accepted dashboard price source",
                }
                if not any(row.get("sub_category") in price_commodities for row in official_price_rows):
                    meta["coverage"] = "partial" if meta.get("sourceRecordIds") else "unavailable"
                    meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                    missing_metrics = list(meta.get("missingMetrics") or [])
                    if "price_official_source" not in missing_metrics:
                        missing_metrics.append("price_official_source")
                    meta["missingMetrics"] = missing_metrics
                    meta["acceptedGaps"] = _merge_quality_issues(meta.get("acceptedGaps", []), [{
                        "code": "OFFICIAL_PRICE_SOURCE_REQUIRED",
                        "reason": "仅发现 Yahoo 审计记录，缺少合规替代价格来源；不将其用于图表",
                        "excludedRecordCount": sum(excluded_by_source.values()),
                    }])
        for chart in charts.values():
            self._clear_invalid_chart_payload(chart)
        chart_statuses = [bool(payload.get("meta", {}).get("isDemo")) for payload in charts.values()]
        chart_unavailable = [payload.get("meta", {}).get("coverage") == "unavailable" for payload in charts.values()]
        has_fetched = bool(fetched_records)
        if not chart_statuses or all(chart_statuses):
            status = "demo"
        elif chart_unavailable and all(chart_unavailable):
            status = "unavailable"
        elif has_fetched and not any(chart_statuses):
            status = "fetched"
        elif has_fetched or any(chart_statuses) or any(chart_unavailable):
            status = "mixed"
        else:
            status = "mysql"
        result = {
            "calculationVersion": DASHBOARD_CALCULATION_VERSION,
            "query": {
                "commodity": commodity,
                "year": OVERVIEW_YEAR_VALUE if overview else year,
                "period": period,
                "chartIds": requested,
                "historyStart": chart_history_start_year(),
                "scope": scope,
            },
            "status": status,
            "dataWindow": {
                "historyStart": history_start.date().isoformat(),
                "start": display_start.date().isoformat(),
                "end": end.date().isoformat(),
                "frequency": "annual" if period == "year" else "quarterly" if period == "quarter" else "monthly",
                "latestAvailableDate": self._latest_record_date(records, display_start, end),
                "isPartial": self._is_partial_year(year, end),
            },
            "charts": charts,
            "warnings": warnings,
        }
        if scope and scope_unknown_count:
            result["warnings"].append(
                f"{scope_unknown_count} 条记录缺少可审计地域口径，已保留但未重标为 {scope}"
            )
        if timings is not None:
            total_build_ms = (time.perf_counter() - build_started) * 1000
            timings["build"] = max(0.0, total_build_ms - timings.get("db", 0.0))
        return result

    def _apply_annual_fallback(
        self,
        charts: dict[str, dict[str, Any]],
        *,
        commodity: str,
        year: int,
        requested: list[str],
        records: list[dict[str, Any]],
        history_start: datetime,
        primary_start: datetime,
        end: datetime,
        period: str,
        required_commodities: set[str],
        required_metrics: set[str],
        timings: dict[str, float] | None = None,
        overview: bool = False,
        scope: str | None = None,
    ) -> None:
        """Use real annual data or a dated real snapshot for each chart.

        The primary read stays at the requested cadence so a genuine outage
        remains distinguishable from an annual-only provider. When a chart has
        no usable visual structure at that cadence, the history window is
        loaded once and evaluated independently per chart. A chart may use a
        trend through the selected year, or the newest valid release at or
        before that year; it is never relabelled as the selected month/quarter.
        """
        fallback_ids = [
            chart_id
            for chart_id in requested
            if chart_id in ANNUAL_FALLBACK_CHART_IDS
            and (
                (
                    not (
                        chart_id == "C14"
                        and self._has_c14_category_deviation(charts.get(chart_id, {}))
                    )
                    and (
                        self._chart_has_frequency_mismatch(charts.get(chart_id, {}))
                        or not self._chart_has_visual_data(chart_id, charts.get(chart_id, {}))
                    )
                )
                or (
                    chart_id == "C09"
                    and any(
                        not section.get("available")
                        for section in (
                            charts.get(chart_id, {}).get("sectionCoverage")
                            or charts.get(chart_id, {}).get("meta", {}).get("sectionCoverage")
                            or {}
                        ).values()
                        if isinstance(section, dict)
                    )
                )
            )
            and charts.get(chart_id, {}).get("meta", {}).get("coverage") != "notApplicable"
        ]
        if not fallback_ids:
            return

        fallback_metrics: set[str] = set()
        fallback_commodities = {commodity}
        for chart_id in fallback_ids:
            fallback_metrics.update(CHART_METRICS.get(chart_id, set()))
            fallback_commodities.update(CHART_DEPENDENCIES.get(chart_id, set()))
        fallback_metrics = {
            metric
            for metric in fallback_metrics
            if any(metric_is_applicable(item, metric) for item in fallback_commodities)
        }
        fallback_history_start = history_start
        if "C18" in fallback_ids:
            # C18 may need a pre-boundary annual baseline even when the
            # requested month/quarter starts at the first public year.  Keep
            # those rows as calculation-only inputs; _build_charts filters
            # them out of the visible annual dates.
            fallback_history_start = min(
                fallback_history_start,
                datetime(history_start.year - C18_ANNUAL_BASELINE_SAMPLES, 1, 1),
            )
        # Keep only rows that can contribute to a fallback chart. Risk and
        # weather batches otherwise pulled unrelated cross-commodity history.
        annual_records = [
            row for row in records
            if row.get("sub_category") in fallback_commodities
            and row.get("metric_type") in fallback_metrics
        ]
        try:
            # The primary monthly/quarterly read already contains the
            # selected year plus the previous year for YoY. Only fetch the
            # history before that window; querying the whole range again was
            # the largest avoidable part of a cold dashboard switch.
            if fallback_history_start < primary_start:
                query_started = time.perf_counter()
                if self._database_backed:
                    history_records = self._query_database_pairs([
                        (fallback_commodities, fallback_metrics, fallback_history_start, primary_start - timedelta(microseconds=1)),
                    ])
                else:
                    history_records = self.query_records(
                        commodities=sorted(fallback_commodities),
                        metrics=sorted(fallback_metrics),
                        start=fallback_history_start,
                        end=primary_start - timedelta(microseconds=1),
                    )
                if timings is not None:
                    timings["db"] = timings.get("db", 0.0) + (time.perf_counter() - query_started) * 1000
            else:
                history_records = []
            # Some test doubles and adapters return a superset of the query
            # window.  Keep the same de-duplication semantics as the primary
            # build and avoid dropping the already loaded rows.
            annual_records = [
                row
                for row in self._dedupe_records([*records, *history_records])
                if (row.get("sub_category") in fallback_commodities
                    and row.get("metric_type") in fallback_metrics
                    and _parse_datetime(row.get("period")) is not None
                    and fallback_history_start <= _parse_datetime(row.get("period")) <= end)
            ]
        except Exception as exc:  # pragma: no cover - database-specific
            logger.warning("annual chart fallback query failed: %s", type(exc).__name__)
        annual_records = [
            row
            for row in annual_records
            if (row.get("sub_category") in fallback_commodities
                and row.get("metric_type") in fallback_metrics
                and _parse_datetime(row.get("period")) is not None
                and fallback_history_start <= _parse_datetime(row.get("period")) <= end)
        ]

        requested_frequency = "quarterly" if period == "quarter" else "monthly"
        annual_record_index = _DashboardRecordIndex(annual_records)
        fallback_charts = self._build_charts(
            commodity=commodity,
            year=year,
            period="year",
            requested=fallback_ids,
            records=annual_records,
            record_index=annual_record_index,
            overview=overview,
            scope=scope,
        )
        self._apply_coverage_metadata(
            fallback_charts,
            annual_records,
            history_start=history_start,
            display_start=history_start,
            end=end,
            year=year,
            period="year",
        )

        replaced: set[str] = set()
        for chart_id in fallback_ids:
            fallback = fallback_charts.get(chart_id)
            if not fallback or not self._has_annual_fallback_points(fallback, chart_id):
                continue
            self._mark_fallback_chart(
                charts,
                chart_id,
                fallback,
                original=charts.get(chart_id),
                requested_frequency=requested_frequency,
                records=annual_records,
                trend=chart_id not in {"C07", "C09", "C11", "C13"}
                and self._chart_point_count(chart_id, fallback) >= 2,
            )
            charts[chart_id] = fallback
            replaced.add(chart_id)

        # C07/C13 and other charts can still be empty when the selected year
        # has no trade-flow rows. Try the latest valid year for that chart,
        # not the latest price year for the commodity.
        for chart_id in [item for item in fallback_ids if item not in replaced]:
            for snapshot_year in self._chart_candidate_years(
                chart_id,
                commodity,
                annual_records,
                year=year,
                end=end,
            ):
                snapshot = self._build_charts(
                    commodity=commodity,
                    year=snapshot_year,
                    period="year",
                    requested=[chart_id],
                    records=annual_records,
                    record_index=annual_record_index,
                    overview=overview,
                    scope=scope,
                )
                self._apply_coverage_metadata(
                    snapshot,
                    annual_records,
                    history_start=history_start,
                    display_start=history_start,
                    end=min(end, datetime(snapshot_year, 12, 31, 23, 59, 59)),
                    year=snapshot_year,
                    period="year",
                )
                candidate = snapshot.get(chart_id)
                if not candidate or not self._has_snapshot_points(candidate, chart_id):
                    continue
                self._mark_fallback_chart(
                    charts,
                    chart_id,
                    candidate,
                    original=charts.get(chart_id),
                    requested_frequency=requested_frequency,
                    records=annual_records,
                    trend=False,
                )
                charts[chart_id] = candidate
                break
        return

    @staticmethod
    def _clear_invalid_chart_payload(chart: dict[str, Any]) -> None:
        """Remove drawable data from a hard-invalid chart while keeping trace metadata."""
        if not isinstance(chart, dict) or (chart.get("meta") or {}).get("qualityStatus") != "invalid":
            return
        # Keep labels/method/quality metadata for the error panel, but never
        # leave a previous or incompatible series available to ECharts.
        data_fields = (
            "dates", "values", "index", "selectedCommodityIndex", "energyContribution", "metalsContribution", "agricultureContribution",
            "imports", "exports", "net", "supply", "demand", "stock", "tradeAmount", "tradeChange", "priceChange",
            "points", "riskValues", "stateValues", "previous", "dimensionDetails", "temperatureZ", "precipitationZ",
            "weather", "price", "energy", "food", "rollingCorrelation", "calendar", "summaryRows", "importRows",
            "exportRows", "tradeParts", "usageParts", "nodes", "links", "composite", "supplyGap", "supplyGapRate", "supplyGapScoreMethod",
            "inventoryPressure", "inventoryZ", "directionTotals",
            "selectedZ",
        )
        for field in data_fields:
            if field in chart:
                chart[field] = []

    @staticmethod
    def _chart_has_visual_data(chart_id: str, chart: dict[str, Any]) -> bool:
        """Return whether a payload contains the structure its renderer needs."""
        if not isinstance(chart, dict):
            return False
        meta = chart.get("meta") or {}
        if meta.get("isDemo") or meta.get("qualityStatus") == "invalid":
            return False
        # C14 can contain a drawable cross-category ranking even when the
        # selected commodity's own series is unavailable at the requested
        # cadence. Treat that partial ranking as visual data before applying
        # the selected-series coverage guard.
        if chart_id == "C14" and DashboardDataService._has_c14_category_deviation(chart):
            return True
        if meta.get("coverage") in {
            "loading", "unavailable", "frequencyMismatch", "notApplicable",
        } and not (
            chart_id == "C11"
            and any(value is not None for value in chart.get("riskValues") or [])
        ):
            return False
        if chart_id == "C07":
            return bool(chart.get("summaryRows") or chart.get("importRows") or chart.get("exportRows"))
        if chart_id == "C02":
            return bool(chart.get("categoryRows"))
        if chart_id == "C09":
            # A geographic/aggregate consumption total (for example
            # ``美国消费总量``) is provenance, not a decomposable usage
            # structure.  Do not let it make C09 look drawable or suppress
            # the explicit missing-breakdown state.
            usage_available = chart.get("usageBreakdownAvailable", True) is not False
            return bool(
                chart.get("tradeParts")
                or chart.get("importRows")
                or chart.get("exportRows")
                or (usage_available and chart.get("usageParts"))
            )
        if chart_id == "C11":
            return bool(
                any(value is not None for value in chart.get("riskValues") or [])
                or any(value is not None for value in chart.get("stateValues") or [])
                or any(value is not None for value in chart.get("values") or [])
            )
        if chart_id == "C18":
            return bool(
                chart.get("dates")
                and any(
                    value is not None
                    for key in ("composite", "supplyGap", "supplyGapRate")
                    for value in chart.get(key) or []
                )
            )
        if chart_id == "C13":
            return bool(chart.get("links"))
        if chart_id == "C17":
            return bool(chart.get("calendar"))
        if chart_id == "C16":
            return bool(
                chart.get("dates")
                and chart.get("price")
                and (chart.get("temperatureZ") or chart.get("precipitationZ") or chart.get("weather"))
            )
        if chart_id == "C14":
            return bool(
                DashboardDataService._has_c14_category_deviation(chart)
                or chart.get("dates") and any(
                    value is not None
                    for key in ("values", "z", "inventoryZ", "importsZ", "balanceZ")
                    for value in chart.get(key) or []
                )
            )
        return bool(
            chart.get("dates")
            and any(
                value is not None
                for key in ("values", "z", "imports", "exports", "net", "supply", "demand", "stock", "energy", "food", "composite")
                for value in chart.get(key) or []
            )
        )

    @staticmethod
    def _chart_point_count(chart_id: str, chart: dict[str, Any]) -> int:
        if chart_id == "C07":
            return max(len(chart.get("summaryRows") or []), len(chart.get("importRows") or []), len(chart.get("exportRows") or []))
        if chart_id == "C09":
            return max(
                len(chart.get("tradeParts") or []),
                len(chart.get("importRows") or []),
                len(chart.get("exportRows") or []),
                len(chart.get("usageParts") or []),
            )
        if chart_id == "C13":
            return len(chart.get("links") or [])
        if chart_id == "C17":
            return len(chart.get("calendar") or [])
        if chart_id == "C11":
            return len(chart.get("values") or []) or (1 if chart.get("riskValues") or chart.get("stateValues") else 0)
        return max(
            len(chart.get("dates") or []),
            len(chart.get("values") or []),
            len(chart.get("composite") or []),
        )

    @staticmethod
    def _chart_candidate_years(
        chart_id: str,
        commodity: str,
        records: Iterable[dict[str, Any]],
        *,
        year: int,
        end: datetime,
    ) -> list[int]:
        metrics = CHART_METRICS.get(chart_id, set())
        years = {
            _parse_datetime(row.get("period")).year
            for row in records
            if row.get("sub_category") == commodity
            and row.get("metric_type") in metrics
            and _parse_datetime(row.get("period")) is not None
            and _parse_datetime(row.get("period")) <= end
        }
        return sorted((item for item in years if item <= year), reverse=True)

    @staticmethod
    def _chart_snapshot_year(chart: dict[str, Any], records: Iterable[dict[str, Any]], max_year: int | None = None) -> int | None:
        visual_years: set[int] = set()
        for label in chart.get("dates") or []:
            match = re.match(r"^(\d{4})", str(label))
            if match:
                visual_years.add(int(match.group(1)))
        if max_year is not None:
            visual_years = {item for item in visual_years if item <= max_year}
        # Aligned chart dates describe the newest observation actually used by
        # the visual.  Source records may extend further (for example price
        # data in C10) even though the limiting trade series ends earlier.
        if visual_years:
            return max(visual_years)

        years: set[int] = set()
        source_ids = set((chart.get("meta") or {}).get("sourceRecordIds") or [])
        for row in records:
            if source_ids and str(row.get("record_id")) not in source_ids:
                continue
            period_value = _parse_datetime(row.get("period"))
            if period_value is not None:
                years.add(period_value.year)
        if max_year is not None:
            years = {item for item in years if item <= max_year}
        return max(years, default=None)

    @staticmethod
    def _chart_latest_visual_date(chart: dict[str, Any]) -> str | None:
        candidates: list[datetime] = []
        labels = list(chart.get("dates") or [])
        labels.extend(
            item[0]
            for item in chart.get("calendar") or []
            if isinstance(item, (list, tuple)) and item
        )
        for label in labels:
            text = str(label)
            match = re.match(r"^(\d{4})(?:[.-](\d{2})|\.Q([1-4]))?", text)
            if not match:
                continue
            year = int(match.group(1))
            month = int(match.group(2)) if match.group(2) else (int(match.group(3)) - 1) * 3 + 1 if match.group(3) else 1
            candidates.append(datetime(year, month, 1))
        latest = max(candidates, default=None)
        return latest.date().isoformat() if latest else None

    def _mark_fallback_chart(
        self,
        charts: dict[str, dict[str, Any]],
        chart_id: str,
        chart: dict[str, Any],
        *,
        original: dict[str, Any] | None,
        requested_frequency: str,
        records: Iterable[dict[str, Any]],
        trend: bool,
    ) -> None:
        meta = dict(chart.get("meta") or {})
        original_meta = (original or {}).get("meta", {})
        # A fallback chart is rebuilt from the fallback records.  Carrying
        # the primary-frequency missing list forward makes an annual C18
        # snapshot claim that all three balance metrics are missing even when
        # the annual candidate contains all of them.  Prefer the candidate's
        # coverage; only legacy candidates without metric coverage need the
        # original list as a compatibility fallback.
        candidate_missing = set(meta.get("missingMetrics") or [])
        candidate_coverage = meta.get("metricCoverage")
        missing = candidate_missing
        if not candidate_missing and not isinstance(candidate_coverage, dict):
            missing = set(original_meta.get("missingMetrics") or [])
        coverage = "frequencyFallback" if trend else "snapshotFallback"
        snapshot_year = self._chart_snapshot_year(chart, records)
        meta.update({
            "requestedFrequency": requested_frequency,
            "requestedPeriod": {"monthly": "month", "quarterly": "quarter", "annual": "year"}.get(requested_frequency, meta.get("requestedPeriod")),
            "effectiveFrequency": "annual",
            "fallbackReason": "requested frequency has no same-frequency observations; using annual public release" if trend else "no annual trend available; retaining the latest real snapshot",
            "coverage": coverage,
            "missingMetrics": sorted(missing),
            "frequency": "annual",
            "snapshotYear": snapshot_year,
            "effectiveDataPeriod": str(snapshot_year) if snapshot_year is not None else meta.get("effectiveDataPeriod"),
            "granularity": meta.get("granularity") or "annual",
            "showPoints": not trend or self._chart_point_count(chart_id, chart) <= 1,
        })
        fallback_issue = _quality_issue(
            "FREQUENCY_FALLBACK" if trend else "STALE_SNAPSHOT",
            "请求频率不可用，继续展示真实年度发布值" if trend else "当前展示为最近真实年度快照",
            severity="warning",
        )
        meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
        meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [fallback_issue])
        if any(
            value is None
            for key in ("values", "composite", "supplyGap", "inventoryPressure")
            for value in chart.get(key) or []
        ):
            meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [{
                "code": "INSUFFICIENT_BASELINE",
                "severity": "warning",
                "message": "部分年度缺少足够的此前同频基准，已保留可计算年份",
                "sourceIds": [], "metricIds": [], "recordIds": [],
            }])
        visual_date = self._chart_latest_visual_date(chart)
        section_dates = [
            section.get("latestAvailableDate")
            for section in (chart.get("sectionCoverage") or meta.get("sectionCoverage") or {}).values()
            if isinstance(section, dict) and section.get("latestAvailableDate")
        ]
        if section_dates:
            visual_date = max([value for value in [visual_date, *section_dates] if value], default=visual_date)
        if visual_date:
            meta["latestAvailableDate"] = visual_date
        for source in meta.get("sources", []):
            source["coverage"] = coverage
        chart["meta"] = meta

    @staticmethod
    def _has_c14_category_deviation(chart: dict[str, Any]) -> bool:
        """Return whether C14 already has at least one drawable category row.

        The selected commodity can legitimately have no observations at the
        requested cadence while another in-scope category does. That partial
        ranking is a valid C14 result and must not be replaced by the annual
        fallback pass just because the selected series reported a frequency
        mismatch.
        """
        for row in chart.get("categoryRows") or []:
            try:
                if row.get("z") is not None and math.isfinite(float(row.get("z"))):
                    return True
            except (AttributeError, TypeError, ValueError):
                continue
        return False

    @staticmethod
    def _has_annual_fallback_points(chart: dict[str, Any], chart_id: str | None = None) -> bool:
        meta = chart.get("meta") or {}
        if meta.get("isDemo") or meta.get("qualityStatus") == "invalid" or meta.get("coverage") in {"unavailable", "frequencyMismatch", "notApplicable"}:
            return False
        inferred_id = chart_id or (
            "C13" if "links" in chart and "nodes" in chart
            else "C17" if "calendar" in chart
            else "C11" if "riskValues" in chart
            else "C09" if "usageParts" in chart
            else "C14" if "inventoryZ" in chart
            else "C18" if "supplyGapRate" in chart
            else ""
        )
        return DashboardDataService._chart_has_visual_data(inferred_id, chart)

    @staticmethod
    def _chart_needs_snapshot(chart: dict[str, Any]) -> bool:
        meta = chart.get("meta") or {}
        if meta.get("isDemo") or meta.get("coverage") not in {"unavailable", "frequencyMismatch"}:
            return False
        return not any(
            chart.get(key)
            for key in ("dates", "values", "links", "summaryRows", "tradeParts", "importRows", "exportRows", "usageParts", "calendar")
        )

    @staticmethod
    def _has_snapshot_points(chart: dict[str, Any], chart_id: str | None = None) -> bool:
        meta = chart.get("meta") or {}
        if meta.get("isDemo") or meta.get("qualityStatus") == "invalid" or not meta.get("sourceRecordIds"):
            return False
        return DashboardDataService._chart_has_visual_data(chart_id or "", chart)

    @staticmethod
    def _chart_has_frequency_mismatch(chart: dict[str, Any]) -> bool:
        meta = chart.get("meta") or {}
        if meta.get("coverage") == "frequencyMismatch":
            return True
        if any(
            item.get("coverage") == "frequencyMismatch"
            for item in (meta.get("metricCoverage") or {}).values()
            if isinstance(item, dict)
        ):
            return True
        return any(
            item.get("coverage") == "frequencyMismatch"
            for item in (meta.get("sectionCoverage") or chart.get("sectionCoverage") or {}).values()
            if isinstance(item, dict)
        )


    @staticmethod
    def _normalise_chart_ids(chart_ids: Iterable[str] | None) -> list[str]:
        if chart_ids is None:
            return list(CHART_IDS)
        result = []
        for chart_id in chart_ids:
            value = str(chart_id).strip().upper()
            if value in CHART_IDS and value not in result:
                result.append(value)
        return result or list(CHART_IDS)

    @staticmethod
    def _dedupe_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        # ``record_id`` is stable across provider revisions, but older imports
        # can contain two different IDs for the same natural observation.  A
        # natural-key pass prevents silent overwrite and records a hard
        # conflict for the chart quality layer.
        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            if not isinstance(record, dict):
                continue
            period = _parse_datetime(record.get("period"))
            metadata = record.get("raw_metadata") or {}
            dimensions = _record_identity_dimensions(
                source=record.get("source"),
                metric=record.get("metric_type"),
                unit=record.get("unit"),
                region=record.get("region"),
                source_url=record.get("source_url"),
                raw_metadata=metadata,
            )
            natural_key = (
                str(record.get("source") or "").lower(),
                str(record.get("sub_category") or ""),
                str(record.get("metric_type") or ""),
                period.isoformat() if period else str(record.get("period") or ""),
                json.dumps(dimensions, ensure_ascii=False, sort_keys=True, default=str),
            )
            grouped[natural_key].append(record)
        result: list[dict[str, Any]] = []
        for _key, candidates in grouped.items():
            selected = max(
                candidates,
                key=lambda item: _parse_datetime(item.get("fetched_at")) or datetime.min,
            )
            record_id = str(selected.get("record_id") or _sha256(selected))
            normalized = {**selected, "record_id": record_id, "evidence_id": selected.get("evidence_id") or _evidence_id(record_id)}
            values = {str(item.get("value")) for item in candidates}
            units = {str(item.get("unit") or "").strip().lower() for item in candidates if item.get("unit")}
            if len(candidates) > 1 and len(units) > 1:
                metadata = dict(normalized.get("raw_metadata") or {})
                issues = list(metadata.get("qualityIssues") or [])
                issues.append(_quality_issue(
                    "UNIT_MISMATCH",
                    f"同一自然键存在多个单位：{'、'.join(sorted(units))}",
                    row=normalized,
                ))
                metadata.update({"qualityStatus": "invalid", "qualityIssues": _merge_quality_issues(issues)})
                normalized["raw_metadata"] = metadata
            elif len(candidates) > 1 and len(values) > 1:
                metadata = dict(normalized.get("raw_metadata") or {})
                issues = list(metadata.get("qualityIssues") or [])
                issues.append(_quality_issue(
                    "DUPLICATE_NATURAL_KEY",
                    f"同一自然键存在 {len(candidates)} 个冲突值，已保留最新抓取版本",
                    row=normalized,
                ))
                metadata.update({"qualityStatus": "invalid", "qualityIssues": _merge_quality_issues(issues)})
                normalized["raw_metadata"] = metadata
            elif len(candidates) > 1:
                metadata = dict(normalized.get("raw_metadata") or {})
                metadata.setdefault("duplicateCount", len(candidates))
                normalized["raw_metadata"] = metadata
            result.append(normalized)
        return result

    @staticmethod
    def _missing_pairs(records: Iterable[dict[str, Any]], commodities: set[str], metrics: set[str]) -> list[tuple[str, str]]:
        present = {(row.get("sub_category"), row.get("metric_type")) for row in records if row.get("value") is not None}
        return sorted((commodity, metric) for commodity in commodities for metric in metrics if (commodity, metric) not in present)

    @staticmethod
    def _row_frequency(row: dict[str, Any]) -> str:
        metric = str(row.get("metric_type") or "").strip().lower()
        if metric in TRADE_METRICS:
            return _trade_frequency_key(row.get("source_url"), row.get("raw_metadata") or {})
        return str((row.get("raw_metadata") or {}).get("frequency") or "").strip().lower()

    @classmethod
    def _missing_window_pairs(
        cls,
        records: Iterable[dict[str, Any]],
        commodities: set[str],
        metrics: set[str],
        *,
        start: datetime,
        end: datetime,
        year: int,
        period: str,
    ) -> list[tuple[str, str]]:
        """Find metric pairs that do not cover the requested history window.

        A single recent row is not enough for a historical chart.  Annual
        source rows satisfy only annual requests; monthly/quarterly views need
        observations at their own cadence.  For daily/monthly/quarterly
        sources we require at least one observation in every visible period up
        to the latest available date.
        """
        grouped: dict[tuple[str, str], list[tuple[datetime, str]]] = defaultdict(list)
        for row in records:
            commodity = row.get("sub_category")
            metric = row.get("metric_type")
            period_value = _parse_datetime(row.get("period"))
            if commodity not in commodities or metric not in metrics or period_value is None:
                continue
            if period_value < start or period_value > end or row.get("value") is None:
                continue
            grouped[(commodity, metric)].append((period_value, cls._row_frequency(row)))

        def has_annual(rows: list[tuple[datetime, str]]) -> bool:
            return any(frequency in {"annual", "yearly", "year"} for _, frequency in rows)

        def year_keys(rows: list[tuple[datetime, str]]) -> set[int]:
            return {period_value.year for period_value, _ in rows}

        def visible_keys(rows: list[tuple[datetime, str]]) -> set[str]:
            keys: set[str] = set()
            for period_value, frequency in rows:
                if frequency in {"annual", "yearly", "year"}:
                    continue
                if period == "quarter":
                    keys.add(f"{period_value.year}.Q{((period_value.month - 1) // 3) + 1}")
                else:
                    keys.add(f"{period_value.year}.{period_value.month:02d}")
            return keys

        current = _utc_naive(end)
        visible_month_end = current.month if year == current.year else 12
        visible_quarter_end = ((visible_month_end - 1) // 3) + 1
        expected_years = set(range(start.year, end.year + 1)) if period == "year" else {year}
        expected_periods = (
            {f"{year}.Q{index}" for index in range(1, visible_quarter_end + 1)}
            if period == "quarter"
            else {f"{year}.{index:02d}" for index in range(1, visible_month_end + 1)}
        )

        missing: list[tuple[str, str]] = []
        for commodity in commodities:
            for metric in metrics:
                if not metric_is_applicable(commodity, metric):
                    continue
                rows = grouped.get((commodity, metric), [])
                if metric in {"imports", "exports", "trade_flow"}:
                    # Trade charts use Comtrade/customs quantities (or EIA
                    # energy balances when Comtrade is unavailable).  USDA
                    # balance-sheet imports/exports are not interchangeable.
                    rows = []
                    for source_row in records:
                        if source_row.get("sub_category") != commodity or source_row.get("metric_type") != metric:
                            continue
                        period_value = _parse_datetime(source_row.get("period"))
                        if period_value is None or period_value < start or period_value > end or source_row.get("value") is None:
                            continue
                        source_name = str(source_row.get("source") or "").lower()
                        allowed_sources = {"comtrade"}
                        if metric in {"imports", "exports", "trade_flow"}:
                            allowed_sources.add("customs_cn")
                            if commodity in ENERGY_COMMODITIES:
                                allowed_sources.update({"eia", "jodi"})
                        elif metric == "exports" and commodity in ENERGY_COMMODITIES:
                            allowed_sources.add("eia")
                        if commodity == "iron_ore" and metric in {"supply", "demand", "inventory", "usage"}:
                            allowed_sources.update({"usgs_mcs", "usgs"})
                        if source_name in allowed_sources:
                            rows.append((period_value, cls._row_frequency(source_row)))
                if not rows:
                    missing.append((commodity, metric))
                    continue
                if period == "year":
                    if not expected_years.issubset(year_keys(rows)):
                        missing.append((commodity, metric))
                    continue
                if has_annual(rows):
                    # Annual records only satisfy annual requests.  For a
                    # month/quarter request the source is not missing; it is
                    # simply a frequency mismatch and must not trigger an
                    # endless re-fetch of the same annual dataset.
                    if period == "year" and not expected_years.issubset(year_keys(rows)):
                        missing.append((commodity, metric))
                    continue
                if not expected_periods.issubset(visible_keys(rows)):
                    missing.append((commodity, metric))
        return sorted(set(missing))

    def _is_partial_year(self, year: int, end: datetime) -> bool:
        current = _utc_naive(self.now_fn())
        return year == current.year and end < datetime(year, 12, 31, 23, 59, 59)

    @staticmethod
    def _latest_record_date(
        records: Iterable[dict[str, Any]],
        start: datetime,
        end: datetime,
    ) -> str | None:
        dates = [
            _parse_datetime(row.get("period"))
            for row in records
            if _parse_datetime(row.get("period")) is not None
            and start <= _parse_datetime(row.get("period")) <= end
            and row.get("value") is not None
        ]
        latest = max(dates, default=None)
        return latest.date().isoformat() if latest else None

    def _apply_coverage_metadata(
        self,
        charts: dict[str, dict[str, Any]],
        records: Iterable[dict[str, Any]],
        *,
        history_start: datetime,
        display_start: datetime,
        end: datetime,
        year: int,
        period: str,
    ) -> None:
        by_id = {
            str(row.get("record_id")): row
            for row in records
            if row.get("record_id")
        }
        is_partial = self._is_partial_year(year, end)
        expected_end = end.date().isoformat()

        if period == "year":
            expected_labels = [str(item) for item in range(history_start.year, year + 1)]
        elif period == "quarter":
            last_quarter = ((end.month - 1) // 3) + 1 if year == end.year else 4
            expected_labels = [f"{year}.Q{index}" for index in range(1, last_quarter + 1)]
        else:
            last_month = end.month if year == end.year else 12
            expected_labels = [f"{year}.{index:02d}" for index in range(1, last_month + 1)]

        for chart_id, payload in charts.items():
            meta = payload.setdefault("meta", {})
            meta.setdefault(
                "requestedFrequency",
                "annual" if period == "year" else "quarterly" if period == "quarter" else "monthly",
            )
            meta.setdefault("fallbackReason", None)
            meta.setdefault("missingMetrics", [])
            meta.setdefault("snapshotYear", None)
            meta.setdefault("granularity", None)
            meta.setdefault("displayTitle", None)
            meta.setdefault("qualityStatus", "valid")
            meta.setdefault("qualityIssues", [])
            meta.setdefault("selectedScope", default_scope_for_chart(chart_id, str(meta.get("requestedCommodity") or "")))
            meta.setdefault("availableScopes", [])
            meta.setdefault("scopeApplied", False)
            meta.setdefault("timeBasis", None)
            meta.setdefault("comparability", None)
            meta.setdefault("modelVersion", None)
            meta.setdefault("modelStatus", None)
            meta.setdefault("sampleCount", None)
            meta.setdefault("confidenceInterval", None)
            meta.setdefault("acceptedGaps", [])
            source_rows = [by_id[item] for item in meta.get("sourceRecordIds", []) if item in by_id]
            frequencies = {
                self._row_frequency(row)
                for row in source_rows
                if self._row_frequency(row)
            }
            source_dates = [
                _parse_datetime(row.get("period"))
                for row in source_rows
                if _parse_datetime(row.get("period")) is not None
                and _parse_datetime(row.get("period")) >= display_start
            ]
            latest = max(source_dates, default=None)
            meta["historyStart"] = history_start.date().isoformat()
            computed_latest = latest.date().isoformat() if latest else None
            if meta.get("coverage") == "snapshotFallback" and meta.get("latestAvailableDate"):
                computed_latest = meta.get("latestAvailableDate")
            meta["latestAvailableDate"] = computed_latest
            meta["timeBasis"] = meta.get("timeBasis") or meta.get("effectiveFrequency") or meta.get("frequency") or (
                "annual" if period == "year" else "quarterly" if period == "quarter" else "monthly"
            )
            # Expose freshness as structured metadata so clients can make the
            # age of a snapshot visible without guessing from the selected
            # year. Historical windows are intentionally labelled historical;
            # only the current window can be stale relative to today's date.
            if latest is not None:
                reference = _utc_naive(self.now_fn())
                age_days = max(0, (reference.date() - latest.date()).days)
                frequency_for_ttl = str(meta.get("effectiveFrequency") or meta.get("frequency") or next(iter(frequencies), "monthly")).lower()
                threshold_days = {
                    "daily": 2,
                    "weekly": 10,
                    "quarterly": 120,
                    "quarter": 120,
                    "monthly": 40,
                    "annual": 370,
                    "yearly": 370,
                    "year": 370,
                }.get(frequency_for_ttl, 40)
                is_current_window = year >= reference.year
                meta["staleness"] = {
                    "status": "stale" if is_current_window and age_days > threshold_days else "historical" if not is_current_window else "fresh",
                    "ageDays": age_days,
                    "thresholdDays": threshold_days,
                    "asOf": latest.date().isoformat(),
                }
            else:
                meta["staleness"] = {
                    "status": "unavailable",
                    "ageDays": None,
                    "thresholdDays": None,
                    "asOf": None,
                }
            if chart_id == "C10":
                # C10 can combine a price series that continues beyond the
                # latest trade observation. Label the last aligned point used
                # in the scatter plot, not the newer unused price record.
                visual_date = self._chart_latest_visual_date(payload)
                if visual_date:
                    meta["latestAvailableDate"] = visual_date
                    for source in meta.get("sources", []):
                        source["dataAsOf"] = visual_date
            visual_date = self._chart_latest_visual_date(payload)
            meta.setdefault("effectiveDataPeriod", visual_date or meta.get("latestAvailableDate"))
            # Preserve chart-specific partial states (for example C18 can
            # have a real supply component but insufficient inventory
            # history) in addition to the generic incomplete-year flag.
            meta["isPartial"] = bool(meta.get("isPartial") or (is_partial and source_rows))
            if meta.get("coverage") == "notApplicable":
                # Structural inapplicability is distinct from an upstream
                # outage and must not be rewritten to ``unavailable``.
                meta.setdefault("effectiveFrequency", meta.get("frequency") or meta.get("requestedFrequency"))
                meta["geoScope"] = "notApplicable"
                continue
            actual_labels = {str(item) for item in payload.get("dates", [])}
            if actual_labels and not (frequencies & {"annual", "yearly", "year"}) and period != "year":
                missing_periods = [label for label in expected_labels if label not in actual_labels]
            elif actual_labels and period == "year":
                missing_periods = [label for label in expected_labels if label not in actual_labels]
            else:
                missing_periods = []
            if missing_periods:
                meta["missingPeriods"] = missing_periods
                if meta.get("coverage") == "complete":
                    meta["coverage"] = "partial"
                meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [
                    _quality_issue("PARTIAL_PERIOD", f"展示窗口缺少 {len(missing_periods)} 个统计期", severity="warning")
                ])
            if meta.get("isDemo"):
                meta["coverage"] = "demo"
            elif not source_rows and meta.get("coverage") != "frequencyMismatch":
                # C14 may have a valid cross-category ranking even when the
                # selected commodity has no records at this cadence. Its
                # category rows are the drawable payload, so do not let the
                # selected-series provenance pass erase that partial view.
                if chart_id == "C14" and self._has_c14_category_deviation(payload):
                    meta["coverage"] = "partial"
                    meta["isPartial"] = True
                    meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                    meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [{
                        "code": "PARTIAL_CATEGORY",
                        "severity": "warning",
                        "message": "所选商品缺少当前频率观测，已展示同口径可计算品类",
                        "sourceIds": [], "metricIds": [], "recordIds": [],
                    }])
                else:
                    meta["coverage"] = "unavailable"
            elif meta.get("isPartial") and meta.get("coverage") in {None, "complete"}:
                meta["coverage"] = "partial"
                meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [{
                    "code": "PARTIAL_PERIOD",
                    "severity": "warning",
                    "message": "当前统计期仅部分指标具备足够的真实历史基准",
                    "sourceIds": [], "metricIds": [], "recordIds": [],
                }])
            if meta.get("coverage") in {"frequencyFallback", "snapshotFallback"}:
                meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [
                    _quality_issue(
                        "FREQUENCY_FALLBACK" if meta.get("coverage") == "frequencyFallback" else "STALE_SNAPSHOT",
                        "请求频率不可用，继续展示真实低频/快照数据" if meta.get("coverage") == "frequencyFallback" else "当前展示为最近真实快照",
                        severity="warning",
                    )
                ])
            elif meta.get("coverage") == "frequencyMismatch":
                # No compatible cadence was found and the annual/snapshot
                # fallback may itself be blocked (for example by a unit
                # conflict). Keep the chart empty, but expose the mismatch as
                # a visible warning rather than reporting a normal valid
                # payload.
                meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
                meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [{
                    "code": "FREQUENCY_FALLBACK",
                    "severity": "warning",
                    "message": "请求频率没有可用观测，未将年度/低频数据伪装成当前频率",
                    "sourceIds": [], "metricIds": [], "recordIds": [],
                }])
            # Keep the source cadence explicit when a low-frequency official
            # release is used for a monthly or quarterly view.
            if frequencies & {"annual", "yearly", "year"}:
                meta["frequency"] = "annual"
            elif frequencies & {"quarterly", "quarter"}:
                meta["frequency"] = "quarterly"
            elif frequencies:
                meta["frequency"] = "monthly"
            else:
                meta["frequency"] = "annual" if period == "year" else "quarterly" if period == "quarter" else "monthly"
            meta.setdefault("effectiveFrequency", meta.get("frequency"))
            geo_scopes = sorted({
                observed
                for row in source_rows
                for observed in [record_scope(row)]
                if observed
            })
            meta["geoScope"] = ",".join(geo_scopes) if geo_scopes else meta.get("geoScope") or "unknown"
            meta["availableScopes"] = sorted({
                observed
                for row in source_rows
                for observed in [record_scope(row)]
                if observed
            })
            # A source descriptor carries the same quality state as the chart
            # so the provenance popover cannot imply that an invalid source is
            # merely a normal annual fallback.
            meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []))
            # Keep the structured source cards aligned with the final chart
            # coverage (complete/partial/frequencyFallback/unavailable).
            for source in meta.get("sources", []):
                source["coverage"] = meta.get("coverage", source.get("coverage"))
                source["qualityStatus"] = meta.get("qualityStatus", "valid")
                source["qualityIssues"] = meta.get("qualityIssues", [])

    def _stale_pairs(self, records: Iterable[dict[str, Any]]) -> list[tuple[str, str]]:
        now = _utc_naive(self.now_fn())
        latest: dict[tuple[str, str], tuple[datetime, str]] = {}
        for row in records:
            fetched_at = _parse_datetime(row.get("fetched_at"))
            pair = (row.get("sub_category"), row.get("metric_type"))
            if fetched_at is None or not pair[0] or not pair[1]:
                continue
            frequency = str((row.get("raw_metadata") or {}).get("frequency") or "monthly").lower()
            if pair not in latest or fetched_at > latest[pair][0]:
                latest[pair] = (fetched_at, frequency)
        stale = []
        ttl_by_frequency = {
            "daily": 24 * float(os.getenv("CHART_DATA_TTL_DAILY", "1")),
            "weekly": 24 * 8,
            "monthly": 24 * float(os.getenv("CHART_DATA_TTL_MONTHLY", "40")),
            "annual": 24 * 370,
        }
        for pair, (fetched_at, frequency) in latest.items():
            # Historical rows remain useful, but a configured source should be
            # allowed to refresh records that have aged beyond its cadence.
            age_hours = max(0, (now - fetched_at).total_seconds() / 3600)
            ttl = ttl_by_frequency.get(frequency, ttl_by_frequency["monthly"])
            if age_hours > ttl:
                stale.append(pair)
        return stale

    def _fetch_missing(
        self,
        commodities: set[str],
        metrics: set[str],
        start: datetime,
        end: datetime,
        missing: list[tuple[str, str]] | None = None,
        existing_records: Iterable[dict[str, Any]] | None = None,
        batch_writer: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        missing_set = set(missing or [(commodity, metric) for commodity in commodities for metric in metrics])
        existing = list(existing_records or [])
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        for commodity in sorted(commodities):
            needed = {metric for item, metric in missing_set if item == commodity}
            if not needed:
                continue
            # Group metrics by adapter so one EIA/USDA call can still return
            # several fields, while each group starts near its actual gap
            # instead of re-downloading the complete 2020-present window.
            groups: list[set[str]] = []
            trade_group = needed & {"imports", "exports", "trade_flow"}
            if trade_group:
                groups.append(trade_group)
            remaining = needed - trade_group
            eia_group = remaining & {"price", "supply", "demand", "inventory", "usage", "imports", "exports"}
            if commodity in ENERGY_COMMODITIES and eia_group:
                groups.append(eia_group)
                remaining -= eia_group
            balance_group = remaining & {"supply", "demand", "inventory", "usage", "production"}
            if balance_group and commodity in CROP_COMMODITIES + ("iron_ore",):
                groups.append(balance_group)
                remaining -= balance_group
            if remaining:
                groups.extend({metric} for metric in sorted(remaining))
            for group in groups:
                group_start = start if missing is None else min(
                    self._incremental_start_for_metric(commodity, metric, start, end, existing)
                    for metric in group
                )
                # An explicit source selection is also a source repair
                # request. Do not let a complete PSD/Comtrade watermark
                # suppress the first backfill of a newly enabled official
                # source such as USDA ERS.
                if self.allowed_sources and not any(
                    str(row.get("source") or "").lower() in self.allowed_sources
                    and str(row.get("sub_category") or "") == commodity
                    and str(row.get("metric_type") or "") in group
                    for row in existing
                ):
                    group_start = start
                try:
                    source_records, source_warnings = self._fetch_for_commodity(
                        commodity,
                        group,
                        group_start,
                        end,
                        batch_writer=batch_writer,
                    )
                except TypeError as exc:
                    if "batch_writer" not in str(exc):
                        raise
                    # Small service doubles used by deployments/tests may
                    # still implement the pre-checkpoint adapter signature.
                    source_records, source_warnings = self._fetch_for_commodity(commodity, group, group_start, end)
                records.extend(source_records)
                warnings.extend(source_warnings)
                if source_records and batch_writer:
                    # Comtrade has already flushed one checkpoint per period
                    # inside its adapter.  Keep a final batch only for
                    # fallback providers or adapters that do not checkpoint
                    # at period granularity.
                    non_comtrade = [row for row in source_records if str(row.get("source") or "").lower() != "comtrade"]
                    if non_comtrade:
                        batch_writer(self._dedupe_records(non_comtrade))
                    elif not any(str(row.get("source") or "").lower() == "comtrade" for row in source_records):
                        batch_writer(self._dedupe_records(source_records))
        return records, warnings

    @staticmethod
    def _incremental_start_for_metric(
        commodity: str,
        metric: str,
        start: datetime,
        end: datetime,
        records: list[dict[str, Any]],
    ) -> datetime:
        rule = source_rule(commodity, metric)
        frequency = str(rule.get("frequency") or "monthly").lower()
        if "annual" in frequency:
            cadence_start = datetime(max(start.year, end.year - 2), 1, 1)
        elif "weekly" in frequency:
            cadence_start = end - timedelta(days=56)
        elif "monthly" in frequency:
            cadence_start = end - timedelta(days=548)
        else:
            cadence_start = end - timedelta(days=14)
        source_names = {str(rule.get("source") or "").lower(), *(str(item).lower() for item in rule.get("fallback", []) or [])}
        latest = max(
            (
                _parse_datetime(row.get("period"))
                for row in records
                if row.get("sub_category") == commodity
                and row.get("metric_type") == metric
                and str(row.get("source") or "").lower() in source_names
                and _parse_datetime(row.get("period")) is not None
            ),
            default=None,
        )
        if latest is None:
            return start
        # When a source has an old watermark, start from that watermark so a
        # cold/incomplete snapshot is repaired.  For a current watermark,
        # retain the cadence lookback to capture provider revisions.
        if latest is not None and latest < cadence_start:
            cadence_start = datetime(latest.year, latest.month, 1)
        return max(start, cadence_start)

    def _fetch_for_commodity(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
        batch_writer: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        if not _external_fetch_enabled():
            return [], []
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        price_fetched = False
        if "price" in metrics:
            # Keep one source for the complete price request.  Energy uses EIA
            # when configured; the Pink Sheet is the official monthly source
            # for crops/iron ore and a useful official fallback for energy;
            # any unavailable official price falls back to the explicitly-
            # labelled market feed.
            if commodity in ENERGY_COMMODITIES and self._source_allowed("eia"):
                fetched, warning = self._fetch_eia(commodity, start, end, {"price"})
                if not fetched and commodity in WORLD_BANK_PRICE_COLUMNS and self._source_allowed("world_bank"):
                    official_records, official_warning = self._fetch_world_bank(commodity, start, end)
                    fetched = official_records
                    warning = "; ".join(item for item in (warning, official_warning) if item)
                if not fetched and commodity in MARKET_PRICE_SPECS and self._source_allowed("yahoo_finance"):
                    market_records, market_warning = self._fetch_market_price(commodity, start, end)
                    fetched = market_records
                    warning = "; ".join(item for item in (warning, market_warning) if item)
            elif commodity in WORLD_BANK_PRICE_COLUMNS and self._source_allowed("world_bank"):
                fetched, warning = self._fetch_world_bank(commodity, start, end)
                if not fetched and commodity in MARKET_PRICE_SPECS and self._source_allowed("yahoo_finance"):
                    market_records, market_warning = self._fetch_market_price(commodity, start, end)
                    fetched = market_records
                    warning = "; ".join(item for item in (warning, market_warning) if item)
            elif commodity in MARKET_PRICE_SPECS and self._source_allowed("yahoo_finance"):
                fetched, warning = self._fetch_market_price(commodity, start, end)
            else:
                fetched, warning = [], None
            records.extend(fetched)
            price_fetched = bool(fetched)
            if warning:
                warnings.append(warning)

        # Comtrade is public in preview mode.  Fetch it for imports/exports as
        # well as trade-flow charts; the key is optional and only increases the
        # available quota on the official endpoint.
        trade_metrics = set(metrics) & {"imports", "exports", "trade_flow"}
        trade_records: list[dict[str, Any]] = []
        if trade_metrics and self._source_allowed("comtrade"):
            fetched, warning = self._fetch_comtrade(commodity, start, end, trade_metrics, batch_writer=batch_writer)
            # A keyed monthly endpoint can be temporarily unavailable or can
            # omit a newly released month.  Retry the official annual endpoint
            # as a source-level downgrade; the chart layer will still label it
            # as annual and never manufacture monthly points.
            if not fetched and os.getenv("COMTRADE_API_KEY", "").strip() and os.getenv("COMTRADE_FREQUENCY", "M").strip().upper() == "M":
                annual_fetched, annual_warning = self._fetch_comtrade(
                    commodity,
                    start,
                    end,
                    trade_metrics,
                    batch_writer=batch_writer,
                    frequency_override="A",
                )
                fetched = annual_fetched
                warning = "; ".join(item for item in (warning, annual_warning) if item)
            trade_records.extend(fetched)
            records.extend(fetched)
            if warning:
                warnings.append(warning)

        fetched_trade_metrics = {str(row.get("metric_type")) for row in trade_records}
        source_metrics = set(metrics) - {"trade_flow", "price"}
        # Prefer bilateral Comtrade totals for the import/export charts.  USDA
        # remains the fallback when the preview endpoint has no row.
        source_metrics -= fetched_trade_metrics & {"imports", "exports"}

        # Energy balance data are configured as individual EIA series.  A
        # missing EIA key/series is reported explicitly; it is not replaced by
        # a price or synthetic value.
        if commodity in ENERGY_COMMODITIES and self._source_allowed("eia"):
            energy_metrics = source_metrics & {"imports", "exports", "supply", "demand", "inventory", "usage"}
            if energy_metrics:
                fetched, warning = self._fetch_eia(commodity, start, end, energy_metrics)
                records.extend(fetched)
                fetched_metrics = {str(row.get("metric_type")) for row in fetched}
                source_metrics -= fetched_metrics
                if warning:
                    warnings.append(warning)

        # JODI is an opt-in international/China-scope complement to EIA.  It
        # is intentionally not downloaded on ordinary backfills because its
        # oil world file is a large compressed release.  Selecting
        # ``--sources jodi`` (or setting JODI_ENABLED=true) makes it a real
        # source in the same normalized material_records table.
        jodi_enabled = self._source_allowed("jodi") and (
            bool(self.allowed_sources)
            or os.getenv("JODI_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        )
        if commodity in ENERGY_COMMODITIES and jodi_enabled:
            jodi_metrics = set(metrics) & {"imports", "exports", "supply", "demand", "inventory", "usage"}
            if jodi_metrics:
                fetched, warning = self._fetch_jodi(commodity, jodi_metrics, start, end)
                records.extend(fetched)
                if warning:
                    warnings.append(warning)
                # A selected JODI run is allowed to fill a metric that EIA
                # could not provide, while retaining both sources when both
                # have observations for later provenance comparison.
                source_metrics -= {str(row.get("metric_type")) for row in fetched}

        balance_metrics = source_metrics - {"imports", "exports", "trade_flow"}
        if commodity in USDA_PSD_CODES and balance_metrics and self._source_allowed("usda_psd"):
            fetched, warning = self._fetch_usda_psd(commodity, balance_metrics, start, end)
            records.extend(fetched)
            if warning:
                warnings.append(warning)

        # ERS is an official US-only cadence complement to global PSD.  Keep
        # both sources when both are enabled: annual charts can continue to
        # use PSD, while quarter/month requests select the real ERS cadence.
        if commodity in CROP_COMMODITIES and balance_metrics and self._source_allowed("usda_ers"):
            fetched, warning = self._fetch_usda_ers(commodity, balance_metrics, start, end)
            records.extend(fetched)
            if warning:
                warnings.append(warning)

        if os.getenv("FAOSTAT_API_BASE", "").strip() and commodity in CROP_COMMODITIES and self._source_allowed("fao"):
            fao_metrics = set(balance_metrics)
            fetched, warning = self._fetch_fao(commodity, fao_metrics, start, end) if fao_metrics else ([], None)
            records.extend(fetched)
            if warning:
                warnings.append(warning)
        need_usgs_risk_price = commodity == "iron_ore" and "price" in metrics and bool({"inventory", "imports"} & set(metrics))
        if commodity == "iron_ore" and (source_metrics or need_usgs_risk_price) and (
            self._source_allowed("usgs_mcs") or self._source_allowed("usgs")
        ):
            usgs_metrics = set(source_metrics) | ({"price"} if need_usgs_risk_price else set())
            fetched, warning = self._fetch_usgs_mcs(commodity, usgs_metrics, start, end)
            records.extend(fetched)
            if warning:
                warnings.append(warning)
            source_metrics -= {str(row.get("metric_type")) for row in fetched}
        customs_metrics = (set(metrics) & {"imports", "exports", "trade_flow"}) - fetched_trade_metrics
        if customs_metrics and self._source_allowed("customs_cn") and (
            os.getenv("CUSTOMS_CN_URL", "").strip() or os.getenv("CUSTOMS_CN_FILE", "").strip()
        ):
            fetched, warning = self._fetch_customs_cn(commodity, start, end)
            records.extend(fetched)
            if warning:
                warnings.append(warning)
        if "price" in metrics and not price_fetched and self._source_allowed("world_bank") and commodity == "iron_ore":
            fetched, warning = self._fetch_world_bank(commodity, start, end)
            records.extend(fetched)
            if warning:
                warnings.append(warning)
        weather_metrics = set(metrics) & {"weather_temperature", "weather_precipitation", "weather_anomaly"}
        if weather_metrics and commodity in CROP_COMMODITIES:
            # NASA POWER is the sole production source.  Open-Meteo is only
            # fetched when explicitly selected and is tagged as a validation
            # source; C16 never merges the two providers by date.
            nasa_enabled = self._source_allowed("nasa_power") and (
                bool(self.allowed_sources)
                or os.getenv("NASA_POWER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
            )
            if nasa_enabled:
                fetched, warning = self._fetch_nasa_power(commodity, start, end)
                records.extend([row for row in fetched if row.get("metric_type") in weather_metrics or row.get("metric_type") in {"weather_temperature", "weather_precipitation"}])
                if warning:
                    warnings.append(warning)
            if self._source_allowed("open_meteo") and "open_meteo" in self.allowed_sources:
                fetched, warning = self._fetch_open_meteo(commodity, start, end)
                # Validation records are allowed into the warehouse for audit,
                # but are deliberately not selected as C16's primary source.
                records.extend(fetched)
                if warning:
                    warnings.append(warning)
        return records, warnings

    def _fetch_market_price(
        self,
        commodity: str,
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch a daily public futures series and normalise its unit.

        The endpoint is deliberately used only for price metrics.  It is a
        public chart feed rather than an official statistical release, so the
        provider and original unit are retained in ``raw_metadata`` and the
        source URL is exposed to the report trace.
        """
        # Yahoo's public chart feed is a real market-data source, but its
        # published terms/help prohibit redistribution and automated
        # collection by default.  Keep it as an explicit operator opt-in;
        # official World Bank/EIA sources remain the normal price path.
        provider = os.getenv("MARKET_PRICE_PROVIDER", "off").strip().lower()
        if provider in {"", "off", "none", "disabled"}:
            return [], None
        spec = MARKET_PRICE_SPECS.get(commodity)
        if not spec:
            return [], None
        symbol = os.getenv(f"YAHOO_SYMBOL_{commodity.upper()}", spec["symbol"]).strip()
        if not symbol:
            return [], None
        base_url = os.getenv(
            "YAHOO_CHART_BASE_URL",
            "https://query1.finance.yahoo.com/v8/finance/chart",
        ).strip().rstrip("/")
        url = f"{base_url}/{symbol}"
        period1 = int(start.replace(tzinfo=timezone.utc).timestamp())
        period2 = int((end + timedelta(days=1)).replace(tzinfo=timezone.utc).timestamp())
        payload, warning = self._request_json(url, {
            "period1": period1,
            "period2": period2,
            "interval": "1d",
            "events": "history",
            "includeAdjustedClose": "true",
        })
        if warning or not payload:
            return [], warning or f"市场价格源未返回数据：{symbol}"
        if not isinstance(payload, dict):
            return [], "市场价格源返回格式无法识别"

        chart = payload.get("chart") or {}
        error = chart.get("error") if isinstance(chart, dict) else None
        if error:
            message = error.get("description") if isinstance(error, dict) else str(error)
            return [], f"市场价格源返回错误：{message}"
        result_rows = chart.get("result") or [] if isinstance(chart, dict) else []
        result = result_rows[0] if result_rows else None
        if not isinstance(result, dict):
            return [], f"市场价格源未找到序列：{symbol}"

        timestamps = result.get("timestamp") or []
        indicators = result.get("indicators") or {}
        quotes = indicators.get("quote") or [] if isinstance(indicators, dict) else []
        closes = quotes[0].get("close") if quotes and isinstance(quotes[0], dict) else []
        if not closes:
            return [], f"市场价格源未返回收盘价：{symbol}"

        factor = float(spec["conversion_factor"])
        records: list[dict[str, Any]] = []
        for raw_timestamp, raw_close in zip(timestamps, closes):
            value = _number(raw_close)
            if value is None:
                continue
            try:
                period = datetime.fromtimestamp(int(raw_timestamp), timezone.utc).replace(tzinfo=None)
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            if period < start or period > end:
                continue
            records.append(_normalized_record(
                source="yahoo_finance",
                commodity=commodity,
                metric="price",
                period=period,
                value=value * factor,
                unit=COMMODITY_UNITS[commodity],
                region="US",
                source_url=url,
                raw_metadata={
                    "provider": "Yahoo Finance Chart API",
                    "symbol": symbol,
                    "field": "close",
                    "frequency": "daily",
                    "market": spec["market"],
                    "source_unit": spec["source_unit"],
                    "conversion_factor": factor,
                },
                geo_ref={"country_code": "US", "market": spec["market"]},
            ))
        if not records:
            return [], f"市场价格源在查询窗口内没有有效数据：{symbol}"
        return records, None

    def _request_json(self, url: str, params: dict[str, Any]) -> tuple[dict[str, Any] | list[Any] | None, str | None]:
        retries = max(0, min(5, int(os.getenv("CHART_FETCH_RETRIES", "4"))))
        for attempt in range(retries + 1):
            try:
                with self.http_client_factory(timeout=chart_http_timeout(), follow_redirects=True) as client:
                    response = client.get(
                        url,
                        params=params,
                        headers={
                            "Accept": "application/json",
                            "User-Agent": os.getenv(
                                "CHART_HTTP_USER_AGENT",
                                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                            ),
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    self._last_json_response_hash = hashlib.sha256(response.content).hexdigest()
                    return payload, None
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                if status_code not in {408, 425, 429, 500, 502, 503, 504} or attempt >= retries:
                    return None, f"图表数据源请求失败：{url}（HTTP {status_code}）"
                retry_after = _number(exc.response.headers.get("Retry-After"), 0) or 0
                base_delay = retry_after or (2 ** attempt)
                jitter = random.uniform(0.0, min(0.5, base_delay * 0.2))
                time.sleep(min(12.0, max(0.25, base_delay + jitter)))
            except Exception as exc:  # pragma: no cover - provider failures are covered with fakes
                return None, f"图表数据源请求失败：{url}（{type(exc).__name__}）"
        return None, f"图表数据源请求失败：{url}（重试耗尽）"

    def _request_bytes(self, url: str, *, accept: str = "text/csv, application/octet-stream") -> tuple[bytes | None, str | None]:
        """Download an official source file while preserving the byte hash."""
        try:
            with self.http_client_factory(timeout=chart_http_timeout(), follow_redirects=True) as client:
                response = client.get(
                    url,
                    headers={
                        "Accept": accept,
                        "User-Agent": os.getenv(
                            "CHART_HTTP_USER_AGENT",
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                        ),
                    },
                )
                response.raise_for_status()
                return response.content, None
        except Exception as exc:  # pragma: no cover - provider failures are covered with fakes
            return None, f"图表文件源请求失败：{url}（{type(exc).__name__}）"

    @staticmethod
    def _decode_ers_csv(payload: bytes) -> str:
        """Decode an ERS export without losing the source's column names.

        The two ERS files have been published with UTF-8 and Windows codepage
        variants over time.  The parser accepts both and normalises only the
        punctuation used in marketing-year labels; numeric cells are never
        repaired or guessed.
        """
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                return payload.decode(encoding)
            except UnicodeDecodeError:
                continue
        return payload.decode("utf-8", errors="replace")

    @staticmethod
    def _ers_text(value: Any) -> str:
        # Some ERS downloads contain a replacement character where a legacy
        # en-dash byte was decoded.  It is safe to normalise this label text;
        # values and units are parsed independently and are not modified.
        return re.sub(
            r"\s+",
            " ",
            str(value or "")
            .replace("\ufeff", "")
            .replace("\ufffdC", "-")
            .replace("�C", "-")
            .replace("–", "-")
            .replace("—", "-"),
        ).strip()

    @staticmethod
    def _ers_marketing_year_start(value: Any) -> int | None:
        match = re.search(r"(?:19|20)\d{2}", str(value or ""))
        return int(match.group()) if match else None

    @classmethod
    def _ers_period(
        cls,
        commodity: str,
        market_year: Any,
        provider_period: Any,
        frequency: str,
    ) -> datetime | None:
        """Map ERS marketing-year periods to their real calendar start."""
        start_year = cls._ers_marketing_year_start(market_year)
        if start_year is None:
            start_year = cls._ers_marketing_year_start(provider_period)
        if start_year is None:
            return None
        cadence = cls._ers_text(frequency).lower()
        period_text = cls._ers_text(provider_period).lower()
        if cadence in {"annual", "yearly", "year"} or "my total" in period_text or "marketing year sep-aug" in period_text:
            return datetime(start_year, 1, 1)
        quarter_match = re.search(r"\bq\s*([1-4])\b", period_text)
        if not quarter_match:
            quarter_match = re.search(r"(sep|sept|dec|mar|june|jun)\.?\s*[- ]", period_text)
        if quarter_match:
            if quarter_match.lastindex == 1 and quarter_match.group(1).isdigit():
                quarter = int(quarter_match.group(1))
            else:
                prefix = quarter_match.group(1)
                quarter = {"sep": 1, "sept": 1, "dec": 2, "mar": 3, "june": 4, "jun": 4}.get(prefix, 0)
            if not quarter:
                return None
            month = (9, 12, 3, 6)[quarter - 1]
            return datetime(start_year + (1 if month < 9 else 0), month, 1)
        return None

    @staticmethod
    def _ers_to_1000_metric_ton(commodity: str, value: float, unit: Any) -> tuple[float, float]:
        """Convert an ERS quantity to the dashboard's ``1000 MT`` unit."""
        normalized = re.sub(r"[^a-z0-9]+", " ", str(unit or "").lower()).strip()
        bushel_kg = float(USDA_ERS_BUSHEL_TO_KG[commodity])
        if "million bushel" in normalized:
            factor = bushel_kg
        elif "thousand bushel" in normalized:
            factor = bushel_kg / 1000
        elif "million metric ton" in normalized or "million tonne" in normalized:
            factor = 1000.0
        elif "thousand metric ton" in normalized or "thousand tonne" in normalized or "1000 metric ton" in normalized:
            factor = 1.0
        elif normalized in {"metric ton", "metric tonne", "ton", "tonne"}:
            factor = 0.001
        else:
            return value, 1.0
        return value * factor, factor

    def _fetch_usda_ers(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch the official USDA ERS crop balance tables.

        Corn uses Feed Grains Table 4.  Soybeans use Oil Crops Table 3 for
        marketing-year totals and Table 6 for crop-year quarters.  ERS is a
        US-only source and is therefore a cadence/geography complement to
        USDA PSD, never a silent replacement for global PSD values.
        """
        requested = set(metrics) & {"supply", "demand", "inventory", "production", "usage"}
        url = (
            os.getenv("USDA_ERS_FEED_GRAINS_URL", USDA_ERS_FEED_GRAINS_URL)
            if commodity == "corn"
            else os.getenv("USDA_ERS_OIL_CROPS_URL", USDA_ERS_OIL_CROPS_URL)
            if commodity == "soybean"
            else ""
        ).strip()
        if not requested or not url or commodity not in CROP_COMMODITIES:
            return [], None
        payload, warning = self._request_bytes(url)
        if warning or not payload:
            return [], warning or f"USDA ERS 未返回 {commodity} 文件"
        file_hash = hashlib.sha256(payload).hexdigest()
        text = self._decode_ers_csv(payload)
        try:
            rows = csv.DictReader(io.StringIO(text))
            source_rows = list(rows)
        except csv.Error as exc:
            return [], f"USDA ERS CSV 解析失败：{type(exc).__name__}"

        if commodity == "corn":
            attribute_map = {
                "total supply": "supply",
                "total use": "demand",
                "ending stocks": "inventory",
                "total domestic use": "usage",
                "production": "production",
            }
        else:
            attribute_map = {
                "total supply": "supply",
                "total disappearance": "demand",
                "ending stocks": "inventory",
                "production": "production",
            }

        records: list[dict[str, Any]] = []
        by_period_metric: dict[tuple[datetime, str], dict[str, Any]] = {}
        release_date = os.getenv("USDA_ERS_RELEASE_DATE", "").strip()

        def append_record(
            *,
            metric: str,
            period: datetime,
            value: float,
            original_unit: str,
            frequency: str,
            market_year: str,
            provider_period: str,
            table_name: str,
            attribute: str,
            formula: str | None = None,
        ) -> None:
            converted, conversion_factor = self._ers_to_1000_metric_ton(commodity, value, original_unit)
            raw_metadata: dict[str, Any] = {
                "dataset": "USDA ERS Feed Grains Database" if commodity == "corn" else "USDA ERS Oil Crops Yearbook",
                "table": table_name,
                "attribute": attribute,
                "frequency": frequency,
                "providerPeriod": provider_period,
                "marketingYear": market_year,
                "geoScope": "US",
                "sourceUnit": original_unit,
                "conversionFactorTo1000MT": conversion_factor,
                "fileHash": file_hash,
            }
            marketing_bounds = _marketing_year_bounds(market_year)
            if marketing_bounds:
                marketing_start, marketing_end = marketing_bounds
                raw_metadata.update({
                    "marketingYearLabel": _marketing_year_label(market_year),
                    "marketingYearStart": f"{marketing_start}-09-01",
                    "marketingYearEnd": f"{marketing_end}-08-31",
                    "timeBasis": "marketing_year",
                })
            if release_date:
                raw_metadata["releaseDate"] = release_date
            if formula:
                raw_metadata.update({"derived": True, "formula": formula})
            record = _normalized_record(
                source="usda_ers",
                commodity=commodity,
                metric=metric,
                period=period,
                value=converted,
                unit="1000 MT",
                region="US",
                source_url=url,
                raw_metadata=raw_metadata,
                geo_ref={"country_code": "US"},
            )
            records.append(record)
            by_period_metric[(period, metric)] = record

        for row in source_rows:
            if not isinstance(row, dict):
                continue
            if commodity == "corn":
                table_name = self._ers_text(row.get("table_name"))
                if not re.match(r"^table\s*4\b", table_name.lower()):
                    continue
                geography = self._ers_text(row.get("geography"))
                market_year = self._ers_text(row.get("year"))
                frequency = self._ers_text(row.get("frequency")).lower()
                provider_period = self._ers_text(row.get("timeperiod"))
                attribute = self._ers_text(row.get("attribute"))
                original_unit = self._ers_text(row.get("unit"))
                amount = _number(row.get("amount"))
            else:
                table_number = self._ers_text(row.get("Table_number"))
                if table_number not in {"3", "6"}:
                    continue
                table_name = self._ers_text(row.get("Table_name"))
                geography = self._ers_text(row.get("Geography_Desc"))
                if geography.lower() not in {"united states", "us", "u.s."}:
                    continue
                market_year = self._ers_text(row.get("Marketing_Year"))
                provider_period = self._ers_text(row.get("Timeperiod_Desc"))
                attribute = self._ers_text(row.get("Attribute_Desc"))
                original_unit = self._ers_text(row.get("Unit_Desc"))
                amount = _number(row.get("Amount"))
                # Table 3 is the annual balance; Table 6's MY Total repeats
                # it, while its four named crop-year periods are quarterly.
                if table_number == "3" and provider_period.lower() != "my total":
                    continue
                if table_number == "6" and not re.search(r"\bq\s*[1-4]\b|sep\.?\s*[-]|dec\.?\s*[-]|mar\.?\s*[-]|june\.?\s*[-]", provider_period.lower()):
                    continue
                frequency = "annual" if table_number == "3" else "quarterly"
            metric = attribute_map.get(attribute.lower())
            if metric not in requested or amount is None:
                continue
            period = self._ers_period(commodity, market_year, provider_period, frequency)
            if period is None or not (start <= period <= end):
                continue
            append_record(
                metric=metric,
                period=period,
                value=amount,
                original_unit=original_unit,
                frequency=frequency,
                market_year=market_year,
                provider_period=provider_period,
                table_name=table_name,
                attribute=attribute,
            )

        # The soybean tables publish disappearance and exports, but not a
        # single "total domestic use" field.  Derive it only where both
        # same-period observations exist, and expose the exact formula.
        if commodity == "soybean" and "usage" in requested:
            # Exports are parsed only when explicitly requested above; use a
            # local second pass over the source rows to keep trade metrics out
            # of the dashboard source-selection path.
            export_values: dict[datetime, tuple[float, dict[str, Any]]] = {}
            for row in source_rows:
                if self._ers_text(row.get("Table_number")) not in {"3", "6"}:
                    continue
                attribute = self._ers_text(row.get("Attribute_Desc")).lower()
                if attribute != "exports":
                    continue
                table_number = self._ers_text(row.get("Table_number"))
                provider_period = self._ers_text(row.get("Timeperiod_Desc"))
                if table_number == "3" and provider_period.lower() != "my total":
                    continue
                if table_number == "6" and not re.search(r"\bq\s*[1-4]\b|sep\.?\s*[-]|dec\.?\s*[-]|mar\.?\s*[-]|june\.?\s*[-]", provider_period.lower()):
                    continue
                amount = _number(row.get("Amount"))
                period = self._ers_period(commodity, self._ers_text(row.get("Marketing_Year")), provider_period, "annual" if table_number == "3" else "quarterly")
                if amount is None or period is None or not (start <= period <= end):
                    continue
                converted, _ = self._ers_to_1000_metric_ton(commodity, amount, self._ers_text(row.get("Unit_Desc")))
                export_values[period] = (converted, row)
            for (period, _metric), demand_record in list(by_period_metric.items()):
                if _metric != "demand" or period not in export_values:
                    continue
                export_value, export_row = export_values[period]
                usage_value = float(demand_record["value"]) - export_value
                if usage_value < 0:
                    continue
                raw = demand_record.get("raw_metadata") or {}
                append_record(
                    metric="usage",
                    period=period,
                    value=usage_value,
                    original_unit="1000 MT",
                    frequency=str(raw.get("frequency") or "quarterly"),
                    market_year=str(raw.get("marketingYear") or ""),
                    provider_period=str(raw.get("providerPeriod") or ""),
                    table_name=str(raw.get("table") or ""),
                    attribute="Derived domestic use",
                    formula="total_disappearance - exports",
                )

        if not records:
            return [], f"USDA ERS 在查询窗口内没有 {commodity} 的可用供需数据"
        return records, None

    def _request_xml(self, url: str, body: str, soap_action: str) -> tuple[bytes | None, str | None]:
        try:
            with self.http_client_factory(timeout=chart_http_timeout(), follow_redirects=True) as client:
                response = client.post(
                    url,
                    content=body.encode("utf-8"),
                    headers={
                        "Accept": "text/xml, application/xml",
                        "Content-Type": "text/xml; charset=utf-8",
                        "SOAPAction": soap_action,
                        "User-Agent": os.getenv(
                            "CHART_HTTP_USER_AGENT",
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                        ),
                    },
                )
                response.raise_for_status()
                return response.content, None
        except Exception as exc:  # pragma: no cover - provider failures are covered with fakes
            return None, f"图表数据源请求失败：{url}（{type(exc).__name__}）"

    def _fetch_eia(
        self,
        commodity: str,
        start: datetime,
        end: datetime,
        metrics: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch configured EIA series and map each series to one metric.

        EIA exposes many datasets and revisions.  Series IDs therefore remain
        configuration, while this adapter provides one consistent parser and
        provenance envelope.  The old ``EIA_SERIES_<COMMODITY>`` price setting
        is still accepted for backwards compatibility.
        """
        requested = set(metrics or {"price"})
        api_key = os.getenv("EIA_API_KEY", "").strip()
        if not api_key:
            return [], f"configurationMissing:eia:EIA_API_KEY（{commodity}）"
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        for metric in sorted(requested):
            env_name = f"EIA_SERIES_{commodity.upper()}_{metric.upper()}"
            series = os.getenv(env_name, "").strip()
            if metric == "price" and not series:
                series = os.getenv(f"EIA_SERIES_{commodity.upper()}", "").strip()
            if not series:
                warnings.append(f"configurationMissing:eia:{env_name}")
                continue
            url = f"https://api.eia.gov/v2/seriesid/{series}"
            payload, warning = self._request_json(url, {
                "api_key": api_key,
                "start": start.date().isoformat(),
                "end": end.date().isoformat(),
                "sort[0][column]": "period",
                "sort[0][direction]": "asc",
                "length": 5000,
            })
            if warning:
                warnings.append(warning)
                continue
            rows = payload.get("response", {}).get("data", []) if isinstance(payload, dict) else []
            if not isinstance(rows, list):
                warnings.append(f"EIA 返回格式无法识别：{series}")
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                period = self._parse_provider_period(_first_value(row, "period", "date"))
                value = _number(_first_value(row, "value", "price"))
                if period is None or value is None or not (start <= period <= end):
                    continue
                frequency = self._provider_frequency(_first_value(row, "period", "date"), series)
                unit = str(
                    _first_value(row, "units", "unit", "unitName", "unit_description")
                    or (COMMODITY_UNITS[commodity] if metric == "price" else os.getenv(f"EIA_UNIT_{commodity.upper()}_{metric.upper()}", "provider"))
                )
                records.append(_normalized_record(
                    source="eia",
                    commodity=commodity,
                    metric=metric,
                    period=period,
                    value=value,
                    unit=unit,
                    region="US",
                    source_url=url,
                    raw_metadata={
                        "dataset": "EIA API v2",
                        "series": series,
                        "frequency": frequency,
                        "metric": metric,
                        "providerPeriod": _first_value(row, "period", "date"),
                        "rawUnit": _first_value(row, "units", "unit", "unitName", "unit_description"),
                    },
                    geo_ref={"country_code": "US"},
                ))
            if not any(row.get("metric_type") == metric for row in records):
                warnings.append(f"EIA 在查询窗口内没有 {commodity}/{metric}：{series}")
        return records, "; ".join(dict.fromkeys(warnings)) or None

    @staticmethod
    def _provider_frequency(value: Any, series: Any = None) -> str:
        # EIA series identifiers encode the publication cadence in their
        # suffix.  Weekly series often return an ordinary YYYY-MM-DD date,
        # which cannot be distinguished from a daily series by the date alone.
        suffix = str(series or "").strip().upper().rsplit(".", 1)[-1]
        suffix_frequency = {
            "D": "daily",
            "W": "weekly",
            "M": "monthly",
            "Q": "quarterly",
            "A": "annual",
        }.get(suffix)
        if suffix_frequency:
            return suffix_frequency
        text = str(value or "").strip().upper()
        if re.match(r"^\d{4}-W\d{1,2}", text) or re.match(r"^W\d{1,2}", text):
            return "weekly"
        if re.match(r"^\d{4}[-/]\d{1,2}$", text):
            return "monthly"
        if re.match(r"^\d{4}$", text):
            return "annual"
        return "provider"

    @staticmethod
    def _parse_provider_period(value: Any) -> datetime | None:
        text = str(value or "").strip()
        if not text:
            return None
        compact_month = re.match(r"^(\d{4})M(\d{2})$", text.upper())
        if compact_month:
            try:
                return datetime(int(compact_month.group(1)), int(compact_month.group(2)), 1)
            except ValueError:
                return None
        if re.match(r"^\d{6}$", text):
            try:
                return datetime(int(text[:4]), int(text[4:]), 1)
            except ValueError:
                return None
        weekly = re.match(r"^(\d{4})-?W(\d{1,2})$", text.upper())
        if weekly:
            year, week = int(weekly.group(1)), int(weekly.group(2))
            try:
                return datetime.fromisocalendar(year, week, 1)
            except ValueError:
                return None
        return _parse_datetime(text)

    def _fetch_usda_psd_rest(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch annual world PSD rows through the FAS Open Data REST API.

        The REST service is keyed and returns one market year per request.  A
        year-at-a-time loop is deliberate: a failed release does not discard
        the successful years, and the caller can fall back to the legacy SOAP
        service when the REST credential or endpoint is unavailable.
        """
        code = USDA_PSD_CODES.get(commodity)
        requested = set(metrics) & {"imports", "exports", "supply", "demand", "inventory", "production", "usage"}
        api_key = (
            os.getenv("USDA_PSD_API_KEY", "").strip()
            or os.getenv("USDA_API_KEY", "").strip()
            or os.getenv("API_DATA_GOV_KEY", "").strip()
        )
        if not code or not requested or not api_key:
            return [], None
        base = os.getenv("USDA_PSD_API_BASE", USDA_PSD_API_BASE).strip().rstrip("/") or USDA_PSD_API_BASE
        attribute_map = {
            "production": "production",
            "total production": "production",
            "total supply": "supply",
            "total consumption": "demand",
            "domestic consumption": "demand",
            "total dom. cons.": "demand",
            "total dom cons": "demand",
            "ending stocks": "inventory",
            # USDA PSD's beginning stocks are the opening balance of the
            # marketing year (normally the prior year's ending stocks), not
            # a second inventory observation.  Mapping them into the same
            # metric would double-count the balance sheet.
            "imports": "imports",
            "my imports": "imports",
            # Imports/exports are published on both marketing-year (MY) and
            # trade-year (TY) bases.  The dashboard uses MY so that trade is
            # comparable with PSD's marketing-year balance sheet; TY is an
            # alternative view, not an additive component.
            "exports": "exports",
            "my exports": "exports",
            "feed and residual": "usage",
            "feed waste dom. cons.": "usage",
            "food use dom. cons.": "usage",
            "crush": "usage",
            "fsi consumption": "usage",
        }
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        for market_year in range(start.year, end.year + 1):
            url = f"{base}/api/psd/commodity/{code}/country/all/year/{market_year}"
            payload, warning = self._request_json(url, {"api_key": api_key})
            if warning:
                warnings.append(f"{market_year}: {warning}")
                continue
            rows: Any = payload
            if isinstance(payload, dict):
                rows = payload.get("data", payload.get("results", payload.get("items", payload)))
            if isinstance(rows, dict):
                rows = [rows]
            if not isinstance(rows, list):
                warnings.append(f"{market_year}: USDA PSD REST 返回格式无法识别")
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                country_code = str(_first_value(row, "countryCode", "Country_Code", "country_code") or "").strip()
                country_name = str(_first_value(row, "countryName", "Country_Name", "country_name") or "").strip().upper()
                if country_code and country_code not in {"0", "00", "WORLD", "GLOBAL"} and country_name not in {"WORLD", "GLOBAL"}:
                    continue
                attribute = re.sub(
                    r"\s+",
                    " ",
                    str(_first_value(row, "attributeDescription", "Attribute_Description", "attribute", "measure") or "").strip().lower(),
                )
                metric = attribute_map.get(attribute)
                if metric not in requested:
                    continue
                period_value = self._parse_provider_period(_first_value(row, "marketYear", "Market_Year", "year", "Year"))
                period_value = period_value or datetime(market_year, 1, 1)
                if not (start <= period_value <= end):
                    continue
                value = _number(_first_value(row, "value", "Value"))
                if value is None:
                    continue
                unit = str(_first_value(row, "unitDescription", "Unit_Description", "unit", "units") or "1000 MT").strip(" ()")
                records.append(_normalized_record(
                    source="usda_psd",
                    commodity=commodity,
                    metric=metric,
                    period=datetime(period_value.year, 1, 1),
                    value=value,
                    unit=unit,
                    region="WORLD",
                    source_url=url,
                    raw_metadata={
                        "dataset": "USDA PSD Open Data REST",
                        "frequency": "annual",
                        "commodity_code": code,
                        "attribute": str(_first_value(row, "attributeDescription", "Attribute_Description", "attribute") or "").strip(),
                        "market_year": str(_first_value(row, "marketYear", "Market_Year", "year", "Year") or market_year),
                        "country_code": country_code or "00",
                        "geoScope": "global",
                        "balanceType": "stock_flow_balance_sheet",
                        "supplyIncludesOpeningStocks": True,
                        "demandDefinition": "total_consumption; not used as a direct supply-minus-demand shortage signal",
                        "apiEndpoint": url,
                    },
                    geo_ref={"country_code": "00"},
                ))
        if records:
            return records, "; ".join(dict.fromkeys(warnings)) or None
        return [], "; ".join(dict.fromkeys(warnings)) or "USDA PSD REST 在查询窗口内没有可用数据"

    def _fetch_usda_psd(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        code = USDA_PSD_CODES.get(commodity)
        requested = set(metrics) & {"imports", "exports", "supply", "demand", "inventory", "production", "usage"}
        if not code or not requested:
            return [], None
        rest_records, rest_warning = self._fetch_usda_psd_rest(commodity, requested, start, end)
        if rest_records:
            return rest_records, rest_warning
        namespace = "http://www.fas.usda.gov/wsfaspsd/"
        body = (
            '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
            f'xmlns:psd="{namespace}">'
            "<soap:Body>"
            "<psd:getWorldDatabyCommodity>"
            f"<psd:strCommodityCode>{code}</psd:strCommodityCode>"
            "</psd:getWorldDatabyCommodity>"
            "</soap:Body>"
            "</soap:Envelope>"
        )
        payload, warning = self._request_xml(
            os.getenv("USDA_PSD_URL", USDA_PSD_URL).strip() or USDA_PSD_URL,
            body,
            f"{namespace}getWorldDatabyCommodity",
        )
        if warning or not payload:
            return [], "; ".join(item for item in (rest_warning, warning) if item) or rest_warning

        def local_name(tag: str) -> str:
            return str(tag).rsplit("}", 1)[-1]

        def child_values(element: ET.Element) -> dict[str, str]:
            return {
                local_name(child.tag): (child.text or "").strip()
                for child in list(element)
            }

        try:
            root = ET.fromstring(payload)
        except ET.ParseError as exc:
            return [], "; ".join(item for item in (rest_warning, f"USDA PSD XML 解析失败（{type(exc).__name__}）") if item)

        errors = [
            (element.text or "").strip()
            for element in root.iter()
            if local_name(element.tag).upper() == "ERROR" and (element.text or "").strip()
        ]
        if errors:
            return [], "; ".join(item for item in (rest_warning, f"USDA PSD 返回错误：{errors[0]}") if item)

        attribute_map = {
            "production": "production",
            "total production": "production",
            "total supply": "supply",
            "total consumption": "demand",
            "domestic consumption": "demand",
            "total dom. cons.": "demand",
            "total dom cons": "demand",
            "ending stocks": "inventory",
            # Beginning stocks equal the prior marketing year's ending
            # stocks; they must not be ingested as another inventory point.
            "imports": "imports",
            "my imports": "imports",
            # Keep the marketing-year trade series only.  Trade-year rows are
            # an alternative accounting basis and would otherwise be summed
            # with MY rows by the series aggregator.
            "exports": "exports",
            "my exports": "exports",
            "feed and residual": "usage",
            "feed waste dom. cons.": "usage",
            "food use dom. cons.": "usage",
            "crush": "usage",
            "fsi consumption": "usage",
        }
        records: list[dict[str, Any]] = []
        for element in root.iter():
            if local_name(element.tag).lower() != "commodity":
                continue
            row = child_values(element)
            country_code = row.get("Country_Code", "").strip()
            country_name = row.get("Country_Name", "").strip().upper()
            if country_code and country_code != "00" and country_name not in {"WORLD", "GLOBAL"}:
                continue
            attribute = re.sub(r"\s+", " ", row.get("Attribute_Description", "").strip().lower())
            metric = attribute_map.get(attribute)
            if metric not in requested:
                continue
            market_year_match = re.search(r"\d{4}", row.get("Market_Year", ""))
            if not market_year_match:
                continue
            period = datetime(int(market_year_match.group()), 1, 1)
            if not (start <= period <= end):
                continue
            value = _number(row.get("Value"))
            if value is None:
                continue
            unit = row.get("Unit_Description", "").strip(" ()") or "1000 MT"
            records.append(_normalized_record(
                source="usda_psd",
                commodity=commodity,
                metric=metric,
                period=period,
                value=value,
                unit=unit,
                region="WORLD",
                source_url=os.getenv("USDA_PSD_URL", USDA_PSD_URL).strip() or USDA_PSD_URL,
                raw_metadata={
                    "dataset": "USDA PSD",
                    "frequency": "annual",
                    "commodity_code": code,
                    "attribute": row.get("Attribute_Description", "").strip(),
                    "market_year": row.get("Market_Year", "").strip(),
                    "calendar_year": row.get("Calendar_Year", "").strip(),
                    "country_code": country_code or "00",
                    "geoScope": "global",
                    "balanceType": "stock_flow_balance_sheet",
                    "supplyIncludesOpeningStocks": True,
                    "demandDefinition": "total_consumption; not used as a direct supply-minus-demand shortage signal",
                    "unit_id": row.get("Unit_Id", "").strip(),
                },
                geo_ref={"country_code": country_code or "00"},
            ))
        if not records:
            return [], "; ".join(item for item in (rest_warning, f"USDA PSD 在查询窗口内没有 {commodity} 的供需数据") if item)
        # A REST outage followed by a successful SOAP response is not a data
        # failure; keep the records and expose the diagnostic in the backfill
        # report without making the chart unavailable.
        return records, rest_warning

    def _fetch_fao(self, commodity: str, metrics: set[str], start: datetime, end: datetime) -> tuple[list[dict[str, Any]], str | None]:
        url = os.getenv("FAOSTAT_API_BASE", "").strip()
        payload, warning = self._request_json(url, {
            "commodity": commodity,
            "start_year": start.year,
            "end_year": end.year,
            "metrics": ",".join(sorted(metrics)),
            "page_size": 5000,
        })
        if warning or not payload:
            return [], warning
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            return [], "FAOSTAT 返回格式无法识别"
        records: list[dict[str, Any]] = []
        skipped = 0

        def classify_metric(row: dict[str, Any]) -> tuple[str | None, str]:
            element = str(
                _first_value(row, "metric_type", "metric", "element", "Element", "measure", "Item")
                or ""
            ).strip().lower()
            if not element:
                return None, "missing_element"
            quantity = any(token in element for token in ("quantity", "volume", "weight", "ton", "tonne", "kg", "数量", "重量"))
            monetary = any(token in element for token in ("value", "usd", "dollar", "currency", "金额", "价值"))
            if "import" in element or "进口" in element:
                return ("imports", "") if not monetary else (None, "import_value")
            if "export" in element or "出口" in element:
                return ("exports", "") if not monetary else (None, "export_value")
            if "production" in element or "产量" in element:
                return ("production", "") if not monetary else (None, "production_value")
            if "ending stock" in element or "closing stock" in element or "stock level" in element or "期末库存" in element:
                return ("inventory", "") if not monetary else (None, "inventory_value")
            # FAOSTAT's stock variation is a flow, not an inventory level.
            if "stock variation" in element or "change in stocks" in element or "库存变动" in element:
                return None, "stock_variation_not_inventory"
            if "domestic supply" in element or "supply" in element or "供应" in element:
                return ("supply", "") if not monetary else (None, "supply_value")
            if "demand" in element or "disappearance" in element or "需求" in element:
                return ("demand", "") if not monetary else (None, "demand_value")
            if any(token in element for token in ("use", "feed", "seed", "food", "processed", "loss", "residual", "用途", "饲料", "种子")):
                return ("usage", "") if not monetary else (None, "usage_value")
            if "price" in element or "价格" in element:
                return ("price", "") if not monetary or "price" in element or "价格" in element else (None, "price_value_only")
            return None, "unknown_element"

        def normalize_unit(metric: str, raw_unit: Any) -> tuple[str | None, float | None]:
            unit = str(raw_unit or "").strip()
            normalized = re.sub(r"[^a-z0-9]+", " ", unit.lower()).strip()
            if metric == "price":
                return (unit or None), (1.0 if unit else None)
            if not unit:
                return None, None
            tonne_unit = normalized in {"t", "mt", "metric t"} or normalized.endswith(" t") or any(token in normalized for token in ("ton", "tonne", "metric"))
            if "million" in normalized and tonne_unit:
                return "1000 MT", 1000.0
            if ("1000" in normalized or "thousand" in normalized) and tonne_unit:
                return "1000 MT", 1.0
            if "kg" in normalized or "kilogram" in normalized:
                return "1000 MT", 0.000001 if "1000" not in normalized and "thousand" not in normalized else 0.001
            if tonne_unit:
                return "1000 MT", 0.001
            return None, None

        for row in rows:
            if not isinstance(row, dict):
                continue
            period = _parse_datetime(_first_value(row, "period", "year", "date", "Year"))
            if period is None:
                continue
            metric, _skip_reason = classify_metric(row)
            if metric is None:
                skipped += 1
                continue
            if metric not in metrics and not ("price" in metrics and metric == "price"):
                continue
            value = _number(_first_value(
                row,
                *("value", "Value", "value_num", "price") if metric == "price" else ("value", "Value", "value_num", "quantity", "Quantity", "amount"),
            ))
            if value is None:
                skipped += 1
                continue
            raw_unit = _first_value(row, "unit", "Unit", "unit_desc", "Unit_Desc", "unit_description", "measure_unit", "Unit of measure")
            unit, factor = normalize_unit(metric, raw_unit)
            if unit is None or factor is None:
                skipped += 1
                continue
            records.append(_normalized_record(
                source="fao",
                commodity=commodity,
                metric=metric,
                period=period,
                value=value * factor,
                unit=unit,
                region=str(_first_value(row, "area", "Area", "country", "region") or "global"),
                source_url=url,
                raw_metadata={
                    "dataset": _first_value(row, "dataset", "domain", "Domain"),
                    "element": _first_value(row, "metric_type", "metric", "element", "Element", "measure", "Item"),
                    "frequency": "annual",
                    "sourceUnit": raw_unit,
                    "conversionFactorTo1000MT": factor if metric != "price" else None,
                    "geoScope": str(_first_value(row, "area", "Area", "country", "region") or "global"),
                },
            ))
        return records, (f"FAOSTAT 跳过 {skipped} 条缺少明确元素/单位或非数量口径的记录" if skipped else None)

    def _fetch_comtrade(
        self,
        commodity: str,
        start: datetime,
        end: datetime,
        metrics: set[str] | None = None,
        batch_writer: Callable[[list[dict[str, Any]]], None] | None = None,
        frequency_override: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        requested = set(metrics or {"trade_flow"}) & {"imports", "exports", "trade_flow"}
        cmd_code = os.getenv(f"COMTRADE_CMD_{commodity.upper()}", "").strip() or COMTRADE_CODES.get(commodity, "")
        if not cmd_code or not requested:
            return [], None
        api_key = os.getenv("COMTRADE_API_KEY", "").strip()
        # Preview is retained as a low-volume compatibility path when a key
        # has not yet been installed.  A configured key always uses the
        # monthly final-data endpoint required for backfill.
        configured_frequency = str(frequency_override or os.getenv("COMTRADE_FREQUENCY", "")).strip().upper()
        # The public preview endpoint is intentionally kept on the annual
        # contract.  A copied .env often contains COMTRADE_FREQUENCY=M for a
        # future keyed deployment; allowing that setting to leak into the
        # no-key preview path would send YYYYMM periods to an annual endpoint
        # and falsely present the response as monthly data.
        frequency = configured_frequency if api_key else "A"
        if not frequency:
            frequency = "M" if api_key else "A"
        if frequency not in {"A", "M"}:
            frequency = "M"
        if api_key:
            base = os.getenv("COMTRADE_API_BASE", "").strip() or f"https://comtradeapi.un.org/data/v1/get/C/{frequency}/HS"
        else:
            base = os.getenv("COMTRADE_PUBLIC_BASE_URL", "").strip() or f"https://comtradeapi.un.org/public/v1/preview/C/{frequency}/HS"
        reporter_code = os.getenv("COMTRADE_REPORTER_CODE", "156").strip()
        partner_code = os.getenv("COMTRADE_PARTNER_CODE", "0").strip()
        reporter_name = os.getenv("COMTRADE_REPORTER_NAME", "中国").strip() or "中国"
        partner_name = os.getenv("COMTRADE_PARTNER_NAME", "全球").strip() or "全球"
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        periods: list[datetime] = []
        cursor = datetime(start.year, start.month, 1)
        while cursor <= end:
            periods.append(cursor)
            if frequency == "A":
                cursor = datetime(cursor.year + 1, 1, 1)
            else:
                cursor = datetime(cursor.year + (cursor.month // 12), (cursor.month % 12) + 1, 1)
        flows = (("M", "imports"), ("X", "exports"))
        min_interval = max(0.0, float(os.getenv("COMTRADE_MIN_INTERVAL_SECONDS", "0.2")))
        # The keyed Comtrade API accepts a comma-separated period list. Keep
        # the code default at one period so small service fakes and preview
        # deployments retain their old semantics; the production .env sets a
        # larger batch after the endpoint capability has been verified.
        try:
            period_batch_size = int(os.getenv("COMTRADE_PERIOD_BATCH_SIZE", "1"))
        except (TypeError, ValueError):
            period_batch_size = 1
        period_batch_size = max(1, min(12, period_batch_size)) if api_key and frequency == "M" else 1
        last_request_at = 0.0
        for batch_offset in range(0, len(periods), period_batch_size):
            period_batch = periods[batch_offset:batch_offset + period_batch_size]
            period_records: defaultdict[datetime, list[dict[str, Any]]] = defaultdict(list)
            period_param = ",".join(
                str(item.year) if frequency == "A" else f"{item.year}{item.month:02d}"
                for item in period_batch
            )
            for flow_code, metric in flows:
                # Totals and partner flow records are different dimensions.
                # Query the world partner for imports/exports and omit the
                # partner filter for trade_flow when a keyed endpoint is used.
                query_partner = partner_code
                if metric not in requested and "trade_flow" not in requested:
                    continue
                query_types: list[tuple[str | None, set[str]]] = []
                if not api_key:
                    # Preview data is already limited to the configured
                    # partner.  Emit the requested aggregate and flow rows
                    # from one request instead of doubling every year/flow
                    # call while a subscription key is being provisioned.
                    preview_metrics = {item for item in (metric, "trade_flow") if item in requested}
                    query_types.append((query_partner, preview_metrics))
                else:
                    if "trade_flow" in requested:
                        # One unfiltered request contains the world-total row
                        # and the bilateral partner rows.  Use that same
                        # response to build imports/exports and trade-flow
                        # records; the previous two-request path doubled the
                        # API traffic and made historical backfills needlessly
                        # slow.
                        query_types.append((None, {item for item in (metric, "trade_flow") if item in requested}))
                    elif metric in requested:
                        query_types.append((query_partner, {metric}))
                for selected_partner, selected_metrics in query_types:
                    params: dict[str, Any] = {
                        "cmdCode": cmd_code,
                        "period": period_param,
                        "reporterCode": reporter_code,
                        "flowCode": flow_code,
                        "motCode": os.getenv("COMTRADE_MOT_CODE", "0").strip() or "0",
                        "maxRecords": int(os.getenv("COMTRADE_MAX_RECORDS", "2500" if api_key else "500")),
                    }
                    if selected_partner not in (None, "", "all"):
                        params["partnerCode"] = selected_partner
                    if api_key:
                        params["subscription-key"] = api_key
                    rows: list[dict[str, Any]] = []
                    offset = 0
                    page_count = 0
                    page_limit = int(params.get("maxRecords") or 500)
                    while True:
                        page_params = dict(params)
                        if offset:
                            page_params["offset"] = offset
                        elapsed = time.monotonic() - last_request_at
                        if elapsed < min_interval:
                            time.sleep(min_interval - elapsed)
                        payload, warning = self._request_json(base, page_params)
                        last_request_at = time.monotonic()
                        if warning:
                            warnings.append(f"{period_param}/{flow_code}/offset={offset}: {warning}")
                            break
                        page_rows = payload.get("data", []) if isinstance(payload, dict) else []
                        if not isinstance(page_rows, list):
                            warnings.append(f"UN Comtrade 返回格式无法识别：{period_param}/{flow_code}")
                            break
                        rows.extend(item for item in page_rows if isinstance(item, dict))
                        page_count += 1
                        total = _number(_first_value(payload or {}, "count", "total", "totalRecords")) if isinstance(payload, dict) else None
                        if not api_key or len(page_rows) < page_limit or (total is not None and offset + len(page_rows) >= total) or page_count >= 20:
                            break
                        offset += len(page_rows)
                    parsed_rows: list[dict[str, Any]] = []
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        period = self._parse_provider_period(_first_value(row, "period", "refYear", "refPeriodId"))
                        if period is None and len(period_batch) == 1:
                            period = period_batch[0]
                        if period is None or not (start <= period <= end):
                            continue
                        # Trade chart quantities must not silently switch to
                        # dollar values when a reporter omits net weight. A
                        # ``qty`` fallback is accepted only when Comtrade
                        # explicitly identifies it as kilograms.
                        quantity_field = "netWgt"
                        net_weight = _number(_first_value(row, "netWgt", "netWeight"))
                        quantity_unit_code = str(
                            _first_value(row, "qtyUnitCode", "qtyUnitAbbr", "qtyUnitDesc") or ""
                        ).strip()
                        if net_weight is None and quantity_unit_code.upper() in {
                            "8", "KG", "KGM", "KILOGRAM", "KILOGRAMS",
                        }:
                            net_weight = _number(_first_value(row, "qty"))
                            quantity_field = "qty"
                        if net_weight is None:
                            continue
                        partner_code_value = str(
                            _first_value(row, "partnerCode", "partner_code") or partner_code
                        ).strip()
                        is_global_partner = partner_code_value.upper() in {"", "0", "00", "WORLD", "GLOBAL"}
                        partner_value = _first_value(row, "partnerDesc", "partner", "partnerName")
                        partner = (
                            _comtrade_partner_label(partner_value, partner_name)
                            if partner_value
                            else _comtrade_partner_label(partner_code_value, partner_name)
                        )
                        parsed_rows.append({
                            "row": row,
                            "period": period,
                            "net_weight": net_weight,
                            "quantity_field": quantity_field,
                            "quantity_unit_code": quantity_unit_code,
                            "partner": partner,
                            "partner_code": partner_code_value,
                            "is_global_partner": is_global_partner,
                        })

                    if not parsed_rows:
                        continue
                    parsed_by_period: defaultdict[datetime, list[dict[str, Any]]] = defaultdict(list)
                    for item in parsed_rows:
                        parsed_by_period[item["period"]].append(item)
                    for row_period, period_rows in sorted(parsed_by_period.items()):
                        global_row = next((item for item in period_rows if item["is_global_partner"]), None)
                        partner_rows = [item for item in period_rows if not item["is_global_partner"]]

                        # A world-total row is the canonical imports/exports
                        # observation. If a provider omits it, sum the
                        # returned bilateral rows and mark that the aggregate
                        # was derived. This grouping is per period so a
                        # 12-month request cannot collapse all totals into
                        # the first month.
                        metric_rows: list[dict[str, Any]] = []
                        if metric in selected_metrics:
                            if global_row is not None:
                                metric_rows = [global_row]
                            elif partner_rows:
                                metric_rows = [{
                                    **partner_rows[0],
                                    "net_weight": sum(item["net_weight"] for item in partner_rows),
                                    "partner": partner_name,
                                    "partner_code": "0",
                                    "is_global_partner": True,
                                    "aggregated_from_partners": True,
                                }]
                        flow_rows = partner_rows or ([global_row] if global_row is not None else [])

                        def emit_trade_record(item: dict[str, Any], emitted_metric: str) -> None:
                            row = item["row"]
                            reporter_code_value = str(
                                _first_value(row, "reporterCode", "reporter_code") or reporter_code
                            ).strip()
                            reporter_value = _first_value(row, "reporterDesc", "reporter", "reporterName")
                            reporter = str(reporter_value).strip() if reporter_value else reporter_name
                            partner = str(item["partner"])
                            partner_code_value = str(item["partner_code"])
                            if metric == "imports":
                                origin, destination = partner, reporter
                                origin_code, destination_code = partner_code_value, reporter_code_value
                            else:
                                origin, destination = reporter, partner
                                origin_code, destination_code = reporter_code_value, partner_code_value
                            raw_metadata = {
                                "dataset": "UN Comtrade",
                                "frequency": "monthly" if frequency == "M" else "annual",
                                "origin": origin,
                                "destination": destination,
                                "originCode": origin_code,
                                "destinationCode": destination_code,
                                "reporterCode": reporter_code_value,
                                "partnerCode": partner_code_value,
                                "partner": partner,
                                "isWorldTotal": bool(item["is_global_partner"]),
                                "flow": metric,
                                "tradeMetric": emitted_metric,
                                "tradeMeasure": "quantity",
                                "cmdCode": cmd_code,
                                "motCode": params["motCode"],
                                "sourceValue": _number(_first_value(row, "primaryValue", "primary_value")),
                                "sourceUnit": "kg",
                                "quantityField": item["quantity_field"],
                                "quantityUnitCode": item["quantity_unit_code"],
                                "conversionFactor": 0.001,
                            }
                            if item.get("aggregated_from_partners"):
                                raw_metadata["aggregation"] = "sum_partner_rows"
                            record = _normalized_record(
                                source="comtrade",
                                commodity=commodity,
                                metric=emitted_metric,
                                period=row_period,
                                value=item["net_weight"] / 1000.0,
                                unit="metric_ton",
                                region=origin,
                                source_url=base,
                                raw_metadata=raw_metadata,
                            )
                            records.append(record)
                            period_records[row_period].append(record)

                        for item in metric_rows:
                            emit_trade_record(item, metric)
                        if "trade_flow" in selected_metrics:
                            for item in flow_rows:
                                emit_trade_record(item, "trade_flow")
            # A successful month/year is checkpointed immediately even when a
            # request returned a multi-period batch. The caller's importer is
            # idempotent by record_id, so retries cannot create duplicates or
            # erase an older snapshot.
            if batch_writer:
                for checkpoint_period in period_batch:
                    checkpoint_records = period_records.get(checkpoint_period, [])
                    if checkpoint_records:
                        batch_writer(self._dedupe_records(checkpoint_records))
        if not records:
            return [], "; ".join(dict.fromkeys(warnings)) or f"UN Comtrade 在查询窗口内没有 {commodity} 的贸易重量数据"
        return records, "; ".join(dict.fromkeys(warnings)) or None

    def _fetch_world_bank(self, commodity: str, start: datetime, end: datetime) -> tuple[list[dict[str, Any]], str | None]:
        url = os.getenv("WORLD_BANK_DATA_URL", WORLD_BANK_DATA_URL).strip() or WORLD_BANK_DATA_URL
        try:
            with self.http_client_factory(timeout=chart_http_timeout(), follow_redirects=True) as client:
                response = client.get(url, headers={"Accept": "text/csv, application/octet-stream"})
                response.raise_for_status()
                content = response.content
        except Exception as exc:  # pragma: no cover
            return [], f"World Bank 数据下载失败（{type(exc).__name__}）"
        if url.lower().endswith((".xlsx", ".xls")) or content[:2] == b"PK":
            try:
                from openpyxl import load_workbook
                workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
                sheet = next(
                    (item for item in workbook.worksheets if "monthly" in item.title.lower()),
                    workbook.worksheets[0] if workbook.worksheets else None,
                )
                if sheet is None:
                    return [], "World Bank 月度 Excel 没有可用工作表"
                values = list(sheet.iter_rows(values_only=True))
                candidates = WORLD_BANK_PRICE_COLUMNS.get(commodity, ())
                header_index = next(
                    (
                        index
                        for index, row in enumerate(values)
                        if any(
                            alias.lower() in str(cell or "").strip().lower()
                            for cell in row
                            for alias in candidates
                        )
                    ),
                    None,
                )
                if header_index is None:
                    return [], f"World Bank 月度 Excel 未找到 {COMMODITY_LABELS.get(commodity, commodity)} 价格列"
                header = [str(cell or "").strip() for cell in values[header_index]]
                date_index = next((index for index, name in enumerate(header) if name.lower() in {"date", "period", "month"}), 0)
                value_index = next(
                    (
                        index
                        for index, name in enumerate(header)
                        if any(alias.lower() in name.lower() for alias in candidates)
                    ),
                    None,
                )
                if value_index is None:
                    return [], f"World Bank 月度 Excel 未找到 {COMMODITY_LABELS.get(commodity, commodity)} 数值列"
                records: list[dict[str, Any]] = []
                display_unit = WORLD_BANK_PRICE_UNITS.get(commodity, COMMODITY_UNITS[commodity])
                source_unit = WORLD_BANK_SOURCE_UNITS.get(commodity, "provider")
                for row in values[header_index + 1:]:
                    if not row or date_index >= len(row) or value_index >= len(row):
                        continue
                    period = self._parse_provider_period(row[date_index])
                    value = _number(row[value_index])
                    if period is None or value is None or not (start <= period <= end):
                        continue
                    records.append(_normalized_record(
                        source="world_bank",
                        commodity=commodity,
                        metric="price",
                        period=period,
                        value=value,
                        unit=display_unit,
                        region="global",
                        source_url=url,
                        raw_metadata={
                            "dataset": "pink_sheet",
                            "frequency": "monthly",
                            "fileFormat": "xlsx",
                            "sourceColumn": header[value_index],
                            "sourceUnit": source_unit,
                            "unitDefinition": source_unit,
                        },
                    ))
                return records, None if records else f"World Bank 月度 Excel 在查询窗口内没有 {COMMODITY_LABELS.get(commodity, commodity)} 价格"
            except ImportError:
                return [], "World Bank 数据为 Excel 格式，请安装 openpyxl 或配置 CSV 地址"
            except Exception as exc:
                return [], f"World Bank Excel 解析失败（{type(exc).__name__}）"
        try:
            rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        except Exception as exc:
            return [], f"World Bank 数据解析失败（{type(exc).__name__}）"
        candidates = list(WORLD_BANK_PRICE_COLUMNS.get(commodity, ())) + [
            commodity,
            commodity.replace("_", " "),
        ]
        records: list[dict[str, Any]] = []
        display_unit = WORLD_BANK_PRICE_UNITS.get(commodity, COMMODITY_UNITS[commodity])
        source_unit = WORLD_BANK_SOURCE_UNITS.get(commodity, "provider")
        for row in rows:
            period = _parse_datetime(_first_value(row, "date", "Date", "period", "Period"))
            value = _number(_first_value(row, *candidates))
            if period is None or value is None or not (start <= period <= end):
                continue
            records.append(_normalized_record(
                source="world_bank",
                commodity=commodity,
                metric="price",
                period=period,
                value=value,
                unit=display_unit,
                region="global",
                source_url=url,
                raw_metadata={
                    "dataset": "pink_sheet",
                    "frequency": "monthly",
                    "sourceUnit": source_unit,
                    "unitDefinition": source_unit,
                },
            ))
        return records, None

    def _fetch_customs_cn(
        self,
        commodity: str,
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Read a controlled official customs CSV/XLSX export.

        ``CUSTOMS_CN_URL`` is retained for deployments that expose an official
        download endpoint.  ``CUSTOMS_CN_FILE`` is useful for the administrator
        workflow and never causes the service to scrape the interactive table.
        The manifest command is stricter and additionally requires the full
        2020-to-current window before a customs source is eligible to replace
        Comtrade for a chart.
        """
        from .source_manifest import ManifestItem, SourceManifestError, _read_rows, parse_customs_rows

        local_path = os.getenv("CUSTOMS_CN_FILE", "").strip()
        url = os.getenv("CUSTOMS_CN_URL", "").strip()
        body: bytes | None = None
        source_url = url or os.getenv("CUSTOMS_CN_SOURCE_URL", DEFAULT_SOURCE_URLS["customs_cn"]).strip()
        suffix = ".csv"
        if local_path:
            try:
                path = Path(local_path).expanduser().resolve()
                body = path.read_bytes()
                suffix = path.suffix.lower()
            except Exception as exc:
                return [], f"中国海关本地文件读取失败（{type(exc).__name__}）"
        elif url:
            body, warning = self._request_bytes(
                url,
                accept="text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/json",
            )
            if warning:
                return [], f"中国海关补充源请求失败：{warning}"
            suffix = ".xlsx" if body and body[:2] == b"PK" else Path(urlparse(url).path).suffix.lower() or ".csv"
        else:
            return [], "configurationMissing:customs_cn:CUSTOMS_CN_URL_OR_FILE"
        if not body:
            return [], "中国海关补充源返回空文件"
        try:
            if body.lstrip().startswith((b"{", b"[")):
                payload = json.loads(body.decode("utf-8-sig"))
                rows = payload.get("data", payload) if isinstance(payload, dict) else payload
            else:
                rows = _read_rows(body, suffix)
            release_date = os.getenv("CUSTOMS_CN_RELEASE_DATE", "").strip() or self.now_fn().date().isoformat()
            item = ManifestItem(
                source="customs_cn",
                source_url=source_url,
                release_date=release_date,
                geo_scope=os.getenv("CUSTOMS_CN_GEOSCOPE", "China").strip() or "China",
            )
            records, _report = parse_customs_rows(
                rows,
                item=item,
                file_hash=hashlib.sha256(body).hexdigest(),
                require_complete_window=False,
            )
        except SourceManifestError as exc:
            return [], f"中国海关文件校验失败：{exc}"
        except Exception as exc:
            return [], f"中国海关文件解析失败（{type(exc).__name__}）"
        filtered = [
            row for row in records
            if (period := _parse_datetime(row.get("period"))) is not None and start <= period <= end and row.get("sub_category") == commodity
        ]
        return filtered, None if filtered else f"中国海关补充源在窗口内没有 {commodity} 月度贸易量"

    def _fetch_usgs_mcs(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch and parse an official USGS MCS/ScienceBase data release."""
        requested = set(metrics) & {"supply", "demand", "inventory", "usage", "imports", "exports", "price"}
        if not requested:
            return [], None
        from .source_manifest import ManifestItem, SourceManifestError, _read_rows, parse_usgs_mcs_rows

        direct_url = os.getenv("USGS_MCS_DATA_URL", "").strip()
        # ``USGS_MCS_DATA_URL`` is an explicit release override.  The legacy
        # ``USGS_IRON_ORE_DATA_URL`` variable remains an explicit override as
        # well, so existing deployments keep their configured source.  When
        # neither is set, a pre-2020-only window must use the official DS140
        # historical workbook: the default ScienceBase MCS item starts at the
        # public dashboard boundary and cannot supply the hidden C18 baseline.
        legacy_override = os.getenv("USGS_IRON_ORE_DATA_URL", "").strip()
        historical_default = False
        source_url = direct_url or legacy_override
        if not source_url and end < datetime(chart_history_start_year(), 1, 1):
            source_url = USGS_IRON_ORE_DATA_URL
            historical_default = True
        content: bytes | None = None
        if source_url:
            content, warning = self._request_bytes(
                source_url,
                accept="text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            if warning:
                return [], f"USGS MCS 数据下载失败：{warning}"
        else:
            item_id = os.getenv("USGS_MCS_ITEM_ID", USGS_MCS_ITEM_ID).strip() or USGS_MCS_ITEM_ID
            payload, warning = self._request_json(f"{USGS_SCIENCEBASE_API}/{item_id}", {})
            if warning or not isinstance(payload, dict):
                return [], warning or "USGS ScienceBase 返回格式无法识别"
            candidates = payload.get("files") or payload.get("webLinks") or []
            file_url = ""
            file_name = ""
            file_candidates: list[tuple[int, str, str]] = []
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                candidate_url = str(candidate.get("url") or candidate.get("uri") or candidate.get("webLink") or "").strip()
                candidate_name = str(candidate.get("name") or candidate_url).strip()
                if candidate_url and (
                    Path(urlparse(candidate_url).path).suffix.lower() in {".csv", ".xlsx", ".xlsm"}
                    or Path(candidate_name).suffix.lower() in {".csv", ".xlsx", ".xlsm"}
                ):
                    lowered_name = candidate_name.lower()
                    score = 0
                    if "commodities_data" in lowered_name:
                        score += 200
                    elif "salient" in lowered_name:
                        score += 100
                    if "iron" in lowered_name:
                        score += 50
                    if "table" in lowered_name:
                        score += 10
                    file_candidates.append((score, candidate_url, candidate_name))
            if file_candidates:
                _, file_url, file_name = max(file_candidates, key=lambda item: (item[0], item[2]))
            if not file_url:
                return [], f"USGS ScienceBase item {item_id} 没有 CSV/XLSX 文件"
            source_url = file_url
            content, warning = self._request_bytes(file_url, accept="text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            if warning:
                return [], f"USGS MCS 文件下载失败：{warning}"
            if not content:
                return [], "USGS MCS 返回空文件"
        if not content:
            return [], "USGS MCS 返回空文件"
        suffix = ".xlsx" if content[:2] == b"PK" else Path(urlparse(source_url).path).suffix.lower() or ".csv"
        try:
            rows = _read_rows(content, suffix)
            item = ManifestItem(
                source="usgs_mcs",
                source_url=source_url,
                release_date=(
                    os.getenv("USGS_MCS_RELEASE_DATE", "").strip()
                    or (USGS_IRON_ORE_HISTORICAL_RELEASE_DATE if historical_default else USGS_MCS_DEFAULT_RELEASE_DATE)
                ),
                geo_scope=os.getenv("USGS_MCS_GEOSCOPE", "US").strip() or "US",
            )
            records, _report = parse_usgs_mcs_rows(
                rows,
                item=item,
                file_hash=hashlib.sha256(content).hexdigest(),
                start=start,
                end=end,
                requested_metrics=requested,
            )
        except SourceManifestError as exc:
            return [], f"USGS MCS 文件校验失败：{exc}"
        except Exception as exc:
            return [], f"USGS MCS 文件解析失败（{type(exc).__name__}）"
        return records, None

    # Backwards-compatible adapter name used by older jobs and tests.  New
    # imports use ``usgs_mcs`` as the source ID so the UI can distinguish the
    # USGS annual American scope from legacy records.
    def _fetch_usgs_iron_ore(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        return self._fetch_usgs_mcs(commodity, metrics, start, end)

    def _fetch_jodi(
        self,
        commodity: str,
        metrics: set[str],
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch the current JODI Oil/Gas CSV release for one country.

        JODI's public downloads are compressed world files rather than a
        narrow API query.  The parser therefore filters while iterating the
        CSV and keeps only the configured country, relevant product, units
        and flows.  ``JODI_COUNTRY`` defaults to China (CN); this makes the
        geographic scope explicit instead of presenting a country series as a
        global total.  Oil KTONS values are converted to metric tons, while
        gas M3 values remain in million cubic metres as published.
        """
        requested = set(metrics) & {"imports", "exports", "supply", "demand", "inventory", "usage"}
        if commodity not in ENERGY_COMMODITIES or not requested:
            return [], None

        cache_key = commodity
        cached = self._jodi_rows_cache.get(cache_key)
        if cached is None:
            if commodity == "crude_oil":
                url = os.getenv("JODI_OIL_URL", JODI_OIL_CSV_URL).strip() or JODI_OIL_CSV_URL
                energy_product = {"CRUDEOIL", "TOTCRUDE"}
            else:
                url = os.getenv("JODI_GAS_URL", JODI_GAS_CSV_URL).strip() or JODI_GAS_CSV_URL
                # JODI has used both names in public gas releases.
                energy_product = {"NATGAS", "NATGASCM"}
            country = os.getenv("JODI_COUNTRY", "CN").strip().upper() or "CN"
            payload, warning = self._request_bytes(
                url,
                # JODI's CDN returns 406 for a narrowly constrained ZIP
                # Accept header; the generic wildcard is accepted for both
                # the oil and gas releases.
                accept="*/*",
            )
            if warning:
                return [], warning
            if not payload:
                return [], f"JODI {commodity} 下载为空"

            rows: list[dict[str, Any]] = []
            try:
                if payload[:2] == b"PK":
                    archive = zipfile.ZipFile(io.BytesIO(payload))
                    names = [
                        name for name in archive.namelist()
                        if name.lower().endswith((".csv", ".txt")) and not name.endswith("/")
                    ]
                    if not names:
                        raise ValueError("压缩包内没有 CSV/TXT 文件")
                    stream = archive.open(names[0])
                else:
                    stream = io.BytesIO(payload)

                # JODI CSV releases are UTF-8 today but a BOM/legacy release
                # may contain cp1252 punctuation in country labels.
                text_stream = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
                reader = csv.DictReader(text_stream)
                if not reader.fieldnames:
                    raise ValueError("CSV 缺少表头")
                fields = {str(field).strip() for field in reader.fieldnames if field is not None}
                required_fields = {"REF_AREA", "TIME_PERIOD", "ENERGY_PRODUCT", "FLOW_BREAKDOWN", "UNIT_MEASURE", "OBS_VALUE"}
                if not required_fields.issubset(fields):
                    raise ValueError(f"CSV 缺少字段：{', '.join(sorted(required_fields - fields))}")
                if commodity == "crude_oil":
                    # Oil's refinery intake (REFINOBS) is an input to
                    # refineries, not domestic demand.  TOTDEMC/TOTDEMO are
                    # two alternative demand definitions, so use the
                    # observed total only and never add both.
                    flow_names = {
                        "INDPROD": {"supply"},
                        "DIRECUSE": {"usage"},
                        "DIRECTUSE": {"usage"},
                        "TOTDEMO": {"demand"},
                        "CLOSTLV": {"inventory"},
                        "TOTIMPSB": {"imports"},
                        "TOTEXPSB": {"exports"},
                    }
                    flow_definitions = {
                        "INDPROD": "oil production",
                        "DIRECUSE": "direct oil use",
                        "DIRECTUSE": "direct oil use",
                        "TOTDEMO": "observed domestic oil demand",
                        "CLOSTLV": "closing oil stocks",
                        "TOTIMPSB": "oil imports",
                        "TOTEXPSB": "oil exports",
                    }
                else:
                    # Gas production is INSDPROD.  TOTDEMC (calculated gross
                    # inland deliveries) and TOTDEMO (observed deliveries)
                    # are alternatives; the observed series is retained as
                    # both demand and the coarse total-usage view so the two
                    # charts cannot silently sum duplicate demand measures.
                    flow_names = {
                        "INSDPROD": {"supply"},
                        "TOTDEMO": {"demand", "usage"},
                        "CLOSTLV": {"inventory"},
                        "TOTIMPSB": {"imports"},
                        "TOTEXPSB": {"exports"},
                    }
                    flow_definitions = {
                        "INSDPROD": "natural-gas production",
                        "TOTDEMO": "observed gross inland gas deliveries",
                        "CLOSTLV": "closing natural-gas stocks",
                        "TOTIMPSB": "natural-gas imports",
                        "TOTEXPSB": "natural-gas exports",
                    }
                accepted_units = {"KTONS", "M3"}
                for row in reader:
                    if str(row.get("REF_AREA") or "").strip().upper() != country:
                        continue
                    if str(row.get("ENERGY_PRODUCT") or "").strip().upper() not in energy_product:
                        continue
                    flow = str(row.get("FLOW_BREAKDOWN") or "").strip().upper()
                    # Cache every supported metric for the flow.  Trade and
                    # balance metrics are fetched as separate planner groups;
                    # filtering here would make the first group permanently
                    # hide the other metrics from the in-process cache.
                    emitted_metrics = flow_names.get(flow, set())
                    if not emitted_metrics:
                        continue
                    unit = str(row.get("UNIT_MEASURE") or "").strip().upper()
                    if unit not in accepted_units:
                        continue
                    raw_value = str(row.get("OBS_VALUE") or "").strip()
                    if not raw_value or raw_value.lower() in {"-", "..", "x", "n/a", "na"}:
                        continue
                    value = _number(raw_value)
                    period = _parse_datetime(row.get("TIME_PERIOD"))
                    if value is None or period is None:
                        continue
                    if commodity == "crude_oil" and unit != "KTONS":
                        continue
                    if commodity == "natural_gas" and unit != "M3":
                        continue
                    rows.append({
                        "period": period,
                        "flow": flow,
                        "metrics": tuple(sorted(emitted_metrics)),
                        "value": value * (1000.0 if unit == "KTONS" else 1.0),
                        "unit": "metric_ton" if unit == "KTONS" else "million_m3",
                        "sourceUnit": unit,
                        "definition": flow_definitions.get(flow),
                        "assessmentCode": str(row.get("ASSESSMENT_CODE") or "").strip() or None,
                        "country": country,
                    })
                text_stream.close()
                if not rows:
                    raise ValueError(f"未找到 {country}/{commodity} 的有效 JODI 月度观测")
            except Exception as exc:
                try:
                    stream.close()
                except Exception:
                    pass
                return [], f"JODI {commodity} CSV 解析失败（{type(exc).__name__}: {exc}）"
            self._jodi_rows_cache[cache_key] = (rows, url, country)
            cached = self._jodi_rows_cache[cache_key]

        rows, source_url, country = cached
        records: list[dict[str, Any]] = []
        for row in rows:
            period = row["period"]
            if not (start <= period <= end):
                continue
            for metric in row["metrics"]:
                if metric not in requested:
                    continue
                records.append(_normalized_record(
                    source="jodi",
                    commodity=commodity,
                    metric=metric,
                    period=period,
                    value=float(row["value"]),
                    unit=str(row["unit"]),
                    region=country,
                    source_url=source_url,
                    raw_metadata={
                        "dataset": "JODI Oil/Gas World Database",
                        "frequency": "monthly",
                        "geoScope": os.getenv("JODI_GEOSCOPE", "China").strip() or "China",
                        "countryCode": country,
                        "energyProduct": "CRUDEOIL" if commodity == "crude_oil" else "NATGAS",
                        "flow": row["flow"],
                        "definition": row.get("definition"),
                        "sourceUnit": row["sourceUnit"],
                        "assessmentCode": row.get("assessmentCode"),
                        "conversionFactor": 1000.0 if row["sourceUnit"] == "KTONS" else 1.0,
                    },
                    geo_ref={"country_code": country, "scope": os.getenv("JODI_GEOSCOPE", "China").strip() or "China"},
                ))
        if not records:
            return [], f"JODI {commodity} 在查询窗口内没有有效月度数据"
        return records, None

    def _fetch_nasa_power(
        self,
        commodity: str,
        start: datetime,
        end: datetime,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Fetch NASA POWER daily weather values from the provider's grid reanalysis.

        POWER uses ``-999`` (and a few related sentinel values) for provider
        fill values.  The old adapter included those values in the mean and
        standard deviation, producing impossible crop-weather Z-scores.  C16
        now receives raw temperature/precipitation rows and computes a fixed
        1991--2020 baseline in the chart builder.
        """
        centers = {"corn": (41.9, -93.5), "soybean": (-14.2, -51.9)}
        latitude, longitude = centers.get(commodity, (35.0, 105.0))
        base = os.getenv("NASA_POWER_BASE_URL", NASA_POWER_BASE_URL).strip() or NASA_POWER_BASE_URL
        timezone_name = "UTC"
        model = "POWER"
        payload, warning = self._request_json(base, {
            "parameters": "T2M,PRECTOTCORR",
            "community": "AG",
            "longitude": longitude,
            "latitude": latitude,
            "start": start.strftime("%Y%m%d"),
            "end": end.strftime("%Y%m%d"),
            # POWER Daily API defaults to Local Solar Time.  Request UTC
            # explicitly so the stored period and the provenance label use
            # the same day boundary across providers and reruns.
            "time-standard": "UTC",
            "format": "JSON",
        })
        if warning or not isinstance(payload, dict):
            return [], warning or "NASA POWER 返回格式无法识别"
        response_hash = self._last_json_response_hash or hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        collected_at = self.now_fn().isoformat()
        properties = payload.get("properties") or {}
        data_version = str(
            payload.get("version")
            or properties.get("version")
            or (payload.get("header") or {}).get("version")
            or "NASA-POWER-Daily-UTC-v1"
        ).strip()
        baseline_version = "POWER-1991-2020-v1"
        parameters = properties.get("parameter") or {}
        temperatures = parameters.get("T2M") or {}
        precipitation = parameters.get("PRECTOTCORR") or {}
        if not isinstance(temperatures, dict) or not temperatures:
            return [], "NASA POWER 未返回日度 T2M 数据"

        def valid_temperature(value: Any) -> float | None:
            numeric = _number(value)
            return numeric if numeric is not None and -90 <= numeric <= 60 and numeric != -999 else None

        def valid_precipitation(value: Any) -> float | None:
            numeric = _number(value)
            return numeric if numeric is not None and numeric >= 0 and numeric != -999 else None

        records: list[dict[str, Any]] = []
        dropped = 0
        for raw_date, raw_temperature in temperatures.items():
            period = _parse_datetime(str(raw_date))
            if period is None:
                dropped += 1
                continue
            temperature = valid_temperature(raw_temperature)
            rain = valid_precipitation(precipitation.get(raw_date)) if isinstance(precipitation, dict) else None
            if temperature is None and rain is None:
                dropped += 1
                continue
            common_metadata = {
                "dataset": "NASA POWER Daily API",
                "frequency": "daily",
                "provider": "NASA POWER",
                "sourceRole": "primary",
                "rawTemperature": raw_temperature,
                "rawPrecipitation": precipitation.get(raw_date) if isinstance(precipitation, dict) else None,
                "latitude": latitude,
                "longitude": longitude,
                "timezone": timezone_name,
                "model": model,
                "geoScope": "crop-region",
                "responseHash": response_hash,
                "collectedAt": collected_at,
                "dataVersion": data_version,
                "baselineVersion": baseline_version,
                "qualityStatus": "valid",
            }
            if temperature is not None:
                records.append(_normalized_record(
                    source="nasa_power",
                    commodity=commodity,
                    metric="weather_temperature",
                    period=period,
                    value=temperature,
                    unit="°C",
                    region="crop-region",
                    source_url=base,
                    raw_metadata={**common_metadata, "metric": "T2M", "rawValue": raw_temperature},
                    geo_ref={"lat": latitude, "lon": longitude, "timezone": timezone_name, "model": model},
                ))
            if rain is not None:
                records.append(_normalized_record(
                    source="nasa_power",
                    commodity=commodity,
                    metric="weather_precipitation",
                    period=period,
                    value=rain,
                    unit="mm",
                    region="crop-region",
                    source_url=base,
                    raw_metadata={**common_metadata, "metric": "PRECTOTCORR", "rawValue": precipitation.get(raw_date)},
                    geo_ref={"lat": latitude, "lon": longitude, "timezone": timezone_name, "model": model},
                ))
        if not records:
            return [], "NASA POWER 没有有效日度气象值（provider fill value/缺测已全部过滤）"
        return records, (f"NASA POWER 丢弃 {dropped} 条缺测或越界气象值" if dropped else None)

    def _fetch_open_meteo(self, commodity: str, start: datetime, end: datetime) -> tuple[list[dict[str, Any]], str | None]:
        centers = {"corn": (41.9, -93.5), "soybean": (-14.2, -51.9)}
        latitude, longitude = centers.get(commodity, (35.0, 105.0))
        base = os.getenv(
            "OPEN_METEO_BASE_URL",
            "https://archive-api.open-meteo.com/v1/archive",
        ).strip()
        payload, warning = self._request_json(base, {
            "latitude": latitude,
            "longitude": longitude,
            "start_date": start.date().isoformat(),
            "end_date": end.date().isoformat(),
            "daily": "temperature_2m_mean,precipitation_sum",
            "timezone": "GMT",
        })
        if warning or not isinstance(payload, dict):
            return [], warning
        daily = payload.get("daily", {})
        dates = daily.get("time", [])
        temperatures = daily.get("temperature_2m_mean", [])
        precipitation = daily.get("precipitation_sum", [])
        if not dates:
            return [], "Open-Meteo 未返回日度气象数据"
        records = []
        dropped = 0
        for index, raw_date in enumerate(dates):
            period = _parse_datetime(raw_date)
            temperature = _number(temperatures[index]) if index < len(temperatures) else None
            precipitation_value = _number(precipitation[index]) if index < len(precipitation) else None
            if temperature is not None and not (-90 <= temperature <= 60):
                temperature = None
            if precipitation_value is not None and precipitation_value < 0:
                precipitation_value = None
            if period is None or (temperature is None and precipitation_value is None):
                dropped += 1
                continue
            metadata = {
                "dataset": "Open-Meteo ERA5/ERA5-Land reanalysis",
                "provider": "Open-Meteo",
                "sourceRole": "validation",
                "frequency": "daily",
                "latitude": latitude,
                "longitude": longitude,
                "timezone": "GMT",
                "model": "ERA5/ERA5-Land",
                "geoScope": "crop-region",
                "qualityStatus": "valid",
            }
            if temperature is not None:
                records.append(_normalized_record(
                    source="open_meteo", commodity=commodity, metric="weather_temperature",
                    period=period, value=temperature, unit="°C", region="crop-region",
                    source_url=base, raw_metadata={**metadata, "metric": "temperature_2m_mean", "rawValue": temperatures[index] if index < len(temperatures) else None},
                    geo_ref={"lat": latitude, "lon": longitude, "timezone": "GMT", "model": "ERA5/ERA5-Land"},
                ))
            if precipitation_value is not None:
                records.append(_normalized_record(
                    source="open_meteo", commodity=commodity, metric="weather_precipitation",
                    period=period, value=precipitation_value, unit="mm", region="crop-region",
                    source_url=base, raw_metadata={**metadata, "metric": "precipitation_sum", "rawValue": precipitation[index] if index < len(precipitation) else None},
                    geo_ref={"lat": latitude, "lon": longitude, "timezone": "GMT", "model": "ERA5/ERA5-Land"},
                ))
        if not records:
            return [], "Open-Meteo 没有有效日度再分析值"
        return records, (f"Open-Meteo 丢弃 {dropped} 条缺测或越界再分析值" if dropped else None)

    def _query_database_planned(
        self,
        *,
        commodity: str,
        requested: list[str],
        query_start: datetime,
        history_start: datetime,
        start: datetime,
        end: datetime,
        year: int,
        period: str = "month",
        overview: bool = False,
    ) -> list[dict[str, Any]]:
        """Read only the commodity/metric/time pairs used by the requested charts.

        The legacy builder calculated one union of commodities and metrics and
        sent it to SQL as two independent ``IN`` predicates. That is correct
        but over-fetches (for example every commodity's inventory when only a
        selected crop's inventory is needed) and lets C16's climate baseline
        widen unrelated price queries back to 1991. Keep the public builder
        contract unchanged while expressing the actual dependency graph as
        pair-specific OR clauses in one database round trip.
        """
        pair_ranges: dict[tuple[str, str], tuple[datetime, datetime]] = {}
        # ``query_start`` can be widened by C16's climate baseline or by the
        # fixed C12/C15 index base.  For ordinary price/balance pairs, keep a
        # bounded two-year warm-up instead of inheriting that long window.  If
        # the public history boundary is the selected year (for example 2020),
        # retain the prior-year point needed for a true YoY comparison.
        # Annual charts expose the complete configured history (2020–the
        # selected year), so their ordinary pairs must retain the public
        # history boundary rather than inheriting the two-year warm-up used
        # by monthly/quarterly anomaly calculations.
        recent_start = history_start if overview or period == "year" else max(query_start, datetime(year - 2, 1, 1))
        climate_start = datetime(1991, 1, 1)

        def add_pairs(commodities: Iterable[str], metrics: Iterable[str], pair_start: datetime) -> None:
            for item in commodities:
                selected = str(item).strip()
                if not selected:
                    continue
                for metric in metrics:
                    metric_name = str(metric).strip()
                    if not metric_name or not metric_is_applicable(selected, metric_name):
                        continue
                    key = (selected, metric_name)
                    previous = pair_ranges.get(key)
                    if previous is None or pair_start < previous[0]:
                        pair_ranges[key] = (pair_start, end)

        for chart_id in requested:
            if chart_id in {"C02", "C04", "C12", "C15"}:
                dependencies = CHART_DEPENDENCIES.get(chart_id, {commodity})
                pair_start = history_start if chart_id in {"C12", "C15"} else recent_start
                add_pairs(dependencies, {"price"}, pair_start)
                if chart_id == "C15":
                    # The selected commodity can be iron ore, which is not
                    # part of the energy/food comparison set. Its own index
                    # still uses the fixed 2020-01 base, so keep that price
                    # history even though it is not a cross-category row.
                    add_pairs({commodity}, {"price"}, history_start)
                continue
            if chart_id == "C14":
                # C14 compares the selected product with every category in
                # its deviation snapshot, but only price is cross-category
                # input. Supply/demand/inventory/import context stays scoped
                # to the selected product so a long C14 window cannot turn
                # into an all-commodity balance query.
                # Quarterly Z-scores need twelve prior quarters. The generic
                # two-year warm-up yields only eight quarters and leaves an
                # otherwise valid in-scope category blank, so retain one
                # additional hidden year for the ranking baseline. Annual
                # views may use a real monthly ranking when annual history is
                # too short; keep two hidden years for that cadence as well.
                c14_start = (
                    min(recent_start, datetime(year - 3, 1, 1))
                    if period == "quarter"
                    else min(recent_start, datetime(year - 2, 1, 1))
                    if period == "year"
                    else recent_start
                )
                add_pairs(ALL_COMMODITIES, {"price"}, c14_start)
                add_pairs({commodity}, CHART_METRICS.get(chart_id, set()) - {"price"}, recent_start)
                continue
            if chart_id == "C16":
                if commodity in CROP_COMMODITIES:
                    # The crop price is a selected-year series; the weather
                    # pair alone needs the fixed 1991–2020 climate baseline.
                    add_pairs({commodity}, {"price"}, recent_start)
                    add_pairs({commodity}, {"weather_temperature", "weather_precipitation"}, climate_start)
                continue
            pair_start = (
                min(
                    recent_start,
                    datetime(history_start.year - C18_ANNUAL_BASELINE_SAMPLES, 1, 1),
                )
                if chart_id == "C18"
                else recent_start
            )
            add_pairs({commodity}, CHART_METRICS.get(chart_id, set()), pair_start)

        # A generic price series is built for every payload, even when the
        # visible request contains a non-price chart. Ensure the selected
        # commodity has the same two-year warm-up without reintroducing the
        # climate baseline into that query.
        if (commodity, "price") not in pair_ranges:
            add_pairs({commodity}, {"price"}, recent_start)

        grouped: dict[tuple[datetime, tuple[str, ...]], set[str]] = {}
        for (item, metric), (pair_start, pair_end) in pair_ranges.items():
            group_key = (pair_start, tuple([metric]))
            # Metrics for one commodity are grouped only when their window is
            # identical; this preserves pair-specific time bounds while still
            # keeping the number of SQL predicates small.
            grouped.setdefault(group_key, set()).add(item)

        pairs = [
            (commodities, set(metrics), pair_start, end)
            for (pair_start, metrics), commodities in grouped.items()
        ]
        # Merge same-window groups for the selected commodity where several
        # metrics share a range. This is a local shape optimisation only; the
        # generated SQL remains pair-safe.
        merged: dict[tuple[datetime, datetime, tuple[str, ...]], set[str]] = {}
        for commodities, metrics, pair_start, pair_end in pairs:
            key = (pair_start, pair_end, tuple(sorted(metrics)))
            merged.setdefault(key, set()).update(commodities)
        return self._query_database_pairs([
            (commodities, set(metrics), pair_start, pair_end)
            for (pair_start, pair_end, metrics), commodities in merged.items()
        ])

    def _query_database_pairs(
        self,
        pairs: Iterable[tuple[Iterable[str], Iterable[str], datetime, datetime]],
    ) -> list[dict[str, Any]]:
        database_url = os.getenv("DATABASE_URL", "").strip()
        normalized_pairs = [
            (sorted({str(item).strip() for item in commodities if str(item).strip()}),
             sorted({str(metric).strip() for metric in metrics if str(metric).strip()}),
             pair_start, pair_end)
            for commodities, metrics, pair_start, pair_end in pairs
        ]
        normalized_pairs = [item for item in normalized_pairs if item[0] and item[1]]
        if not database_url or not normalized_pairs:
            return []

        # Do not hydrate the dashboard with columns that are only useful to
        # map/detail views.  raw_metadata remains necessary for normal chart
        # records (trade direction, cadence and provenance). C16 is the one
        # exception for weather: it reads the representative grid coordinates
        # and NASA response/version fields for its audit metadata.
        scalar_columns = (
            MaterialRecord.record_id,
            MaterialRecord.category,
            MaterialRecord.sub_category,
            MaterialRecord.region,
            MaterialRecord.metric_type,
            MaterialRecord.value,
            MaterialRecord.unit,
            MaterialRecord.period,
            MaterialRecord.source,
            MaterialRecord.source_url,
            MaterialRecord.confidence,
            MaterialRecord.geo_scale,
            MaterialRecord.mom_change,
            MaterialRecord.yoy_change,
            MaterialRecord.fetched_at,
        )

        def query_database_rows(
            query_pairs: list[tuple[list[str], list[str], datetime, datetime]],
            *,
            include_raw_metadata: bool = True,
            include_geo_ref: bool = False,
        ) -> list[dict[str, Any]]:
            if not query_pairs:
                return []
            try:
                from sqlalchemy import and_, or_
                from sqlmodel import Session, select
                conditions = [
                    and_(
                        MaterialRecord.sub_category.in_(commodities),
                        MaterialRecord.metric_type.in_(metrics),
                        MaterialRecord.period >= pair_start,
                        MaterialRecord.period <= pair_end,
                    )
                    for commodities, metrics, pair_start, pair_end in query_pairs
                ]
                columns = scalar_columns
                if include_raw_metadata:
                    columns += (MaterialRecord.raw_metadata,)
                if include_geo_ref:
                    columns += (MaterialRecord.geo_ref,)
                with Session(_dashboard_database_engine(database_url)) as session:
                    statement = select(*columns).where(or_(*conditions)).order_by(MaterialRecord.period.asc())
                    rows = session.exec(statement).all()
                    return [self._model_to_record(row) for row in rows]
            except Exception as exc:  # pragma: no cover - depends on local DB
                logger.warning("dashboard planned database query failed: %s", type(exc).__name__)
                return []

        weather_requests: dict[tuple[str, str], tuple[datetime, datetime]] = {}
        regular_pairs: list[tuple[list[str], list[str], datetime, datetime]] = []
        for commodities, metrics, pair_start, pair_end in normalized_pairs:
            # Only the fixed-baseline weather reads are worth caching.  Other
            # weather reads (for example a future custom caller) retain the
            # normal query path and metadata.
            if (
                len(metrics) == 1
                and metrics[0] in WEATHER_METRICS
                and pair_start <= datetime(1991, 1, 1)
            ):
                for item in commodities:
                    key = (item, metrics[0])
                    previous = weather_requests.get(key)
                    if previous is None:
                        weather_requests[key] = (pair_start, pair_end)
                    else:
                        weather_requests[key] = (min(previous[0], pair_start), max(previous[1], pair_end))
            else:
                regular_pairs.append((commodities, metrics, pair_start, pair_end))

        records = query_database_rows(regular_pairs, include_raw_metadata=True)

        # Cache each metric separately so a temperature-only or
        # precipitation-only request can reuse its own baseline without
        # forcing the other query.  C16 needs the raw provenance and grid
        # coordinates, so keep those columns on the cached weather rows too;
        # only the compact chart-level metadata crosses the HTTP boundary.
        try:
            weather_ttl = max(1.0, float(os.getenv("CHART_WEATHER_BASELINE_CACHE_TTL", "600")))
        except (TypeError, ValueError):
            weather_ttl = 600.0
        weather_records: list[dict[str, Any]] = []
        for key, (requested_start, requested_end) in weather_requests.items():
            now = time.monotonic()
            cached: tuple[float, datetime, datetime, list[dict[str, Any]]] | None
            with self._weather_baseline_cache_lock:
                cached = self._weather_baseline_cache.get(key)
                cache_hit = bool(
                    cached
                    and now - cached[0] <= weather_ttl
                    and cached[1] <= requested_start
                    and cached[2] >= requested_end
                )
            if cache_hit and cached is not None:
                rows = [
                    row for row in cached[3]
                    if requested_start <= (row.get("period") or datetime.min) <= requested_end
                ]
            else:
                commodity, metric = key
                # C16 consumes the weather rows not only for the fixed
                # climate baseline but also for representative-grid points
                # and NASA response/version provenance.  Keep those fields in
                # the planned query; the browser payload remains compact
                # because only chart-level metadata is serialized.
                rows = query_database_rows(
                    [([commodity], [metric], requested_start, requested_end)],
                    include_raw_metadata=True,
                    include_geo_ref=True,
                )
                # An empty result can also mean a transient database failure;
                # do not turn that failure into a cache outage for the next
                # ten minutes.
                if rows:
                    with self._weather_baseline_cache_lock:
                        self._weather_baseline_cache[key] = (
                            now,
                            requested_start,
                            requested_end,
                            rows,
                        )
            weather_records.extend(rows)
        records.extend(weather_records)
        return records

    def _query_database(self, *, commodities: list[str], metrics: list[str], start: datetime, end: datetime) -> list[dict[str, Any]]:
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            return []
        try:
            from sqlmodel import Session, select
            with Session(_dashboard_database_engine(database_url)) as session:
                statement = select(MaterialRecord).where(
                    MaterialRecord.sub_category.in_(commodities),
                    MaterialRecord.metric_type.in_(metrics),
                    MaterialRecord.period >= start,
                    MaterialRecord.period <= end,
                ).order_by(MaterialRecord.period.asc())
                rows = session.exec(statement).all()
                return [self._model_to_record(row) for row in rows]
        except Exception as exc:  # pragma: no cover - depends on local DB
            logger.warning("dashboard database query failed: %s", type(exc).__name__)
            return []

    def _write_database(self, records: list[dict[str, Any]]) -> None:
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url or not records:
            return
        try:
            from sqlmodel import Session, select
            with Session(_dashboard_database_engine(database_url)) as session:
                ids = [record["record_id"] for record in records]
                existing = session.exec(select(MaterialRecord).where(MaterialRecord.record_id.in_(ids))).all()
                existing_by_id = {row.record_id: row for row in existing}
                for record in records:
                    values = {key: value for key, value in record.items() if key in {
                        "record_id", "category", "sub_category", "region", "metric_type", "value", "unit", "period", "source", "source_url", "confidence", "geo_scale", "mom_change", "yoy_change", "fetched_at", "raw_metadata", "geo_ref",
                    }}
                    row = existing_by_id.get(record["record_id"])
                    if row is None:
                        session.add(MaterialRecord(**values))
                    else:
                        for key, value in values.items():
                            setattr(row, key, value)
                session.commit()
        except Exception as exc:  # pragma: no cover - depends on local DB
            logger.warning("dashboard database write failed: %s", type(exc).__name__)

    @staticmethod
    def _model_to_record(row: Any) -> dict[str, Any]:
        mapping = getattr(row, "_mapping", None)

        def value(name: str, default: Any = None) -> Any:
            if mapping is not None:
                return mapping.get(name, default)
            return getattr(row, name, default)

        metric = str(value("metric_type") or "").strip().lower()
        raw_metadata = value("raw_metadata") or {}
        # Weather baseline queries intentionally omit the JSON column.  Keep
        # the validation contract intact without carrying a per-day provider
        # payload through the chart pipeline.
        if metric in WEATHER_METRICS and not raw_metadata:
            raw_metadata = {
                "frequency": "daily",
                "rawValue": value("value"),
                "geoScope": value("region") or "crop-region",
            }
        record = {
            "record_id": value("record_id"),
            "category": value("category"),
            "sub_category": value("sub_category"),
            "region": value("region"),
            "metric_type": value("metric_type"),
            "value": value("value"),
            "unit": value("unit"),
            "period": value("period"),
            "source": value("source"),
            "source_url": value("source_url"),
            "confidence": value("confidence"),
            "geo_scale": value("geo_scale"),
            "mom_change": value("mom_change"),
            "yoy_change": value("yoy_change"),
            "fetched_at": value("fetched_at"),
            "raw_metadata": raw_metadata,
            "geo_ref": value("geo_ref") or {},
        }
        record["evidence_id"] = _evidence_id(str(record["record_id"]))
        return record

    @staticmethod
    def _trade_unit_key(row: dict[str, Any]) -> str:
        return str(row.get("unit") or "").strip().lower()

    @staticmethod
    def _is_global_trade_token(value: Any) -> bool:
        text = str(value or "").strip().lower()
        return text in {"0", "0.0", "00", "world", "world area", "global", "全球"}

    @classmethod
    def _is_global_trade_row(cls, row: dict[str, Any]) -> bool:
        metadata = row.get("raw_metadata") or {}
        values = (
            metadata.get("partnerCode"), metadata.get("partner"),
            metadata.get("origin"), metadata.get("destination"),
            row.get("region"),
        )
        return any(cls._is_global_trade_token(value) for value in values)

    @staticmethod
    def _trade_partner_key(row: dict[str, Any], metric: str) -> str:
        metadata = row.get("raw_metadata") or {}
        if metric == "imports":
            value = metadata.get("origin") or metadata.get("partner") or metadata.get("partnerCode") or row.get("region")
        elif metric == "exports":
            value = metadata.get("destination") or metadata.get("partner") or metadata.get("partnerCode") or row.get("region")
        else:
            flow = str(metadata.get("flow") or metadata.get("tradeMetric") or "imports").lower()
            value = (
                metadata.get("destination") if "export" in flow or flow == "x"
                else metadata.get("origin")
            ) or metadata.get("partner") or metadata.get("partnerCode") or row.get("region")
        return str(value or "unknown").strip().lower()

    @staticmethod
    def _trade_record_priority(row: dict[str, Any]) -> tuple[int, datetime, str]:
        metadata = row.get("raw_metadata") or {}
        attribute = str(metadata.get("attribute") or "").strip().lower()
        # USDA publishes both marketing-year and trade-year totals. C05/C10
        # are trade charts, so TY observations are the coherent choice.
        attribute_priority = 2 if attribute.startswith("ty ") else 1 if not attribute.startswith("my ") else 0
        fetched_at = _parse_datetime(row.get("fetched_at")) or datetime.min
        return attribute_priority, fetched_at, str(row.get("record_id") or "")

    @classmethod
    def _coherent_trade_observations(
        cls,
        observations: list[tuple[datetime, float, dict[str, Any], str]],
        *,
        metric: str,
        year: int,
        period: str,
        selected_only: bool,
        trade_measure: str | None = None,
    ) -> list[tuple[datetime, float, dict[str, Any], str]]:
        """Keep one measure, unit and revision before aggregating trade totals."""
        if not observations:
            return []

        def cadence_compatible(item: tuple[datetime, float, dict[str, Any], str]) -> bool:
            frequency = item[3]
            if period == "month":
                return frequency not in {"annual", "yearly", "year", "quarterly", "quarter"}
            if period == "quarter":
                return frequency not in {"annual", "yearly", "year"}
            return True

        unit_scope = [
            item for item in observations
            if (not selected_only or item[0].year == year)
            and cadence_compatible(item)
        ] or observations
        if trade_measure:
            measure_scope = [
                item for item in unit_scope
                if _trade_measure_key(item[2].get("unit"), item[2].get("raw_metadata") or {}) == trade_measure
            ]
            if measure_scope:
                unit_scope = measure_scope
        units: defaultdict[str, list[tuple[datetime, float, dict[str, Any], str]]] = defaultdict(list)
        for item in unit_scope:
            units[cls._trade_unit_key(item[2])].append(item)
        selected_unit = "usd" if "usd" in units else max(
            units,
            key=lambda unit: (len({item[0] for item in units[unit]}), len(units[unit]), unit),
        )
        same_unit = [
            item for item in observations
            if cls._trade_unit_key(item[2]) == selected_unit
            and (
                not trade_measure
                or _trade_measure_key(item[2].get("unit"), item[2].get("raw_metadata") or {}) == trade_measure
            )
        ]

        by_period: defaultdict[datetime, list[tuple[datetime, float, dict[str, Any], str]]] = defaultdict(list)
        for item in same_unit:
            by_period[item[0]].append(item)

        result: list[tuple[datetime, float, dict[str, Any], str]] = []
        for period_value in sorted(by_period):
            period_rows = by_period[period_value]
            global_rows = [item for item in period_rows if cls._is_global_trade_row(item[2])]
            if global_rows:
                result.append(max(global_rows, key=lambda item: cls._trade_record_priority(item[2])))
                continue
            by_partner: defaultdict[str, list[tuple[datetime, float, dict[str, Any], str]]] = defaultdict(list)
            for item in period_rows:
                by_partner[cls._trade_partner_key(item[2], metric)].append(item)
            for partner in sorted(by_partner):
                result.append(max(by_partner[partner], key=lambda item: cls._trade_record_priority(item[2])))
        return result

    def _series(
        self,
        records: list[dict[str, Any]],
        commodity: str,
        metric: str,
        year: int,
        period: str,
        *,
        selected_only: bool = True,
        source: str | None = None,
        trade_measure: str | None = None,
        record_index: _DashboardRecordIndex | None = None,
    ) -> dict[str, Any]:
        rows = []
        all_rows = []
        quality_issues: list[dict[str, Any]] = []
        frequency_fallback = False
        frequency_mismatch = False
        incompatible_frequencies = {
            "annual", "yearly", "year",
        }
        # A monthly request must not treat a quarterly observation as if it
        # were the first month of that quarter.  It is a legitimate fallback
        # candidate, but it needs to be surfaced as a cadence mismatch so the
        # annual/snapshot fallback layer can label it instead of silently
        # producing four pseudo-months.
        if period == "month":
            incompatible_frequencies.update({"quarterly", "quarter"})
        candidate_rows = record_index.rows(commodity, metric, source) if record_index else records
        candidate_rows = [
            row for row in candidate_rows
            if str(row.get("source") or "").strip().lower() not in AUDIT_ONLY_SOURCES
        ]
        for row in candidate_rows:
            row_issues = _record_quality_issues(row)
            if row_issues:
                quality_issues.extend(row_issues)
                continue
            if not record_index:
                if row.get("sub_category") != commodity or row.get("metric_type") != metric:
                    continue
                if source and str(row.get("source") or "").lower() != source:
                    continue
                period_value = _parse_datetime(row.get("period"))
                value = _number(row.get("value"))
                source_frequency = (
                    _trade_frequency_key(row.get("source_url"), row.get("raw_metadata") or {})
                    if metric in TRADE_METRICS
                    else str((row.get("raw_metadata") or {}).get("frequency") or "").lower()
                )
            else:
                period_value, value, source_frequency = record_index.values(row)
            if period_value is None or value is None:
                continue
            all_rows.append((period_value, value, row, source_frequency))
            if selected_only and not _date_in_selected_year(period_value, year, period):
                continue
            if period != "year" and source_frequency in incompatible_frequencies:
                # Annual/quarterly observations are valid fallback evidence,
                # but must never be relabelled as monthly points (or annual
                # rows as Q1).  The fallback layer rebuilds a true annual
                # series explicitly when requested.
                continue
            rows.append((period_value, value, row))
        if metric in TRADE_METRICS:
            all_rows = self._coherent_trade_observations(
                all_rows,
                metric=metric,
                year=year,
                period=period,
                selected_only=selected_only,
                trade_measure=trade_measure,
            )
            rows = [
                (period_value, value, row)
                for period_value, value, row, source_frequency in all_rows
                if (not selected_only or _date_in_selected_year(period_value, year, period))
                and not (selected_only and period != "year" and source_frequency in incompatible_frequencies)
            ]
        if selected_only and not rows and all_rows and period != "year":
            fallback_rows = [item for item in all_rows if item[3] in incompatible_frequencies]
            frequency_mismatch = bool(fallback_rows)
        grouped: dict[str, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
        for period_value, value, row in sorted(rows, key=lambda item: item[0]):
            label = _ers_period_label(row, period_value, period)
            if label is None:
                label = str(period_value.year) if frequency_fallback else _period_label(period_value, period)
            grouped[label].append((value, row))
        dates = list(grouped)
        values = [
            _aggregate(
                [item[0] for item in grouped[label]],
                metric,
                next(
                    (str(item[1].get("unit")) for item in grouped[label] if item[1].get("unit")),
                    None,
                ),
            )
            for label in dates
        ]
        source_records = [row for _, items in grouped.items() for _, row in items]
        if not values:
            if chart_demo_fallback_enabled():
                return self._demo_series(commodity, metric, year, period)
            return {
                "commodity": commodity,
                "metric": metric,
                "dates": [],
                "values": [],
                "unit": COMMODITY_UNITS.get(commodity, ""),
                "records": [],
                "is_demo": False,
                "unavailable": True,
                "frequency_fallback": False,
                "frequency_mismatch": frequency_mismatch,
                "tradeMeasure": trade_measure,
                "quality_issues": _merge_quality_issues(quality_issues),
            }
        units = {str(row.get("unit") or "").strip() for row in source_records if row.get("unit")}
        if len(units) > 1:
            quality_issues.append(_quality_issue(
                "UNIT_MISMATCH",
                f"同一指标出现多个单位：{'、'.join(sorted(units))}",
                row=source_records[0] if source_records else None,
            ))
        marketing_years = sorted({
            _marketing_year_label((row.get("raw_metadata") or {}).get("marketingYear") or (row.get("raw_metadata") or {}).get("marketing_year"))
            for row in source_records
            if str(row.get("source") or "").strip().lower() == "usda_ers"
        } - {None})
        return {
            "commodity": commodity,
            "metric": metric,
            "dates": dates,
            "values": [round(value, 4) for value in values],
            "unit": next((str(row.get("unit")) for row in source_records if row.get("unit")), COMMODITY_UNITS.get(commodity, "")),
            "records": source_records,
            "is_demo": False,
            "frequency_fallback": frequency_fallback,
            "frequency_mismatch": frequency_mismatch,
            "tradeMeasure": (
                trade_measure
                if metric in TRADE_METRICS and trade_measure
                else next(
                    iter(sorted({
                        _trade_measure_key(row.get("unit"), row.get("raw_metadata") or {})
                        for row in source_records
                    })),
                    None,
                )
                if metric in TRADE_METRICS
                else None
            ),
            "time_basis": "marketing_year" if marketing_years else None,
            "marketing_years": marketing_years,
            "quality_issues": _merge_quality_issues(quality_issues),
        }

    @staticmethod
    def _demo_series(commodity: str, metric: str, year: int, period: str) -> dict[str, Any]:
        dates = _period_points(year, period)
        seed = sum(ord(char) for char in f"{commodity}:{metric}:{year}:{period}")
        rng = random.Random(seed)
        price_base = {"crude_oil": 78, "natural_gas": 3.4, "soybean": 470, "corn": 235, "iron_ore": 104}.get(commodity, 100)
        metric_base = {
            "price": price_base,
            "imports": 680,
            "exports": 230,
            "supply": 1180,
            "demand": 1050,
            "inventory": 760,
            "production": 980,
            "weather_anomaly": 0,
            "trade_flow": 420,
            "usage": 100,
        }.get(metric, 100)
        values: list[float] = []
        for index, _ in enumerate(dates):
            seasonal = math.sin((index + seed % 9) * 0.74) * (price_base * 0.055 if metric == "price" else metric_base * 0.06)
            trend = (index - len(dates) / 2) * (price_base * 0.008 if metric == "price" else metric_base * 0.006)
            noise = rng.uniform(-price_base * 0.02, price_base * 0.02) if metric == "price" else rng.uniform(-metric_base * 0.025, metric_base * 0.025)
            if metric == "weather_anomaly":
                value = math.sin(index * 0.78 + seed) * 1.1 + rng.uniform(-0.24, 0.24)
            else:
                value = metric_base + seasonal + trend + noise
            values.append(round(value, 4))
        return {
            "commodity": commodity,
            "metric": metric,
            "dates": dates,
            "values": values,
            "unit": "Z-score" if metric == "weather_anomaly" else "USD" if metric in {"imports", "exports", "trade_flow"} else COMMODITY_UNITS.get(commodity, ""),
            "records": [],
            "is_demo": True,
            "frequency_fallback": False,
            "demo_key": f"{commodity}:{metric}:{year}:{period}",
        }

    @staticmethod
    def _meta(*series: dict[str, Any], demo_key: str = "chart") -> dict[str, Any]:
        rows = [row for item in series for row in item.get("records", [])]
        is_demo = any(item.get("is_demo") for item in series)
        item_issues = [issue for item in series for issue in item.get("quality_issues", []) if isinstance(issue, dict)]
        meta = _source_meta(rows, demo_key, is_demo, item_issues)
        if not is_demo and any(item.get("frequency_fallback") for item in series):
            meta["coverage"] = "frequencyFallback"
            meta["qualityStatus"] = "warning" if meta.get("qualityStatus") == "valid" else meta.get("qualityStatus")
            meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [
                _quality_issue("FREQUENCY_FALLBACK", "请求频率无同频观测，使用较低频率真实发布值", severity="warning")
            ])
        if not is_demo and any(item.get("unavailable") for item in series):
            meta["coverage"] = "unavailable" if not rows else "partial"
        if not is_demo and meta.get("coverage") == "partial" and meta.get("qualityStatus") == "valid":
            meta["qualityStatus"] = "warning"
            meta["qualityIssues"] = _merge_quality_issues(meta.get("qualityIssues", []), [
                _quality_issue("PARTIAL_PERIOD", "展示窗口存在部分缺失", severity="warning")
            ])
        return meta

    @staticmethod
    def _preferred_source(
        records: list[dict[str, Any]],
        commodity: str,
        metrics: set[str],
        preferred: tuple[str, ...],
        year: int | None = None,
        period: str | None = None,
        record_index: _DashboardRecordIndex | None = None,
    ) -> str | None:
        """Select one provider for a related group of metrics.

        This prevents Comtrade USD trade values from being concatenated with
        USDA PSD quantities that happen to use the same metric name.
        """
        source_metrics: dict[str, set[str]] = defaultdict(set)
        candidate_rows = record_index.rows_for_metrics(commodity, metrics) if record_index else records
        for row in candidate_rows:
            if not record_index and (row.get("sub_category") != commodity or row.get("metric_type") not in metrics):
                continue
            source = str(row.get("source") or "").lower()
            if source and source not in AUDIT_ONLY_SOURCES:
                source_metrics[source].add(str(row.get("metric_type")))
        complete = {source for source, found in source_metrics.items() if metrics.issubset(found)}
        if year is not None and period != "year":
            current_source_metrics: dict[str, set[str]] = defaultdict(set)
            compatible_source_metrics: dict[str, set[str]] = defaultdict(set)
            current_source_frequencies: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
            for row in candidate_rows:
                if not record_index and (row.get("sub_category") != commodity or row.get("metric_type") not in metrics):
                    continue
                period_value = record_index.values(row)[0] if record_index else _parse_datetime(row.get("period"))
                if period_value is None or period_value.year != year:
                    continue
                source = str(row.get("source") or "").lower()
                if source and source not in AUDIT_ONLY_SOURCES:
                    current_source_metrics[source].add(str(row.get("metric_type")))
                    frequency = str((row.get("raw_metadata") or {}).get("frequency") or "").lower()
                    current_source_frequencies[source][str(row.get("metric_type"))].add(frequency)
                    compatible = (
                        frequency not in {"annual", "yearly", "year", "quarterly", "quarter"}
                        if period == "month"
                        else frequency not in {"annual", "yearly", "year"}
                    )
                    if compatible:
                        compatible_source_metrics[source].add(str(row.get("metric_type")))
            compatible_complete = {
                source for source, found in compatible_source_metrics.items()
                if metrics.issubset(found)
            }
            current_complete = {source for source, found in current_source_metrics.items() if metrics.issubset(found)}
            # A monthly/quarterly request must prefer a provider that really
            # has that cadence.  Provider ordering is only a tie-breaker; it
            # must not let annual Comtrade rows hide genuine monthly EIA data.
            if compatible_complete:
                complete = compatible_complete
            elif current_complete:
                complete = current_complete

            # If no monthly release exists, a real quarterly release is a
            # better evidence-backed fallback than an annual snapshot.  Keep
            # the choice at source level so all balance metrics retain one
            # coherent geography and publication cadence.
            cadence_bands = (
                (
                    {"daily", "weekly", "monthly"},
                    {"quarterly", "quarter"},
                    {"annual", "yearly", "year"},
                )
                if period == "month"
                else (
                    {"daily", "weekly", "monthly", "quarterly", "quarter"},
                    {"annual", "yearly", "year"},
                )
            )
            for allowed_frequencies in cadence_bands:
                cadence_complete = {
                    source
                    for source in current_complete
                    if all(
                        any(frequency in allowed_frequencies for frequency in current_source_frequencies[source].get(metric, set()))
                        for metric in metrics
                    )
                }
                if cadence_complete:
                    complete = cadence_complete
                    break
        candidates = complete or set(source_metrics)
        for source in preferred:
            if source in candidates:
                return source
        return sorted(candidates)[0] if candidates else None

    @staticmethod
    def _preferred_trade_measure(
        records: list[dict[str, Any]],
        commodity: str,
        metrics: set[str],
        source: str | None,
        year: int,
        period: str,
        record_index: _DashboardRecordIndex | None = None,
    ) -> str | None:
        """Choose one comparable trade measure for a chart input group.

        Trade providers can publish monetary value and physical quantity under
        the same imports/exports labels.  The chart must choose one measure
        before aggregating or aligning directions.  Annual charts prefer a
        complete annual release for bilateral totals, while the trade-flow
        views prefer partner-level quantity data when it is the only detailed
        evidence available.
        """
        source_name = str(source or "").strip().lower()
        if not source_name:
            return None
        candidates = record_index.rows_for_metrics(commodity, metrics) if record_index else records
        rows: list[tuple[datetime, dict[str, Any], str]] = []
        for row in candidates:
            if not record_index and (
                row.get("sub_category") != commodity
                or row.get("metric_type") not in metrics
            ):
                continue
            if str(row.get("source") or "").strip().lower() != source_name:
                continue
            period_value = record_index.values(row)[0] if record_index else _parse_datetime(row.get("period"))
            if period_value is None or period_value.year > year:
                continue
            if _record_quality_issues(row):
                continue
            frequency = (
                record_index.values(row)[2]
                if record_index
                else _trade_frequency_key(row.get("source_url"), row.get("raw_metadata") or {})
            )
            rows.append((period_value, row, frequency))
        if not rows:
            return None

        incompatible = {"annual", "yearly", "year"}
        if period == "month":
            incompatible.update({"quarterly", "quarter"})
        elif period == "quarter":
            incompatible = {"annual", "yearly", "year"}

        if period == "year":
            annual_rows = [item for item in rows if item[2] in {"annual", "yearly", "year"}]
            scoped = annual_rows or rows
        else:
            current_rows = [item for item in rows if item[0].year == year]
            compatible_rows = [item for item in current_rows if item[2] not in incompatible]
            # When the selected year is not released yet, use the latest
            # compatible historical cadence to keep the measure stable.  The
            # annual fallback layer later rebuilds a genuine annual snapshot.
            scoped = compatible_rows or current_rows or [item for item in rows if item[2] not in incompatible] or rows

        grouped: dict[str, dict[str, Any]] = defaultdict(lambda: {
            "metrics": set(),
            "dates": set(),
            "rows": 0,
            "detailed": 0,
            "annual": 0,
        })
        for period_value, row, frequency in scoped:
            measure = _trade_measure_key(row.get("unit"), row.get("raw_metadata") or {})
            stats = grouped[measure]
            stats["metrics"].add(str(row.get("metric_type")))
            stats["dates"].add(period_value)
            stats["rows"] += 1
            if frequency in {"annual", "yearly", "year"}:
                stats["annual"] += 1
            if not DashboardDataService._is_global_trade_row(row):
                stats["detailed"] += 1

        if not grouped:
            return None
        complete = [measure for measure, stats in grouped.items() if metrics.issubset(stats["metrics"])]
        pool = complete or list(grouped)
        if metrics == {"trade_flow"}:
            detailed = [measure for measure in pool if grouped[measure]["detailed"]]
            if detailed:
                pool = detailed
        # For a bilateral total, a complete annual release is more defensible
        # than summing an incomplete monthly detail file into an annual point.
        # For a non-annual request, the cadence-filtered scope above already
        # keeps monthly/quarterly quantity data ahead of annual value rows.
        return max(
            pool,
            key=lambda measure: (
                1 if metrics.issubset(grouped[measure]["metrics"]) else 0,
                grouped[measure]["annual"] if period == "year" and metrics != {"trade_flow"} else 0,
                grouped[measure]["detailed"] if metrics == {"trade_flow"} else 0,
                len(grouped[measure]["dates"]),
                grouped[measure]["rows"],
                1 if measure == "value" else 0,
            ),
        )

    @staticmethod
    def _trade_source_is_complete(
        records: list[dict[str, Any]],
        commodity: str,
        source: str,
        record_index: _DashboardRecordIndex | None = None,
    ) -> bool:
        """Return whether a trade source is allowed to own the full history.

        Customs exports are accepted as a coherent replacement only when the
        manifest parser marked the file as covering the required history.  A
        partial customs file may remain in the database for traceability, but
        it must not be silently concatenated with Comtrade's older years.
        Existing Comtrade/EIA records are already source-level series and keep
        their historical behaviour.
        """
        if source != "customs_cn":
            return True
        candidate_rows = record_index.rows_for_metrics(commodity, {"imports", "exports", "trade_flow"}) if record_index else records
        rows = [
            row for row in candidate_rows
            if (record_index or row.get("sub_category") == commodity)
            and str(row.get("source") or "").lower() == source
            and row.get("metric_type") in {"imports", "exports", "trade_flow"}
        ]
        if not rows:
            return False
        flags = [bool((row.get("raw_metadata") or {}).get("coverageWindowComplete")) for row in rows]
        return bool(flags) and all(flags)

    def _build_charts(
        self,
        *,
        commodity: str,
        year: int,
        period: str,
        requested: list[str],
        records: list[dict[str, Any]],
        record_index: _DashboardRecordIndex | None | bool = None,
        overview: bool = False,
        scope: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        # A batched homepage request contains charts with different documented
        # default scopes. Build each homogeneous scope group from the same
        # database snapshot, then merge the chart payloads. This keeps one
        # request efficient while preventing a global/US/China mix inside a
        # chart calculation. An explicit scope remains a single shared
        # calculation scope for all requested charts.
        if scope is None:
            scope_groups: defaultdict[str | None, list[str]] = defaultdict(list)
            for chart_id in requested:
                scope_groups[default_scope_for_chart(chart_id, commodity)].append(chart_id)
            if len(scope_groups) > 1:
                grouped_charts: dict[str, dict[str, Any]] = {}
                for group_scope, group_ids in scope_groups.items():
                    scoped_records, _unknown_scope_count = filter_records_by_scope(records, group_scope)
                    grouped_index = False if record_index is False else _DashboardRecordIndex(scoped_records)
                    grouped_charts.update(self._build_charts(
                        commodity=commodity,
                        year=year,
                        period=period,
                        requested=group_ids,
                        records=scoped_records,
                        record_index=grouped_index,
                        overview=overview,
                        scope=group_scope,
                    ))
                return grouped_charts
            if len(scope_groups) == 1:
                only_scope = next(iter(scope_groups))
                if only_scope is not None:
                    records, _unknown_scope_count = filter_records_by_scope(records, only_scope)
                    scope = only_scope
                    record_index = False if record_index is False else _DashboardRecordIndex(records)

        # ``False`` is retained as a verification-only legacy scan path so
        # regression tests can prove that indexing does not alter chart data.
        record_index = None if record_index is False else (record_index or _DashboardRecordIndex(records))
        cache: dict[tuple[str, str, bool, str | None, str | None], dict[str, Any]] = {}
        chart_inputs: dict[str, tuple[dict[str, Any], ...]] = {}
        # Energy import/export totals have an official EIA monthly series;
        # Comtrade remains the source for partner-level C07/C13 flows. This
        # prevents a sparse Comtrade export release from hiding a complete
        # EIA total in C05/C10.
        trade_preferred = ("customs_cn", "eia", "jodi", "comtrade", "usda_psd") if commodity in ENERGY_COMMODITIES else ("customs_cn", "comtrade", "usda_psd")
        trade_candidates = tuple(
            source for source in trade_preferred
            if self._trade_source_is_complete(records, commodity, source, record_index)
        )
        trade_source = self._preferred_source(records, commodity, {"imports", "exports"}, trade_candidates, year, period, record_index)
        trade_flow_candidates = tuple(
            source for source in ("customs_cn", "comtrade", "eia", "jodi")
            if self._trade_source_is_complete(records, commodity, source, record_index)
        )
        trade_flow_source = self._preferred_source(records, commodity, {"trade_flow"}, trade_flow_candidates, year, period, record_index)
        trade_measure = self._preferred_trade_measure(
            records,
            commodity,
            {"imports", "exports"},
            trade_source,
            year,
            period,
            record_index,
        )
        trade_flow_measure = self._preferred_trade_measure(
            records,
            commodity,
            {"trade_flow"},
            trade_flow_source,
            year,
            period,
            record_index,
        )

        def series(
            item: str,
            metric: str,
            selected_only: bool | None = None,
            source: str | None = None,
            selected_trade_measure: str | None = None,
        ) -> dict[str, Any]:
            if selected_only is None:
                selected_only = not overview
            effective_trade_measure = selected_trade_measure
            if effective_trade_measure is None and metric in {"imports", "exports"} and item == commodity:
                effective_trade_measure = trade_measure
            if effective_trade_measure is None and metric == "trade_flow" and item == commodity:
                effective_trade_measure = trade_flow_measure
            key = (item, metric, selected_only, source, effective_trade_measure)
            if key not in cache:
                cache[key] = self._series(
                    records,
                    item,
                    metric,
                    year,
                    period,
                    selected_only=selected_only,
                    source=source,
                    trade_measure=effective_trade_measure,
                    record_index=record_index,
                )
            return cache[key]

        def metric_source(item: str, metric: str, preferred_override: tuple[str, ...] | None = None) -> str | None:
            rule = source_rule(item, metric)
            candidates = tuple(
                value for value in [rule.get("source"), *(rule.get("fallback") or [])]
                if value
            )
            if preferred_override:
                candidates = preferred_override
            return self._preferred_source(records, item, {metric}, candidates, year, period, record_index) if candidates else None

        price_source = metric_source(commodity, "price")
        price = series(commodity, "price", source=price_source)
        price_full = series(commodity, "price", False, source=price_source)
        price_stats = _rolling_stats(price["values"])
        # A1/A4/C04 use the documented historical baseline.  Keep the
        # selected-window moving average above for C01, but compute anomaly
        # bands from the complete source series and map them back to the
        # requested dates so the first visible point can use prior history.
        historical_price_stats = _historical_stats(price_full["values"])
        historical_price_by_date = {
            str(date): {
                key: values[index]
                for key, values in historical_price_stats.items()
            }
            for index, date in enumerate(price_full["dates"])
        }

        def historical_price_field(field: str) -> list[float | None]:
            return [historical_price_by_date.get(str(date), {}).get(field) for date in price["dates"]]

        portfolio_price_cache: dict[str, dict[str, tuple[dict[str, Any], dict[str, Any]]]] = {}

        def portfolio_price_inputs(portfolio_period: str | None = None) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
            """Return selected/full price pairs used by cross-category charts.

            The helper keeps A1/A3/anomaly calculations on the same official
            source selection as each commodity's ordinary price chart.  It is
            local to one payload build, so the existing ``series`` cache still
            guarantees that repeated portfolio requests do not rescan records.
            """
            requested_period = portfolio_period or period
            cached = portfolio_price_cache.get(requested_period)
            if cached is not None:
                return cached
            result: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
            for item in ALL_COMMODITIES:
                item_source = metric_source(item, "price")
                if requested_period == period:
                    result[item] = (
                        series(item, "price", source=item_source),
                        series(item, "price", False, source=item_source),
                    )
                else:
                    result[item] = (
                        self._series(
                            records, item, "price", year, requested_period,
                            selected_only=True, source=item_source, record_index=record_index,
                        ),
                        self._series(
                            records, item, "price", year, requested_period,
                            selected_only=False, source=item_source, record_index=record_index,
                        ),
                    )
            portfolio_price_cache[requested_period] = result
            return result

        def portfolio_price_snapshot() -> tuple[list[dict[str, Any]], str | None, list[str], str]:
            """Return one same-period deviation snapshot for C14.

            A cross-category ranking is only comparable when every displayed
            row refers to the same period.  Prefer the latest period with the
            largest number of calculable Z-scores; when several periods have
            the same coverage, prefer a period shared by all available
            categories.  This preserves one-period comparability while still
            allowing a partial category set when releases/frequencies do not
            line up (for example an annual metal series beside monthly energy
            releases).  Products without the selected period remain explicit
            in ``excluded`` instead of silently mixing latest dates.
            """
            def period_key(label: str) -> tuple[int, int]:
                text = str(label)
                quarter = re.match(r"^(\d{4})\.Q([1-4])$", text)
                month = re.match(r"^(\d{4})\.(\d{2})$", text)
                if quarter:
                    return int(quarter.group(1)), int(quarter.group(2)) * 3
                if month:
                    return int(month.group(1)), int(month.group(2))
                return (int(text), 12) if text.isdigit() else (0, 0)

            def finite(value: Any) -> bool:
                try:
                    return value is not None and math.isfinite(float(value))
                except (TypeError, ValueError):
                    return False

            def build_details(
                inputs: dict[str, tuple[dict[str, Any], dict[str, Any]]],
            ) -> tuple[dict[str, dict[str, Any]], list[set[str]]]:
                # The selected dates define the visible comparison window; the
                # full series is used only as the historical baseline for each
                # item's Z-score.
                details: dict[str, dict[str, Any]] = {}
                date_sets: list[set[str]] = []
                for item, (selected_item, full_item) in inputs.items():
                    selected_dates = {str(date) for date in selected_item.get("dates", [])}
                    if not selected_dates:
                        continue
                    stats = _historical_stats(full_item.get("values", []))
                    z_by_date = {
                        str(date): value
                        for date, value in zip(full_item.get("dates", []), stats["z"])
                        if str(date) in selected_dates and finite(value)
                    }
                    _, item_yoy = _changes(
                        selected_item.get("values", []),
                        selected_item.get("dates", []),
                        full_item.get("dates", []),
                        full_item.get("values", []),
                    )
                    yoy_by_date = {
                        str(date): value
                        for date, value in zip(selected_item.get("dates", []), item_yoy)
                        if finite(value)
                    }
                    details[item] = {
                        "selectedDates": selected_dates,
                        "z": z_by_date,
                        "yoy": yoy_by_date,
                    }
                    date_sets.append(selected_dates)
                return details, date_sets

            ranking_period = period
            inputs = portfolio_price_inputs()
            details, date_sets = build_details(inputs)
            # Quarterly and annual views frequently have fewer releases than
            # the same official source has monthly observations. If the
            # monthly cadence yields a larger valid cross-category subset,
            # use that real monthly ranking instead of replacing the whole
            # card with an empty fallback. The selected product's requested
            # cadence remains untouched for the optional detail drill-down.
            if period in {"quarter", "year"}:
                requested_z_categories = sum(1 for detail in details.values() if detail["z"])
                monthly_inputs = portfolio_price_inputs("month")
                monthly_details, monthly_date_sets = build_details(monthly_inputs)
                monthly_z_categories = sum(1 for detail in monthly_details.values() if detail["z"])
                if monthly_z_categories > requested_z_categories:
                    inputs = monthly_inputs
                    details, date_sets = monthly_details, monthly_date_sets
                    ranking_period = "month"

            if not details:
                return [], None, list(ALL_COMMODITIES), ranking_period

            def best_period(field: str) -> str | None:
                coverage: defaultdict[str, int] = defaultdict(int)
                for detail in details.values():
                    for label in detail[field]:
                        coverage[label] += 1
                if not coverage:
                    return None
                max_count = max(coverage.values())
                candidates = {label for label, count in coverage.items() if count == max_count}
                # Preserve the old all-category behavior whenever the
                # complete set is available at the same coverage level.  If
                # no common period exists, the max-coverage candidate is the
                # smallest honest partial snapshot we can render.
                common_dates = set.intersection(*date_sets) if date_sets else set()
                common_candidates = candidates & common_dates
                if common_candidates:
                    candidates = common_candidates
                return max(candidates, key=period_key, default=None)

            # C14 is a Z-score view.  Use the period that can render the most
            # real Z-scores; retain a YoY-only period as metadata fallback so
            # the response still explains which categories had observations
            # when the minimum historical baseline is not met.
            comparison_period = best_period("z")
            if comparison_period is None:
                comparison_period = best_period("yoy")
            if comparison_period is None:
                return [], None, list(ALL_COMMODITIES), ranking_period

            rows: list[dict[str, Any]] = []
            excluded: list[str] = []
            for item in inputs:
                detail = details.get(item)
                z_value = detail.get("z", {}).get(str(comparison_period)) if detail else None
                yoy_value = detail.get("yoy", {}).get(str(comparison_period)) if detail else None
                if not finite(z_value) and not finite(yoy_value):
                    excluded.append(item)
                    continue
                rows.append({
                    "id": item,
                    "name": COMMODITY_LABELS.get(item, item),
                    "yoy": round(float(yoy_value), 4) if finite(yoy_value) else None,
                    "z": round(float(z_value), 4) if finite(z_value) else None,
                    "yoyDate": comparison_period if finite(yoy_value) else None,
                    "zDate": comparison_period if finite(z_value) else None,
                })
            return rows, comparison_period, excluded, ranking_period

        def portfolio_common_monthly_snapshot() -> tuple[list[dict[str, Any]], str | None, list[str]]:
            """Return one comparable YoY ranking month for every commodity.

            C02 is a cross-category ranking, so independently taking each
            product's latest observation makes the bars refer to different
            months.  Use monthly source series, choose their latest common
            month within the selected request window, and exclude a product
            unless both that month and its prior-year month are real values.
            """
            monthly: dict[str, dict[str, Any]] = {}
            for item in ALL_COMMODITIES:
                item_source = metric_source(item, "price")
                monthly[item] = self._series(
                    records,
                    item,
                    "price",
                    year,
                    "month",
                    selected_only=False,
                    source=item_source,
                    record_index=record_index,
                )

            date_sets = [
                {str(date) for date in item.get("dates", []) if re.match(r"^\d{4}\.\d{2}$", str(date))}
                for item in monthly.values()
                if item.get("dates")
            ]
            if not date_sets:
                return [], None, list(ALL_COMMODITIES)
            common = set.intersection(*date_sets)

            def month_key(label: str) -> tuple[int, int]:
                match = re.match(r"^(\d{4})\.(\d{2})$", str(label))
                return (int(match.group(1)), int(match.group(2))) if match else (0, 0)

            # Never rank against a future year relative to the requested
            # dashboard window.  For an incomplete selected year the latest
            # common month available so far is the correct comparable point.
            common = {label for label in common if month_key(label)[0] <= year}
            latest_common = max(common, key=month_key, default=None)
            if latest_common is None:
                return [], None, list(ALL_COMMODITIES)
            target_year, target_month = month_key(latest_common)
            previous_label = f"{target_year - 1}.{target_month:02d}"
            rows: list[dict[str, Any]] = []
            excluded: list[str] = []
            for item, series_item in monthly.items():
                values = {
                    str(date): value
                    for date, value in zip(series_item.get("dates", []), series_item.get("values", []))
                }
                current = values.get(latest_common)
                previous = values.get(previous_label)
                if current is None or previous in (None, 0):
                    excluded.append(item)
                    continue
                yoy = (float(current) / float(previous) - 1) * 100
                rows.append({
                    "id": item,
                    "name": COMMODITY_LABELS.get(item, item),
                    "yoy": round(yoy, 4),
                    "yoyDate": latest_common,
                    "baseDate": previous_label,
                })
            return rows, latest_common, excluded

        mom, yoy = _changes(price["values"], price["dates"], price_full["dates"], price_full["values"])
        charts: dict[str, dict[str, Any]] = {}

        def base(payload: dict[str, Any], *items: dict[str, Any], key: str) -> dict[str, Any]:
            payload["meta"] = self._meta(*items, demo_key=key)
            # Empty scoped groups have no row-level fetched_at to anchor the
            # metadata. Use the service clock instead of wall-clock microtime
            # so indexed and legacy calculation paths produce identical
            # payloads and audit snapshots remain reproducible.
            if not payload["meta"].get("sourceRecordIds"):
                payload["meta"]["retrievedAt"] = _utc_naive(self.now_fn()).isoformat()
            chart_id = key.split(":", 1)[0]
            observed_scopes = sorted({
                observed
                for item in items
                for row in item.get("records", [])
                for observed in [record_scope(row)]
                if observed
            })
            payload["meta"].update({
                "requestedCommodity": commodity,
                "requestedYear": OVERVIEW_YEAR_VALUE if overview else year,
                "requestedPeriod": period,
                "isOverview": overview,
                "selectedScope": scope or default_scope_for_chart(chart_id, commodity),
                "availableScopes": observed_scopes,
                "scopeApplied": bool(scope),
                "timeBasis": payload["meta"].get("effectiveFrequency") or payload["meta"].get("frequency"),
                "comparability": payload["meta"].get("comparability", None),
                "modelVersion": payload["meta"].get("modelVersion"),
                "modelStatus": payload["meta"].get("modelStatus"),
                "sampleCount": payload["meta"].get("sampleCount"),
                "confidenceInterval": payload["meta"].get("confidenceInterval"),
                "acceptedGaps": payload["meta"].get("acceptedGaps", []),
            })
            marketing_years = sorted({
                label
                for item in items
                for label in item.get("marketing_years", [])
                if label
            })
            if marketing_years:
                payload["meta"].update({
                    "timeBasis": "marketing_year",
                    "marketingYears": marketing_years,
                    "marketingYearLabelFormat": "MY YYYY/YY",
                    "noCalendarInterpolation": True,
                })
            payload["meta"]["recommendedAlternative"] = RECOMMENDED_ALTERNATIVES.get(chart_id)
            metric_coverage: dict[str, dict[str, Any]] = {}
            for item in items:
                metric = str(item.get("metric") or "").strip()
                if not metric:
                    continue
                metric_key = f"{item.get('commodity') or commodity}.{metric}"
                metric_coverage[metric_key] = {
                    "coverage": "demo" if item.get("is_demo") else "unavailable" if item.get("unavailable") else "frequencyMismatch" if item.get("frequency_mismatch") else "available",
                    "frequency": (
                        "annual" if any(self._row_frequency(row) in {"annual", "yearly", "year"} for row in item.get("records", []))
                        else "quarterly" if any(self._row_frequency(row) in {"quarterly", "quarter"} for row in item.get("records", []))
                        else "monthly" if item.get("records") else None
                    ),
                    "latestAvailableDate": max((str(row.get("period"))[:10] for row in item.get("records", []) if row.get("period")), default=None),
                    "tradeMeasure": item.get("tradeMeasure"),
                }
            if metric_coverage:
                payload["meta"]["metricCoverage"] = metric_coverage
            chart_inputs[key.split(":", 1)[0]] = tuple(items)
            return payload

        if "C01" in requested:
            charts["C01"] = base({"dates": price["dates"], "values": price["values"], "ma": price_stats["ma"], "upper": price_stats["upper"], "lower": price_stats["lower"], "unit": price["unit"]}, price, key=f"C01:{commodity}:{year}:{period}")
            charts["C01"]["meta"].update({
                "benchmark": "World Bank crude average" if commodity == "crude_oil" else "US Henry Hub" if commodity == "natural_gas" else None,
                "methodology": "World Bank crude average（国际原油基准）" if commodity == "crude_oil" else "EIA 美国 Henry Hub 口径" if commodity == "natural_gas" else charts["C01"]["meta"].get("methodology"),
            })
        if "C02" in requested:
            category_rows, comparison_month, excluded_categories = portfolio_common_monthly_snapshot()
            portfolio_full_items = tuple(
                full for _selected, full in portfolio_price_inputs().values()
                if full.get("dates")
            )
            charts["C02"] = base({"dates": price["dates"], "values": price["values"], "mom": mom, "yoy": yoy, "categoryRows": category_rows, "unit": "%"}, *portfolio_full_items, key=f"C02:{commodity}:{year}:{period}")
            charts["C02"]["meta"].update({
                "displayTitle": "全品类同比排名",
                "methodology": "全品类统一使用最新共同月份及上年同期计算同比；缺少任一对比月的品类不参与排名",
                "comparisonMonth": comparison_month,
                "effectiveDataPeriod": comparison_month,
                "excludedCategories": excluded_categories,
                "selectedCommodity": commodity,
            })
            comparison_year = int(str(comparison_month)[:4]) if comparison_month else None
            if comparison_year is not None and comparison_year < year:
                charts["C02"]["meta"].update({
                    "coverage": "snapshotFallback",
                    "snapshotYear": comparison_year,
                    "latestAvailableDate": f"{str(comparison_month).replace('.', '-')}-01",
                    "fallbackReason": "所选年份缺少全品类共同月份，展示最近真实共同月份",
                })
        if "C04" in requested:
            anomaly_dates = price.get("dates", [])
            selected_z = historical_price_field("z")
            charts["C04"] = base({"dates": anomaly_dates, "z": selected_z, "selectedZ": selected_z, "unit": "Z-score"}, price, key=f"C04:{commodity}:{year}:{period}")
            charts["C04"]["meta"].update({
                "displayTitle": "价格异常 Z 值",
                "methodology": "所选商品价格相对前 24 个月（排除当期）滚动基线计算 Z 值；最少 12 个样本；|Z|≥2 标记为异常",
                "method": {"window": 24, "minSamples": 12, "threshold": 2, "excludeCurrent": True, "ddof": 1},
                "selectedCommodity": commodity,
                "selectedFocusAvailable": any(value is not None for value in selected_z),
            })

        imports = series(commodity, "imports", source=trade_source)
        exports = series(commodity, "exports", source=trade_source)
        balance_source = self._preferred_source(
            records,
            commodity,
            {"supply", "demand", "inventory"},
            ("usgs_mcs", "usgs", "eia", "jodi", "usda_psd", "usda_ers", "fao"),
            year,
            period,
            record_index,
        )
        supply = series(commodity, "supply", source=balance_source or metric_source(commodity, "supply"))
        demand = series(commodity, "demand", source=balance_source or metric_source(commodity, "demand"))
        inventory = series(commodity, "inventory", source=balance_source or metric_source(commodity, "inventory"))
        imports_full = series(commodity, "imports", False, source=trade_source)
        supply_full = series(commodity, "supply", False, source=balance_source or metric_source(commodity, "supply"))
        demand_full = series(commodity, "demand", False, source=balance_source or metric_source(commodity, "demand"))
        inventory_full = series(commodity, "inventory", False, source=balance_source or metric_source(commodity, "inventory"))
        exports_full = series(commodity, "exports", False, source=trade_source)
        if "C05" in requested:
            dates, imp, exp = self._align_values(imports, exports)
            charts["C05"] = base({"dates": dates, "imports": imp, "exports": exp, "net": [round(a - b, 4) for a, b in zip(imp, exp)], "unit": imports["unit"] or exports["unit"] or "", "tradeMeasure": imports.get("tradeMeasure") or exports.get("tradeMeasure")}, imports, exports, key=f"C05:{commodity}:{year}:{period}")
        if "C06" in requested:
            dates, aligned = self._align_many(supply, demand, inventory)
            sup, dem, stock = aligned if len(aligned) == 3 else ([], [], [])
            coherence_issues = _series_coherence_issues(supply, demand, inventory)
            if coherence_issues:
                # Do not draw a plausible-looking balance from incompatible
                # geographic scopes. Keep the payload shape and explain why
                # the visual is unavailable instead of coercing one scope to
                # another or filling the series with zeroes.
                dates, sup, dem, stock = [], [], [], []
            flow_unit = supply.get("unit") or demand.get("unit") or ""
            inventory_unit = inventory.get("unit") if inventory.get("records") else ""
            latest_stock = stock[-1] if stock else None
            inventory_baseline_min_samples = 24 if period == "month" else 8 if period == "quarter" else 4
            inventory_percentiles = _prior_percentile_series(
                [
                    float(value) if value is not None and math.isfinite(float(value)) else None
                    for value in inventory_full.get("values", [])
                ],
                min_samples=inventory_baseline_min_samples,
            )
            inventory_percentile_by_date = {
                str(date): value
                for date, value in zip(inventory_full.get("dates", []), inventory_percentiles)
            }
            latest_inventory_date = str(dates[-1]) if dates else None
            inventory_percentile = inventory_percentile_by_date.get(latest_inventory_date) if latest_inventory_date else None
            def history_mean(item: dict[str, Any]) -> float | None:
                values = [float(value) for value in item.get("values", []) if value is not None and math.isfinite(float(value))]
                return round(sum(values) / len(values), 4) if values else None
            charts["C06"] = base({
                "dates": dates,
                "supply": sup,
                "demand": dem,
                "stock": stock,
                "supplyReference": history_mean(supply_full),
                "demandReference": history_mean(demand_full),
                "inventoryPercentile": inventory_percentile,
                "latestGap": round(sup[-1] - dem[-1], 4) if sup and dem else None,
                "unit": flow_unit,
                "flowUnit": flow_unit,
                "inventoryUnit": inventory_unit,
            }, supply, demand, inventory, key=f"C06:{commodity}:{year}:{period}")
            charts["C06"]["meta"].update({
                "displayTitle": "供需平衡与库存水位",
                "methodology": "供给与需求按同一流量单位计算供给盈余/短缺（供给−需求，正值为盈余、负值为短缺）；库存保留其存量单位，仅以历史百分位展示，不与供需流量直接相加或相减",
                "method": {
                    "flowUnit": flow_unit,
                    "inventoryUnit": inventory_unit,
                    "balanceFormula": "supply_minus_demand",
                    "positiveBalance": "supply_surplus",
                    "negativeBalance": "supply_shortage",
                    "inventoryComparison": "historical_percentile",
                    "inventoryPercentileBaseline": "prior_same_frequency",
                    "inventoryPercentileMinSamples": inventory_baseline_min_samples,
                    "excludeCurrent": True,
                },
                "modelVersion": "c06-scope-balance-v2",
                "modelStatus": "descriptive",
                "sampleCount": len([value for value in inventory_full.get("values", []) if value is not None]),
                "confidenceInterval": None,
                "backtestReportRef": "output/model_backtest_report.json",
            })
            if coherence_issues:
                charts["C06"]["meta"].update({
                    "qualityStatus": "invalid",
                    "qualityIssues": _merge_quality_issues(charts["C06"]["meta"].get("qualityIssues", []), coherence_issues),
                    "coverage": "unavailable",
                    "geoScopeWarning": "供应、需求、库存的来源、地域或频率不一致，或供需流量单位/库存单位内部不一致；已停止混合展示",
                })

        if "C07" in requested or "C09" in requested or "C13" in requested:
            trade_flow = self._trade_flow_data(
                records,
                commodity,
                year,
                period,
                source=trade_flow_source,
                trade_measure=trade_flow_measure,
                record_index=record_index,
                overview=overview,
            )
            trade_series = series(commodity, "trade_flow", source=trade_flow_source)
            usage_series = series(commodity, "usage", source=metric_source(commodity, "usage"))
            trade_dates = trade_series["dates"] if trade_flow["series"] else []
            def effective_frequency(item: dict[str, Any]) -> str | None:
                frequencies = {
                    str((row.get("raw_metadata") or {}).get("frequency") or "").lower()
                    for row in item.get("records", [])
                }
                if frequencies & {"annual", "yearly", "year"} or item.get("frequency_mismatch"):
                    return "annual"
                if frequencies & {"quarterly", "quarter"}:
                    return "quarterly"
                return "monthly" if item.get("records") else None
            if "C07" in requested:
                charts["C07"] = base({
                    "dates": trade_dates,
                    "summaryRows": trade_flow["summaryRows"],
                    "importRows": trade_flow["importRows"],
                    "exportRows": trade_flow["exportRows"],
                    "tradeMeasure": trade_flow.get("tradeMeasure"),
                    "unit": trade_flow["unit"] if trade_flow["summaryRows"] else "%",
                }, trade_series, key=f"C07:{commodity}:{year}:{period}")
                charts["C07"]["meta"].update({
                    "granularity": trade_flow["granularity"],
                    "displayTitle": trade_flow["displayTitles"]["C07"],
                })
            if "C09" in requested:
                # C09 has two independent sections.  On the default homepage
                # request, trade is the China scope while PSD/ERS usage keeps
                # its declared global (crop) or US (energy/metal) scope.  An
                # explicit scope applies to both sections.  Build the two
                # contexts separately so a partner label in a trade row can
                # never be mistaken for the usage geography.
                c09_trade_flow = trade_flow
                c09_trade_series = trade_series
                c09_usage_series = usage_series
                c09_trade_scope = scope or "China"
                c09_usage_scope = scope or ("global" if commodity in CROP_COMMODITIES else "US")
                c09_trade_unknown = c09_usage_unknown = 0
                if scope is None:
                    trade_scope_records, c09_trade_unknown = filter_records_by_scope(
                        [row for row in records if row.get("metric_type") in {"trade_flow", "imports", "exports"}],
                        c09_trade_scope,
                    )
                    usage_scope_records, c09_usage_unknown = filter_records_by_scope(
                        [row for row in records if row.get("metric_type") == "usage"],
                        c09_usage_scope,
                    )
                    trade_scope_index = _DashboardRecordIndex(trade_scope_records)
                    usage_scope_index = _DashboardRecordIndex(usage_scope_records)
                    c09_trade_flow_candidates = tuple(
                        source for source in ("customs_cn", "comtrade", "eia", "jodi")
                        if self._trade_source_is_complete(records, commodity, source, trade_scope_index)
                    )
                    c09_trade_flow_source = self._preferred_source(
                        trade_scope_records,
                        commodity,
                        {"trade_flow"},
                        c09_trade_flow_candidates,
                        year,
                        period,
                        trade_scope_index,
                    )
                    c09_trade_flow_measure = self._preferred_trade_measure(
                        trade_scope_records,
                        commodity,
                        {"trade_flow"},
                        c09_trade_flow_source,
                        year,
                        period,
                        trade_scope_index,
                    )
                    c09_trade_flow = self._trade_flow_data(
                        trade_scope_records,
                        commodity,
                        year,
                        period,
                        source=c09_trade_flow_source,
                        trade_measure=c09_trade_flow_measure,
                        record_index=trade_scope_index,
                        overview=overview,
                    )
                    c09_trade_series = self._series(
                        trade_scope_records,
                        commodity,
                        "trade_flow",
                        year,
                        period,
                        selected_only=not overview,
                        source=c09_trade_flow_source,
                        trade_measure=c09_trade_flow_measure,
                        record_index=trade_scope_index,
                    )
                    usage_rule = source_rule(commodity, "usage")
                    usage_candidates = tuple(
                        value for value in [usage_rule.get("source"), *(usage_rule.get("fallback") or [])]
                        if value
                    )
                    c09_usage_source = self._preferred_source(
                        usage_scope_records,
                        commodity,
                        {"usage"},
                        usage_candidates,
                        year,
                        period,
                        usage_scope_index,
                    ) if usage_candidates else None
                    c09_usage_series = self._series(
                        usage_scope_records,
                        commodity,
                        "usage",
                        year,
                        period,
                        selected_only=not overview,
                        source=c09_usage_source,
                        record_index=usage_scope_index,
                    )
                c09_trade_available = bool(c09_trade_flow["tradeParts"] or c09_trade_flow["importRows"] or c09_trade_flow["exportRows"])
                c09_usage_breakdown_available = c09_trade_flow.get("usageBreakdownAvailable", True) is not False
                c09_usage_breakdown_reason = c09_trade_flow.get("usageBreakdownReason")
                c09_usage_available = bool(c09_trade_flow["usageParts"]) and c09_usage_breakdown_available
                # Usage proportions are computed inside _trade_flow_data, so
                # the independent usage series is the source/time metadata
                # while the local flow object supplies the category rows.
                if scope is None:
                    c09_usage_flow = self._trade_flow_data(
                        usage_scope_records,
                        commodity,
                        year,
                        period,
                        source=None,
                        trade_measure=None,
                        record_index=usage_scope_index,
                        overview=overview,
                    )
                    c09_trade_flow["usageParts"] = c09_usage_flow["usageParts"]
                    c09_trade_flow["sectionYears"]["usage"] = c09_usage_flow["sectionYears"]["usage"]
                    c09_trade_flow["sectionDates"]["usage"] = c09_usage_flow["sectionDates"]["usage"]
                    c09_trade_flow["sectionGeoScopes"]["usage"] = c09_usage_scope
                    c09_trade_flow["usageBreakdownAvailable"] = c09_usage_flow.get("usageBreakdownAvailable", True)
                    c09_trade_flow["usageBreakdownReason"] = c09_usage_flow.get("usageBreakdownReason")
                    c09_usage_breakdown_available = c09_trade_flow.get("usageBreakdownAvailable", True) is not False
                    c09_usage_breakdown_reason = c09_trade_flow.get("usageBreakdownReason")
                    c09_usage_available = bool(c09_trade_flow["usageParts"]) and c09_usage_breakdown_available
                c09_trade_flow["sectionGeoScopes"]["trade"] = c09_trade_scope if c09_trade_available else None
                trade_available = c09_trade_available
                usage_available = c09_usage_available
                trade_coverage = "frequencyFallback" if trade_available and c09_trade_series.get("frequency_mismatch") else "available" if trade_available else "frequencyMismatch" if c09_trade_series.get("frequency_mismatch") else "unavailable"
                usage_coverage = "frequencyFallback" if usage_available and c09_usage_series.get("frequency_mismatch") else "available" if usage_available else "frequencyMismatch" if c09_usage_series.get("frequency_mismatch") else "unavailable"
                if trade_available and usage_available:
                    c09_title = c09_trade_flow["displayTitles"]["C09"]
                elif trade_available:
                    c09_title = "进出口结构" if c09_trade_flow["tradeParts"] else "贸易结构"
                elif usage_available:
                    c09_title = "用途结构"
                else:
                    c09_title = "贸易 / 用途结构"
                c09_items = tuple(
                    item for available, item in (
                        (trade_available, c09_trade_series),
                        (usage_available, c09_usage_series),
                    )
                    if available
                ) or (c09_trade_series, c09_usage_series)
                charts["C09"] = base({
                    "dates": sorted(set([*c09_trade_series.get("dates", []), *c09_usage_series.get("dates", [])])),
                    "tradeParts": c09_trade_flow["tradeParts"],
                    "importRows": c09_trade_flow["importRows"][:8],
                    "exportRows": c09_trade_flow["exportRows"][:8],
                    "usageParts": c09_trade_flow["usageParts"],
                    "usageBreakdownAvailable": c09_usage_breakdown_available,
                    "usageBreakdownReason": c09_usage_breakdown_reason,
                    "unit": "%",
                    "sectionCoverage": {
                        "trade": {"available": trade_available, "coverage": trade_coverage, "effectiveFrequency": effective_frequency(c09_trade_series) if trade_available else None, "snapshotYear": c09_trade_flow["sectionYears"]["trade"], "latestAvailableDate": c09_trade_flow["sectionDates"]["trade"], "geoScope": c09_trade_flow["sectionGeoScopes"]["trade"], "tradeMeasure": c09_trade_flow.get("tradeMeasure")},
                        "usage": {"available": usage_available, "breakdownAvailable": c09_usage_breakdown_available, "breakdownReason": c09_usage_breakdown_reason, "coverage": usage_coverage, "effectiveFrequency": effective_frequency(c09_usage_series) if usage_available else None, "snapshotYear": c09_trade_flow["sectionYears"]["usage"], "latestAvailableDate": c09_trade_flow["sectionDates"]["usage"], "geoScope": c09_trade_flow["sectionGeoScopes"]["usage"]},
                    },
                }, *c09_items, key=f"C09:{commodity}:{year}:{period}")
                charts["C09"]["meta"]["sectionCoverage"] = charts["C09"].get("sectionCoverage", charts["C09"]["meta"].get("sectionCoverage", {}))
                charts["C09"]["meta"].update({
                    "granularity": trade_flow["granularity"] if trade_available else "usage",
                    "displayTitle": c09_title,
                    "usageBreakdownAvailable": c09_usage_breakdown_available,
                    "usageBreakdownReason": c09_usage_breakdown_reason,
                    "selectedScope": scope or "independent_sections",
                    "scopeApplied": bool(scope),
                    "comparability": {
                        "comparable": bool(
                            trade_available and usage_available
                            and charts["C09"]["sectionCoverage"]["trade"].get("effectiveFrequency") == charts["C09"]["sectionCoverage"]["usage"].get("effectiveFrequency")
                            and charts["C09"]["sectionCoverage"]["trade"].get("snapshotYear") == charts["C09"]["sectionCoverage"]["usage"].get("snapshotYear")
                            and charts["C09"]["sectionCoverage"]["trade"].get("geoScope") == charts["C09"]["sectionCoverage"]["usage"].get("geoScope")
                        ),
                        "canAggregate": False,
                        "comparisonMode": "independent_sections",
                        "note": "贸易与用途按各自来源、频率、年份和地域范围分别展示；不作跨段总量比较",
                    },
                    "sectionScopes": {"trade": c09_trade_scope, "usage": c09_usage_scope},
                    "scopeWarnings": {
                        "tradeUnknownRows": c09_trade_unknown,
                        "usageUnknownRows": c09_usage_unknown,
                    },
                })
                missing_sections = []
                for name, section in charts["C09"]["sectionCoverage"].items():
                    if section.get("available"):
                        continue
                    if name == "usage" and section.get("breakdownAvailable") is False:
                        missing_sections.append("usage_breakdown")
                    else:
                        missing_sections.append("trade_flow" if name == "trade" else name)
                if missing_sections:
                    charts["C09"]["meta"].update({
                        "coverage": "partial",
                        "missingMetrics": missing_sections,
                        "isPartial": True,
                    })
            if "C13" in requested:
                charts["C13"] = base({
                    "nodes": trade_flow["nodes"],
                    "links": trade_flow["links"],
                    "tradeMeasure": trade_flow.get("tradeMeasure"),
                    "unit": trade_flow["unit"] or trade_series["unit"] or "",
                    "topN": trade_flow.get("topN", 6),
                    "otherIncluded": trade_flow.get("otherIncluded", {"imports": False, "exports": False}),
                    "directionTotals": trade_flow.get("directionTotals", {"imports": 0, "exports": 0}),
                    "centerImbalanceNote": trade_flow.get("centerImbalanceNote"),
                    "truncationMode": "independentTopN",
                }, trade_series, key=f"C13:{commodity}:{year}:{period}")
                charts["C13"]["meta"].update({
                    "granularity": trade_flow["granularity"],
                    "displayTitle": trade_flow["displayTitles"]["C13"],
                    "truncationMode": "independentTopN",
                    "topNConservation": False,
                    "methodologyNote": "进口、出口分别取 Top6 并保留其他；独立 TopN 不保证中心两侧守恒",
                })

        if "C10" in requested:
            dates, aligned = self._align_many(price, imports, exports)
            prices, imp, exp = aligned if len(aligned) == 3 else ([], [], [])
            net = [round(imp[index] - exp[index], 4) for index in range(len(dates))]
            trade_amount = [round(imp[index] + exp[index], 4) for index in range(len(dates))]
            trade_change = [None] + [round((trade_amount[index] / trade_amount[index - 1] - 1) * 100, 4) if trade_amount[index - 1] else None for index in range(1, len(dates))]
            price_change = [None] + [round((prices[index] / prices[index - 1] - 1) * 100, 4) if prices[index - 1] else None for index in range(1, len(dates))]
            valid_changes = [(left, right) for left, right in zip(trade_change, price_change) if left is not None and right is not None]
            relation = _correlation_diagnostics(
                [item[0] for item in valid_changes],
                [item[1] for item in valid_changes],
                max_lag=3,
                seed=101,
            )
            if relation["status"] == "computed":
                slope, intercept = self._regression(
                    [item[0] for item in valid_changes],
                    [item[1] for item in valid_changes],
                )
            else:
                slope, intercept = None, None
            points = [
                [trade_change[index], price_change[index], trade_amount[index], dates[index]]
                for index in range(len(dates))
                if trade_change[index] is not None and price_change[index] is not None
            ]
            trade_measure = imports.get("tradeMeasure") or exports.get("tradeMeasure")
            trade_measure_label = {"value": "贸易金额", "quantity": "贸易数量"}.get(trade_measure, "贸易规模")
            charts["C10"] = base({
                "dates": dates,
                "values": prices,
                "netImport": net,
                "tradeAmount": trade_amount,
                "tradeChange": trade_change,
                "priceChange": price_change,
                "points": points,
                "correlation": relation["correlation"],
                "pearsonCorrelation": relation["pearson"],
                "spearmanCorrelation": relation["spearman"],
                "lag": relation["lag"],
                "lagResults": relation["multiLag"],
                "pValue": relation["pValue"],
                "confidenceInterval": relation["confidenceInterval"],
                "sampleCount": relation["sampleCount"],
                "slope": slope,
                "intercept": intercept,
                "unit": price["unit"],
                "tradeUnit": imports["unit"] or exports["unit"] or "",
                "tradeMeasure": imports.get("tradeMeasure") or exports.get("tradeMeasure"),
            }, price, imports, exports, key=f"C10:{commodity}:{year}:{period}")
            charts["C10"]["meta"].update({
                "displayTitle": "贸易—价格气泡联动",
                "methodology": f"横轴{trade_measure_label}变化，纵轴价格变化，气泡面积表示{trade_measure_label}；仅用双方共同真实变化样本；相关不代表因果",
                "method": {
                    "input": "first_difference_or_percent_change",
                    "minSamples": 12,
                    "maxLag": 3,
                    "correction": "Bonferroni",
                    "confidenceInterval": "moving_block_bootstrap_95",
                    "causality": False,
                },
                "modelVersion": "c10-change-correlation-v1",
                "modelStatus": "descriptive",
                "sampleCount": relation["sampleCount"],
                "confidenceInterval": relation["confidenceInterval"],
                "lagResults": relation["multiLag"],
                "comparability": {
                    "comparable": relation["status"] == "computed",
                    "canAggregate": False,
                    "comparisonMode": "cross_market_relationship",
                    "inputScopes": {
                        "price": sorted({record_scope(row) for row in price.get("records", []) if record_scope(row)}),
                        "trade": sorted({record_scope(row) for row in (*imports.get("records", []), *exports.get("records", [])) if record_scope(row)}),
                    },
                    "inputFrequencies": {
                        "price": sorted({str((row.get("raw_metadata") or {}).get("frequency") or "") for row in price.get("records", []) if (row.get("raw_metadata") or {}).get("frequency")}),
                        "trade": sorted({str((row.get("raw_metadata") or {}).get("frequency") or "") for row in (*imports.get("records", []), *exports.get("records", [])) if (row.get("raw_metadata") or {}).get("frequency")}),
                    },
                    "note": "价格与贸易保留各自地域、来源和单位标签；只做共同真实变化关系检验，不做跨市场加减或总量合并",
                },
                "backtestReportRef": "output/model_backtest_report.json",
            })
            if relation["status"] != "computed":
                charts["C10"]["meta"].update({
                    "qualityStatus": "warning",
                    "qualityIssues": _merge_quality_issues(charts["C10"]["meta"].get("qualityIssues", []), [{
                        "code": "INSUFFICIENT_SAMPLE" if relation["sampleCount"] < 12 else "ZERO_VARIANCE",
                        "severity": "warning",
                        "message": f"共同真实变化样本 {relation['sampleCount']} 个，至少需要 12 个且双方方差非零",
                        "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                    "acceptedGaps": [{
                        "code": "C10_RELATION_NOT_COMPUTED",
                        "reason": "样本不足或变化序列方差为零",
                        "sampleCount": relation["sampleCount"],
                    }],
                })

        if "C11" in requested:
            risk_source: str | None = None
            # The six dimensions retain their own official source contracts:
            # prices, stocks and trade can be released by different providers.
            # The dimensions are therefore not forced into one provider or
            # frequency.  Each dimension selects its previous observation
            # within its own metric series; no unrelated metrics are mixed
            # into an artificial provider scope.
            risk_price, risk_inventory, risk_imports = price, inventory, imports
            risk_price_full = series(commodity, "price", False, source=risk_source) if risk_source else price_full
            risk_inventory_full = series(commodity, "inventory", False, source=risk_source) if risk_source else inventory_full
            risk_imports_full = series(commodity, "imports", False, source=risk_source) if risk_source else imports_full
            risk_exports = series(commodity, "exports", source=risk_source) if risk_source else exports
            risk_exports_full = series(commodity, "exports", False, source=risk_source) if risk_source else exports_full
            selected_import_sources = {str(row.get("source") or "").lower() for row in risk_imports.get("records", []) if row.get("source")}
            risk_partner_records = [
                row for row in records
                if row.get("sub_category") == commodity
                and row.get("metric_type") in {"imports", "trade_flow"}
                and (str(row.get("source") or "").lower() in selected_import_sources if selected_import_sources else True)
            ]
            risk_values, state_values, previous, indicators, dimension_details = self._risk_dimensions(
                risk_price,
                risk_inventory,
                risk_imports,
                price_full=risk_price_full,
                inventory_full=risk_inventory_full,
                imports_full=risk_imports_full,
                exports=risk_exports,
                exports_full=risk_exports_full,
                import_partner_records=risk_partner_records,
                min_samples=12 if period == "month" else 8 if period == "quarter" else 4,
            )
            available_dimensions = sum(value is not None for value in risk_values)
            charts["C11"] = base({"values": risk_price["values"], "indicators": indicators, "riskValues": risk_values, "stateValues": state_values, "previous": previous, "dimensionDetails": dimension_details, "availableDimensions": available_dimensions, "scoreVersion": "risk-v2", "unit": "指数"}, risk_price, risk_inventory, risk_imports, key=f"C11:{commodity}:{year}:{period}")
            charts["C11"]["meta"].update({
                "scoreVersion": "risk-v2",
                "methodology": "六维风险分别使用对应指标的真实历史观测独立复算；每个维度的上期取同一指标的真实上一观测，不使用合成值；各维度可能来自不同官方来源或频率",
                "crossDimensionComparable": False,
                "scopeDimensionsOnly": True,
                "radarMinDimensions": 3,
                "dimensionDetails": dimension_details,
                "minSamples": 12 if period == "month" else 8 if period == "quarter" else 4,
                "visualForm": "metricCards" if available_dimensions < 3 else "radar",
                "modelVersion": "c11-scope-risk-v2",
                "modelStatus": "descriptive",
                "sampleCount": max((int(item.get("sampleCount") or 0) for item in dimension_details), default=0),
                "confidenceInterval": None,
                "comparability": {
                    "comparable": False,
                    "canAggregate": False,
                    "comparisonMode": "same_scope_dimensions_only",
                    "inputScopes": {
                        name: sorted({record_scope(row) for row in item.get("records", []) if record_scope(row)})
                        for name, item in (("price", risk_price), ("inventory", risk_inventory), ("imports", risk_imports), ("exports", risk_exports))
                    },
                    "note": "雷达/指标卡只在同一地域口径内展示维度；不同来源频率不做跨口径合计",
                },
                "backtestReportRef": "output/model_backtest_report.json",
            })
            if available_dimensions < 6:
                retain_real_snapshot = period == "year" and any(
                    value is not None for value in risk_price.get("values", [])
                )
                # C11 has a truthful partial-render path: one or two real
                # dimensions are shown as metric cards, and three or more as
                # a radar.  Only a vector with no calculable dimension is a
                # hard quality failure; treating 2/6 as invalid used to clear
                # the real values before the frontend could render them.
                has_enough_for_warning = available_dimensions > 0 or retain_real_snapshot
                charts["C11"]["meta"].update({
                    "qualityStatus": "warning" if has_enough_for_warning else "invalid",
                    "qualityIssues": _merge_quality_issues(charts["C11"]["meta"].get("qualityIssues", []), [{
                        "code": "INSUFFICIENT_BASELINE",
                        "severity": "warning" if has_enough_for_warning else "error",
                        "message": f"仅 {available_dimensions}/6 个风险维度具备足够真实历史样本",
                        "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                    "missingDimensions": [item["name"] for item in dimension_details if item.get("current") is None],
                })

        if "C12" in requested:
            portfolio_inputs = portfolio_price_inputs()
            # C12's fixed base and contributions are defined on the complete
            # monthly price history.  ``portfolio_price_inputs`` follows the
            # page cadence for ordinary chart metadata, so explicitly load a
            # monthly full series here when the page asks for quarter/year.
            portfolio_full = {
                item: self._series(
                    records,
                    item,
                    "price",
                    year,
                    "month",
                    selected_only=False,
                    source=metric_source(item, "price"),
                    record_index=record_index,
                )
                for item in ALL_COMMODITIES
            }
            portfolio_dates = sorted({
                str(date)
                for item in portfolio_full.values()
                for date in item.get("dates", [])
            })
            full_dates, full_aligned = self._align_portfolio(portfolio_full, portfolio_dates)
            full_contributions = self._portfolio_contributions(full_aligned, full_dates)
            portfolio_sensitivity = self._portfolio_sensitivity(full_aligned, full_dates, full_contributions)
            selected_dates = full_dates if overview else [date for date in full_dates if str(date).startswith(f"{year}.")]
            full_index = {date: value for date, value in zip(full_dates, full_contributions.get("index", []))}
            full_groups = {
                group: {date: value for date, value in zip(full_dates, values)}
                for group, values in full_contributions.items()
                if group != "index"
            }
            # The calculation is always monthly so the fixed 2020-01 base is
            # independent of the request window.  A quarterly/annual page
            # still needs a useful cadence, however: take the last available
            # month in each requested quarter/year as the period-end index.
            # This avoids relabelling a monthly observation as Q1/annual and
            # keeps every displayed contribution arithmetically tied to the
            # displayed index (100 + the three group contributions).
            def c12_period_key(label: str) -> tuple[int, int, int] | None:
                text = str(label)
                monthly_match = re.match(r"^(\d{4})\.(\d{2})$", text)
                if monthly_match:
                    item_year = int(monthly_match.group(1))
                    item_month = int(monthly_match.group(2))
                    if period == "month":
                        return item_year, item_month, item_month
                    if period == "quarter":
                        quarter = (item_month - 1) // 3 + 1
                        return item_year, quarter, item_month
                    return item_year, 1, item_month
                return None

            if period == "month":
                dates = selected_dates
                selected_months = set(dates)
                representative_dates = {
                    date: date for date in full_dates if date in selected_months
                }
            else:
                grouped_period_end: dict[tuple[int, int], str] = {}
                for date in full_dates:
                    key = c12_period_key(date)
                    if key is None:
                        continue
                    item_year, item_period, _item_month = key
                    if period == "quarter" and not overview and item_year != year:
                        continue
                    if period == "year" and not (chart_history_start_year() <= item_year <= year):
                        continue
                    grouped_period_end[(item_year, item_period)] = date
                if period == "quarter":
                    dates = [
                        f"{item_year}.Q{item_period}"
                        for item_year, item_period in sorted(grouped_period_end)
                    ] if overview else [
                        f"{year}.Q{quarter}" for quarter in range(1, 5) if (year, quarter) in grouped_period_end
                    ]
                else:
                    dates = [str(item_year) for item_year in range(chart_history_start_year(), year + 1) if (item_year, 1) in grouped_period_end]
                representative_dates = {
                    label: grouped_period_end[(int(label[:4]), int(label[-1])) if period == "quarter" else (int(label), 1)]
                    for label in dates
                }

            index_values = [full_index.get(representative_dates.get(date, date)) for date in dates]
            contributions = {
                group: [mapping.get(representative_dates.get(date, date)) for date in dates]
                for group, mapping in full_groups.items()
            }
            contributions["index"] = index_values
            selected_full = portfolio_full.get(commodity, {})
            selected_value_by_date = {
                str(date): value
                for date, value in zip(selected_full.get("dates", []), selected_full.get("values", []))
            }
            selected_base = selected_value_by_date.get("2020.01")
            selected_commodity_index = [
                round(float(selected_value_by_date[representative_dates.get(date, date)]) / float(selected_base) * 100, 4)
                if selected_base not in (None, 0) and selected_value_by_date.get(representative_dates.get(date, date)) is not None
                else None
                for date in dates
            ]
            charts["C12"] = base({"dates": dates, "values": index_values, "index": index_values, "selectedCommodityIndex": selected_commodity_index, "energyContribution": contributions["energy"], "metalsContribution": contributions["metals"], "agricultureContribution": contributions["agriculture"], "unit": "基期=100"}, *(selected for selected, _full in portfolio_inputs.values()), key=f"C12:{commodity}:{year}:{period}")
            charts["C12"]["meta"].update({
                "methodology": "价格监测指数与所选商品定基指数联动展示；贡献 = 组内等权相对固定基期变化 × 政策组权重；固定基期=2020-01，不随查询窗口变化；不代表经济价值或总产值",
                "method": {"weights": {"energy": 0.46, "metals": 0.29, "agriculture": 0.25}, "weightsStatus": "policy_parameter", "base": "2020-01", "baseValue": 100, "formula": "weight × (value / value_2020-01 - 1); 实际组项 = group_weight × mean(value / value_2020-01 - 1) × 100", "sensitivity": portfolio_sensitivity},
                "modelScope": "混合模型：能源采用 EIA 美国能源口径；金属和农产品采用 World Bank 国际价格基准",
                "modelVersion": "c12-price-monitor-v1",
                "modelStatus": "provisional",
                "weightsArePolicyParameters": True,
                "sensitivity": portfolio_sensitivity,
                "sampleCount": len(full_dates),
                "confidenceInterval": None,
                "parameterState": "policy_parameters_unreviewed",
                "backtest": {
                    "status": "not_run",
                    "reportRef": "output/model_backtest_report.json",
                    "reason": "价格监测指数没有正式经济价值权重依据；等权、留一项和权重扰动仅作敏感性输出",
                },
                "backtestReportRef": "output/model_backtest_report.json",
                "selectedCommodity": commodity,
                "selectedFocusAvailable": any(value is not None for value in selected_commodity_index),
            })
            baseline_index = full_dates.index("2020.01") if "2020.01" in full_dates else None
            if baseline_index is None or any(
                baseline_index >= len(full_contributions.get(group, []))
                or full_contributions.get(group, [None])[baseline_index] is None
                for group in ("energy", "metals", "agriculture")
            ):
                charts["C12"]["meta"].update({
                    "qualityStatus": "invalid",
                    "qualityIssues": _merge_quality_issues(charts["C12"]["meta"].get("qualityIssues", []), [{
                        "code": "INSUFFICIENT_BASELINE", "severity": "error", "message": "至少一个品类缺少 2020-01 固定基期", "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                })

        if "C14" in requested:
            category_rows, category_comparison_period, excluded_categories, category_frequency = portfolio_price_snapshot()
            c14_series = {
                "price": price_full,
                "inventory": inventory_full,
                "imports": imports_full,
                "supply": supply_full,
                "demand": demand_full,
            }
            c14_selected_series = {
                "price": price,
                "inventory": inventory,
                "imports": imports,
                "supply": supply,
                "demand": demand,
            }
            c14_dates = sorted({
                str(date)
                for item in c14_selected_series.values()
                for date in item.get("dates", [])
            })
            by_date = {
                name: {str(date): value for date, value in zip(item.get("dates", []), item.get("values", []))}
                for name, item in c14_series.items()
            }

            def c14_values(name: str) -> list[float | None]:
                return [by_date[name].get(date) for date in c14_dates]

            def c14_deviation(name: str) -> list[float | None]:
                full_item = c14_series[name]
                full_stats = _historical_stats(full_item.get("values", []))
                by_date = {
                    str(date): value
                    for date, value in zip(full_item.get("dates", []), full_stats["z"])
                }
                values = c14_values(name)
                return [by_date.get(date) if value is not None else None for date, value in zip(c14_dates, values)]

            price_values = c14_values("price")
            price_available = [value for value in price_values if value is not None]
            aligned_stats = {
                key: [historical_price_by_date.get(str(date), {}).get(key) if value is not None else None for date, value in zip(c14_dates, price_values)]
                for key in ("z", "ma", "upper", "lower")
            }
            supply_values = c14_values("supply")
            demand_values = c14_values("demand")
            full_supply = {str(date): value for date, value in zip(supply_full.get("dates", []), supply_full.get("values", []))}
            full_demand = {str(date): value for date, value in zip(demand_full.get("dates", []), demand_full.get("values", []))}
            balance_full_dates = sorted(set(full_supply) & set(full_demand))
            balance_full_values = [full_supply[date] - full_demand[date] for date in balance_full_dates]
            balance_stats = _historical_stats(balance_full_values)
            balance_by_date = {date: value for date, value in zip(balance_full_dates, balance_stats["z"])}
            balance_z = [
                balance_by_date.get(date) if left is not None and right is not None else None
                for date, left, right in zip(c14_dates, supply_values, demand_values)
            ]
            c14_series_values = {
                "price": aligned_stats["z"],
                "inventory": c14_deviation("inventory"),
                "imports": c14_deviation("imports"),
                "balance": balance_z,
            }
            c14_series_labels = {
                "price": "价格偏离",
                "inventory": "库存偏离",
                "imports": "进口偏离",
                "balance": "供需偏离",
            }
            c14_hidden_series = [
                name for name, values in c14_series_values.items()
                if not any(value is not None for value in values)
            ]
            c14_missing_reasons = {
                name: f"{c14_series_labels[name]}没有可用的同口径真实观测"
                for name in c14_hidden_series
            }
            payload = {
                "dates": c14_dates,
                "z": aligned_stats["z"],
                "inventoryZ": c14_series_values["inventory"],
                "importsZ": c14_series_values["imports"],
                "balanceZ": balance_z,
                "values": price_values,
                "ma": aligned_stats["ma"],
                "upper": aligned_stats["upper"],
                "lower": aligned_stats["lower"],
                "categoryRows": category_rows,
                "unit": price["unit"],
                "sectionCoverage": {
                    name: {"available": bool(item.get("dates")), "coverage": "available" if item.get("dates") else "frequencyMismatch" if item.get("frequency_mismatch") else "unavailable"}
                    for name, item in c14_series.items()
                },
                "availableSeries": [name for name in c14_series_values if name not in c14_hidden_series],
                "hiddenSeries": c14_hidden_series,
                "missingReasons": c14_missing_reasons,
            }
            charts["C14"] = base(payload, price, inventory, imports, supply, demand, key=f"C14:{commodity}:{year}:{period}")
            charts["C14"]["meta"]["sectionCoverage"] = payload["sectionCoverage"]
            charts["C14"]["meta"].update({
                "methodology": "各分面使用前 24 个同频观测（排除当期）计算 Z-score；最少 12 个样本；样本标准差",
                "method": {"window": 24, "minSamples": 12, "threshold": 2, "excludeCurrent": True, "ddof": 1},
                "comparisonPeriod": category_comparison_period,
                "effectiveDataPeriod": category_comparison_period,
                "categoryFrequency": {
                    "month": "monthly",
                    "quarter": "quarterly",
                    "year": "annual",
                }.get(category_frequency, category_frequency),
                "excludedCategories": excluded_categories,
                "selectedCommodity": commodity,
                "modelVersion": "c14-scope-deviation-v2",
                "modelStatus": "descriptive",
                "sampleCount": len(c14_dates),
                "confidenceInterval": None,
                "backtestReportRef": "output/model_backtest_report.json",
                "hiddenSeries": c14_hidden_series,
                "missingReasons": c14_missing_reasons,
            })
            category_z_ids = {
                str(row.get("id"))
                for row in category_rows
                if row.get("z") is not None
                and math.isfinite(float(row.get("z")))
            }
            ranking_inputs = portfolio_price_inputs(category_frequency)
            category_candidate_ids = {
                item
                for item, (selected_item, full_item) in ranking_inputs.items()
                if selected_item.get("dates") or full_item.get("dates")
            }
            category_excluded_ids = sorted(category_candidate_ids - category_z_ids)
            category_partial = bool(category_rows) and (
                commodity not in category_z_ids
                or bool(category_excluded_ids)
            )
            charts["C14"]["meta"]["categoryCoverage"] = {
                "available": len(category_z_ids),
                "candidate": len(category_candidate_ids),
                "excluded": category_excluded_ids,
                "selectedAvailable": commodity in category_z_ids,
                "frequency": {
                    "month": "monthly",
                    "quarter": "quarterly",
                    "year": "annual",
                }.get(category_frequency, category_frequency),
            }
            if category_partial:
                charts["C14"]["meta"].update({
                    "coverage": "partial",
                    "isPartial": True,
                    "qualityStatus": "warning" if charts["C14"]["meta"].get("qualityStatus") == "valid" else charts["C14"]["meta"].get("qualityStatus"),
                    "qualityIssues": _merge_quality_issues(charts["C14"]["meta"].get("qualityIssues", []), [{
                        "code": "PARTIAL_CATEGORY",
                        "severity": "warning",
                        "message": "当前比较期仅覆盖可计算品类，缺失品类已隐藏",
                        "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                })
            # When the selected product has no records at the requested
            # cadence, or when an annual view falls back to a monthly
            # cross-category ranking, the drawable rows may come from other
            # in-scope categories. Keep a compact provenance sample for those
            # rows so the source badge remains useful instead of retaining a
            # selected-product source that does not back the visible ranking.
            category_ranking_uses_other_source = category_partial and commodity not in category_z_ids
            if category_rows and (
                not charts["C14"]["meta"].get("sourceRecordIds")
                or category_ranking_uses_other_source
            ):
                category_ids = {
                    str(row.get("id"))
                    for row in category_rows
                    if row.get("z") is not None
                    and math.isfinite(float(row.get("z")))
                }
                category_records = [
                    record
                    for item, (_selected_item, full_item) in portfolio_price_inputs(category_frequency).items()
                    if item in category_ids
                    for record in full_item.get("records", [])
                ]
                if category_records:
                    category_meta = _source_meta(category_records, "C14:category", False)
                    charts["C14"]["meta"].update({
                        "coverage": "partial",
                        "isPartial": True,
                        "qualityStatus": "warning",
                        "source": category_meta.get("source", "unavailable"),
                        "sourceUrls": category_meta.get("sourceUrls", []),
                        "sources": [
                            {
                                **source,
                                "coverage": "partial",
                                "qualityStatus": "warning",
                            }
                            for source in category_meta.get("sources", [])
                        ],
                        "availableScopes": sorted({
                            observed
                            for record in category_records
                            for observed in [record_scope(record)]
                            if observed
                        }),
                    })
                    # Keep at most one period-matching record per source in
                    # the compact trace metadata; the full rows remain behind
                    # the existing trace endpoint and are not copied into the
                    # summary chart payload.
                    target = str(category_comparison_period or "")
                    target_month = re.match(r"^(\d{4})\.(\d{2})$", target)
                    target_quarter = re.match(r"^(\d{4})\.Q([1-4])$", target)
                    target_year = int(target) if target.isdigit() else None
                    period_records: dict[str, dict[str, Any]] = {}
                    for record in category_records:
                        observed = _parse_datetime(record.get("period"))
                        if observed is None:
                            continue
                        matches = (
                            bool(target_month and observed.year == int(target_month.group(1)) and observed.month == int(target_month.group(2)))
                            or bool(target_quarter and observed.year == int(target_quarter.group(1)) and ((observed.month - 1) // 3 + 1) == int(target_quarter.group(2)))
                            or bool(target_year is not None and observed.year == target_year)
                        )
                        if not matches:
                            continue
                        source_name = str(record.get("source") or "").strip()
                        if not source_name:
                            continue
                        previous = period_records.get(source_name)
                        if previous is None or observed > (_parse_datetime(previous.get("period")) or datetime.min):
                            period_records[source_name] = record
                    if period_records:
                        trace_records = list(period_records.values())
                        charts["C14"]["meta"]["sourceRecordIds"] = sorted({
                            str(record.get("record_id"))
                            for record in trace_records
                            if record.get("record_id")
                        })
                        charts["C14"]["meta"]["evidenceIds"] = sorted({
                            str(record.get("evidence_id") or _evidence_id(str(record.get("record_id"))))
                            for record in trace_records
                            if record.get("record_id")
                        })
            comparison_year = int(str(category_comparison_period)[:4]) if category_comparison_period else None
            if comparison_year is not None and comparison_year < year:
                comparison_text = str(category_comparison_period)
                month_match = re.match(r"^(\d{4})\.(\d{2})$", comparison_text)
                quarter_match = re.match(r"^(\d{4})\.Q([1-4])$", comparison_text)
                comparison_date = (
                    f"{month_match.group(1)}-{month_match.group(2)}-01" if month_match
                    else f"{quarter_match.group(1)}-{(int(quarter_match.group(2)) - 1) * 3 + 1:02d}-01" if quarter_match
                    else f"{comparison_year}-01-01"
                )
                charts["C14"]["meta"].update({
                    "coverage": "snapshotFallback",
                    "snapshotYear": comparison_year,
                    "latestAvailableDate": comparison_date,
                    "fallbackReason": "所选年份缺少全品类共同偏离期，展示最近真实共同统计期",
                })

        if "C15" in requested:
            # C15 is defined on monthly prices even when the global page is
            # switched to a quarterly/annual view.  Compute the fixed-base
            # relationship on the complete monthly history, then slice the
            # visible year; never mix a monthly series with an annual snapshot.
            c15_items = {}
            for item in (*ENERGY_COMMODITIES, *CROP_COMMODITIES):
                item_source = metric_source(item, "price")
                c15_items[item] = {
                    "selected": self._series(records, item, "price", year, "month", selected_only=True, source=item_source, record_index=record_index),
                    "full": self._series(records, item, "price", year, "month", selected_only=False, source=item_source, record_index=record_index),
                }
            oil = c15_items["crude_oil"]["full"]
            gas = c15_items["natural_gas"]["full"]
            corn = c15_items["corn"]["full"]
            soybean = c15_items["soybean"]["full"]
            full_dates, full_energy, full_food, full_rolling = self._energy_food(oil, gas, corn, soybean)
            selected_labels = set(full_dates) if overview else {label for label in full_dates if str(label).startswith(f"{year}.")}
            dates = [date for date in full_dates if date in selected_labels]
            index_by_date = {date: index for index, date in enumerate(full_dates)}
            energy = [full_energy[index_by_date[date]] for date in dates]
            food = [full_food[index_by_date[date]] for date in dates]
            rolling = [full_rolling[index_by_date[date]] for date in dates]
            selected_price_full = (
                c15_items[commodity]["full"]
                if commodity in c15_items
                else self._series(
                    records,
                    commodity,
                    "price",
                    year,
                    "month",
                    selected_only=False,
                    source=metric_source(commodity, "price"),
                    record_index=record_index,
                )
            )
            selected_price_map = {
                str(date): value
                for date, value in zip(selected_price_full.get("dates", []), selected_price_full.get("values", []))
            }
            selected_base = selected_price_map.get("2020.01")
            selected_commodity_index = [
                round(float(selected_price_map[date]) / float(selected_base) * 100, 4)
                if selected_base not in (None, 0) and selected_price_map.get(date) is not None
                else None
                for date in dates
            ]
            energy_returns = _log_return_series(full_energy)
            food_returns = _log_return_series(full_food)
            relation = _correlation_diagnostics(
                energy_returns[-36:],
                food_returns[-36:],
                max_lag=6,
                seed=1515,
            )
            # Keep the historical 18-observation gate for this higher-level
            # cross-market monitor even though the shared diagnostics helper
            # supports the C10 minimum of 12.  The actual valid return count,
            # rather than the number of index levels, controls the gate.
            if relation["sampleCount"] < 18:
                relation = {
                    **relation,
                    "pearson": None,
                    "spearman": None,
                    "correlation": None,
                    "lag": None,
                    "pValue": None,
                    "confidenceInterval": None,
                    "multiLag": [],
                    "status": "insufficient_samples",
                }
            difference_relation = _correlation_diagnostics(
                _difference_series(full_energy)[-36:],
                _difference_series(full_food)[-36:],
                max_lag=6,
                seed=1516,
            )
            if difference_relation["sampleCount"] < 18:
                difference_relation = {
                    **difference_relation,
                    "pearson": None,
                    "spearman": None,
                    "correlation": None,
                    "lag": None,
                    "pValue": None,
                    "confidenceInterval": None,
                    "multiLag": [],
                    "status": "insufficient_samples",
                }
            chart_items = [c15_items[item]["full"] for item in (*ENERGY_COMMODITIES, *CROP_COMMODITIES)]
            if commodity not in c15_items and selected_price_full.get("dates"):
                chart_items.append(selected_price_full)
            charts["C15"] = base({"dates": dates, "energy": energy, "food": food, "selectedCommodityIndex": selected_commodity_index, "rollingCorrelation": rolling, "correlation": relation["correlation"], "pearsonCorrelation": relation["pearson"], "spearmanCorrelation": relation["spearman"], "lag": relation["lag"], "lagResults": relation["multiLag"], "pValue": relation["pValue"], "confidenceInterval": relation["confidenceInterval"], "sampleCount": relation["sampleCount"], "differenceDiagnostics": difference_relation, "correlationWindow": 36, "minSamples": 18, "causalityNote": "相关不代表因果", "unit": "指数"}, *chart_items, key=f"C15:{commodity}:{year}:{period}")
            charts["C15"]["meta"].update({
                "methodology": "能源与食品指数固定基期 2020-01=100；相关与领先关系仅使用最近 36 个共同月度对数收益率，不对指数水平直接做相关；相关不代表因果",
                "method": {"base": "2020-01", "relationInput": "log_return_percent", "maxLag": 6, "window": 36, "minSamples": 18, "correction": "Bonferroni", "confidenceInterval": "moving_block_bootstrap_95", "causality": False},
                "modelVersion": "c15-return-correlation-v1",
                "modelStatus": "descriptive_provisional",
                "sampleCount": relation["sampleCount"],
                "correlationWindow": 36,
                "causalityNote": "相关不代表因果",
                "confidenceInterval": relation["confidenceInterval"],
                "lagResults": relation["multiLag"],
                "acceptedGaps": [] if relation["status"] == "computed" else [{"code": "C15_RELATION_NOT_COMPUTED", "reason": "共同对数收益率样本不足或方差为零", "sampleCount": relation["sampleCount"]}],
                "effectiveFrequency": "monthly",
                "stationarity": {
                    "input": "log_return_percent",
                    "status": "diagnostic_only",
                    "method": "first_difference_proxy",
                    "note": "关系检验不使用价格水平；正式平稳性检验与协整模型仍需方法复核",
                },
                "cointegration": {
                    "status": "not_estimated",
                    "reason": "当前监测模型只输出收益率相关，不据此推断长期均衡关系",
                },
                "sensitivity": {
                    "relationInputs": ["log_return", "first_difference"],
                    "lagRange": [-6, 6],
                    "confidenceInterval": "moving_block_bootstrap_95",
                    "logReturn": relation,
                    "firstDifference": difference_relation,
                },
                "comparability": {
                    "comparable": relation["status"] == "computed",
                    "canAggregate": False,
                    "comparisonMode": "cross_market_relationship",
                    "inputScopes": {
                        "energy": sorted({record_scope(row) for row in (*oil.get("records", []), *gas.get("records", [])) if record_scope(row)}),
                        "food": sorted({record_scope(row) for row in (*corn.get("records", []), *soybean.get("records", [])) if record_scope(row)}),
                    },
                    "note": "能源与食品指数保留各自来源和地域口径；仅比较共同月度收益率，不做跨市场总量合并",
                },
                "backtestReportRef": "output/model_backtest_report.json",
                "displayTitle": "能源—食品联动与时滞（固定月频）",
                "selectedCommodity": commodity,
                "selectedFocusAvailable": any(value is not None for value in selected_commodity_index),
            })
            if relation["status"] != "computed" or not full_energy:
                charts["C15"]["meta"].update({
                    "qualityStatus": "warning",
                    "qualityIssues": _merge_quality_issues(charts["C15"]["meta"].get("qualityIssues", []), [{
                        "code": "INSUFFICIENT_BASELINE", "severity": "warning", "message": f"共同对数收益率样本 {relation['sampleCount']} 个，不足 18 个或方差为零，暂不返回滞后相关结论", "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                    "correlation": None,
                    "pearsonCorrelation": None,
                    "spearmanCorrelation": None,
                    "lag": None,
                })

        if "C16" in requested:
            if commodity in CROP_COMMODITIES:
                crop = series(commodity, "price")
                weather_source = metric_source(commodity, "weather_temperature", ("nasa_power",))
                temperature = series(commodity, "weather_temperature", source=weather_source)
                precipitation = series(commodity, "weather_precipitation", source=weather_source)
                temperature_full = series(commodity, "weather_temperature", False, source=weather_source)
                precipitation_full = series(commodity, "weather_precipitation", False, source=weather_source)
                anomaly = _weather_climate_anomalies(
                    temperature,
                    precipitation,
                    temperature_full,
                    precipitation_full,
                    period=period,
                    overview=overview,
                )
                crop_map = {str(date): value for date, value in zip(crop.get("dates", []), crop.get("values", []))}
                dates = [date for date in anomaly["dates"] if date in crop_map]
                temp_map = {str(date): value for date, value in zip(anomaly["dates"], anomaly["temperatureZ"])}
                rain_map = {str(date): value for date, value in zip(anomaly["dates"], anomaly["precipitationZ"])}
                crop_values = [crop_map[date] for date in dates]
                temperature_z = [temp_map.get(date) for date in dates]
                precipitation_z = [rain_map.get(date) for date in dates]
                grid_points: list[dict[str, Any]] = []
                seen_points: set[tuple[float, float]] = set()
                weather_records = [*temperature.get("records", []), *precipitation.get("records", [])]
                for row in weather_records:
                    geo = row.get("geo_ref") or {}
                    metadata = row.get("raw_metadata") or {}
                    try:
                        lat = float(geo.get("lat", metadata.get("latitude")))
                        lon = float(geo.get("lon", metadata.get("longitude")))
                    except (TypeError, ValueError):
                        continue
                    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat, lon) in seen_points:
                        continue
                    seen_points.add((lat, lon))
                    grid_points.append({"latitude": lat, "longitude": lon, "basis": "representative_crop_grid"})
                response_hashes = sorted({
                    str((row.get("raw_metadata") or {}).get("responseHash"))
                    for row in weather_records
                    if (row.get("raw_metadata") or {}).get("responseHash")
                })
                data_versions = sorted({
                    str((row.get("raw_metadata") or {}).get("dataVersion"))
                    for row in weather_records
                    if (row.get("raw_metadata") or {}).get("dataVersion")
                })
                baseline_versions = sorted({
                    str((row.get("raw_metadata") or {}).get("baselineVersion"))
                    for row in weather_records
                    if (row.get("raw_metadata") or {}).get("baselineVersion")
                })
                data_versions = data_versions or baseline_versions
                re_audit_required = not response_hashes or not data_versions or len(response_hashes) > 1 or len(data_versions) > 1
                weather_audit = {
                    "status": "re_audit_required_on_response_hash_or_version_change",
                    "responseHashCount": len(response_hashes),
                    "dataVersionCount": len(data_versions),
                    "baselineVersionCount": len(baseline_versions),
                    "reAuditRequired": re_audit_required,
                    "responseHashes": response_hashes,
                    "dataVersions": data_versions,
                    "baselineVersions": baseline_versions,
                    "trigger": "responseHash_or_dataVersion_change",
                    "note": "NASA POWER 响应哈希或数据版本变化时必须重新审计 C16；当前仅代表性网格模式，不据此作因果判断",
                }
                charts["C16"] = base({"dates": dates, "temperatureZ": temperature_z, "precipitationZ": precipitation_z, "weather": temperature_z, "price": crop_values, "cropLabel": COMMODITY_LABELS.get(commodity, commodity), "cropUnit": crop["unit"], "extremeCount": sum(1 for left, right in zip(temperature_z, precipitation_z) if (left is not None and abs(left) >= 2) or (right is not None and abs(right) >= 2)), "climateBaseline": anomaly["climateBaseline"], "gridPoints": grid_points, "weatherResponseHashes": response_hashes, "weatherDataVersions": data_versions, "weatherBaselineVersions": baseline_versions, "weatherAudit": weather_audit, "coverageBasis": "two_representative_grid_points", "unit": crop["unit"]}, crop, temperature, precipitation, key=f"C16:{commodity}:{year}:{period}")
                charts["C16"]["meta"].update({
                    "methodology": "代表性网格气象—价格监测：NASA POWER 两个作物代表网格点的日均温度/降水值；按 1991—2020 同期基准计算 Z-score，任一分项 |Z|≥2 为异常；不代表完整产区，不声称因果关系",
                    "method": {"baseline": "1991-2020", "threshold": 2, "temperatureUnit": "°C", "precipitationUnit": "mm", "source": "NASA POWER", "validationSource": "Open-Meteo", "detailLevel": "representative_grid", "gridPointCount": len(grid_points), "causality": False},
                    "modelVersion": "c16-representative-grid-v1",
                    "modelStatus": "descriptive",
                    # The chart intentionally uses independent source scopes:
                    # the weather series is tied to the representative crop
                    # grid while the official price benchmark is global.
                    # Keeping this explicit prevents the UI from implying
                    # that a grid point is a full-region price observation.
                    "selectedScope": "independent_sections",
                    "scopeMode": "independent_sections",
                    "sectionScopes": {"weather": "crop-region", "price": "global"},
                    "gridPoints": grid_points,
                    "weatherResponseHashes": response_hashes,
                    "weatherDataVersions": data_versions,
                    "weatherBaselineVersions": baseline_versions,
                    "weatherAudit": weather_audit,
                    "acceptedGaps": [{"code": "REPRESENTATIVE_GRID_NOT_FULL_REGION", "reason": "当前仅有两个代表性网格点，没有权威产区面积权重"}, {"code": "NO_CAUSAL_CLAIM", "reason": "气象与价格同频展示不构成因果识别"}],
                    "climateBaseline": anomaly["climateBaseline"],
                })
                if re_audit_required:
                    charts["C16"]["meta"]["acceptedGaps"].append({
                        "code": "C16_RESPONSE_HASH_REAUDIT_REQUIRED",
                        "reason": "响应哈希或数据版本存在多个/缺失，必须重新核对 NASA POWER 数据批次",
                        "responseHashCount": len(response_hashes),
                        "dataVersionCount": len(data_versions),
                    })
                if anomaly["qualityIssues"]:
                    charts["C16"]["meta"].update({
                        "qualityStatus": "invalid",
                        "qualityIssues": _merge_quality_issues(charts["C16"]["meta"].get("qualityIssues", []), anomaly["qualityIssues"]),
                    })
            else:
                charts["C16"] = base({"dates": [], "weather": [], "price": [], "cropLabel": "暂无对应产区气象数据", "cropUnit": "", "extremeCount": 0, "unit": ""}, key=f"C16:{commodity}:{year}:{period}")
                charts["C16"]["meta"].update({
                    "source": "not_applicable",
                    "sourceUrls": [],
                    "sourceRecordIds": [],
                    "evidenceIds": [],
                    "sources": [],
                    "isDemo": False,
                    "coverage": "notApplicable",
                    "missingMetrics": ["weather_temperature", "weather_precipitation"],
                })

        if "C17" in requested:
            # C17 is a monthly calendar by contract, regardless of the page
            # selector.  Build it from the complete monthly price history so
            # a quarterly/annual request does not collapse the year to one
            # January point or recompute a low-frequency change.
            calendar_price_full = self._series(
                records,
                commodity,
                "price",
                year,
                "month",
                selected_only=False,
                source=price_source,
                record_index=record_index,
            )
            calendar = self._calendar_data(calendar_price_full, year, commodity, overview=overview)
            charts["C17"] = base({"calendar": calendar, "unit": "Z-score"}, calendar_price_full, key=f"C17:{commodity}:{year}:{period}")
            charts["C17"]["meta"].update({
                "methodology": "先计算真实月度环比，再用前 24 个环比观测（排除当期）计算 Z-score；最少 12 个样本",
                "method": {"frequency": "monthly", "window": 24, "minSamples": 12, "threshold": 2, "excludeCurrent": True, "ddof": 1},
                "effectiveFrequency": "monthly",
                "displayTitle": "环比异常热力日历（固定月频）",
                "effectiveDataPeriod": str(year),
            })

        if "C18" in requested:
            # Supply pressure is still meaningful when the inventory history
            # is absent or too short.  Align supply/demand first, then map
            # inventory onto those dates so the payload preserves the real
            # supply component instead of clearing the entire chart.
            dates, sup, dem = self._align_values(supply, demand)
            stock_by_date = {
                str(date): value
                for date, value in zip(inventory.get("dates", []), inventory.get("values", []))
            }
            stock = [stock_by_date.get(str(date)) for date in dates]
            coherence_issues = _series_coherence_issues(supply, demand, inventory)
            if coherence_issues:
                dates, sup, dem, stock = [], [], [], []
            flow_unit = supply.get("unit") or demand.get("unit") or ""
            inventory_unit = inventory.get("unit") if inventory.get("records") else ""

            # C18 is intentionally unit invariant.  Historical percentile
            # scores use observations strictly before each visible point and
            # the same frequency.  Balance-sheet providers use adjacent
            # ending-stock depletion for the supply component because their
            # total-supply and consumption fields are not directly
            # subtractable.  Other providers retain the explicit relative-gap
            # fallback.  When flow and stock units match, inventory pressure
            # is based on stock-to-use ratio; otherwise it stays on the
            # inventory-level percentile.  Never fabricate a component when
            # its baseline is too short, and never silently renormalize the
            # 58%/42% composite weights.
            baseline_min_samples = (
                24 if period == "month"
                else 8 if period == "quarter"
                else C18_ANNUAL_BASELINE_SAMPLES
            )
            full_dates, full_supply, full_demand = self._align_values(supply_full, demand_full)
            full_stock_by_date = {
                str(date): value
                for date, value in zip(inventory_full.get("dates", []), inventory_full.get("values", []))
            }
            full_stock = [full_stock_by_date.get(str(date)) for date in full_dates]
            full_import_by_date = {
                str(date): value
                for date, value in zip(imports_full.get("dates", []), imports_full.get("values", []))
            }
            full_export_by_date = {
                str(date): value
                for date, value in zip(exports_full.get("dates", []), exports_full.get("values", []))
            }
            full_imports = [full_import_by_date.get(str(date)) for date in full_dates]
            full_exports = [full_export_by_date.get(str(date)) for date in full_dates]
            balance_source_key = str(balance_source or "").strip().lower()
            trade_source_key = str(trade_source or "").strip().lower()
            net_trade_eligible = (
                balance_source_key in C18_NET_FLOW_SOURCES
                and balance_source_key == trade_source_key
                and bool(imports_full.get("records"))
                and bool(exports_full.get("records"))
                and _same_measurement_unit(flow_unit, imports_full.get("unit"))
                and _same_measurement_unit(flow_unit, exports_full.get("unit"))
                and not imports_full.get("is_demo")
                and not exports_full.get("is_demo")
            )
            gap_rate_full, gap_score_full, gap_method_full, gap_rate_basis = _c18_supply_pressure_series(
                balance_source,
                full_dates,
                full_supply,
                full_demand,
                full_stock,
                min_samples=baseline_min_samples,
                imports=full_imports if net_trade_eligible else None,
                exports=full_exports if net_trade_eligible else None,
            )
            inventory_basis_full, inventory_basis = _c18_inventory_basis(
                full_stock,
                full_demand,
                inventory_unit=inventory_unit,
                flow_unit=flow_unit,
            )
            inventory_percentile_full = _prior_percentile_series(
                inventory_basis_full,
                min_samples=baseline_min_samples,
            )
            gap_by_date = {str(date): value for date, value in zip(full_dates, gap_score_full)}
            gap_rate_by_date = {str(date): value for date, value in zip(full_dates, gap_rate_full)}
            gap_method_by_date = {str(date): value for date, value in zip(full_dates, gap_method_full)}
            stock_pct_by_date = {str(date): value for date, value in zip(full_dates, inventory_percentile_full)}
            supply_gap_rate = [gap_rate_by_date.get(str(date)) for date in dates]
            supply_gap = [gap_by_date.get(str(date)) for date in dates]
            supply_gap_method = [gap_method_by_date.get(str(date)) for date in dates]
            inventory_stats = _historical_stats(inventory_basis_full, window=24, min_samples=baseline_min_samples)
            inventory_z_by_date = {str(date): value for date, value in zip(full_dates, inventory_stats["z"])}
            inventory_z = [inventory_z_by_date.get(str(date)) for date in dates]
            inventory_pressure = [
                round(100 - stock_pct_by_date.get(str(date)), 4)
                if stock_pct_by_date.get(str(date)) is not None else None
                for date in dates
            ]
            composite = [
                round(float(gap_score) * 0.58 + float(stock_score) * 0.42, 4)
                if gap_score is not None and stock_score is not None
                else None
                for gap_score, stock_score in zip(supply_gap, inventory_pressure)
            ]
            c18_source_items = [supply, demand, inventory]
            if gap_rate_basis == "supply_plus_net_trade_minus_demand":
                # The pressure calculation now depends on the same-source
                # trade rows; include them in provenance so the detail card
                # does not hide the inputs that prevented a false shortage.
                c18_source_items.extend([imports, exports])
            charts["C18"] = base({
                "dates": dates,
                "values": composite,
                "composite": composite,
                "supplyGap": supply_gap,
                "supplyGapRate": supply_gap_rate,
                "supplyGapScoreMethod": supply_gap_method,
                "supplyGapRateBasis": gap_rate_basis,
                "inventoryPressure": inventory_pressure,
                "inventoryZ": inventory_z,
                "inventoryBasis": inventory_basis,
                "unit": "/ 100",
                "flowUnit": flow_unit,
                "inventoryUnit": inventory_unit,
            }, *c18_source_items, key=f"C18:{commodity}:{year}:{period}")
            charts["C18"]["meta"].update({
                "methodology": (
                    "EIA/JODI 同源流量使用生产+进口−出口与需求计算净供给缺口；"
                    "资产负债表型来源使用相邻期末库存下降/需求；首个观测缺少此前库存时保留明确标记的供需缺口回退；"
                    "同单位库存使用库存/消费比进行此前同频历史百分位评分。任一基准不足时综合分数为 null，不放大现有权重"
                    if gap_rate_basis == "supply_plus_net_trade_minus_demand"
                    else "资产负债表型来源使用相邻期末库存下降/需求计算供给侧压力；首个观测缺少上一期库存时保留明确标记的供需缺口回退；其他来源使用同单位供需相对缺口；同单位库存使用库存/消费比进行此前同频历史百分位评分。任一基准不足时综合分数为 null，不放大现有权重"
                ),
                "method": {
                    "baseline": "prior_same_frequency",
                    "minSamples": baseline_min_samples,
                    "weights": {"supplyGap": 0.58, "inventory": 0.42},
                    "gapRateDenominator": "absolute_demand",
                    "gapRateUnit": "percent",
                    "gapRateBasis": gap_rate_basis,
                    "supplyBalanceSources": sorted(C18_STOCK_BALANCE_SOURCES | C18_NET_FLOW_SOURCES),
                    "netFlowSources": sorted(C18_NET_FLOW_SOURCES),
                    "supplyBalanceFormula": (
                        "(demand-(supply+imports-exports))/absolute_demand"
                        if gap_rate_basis == "supply_plus_net_trade_minus_demand"
                        else "(prior_ending_inventory-current_ending_inventory)/absolute_demand" if gap_rate_basis == "ending_inventory_depletion_over_demand" else "(demand-supply)/absolute_demand"
                    ),
                    "supplyFallback": (
                        "relative_gap_score_when_trade_missing"
                        if gap_rate_basis == "supply_plus_net_trade_minus_demand"
                        else "relative_gap_score" if gap_rate_basis == "supply_minus_demand"
                        else "relative_gap_initial_when_prior_ending_inventory_missing"
                    ),
                    "initialObservationFallback": "relative_gap_when_no_prior_ending_inventory",
                    "inventoryBasis": inventory_basis,
                    "inventoryPressureFormula": "1-prior_percentile(ending_inventory/demand)" if inventory_basis == "stock_to_use_ratio" else "1-prior_percentile(ending_inventory)",
                    "missingInventoryComposite": "null",
                    "weightsAreProvisional": True,
                    "shortageCap": 0.15,
                    "shortageCapStatus": "provisional",
                    "flowUnit": flow_unit,
                    "inventoryUnit": inventory_unit,
                    "unitPolicy": "supply_demand_same_flow_unit; same_unit_inventory_uses_stock_to_use_ratio; otherwise_inventory_percentile_only",
                    "scoreVersion": "pressure-v3-provisional",
                },
                "scoreVersion": "pressure-v3-provisional",
                "modelVersion": "pressure-v3-provisional",
                "modelStatus": "provisional",
                "modelApprovalRequired": True,
                "weights": {"supplyGap": 0.58, "inventory": 0.42},
                "parameterState": "provisional_unreviewed",
                "sampleCount": len(dates),
                "confidenceInterval": None,
                "backtest": {
                    "status": "pending_external_events",
                    "reportRef": "output/model_backtest_report.json",
                    "requiredInputs": ["有来源的短缺事件", "库存警报"],
                    "validation": ["无前视回测", "时间外验证", "权重敏感性分析"],
                },
                "backtestReportRef": "output/model_backtest_report.json",
                "acceptedGaps": [
                    {
                        "code": "C18_MODEL_REVIEW_PENDING",
                        "reason": "58%/42% 权重和 15% 短缺封顶尚未完成有来源事件回测与方法复核",
                    }
                ],
            })
            if coherence_issues:
                charts["C18"]["meta"].update({
                    "qualityStatus": "invalid",
                    "qualityIssues": _merge_quality_issues(charts["C18"]["meta"].get("qualityIssues", []), coherence_issues),
                    "coverage": "unavailable",
                })
            partial_metrics: list[str] = []
            if dates and any(value is None for value in inventory_pressure):
                partial_metrics.append("inventory_history")
            if dates and any(value in {"relative_gap", None} for value in supply_gap_method):
                partial_metrics.append("supply_gap_history")
            if dates and any(value is None for value in composite):
                partial_metrics.append("supply_gap_or_inventory")
            if dates and partial_metrics:
                charts["C18"]["meta"].update({
                    "isPartial": True,
                    "partialMetrics": list(dict.fromkeys(partial_metrics)),
                    "qualityStatus": "warning" if charts["C18"]["meta"].get("qualityStatus") == "valid" else charts["C18"]["meta"].get("qualityStatus"),
                    "qualityIssues": _merge_quality_issues(charts["C18"]["meta"].get("qualityIssues", []), [{
                        "code": "INSUFFICIENT_BASELINE",
                        "severity": "warning",
                        "message": "部分统计期缺少足够的此前同频供需或库存基准，已保留可计算值",
                        "sourceIds": [], "metricIds": [], "recordIds": [],
                    }]),
                })

        # A derived chart is meaningful only when every input series has real
        # observations, except C11 whose dimensions are intentionally
        # independent: available dimensions remain useful as a partial radar
        # or metric-card view while missing dimensions stay null and visible.
        # Previously this guard cleared that truthful C11 partial vector.
        for chart_id, items in chart_inputs.items():
            if chart_id not in charts or not any(item.get("unavailable") or not item.get("dates") for item in items):
                continue
            chart = charts[chart_id]
            meta = dict(chart.get("meta") or {})
            # Keep a partial C11 vector only when at least two independent
            # input metrics are present.  A price-only payload can produce
            # two price-derived scores, but it is still an unavailable risk
            # profile and must not bypass the existing missing-input guard.
            available_input_metrics = sum(
                bool(item.get("records")) and not item.get("unavailable")
                for item in items
                if item.get("metric")
            )
            if (
                chart_id == "C11"
                and available_input_metrics >= 2
                and self._chart_has_visual_data(chart_id, chart)
            ):
                frequency_mismatch = any(item.get("frequency_mismatch") for item in items)
                meta.update({
                    "coverage": "frequencyMismatch" if frequency_mismatch else "partial",
                    "isPartial": True,
                    "missingMetrics": sorted({
                        str(item.get("metric"))
                        for item in items
                        if item.get("unavailable") or not item.get("dates")
                        if item.get("metric")
                    }),
                })
                chart["meta"] = meta
                continue
            if chart_id == "C14" and chart.get("categoryRows"):
                meta.update({
                    "coverage": "partial",
                    "isPartial": True,
                    "missingMetrics": sorted({
                        str(item.get("metric"))
                        for item in items
                        if item.get("unavailable") or not item.get("dates")
                        if item.get("metric")
                    }),
                })
                chart["meta"] = meta
                continue
            if chart_id in {"C09", "C14", "C18"}:
                sections = chart.get("sectionCoverage") or meta.get("sectionCoverage") or {}
                available_sections = [name for name, section in sections.items() if section.get("available")]
                has_partial_payload = (
                    bool(
                        chart.get("tradeParts")
                        or chart.get("importRows")
                        or chart.get("exportRows")
                        or (
                            chart.get("usageBreakdownAvailable", True) is not False
                            and chart.get("usageParts")
                        )
                    )
                    if chart_id == "C09"
                    else self._chart_has_visual_data("C18", chart)
                    if chart_id == "C18"
                    else bool(chart.get("dates") and any(
                        value is not None
                        for key in ("values", "z", "inventoryZ", "importsZ", "balanceZ")
                        for value in chart.get(key) or []
                    ))
                )
                if available_sections and has_partial_payload:
                    missing_sections = sorted(name for name, section in sections.items() if not section.get("available"))
                    missing_metrics = []
                    for name in missing_sections:
                        section = sections.get(name) or {}
                        if chart_id == "C09" and name == "usage" and section.get("breakdownAvailable") is False:
                            missing_metrics.append("usage_breakdown")
                        else:
                            missing_metrics.append("trade_flow" if name == "trade" else name)
                    has_frequency_fallback = any(
                        section.get("coverage") == "frequencyFallback"
                        for section in sections.values()
                    )
                    meta.update({
                        "coverage": "partial" if missing_sections or has_frequency_fallback else meta.get("coverage", "complete"),
                        "missingMetrics": missing_metrics,
                        "sectionCoverage": sections,
                    })
                    chart["meta"] = meta
                    continue
                if chart_id == "C18" and self._chart_has_visual_data("C18", chart):
                    meta["coverage"] = "partial"
                    meta["isPartial"] = True
                    meta["missingMetrics"] = sorted({
                        str(item.get("metric"))
                        for item in items
                        if item.get("unavailable") or not item.get("dates")
                        if item.get("metric")
                    })
                    chart["meta"] = meta
                    continue
            frequency_mismatch = any(item.get("frequency_mismatch") for item in items)
            meta["isDemo"] = False
            meta["coverage"] = "frequencyMismatch" if frequency_mismatch else "unavailable"
            # Keep the quality provenance on invalid records; a red blocked
            # chart must still expose source/metric IDs and Evidence details.
            if meta.get("qualityStatus") != "invalid":
                meta.update({
                    "source": "unavailable",
                    "sourceUrls": [],
                    "sourceRecordIds": [],
                    "evidenceIds": [],
                    "sources": [],
                })
            missing_metrics = {
                str(item.get("metric"))
                for item in items
                if item.get("unavailable") or not item.get("dates")
                if item.get("metric")
            }
            if chart_id == "C09" and (meta.get("sectionCoverage") or {}).get("usage", {}).get("breakdownAvailable") is False:
                missing_metrics.add("usage_breakdown")
            meta["missingMetrics"] = sorted(missing_metrics)
            # The chart-specific option builder checks coverage first.  Clear
            # all list-shaped values anyway so no hidden consumer can render a
            # partially computed series by accident.
            empty = {
                key: [] if isinstance(value, list) else {} if isinstance(value, dict) else value
                for key, value in chart.items()
                if key != "meta"
            }
            empty.setdefault("dates", [])
            empty["meta"] = meta
            charts[chart_id] = empty

        # The metadata pass above can legitimately describe a partial source,
        # but a partial label must never hide an empty ECharts structure. This
        # final guard is intentionally chart-specific and mirrors the option
        # builder's required payload shape.
        for chart_id, chart in list(charts.items()):
            meta = chart.get("meta") or {}
            if meta.get("isDemo") or meta.get("coverage") == "notApplicable":
                continue
            if self._chart_has_visual_data(chart_id, chart):
                continue
            meta = dict(meta)
            frequency_mismatch = meta.get("coverage") == "frequencyMismatch" or any(
                item.get("frequency_mismatch")
                for item in chart_inputs.get(chart_id, ())
                if isinstance(item, dict)
            )
            meta["coverage"] = "frequencyMismatch" if frequency_mismatch else "unavailable"
            # Preserve provenance for hard-invalid payloads.  The UI must be
            # able to show the offending source, metric and Evidence ID next
            # to the red error state; only a genuinely source-less unavailable
            # chart should clear those fields.
            if meta.get("qualityStatus") != "invalid":
                meta.update({
                    "source": "unavailable",
                    "sourceUrls": [],
                    "sourceRecordIds": [],
                    "evidenceIds": [],
                    "sources": [],
                })
            empty = {
                key: [] if isinstance(value, list) else {} if isinstance(value, dict) else value
                for key, value in chart.items()
                if key != "meta"
            }
            empty.setdefault("dates", [])
            empty["meta"] = meta
            charts[chart_id] = empty

        return charts

    @staticmethod
    def _align_values(left: dict[str, Any], right: dict[str, Any]) -> tuple[list[str], list[float], list[float]]:
        right_by_date = {date: value for date, value in zip(right["dates"], right["values"])}
        dates = [date for date in left["dates"] if date in right_by_date]
        left_by_date = {date: value for date, value in zip(left["dates"], left["values"])}
        return dates, [left_by_date[date] for date in dates], [right_by_date[date] for date in dates]

    @staticmethod
    def _align_many(*items: dict[str, Any]) -> tuple[list[str], list[list[float]]]:
        if not items or any(not item.get("dates") for item in items):
            return [], [[] for _ in items]
        maps = [{date: value for date, value in zip(item["dates"], item["values"])} for item in items]
        dates = [date for date in items[0]["dates"] if all(date in mapping for mapping in maps[1:])]
        return dates, [[mapping[date] for date in dates] for mapping in maps]

    @staticmethod
    def _fit(values: list[float], count: int) -> list[float]:
        if not values:
            return [0.0] * count
        if len(values) == count:
            return [round(value, 4) for value in values]
        if len(values) > count:
            return [round(value, 4) for value in values[-count:]]
        return [round(values[index % len(values)], 4) for index in range(count)]

    @staticmethod
    def _fit_dates(dates: list[str], values: list[float], count: int) -> tuple[list[str], list[float]]:
        if not dates:
            return [], []
        if len(dates) >= count:
            return dates[-count:], values[-count:]
        return dates, values

    @staticmethod
    def _deviation(values: list[float]) -> list[float]:
        return _rolling_stats(values)["z"]

    @staticmethod
    def _difference_series(left: dict[str, Any], right: dict[str, Any]) -> list[float]:
        _, values_left, values_right = DashboardDataService._align_values(left, right)
        return [a - b for a, b in zip(values_left, values_right)]

    @staticmethod
    def _regression(x: list[float], y: list[float]) -> tuple[float, float]:
        if not x or len(x) != len(y):
            return 0.0, 0.0
        mean_x = sum(x) / len(x)
        mean_y = sum(y) / len(y)
        denominator = sum((value - mean_x) ** 2 for value in x)
        slope = sum((value - mean_x) * (y[index] - mean_y) for index, value in enumerate(x)) / denominator if denominator else 0
        # Keep meaningful precision when the independent variable uses raw
        # trade values (often billions of USD). Rounding the slope to six
        # decimal places turns a valid ~1e-8 coefficient into zero and makes
        # the frontend regression line incorrectly horizontal.
        return float(f"{slope:.12g}"), round(mean_y - slope * mean_x, 6)

    @staticmethod
    def _portfolio_contributions(
        aligned: dict[str, list[float]],
        dates: list[str] | None = None,
        weights: dict[str, float] | None = None,
    ) -> dict[str, list[float | None]]:
        groups = {
            "energy": ENERGY_COMMODITIES,
            "metals": ("iron_ore",),
            "agriculture": CROP_COMMODITIES,
        }
        weights = weights or {"energy": 0.46, "metals": 0.29, "agriculture": 0.25}
        count = max((len(values) for values in aligned.values()), default=0)
        # The portfolio base is fixed at 2020-01.  ``dates`` is supplied by
        # the aligned full-history series; falling back to the first point is
        # intentionally forbidden because it makes the same month depend on
        # the user's query window.
        base_index = dates.index("2020.01") if dates and "2020.01" in dates else None
        baselines = {
            item: values[base_index] if base_index is not None and base_index < len(values) and values[base_index] not in (None, 0) and math.isfinite(float(values[base_index])) else None
            for item, values in aligned.items()
        }
        result: dict[str, list[float | None]] = {group: [] for group in groups}
        for index in range(count):
            for group, commodities in groups.items():
                relative_changes = []
                for item in commodities:
                    values = aligned.get(item) or []
                    base = baselines.get(item)
                    if base is None:
                        relative_changes = []
                        break
                    if index >= len(values) or values[index] is None or not math.isfinite(float(values[index])):
                        relative_changes = []
                        break
                    relative_changes.append((values[index] / base - 1) * 100)
                group_change = sum(relative_changes) / len(relative_changes) if len(relative_changes) == len(commodities) else None
                result[group].append(round(group_change * weights[group], 4) if group_change is not None else None)
        result["index"] = [
            round(100 + sum(float(result[group][index]) for group in groups), 4)
            if all(result[group][index] is not None for group in groups) else None
            for index in range(count)
        ]
        return result

    @staticmethod
    def _portfolio_sensitivity(
        aligned: dict[str, list[float]],
        dates: list[str],
        baseline: dict[str, list[float | None]],
    ) -> dict[str, Any]:
        """Summarise the effect of policy-weight alternatives.

        C12 is a monitoring index, not an officially weighted economic
        aggregate.  Keep the production series on the current policy weights,
        while exposing deterministic alternatives so a reviewer can see how
        much the displayed level depends on those choices.
        """
        base_weights = {"energy": 0.46, "metals": 0.29, "agriculture": 0.25}
        scenarios = {
            "equal_weight": {"energy": 1 / 3, "metals": 1 / 3, "agriculture": 1 / 3},
            "leave_one_out_energy": {"energy": 0.0, "metals": 0.5, "agriculture": 0.5},
            "leave_one_out_metals": {"energy": 0.5, "metals": 0.0, "agriculture": 0.5},
            "leave_one_out_agriculture": {"energy": 0.5, "metals": 0.5, "agriculture": 0.0},
            "weight_perturbation_up_energy": {"energy": 0.51, "metals": 0.265, "agriculture": 0.225},
            "weight_perturbation_down_energy": {"energy": 0.41, "metals": 0.315, "agriculture": 0.275},
        }
        base_index = baseline.get("index", [])

        def compare(candidate: list[float | None]) -> dict[str, Any]:
            differences = [
                abs(float(left) - float(right))
                for left, right in zip(base_index, candidate)
                if left is not None and right is not None
            ]
            return {
                "sampleCount": len(differences),
                "maxAbsIndexDifference": round(max(differences), 4) if differences else None,
                "meanAbsIndexDifference": round(sum(differences) / len(differences), 4) if differences else None,
                "latestIndexDifference": round(float(candidate[-1]) - float(base_index[-1]), 4)
                if candidate and base_index and candidate[-1] is not None and base_index[-1] is not None else None,
            }

        result: dict[str, Any] = {
            "baseWeights": base_weights,
            "scenarios": {},
            "method": "equal_weight; leave_one_out; +/-5 percentage-point energy weight with offsetting redistribution",
        }
        for name, weights in scenarios.items():
            candidate = DashboardDataService._portfolio_contributions(aligned, dates, weights=weights)
            result["scenarios"][name] = {
                "weights": weights,
                "comparison": compare(candidate.get("index", [])),
            }
        return result

    @staticmethod
    def _align_portfolio(portfolio: dict[str, dict[str, Any]], fallback_dates: list[str]) -> tuple[list[str], dict[str, list[float]]]:
        if any(not item.get("dates") for item in portfolio.values()):
            return [], {commodity: [] for commodity in portfolio}
        dates = fallback_dates
        for item in portfolio.values():
            if item["dates"]:
                dates = [date for date in dates if date in item["dates"]]
        if not dates:
            return [], {commodity: [] for commodity in portfolio}
        aligned = {}
        for commodity, item in portfolio.items():
            values = {date: value for date, value in zip(item["dates"], item["values"])}
            aligned[commodity] = [values[date] for date in dates]
        return dates, aligned

    @staticmethod
    def _trade_flow_data(
        records: list[dict[str, Any]],
        commodity: str,
        year: int,
        period: str,
        *,
        source: str | None = None,
        trade_measure: str | None = None,
        record_index: _DashboardRecordIndex | None = None,
        overview: bool = False,
    ) -> dict[str, Any]:
        imports: defaultdict[str, float] = defaultdict(float)
        exports: defaultdict[str, float] = defaultdict(float)
        usage: defaultdict[str, float] = defaultdict(float)
        flow_rows: list[dict[str, Any]] = []
        usage_rows: list[dict[str, Any]] = []

        def partner_name(value: Any) -> str:
            return _comtrade_partner_label(value)

        def usage_name(row: dict[str, Any], metadata: dict[str, Any]) -> tuple[str, bool]:
            raw_name = metadata.get("usage") or metadata.get("segment") or metadata.get("attribute")
            raw_name_text = str(raw_name or "").strip()
            normalized_name = re.sub(r"[^a-z0-9]+", "", raw_name_text.lower())
            # Some providers expose a single domestic-use total in an
            # attribute column (for example ``Total domestic use`` or the
            # ERS-derived ``Derived domestic use``).  It is explicit metadata
            # but still cannot be used as a category breakdown.  Keep its
            # label for provenance while marking it as aggregate-only.
            aggregate_names = {
                "totaldomesticuse",
                "deriveddomesticuse",
                "domesticuse",
                "domesticconsumption",
                "totalconsumption",
                "consumptiontotal",
                "totaluse",
                "usetotal",
                # A few legacy EIA/ERS extracts put the reporting geography
                # itself in the usage attribute instead of leaving the
                # attribute blank.  Those rows are still aggregate totals,
                # not decomposable end-use categories.
                "world",
                "global",
                "us",
                "usa",
                "unitedstates",
                "china",
                "0",
                "total",
                "aggregate",
                "overall",
            }
            aggregate_attribute = (
                normalized_name in aggregate_names
                or bool(re.match(r"^(?:total|derived)?domestic(?:use|consumption)$", normalized_name))
                or bool(re.match(r"^(?:total|derived)?(?:use|usage|consumption|demand)$", normalized_name))
                or bool(re.match(r"^(?:total|aggregate)?(?:world|global|us|usa|unitedstates|china)(?:total|aggregate)?(?:domestic)?(?:use|usage|consumption|demand)?$", normalized_name))
                or bool(re.search(r"(?:use|usage|consumption|demand)(?:total|aggregate)$", normalized_name))
            )
            explicit = bool(raw_name_text) and not aggregate_attribute
            if not raw_name:
                region = str(row.get("region") or "").strip()
                normalized = region.lower()
                raw_name = {
                    "world": "全球消费总量",
                    "global": "全球消费总量",
                    "0": "全球消费总量",
                    "us": "美国消费总量",
                    "usa": "美国消费总量",
                }.get(normalized, f"{region}消费总量" if region else "消费总量")
            labels = {
                "feed and residual": "饲料及损耗",
                "fsi consumption": "食品、种用及工业消费",
                "crush": "压榨",
                "food use dom. cons.": "食用消费",
                "feed waste dom. cons.": "饲用及损耗",
            }
            name = labels.get(str(raw_name).strip().lower(), str(raw_name).strip())
            return name, explicit

        def latest_metric_year(metric: str) -> int:
            years = []
            candidates = record_index.rows(commodity, metric, source if metric == "trade_flow" else None) if record_index else records
            for item in candidates:
                if not record_index and (item.get("sub_category") != commodity or item.get("metric_type") != metric):
                    continue
                if metric == "trade_flow" and source and str(item.get("source") or "").lower() != str(source).lower():
                    continue
                value = record_index.values(item)[0] if record_index else _parse_datetime(item.get("period"))
                if value is not None and value.year <= year:
                    years.append(value.year)
            return max(years, default=year)

        trade_year = latest_metric_year("trade_flow") if period == "year" else year
        usage_year = latest_metric_year("usage") if period == "year" else year

        candidates = record_index.rows_for_metrics(commodity, {"trade_flow", "usage"}) if record_index else records
        for row in candidates:
            if not record_index and row.get("sub_category") != commodity:
                continue
            period_value = record_index.values(row)[0] if record_index else _parse_datetime(row.get("period"))
            if period_value is None:
                continue
            metadata = row.get("raw_metadata") or {}
            if row.get("metric_type") == "trade_flow":
                if not overview and period_value.year != trade_year:
                    continue
                if source and str(row.get("source") or "").lower() != str(source).lower():
                    continue
                indexed_value = record_index.values(row)[1] if record_index else None
                value = indexed_value if indexed_value is not None else (_number(row.get("value"), 0) or 0)
                flow = str(metadata.get("flow") or metadata.get("tradeMetric") or "imports").strip().lower()
                is_export = flow in {"x", "export", "exports"} or "export" in flow
                direction = "exports" if is_export else "imports"
                raw_partner = (
                    (metadata.get("destination") or row.get("region") or "全球")
                    if is_export
                    else (metadata.get("origin") or row.get("region") or "全球")
                )
                # Older rows created before the direction fix stored the
                # reporter as the import origin. Their destination still
                # carries the global aggregate, so recover that endpoint.
                if not is_export and str(raw_partner).strip() in {os.getenv("COMTRADE_REPORTER_CODE", "156"), "156.0"}:
                    raw_partner = metadata.get("destination") or "全球"
                partner = partner_name(raw_partner)
                flow_rows.append({
                    "row": row,
                    "direction": direction,
                    "partner": partner,
                    "value": value,
                    "unitKey": DashboardDataService._trade_unit_key(row),
                    "tradeMeasure": _trade_measure_key(row.get("unit"), metadata),
                })
            elif row.get("metric_type") == "usage":
                if not overview and period_value.year != usage_year:
                    continue
                name, explicit = usage_name(row, metadata)
                usage_rows.append({"row": row, "name": name, "explicit": explicit, "value": _number(row.get("value"), 0) or 0})

        if trade_measure:
            matching_measure = [item for item in flow_rows if item["tradeMeasure"] == trade_measure]
            if matching_measure:
                flow_rows = matching_measure

        # Pick one coherent trade unit. Partner-detail units win over aggregate
        # units; otherwise prefer the unit covering both directions, with USD
        # as a stable tie-breaker. This prevents USD and metric tons from being
        # added together when multiple Comtrade backfills coexist.
        if flow_rows:
            unit_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {
                "directions": set(), "detailDirections": set(), "partners": set(), "count": 0,
            })
            for item in flow_rows:
                stats = unit_stats[item["unitKey"]]
                stats["directions"].add(item["direction"])
                stats["count"] += 1
                if item["partner"] not in {"全球", "中国"}:
                    stats["detailDirections"].add(item["direction"])
                    stats["partners"].add((item["direction"], item["partner"]))
            detailed_units = [unit for unit, stats in unit_stats.items() if stats["detailDirections"]]
            candidates = detailed_units or list(unit_stats)
            selected_unit = max(candidates, key=lambda unit: (
                len(unit_stats[unit]["detailDirections"]),
                len(unit_stats[unit]["partners"]),
                len(unit_stats[unit]["directions"]),
                1 if unit == "usd" else 0,
                unit_stats[unit]["count"],
            ))
            flow_rows = [item for item in flow_rows if item["unitKey"] == selected_unit]

        selected_rows: list[dict[str, Any]] = []
        direction_granularity: dict[str, str] = {}
        for direction, target in (("imports", imports), ("exports", exports)):
            candidates = [item for item in flow_rows if item["direction"] == direction]
            detailed = [item for item in candidates if item["partner"] not in {"全球", "中国"}]
            direction_granularity[direction] = "partner" if detailed else "global"
            if detailed:
                by_partner: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
                for item in detailed:
                    by_partner[item["partner"]].append(item)
                chosen = [
                    max(items, key=lambda item: DashboardDataService._trade_record_priority(item["row"]))
                    for items in by_partner.values()
                ]
            elif candidates:
                chosen = [max(candidates, key=lambda item: DashboardDataService._trade_record_priority(item["row"]))]
            else:
                chosen = []
            for item in chosen:
                target[item["partner"]] += item["value"]
                selected_rows.append(item)

        # Use explicit usage attributes as sections. Geographic labels such as
        # WORLD/US are only genuine total-consumption rows, not a usable
        # breakdown. Keep those rows available for provenance, but mark the
        # section as non-decomposable so C09 cannot render them as a fake 100%
        # usage structure.
        usage_breakdown_available = any(item["explicit"] for item in usage_rows)
        usage_breakdown_reason = None if usage_breakdown_available else (
            "only_total_consumption" if usage_rows else "no_usage_records"
        )
        if usage_breakdown_available:
            usage_rows = [item for item in usage_rows if item["explicit"]]
        latest_usage: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in usage_rows:
            row = item["row"]
            key = (str(row.get("period")), item["name"], DashboardDataService._trade_unit_key(row))
            current = latest_usage.get(key)
            if current is None or DashboardDataService._trade_record_priority(row) > DashboardDataService._trade_record_priority(current["row"]):
                latest_usage[key] = item
        for item in latest_usage.values():
            usage[item["name"]] += item["value"]

        if not imports and not exports and chart_demo_fallback_enabled():
            names = {
                "corn": ("美国", "巴西", "乌克兰", "俄罗斯", "南非", "阿根廷", "加拿大"),
                "soybean": ("巴西", "美国", "阿根廷", "加拿大", "乌拉圭", "俄罗斯"),
                "crude_oil": ("沙特", "俄罗斯", "伊拉克", "阿联酋", "巴西", "美国"),
                "natural_gas": ("俄罗斯", "澳大利亚", "美国", "卡塔尔", "马来西亚", "加拿大"),
                "iron_ore": ("澳大利亚", "巴西", "南非", "印度", "加拿大", "秘鲁"),
            }.get(commodity, ("来源地A", "来源地B", "来源地C"))
            imports = defaultdict(float, {name: float(38 - index * 4) for index, name in enumerate(names)})
            exports = defaultdict(float, {name: float(30 - index * 3.5) for index, name in enumerate(names[::-1])})
        if not usage and chart_demo_fallback_enabled():
            usage_defaults = {
                "corn": {"饲料加工": 45, "淀粉加工": 22, "食用消费": 16, "出口贸易": 9, "其他": 8},
                "soybean": {"压榨制油": 52, "饲料蛋白": 23, "食品消费": 13, "出口贸易": 5, "其他": 7},
                "crude_oil": {"能源燃料": 46, "化工原料": 29, "交通运输": 15, "储备库存": 6, "其他": 4},
                "natural_gas": {"发电供应": 42, "城市燃气": 26, "工业燃料": 20, "化工原料": 8, "其他": 4},
                "iron_ore": {"钢铁冶炼": 72, "铸造加工": 10, "交通运输": 7, "库存储备": 6, "其他": 5},
            }
            usage = defaultdict(float, usage_defaults.get(commodity, {"核心用途": 42, "加工转化": 24, "终端消费": 18, "贸易流通": 10, "其他": 6}))
            usage_breakdown_available = True
            usage_breakdown_reason = "demo"

        def rows(values: defaultdict[str, float]) -> list[dict[str, Any]]:
            total = sum(values.values()) or 1
            return [{"name": name, "value": round(value / total * 100, 2)} for name, value in sorted(values.items(), key=lambda item: item[1], reverse=True)[:10]]

        has_partner_detail = any(value == "partner" for value in direction_granularity.values())
        import_rows = rows(imports) if direction_granularity.get("imports") == "partner" else []
        export_rows = rows(exports) if direction_granularity.get("exports") == "partner" else []
        usage_parts = rows(usage)
        selected_trade_measure = next(
            (_trade_measure_key(item["row"].get("unit"), item["row"].get("raw_metadata") or {}) for item in selected_rows),
            trade_measure,
        )
        trade_measure_label = {"value": "金额", "quantity": "数量"}.get(selected_trade_measure, "贸易量")
        summary_rows = [
            {"name": f"进口{trade_measure_label}", "value": round(sum(imports.values()), 4), "direction": "import"},
            {"name": f"出口{trade_measure_label}", "value": round(sum(exports.values()), 4), "direction": "export"},
        ] if not has_partner_detail else []
        summary_rows = [item for item in summary_rows if item["value"] != 0]
        trade_total = sum(imports.values()) + sum(exports.values())
        trade_parts = [
            {"name": "进口", "value": round(sum(imports.values()) / trade_total * 100, 2)},
            {"name": "出口", "value": round(sum(exports.values()) / trade_total * 100, 2)},
        ] if trade_total else []
        trade_parts = [item for item in trade_parts if item["value"] != 0]
        granularity = "partner" if has_partner_detail else "global"
        display_titles = {
            "C07": f"进出口{trade_measure_label}" if granularity == "global" else "贸易 Top10",
            "C09": "进出口 / 用途结构" if granularity == "global" else "贸易 / 用途结构",
            "C13": f"贸易流向（全球汇总 · {trade_measure_label}）" if granularity == "global" else "贸易流向",
        }
        unit = next((str(item["row"].get("unit")) for item in selected_rows if item["row"].get("unit")), "")
        # C13 keeps a stable Top-N on each direction and folds the remaining
        # partners into a terminal “其他” node.  Imports and exports are
        # intentionally truncated independently: the center can therefore be
        # imbalanced after the cut, but no flow is silently discarded.
        def top_n_with_other(values: defaultdict[str, float], limit: int = 6) -> tuple[list[tuple[str, float]], bool]:
            ordered = sorted(
                ((name, float(value)) for name, value in values.items() if float(value) > 0),
                key=lambda item: item[1],
                reverse=True,
            )
            top = ordered[:limit]
            remainder = sum(value for _name, value in ordered[limit:])
            if remainder > 0:
                top.append(("其他", remainder))
                return top, True
            return top, False

        import_items, import_truncated = top_n_with_other(imports)
        export_items, export_truncated = top_n_with_other(exports)

        def endpoint_display_name(name: str, direction: str) -> str:
            # A global fallback has the same partner name on both sides of the
            # Sankey. Keep the direction visible so the two endpoints are not
            # rendered as two indistinguishable “全球” labels.
            if granularity == "global" and name == "全球":
                return "全球来源" if direction == "imports" else "全球去向"
            if name == "其他":
                return "其他来源" if direction == "imports" else "其他去向"
            return name

        center_name = f"商品·{commodity}"
        center_label = COMMODITY_LABELS.get(commodity, commodity)
        nodes = (
            [{"name": f"来源·{name}", "displayName": endpoint_display_name(name, "imports"), "depth": 0, "isOther": name == "其他"} for name, _ in import_items]
            + [{"name": center_name, "displayName": center_label, "depth": 1, "commodity": commodity}]
            + [{"name": f"去向·{name}", "displayName": endpoint_display_name(name, "exports"), "depth": 2, "isOther": name == "其他"} for name, _ in export_items]
        )
        links = (
            [{"source": f"来源·{name}", "target": center_name, "value": round(value, 4)} for name, value in import_items]
            + [{"source": center_name, "target": f"去向·{name}", "value": round(value, 4)} for name, value in export_items]
        )
        trade_latest = max(
            (_parse_datetime(item["row"].get("period")) for item in selected_rows),
            default=None,
        )
        usage_latest = max(
            (_parse_datetime(item["row"].get("period")) for item in latest_usage.values()),
            default=None,
        )
        def section_geo_scope(rows_for_section: Iterable[dict[str, Any]], *, detailed: bool = False) -> str | None:
            rows_list = list(rows_for_section)
            if not rows_list:
                return None
            if detailed:
                return "partner-level"
            values = []
            for row in rows_list:
                metadata = row.get("raw_metadata") or {}
                raw_scope = metadata.get("geoScope") or metadata.get("geo_scope") or row.get("geo_scale") or row.get("region")
                text = str(raw_scope or "").strip()
                if text.lower() in {"world", "global", "0", "全球"}:
                    text = "global"
                if text:
                    values.append(text)
            unique = sorted(set(values))
            return ", ".join(unique) if unique else "unknown"

        trade_is_detailed = any(item.get("partner") not in {"全球", "中国"} for item in selected_rows)
        trade_geo_scope = "partner-level" if trade_is_detailed else "global"
        return {
            "importRows": import_rows,
            "exportRows": export_rows,
            "summaryRows": summary_rows,
            "tradeParts": trade_parts,
            "usageParts": usage_parts,
            "usageBreakdownAvailable": usage_breakdown_available,
            "usageBreakdownReason": usage_breakdown_reason,
            "nodes": nodes,
            "links": links,
            "topN": 6,
            "otherIncluded": {"imports": import_truncated, "exports": export_truncated},
            "directionTotals": {
                "imports": round(sum(imports.values()), 4),
                "exports": round(sum(exports.values()), 4),
            },
            "centerImbalanceNote": "进口与出口分别截取 Top6，剩余流向合并为“其他”；截断后中心两侧可能不平衡",
            "series": [item["row"] for item in selected_rows],
            "unit": unit,
            "tradeMeasure": selected_trade_measure,
            "granularity": granularity,
            "directionGranularity": direction_granularity,
            "sectionYears": {
                "trade": trade_year if selected_rows else None,
                "usage": usage_year if latest_usage else None,
            },
            "sectionDates": {
                "trade": trade_latest.date().isoformat() if trade_latest else None,
                "usage": usage_latest.date().isoformat() if usage_latest else None,
            },
            "sectionGeoScopes": {
                "trade": trade_geo_scope if selected_rows else None,
                "usage": section_geo_scope([item["row"] for item in latest_usage.values()]),
            },
            "displayTitles": display_titles,
        }

    @staticmethod
    def _risk_dimensions(
        price: dict[str, Any],
        inventory: dict[str, Any],
        imports: dict[str, Any],
        *,
        price_full: dict[str, Any] | None = None,
        inventory_full: dict[str, Any] | None = None,
        imports_full: dict[str, Any] | None = None,
        exports: dict[str, Any] | None = None,
        exports_full: dict[str, Any] | None = None,
        import_partner_records: Iterable[dict[str, Any]] | None = None,
        min_samples: int = 12,
    ) -> tuple[list[float | None], list[float | None], list[float | None], list[str], list[dict[str, Any]]]:
        """Build the six-dimensional risk profile from real observations."""
        indicators = ["异常波动", "价格压力", "来源集中", "外部扰动", "库存脆弱", "传导风险"]
        price_full = price_full or price
        inventory_full = inventory_full or inventory
        imports_full = imports_full or imports
        exports_full = exports_full or exports or {"dates": [], "values": [], "records": []}
        dates = [str(value) for value in price.get("dates", [])]
        full_price_dates = [str(value) for value in price_full.get("dates", [])]
        full_inventory_dates = [str(value) for value in inventory_full.get("dates", [])]
        full_import_dates = [str(value) for value in imports_full.get("dates", [])]
        full_export_dates = [str(value) for value in exports_full.get("dates", [])]

        def value_map(item: dict[str, Any]) -> dict[str, float]:
            return {
                str(date): float(value)
                for date, value in zip(item.get("dates", []), item.get("values", []))
                if value is not None and math.isfinite(float(value))
            }

        price_map = value_map(price_full)
        inventory_map = value_map(inventory_full)
        imports_map = value_map(imports_full)
        exports_map = value_map(exports_full)

        # All dimensions are calculated over the full source history and then
        # mapped to the visible period. This keeps the previous point real and
        # makes a one-month view reproducible.
        price_stats = _historical_stats(price_full.get("values", []), window=24, min_samples=min_samples)
        price_z_map = {str(date): value for date, value in zip(full_price_dates, price_stats["z"])}
        price_percentiles = _prior_percentile_series(
            list(price_full.get("values", [])),
            min_samples=min_samples,
        )
        price_pressure_map = {
            str(date): float(value)
            for date, value in zip(full_price_dates, price_percentiles)
            if value is not None
        }
        inventory_pressure_map = {}
        inventory_percentiles = _prior_percentile_series(inventory_full.get("values", []), min_samples=min_samples)
        for date, percentile in zip(full_inventory_dates, inventory_percentiles):
            if percentile is not None:
                inventory_pressure_map[str(date)] = round(100 - percentile, 4)

        def net_map() -> tuple[dict[str, float], str]:
            common = sorted(set(full_import_dates) & set(full_export_dates))
            if common and imports_map and exports_map:
                return {date: imports_map[date] - exports_map[date] for date in common}, "(imports−exports)"
            return imports_map, "imports"

        net_imports, net_formula = net_map()
        net_dates = sorted(net_imports)
        net_changes: list[float | None] = []
        net_change_dates: list[str] = []
        for index, current_date in enumerate(net_dates):
            net_change_dates.append(current_date)
            if index == 0:
                net_changes.append(None)
                continue
            previous = net_imports[net_dates[index - 1]]
            current = net_imports[current_date]
            net_changes.append((current - previous) / abs(previous) * 100 if abs(previous) > 1e-9 else None)
        net_change_z = _historical_stats(net_changes, window=24, min_samples=min_samples)["z"] if net_changes else []
        net_change_z_map = {date: value for date, value in zip(net_dates, net_change_z)}

        def concentration_by_date() -> dict[str, float]:
            groups: defaultdict[str, defaultdict[str, float]] = defaultdict(lambda: defaultdict(float))
            partner_rows = list(import_partner_records or imports_full.get("records", []))
            direct_import_rows = [row for row in partner_rows if row.get("metric_type") == "imports"]
            if direct_import_rows:
                partner_rows = direct_import_rows
            else:
                partner_rows = [row for row in partner_rows if row.get("metric_type") == "trade_flow"] or partner_rows
            labels = [str(value) for value in imports_full.get("dates", [])]
            if any(".Q" in value for value in labels):
                partner_frequency = "quarter"
            elif labels and all(value.isdigit() for value in labels):
                partner_frequency = "year"
            else:
                partner_frequency = "month"
            for row in partner_rows:
                date = _parse_datetime(row.get("period"))
                if date is None or _number(row.get("value")) is None:
                    continue
                metadata = row.get("raw_metadata") or {}
                partner = metadata.get("origin") or metadata.get("partner") or metadata.get("partnerCode") or row.get("region")
                partner_text = str(partner or "").strip().lower()
                if partner_text in {"", "0", "world", "global", "全球"}:
                    continue
                groups[_period_label(date, partner_frequency)][partner_text] += float(row.get("value"))
            result: dict[str, float] = {}
            for label, partner_values in groups.items():
                total = sum(max(value, 0.0) for value in partner_values.values())
                if total <= 0:
                    continue
                shares = [max(value, 0.0) / total for value in partner_values.values()]
                hhi = sum(share * share for share in shares)
                n = len(shares)
                # A single positive partner is the limiting case of the
                # normalized HHI: concentration is 100, not “missing”.
                result[label] = 100.0 if n == 1 else _clamp((hhi - 1 / n) / (1 - 1 / n) * 100)
            return result

        concentration = concentration_by_date()
        price_change_dates = sorted(price_map)
        price_changes: dict[str, float] = {}
        for index in range(1, len(price_change_dates)):
            previous = price_map[price_change_dates[index - 1]]
            current = price_map[price_change_dates[index]]
            if abs(previous) > 1e-9:
                price_changes[price_change_dates[index]] = (current / previous - 1) * 100
        transmission: dict[str, float] = {}
        # The first net-import observation has no prior period and is
        # intentionally ``None``.  Exclude it before sending paired windows
        # to Pearson; passing the placeholder through would raise at runtime
        # and could block every C11 payload for a newly selected commodity.
        net_change_map = {
            date: value
            for date, value in zip(net_change_dates, net_changes)
            if value is not None and math.isfinite(float(value))
        }
        common_dates = sorted(set(price_changes) & set(net_change_map))
        for index, label in enumerate(common_dates):
            window_dates = common_dates[max(0, index - 11):index + 1]
            if len(window_dates) < min_samples:
                continue
            left = [price_changes[item] for item in window_dates]
            right = [net_change_map[item] for item in window_dates]
            if len(left) == len(right) and len(left) >= min_samples:
                transmission[label] = _clamp(abs(_pearson(left, right)) * 100)

        formulas = [
            "min(abs(price_z)/3×100,100)",
            "price historical percentile",
            "(HHI−1/N)/(1−1/N)×100",
            f"abs(net import change rolling Z-score) using {net_formula}",
            "100−inventory historical percentile",
            "abs(rolling Pearson(price change, net import change))×100",
        ]
        maps: list[dict[str, float | None]] = [
            {date: _clamp(abs(float(value)) / 3 * 100) if value is not None else None for date, value in price_z_map.items()},
            {date: float(value) for date, value in price_pressure_map.items()},
            concentration,
            {date: _clamp(abs(float(value)) / 3 * 100) if value is not None else None for date, value in net_change_z_map.items()},
            inventory_pressure_map,
            transmission,
        ]
        risk: list[float | None] = []
        previous: list[float | None] = []
        details: list[dict[str, Any]] = []
        for index, value_map_for_dimension in enumerate(maps):
            visible = [(date, value_map_for_dimension.get(date)) for date in dates if value_map_for_dimension.get(date) is not None]
            current_date, current_value = visible[-1] if visible else (None, None)
            history = [(date, value) for date, value in value_map_for_dimension.items() if date != current_date and value is not None and (current_date is None or date < current_date)]
            previous_date, previous_value = sorted(history)[-1] if history else (None, None)
            risk.append(round(float(current_value), 4) if current_value is not None else None)
            previous.append(round(float(previous_value), 4) if previous_value is not None else None)
            details.append({
                "name": indicators[index],
                "current": risk[-1],
                "previous": previous[-1],
                "currentDate": current_date,
                "previousDate": previous_date,
                "formula": formulas[index],
                "sampleCount": len(value_map_for_dimension),
            })
        return risk, list(risk), previous, indicators, details

    @staticmethod
    def _risk_values(price: dict[str, Any], inventory: dict[str, Any], imports: dict[str, Any]) -> tuple[list[float], list[float], list[float], list[str]]:
        """Backward-compatible four-value wrapper for callers outside the API."""
        risk, state, previous, indicators, _details = DashboardDataService._risk_dimensions(price, inventory, imports)
        return risk, state, previous, indicators  # type: ignore[return-value]

    @staticmethod
    def _energy_food(oil: dict[str, Any], gas: dict[str, Any], corn: dict[str, Any], soybean: dict[str, Any]) -> tuple[list[str], list[float], list[float], list[float | None]]:
        """Build fixed-base indices and rolling correlation of log returns."""
        dates = [date for date in corn.get("dates", []) if date in oil.get("dates", []) and date in gas.get("dates", []) and date in soybean.get("dates", [])]
        if not dates or "2020.01" not in dates:
            # A fixed 2020-01 base is a hard dependency; the caller will keep
            # the chart visible only when a true base is available.
            return [], [], [], []
        maps = [{str(date): value for date, value in zip(item.get("dates", []), item.get("values", []))} for item in (oil, gas, corn, soybean)]
        base_index = dates.index("2020.01")
        bases = [mapping.get("2020.01") for mapping in maps]
        if any(value is None or not math.isfinite(float(value)) or value == 0 for value in bases):
            return [], [], [], []
        raw_values = [[mapping.get(date) for date in dates] for mapping in maps]
        if any(any(value is None or not math.isfinite(float(value)) for value in values) for values in raw_values):
            return [], [], [], []
        oil_values, gas_values, corn_values, soybean_values = raw_values
        oil_index = [round(float(value) / float(bases[0]) * 100, 4) for value in oil_values]
        gas_index = [round(float(value) / float(bases[1]) * 100, 4) for value in gas_values]
        corn_index = [round(float(value) / float(bases[2]) * 100, 4) for value in corn_values]
        soybean_index = [round(float(value) / float(bases[3]) * 100, 4) for value in soybean_values]
        energy = [round(a * 0.68 + b * 0.32, 4) for a, b in zip(oil_index, gas_index)]
        food = [round(a * 0.57 + b * 0.43, 4) for a, b in zip(corn_index, soybean_index)]
        energy_returns = _log_return_series(energy)
        food_returns = _log_return_series(food)
        rolling: list[float | None] = []
        for index in range(len(energy)):
            window_start = max(0, index - 35)
            window_pairs = [
                (left, right)
                for left, right in zip(energy_returns[window_start:index + 1], food_returns[window_start:index + 1])
                if left is not None and right is not None
            ]
            if len(window_pairs) < 12:
                rolling.append(None)
            else:
                rolling.append(round(_pearson([item[0] for item in window_pairs], [item[1] for item in window_pairs]), 4))
        return dates, energy, food, rolling

    @staticmethod
    def _calendar_data(price: dict[str, Any], year: int, commodity: str, *, overview: bool = False) -> list[list[Any]]:
        if price.get("is_demo") or not price.get("records"):
            return []

        rows = sorted(price["records"], key=lambda row: _parse_datetime(row.get("period")) or datetime.min)
        # Collapse source observations to one real value per calendar month.
        # This keeps monthly feeds monthly and also makes daily feeds
        # comparable without inventing interpolated observations.
        by_month: dict[tuple[int, int], tuple[datetime, float]] = {}
        for row in rows:
            period_value = _parse_datetime(row.get("period"))
            value = _number(row.get("value"))
            if period_value is None or value is None:
                continue
            by_month[(period_value.year, period_value.month)] = (period_value, value)
        ordered = sorted(by_month.items())
        if not ordered:
            return []

        prior_changes: list[float] = []
        result: list[list[Any]] = []
        previous_value: float | None = None
        for (item_year, item_month), (_, value) in ordered:
            change = None
            # A month-over-month change is only defined when the immediately
            # preceding calendar month is present.  Do not turn a gap (for
            # example Jan -> Mar) into a two-month rate and do not interpolate
            # a missing observation just to keep the heatmap dense.
            previous_key = None
            if ordered:
                previous_key = (item_year, item_month - 1) if item_month > 1 else (item_year - 1, 12)
            previous_month_present = previous_key in by_month if previous_key else False
            if previous_value not in (None, 0) and previous_month_present:
                change = (value / previous_value - 1) * 100
            zscore = None
            if change is not None and len(prior_changes) >= 12:
                sample = prior_changes[-24:]
                average = sum(sample) / len(sample)
                variance = sum((item - average) ** 2 for item in sample) / max(len(sample) - 1, 1)
                deviation = math.sqrt(variance)
                zscore = (change - average) / deviation if deviation > 1e-9 else 0.0
            if overview or item_year == year:
                result.append([f"{item_year}.{item_month:02d}", round(zscore, 2) if zscore is not None else None])
            if change is not None:
                prior_changes.append(change)
            previous_value = value
        return result


dashboard_data_service = DashboardDataService()


def build_dashboard_payload(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: Iterable[str] | None = None,
    scope: str | None = None,
    refresh: bool = False,
    allow_external: bool = False,
    timings: dict[str, float] | None = None,
) -> dict[str, Any]:
    return dashboard_data_service.build(
        commodity=commodity,
        year=year,
        period=period,
        chart_ids=chart_ids,
        scope=scope,
        refresh=refresh,
        allow_external=allow_external,
        timings=timings,
    )


def build_dashboard_coverage(
    *,
    commodity: str | None = None,
    year: int | str | None = None,
    periods: Iterable[str] | None = None,
    scope: str | None = None,
    service: DashboardDataService | None = None,
) -> dict[str, Any]:
    """Return a read-only chart/metric coverage matrix for operations and UI.

    This intentionally reuses the exact chart builder used by the page.  The
    endpoint therefore reports the same effective frequency and partial
    sections that a user will see, including annual fallbacks.
    """
    worker = service or dashboard_data_service
    selected_commodities = [
        str(commodity).strip()
    ] if commodity and str(commodity).strip() in ALL_COMMODITIES else list(ALL_COMMODITIES)
    overview = is_dashboard_overview_year(year)
    selected_year: int | str = OVERVIEW_YEAR_VALUE if overview else max(
        chart_history_start_year(),
        int(year or chart_current_year(worker.now_fn())),
    )
    selected_periods = [
        value for value in (periods or ("month", "quarter", "year"))
        if value in {"month", "quarter", "year"}
    ] or ["month", "quarter", "year"]
    items: list[dict[str, Any]] = []
    for item in selected_commodities:
        for period in selected_periods:
            payload = worker.build(
                commodity=item,
                year=selected_year,
                period=period,
                chart_ids=CHART_IDS,
                scope=scope,
                refresh=False,
                allow_external=False,
            )
            for chart_id, chart in (payload.get("charts") or {}).items():
                meta = chart.get("meta") or {}
                items.append({
                    "commodity": item,
                    "period": period,
                    "chartId": chart_id,
                    "coverage": meta.get("coverage", "unavailable"),
                    "requestedFrequency": meta.get("requestedFrequency"),
                    "effectiveFrequency": meta.get("effectiveFrequency", meta.get("frequency")),
                    "fallbackReason": meta.get("fallbackReason"),
                    "latestAvailableDate": meta.get("latestAvailableDate"),
                    "staleness": meta.get("staleness"),
                    "missingMetrics": meta.get("missingMetrics", []),
                    "metricCoverage": meta.get("metricCoverage", {}),
                    "sectionCoverage": meta.get("sectionCoverage", {}),
                    "sources": meta.get("source", ""),
                    "sourceUrls": meta.get("sourceUrls", []),
                    "evidenceIds": meta.get("evidenceIds", []),
                    "geoScope": meta.get("geoScope", "unknown"),
                    "qualityStatus": meta.get("qualityStatus", "valid"),
                    "qualityIssues": meta.get("qualityIssues", []),
                    "scoreVersion": meta.get("scoreVersion") or (meta.get("method") or {}).get("scoreVersion"),
                })
    return {
        "generatedAt": _now().isoformat(),
        "year": selected_year,
        "historyStart": f"{chart_history_start_year()}-01-01",
        "items": items,
    }


def _catalog_label(value: str) -> str:
    if value in COMMODITY_LABELS:
        return COMMODITY_LABELS[value]
    if any("\u4e00" <= char <= "\u9fff" for char in value):
        return value
    return value.replace("-", "_").replace("_", " ").title()


def _catalog_category(value: str) -> str:
    if value in ENERGY_COMMODITIES:
        return "energy"
    if value in CROP_COMMODITIES:
        return "agriculture"
    if value == "iron_ore":
        return "metal"
    return "other"


def _catalog_required_metrics(value: str) -> set[str]:
    # Keep the complete requirement list in the catalog so the UI can explain
    # which chart metrics are missing.  Products remain selectable even when
    # only a subset is currently present in MySQL.
    required = {"price", "imports", "exports", "supply", "demand", "inventory", "trade_flow", "usage"}
    if value in CROP_COMMODITIES:
        required.update({"weather_temperature", "weather_precipitation"})
    return required


def build_commodity_catalog(*, refresh: bool = False) -> list[dict[str, Any]]:
    """Return configured products and their database coverage summary.

    Catalog reads are database-only.  A short process cache avoids rebuilding
    the coverage summary on every page refresh; ``refresh=true`` bypasses that
    cache without contacting an upstream provider.
    """
    global _CATALOG_CACHE, _CATALOG_CACHE_AT
    now = _now()
    with _CATALOG_LOCK:
        if (
            not refresh
            and _CATALOG_CACHE_AT is not None
            and (now - _CATALOG_CACHE_AT).total_seconds() < _CATALOG_TTL_SECONDS
        ):
            return list(_CATALOG_CACHE)

        catalog: dict[str, dict[str, Any]] = {}

        def ensure(
            value: Any,
            *,
            source: str | None = None,
            metric: str | None = None,
            period: Any = None,
            unit: str | None = None,
            category: str | None = None,
            fetchable: bool = False,
        ) -> None:
            key = str(value or "").strip()
            if not key:
                return
            item = catalog.setdefault(key, {
                "value": key,
                "label": _catalog_label(key),
                "unit": unit or COMMODITY_UNITS.get(key, ""),
                "category": category or _catalog_category(key),
                "availableMetrics": set(),
                "metricYears": defaultdict(set),
                "recordDates": [],
                "sources": set(),
                "fetchable": False,
            })
            if source:
                item["sources"].add(source)
            if metric:
                item["availableMetrics"].add(metric)
                period_value = _parse_datetime(period)
                if period_value is not None:
                    item["metricYears"].setdefault(metric, set()).add(period_value.year)
                    item["recordDates"].append(period_value)
            if unit and not item["unit"]:
                item["unit"] = unit
            if category and item["category"] == "other":
                item["category"] = category
            item["fetchable"] = bool(item["fetchable"] or fetchable)

        for value in MARKET_PRICE_SPECS:
            ensure(
                value,
                unit=COMMODITY_UNITS.get(value),
                category=_catalog_category(value),
                fetchable=True,
            )

        database_url = os.getenv("DATABASE_URL", "").strip()
        if database_url:
            try:
                from sqlmodel import Session, select

                statement = select(
                    MaterialRecord.sub_category,
                    MaterialRecord.category,
                    MaterialRecord.metric_type,
                    MaterialRecord.source,
                    MaterialRecord.unit,
                    MaterialRecord.period,
                ).where(MaterialRecord.sub_category.is_not(None)).distinct()
                with Session(_dashboard_database_engine(database_url)) as session:
                    for row in session.exec(statement).all():
                        values = row._mapping if hasattr(row, "_mapping") else {}
                        ensure(
                            values.get("sub_category") if values else row[0],
                            source=(values.get("source") if values else row[3]),
                            metric=(values.get("metric_type") if values else row[2]),
                            period=(values.get("period") if values else row[5]),
                            unit=(values.get("unit") if values else row[4]),
                            category=(values.get("category") if values else row[1]),
                        )
            except Exception as exc:  # pragma: no cover - depends on local DB
                logger.warning("commodity catalog query failed: %s", type(exc).__name__)

        # An environment supplied list is still useful for a newly configured
        # adapter.  It remains selectable even when no record exists so the
        # chart can explain the unavailable state instead of hiding it.
        for value in os.getenv("DASHBOARD_COMMODITIES", "").split(","):
            ensure(value)

        result = []
        for item in sorted(catalog.values(), key=lambda entry: (entry["label"], entry["value"])):
            available_metrics = sorted(item["availableMetrics"] & CATALOG_METRICS)
            required = _catalog_required_metrics(item["value"])
            metric_years = item["metricYears"]
            # The selector's year range follows the primary price history.
            # A trade or weather metric can have a shorter official release
            # window without hiding a product's available price/pressure
            # charts from the ring control.
            available_years = sorted(year for year in set(metric_years.get("price", set())) if year >= chart_history_start_year())
            ready = "price" in available_metrics and chart_history_start_year() in available_years
            record_dates = [item for item in item["recordDates"] if item.year >= chart_history_start_year()]
            real_chart_ids = [
                chart_id
                for chart_id, chart_metrics in CHART_METRICS.items()
                if chart_metrics.issubset(set(available_metrics))
            ]
            result.append({
                "value": item["value"],
                "label": item["label"],
                "unit": item["unit"],
                "category": item["category"],
                "availableMetrics": available_metrics,
                "availableYears": available_years,
                "historyStart": f"{available_years[0]}-01-01" if available_years else None,
                "latestAvailableDate": max(record_dates).date().isoformat() if record_dates else None,
                "realChartIds": real_chart_ids,
                "sources": sorted(item["sources"]),
                "fetchable": bool(item["fetchable"]),
                "ready": ready,
                "missingMetrics": sorted(required - set(available_metrics)),
            })
        _CATALOG_CACHE = result
        _CATALOG_CACHE_AT = now
        return list(result)
