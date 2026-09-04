"""Database-backed map layer service.

The dashboard charts and the map deliberately share the same normalized
``material_records`` table.  This module is the map-specific projection of
those records: it adds coordinates, aggregation and a small, stable wire
contract without inventing observations when a source is empty. Normal trade
routes use only an explicit allocation to an enabled warehouse, an approved
Customs port fact, an approved registered province fact, or an approved
UN/LOCODE city/port provenance row. Natural gas uses the bundled
official-reference pipeline network instead of inventing a route from
country-level import/export totals.
"""

from __future__ import annotations

import json
import math
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy import text
from sqlmodel import SQLModel, Session, select

try:
    from server.material_store import (
        MaterialRecord,
        TradeWarehouseAllocation,
        TradeLogisticsEvent,
        TradeWarehouseMatchCandidate,
        WarehouseSourceRecord,
        WarehouseLocation,
        UNLocodeLocation,
        TradeLocationProvenance,
        TradeRouteImportBatch,
        TradeLocationAlias,
        TradeRouteFact,
        get_session,
    )
except ImportError:  # pragma: no cover - supports ``python server/main.py``
    from material_store import (
        MaterialRecord,
        TradeLogisticsEvent,
        TradeWarehouseAllocation,
        TradeWarehouseMatchCandidate,
        WarehouseLocation,
        WarehouseSourceRecord,
        UNLocodeLocation,
        TradeLocationProvenance,
        TradeRouteImportBatch,
        TradeLocationAlias,
        TradeRouteFact,
        get_session,
    )


class MapLayerUnavailable(LookupError):
    """Raised when a layer has no real database source yet."""


MAP_LAYER_CATALOG: tuple[dict[str, Any], ...] = (
    {"id": "base", "label": "行政边界", "kind": "polygon", "color": "#17477c", "defaultVisible": True, "alwaysVisible": True},
    {"id": "trade-route", "label": "贸易航线", "kind": "polyline", "color": "#02fff6", "defaultVisible": True},
    {"id": "price", "label": "价格涨跌", "kind": "surface", "color": "#ffab40", "defaultVisible": False},
    {"id": "supply-demand", "label": "供需缺口", "kind": "surface", "color": "#c56cff", "defaultVisible": False},
    {"id": "inventory", "label": "库存节点", "kind": "point", "color": "#69f0ae", "defaultVisible": True},
    {"id": "production", "label": "生产能力", "kind": "point", "color": "#8ccfff", "defaultVisible": False},
    {"id": "risk", "label": "灾害风险", "kind": "point", "color": "#ff5252", "defaultVisible": True},
    {"id": "weather", "label": "气象洋流", "kind": "point", "color": "#72d8ff", "defaultVisible": False},
    {"id": "label", "label": "重点标签", "kind": "label", "color": "#dffbff", "defaultVisible": True, "role": "auxiliary"},
)

MAP_LAYER_IDS = frozenset(item["id"] for item in MAP_LAYER_CATALOG)
BUSINESS_LAYER_IDS = frozenset(item["id"] for item in MAP_LAYER_CATALOG if item["id"] != "base" and item.get("role") != "auxiliary")
COMMODITY_LABELS = {
    "all": "综合物资",
    "crude_oil": "原油",
    "soybean": "大豆",
    "corn": "玉米",
    "iron_ore": "铁矿石",
    "natural_gas": "天然气",
}
# The NASA POWER rows are stored as crop-region observations rather than
# country rows.  These country codes are part of the ingestion definition for
# those two crop coordinates, allowing a country filter without geocoding an
# arbitrary point at request time.
CROP_REGION_COUNTRY = {"corn": "840", "soybean": "076"}
RISK_LEVEL_RANK = {
    "red": 4,
    "critical": 4,
    "high": 4,
    "orange": 3,
    "medium": 3,
    "moderate": 3,
    "yellow": 2,
    "green": 1,
    "low": 1,
}

# Customs aggregate exports expose a Chinese registered province, not a port
# or a UN/LOCODE.  These representative administrative points are used only
# as the explicit province endpoint for that aggregate.  The route payload
# carries the basis so the UI never presents this point as a physical port.
CHINA_PROVINCE_ENDPOINTS: dict[str, dict[str, Any]] = {
    "11": {"adcode": "110000", "name": "北京市", "lon": 116.405285, "lat": 39.904989},
    "12": {"adcode": "120000", "name": "天津市", "lon": 117.190182, "lat": 39.125596},
    "13": {"adcode": "130000", "name": "河北省", "lon": 114.502461, "lat": 38.045474},
    "14": {"adcode": "140000", "name": "山西省", "lon": 112.549248, "lat": 37.857014},
    "15": {"adcode": "150000", "name": "内蒙古自治区", "lon": 111.670801, "lat": 40.818311},
    "21": {"adcode": "210000", "name": "辽宁省", "lon": 123.429096, "lat": 41.796767},
    "22": {"adcode": "220000", "name": "吉林省", "lon": 125.324500, "lat": 43.886841},
    "23": {"adcode": "230000", "name": "黑龙江省", "lon": 126.642464, "lat": 45.756967},
    "31": {"adcode": "310000", "name": "上海市", "lon": 121.472644, "lat": 31.231706},
    "32": {"adcode": "320000", "name": "江苏省", "lon": 118.767413, "lat": 32.041544},
    "33": {"adcode": "330000", "name": "浙江省", "lon": 120.153576, "lat": 30.287459},
    "34": {"adcode": "340000", "name": "安徽省", "lon": 117.283042, "lat": 31.861190},
    "35": {"adcode": "350000", "name": "福建省", "lon": 119.306239, "lat": 26.075302},
    "36": {"adcode": "360000", "name": "江西省", "lon": 115.892151, "lat": 28.676493},
    "37": {"adcode": "370000", "name": "山东省", "lon": 117.000923, "lat": 36.675807},
    "41": {"adcode": "410000", "name": "河南省", "lon": 113.665412, "lat": 34.757975},
    "42": {"adcode": "420000", "name": "湖北省", "lon": 114.298572, "lat": 30.584355},
    "43": {"adcode": "430000", "name": "湖南省", "lon": 112.982279, "lat": 28.194090},
    "44": {"adcode": "440000", "name": "广东省", "lon": 113.280637, "lat": 23.125178},
    "45": {"adcode": "450000", "name": "广西壮族自治区", "lon": 108.320004, "lat": 22.824020},
    "46": {"adcode": "460000", "name": "海南省", "lon": 110.331190, "lat": 20.031971},
    "50": {"adcode": "500000", "name": "重庆市", "lon": 106.504962, "lat": 29.533155},
    "51": {"adcode": "510000", "name": "四川省", "lon": 104.065735, "lat": 30.659462},
    "52": {"adcode": "520000", "name": "贵州省", "lon": 106.713478, "lat": 26.578343},
    "53": {"adcode": "530000", "name": "云南省", "lon": 102.712251, "lat": 25.040609},
    "54": {"adcode": "540000", "name": "西藏自治区", "lon": 91.132212, "lat": 29.660361},
    "61": {"adcode": "610000", "name": "陕西省", "lon": 108.948024, "lat": 34.263161},
    "62": {"adcode": "620000", "name": "甘肃省", "lon": 103.823557, "lat": 36.058039},
    "63": {"adcode": "630000", "name": "青海省", "lon": 101.778916, "lat": 36.623178},
    "64": {"adcode": "640000", "name": "宁夏回族自治区", "lon": 106.278179, "lat": 38.466370},
    "65": {"adcode": "650000", "name": "新疆维吾尔自治区", "lon": 87.617733, "lat": 43.792818},
    "71": {"adcode": "710000", "name": "台湾省", "lon": 121.509062, "lat": 25.044332},
    "81": {"adcode": "810000", "name": "香港特别行政区", "lon": 114.173355, "lat": 22.320048},
    "82": {"adcode": "820000", "name": "澳门特别行政区", "lon": 113.549090, "lat": 22.198951},
}
PROVINCE_ROUTE_TYPES = frozenset({
    "registered_province",
    "registered-province",
    "customs_province",
    "province",
    "注册地省份",
})


def _route_fact_location_type(fact: Any) -> str:
    token = str(_row_value(fact, "location_type", "locationType", default="port") or "port").strip().casefold()
    return "registered_province" if token in {value.casefold() for value in PROVINCE_ROUTE_TYPES} else "port"


def _province_code_key(value: Any) -> str:
    token = str(value or "").strip().upper()
    if token.startswith("CN-"):
        token = token[3:]
    if token.endswith(".0"):
        token = token[:-2]
    digits = "".join(character for character in token if character.isascii() and character.isdigit())
    if not digits:
        return ""
    return digits[:2].zfill(2) if len(digits) > 2 else digits.zfill(2)


def _province_name_key(value: Any) -> str:
    token = str(value or "").strip().casefold()
    for suffix in ("特别行政区", "维吾尔自治区", "壮族自治区", "回族自治区", "自治区", "省", "市"):
        if token.endswith(suffix.casefold()):
            return token[: -len(suffix)]
    return token


def _province_matches_node(node: Mapping[str, Any], requested: str | None) -> bool:
    if not requested:
        return True
    wanted = str(requested).strip().casefold()
    wanted_code = _province_code_key(requested)
    candidates = [
        node.get("provinceCode"),
        node.get("province_code"),
        node.get("province"),
        node.get("name"),
        node.get("locationCode"),
    ]
    for candidate in candidates:
        raw = str(candidate or "").strip().casefold()
        if raw == wanted or (wanted_code and _province_code_key(candidate) == wanted_code):
            return True
        if raw and _province_name_key(raw) == _province_name_key(wanted):
            return True
    return False

# World-atlas uses UN M49 identifiers.  These are representative country
# points (not fabricated observations) used to place country-level records.
# The set covers every high-volume country in the currently loaded Comtrade
# data and common test/operational countries; unresolved codes are reported.
COUNTRY_CENTERS: dict[str, tuple[str, float, float]] = {
    "004": ("阿富汗", 67.71, 33.94), "008": ("阿尔巴尼亚", 20.07, 41.15), "012": ("阿尔及利亚", 2.63, 28.16),
    "024": ("安哥拉", 17.87, -11.20), "032": ("阿根廷", -63.62, -38.42), "036": ("澳大利亚", 134.49, -25.73),
    "040": ("奥地利", 14.12, 47.59), "044": ("巴哈马", -77.40, 25.03), "048": ("巴林", 50.55, 26.07),
    "050": ("孟加拉国", 90.36, 23.68), "051": ("亚美尼亚", 44.95, 40.07), "056": ("比利时", 4.67, 50.64),
    "068": ("玻利维亚", -64.69, -16.71), "072": ("博茨瓦纳", 24.68, -22.33), "076": ("巴西", -51.93, -10.81),
    "084": ("伯利兹", -88.50, 17.19), "090": ("所罗门群岛", 159.20, -9.65), "100": ("保加利亚", 25.49, 42.73),
    "104": ("缅甸", 96.71, 19.20), "108": ("布隆迪", 29.92, -3.37), "112": ("白俄罗斯", 27.95, 53.71),
    "116": ("柬埔寨", 104.99, 12.57), "120": ("喀麦隆", 12.35, 5.66), "124": ("加拿大", -106.35, 56.13),
    "140": ("中非共和国", 20.94, 6.61), "144": ("斯里兰卡", 80.77, 7.87), "148": ("乍得", 18.73, 15.45),
    "152": ("智利", -71.54, -35.68), "156": ("中国", 104.20, 35.80), "158": ("中国台湾", 120.96, 23.70),
    "170": ("哥伦比亚", -73.78, 4.57), "178": ("刚果共和国", 15.83, -0.23), "180": ("刚果民主共和国", 23.65, -2.88),
    "188": ("哥斯达黎加", -84.07, 9.75), "192": ("古巴", -79.47, 21.52), "196": ("塞浦路斯", 33.43, 35.13),
    "203": ("捷克", 15.47, 49.82), "204": ("贝宁", 2.32, 9.31), "208": ("丹麦", 9.50, 56.26),
    "214": ("多米尼加", -70.16, 18.74), "218": ("厄瓜多尔", -78.18, -1.42), "222": ("萨尔瓦多", -88.90, 13.79),
    "226": ("赤道几内亚", 10.42, 1.65), "231": ("埃塞俄比亚", 39.60, 8.63), "232": ("厄立特里亚", 39.78, 15.18),
    "233": ("爱沙尼亚", 25.79, 58.60), "242": ("斐济", 178.07, -17.71), "246": ("芬兰", 26.27, 64.52),
    "250": ("法国", 2.21, 46.23), "262": ("吉布提", 42.59, 11.83), "266": ("加蓬", 11.61, -0.80),
    "268": ("格鲁吉亚", 43.50, 42.32), "270": ("冈比亚", -15.31, 13.44), "276": ("德国", 10.45, 51.16),
    "288": ("加纳", -1.02, 7.95), "300": ("希腊", 22.96, 39.07), "320": ("危地马拉", -90.23, 15.78),
    "324": ("几内亚", -9.70, 9.95), "328": ("圭亚那", -58.93, 4.86), "340": ("洪都拉斯", -86.24, 14.82),
    "348": ("匈牙利", 19.50, 47.16), "352": ("冰岛", -19.02, 64.96), "356": ("印度", 78.96, 20.59),
    "360": ("印度尼西亚", 117.42, -2.22), "364": ("伊朗", 53.69, 32.43), "368": ("伊拉克", 43.68, 33.22),
    "376": ("以色列", 34.85, 31.05), "380": ("意大利", 12.57, 41.87), "384": ("科特迪瓦", -5.55, 7.54),
    "392": ("日本", 138.25, 36.20), "398": ("哈萨克斯坦", 67.29, 48.02), "400": ("约旦", 36.24, 30.59),
    "404": ("肯尼亚", 37.91, 0.18), "408": ("朝鲜", 127.51, 40.34), "410": ("韩国", 127.77, 35.91),
    "414": ("科威特", 47.48, 29.31), "417": ("吉尔吉斯斯坦", 74.77, 41.20), "418": ("老挝", 102.50, 19.86),
    "422": ("黎巴嫩", 35.86, 33.87), "426": ("莱索托", 28.23, -29.61), "430": ("利比里亚", -9.43, 6.43),
    "434": ("利比亚", 17.23, 26.34), "440": ("立陶宛", 23.88, 55.17), "450": ("马达加斯加", 46.87, -18.77),
    "454": ("马拉维", 34.30, -13.25), "458": ("马来西亚", 101.98, 4.21), "466": ("马里", -3.52, 17.57),
    "478": ("毛里塔尼亚", -10.94, 21.01), "484": ("墨西哥", -102.55, 23.63), "496": ("蒙古", 103.85, 46.86),
    "504": ("摩洛哥", -7.09, 31.79), "508": ("莫桑比克", 35.53, -17.27), "512": ("阿曼", 55.98, 20.26),
    "516": ("纳米比亚", 18.49, -22.96), "524": ("尼泊尔", 84.12, 28.39), "528": ("荷兰", 5.29, 52.13),
    "554": ("新西兰", 172.63, -41.32), "562": ("尼日尔", 8.08, 17.61), "566": ("尼日利亚", 8.68, 9.08),
    "578": ("挪威", 8.47, 60.47), "586": ("巴基斯坦", 69.35, 30.38), "591": ("巴拿马", -80.78, 8.54),
    "598": ("巴布亚新几内亚", 143.96, -6.31), "604": ("秘鲁", -75.02, -9.19), "608": ("菲律宾", 121.77, 12.88),
    "616": ("波兰", 19.15, 52.10), "620": ("葡萄牙", -8.22, 39.40), "624": ("几内亚比绍", -15.18, 11.80),
    "626": ("东帝汶", 125.73, -8.87), "634": ("卡塔尔", 51.18, 25.35), "642": ("罗马尼亚", 24.97, 45.94),
    "643": ("俄罗斯", 99.00, 61.52), "646": ("卢旺达", 29.87, -1.94), "682": ("沙特阿拉伯", 45.08, 23.89),
    "686": ("塞内加尔", -14.45, 14.50), "688": ("塞尔维亚", 21.01, 44.02), "694": ("塞拉利昂", -11.78, 8.56), "702": ("新加坡", 103.82, 1.35),
    "703": ("斯洛伐克", 19.70, 48.67), "704": ("越南", 108.28, 14.06), "705": ("斯洛文尼亚", 14.99, 46.15),
    "706": ("索马里", 46.20, 5.15), "710": ("南非", 24.68, -30.56), "716": ("津巴布韦", 29.15, -19.02),
    "724": ("西班牙", -3.75, 40.46), "728": ("南苏丹", 30.25, 7.86), "729": ("苏丹", 30.22, 15.50),
    "740": ("苏里南", -56.03, 4.13), "748": ("斯威士兰", 31.47, -26.52), "752": ("瑞典", 18.64, 60.13),
    "756": ("瑞士", 8.23, 46.82), "760": ("叙利亚", 38.996, 35.01), "762": ("塔吉克斯坦", 71.28, 38.86),
    "764": ("泰国", 100.99, 15.87), "768": ("多哥", 1.17, 8.62), "780": ("特立尼达和多巴哥", -61.22, 10.47),
    "784": ("阿联酋", 53.85, 23.42), "788": ("突尼斯", 9.54, 33.89), "792": ("土耳其", 35.24, 38.96),
    "795": ("土库曼斯坦", 59.56, 39.07), "800": ("乌干达", 32.29, 1.37), "804": ("乌克兰", 31.17, 48.38),
    "807": ("北马其顿", 21.75, 41.61), "818": ("埃及", 30.80, 26.82), "826": ("英国", -3.44, 55.38),
    "834": ("坦桑尼亚", 34.89, -6.31), "840": ("美国", -99.00, 38.00), "854": ("布基纳法索", -1.56, 12.24),
    "858": ("乌拉圭", -55.77, -32.52), "860": ("乌兹别克斯坦", 63.85, 41.38), "862": ("委内瑞拉", -66.59, 7.12),
    "887": ("也门", 47.59, 15.55), "894": ("赞比亚", 27.85, -13.13),
    # Small states and legacy Comtrade M49 codes present in the loaded
    # bilateral data.  They use a representative country/territory point;
    # records with no recognized code continue to be reported as warnings.
    "028": ("安提瓜和巴布达", -61.80, 17.06), "031": ("阿塞拜疆", 47.58, 40.14), "344": ("中国香港", 114.17, 22.32), "842": ("美国", -99.00, 38.00),
    "052": ("巴巴多斯", -59.54, 13.19), "070": ("波斯尼亚和黑塞哥维那", 17.68, 44.17),
    "096": ("文莱", 114.73, 4.54), "132": ("佛得角", -23.51, 15.12),
    "136": ("开曼群岛", -81.25, 19.32), "191": ("克罗地亚", 15.96, 45.10),
    "234": ("法罗群岛", -6.88, 62.01), "251": ("法国（本土）", 2.21, 46.23),
    "258": ("法属波利尼西亚", -149.56, -17.65), "275": ("巴勒斯坦", 35.26, 31.95),
    "296": ("基里巴斯", 173.00, 1.87), "372": ("爱尔兰", -8.24, 53.41),
    "388": ("牙买加", -77.30, 18.11), "446": ("中国澳门", 113.54, 22.20),
    "462": ("马尔代夫", 73.22, 3.20), "470": ("马耳他", 14.38, 35.94),
    "480": ("毛里求斯", 57.55, -20.35), "490": ("蒙特塞拉特", -62.19, 16.74),
    "498": ("摩尔多瓦", 28.37, 47.19), "499": ("黑山", 19.26, 42.71),
    "520": ("瑙鲁", 166.93, -0.52), "527": ("荷属安的列斯（旧）", -69.00, 12.20),
    "531": ("库拉索", -68.99, 12.17), "533": ("阿鲁巴", -69.97, 12.52),
    "540": ("新喀里多尼亚", 165.62, -21.28), "558": ("尼加拉瓜", -85.21, 12.87),
    "579": ("挪威（旧代码）", 8.47, 60.47), "583": ("密克罗尼西亚联邦", 158.22, 6.89),
    "584": ("马绍尔群岛", 171.18, 7.13), "585": ("帕劳", 134.57, 7.51),
    "600": ("巴拉圭", -58.44, -23.44), "636": ("波多黎各", -66.46, 18.22),
    "659": ("圣基茨和尼维斯", -62.78, 17.34), "662": ("圣卢西亚", -60.98, 13.91),
    "670": ("圣文森特和格林纳丁斯", -61.20, 13.16), "678": ("圣多美和普林西比", 6.61, 0.19),
    "699": ("印度（旧代码）", 78.96, 20.59), "757": ("瑞士（旧代码）", 8.23, 46.82),
    "776": ("汤加", -175.20, -21.18), "796": ("特克斯和凯科斯群岛", -71.80, 21.70),
    "798": ("图瓦卢", 179.20, -8.52), "882": ("萨摩亚", -172.10, -13.76),
}
COUNTRY_CODE_ALIASES = {
    # ISO 3166-1 alpha-2 aliases used by material_records.geo_ref.
    "US": "840", "CN": "156", "RU": "643", "AU": "036", "BR": "076", "IN": "356", "ZA": "710",
    "CA": "124", "MX": "484", "AR": "032", "CL": "152", "CO": "170", "PE": "604", "GB": "826", "IE": "372",
    "FR": "250", "DE": "276", "ES": "724", "PT": "620", "IT": "380", "NL": "528", "BE": "056", "CH": "756",
    "AT": "040", "DK": "208", "SE": "752", "NO": "578", "FI": "246", "PL": "616", "CZ": "203", "HU": "348",
    "RO": "642", "GR": "300", "TR": "792", "UA": "804", "IL": "376", "SA": "682", "AE": "784", "EG": "818",
    "IR": "364", "IQ": "368", "PK": "586", "BD": "050", "ID": "360", "MY": "458", "TH": "764", "VN": "704",
    "PH": "608", "KR": "410", "JP": "392", "SG": "702", "NZ": "554", "NG": "566", "KE": "404", "ET": "231",
}
COUNTRY_NAME_ALIASES = {
    "UNITED STATES": "840", "USA": "840", "AMERICA": "840", "美国": "840",
    "CHINA": "156", "PRC": "156", "中国": "156",
    "RUSSIA": "643", "RUSSIAN FEDERATION": "643",
    "AUSTRALIA": "036", "BRAZIL": "076", "INDIA": "356",
    "SOUTH AFRICA": "710", "SINGAPORE": "702", "CANADA": "124", "MEXICO": "484", "ARGENTINA": "032", "CHILE": "152",
    "GERMANY": "276", "FRANCE": "250", "SPAIN": "724", "ITALY": "380", "NETHERLANDS": "528", "BELGIUM": "056",
    "SWITZERLAND": "756", "AUSTRIA": "040", "UNITED KINGDOM": "826", "JAPAN": "392", "SOUTH KOREA": "410", "KOREA": "410",
    "SAUDI ARABIA": "682", "UNITED ARAB EMIRATES": "784", "TURKEY": "792", "INDONESIA": "360", "MALAYSIA": "458", "THAILAND": "764",
    "VIETNAM": "704", "PHILIPPINES": "608", "NEW ZEALAND": "554", "NIGERIA": "566", "KENYA": "404", "EGYPT": "818",
}
# Industry imports contain the same country under source-native names as well
# as the shorter aliases above.  Keep these aliases beside the map resolver so
# every layer can collapse them to one M49 identity before filtering/grouping.
COUNTRY_CODE_ALIASES.update({
    "AD": "020", "AF": "004", "AG": "028", "AI": "660", "AQ": "010", "AS": "016", "AW": "533",
    "BA": "070", "BB": "052", "BD": "050", "BF": "854", "BG": "100", "BH": "048", "BI": "108", "BJ": "204",
    "BL": "652", "BM": "060", "BN": "096", "BO": "068", "BQ": "535", "BS": "044", "BT": "064", "BV": "074",
    "BW": "072", "BY": "112", "BZ": "084", "CC": "166", "CD": "180", "CF": "140", "CG": "178", "CI": "384",
    "CK": "184", "CM": "120", "CO": "170", "CR": "188", "CU": "192", "CV": "132", "CW": "531", "CX": "162",
    "DJ": "262", "DM": "212", "DO": "214", "DZ": "012", "EH": "732", "ER": "232", "ET": "231", "FJ": "242",
    "FK": "238", "FM": "583", "FO": "234", "GA": "266", "GD": "308", "GF": "254", "GG": "831", "GH": "288",
    "GI": "292", "GL": "304", "GM": "270", "GN": "324", "GP": "312", "GQ": "226", "GS": "239", "GT": "320",
    "GU": "316", "GW": "624", "GY": "328", "HK": "344", "HM": "334", "HT": "332", "IM": "833", "IO": "086",
    "JE": "832", "JM": "388", "JO": "400", "KI": "296", "KM": "174", "KN": "659", "KP": "408", "KW": "414",
    "KY": "136", "KZ": "398", "LC": "662", "LI": "438", "LK": "144", "LR": "430", "LS": "426", "LU": "442",
    "LV": "428", "LY": "434", "MA": "504", "MC": "492", "MD": "498", "ME": "499", "MF": "663", "MG": "450",
    "MH": "584", "MK": "807", "ML": "466", "MM": "104", "MN": "496", "MO": "446", "MP": "580", "MQ": "474",
    "MR": "478", "MS": "500", "MT": "470", "MU": "480", "MV": "462", "MW": "454", "MZ": "508", "NA": "516",
    "NC": "540", "NE": "562", "NF": "574", "NI": "558", "NL": "528", "NR": "520", "NU": "570", "PA": "591",
    "PF": "258", "PG": "598", "PM": "666", "PN": "612", "PR": "630", "PW": "585", "RE": "638", "RW": "646",
    "SB": "090", "SC": "690", "SH": "654", "SJ": "744", "SL": "694", "SM": "674", "SN": "686", "SO": "706",
    "SS": "728", "ST": "678", "SX": "534", "SZ": "748", "TC": "796", "TD": "148", "TF": "260", "TG": "768",
    "TH": "764", "TK": "772", "TL": "626", "TM": "795", "TN": "788", "TO": "776", "TR": "792", "TV": "798",
    "TZ": "834", "UG": "800", "UM": "581", "VA": "336", "VC": "670", "VG": "092", "VI": "850", "VU": "548",
    "WF": "876", "WS": "882", "YE": "887", "YT": "175",
})
COUNTRY_NAME_ALIASES.update({
    "AFGHANISTAN": "004", "ALBANIA": "008", "ALGERIA": "012", "ANGOLA": "024", "ANTARCTICA": "010",
    "ANTIGUA AND BARBUDA": "028", "ARMENIA": "051", "AZERBAIJAN": "031", "BAHAMAS, THE": "044", "BAHRAIN": "048",
    "BANGLADESH": "050", "BARBADOS": "052", "BELARUS": "112", "BELIZE": "084", "BENIN": "204", "BHUTAN": "064",
    "BOLIVIA": "068", "BOSNIA AND HERZEGOVINA": "070", "BOTSWANA": "072", "BULGARIA": "100", "BURKINA FASO": "854",
    "BURMA": "104", "BURUNDI": "108", "CAMBODIA": "116", "CAMEROON": "120", "COLOMBIA": "170",
    "CONGO (BRAZZAVILLE)": "178", "CONGO (KINSHASA)": "180", "COTE D'IVOIRE": "384", "CÔTE D'IVOIRE": "384",
    "CÔTE D’IVOIRE": "384", "CROATIA": "191", "CUBA": "192", "CYPRUS": "196", "CZECH REPUBLIC": "203", "CZECHIA": "203",
    "DEMOCRATIC REPUBLIC OF THE CONGO": "180", "DENMARK": "208", "DOMINICA": "212", "DOMINICAN REPUBLIC": "214",
    "DR CONGO": "180", "ECUADOR": "218", "EL SALVADOR": "222", "ERITREA": "232", "ESTONIA": "233", "ESWATINI": "748",
    "ETHIOPIA": "231", "FIJI": "242", "FIJI ISLANDS": "242", "FINLAND": "246", "FRENCH GUIANA": "254", "GABON": "266",
    "GAMBIA, THE": "270", "GEORGIA": "268", "GHANA": "288", "GREECE": "300", "GREENLAND": "304", "GUATEMALA": "320",
    "GUINEA": "324", "GUINEA-BISSAU": "624", "GUYANA": "328", "HAITI": "332", "HONDURAS": "340", "HUNGARY": "348",
    "ICELAND": "352", "IRAN": "364", "IRAQ": "368", "IRELAND": "372", "ISRAEL": "376", "JAMAICA": "388", "JORDAN": "400",
    "KAZAKHSTAN": "398", "KOREA, NORTH": "408", "KOREA, SOUTH": "410", "KOSOVO": "383", "KYRGYZSTAN": "417", "LAOS": "418",
    "LEBANON": "422", "LESOTHO": "426", "LIBERIA": "430", "LIBYA": "434", "LITHUANIA": "440", "LUXEMBOURG": "442",
    "MACEDONIA": "807", "MADAGASCAR": "450", "MALAWI": "454", "MALI": "466", "MAURITANIA": "478", "MONGOLIA": "496",
    "MONTENEGRO": "499", "MOROCCO": "504", "MOZAMBIQUE": "508", "MYANMAR": "104", "MYANMAR/BURMA": "104", "NAMIBIA": "516",
    "NAURU": "520", "NEPAL": "524", "NEW CALEDONIA": "540", "NICARAGUA": "558", "NIGER": "562", "NORTH KOREA": "408",
    "NORTH MACEDONIA": "807", "NORWAY": "578", "OMAN": "512", "PAKISTAN": "586", "PALAU": "585", "PANAMA": "591",
    "PAPUA NEW GUINEA": "598", "PARAGUAY": "600", "PEOPLE'S REPUBLIC OF CHINA": "156", "PERU": "604", "POLAND": "616",
    "PORTUGAL": "620", "QATAR": "634", "REPUBLIC OF THE CONGO": "178", "ROMANIA": "642", "RWANDA": "646",
    "SAINT KITTS AND NEVIS": "659", "SAINT LUCIA": "662", "SAINT VINCENT AND THE GRENADINES": "670", "SENEGAL": "686",
    "SERBIA": "688", "SIERRA LEONE": "694", "SLOVAKIA": "703", "SLOVENIA": "705", "SOLOMON ISLANDS": "090", "SOMALIA": "706",
    "SRI LANKA": "144", "SUDAN": "729", "SURINAME": "740", "SVALBARD AND JAN MAYEN": "744", "SWAZILAND": "748", "SWEDEN": "752",
    "SYRIA": "760", "TAIWAN": "158", "TAJIKISTAN": "762", "TANZANIA": "834", "TOGO": "768", "TRINIDAD AND TOBAGO": "780",
    "TUNISIA": "788", "TURKMENISTAN": "795", "UGANDA": "800", "UKRAINE": "804", "UNITED REPUBLIC OF TANZANIA": "834",
    "UNITED STATES OF AMERICA": "840", "URUGUAY": "858", "UZBEKISTAN": "860", "VANUATU": "548", "VENEZUELA": "862",
    "WESTERN SAHARA": "732", "ZAMBIA": "894", "ZIMBABWE": "716",
})
# Comtrade annual totals use M49 code ``0`` (or a localized "world" label)
# when no bilateral partner is requested. It is an aggregate node rather than
# a country, so keep it separate from ``COUNTRY_CENTERS`` and label routes
# using it as a country-level aggregate in the UI.
WORLD_TRADE_CENTER = {"code": "WORLD", "name": "全球贸易总计", "lon": 0.0, "lat": 20.0}
ISO3_TO_M49 = {
    "AFG": "004", "AGO": "024", "ARG": "032", "AUS": "036", "AUT": "040", "BEL": "056", "BOL": "068", "BRA": "076", "CAN": "124", "CHL": "152", "CHN": "156", "COL": "170", "COD": "180", "COG": "178", "CZE": "203", "DEU": "276", "DNK": "208", "DZA": "012", "ECU": "218", "EGY": "818", "ESP": "724", "ETH": "231", "FIN": "246", "FJI": "242", "FRA": "250", "GBR": "826", "GHA": "288", "GRC": "300", "HND": "340", "HUN": "348", "IDN": "360", "IND": "356", "IRN": "364", "IRQ": "368", "ISR": "376", "ITA": "380", "JPN": "392", "KAZ": "398", "KEN": "404", "KHM": "116", "KOR": "410", "KWT": "414", "LAO": "418", "LBR": "430", "LBY": "434", "LKA": "144", "MAR": "504", "MEX": "484", "MMR": "104", "MNG": "496", "MYS": "458", "NGA": "566", "NLD": "528", "NOR": "578", "NZL": "554", "OMN": "512", "PAK": "586", "PER": "604", "PHL": "608", "PNG": "598", "POL": "616", "PRT": "620", "QAT": "634", "ROU": "642", "RUS": "643", "SAU": "682", "SDN": "729", "SEN": "686", "SGP": "702", "SOM": "706", "SWE": "752", "THA": "764", "TUR": "792", "TZA": "834", "UGA": "800", "UKR": "804", "URY": "858", "USA": "840", "UZB": "860", "VEN": "862", "VNM": "704", "YEM": "887", "ZAF": "710", "ZMB": "894", "ZWE": "716",
}


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
    return {}


def _warning_details(layer_id: str, warnings: Iterable[str]) -> list[dict[str, Any]]:
    """Turn human-readable diagnostics into stable, inspectable warning rows."""
    details: list[dict[str, Any]] = []
    for message in dict.fromkeys(str(value) for value in warnings if str(value).strip()):
        lowered = message.casefold()
        if "省级筛选" in message or "省级字段" in message:
            code = "province_filter_not_supported"
        elif "gdacs" in lowered:
            code = "gdacs_filter_or_coordinate_warning"
        elif "气象" in message or "nasa power" in lowered or "openmeteo" in lowered:
            code = "weather_record_warning"
        elif "经纬度" in message or "坐标" in message:
            code = "invalid_coordinates"
        elif "天然气" in message:
            code = "natural_gas_country_aggregate"
        elif "未关联" in message or "未绘制" in message:
            code = "records_not_rendered"
        else:
            code = "layer_warning"
        details.append({"code": code, "layerId": layer_id, "message": message})
    return details[:20]


def _row_value(row: Any, *keys: str, default: Any = None) -> Any:
    """Read a SQLModel row or a mapping without coupling map logic to ORM."""
    for key in keys:
        if isinstance(row, Mapping) and key in row:
            value = row.get(key)
        else:
            value = getattr(row, key, None)
        if value is not None:
            return value
    return default


def _normalized_unit(value: Any) -> str:
    return str(value or "").strip().casefold()


def _is_active_warehouse(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().casefold() not in {
        "0", "false", "no", "n", "inactive", "disabled", "停用", "禁用",
    }


def _is_approved_mapping(value: Any, *, default: str = "approved") -> bool:
    """Return whether a persisted mapping has an explicitly approved state.

    Importers reject unknown review tokens, but the map is also read by older
    deployments and direct SQL maintenance.  Treating an unknown token as
    approved would make a typo or a partially reviewed row draw a route, so
    the renderer follows a fail-closed policy here as well.
    """
    status = str(default if value is None or str(value).strip() == "" else value).strip().casefold()
    return status in {"approved", "applied", "已审核", "已应用", "确认", "已确认", "通过"}


def _explicit_trade_measure(value: Any) -> str | None:
    """Normalize a stored measure token without coercing unknown values."""
    token = str(value or "").strip().casefold()
    if not token:
        return None
    aliases = {
        "amount": "value",
        "trade_value": "value",
        "tradevalue": "value",
        "money": "value",
        "货值": "value",
        "金额": "value",
        "volume": "quantity",
        "physical": "quantity",
        "数量": "quantity",
        "实物": "quantity",
    }
    token = aliases.get(token, token)
    return token if token in TRADE_MEASURE_VALUES else None


def _is_export_flow(value: Any) -> bool:
    flow = str(value or "imports").strip().casefold()
    return flow in {"export", "exports", "x", "e", "re-export", "reexports", "出口", "出库"} or "export" in flow


TRADE_MEASURE_VALUES = frozenset({"quantity", "value"})
_TRADE_VALUE_UNITS = frozenset({
    "usd", "us dollar", "us dollars", "dollar", "dollars", "$",
    "cny", "rmb", "yuan", "eur", "euro", "jpy", "gbp", "currency",
    "元", "人民币", "美元", "欧元", "日元", "英镑", "万元", "亿元",
})
_TRADE_QUANTITY_UNITS = frozenset({
    "kg", "kilogram", "kilograms", "g", "gram", "grams",
    "t", "ton", "tons", "tonne", "tonnes", "metric_ton", "metric ton",
    "mt", "kt", "kilotonne", "kilotonnes", "万吨", "吨", "公斤", "千吨",
})
_NATURAL_GAS_VOLUME_UNITS = frozenset({
    "m3", "m³", "m^3", "cubic meter", "cubic meters", "cubic metre", "cubic metres",
    "million_m3", "million m3", "million cubic meters", "million cubic metres", "mcm",
    "bcm", "billion m3", "billion cubic meters", "billion cubic metres",
    "mmcf", "mmcf/d", "mcf", "mcf/d", "bcf", "bcf/d", "tcf", "tcf/d",
})
NATURAL_GAS_DETAIL_NOTE = "天然气管道运算无法统计详细位置"
NATURAL_GAS_ROUTE_SOURCE = "natural_gas_aggregate"
NATURAL_GAS_PIPELINE_ROUTE_SOURCE = "official_pipeline_reference"
NATURAL_GAS_PIPELINE_REPRESENTATION = "pipeline_network"
NATURAL_GAS_PIPELINE_DETAIL_LEVEL = "schematic_pipeline"
NATURAL_GAS_PIPELINE_DATA_PATH = Path(__file__).with_name("natural_gas_pipelines.json")
_NATURAL_GAS_SOURCE_PRIORITY = {
    "eia": 0,
    "jodi": 1,
    "comtrade": 2,
    "customs_cn": 3,
}

_pipeline_reference_cache: dict[str, Any] | None = None


def _natural_gas_pipeline_reference() -> dict[str, Any]:
    """Load the read-only, bundled natural-gas pipeline reference dataset."""
    global _pipeline_reference_cache
    if _pipeline_reference_cache is not None:
        return _pipeline_reference_cache
    try:
        with NATURAL_GAS_PIPELINE_DATA_PATH.open("r", encoding="utf-8") as handle:
            parsed = json.load(handle)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        parsed = {}
    _pipeline_reference_cache = parsed if isinstance(parsed, dict) else {}
    return _pipeline_reference_cache


def _normalize_trade_measure(value: Any) -> str:
    normalized = str(value or "quantity").strip().casefold()
    aliases = {
        "amount": "value",
        "trade_value": "value",
        "tradevalue": "value",
        "money": "value",
        "货值": "value",
        "金额": "value",
        "volume": "quantity",
        "physical": "quantity",
        "数量": "quantity",
        "实物": "quantity",
    }
    normalized = aliases.get(normalized, normalized)
    return normalized if normalized in TRADE_MEASURE_VALUES else "quantity"


def _trade_measure_type(unit: Any, metadata: Mapping[str, Any] | None = None) -> str | None:
    """Classify a normalized trade record without mixing money and volume."""
    metadata = metadata or {}
    normalized_unit = str(unit or "").strip().casefold()
    inferred_from_unit: str | None = None
    if normalized_unit in _TRADE_VALUE_UNITS or normalized_unit.startswith((
        "usd", "eur", "cny", "rmb", "jpy", "gbp", "元", "人民币", "美元", "欧元", "日元", "英镑",
    )):
        inferred_from_unit = "value"
    elif normalized_unit in _TRADE_QUANTITY_UNITS or any(token in normalized_unit for token in ("ton", "tonne", "metric", "kilogram", "kg", "吨", "公斤")):
        inferred_from_unit = "quantity"
    explicit = (
        metadata.get("measure") or metadata.get("measureType")
        or metadata.get("tradeMeasure") or metadata.get("trade_measure")
        or metadata.get("valueType")
    )
    if explicit:
        candidate = str(explicit).strip().casefold()
        if candidate in TRADE_MEASURE_VALUES or candidate in {
            "amount", "trade_value", "tradevalue", "money", "货值", "金额",
            "volume", "physical", "数量", "实物",
        }:
            explicit_measure = _normalize_trade_measure(candidate)
            if inferred_from_unit and explicit_measure != inferred_from_unit:
                return None
            return explicit_measure
        return None
    if inferred_from_unit:
        return inferred_from_unit
    # The importer promises standardized records.  Keep common compound
    # physical units usable while leaving genuinely unknown units out of a
    # quantity/value projection instead of guessing.
    if any(token in normalized_unit for token in ("ton", "tonne", "metric", "kilogram", "kg", "吨", "公斤")):
        return "quantity"
    return None


def _natural_gas_measure_type(unit: Any, metadata: Mapping[str, Any] | None = None) -> str | None:
    """Classify gas volumes that are not part of the generic trade units."""
    metadata = metadata or {}
    inferred = _trade_measure_type(unit, metadata)
    if inferred is not None:
        return inferred
    normalized = _normalized_unit(unit)
    compact = normalized.replace("³", "3").replace("^", "")
    if compact in _NATURAL_GAS_VOLUME_UNITS or any(
        token in compact
        for token in ("cubic meter", "cubic metre", "million_m3", "million m3", "billion m3", "mmcf", "bcf", "tcf")
    ):
        return "quantity"
    return None


def _trade_endpoints(metadata: Mapping[str, Any], is_export: bool) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    # Preserve numeric zero values because the Comtrade world aggregate uses
    # code ``0`` and a truthiness-based ``or`` chain would discard it.
    explicit_origin = _first_value(metadata.get("originCode"), metadata.get("origin_code"))
    explicit_destination = _first_value(metadata.get("destinationCode"), metadata.get("destination_code"))
    partner_code = _first_value(metadata.get("partnerCode"), metadata.get("partner_code"))
    reporter_code = _first_value(metadata.get("reporterCode"), metadata.get("reporter_code"))
    def resolve(value: Any, label: Any = None) -> dict[str, Any] | None:
        # Keep numeric ``0`` intact: Comtrade uses it for the world aggregate.
        raw = str("" if value is None else value).strip().casefold()
        if raw in {"0", "000", "world", "global", "all", "全球", "全世界", "世界"}:
            return dict(WORLD_TRADE_CENTER)
        return _country(value, label)

    if is_export:
        origin_code = _first_value(explicit_origin, reporter_code, metadata.get("origin"), "156")
        destination_code = _first_value(explicit_destination, partner_code, metadata.get("destination"))
    else:
        origin_code = _first_value(explicit_origin, partner_code, metadata.get("origin"))
        destination_code = _first_value(explicit_destination, reporter_code, metadata.get("destination"), "156")
    origin = resolve(origin_code, metadata.get("origin") or metadata.get("origin_name"))
    destination = resolve(destination_code, metadata.get("destination") or metadata.get("destination_name"))
    # Annual import totals sometimes encode China as ``originCode`` and the
    # world aggregate as ``destinationCode`` even though the trade direction
    # is imports. Correct that reporter/partner orientation before rendering.
    if not is_export and destination and destination["code"] == WORLD_TRADE_CENTER["code"] and origin and origin.get("code") == "156":
        origin, destination = destination, origin
    return origin, destination


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _first_value(*values: Any) -> Any:
    """Return the first explicitly present value, preserving valid zeroes."""
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _normalize_risk_name(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _risk_severity_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    level = str(item.get("riskLevel") or item.get("alertLevel") or item.get("status") or "").strip().casefold()
    severity = _number(item.get("severity"))
    alert_score = _number(_first_value(item.get("value"), item.get("alertscore")))
    return (
        RISK_LEVEL_RANK.get(level, 0),
        severity if severity is not None else float("-inf"),
        alert_score if alert_score is not None else float("-inf"),
        str(item.get("period") or item.get("updatedAt") or ""),
        str(item.get("recordId") or item.get("id") or ""),
    )


def _merge_risk_provenance(winner: dict[str, Any], duplicate: Mapping[str, Any]) -> None:
    source_record_ids = list(dict.fromkeys([
        *(str(value) for value in winner.get("sourceRecordIds", []) if value not in (None, "")),
        *(str(value) for value in duplicate.get("sourceRecordIds", []) if value not in (None, "")),
        *(str(value) for value in (winner.get("recordId"), duplicate.get("recordId")) if value not in (None, "")),
    ]))
    if source_record_ids:
        winner["sourceRecordIds"] = source_record_ids

    duplicate_ids = list(dict.fromkeys([
        *(str(value) for value in winner.get("duplicateRecordIds", []) if value not in (None, "")),
        *(str(value) for value in duplicate.get("duplicateRecordIds", []) if value not in (None, "")),
        str(duplicate.get("recordId") or ""),
    ]))
    winner_id = str(winner.get("recordId") or "")
    winner["duplicateRecordIds"] = [value for value in duplicate_ids if value and value != winner_id]
    winner["duplicateCount"] = len(winner["duplicateRecordIds"])


def _deduplicate_risk_items(items: Iterable[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    selected: dict[str, dict[str, Any]] = {}
    removed = 0
    for raw_item in items:
        item = dict(raw_item)
        event_name = str(item.get("eventName") or "").strip()
        name_key = _normalize_risk_name(event_name)
        record_id = str(item.get("recordId") or item.get("id") or "")
        key = name_key or f"record:{record_id}"
        current = selected.get(key)
        if current is None:
            selected[key] = item
            continue
        removed += 1
        if _risk_severity_key(item) > _risk_severity_key(current):
            _merge_risk_provenance(item, current)
            selected[key] = item
        else:
            _merge_risk_provenance(current, item)
    return list(selected.values()), removed


def _route_metric_node_key(node: Any) -> str:
    """Return a stable endpoint token shared by quantity/value route rows."""
    if not isinstance(node, Mapping):
        return ""
    value = _first_value(
        node.get("warehouseId"),
        node.get("locationCode"),
        node.get("locode"),
        node.get("code"),
        node.get("id"),
        node.get("name"),
        f"{node.get('lon', node.get('longitude', ''))},{node.get('lat', node.get('latitude', ''))}",
    )
    return str(value or "").strip().casefold()


def _route_metric_keys(item: Mapping[str, Any]) -> tuple[tuple[str, ...], ...]:
    """Build exact and endpoint-only keys for pairing route measures."""
    origin = item.get("from") or item.get("origin") or {}
    destination = item.get("to") or item.get("destination") or {}
    origin_key = _route_metric_node_key(origin)
    destination_key = _route_metric_node_key(destination)
    route_source = str(item.get("routeSource") or item.get("mappingStatus") or "").strip().casefold()
    mapping_type = str(item.get("locationType") or item.get("mappingType") or "").strip().casefold()
    warehouse_or_location = str(
        _first_value(item.get("warehouseId"), item.get("locationCode")) or ""
    ).strip().casefold()
    base = (origin_key, destination_key)
    return (
        ("exact", *base, warehouse_or_location, route_source, mapping_type),
        ("source", *base, route_source),
        ("endpoints", *base),
    )


def _route_measure_value(item: Mapping[str, Any], measure: str) -> float | None:
    field = "quantity" if measure == "quantity" else "tradeValue"
    value = item.get(field)
    if value is None and str(item.get("measureType") or "").strip().casefold() == measure:
        value = _first_value(item.get("amount"), item.get("value"))
    return _number(value)


def _route_measure_unit(item: Mapping[str, Any], measure: str) -> str | None:
    field = "quantityUnit" if measure == "quantity" else "tradeValueUnit"
    explicit = item.get(field)
    if explicit not in (None, ""):
        return str(explicit)
    if str(item.get("measureType") or "").strip().casefold() == measure:
        unit = item.get("unit")
        return str(unit) if unit not in (None, "") else None
    return None


def _merge_route_measure_items(
    primary_items: list[dict[str, Any]],
    secondary_items: list[dict[str, Any]],
    primary_measure: str,
) -> list[dict[str, Any]]:
    """Attach the other trade measure without changing the drawn route set."""
    secondary_measure = "quantity" if primary_measure == "value" else "value"
    candidates: dict[tuple[str, ...], list[Mapping[str, Any]]] = {}
    for secondary in secondary_items:
        for key in _route_metric_keys(secondary):
            candidates.setdefault(key, []).append(secondary)

    for primary in primary_items:
        match: Mapping[str, Any] | None = None
        for key in _route_metric_keys(primary):
            matches = candidates.get(key, [])
            if not matches:
                continue
            if len(matches) == 1:
                match = matches[0]
                break
            primary_ids = {
                str(value)
                for value in (primary.get("sourceRecordIds") or [])
                if value not in (None, "")
            }
            match = next(
                (
                    candidate
                    for candidate in matches
                    if primary_ids.intersection(
                        str(value)
                        for value in (candidate.get("sourceRecordIds") or [])
                        if value not in (None, "")
                    )
                ),
                matches[0],
            )
            break

        primary_value = _route_measure_value(primary, primary_measure)
        primary_unit = _route_measure_unit(primary, primary_measure)
        secondary_value = _route_measure_value(match, secondary_measure) if match else None
        secondary_unit = _route_measure_unit(match, secondary_measure) if match else None
        values = {
            "quantity": secondary_value if secondary_measure == "quantity" else primary_value,
            "quantityUnit": secondary_unit if secondary_measure == "quantity" else primary_unit,
            "tradeValue": secondary_value if secondary_measure == "value" else primary_value,
            "tradeValueUnit": secondary_unit if secondary_measure == "value" else primary_unit,
        }
        for field, value in values.items():
            if value is not None:
                primary[field] = value
        primary["routeMetrics"] = values
    return primary_items


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        current = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _year_bounds(year: int) -> tuple[datetime, datetime]:
    return datetime(year, 1, 1), datetime(year + 1, 1, 1)


def _country(code: Any, name: Any = None) -> dict[str, Any] | None:
    raw = str(code or "").strip()
    # Spreadsheet and JSON exports sometimes deserialize numeric M49 codes as
    # ``156.0``.  Treat an integer-valued decimal exactly like ``156`` before
    # applying the normal zero-padding rule.
    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]
    upper = raw.upper()
    normalized = (
        COUNTRY_CODE_ALIASES.get(upper)
        or COUNTRY_NAME_ALIASES.get(upper)
        or ISO3_TO_M49.get(upper)
        or (raw.zfill(3) if raw.isdigit() else raw)
    )
    center = COUNTRY_CENTERS.get(normalized)
    if center is None and name:
        name_upper = str(name).strip().upper()
        normalized = COUNTRY_NAME_ALIASES.get(name_upper) or next(
            (country_code for country_code, (country_name, _lon, _lat) in COUNTRY_CENTERS.items() if country_name.upper() == name_upper),
            normalized,
        )
        center = COUNTRY_CENTERS.get(normalized)
    if not center:
        return None
    label, lon, lat = center
    # Prefer the canonical atlas label over upstream text: several historical
    # Comtrade rows contain mojibake names while their M49 code is reliable.
    return {"code": normalized, "name": label, "lon": lon, "lat": lat}


def _trade_country_code(code: Any, name: Any = None) -> str:
    """Normalize legacy Comtrade country identifiers to standard M49.

    A few historical snapshots use ISO numeric/legacy tokens (for example
    ``842`` for the United States) while newer rows use standard M49 ``840``.
    The endpoint still keeps the resolved country center, but semantic joins to
    Customs facts use one canonical key.
    """
    location = _country(code, name)
    normalized = str(location.get("code") if location else code or "").strip().upper()
    return {"842": "840", "699": "356", "757": "756"}.get(normalized, normalized)


def _country_matches(value: Any, location: dict[str, Any], requested: str | None) -> bool:
    if not requested:
        return True
    raw = str(requested).strip()
    upper = raw.upper()
    normalized = _trade_country_code(raw)
    candidates = {
        str(value or "").strip().upper(),
        str(location.get("code") or "").strip().upper(),
        str(location.get("name") or "").strip().upper(),
    }
    normalized_candidates = set(candidates)
    for candidate in candidates:
        mapped = COUNTRY_CODE_ALIASES.get(candidate) or COUNTRY_NAME_ALIASES.get(candidate)
        mapped = mapped or ISO3_TO_M49.get(candidate)
        if mapped:
            normalized_candidates.add(_trade_country_code(mapped))
        elif candidate.isdigit():
            normalized_candidates.add(_trade_country_code(candidate.zfill(3)))
        normalized_candidates.add(_trade_country_code(candidate))
    return normalized.upper() in normalized_candidates or raw.upper() in normalized_candidates


def _province_values(record: MaterialRecord) -> list[str]:
    geo_ref = _as_dict(record.geo_ref)
    metadata = _as_dict(record.raw_metadata)
    values: list[str] = []
    for source in (geo_ref, metadata):
        for key in ("province", "province_code", "provinceCode", "admin1", "admin1_code", "admin1Code", "state", "state_code", "stateCode"):
            value = source.get(key)
            if value is not None and str(value).strip():
                values.append(str(value).strip())
    # A few country-level feeds use region for their only geographic
    # dimension. It is safe to match it only when no finer-grained value was
    # supplied; country filtering still uses the dedicated country resolver.
    if not values and record.region:
        values.append(str(record.region).strip())
    return values


def _province_matches(record: MaterialRecord, requested: str | None) -> bool:
    if not requested:
        return True
    wanted = str(requested).strip().casefold()
    return any(value.casefold() == wanted for value in _province_values(record))


def _metadata_province_matches(metadata: dict[str, Any], requested: str | None, prefix: str | None = None) -> bool:
    if not requested:
        return True
    keys = ("province", "province_code", "provinceCode", "admin1", "admin1_code", "admin1Code", "state", "state_code", "stateCode")
    values: list[str] = []
    for key in keys:
        camel_key = "".join(part.capitalize() if index else part for index, part in enumerate(key.split("_")))
        for candidate in ((f"{prefix}{camel_key[0].upper()}{camel_key[1:]}" if prefix else ""), key):
            if candidate and metadata.get(candidate) is not None:
                values.append(str(metadata[candidate]).strip())
    wanted = str(requested).strip().casefold()
    return any(value.casefold() == wanted for value in values if value)


def _bbox_contains(lon: float | None, lat: float | None, bbox: tuple[float, float, float, float] | None) -> bool:
    if bbox is None:
        return True
    return lon is not None and lat is not None and bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    try:
        values = tuple(float(part.strip()) for part in raw.split(","))
    except (TypeError, ValueError):
        return None
    if len(values) != 4 or not all(math.isfinite(value) for value in values) or values[0] > values[2] or values[1] > values[3]:
        return None
    return values  # type: ignore[return-value]


def _base_item(record: MaterialRecord, *, entity_type: str, name: str, lon: float, lat: float, metric: str | None = None, color: str | None = None, **extra: Any) -> dict[str, Any]:
    item = {
        "id": f"map-{entity_type}-{record.record_id}",
        "recordId": record.record_id,
        "entityType": entity_type,
        "name": name,
        "lon": lon,
        "lat": lat,
        "metric": metric or (f"{record.value:g} {record.unit or ''}".strip() if record.value is not None else "暂无值"),
        "value": record.value,
        "unit": record.unit,
        "period": _iso(record.period),
        "source": record.source,
        "sourceUrl": record.source_url,
        "sourceTable": "material_records",
        "sourceRecordIds": [record.record_id],
        "geoRef": _as_dict(record.geo_ref),
    }
    if color:
        item["color"] = color
    item.update({key: value for key, value in extra.items() if value is not None})
    return item


def _record_sort_key(record: MaterialRecord) -> tuple[datetime, str]:
    period = record.period
    if isinstance(period, datetime):
        current = period.astimezone(timezone.utc).replace(tzinfo=None) if period.tzinfo else period
    elif isinstance(period, date):
        current = datetime(period.year, period.month, period.day)
    else:
        try:
            parsed = datetime.fromisoformat(str(period).replace("Z", "+00:00"))
            current = parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
        except (TypeError, ValueError):
            current = datetime.min
    return current, record.record_id


def _comtrade_semantic_key(record: MaterialRecord, commodity: str) -> tuple[Any, ...] | None:
    """Return a stable key for duplicate Comtrade snapshots.

    Historical Comtrade imports contain both an M49-coded row and a localized
    name row for the same observation.  Keep frequency in the key so an
    explicitly annual snapshot is not collapsed into a monthly detail row.
    """
    if str(record.source or "").strip().casefold() != "comtrade":
        return None
    metadata = _as_dict(record.raw_metadata)
    raw_flow = (
        metadata.get("flow") or metadata.get("tradeFlow") or metadata.get("trade_flow")
        or metadata.get("direction") or metadata.get("tradeDirection")
        or metadata.get("tradeMetric") or metadata.get("trade_metric") or metadata.get("进出口")
    )
    is_export = _is_export_flow(raw_flow)
    origin, destination = _trade_endpoints(metadata, is_export)
    foreign = destination if is_export else origin
    if not foreign:
        return None
    period = record.period
    period_key = (period.year, period.month) if isinstance(period, datetime) else str(period or "")
    frequency = str(metadata.get("frequency") or metadata.get("freq") or "").strip().casefold()
    hs_code = str(metadata.get("cmdCode") or metadata.get("hsCode") or "").strip()
    return (
        commodity,
        period_key,
        "exports" if is_export else "imports",
        _trade_country_code(foreign.get("code")),
        hs_code,
        frequency,
        _trade_measure_type(record.unit, metadata),
        _normalized_unit(record.unit),
    )


def _dedupe_trade_records(records: Iterable[MaterialRecord], commodity: str) -> list[MaterialRecord]:
    """Deduplicate only known Comtrade semantic duplicates."""
    grouped: dict[tuple[Any, ...], MaterialRecord] = {}
    result: list[MaterialRecord] = []
    for record in records:
        key = _comtrade_semantic_key(record, commodity)
        if key is None:
            result.append(record)
            continue
        current = grouped.get(key)
        if current is None:
            grouped[key] = record
            continue
        def quality(value: MaterialRecord) -> tuple[int, int, datetime, str]:
            metadata = _as_dict(value.raw_metadata)
            region = str(value.region or "").strip().upper()
            m49 = 1 if region.startswith("M49 ") else 0
            code = 1 if str(metadata.get("partnerCode") or metadata.get("originCode") or "").strip().isdigit() else 0
            period = value.period if isinstance(value.period, datetime) else datetime.min
            return m49, code, period, str(value.record_id or "")
        if quality(record) > quality(current):
            grouped[key] = record
    result.extend(grouped.values())
    result.sort(key=_record_sort_key)
    return result


def _latest_by(records: Iterable[MaterialRecord], key: Callable[[MaterialRecord], Any]) -> list[MaterialRecord]:
    grouped: dict[Any, MaterialRecord] = {}
    for record in records:
        group_key = key(record)
        current = grouped.get(group_key)
        if current is None or _record_sort_key(record) > _record_sort_key(current):
            grouped[group_key] = record
    return list(grouped.values())


def _record_region_key(record: MaterialRecord) -> str:
    """Normalize equivalent country identifiers before grouping records."""
    geo_ref = _as_dict(record.geo_ref)
    raw = geo_ref.get("country_code") or geo_ref.get("countryCode") or record.region
    location = _country(raw, record.region)
    return location["code"] if location else str(raw or "")


class MapDataService:
    """Synchronous database projection used from FastAPI worker threads."""

    def __init__(self, session_factory: Callable[[], Session] = get_session):
        self.session_factory = session_factory
        self._trade_mapping_stats_local = threading.local()
        self._trade_mapping_stats = self._reset_trade_mapping_stats()

    def _reset_trade_mapping_stats(self, measure: str = "quantity") -> dict[str, Any]:
        stats = {
            "measure": _normalize_trade_measure(measure),
            "mappedRecordCount": 0,
            "unmappedRecordCount": 0,
            "warehouseMappedRecordCount": 0,
            "cityMappedRecordCount": 0,
            "mappedAmount": 0.0,
            "unmappedAmount": 0.0,
            "warehouseMappedAmount": 0.0,
            "cityMappedAmount": 0.0,
            "customsMappedRecordCount": 0,
            "customsMappedAmount": 0.0,
            "customsProvinceMappedRecordCount": 0,
            "customsProvinceMappedAmount": 0.0,
            "mappedAmountByUnit": {},
            "unmappedAmountByUnit": {},
            "unmappedQuantity": 0.0,
            "unmappedValue": 0.0,
            "unit": None,
            "baselineSource": "comtrade",
            "baselineAmount": 0.0,
            "routeSource": "none",
            "sourceAmount": 0.0,
            "sourcePeriodScope": "selected_year",
            "customsProvincePeriodCount": 0,
            "customsProvinceSourcePeriods": [],
            "coverageRatio": 0.0,
            "sourceDifferenceAmount": 0.0,
            "unresolvedPortCount": 0,
            "pendingReviewCount": 0,
            # Kept as zero-valued compatibility fields for clients that still
            # read the previous fallback telemetry.  Country-centre routes are
            # no longer generated by this service.
            "unmappedFallback": False,
            "unmappedFallbackRouteCount": 0,
            "effectiveYear": None,
            "reasonCode": "no_trade_records",
        }
        # ``get_layer`` is executed in a worker thread. Keeping the current
        # snapshot thread-local prevents concurrent map requests from
        # returning each other's mapping counters.
        self._trade_mapping_stats_local.value = stats
        self._trade_mapping_stats = stats
        return stats

    def _current_trade_mapping_stats(self) -> dict[str, Any]:
        return getattr(self._trade_mapping_stats_local, "value", self._trade_mapping_stats)

    def catalog(self, *, commodity: str | None = None, year: int | None = None) -> list[dict[str, Any]]:
        """Return layer definitions plus request-specific availability hints."""
        layers = []
        production_available: bool | None = None
        if commodity and year is not None:
            try:
                with self.session_factory() as session:
                    production_rows = self._material_records(session, "production", commodity, int(year))
                def has_valid_coordinates(row: MaterialRecord) -> bool:
                    longitude = _number(_first_value(
                        _as_dict(row.geo_ref).get("lon"),
                        _as_dict(row.geo_ref).get("longitude"),
                        _as_dict(row.raw_metadata).get("lon"),
                        _as_dict(row.raw_metadata).get("longitude"),
                    ))
                    latitude = _number(_first_value(
                        _as_dict(row.geo_ref).get("lat"),
                        _as_dict(row.geo_ref).get("latitude"),
                        _as_dict(row.raw_metadata).get("lat"),
                        _as_dict(row.raw_metadata).get("latitude"),
                    ))
                    return (
                        longitude is not None
                        and latitude is not None
                        and -180 <= longitude <= 180
                        and -90 <= latitude <= 90
                    )

                production_available = any(has_valid_coordinates(row) for row in production_rows)
            except Exception:  # pragma: no cover - availability is best effort
                production_available = None
        for item in MAP_LAYER_CATALOG:
            layer = dict(item)
            layer["availability"] = "available"
            layer["disabledReason"] = None
            if layer["id"] == "production":
                if production_available is False:
                    layer["availability"] = "disabled"
                    layer["disabledReason"] = "no_geocoded_production_nodes"
                elif production_available is None and commodity and year is not None:
                    layer["availability"] = "unknown"
                    layer["disabledReason"] = "production_node_availability_unverified"
            layers.append(layer)
        return layers

    def get_layer(
        self,
        layer_id: str,
        *,
        commodity: str = "corn",
        year: int = 2026,
        country: str | None = None,
        province: str | None = None,
        bbox: str | None = None,
        risk_level: str | None = None,
        measure: str = "quantity",
        include_unmapped: bool = False,
        weather_metric: str = "temperature",
        include_route_metrics: bool = False,
    ) -> dict[str, Any]:
        try:
            year = int(year)
        except (TypeError, ValueError) as exc:
            raise ValueError("地图年份必须是数字") from exc
        if year < 1900 or year > 2200:
            raise ValueError("地图年份超出可查询范围")
        measure = _normalize_trade_measure(measure)
        weather_metric = str(weather_metric or "temperature").strip().casefold()
        if weather_metric not in {"temperature", "precipitation"}:
            raise ValueError("weatherMetric must be temperature or precipitation")
        if layer_id not in MAP_LAYER_IDS or layer_id == "base":
            raise MapLayerUnavailable(layer_id)
        if layer_id not in BUSINESS_LAYER_IDS and layer_id != "label":
            raise MapLayerUnavailable(layer_id)
        bbox_values = parse_bbox(bbox)
        warnings: list[str] = []
        filters_payload = {
            "commodity": commodity,
            "year": year,
            # Keep the selected annual period explicit for older clients that
            # used the ``period`` query name while exposing the canonical year.
            "period": str(year),
            "country": country,
            "province": province,
            "bbox": bbox,
            "riskLevel": risk_level,
            "risk_level": risk_level,
            "weatherMetric": weather_metric,
        }
        is_natural_gas_pipeline = (
            layer_id == "trade-route"
            and str(commodity or "").strip().casefold() in {"natural_gas", "天然气"}
        )
        if layer_id == "trade-route":
            if is_natural_gas_pipeline:
                # The infrastructure reference is nationwide and does not
                # vary with the selected annual trade period.
                filters_payload["province"] = None
                filters_payload["provinceIgnored"] = True
            filters_payload["measure"] = measure
            if include_route_metrics:
                filters_payload["includeRouteMetrics"] = True
            # ``includeUnmapped`` was accepted by an earlier compatibility
            # mode that drew country-centre estimates. The production contract
            # is evidence-backed for normal commodities; natural gas is an
            # infrastructure reference and never uses this flag.
            filters_payload["includeUnmapped"] = False
            if include_unmapped and not is_natural_gas_pipeline:
                warnings.append("includeUnmapped 已停用，未映射贸易记录不绘制")
            if not is_natural_gas_pipeline:
                self._reset_trade_mapping_stats(measure)
        if is_natural_gas_pipeline:
            return self._natural_gas_pipeline_layer(
                year,
                country,
                province,
                bbox_values,
                warnings,
                raw_bbox=bbox,
                filters_payload=filters_payload,
            )
        if bbox and bbox_values is None:
            warnings.append("bbox 必须是 minLon,minLat,maxLon,maxLat 四个数字")
            payload = {
                "layerId": layer_id,
                "version": f"mysql-map-{layer_id}-{year}-empty",
                "updatedAt": None,
                "provider": "mysql",
                "status": "empty",
                "coordinateSystem": "EPSG:4326",
                "filters": filters_payload,
                "items": [], "sourceRecordIds": [], "warnings": warnings,
                "warningDetails": _warning_details(layer_id, warnings),
                "availability": "empty",
                "disabledReason": None,
                "selectedMetric": weather_metric if layer_id == "weather" else None,
                "detailLevel": "representative_grid" if layer_id == "weather" else "record_coordinates",
                "filterSupport": {
                    "province": "unsupported" if province and layer_id == "risk" else "not_requested" if not province else "supported",
                },
            }
            if layer_id == "weather":
                payload["legend"] = {
                    "metric": weather_metric,
                    "unit": "mm" if weather_metric == "precipitation" else "°C",
                    "min": None,
                    "max": None,
                    "colors": ["#2d7ff9", "#72d8ff", "#ffd166", "#ff5252"] if weather_metric == "temperature" else ["#eff9ff", "#72d8ff", "#4169e1", "#402080"],
                }
            if layer_id == "trade-route":
                payload["countryAggregate"] = False
            if layer_id == "trade-route":
                payload["mappingStats"] = dict(self._current_trade_mapping_stats())
            return payload
        with self.session_factory() as session:
            if layer_id == "trade-route":
                items, updated_at = self._trade(
                    session,
                    commodity,
                    year,
                    country,
                    bbox_values,
                    warnings,
                    province=province,
                    measure=measure,
                    include_unmapped=include_unmapped,
                )
                selected_mapping_stats = dict(self._current_trade_mapping_stats())
                if include_route_metrics:
                    secondary_measure = "quantity" if measure == "value" else "value"
                    secondary_warnings: list[str] = []
                    secondary_items, secondary_updated_at = self._trade(
                        session,
                        commodity,
                        year,
                        country,
                        bbox_values,
                        secondary_warnings,
                        province=province,
                        measure=secondary_measure,
                        include_unmapped=include_unmapped,
                    )
                    items = _merge_route_measure_items(items, secondary_items, measure)
                    updated_at = max(
                        (value for value in (updated_at, secondary_updated_at) if value),
                        default=None,
                    )
                    # The selected measure remains authoritative for map
                    # coverage diagnostics; the paired measure is metadata
                    # for hover details only.
                    self._trade_mapping_stats_local.value = selected_mapping_stats
                    self._trade_mapping_stats = selected_mapping_stats
            elif layer_id == "price":
                items, updated_at = self._latest_metric(session, "price", commodity, year, country, bbox_values, warnings, province=province)
            elif layer_id == "supply-demand":
                items, updated_at = self._supply_demand(session, commodity, year, country, bbox_values, warnings, province=province)
            elif layer_id == "inventory":
                items, updated_at = self._latest_metric(session, "inventory", commodity, year, country, bbox_values, warnings, province=province)
            elif layer_id == "production":
                production_records = self._material_records(session, commodity, "production", year)
                has_geocoded_nodes = any(
                    (
                    (longitude := _number(_first_value(
                        _as_dict(record.geo_ref).get("lon"),
                        _as_dict(record.geo_ref).get("longitude"),
                        _as_dict(record.raw_metadata).get("lon"),
                        _as_dict(record.raw_metadata).get("longitude"),
                    ))) is not None
                    and -180 <= longitude <= 180
                    and (latitude := _number(_first_value(
                        _as_dict(record.geo_ref).get("lat"),
                        _as_dict(record.geo_ref).get("latitude"),
                        _as_dict(record.raw_metadata).get("lat"),
                        _as_dict(record.raw_metadata).get("latitude"),
                    ))) is not None
                    and -90 <= latitude <= 90
                    )
                    for record in production_records
                )
                if not has_geocoded_nodes:
                    warnings.append("生产图层缺少真实设施、产区或明确经纬度节点，已禁用；不使用国家或省份中心估算")
                    items, updated_at = [], None
                else:
                    items, updated_at = self._latest_metric(session, "production", commodity, year, country, bbox_values, warnings, province=province, allow_country_center=False)
            elif layer_id == "risk":
                items, updated_at = self._risk(session, year, country, bbox_values, risk_level, warnings, province=province)
            elif layer_id == "weather":
                items, updated_at = self._weather(session, commodity, year, country, bbox_values, warnings, province=province, weather_metric=weather_metric)
            elif layer_id == "label":
                items, updated_at = self._labels(session, commodity, year, country, bbox_values, warnings, province=province)
            else:  # pragma: no cover - guarded above
                raise MapLayerUnavailable(layer_id)

        source_ids = sorted({source_id for item in items for source_id in item.get("sourceRecordIds", [])})
        production_disabled = layer_id == "production" and not items and any("生产图层缺少" in warning for warning in warnings)
        warning_details = _warning_details(layer_id, warnings)
        province_unsupported = bool(
            province and any(item.get("code") == "province_filter_not_supported" for item in warning_details)
        )
        payload = {
            "layerId": layer_id,
            "version": f"mysql-map-{layer_id}-{year}-{updated_at or 'empty'}",
            "updatedAt": updated_at,
            "provider": "mysql",
            "status": "disabled" if production_disabled else "available" if items else "empty",
            "availability": "disabled" if production_disabled else "available" if items else "empty",
            "disabledReason": "no_geocoded_production_nodes" if production_disabled else None,
            "coordinateSystem": "EPSG:4326",
            "filters": filters_payload,
            "items": items,
            "sourceRecordIds": source_ids,
            "warnings": list(dict.fromkeys(warnings))[:20],
            "warningDetails": warning_details,
            "selectedMetric": weather_metric if layer_id == "weather" else None,
            "detailLevel": "country_aggregate" if layer_id == "trade-route" and str(commodity or "").strip().casefold() in {"natural_gas", "天然气"} else "representative_grid" if layer_id == "weather" else "record_coordinates",
            "filterSupport": {
                "province": "unsupported" if province_unsupported else "not_requested" if not province else "supported",
            },
        }
        if layer_id == "weather":
            weather_values = [
                float(item.get("value"))
                for item in items
                if _number(item.get("value")) is not None
            ]
            payload["legend"] = {
                "metric": weather_metric,
                "unit": "mm" if weather_metric == "precipitation" else "°C",
                "min": min(weather_values) if weather_values else None,
                "max": max(weather_values) if weather_values else None,
                "colors": ["#2d7ff9", "#72d8ff", "#ffd166", "#ff5252"] if weather_metric == "temperature" else ["#eff9ff", "#72d8ff", "#4169e1", "#402080"],
            }
        is_natural_gas_aggregate = (
            layer_id == "trade-route"
            and str(commodity or "").strip().casefold() in {"natural_gas", "天然气"}
        )
        if is_natural_gas_aggregate:
            payload.update({
                "countryAggregate": True,
                "detailAvailable": False,
                "coordinateBasis": "国家中心示意坐标；不代表实际管道、港口或城市线路",
            })
        elif layer_id == "trade-route":
            payload["countryAggregate"] = False
        if layer_id == "trade-route":
            payload["mappingStats"] = dict(self._current_trade_mapping_stats())
        return payload

    def _material_records(self, session: Session, commodity: str, metric: str, year: int) -> list[MaterialRecord]:
        start, end = _year_bounds(year)
        statement = select(MaterialRecord).where(MaterialRecord.sub_category == commodity, MaterialRecord.metric_type == metric, MaterialRecord.period >= start, MaterialRecord.period < end)
        return list(session.exec(statement).all())

    def _location(self, record: MaterialRecord, warnings: list[str], *, allow_country_center: bool = True) -> dict[str, Any] | None:
        metadata = _as_dict(record.raw_metadata)
        geo_ref = _as_dict(record.geo_ref)
        lon = _number(_first_value(geo_ref.get("lon"), geo_ref.get("longitude"), metadata.get("longitude")))
        lat = _number(_first_value(geo_ref.get("lat"), geo_ref.get("latitude"), metadata.get("latitude")))
        if lon is not None and lat is not None and -180 <= lon <= 180 and -90 <= lat <= 90:
            raw_code = geo_ref.get("country_code") or geo_ref.get("countryCode") or record.region or ""
            resolved = _country(raw_code, record.region)
            return {
                "code": resolved["code"] if resolved else str(raw_code),
                "name": str(record.region or (resolved["name"] if resolved else "未命名位置")),
                "lon": lon,
                "lat": lat,
                "basis": "record coordinates",
            }
        code = geo_ref.get("country_code") or geo_ref.get("countryCode") or metadata.get("countryCode") or record.region
        location = _country(code)
        if location is None:
            warnings.append(f"记录 {record.record_id} 缺少可解析坐标（{code or 'unknown'}）")
        elif location is not None and allow_country_center:
            location = {**location, "basis": "M49 country center"}
        elif location is not None:
            warnings.append(f"记录 {record.record_id} 只有国家/省份代码，没有生产节点经纬度，未绘制")
            location = None
        return location

    def _warehouse_location(self, row: Any, warnings: list[str]) -> dict[str, Any] | None:
        """Normalize and validate one warehouse master row for map output."""
        warehouse_id = str(_row_value(row, "warehouse_id", "warehouseId", default="") or "").strip()
        if not warehouse_id:
            warnings.append("仓储主数据缺少 warehouse_id，未绘制")
            return None
        if not _is_active_warehouse(_row_value(row, "active", "is_active", "enabled", "isEnabled", "status", default=True)):
            return None
        name = str(_row_value(row, "name", "warehouse_name", "warehouseName", default=warehouse_id) or warehouse_id).strip()
        lon = _number(_row_value(row, "longitude", "lon"))
        lat = _number(_row_value(row, "latitude", "lat"))
        if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
            warnings.append(f"仓库 {warehouse_id} 缺少有效经纬度，未绘制")
            return None
        raw_country = _row_value(row, "country_code", "countryCode", "country", default="156")
        resolved_country = _country(raw_country, _row_value(row, "country_name", "countryName"))
        country_code = resolved_country["code"] if resolved_country else str(raw_country or "").strip()
        province_code = _row_value(row, "province_code", "provinceCode", "admin1_code", "admin1Code")
        province = _row_value(row, "province", "province_name", "provinceName", "admin1", "state")
        city = _row_value(row, "city", "city_name", "cityName")
        category = str(_row_value(row, "category", "warehouse_category", default="仓储节点") or "仓储节点").strip()
        return {
            "id": f"warehouse-{warehouse_id}",
            "code": warehouse_id,
            "warehouseId": warehouse_id,
            "entityType": "node",
            "nodeType": "warehouse",
            "name": name,
            "lon": lon,
            "lat": lat,
            "longitude": lon,
            "latitude": lat,
            "countryCode": country_code,
            "countryName": resolved_country["name"] if resolved_country else _row_value(row, "country_name", "countryName"),
            "provinceCode": str(province_code).strip() if province_code not in (None, "") else None,
            "province": str(province).strip() if province not in (None, "") else None,
            "city": str(city).strip() if city not in (None, "") else None,
            "category": category,
            "active": True,
            "status": "启用",
            "subtitle": f"{category} · {str(province or city or '仓储节点').strip()}",
            "geoRef": {
                "warehouseId": warehouse_id,
                "countryCode": country_code,
                "provinceCode": str(province_code).strip() if province_code not in (None, "") else None,
                "basis": "warehouse master coordinates",
            },
            "source": _row_value(row, "source"),
            "updatedAt": _iso(_row_value(row, "updated_at", "updatedAt")),
        }

    @staticmethod
    def _warehouse_province_matches(warehouse: dict[str, Any], requested: str | None) -> bool:
        if not requested:
            return True
        wanted = str(requested).strip().casefold()
        return any(
            str(warehouse.get(key) or "").strip().casefold() == wanted
            for key in ("provinceCode", "province", "city")
        )

    def _load_trade_allocations(
        self,
        session: Session,
        record_ids: list[str],
        warnings: list[str],
    ) -> list[Any]:
        rows: list[Any] = []
        try:
            for offset in range(0, len(record_ids), 1000):
                batch = record_ids[offset:offset + 1000]
                if not batch:
                    continue
                result = session.exec(
                    select(TradeWarehouseAllocation).where(
                        TradeWarehouseAllocation.source_record_id.in_(batch)
                    )
                )
                rows.extend(result.all())
        except Exception as exc:  # pragma: no cover - depends on deployment schema
            warnings.append(f"仓储线路关联表不可用，贸易飞线未绘制（{type(exc).__name__}）")
            return []
        return rows

    def _load_warehouses(
        self,
        session: Session,
        warehouse_ids: list[str],
        warnings: list[str],
    ) -> dict[str, dict[str, Any]]:
        rows: list[Any] = []
        try:
            for offset in range(0, len(warehouse_ids), 1000):
                batch = warehouse_ids[offset:offset + 1000]
                if not batch:
                    continue
                result = session.exec(
                    select(WarehouseLocation).where(WarehouseLocation.warehouse_id.in_(batch))
                )
                rows.extend(result.all())
        except Exception as exc:  # pragma: no cover - depends on deployment schema
            warnings.append(f"仓储主数据表不可用，贸易飞线未绘制（{type(exc).__name__}）")
            return {}
        locations: dict[str, dict[str, Any]] = {}
        for row in rows:
            location = self._warehouse_location(row, warnings)
            if location:
                locations[str(location["warehouseId"]).casefold()] = location
        return locations

    def _load_trade_location_provenance(
        self,
        session: Session,
        record_ids: list[str],
        warnings: list[str],
    ) -> list[Any]:
        """Load explicit city/port evidence for the selected trade rows."""
        rows: list[Any] = []
        try:
            for offset in range(0, len(record_ids), 1000):
                batch = record_ids[offset:offset + 1000]
                if not batch:
                    continue
                result = session.exec(
                    select(TradeLocationProvenance).where(
                        TradeLocationProvenance.source_record_id.in_(batch)
                    )
                )
                rows.extend(result.all())
        except Exception as exc:  # pragma: no cover - depends on deployment schema
            warnings.append(f"城市/口岸溯源表不可用，城市飞线未绘制（{type(exc).__name__}）")
            return []
        return rows

    def _load_trade_route_facts(
        self,
        session: Session,
        commodity: str,
        year: int | None,
        measure: str,
        warnings: list[str],
    ) -> list[Any]:
        """Load approved Customs route facts, optionally limited to one year.

        Facts are independent of ``material_records.record_id``: they are
        matched to a Comtrade baseline by month, direction, partner, measure
        and unit.  This keeps a manually exported Customs row traceable even
        when the baseline has been deduplicated or refreshed.

        ``year=None`` is used for registered-province CSV facts, whose
        approved aggregate routes are intentionally visible across all map
        time selections. Port facts are filtered back to the selected year
        by ``_trade`` before they are matched to baseline records.
        """
        try:
            statement = select(TradeRouteFact).where(
                TradeRouteFact.commodity == commodity,
                TradeRouteFact.measure_type == measure,
                TradeRouteFact.review_status.in_(["approved", "确认", "已确认", "已应用"]),
            )
            if year is not None:
                start, end = _year_bounds(year)
                statement = statement.where(
                    TradeRouteFact.period >= start,
                    TradeRouteFact.period < end,
                )
            facts = list(session.exec(statement).all())
            if not facts:
                return []
            batch_ids = sorted({str(_row_value(fact, "batch_id", "batchId", default="") or "") for fact in facts if _row_value(fact, "batch_id", "batchId", default=None)})
            if not batch_ids:
                return facts
            batches = list(session.exec(select(TradeRouteImportBatch).where(TradeRouteImportBatch.batch_id.in_(batch_ids))).all())
            approved_batches = {str(batch.batch_id) for batch in batches if str(batch.status or "pending").casefold() in {"approved", "确认", "已确认", "已应用"}}
            known_batch_ids = {str(batch.batch_id) for batch in batches}
            # A few early deployments inserted reviewed facts before the
            # import-envelope table was introduced. Preserve those explicit
            # approved rows; every batch produced by the importer has a
            # matching envelope and is therefore still gated by its status.
            return [
                fact for fact in facts
                if str(_row_value(fact, "batch_id", "batchId", default="") or "") in approved_batches
                or str(_row_value(fact, "batch_id", "batchId", default="") or "") not in known_batch_ids
            ]
        except Exception as exc:  # pragma: no cover - deployment-specific
            warnings.append(f"海关口岸事实表不可用，口岸飞线未绘制（{type(exc).__name__}）")
            return []

    def _load_pending_trade_route_facts(
        self,
        session: Session,
        commodity: str,
        year: int,
        measure: str,
        warnings: list[str],
    ) -> int:
        """Count pending facts so an empty map can explain the review state."""
        start, end = _year_bounds(year)
        try:
            statement = select(TradeRouteFact).where(
                TradeRouteFact.commodity == commodity,
                TradeRouteFact.period >= start,
                TradeRouteFact.period < end,
                TradeRouteFact.measure_type == measure,
                TradeRouteFact.review_status.in_(["pending", "候选", "待审核"]),
            )
            return len(list(session.exec(statement).all()))
        except Exception:
            return 0

    @staticmethod
    def _unlocode_location(row: Any, warnings: list[str]) -> dict[str, Any] | None:
        """Normalize one usable UN/LOCODE master row for map endpoints."""
        locode = str(_row_value(row, "locode", "location_code", "locationCode", default="") or "").strip().upper()
        if len(locode) != 5:
            warnings.append("UN/LOCODE 主数据缺少有效 locode，未绘制")
            return None
        if not bool(_row_value(row, "is_usable", "isUsable", default=False)):
            return None
        coordinate_system = str(
            _row_value(row, "coordinate_system", "coordinateSystem", default="EPSG:4326")
            or "EPSG:4326"
        ).strip().upper().replace(" ", "")
        if coordinate_system not in {"EPSG:4326", "WGS84", "WGS1984"}:
            warnings.append(f"UN/LOCODE {locode} 坐标系不是 WGS84，未绘制")
            return None
        lon = _number(_row_value(row, "longitude", "lon"))
        lat = _number(_row_value(row, "latitude", "lat"))
        if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
            warnings.append(f"UN/LOCODE {locode} 缺少有效 WGS84 坐标，未绘制")
            return None
        country_code = str(_row_value(row, "country_code", "countryCode", default="") or "").strip().upper()
        resolved_country = _country(country_code)
        raw_payload = _as_dict(_row_value(row, "raw_payload", "rawPayload"))
        subdivision = _row_value(row, "subdivision", "subdivisionCode")
        province = raw_payload.get("provinceName") or subdivision
        name = str(_row_value(row, "name", "name_without_diacritics", default=locode) or locode).strip()
        category = str(_row_value(row, "category", default="city") or "city").strip()
        node_type = "port" if category == "port" else "city"
        release = _row_value(row, "release")
        basis = f"UN/LOCODE {release} coordinates" if release else "UN/LOCODE coordinates"
        return {
            "id": f"locode-{locode}",
            "code": locode,
            "locode": locode,
            "locationCode": locode,
            "entityType": "node",
            "nodeType": node_type,
            "name": name,
            "lon": lon,
            "lat": lat,
            "longitude": lon,
            "latitude": lat,
            "countryCode": resolved_country["code"] if resolved_country else country_code,
            "countryName": resolved_country["name"] if resolved_country else country_code,
            "provinceCode": str(subdivision).strip() if subdivision not in (None, "") else None,
            "province": str(province).strip() if province not in (None, "") else None,
            "city": name,
            "category": category,
            "active": True,
            "status": str(_row_value(row, "status", default="RL") or "RL"),
            "subtitle": f"{category} · {name}",
            "geoRef": {
                "locode": locode,
                "countryCode": resolved_country["code"] if resolved_country else country_code,
                "provinceCode": str(subdivision).strip() if subdivision not in (None, "") else None,
                "basis": basis,
            },
            "source": _row_value(row, "source") or "UN/LOCODE",
            "sourceUrl": _row_value(row, "source_url", "sourceUrl"),
            "updatedAt": _iso(_row_value(row, "fetched_at", "fetchedAt")),
        }

    def _load_unlocode_locations(
        self,
        session: Session,
        locodes: list[str],
        warnings: list[str],
    ) -> dict[str, dict[str, Any]]:
        if not locodes:
            return {}
        rows: list[Any] = []
        try:
            for offset in range(0, len(locodes), 1000):
                batch = locodes[offset:offset + 1000]
                result = session.exec(
                    select(UNLocodeLocation).where(UNLocodeLocation.locode.in_(batch))
                )
                rows.extend(result.all())
        except Exception as exc:  # pragma: no cover - depends on deployment schema
            warnings.append(f"UN/LOCODE 主数据表不可用，城市飞线未绘制（{type(exc).__name__}）")
            return {}
        locations: dict[str, dict[str, Any]] = {}
        for row in rows:
            location = self._unlocode_location(row, warnings)
            if location:
                locations[str(location["locode"]).casefold()] = location
        return locations

    @staticmethod
    def _registered_province_location(fact: Any, warnings: list[str]) -> dict[str, Any] | None:
        """Turn a Customs registered-province fact into an explicit map node."""
        raw_code = _row_value(
            fact,
            "domestic_region_code",
            "domesticRegionCode",
            "registered_province_code",
            "registeredProvinceCode",
            default="",
        )
        province_key = _province_code_key(raw_code)
        endpoint = CHINA_PROVINCE_ENDPOINTS.get(province_key)
        if endpoint is None:
            warnings.append(f"海关事实注册地省份无法解析：{raw_code or 'unknown'}，未绘制")
            return None
        adcode = str(endpoint["adcode"])
        name = str(
            _row_value(
                fact,
                "domestic_region_name",
                "domesticRegionName",
                "registered_province_name",
                "registeredProvinceName",
                default=endpoint["name"],
            )
            or endpoint["name"]
        ).strip()
        lon = _number(_row_value(fact, "domestic_longitude", "domesticLongitude", "longitude", "lon"))
        lat = _number(_row_value(fact, "domestic_latitude", "domesticLatitude", "latitude", "lat"))
        if lon is None:
            lon = float(endpoint["lon"])
        if lat is None:
            lat = float(endpoint["lat"])
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            warnings.append(f"海关事实注册地省份 {name} 坐标无效，未绘制")
            return None
        location_code = f"CN-{adcode}"
        basis = "中国省级行政区代表点；海关注册地省份汇总"
        return {
            "id": f"province-{adcode}",
            "code": location_code,
            "locationCode": location_code,
            "entityType": "node",
            "nodeType": "province",
            "name": name,
            "lon": lon,
            "lat": lat,
            "longitude": lon,
            "latitude": lat,
            "countryCode": "156",
            "countryName": "中国",
            "provinceCode": adcode,
            "province": name,
            "city": None,
            "category": "注册地省份",
            "active": True,
            "status": "海关注册地省份",
            "subtitle": f"注册地省份 · {name}",
            "geoRef": {
                "countryCode": "156",
                "provinceCode": adcode,
                "sourceRegisteredProvinceCode": str(raw_code or "").strip() or None,
                "basis": basis,
            },
        }

    def _customs_province_route_items(
        self,
        facts: list[Any],
        *,
        commodity: str,
        measure: str,
        country: str | None,
        province: str | None,
        bbox: tuple[float, float, float, float] | None,
        warnings: list[str],
    ) -> tuple[list[dict[str, Any]], float, int, str | None, dict[str, float], dict[str, str], list[str]]:
        """Build all-period routes directly from approved province aggregates.

        These facts do not need a Comtrade record-id join: the source already
        identifies the foreign partner and the Chinese registered province.
        The endpoint is deliberately labelled as a province representative
        point, keeping it distinct from a physical port or warehouse. The
        selected map year is retained by the caller for baseline data, but it
        does not filter these approved CSV routes.
        """
        grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        amount_by_unit: dict[str, float] = {}
        source_periods: set[str] = set()
        fact_count = 0
        latest_updated: str | None = None
        unit_labels: dict[str, str] = {}
        for fact in facts:
            if _route_fact_location_type(fact) != "registered_province":
                continue
            period = _as_datetime(_row_value(fact, "period"))
            if period is None:
                continue
            flow = str(_row_value(fact, "flow", default="imports") or "imports").strip().casefold()
            if flow not in {"imports", "exports"}:
                continue
            unit = str(_row_value(fact, "unit", default="") or "").strip()
            fact_measure = _explicit_trade_measure(_row_value(fact, "measure_type", "measureType")) or _trade_measure_type(unit, {})
            if fact_measure != measure or not unit:
                continue
            unit_key = _normalized_unit(unit)
            # A Customs value row may be CNY while the Comtrade baseline uses
            # USD.  Keep that route visible with its own unit; the aggregate
            # mapping stats will be marked mixed below rather than adding the
            # currencies together.
            unit_labels.setdefault(unit_key, unit)
            amount = _number(_row_value(fact, "amount", "value", "quantity"))
            if amount is None or amount <= 0:
                warnings.append("海关注册地省份事实数值无效，未绘制")
                continue
            partner_code = _trade_country_code(
                _row_value(fact, "foreign_country_code", "foreignCountryCode", default=""),
                _row_value(fact, "foreign_country_name", "foreignCountryName", default=None),
            )
            foreign = _country(
                partner_code,
                _row_value(fact, "foreign_country_name", "foreignCountryName", default=None),
            )
            if foreign is None or partner_code == "156":
                warnings.append("海关注册地省份事实缺少可解析境外贸易伙伴，未绘制")
                continue
            province_node = self._registered_province_location(fact, warnings)
            if province_node is None:
                continue
            if country and not (
                _country_matches(partner_code, foreign, country)
                or _country_matches("156", province_node, country)
            ):
                continue
            if not _province_matches_node(province_node, province):
                continue
            origin = province_node if flow == "exports" else foreign
            destination = foreign if flow == "exports" else province_node
            if not (
                _bbox_contains(origin.get("lon"), origin.get("lat"), bbox)
                or _bbox_contains(destination.get("lon"), destination.get("lat"), bbox)
            ):
                continue
            key = (flow, partner_code, str(province_node["locationCode"]), unit_key)
            bucket = grouped.setdefault(
                key,
                {
                    "origin": origin,
                    "destination": destination,
                    "amount": 0.0,
                    "unit": unit,
                    "facts": [],
                    "factIds": set(),
                    "batchIds": set(),
                    "evidenceIds": set(),
                    "confidences": [],
                    "source": None,
                    "sourceUrl": None,
                    "updatedAt": None,
                    "flow": flow,
                    "periods": set(),
                },
            )
            bucket["amount"] += amount
            bucket["facts"].append(fact)
            period_label = period.strftime("%Y-%m")
            bucket["periods"].add(period_label)
            source_periods.add(period_label)
            fact_id = _row_value(fact, "route_fact_id", "routeFactId", "id")
            if fact_id is not None:
                bucket["factIds"].add(str(fact_id))
            batch_id = _row_value(fact, "batch_id", "batchId")
            if batch_id is not None:
                bucket["batchIds"].add(str(batch_id))
            evidence_id = _row_value(fact, "evidence_id", "evidenceId")
            if evidence_id:
                bucket["evidenceIds"].add(str(evidence_id))
            confidence = _number(_row_value(fact, "confidence"))
            if confidence is not None:
                bucket["confidences"].append(confidence)
            bucket["source"] = bucket["source"] or _row_value(fact, "source", default=None)
            bucket["sourceUrl"] = bucket["sourceUrl"] or _row_value(fact, "source_url", "sourceUrl", default=None)
            fact_updated = _iso(_row_value(fact, "updated_at", "updatedAt")) or _iso(period)
            bucket["updatedAt"] = max(value for value in (bucket["updatedAt"], fact_updated) if value) if (bucket["updatedAt"] or fact_updated) else None
            latest_updated = max(value for value in (latest_updated, fact_updated) if value) if (latest_updated or fact_updated) else None
            fact_count += 1
            amount_by_unit[unit_key] = amount_by_unit.get(unit_key, 0.0) + amount

        items: list[dict[str, Any]] = []
        for bucket in sorted(grouped.values(), key=lambda item: item["amount"], reverse=True):
            origin = bucket["origin"]
            destination = bucket["destination"]
            amount = round(bucket["amount"], 4)
            unit = bucket["unit"]
            unit_token = "".join(character if character.isalnum() else "-" for character in str(unit or "unit"))
            bucket_periods = sorted(bucket["periods"])
            source_period_label = (
                bucket_periods[0]
                if len(bucket_periods) == 1
                else f"{bucket_periods[0]}等{len(bucket_periods)}个统计期"
            )
            fact_ids = sorted(bucket["factIds"])
            source_batch_ids = sorted(bucket["batchIds"])
            source_ids = fact_ids or [str(_row_value(fact, "id", default="")) for fact in bucket["facts"]]
            route_item = {
                "id": f"map-route-{origin['code']}-{destination['code']}-all-{measure}-{unit_token}-customs-province",
                "recordId": source_ids[0] if source_ids else None,
                "entityType": "route",
                "name": f"{origin['name']} → {destination['name']}",
                "subtitle": f"{COMMODITY_LABELS.get(commodity, commodity)} · 全时段可见 · 数据期 {source_period_label} · {'数量' if measure == 'quantity' else '金额'} · 海关注册省份汇总",
                "origin": origin,
                "destination": destination,
                "from": origin,
                "to": destination,
                "lon": destination["lon"],
                "lat": destination["lat"],
                "commodity": commodity,
                "commodityLabel": COMMODITY_LABELS.get(commodity, commodity),
                "measureType": measure,
                "amount": amount,
                "value": amount,
                "unit": unit,
                "metric": f"{amount:,.1f} {unit or '数据库单位'}",
                "status": "全时段可见",
                "transportMode": "海运" if abs(origin["lon"] - destination["lon"]) > 25 else "陆运/铁路",
                "period": "all",
                "periodScope": "all",
                "availableForAllPeriods": True,
                "sourcePeriods": bucket_periods,
                "sourcePeriodLabel": source_period_label,
                "warehouseId": None,
                "warehouseCategory": "注册地省份",
                "locationCode": destination.get("locationCode") if destination.get("nodeType") == "province" else origin.get("locationCode"),
                "locationType": "province",
                "mappingStatus": "customs-province",
                "mappingLabel": "海关注册省份汇总",
                "updatedAt": bucket.get("updatedAt"),
                "source": bucket.get("source") or "customs_cn_csv",
                "sourceUrl": bucket.get("sourceUrl"),
                "sourceTable": "trade_route_facts",
                "sourceRecordIds": source_ids,
                "baselineRecordIds": [],
                "sourceBatchIds": source_batch_ids,
                "routeSource": "customs_province",
                "geoRef": {
                    "originCode": origin.get("countryCode") or origin.get("code"),
                    "destinationCode": destination.get("countryCode") or destination.get("code"),
                    "locationCode": destination.get("locationCode") if destination.get("nodeType") == "province" else origin.get("locationCode"),
                    "basis": "中国省级行政区代表点；海关注册地省份汇总",
                    "periodScope": "all",
                },
                "flows": [bucket["flow"]],
                "matchMethods": ["customs-registered-province"],
                "mappingEvidenceIds": sorted(bucket["evidenceIds"]),
            }
            if bucket["confidences"]:
                route_item["mappingConfidence"] = round(min(bucket["confidences"]), 4)
            if measure == "quantity":
                route_item["quantity"] = amount
                route_item["volume"] = amount
            else:
                route_item["tradeValue"] = amount
            items.append(route_item)
        return items[:48], sum(amount_by_unit.values()), fact_count, latest_updated, amount_by_unit, unit_labels, sorted(source_periods)

    @staticmethod
    def _natural_gas_endpoint(location: Mapping[str, Any], *, world: bool = False) -> dict[str, Any]:
        """Build an explicit country/world aggregate node for gas flows."""
        if world:
            return {
                **WORLD_TRADE_CENTER,
                "id": "world-trade-aggregate",
                "entityType": "node",
                "nodeType": "world",
                "locationCode": "WORLD",
                "countryCode": "WORLD",
                "countryName": WORLD_TRADE_CENTER["name"],
                "subtitle": "全球汇总 · 天然气国家级流向示意",
            }
        code = str(location.get("code") or "").strip()
        return {
            **location,
            "id": f"country-{code}",
            "entityType": "node",
            "nodeType": "country",
            "locationCode": code,
            "countryCode": code,
            "countryName": location.get("name"),
            "subtitle": f"{location.get('name') or code} · 天然气国家级汇总",
        }

    def _natural_gas_pipeline_layer(
        self,
        year: int,
        country: str | None,
        province: str | None,
        bbox: tuple[float, float, float, float] | None,
        warnings: list[str],
        *,
        raw_bbox: str | None = None,
        filters_payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return the bundled operating Chinese trunk-network reference.

        This branch intentionally does not touch the material-record tables:
        the reference network describes infrastructure, not an allocation of
        annual country-level gas totals to a particular pipe.
        """
        reference = _natural_gas_pipeline_reference()
        source_url = str(reference.get("sourceUrl") or "").strip() or None
        raw_source_urls = reference.get("sourceUrls")
        source_urls = (
            [str(value).strip() for value in raw_source_urls if str(value).strip()]
            if isinstance(raw_source_urls, list)
            else []
        )
        if source_url and source_url not in source_urls:
            source_urls.insert(0, source_url)
        source_name = str(reference.get("source") or "公开天然气管网资料").strip()
        as_of = str(reference.get("asOf") or "未知日期").strip()
        coordinate_basis = str(
            reference.get("coordinateBasis")
            or "公开资料起终点与主要枢纽代表坐标；主干管网示意，非精确 GIS 线位"
        ).strip()
        coverage = str(
            reference.get("coverage")
            or "中国已投运主干管网及与其相连的亚洲跨境代表段"
        ).strip()
        local_warnings = warnings
        invalid_bbox = bool(raw_bbox and bbox is None)
        if invalid_bbox:
            local_warnings.append("bbox 必须是 minLon,minLat,maxLon,maxLat 四个数字")
        if province:
            local_warnings.append("天然气主干管网为全国参考层，暂不支持省级筛选")

        country_token = str(country or "").strip().casefold()
        china_tokens = {"156", "cn", "chn", "china", "中国"}
        country_supported = not country_token or country_token in china_tokens
        if country_token and not country_supported:
            local_warnings.append("天然气主干管网仅覆盖中国，当前国家筛选无匹配线路")

        items: list[dict[str, Any]] = []
        node_keys: set[str] = set()
        china_country_tokens = {"156", "cn", "chn", "china", "中国"}
        raw_pipelines = reference.get("pipelines") if isinstance(reference, Mapping) else []
        for raw in raw_pipelines if isinstance(raw_pipelines, list) else []:
            if not isinstance(raw, Mapping) or str(raw.get("status") or "").casefold() != "operating":
                continue
            raw_path = raw.get("path")
            path: list[dict[str, Any]] = []
            for index, raw_node in enumerate(raw_path if isinstance(raw_path, list) else []):
                if not isinstance(raw_node, Mapping):
                    continue
                lon = _number(raw_node.get("lon", raw_node.get("longitude")))
                lat = _number(raw_node.get("lat", raw_node.get("latitude")))
                if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                    continue
                node_id = str(raw_node.get("id") or f"{raw.get('id', 'pipeline')}-node-{index}").strip()
                raw_country_code = str(
                    raw_node.get("countryCode")
                    or raw_node.get("country_code")
                    or "156"
                ).strip()
                country_code = raw_country_code or "156"
                country_token = country_code.casefold()
                is_foreign = bool(raw_node.get("foreign")) or country_token not in china_country_tokens
                country_name = str(
                    raw_node.get("countryName")
                    or raw_node.get("country_name")
                    or ("中国" if not is_foreign else "境外")
                ).strip()
                raw_node_type = str(raw_node.get("nodeType") or "").strip()
                node_type = raw_node_type or ("cross-border" if is_foreign else "pipeline-node")
                node = {
                    "id": node_id,
                    "code": node_id,
                    "name": str(raw_node.get("name") or node_id).strip(),
                    "lon": lon,
                    "lat": lat,
                    "nodeType": node_type,
                    "countryCode": country_code,
                    "countryName": country_name,
                    "foreign": is_foreign,
                    "hub": bool(raw_node.get("hub")),
                }
                for field in ("boundary", "region", "note"):
                    value = str(raw_node.get(field) or "").strip()
                    if value:
                        node[field] = value
                path.append(node)
            if len(path) < 2:
                local_warnings.append(f"管道 {raw.get('id') or 'unknown'} 路径坐标不足，未绘制")
                continue
            if invalid_bbox or (bbox is not None and not any(
                _bbox_contains(node["lon"], node["lat"], bbox) for node in path
            )):
                continue
            if not country_supported:
                continue
            from_node = dict(path[0])
            to_node = dict(path[-1])
            pipeline_id = str(raw.get("id") or "").strip()
            if not pipeline_id:
                local_warnings.append("管道参考数据缺少稳定 ID，未绘制")
                continue
            for node in path:
                if node.get("hub") or node["id"] in {from_node["id"], to_node["id"]}:
                    node_keys.add(node["id"])
            direction = str(raw.get("direction") or "名义方向未注明").strip()
            pipeline_name = str(raw.get("name") or pipeline_id).strip()
            system = str(raw.get("system") or "中国天然气主干管网").strip()
            foreign_nodes = [node for node in path if node.get("foreign")]
            foreign_countries = list(dict.fromkeys(
                str(node.get("countryName") or "境外").strip()
                for node in foreign_nodes
            ))
            cross_border = bool(foreign_nodes or raw.get("crossBorder"))
            cross_border_node_ids = [str(node["id"]) for node in foreign_nodes if node.get("id")]
            item = {
                "id": f"map-pipeline-{pipeline_id}",
                "pipelineId": pipeline_id,
                "entityType": "pipeline",
                "name": pipeline_name,
                "pipelineName": pipeline_name,
                "system": system,
                "subtitle": f"{system} · 已投运 · 主干管网示意",
                "from": from_node,
                "to": to_node,
                "origin": from_node,
                "destination": to_node,
                "path": path,
                "crossBorder": cross_border,
                "foreignCountries": foreign_countries,
                "crossBorderNodeIds": cross_border_node_ids,
                "crossBorderNote": (
                    "含境外气源端与跨境入境段代表坐标；线路为示意，非精确 GIS 线位"
                    if cross_border else None
                ),
                "status": "已投运",
                "statusCode": "operating",
                "statusLabel": str(raw.get("statusLabel") or "已投运").strip(),
                "direction": direction,
                "nominalDirection": direction,
                "coordinateAccuracy": "schematic",
                "coordinateAccuracyLabel": "公开资料代表坐标（示意）",
                "coordinateBasis": coordinate_basis,
                "source": source_name,
                "sourceUrl": raw.get("sourceUrl") or source_url,
                "sourceDate": raw.get("sourceDate") or as_of,
                "sourceTable": "official_pipeline_reference",
                "routeSource": NATURAL_GAS_PIPELINE_ROUTE_SOURCE,
                "mappingStatus": "pipeline-reference",
                "mappingLabel": "官方公开主干管网示意",
                "locationType": "pipeline",
                "commodity": "natural_gas",
                "commodityLabel": COMMODITY_LABELS["natural_gas"],
                "period": as_of,
                "periodScope": "reference_as_of",
                "availableForAllPeriods": True,
                "updatedAt": f"{as_of}T00:00:00Z" if len(as_of) == 10 else as_of,
                "countryCode": "156",
                "countryName": "中国",
                "detailAvailable": True,
                "detailUnavailable": False,
                "detailNote": "方向动画为名义输送方向，不代表实时输气状态或流量",
                "flows": [direction],
                "sourceRecordIds": [],
                "evidenceIds": [],
                "matchMethods": ["official-pipeline-reference"],
            }
            items.append(item)

        items.sort(key=lambda item: str(item.get("name") or ""))
        pipeline_count = len(items)
        foreign_countries = sorted({
            country
            for item in items
            for country in item.get("foreignCountries", [])
            if country
        })
        pipeline_stats = {
            "pipelineCount": pipeline_count,
            "nodeCount": len(node_keys),
            "crossBorderPipelineCount": sum(1 for item in items if item.get("crossBorder")),
            "foreignNodeCount": sum(len(item.get("crossBorderNodeIds", [])) for item in items),
            "foreignCountries": foreign_countries,
            "statusScope": "operating",
            "directionBasis": "nominal",
            "accuracy": "schematic",
            "coverage": coverage,
            "source": source_name,
            "sourceUrl": source_url,
            "sourceUrls": source_urls,
            "asOf": as_of,
        }
        status = "available" if items else "empty"
        payload = {
            "layerId": "trade-route",
            "version": f"official-pipeline-{reference.get('version', '1')}-{as_of}",
            "updatedAt": f"{as_of}T00:00:00Z" if len(as_of) == 10 else as_of,
            "provider": "official-reference",
            "sourceProvider": "official-reference",
            "dataMode": "reference",
            "status": status,
            "availability": status,
            "disabledReason": None,
            "coordinateSystem": "EPSG:4326",
            "representation": NATURAL_GAS_PIPELINE_REPRESENTATION,
            "detailLevel": NATURAL_GAS_PIPELINE_DETAIL_LEVEL,
            "asOf": as_of,
            "coordinateBasis": coordinate_basis,
            "networkScope": "china_and_asian_cross_border_context",
            "networkScopeLabel": "中国及亚洲跨境天然气主干管网",
            "coverage": coverage,
            "sourceUrls": source_urls,
            "items": items,
            "sourceRecordIds": [],
            "warnings": list(dict.fromkeys(local_warnings))[:20],
            "warningDetails": _warning_details("trade-route", local_warnings),
            "filters": dict(filters_payload or {}),
            "filterSupport": {
                "country": "supported",
                "province": "unsupported",
                "bbox": "supported",
                "year": "not_applicable",
                "measure": "not_applicable",
            },
            "pipelineStats": pipeline_stats,
            "referenceNotice": "线路为公开资料整理的中国主干管网及亚洲跨境接入示意，方向动画不代表实时输气状态或流量。",
            "detailAvailable": True,
        }
        return payload

    def _natural_gas_aggregate_routes(
        self,
        session: Session,
        year: int,
        country: str | None,
        bbox: tuple[float, float, float, float] | None,
        warnings: list[str],
        *,
        province: str | None = None,
        measure: str = "quantity",
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Render gas totals directly as clearly labelled country-level flows.

        EIA/JODI gas records are country aggregates and normally have no
        partner, port, province, warehouse, or pipeline geometry.  They are
        still useful on the map, so imports point from the global aggregate to
        the reporting country and exports point in the opposite direction.
        The payload deliberately carries the limitation instead of presenting
        representative country centres as real pipeline locations.
        """
        measure = _normalize_trade_measure(measure)
        stats = self._reset_trade_mapping_stats(measure)
        stats.update({
            "baselineSource": "eia/jodi",
            "routeSource": NATURAL_GAS_ROUTE_SOURCE,
            "sourcePeriodScope": "selected_year_latest",
            "effectiveYear": year,
            "naturalGasDetailUnavailable": True,
            "detailNote": NATURAL_GAS_DETAIL_NOTE,
            "provinceIgnored": True,
            "portMappingRequired": False,
            "routeMode": "country-aggregate",
            "aggregateSources": [],
            "sourcePeriodLabels": [],
        })
        # This is intentionally visible even when a country has no current
        # record, so an operator does not mistake a missing detailed pipeline
        # geometry for a failed map renderer.
        warnings.insert(
            0,
            f"天然气已直接按国家级进出口总量绘制；{NATURAL_GAS_DETAIL_NOTE}，飞线仅为国家级流向示意",
        )

        records_seen = 0
        measure_records = 0
        units: dict[str, str] = {}
        unmapped_amount_by_unit: dict[str, float] = {}
        unmapped_record_count = 0
        aggregate_sources: set[str] = set()
        source_periods: set[str] = set()
        candidates: dict[tuple[str, str], tuple[MaterialRecord, dict[str, Any], str]] = {}

        def add_unmapped(amount: float, unit: str, message: str) -> None:
            nonlocal unmapped_record_count
            unmapped_record_count += 1
            unit_key = _normalized_unit(unit) or "unknown"
            unmapped_amount_by_unit[unit_key] = unmapped_amount_by_unit.get(unit_key, 0.0) + amount
            warnings.append(message)

        def reporter_location(record: MaterialRecord, metadata: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
            geo_ref = _as_dict(record.geo_ref)
            name = _first_value(
                geo_ref.get("country_name"),
                geo_ref.get("countryName"),
                metadata.get("countryName"),
                metadata.get("reporterName"),
                record.region,
            )
            raw_codes = (
                geo_ref.get("country_code"),
                geo_ref.get("countryCode"),
                metadata.get("countryCode"),
                metadata.get("country_code"),
                metadata.get("reporterCode"),
                metadata.get("reporter_code"),
                record.region,
            )
            for raw_code in raw_codes:
                if raw_code is None or str(raw_code).strip() == "":
                    continue
                location = _country(raw_code, name)
                if location is not None:
                    return _trade_country_code(raw_code, name), location
            return None

        def is_better(new_record: MaterialRecord, current_record: MaterialRecord) -> bool:
            new_source = str(new_record.source or "").strip().casefold()
            current_source = str(current_record.source or "").strip().casefold()
            new_priority = _NATURAL_GAS_SOURCE_PRIORITY.get(new_source, 99)
            current_priority = _NATURAL_GAS_SOURCE_PRIORITY.get(current_source, 99)
            if new_priority != current_priority:
                return new_priority < current_priority
            return _record_sort_key(new_record) > _record_sort_key(current_record)

        for metric in ("imports", "exports"):
            for record in self._material_records(session, "natural_gas", metric, year):
                records_seen += 1
                amount = _number(record.value)
                unit = str(record.unit or "").strip()
                if amount is None or amount <= 0:
                    warnings.append(f"记录 {record.record_id} 缺少有效正的天然气数量，未绘制")
                    continue
                metadata = _as_dict(record.raw_metadata)
                record_measure = _natural_gas_measure_type(unit, metadata)
                if record_measure != measure:
                    continue
                measure_records += 1
                unit_key = _normalized_unit(unit) or "unknown"
                units.setdefault(unit_key, unit or "数据库单位")
                flow_value = _first_value(
                    metadata.get("flow"),
                    metadata.get("tradeFlow"),
                    metadata.get("trade_flow"),
                    metadata.get("direction"),
                    metadata.get("tradeDirection"),
                    metadata.get("flowCode"),
                    metadata.get("flow_code"),
                    metadata.get("进出口"),
                )
                if flow_value is None:
                    flow = metric
                else:
                    flow_token = str(flow_value).strip().casefold()
                    is_export = _is_export_flow(flow_value) or flow_token in {"totexpsb", "totexp", "exp"}
                    flow = "exports" if is_export else "imports"
                resolved = reporter_location(record, metadata)
                if resolved is None:
                    add_unmapped(
                        amount,
                        unit,
                        f"记录 {record.record_id} 缺少可解析的天然气国家级位置，未绘制",
                    )
                    continue
                reporter_code, location = resolved
                if country and not _country_matches(reporter_code, location, country):
                    continue
                source = str(record.source or "unknown").strip().casefold() or "unknown"
                aggregate_sources.add(source)
                period = _as_datetime(record.period)
                if period is not None:
                    source_periods.add(period.strftime("%Y-%m"))
                key = (flow, reporter_code)
                current = candidates.get(key)
                if current is None or is_better(record, current[0]):
                    candidates[key] = (record, location, flow)

        mapped_amount_by_unit: dict[str, float] = {}
        selected_amount = 0.0
        updated_candidates: list[str] = []
        for record, _location, _flow in candidates.values():
            amount = _number(record.value) or 0.0
            unit_key = _normalized_unit(record.unit) or "unknown"
            mapped_amount_by_unit[unit_key] = mapped_amount_by_unit.get(unit_key, 0.0) + amount
            selected_amount += amount
            updated_candidates.extend(
                value for value in (_iso(record.fetched_at), _iso(record.period)) if value
            )

        unmapped_amount = sum(unmapped_amount_by_unit.values())
        stats["mappedRecordCount"] = len(candidates)
        stats["unmappedRecordCount"] = unmapped_record_count
        stats["mappedAmountByUnit"] = {
            units.get(unit_key, unit_key): round(amount, 4)
            for unit_key, amount in mapped_amount_by_unit.items()
        }
        stats["unmappedAmountByUnit"] = {
            units.get(unit_key, unit_key): round(amount, 4)
            for unit_key, amount in unmapped_amount_by_unit.items()
        }
        stats["aggregateSources"] = sorted(aggregate_sources)
        stats["sourcePeriodLabels"] = sorted(source_periods)
        stats["selectedRecordCount"] = measure_records
        stats["baselineRecordCount"] = measure_records
        stats["unit"] = next(iter(units.values())) if len(units) == 1 else ("mixed" if units else None)
        stats["mappedAmount"] = round(selected_amount, 4)
        stats["unmappedAmount"] = round(unmapped_amount, 4)
        stats["baselineAmount"] = round(selected_amount + unmapped_amount, 4)
        stats["sourceAmount"] = round(selected_amount, 4)
        if len(units) > 1:
            stats["mappedAmount"] = None
            stats["unmappedAmount"] = None
            stats["baselineAmount"] = None
            stats["sourceAmount"] = None
            stats["coverageRatio"] = None
            stats["sourceDifferenceAmount"] = None
        elif stats["baselineAmount"] > 0:
            stats["coverageRatio"] = round(selected_amount / stats["baselineAmount"], 6)
            stats["sourceDifferenceAmount"] = round(selected_amount - stats["baselineAmount"], 4)
        else:
            stats["coverageRatio"] = 0.0
            stats["sourceDifferenceAmount"] = 0.0

        if candidates:
            stats["reasonCode"] = "partial_mapping" if unmapped_record_count else "available"
        elif not records_seen:
            stats["reasonCode"] = "no_trade_records"
            warnings.insert(0, "当前年份没有可用的天然气国家级进出口记录")
        elif not measure_records:
            stats["reasonCode"] = "no_trade_records_for_measure"
            warnings.insert(0, "当前年份没有可用的天然气实物数量记录")
        elif country:
            stats["reasonCode"] = "natural_gas_aggregate_no_matching_country"
        else:
            stats["reasonCode"] = "natural_gas_aggregate_no_country"

        world = self._natural_gas_endpoint(WORLD_TRADE_CENTER, world=True)
        items: list[dict[str, Any]] = []
        for (flow, reporter_code), (record, location, _flow) in candidates.items():
            amount = _number(record.value)
            if amount is None or amount <= 0:
                continue
            reporter = self._natural_gas_endpoint(location)
            origin, destination = (reporter, world) if flow == "exports" else (world, reporter)
            if not (
                _bbox_contains(origin.get("lon"), origin.get("lat"), bbox)
                or _bbox_contains(destination.get("lon"), destination.get("lat"), bbox)
            ):
                continue
            period = _as_datetime(record.period)
            period_label = period.strftime("%Y-%m") if period is not None else str(record.period or "未知期间")
            unit = str(record.unit or "数据库单位").strip()
            unit_token = "".join(character if character.isalnum() else "-" for character in unit)
            flow_label = "出口" if flow == "exports" else "进口"
            detail_note = NATURAL_GAS_DETAIL_NOTE
            route_item = {
                "id": f"map-route-natural-gas-{reporter_code}-{flow}-{unit_token or 'unit'}",
                "recordId": record.record_id,
                "entityType": "route",
                "name": f"{origin['name']} → {destination['name']}",
                "subtitle": f"天然气 · {period_label} · {flow_label} · 国家级流向示意 · {detail_note}",
                "origin": origin,
                "destination": destination,
                "from": origin,
                "to": destination,
                "lon": destination["lon"],
                "lat": destination["lat"],
                "commodity": "natural_gas",
                "commodityLabel": COMMODITY_LABELS["natural_gas"],
                "measureType": measure,
                "amount": round(amount, 4),
                "value": round(amount, 4),
                "unit": unit,
                "metric": f"{amount:,.1f} {unit}",
                "status": "国家级流向示意",
                "transportMode": "天然气管道/跨境气流（位置不可细分）",
                "period": period_label,
                "periodScope": "selected_year_latest",
                "sourcePeriodLabel": period_label,
                "availableForAllPeriods": False,
                "warehouseId": None,
                "locationCode": reporter_code,
                "locationType": "country",
                "mappingStatus": "natural-gas-aggregate",
                "mappingLabel": "天然气管道示意（国家级总量）",
                "countryAggregate": True,
                "updatedAt": _iso(record.fetched_at) or _iso(record.period),
                "source": record.source,
                "sourceUrl": record.source_url,
                "sourceTable": "material_records",
                "sourceRecordIds": [record.record_id],
                "baselineRecordIds": [record.record_id],
                "sourceBatchIds": [],
                "routeSource": NATURAL_GAS_ROUTE_SOURCE,
                "geoRef": {
                    "originCode": origin.get("countryCode") or origin.get("code"),
                    "destinationCode": destination.get("countryCode") or destination.get("code"),
                    "reporterCode": reporter_code,
                    "basis": "国家级进出口总量代表点；不代表实际天然气管道位置",
                    "detailUnavailable": True,
                    "detailNote": detail_note,
                },
                "flows": [flow],
                "matchMethods": ["country-aggregate"],
                "mappingEvidenceIds": [],
                "detailUnavailable": True,
                "detailNote": detail_note,
            }
            if measure == "quantity":
                route_item["quantity"] = round(amount, 4)
                route_item["volume"] = round(amount, 4)
            else:
                route_item["tradeValue"] = round(amount, 4)
            items.append(route_item)

        stats["updatedAt"] = max(updated_candidates, default=None)
        items.sort(key=lambda item: _number(item.get("amount")) or 0.0, reverse=True)
        return items[:48], stats["updatedAt"]

    def _trade(
        self,
        session: Session,
        commodity: str,
        year: int,
        country: str | None,
        bbox: tuple[float, float, float, float] | None,
        warnings: list[str],
        *,
        province: str | None = None,
        measure: str = "quantity",
        include_unmapped: bool = False,
    ) -> tuple[list[dict[str, Any]], str | None]:
        measure = _normalize_trade_measure(measure)
        if str(commodity or "").strip().casefold() in {"natural_gas", "天然气"}:
            payload = self._natural_gas_pipeline_layer(
                year,
                country,
                province,
                bbox,
                warnings,
                raw_bbox=None,
                filters_payload={
                    "commodity": "natural_gas",
                    "year": year,
                    "period": str(year),
                    "country": country,
                    "province": province,
                    "bbox": None,
                    "measure": measure,
                },
            )
            return payload["items"], payload.get("updatedAt")
        stats = self._reset_trade_mapping_stats(measure)
        records = _dedupe_trade_records(self._material_records(session, commodity, "trade_flow", year), commodity)
        grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        candidate_records: list[tuple[MaterialRecord, dict[str, Any], dict[str, Any], float, dict[str, Any], bool]] = []
        units: dict[str, str] = {}
        mapped_amount_by_unit: dict[str, float] = {}
        unmapped_amount_by_unit: dict[str, float] = {}
        valid_amount_by_id: dict[str, float] = {}
        record_measure_by_id: dict[str, str | None] = {}
        selected_record_count = 0
        baseline_amount = 0.0
        route_sources: set[str] = set()
        source_amount = 0.0
        for record in records:
            amount = _number(record.value)
            if amount is None or amount < 0:
                warnings.append(f"记录 {record.record_id} 缺少有效非负贸易数值，未绘制")
                continue
            metadata = _as_dict(record.raw_metadata)
            unit = str(record.unit or "").strip()
            record_measure = _trade_measure_type(unit, metadata)
            valid_amount_by_id[record.record_id] = amount
            record_measure_by_id[record.record_id] = record_measure
            if record_measure is None:
                warnings.append(f"记录 {record.record_id} 的单位无法识别为数量或金额，未绘制")
                continue
            if record_measure != measure:
                # Do not count another measure as unmapped quantity/value.  A
                # later allocation lookup lets us explain the mismatch only
                # when the operator actually supplied a mapping for it.
                continue
            selected_record_count += 1
            baseline_amount += amount
            if unit:
                units.setdefault(_normalized_unit(unit), unit)
            flow_value = (
                metadata.get("flow") or metadata.get("tradeFlow")
                or metadata.get("trade_flow") or metadata.get("direction")
                or metadata.get("tradeDirection") or metadata.get("tradeMetric")
                or metadata.get("trade_metric") or metadata.get("进出口")
            )
            is_export = _is_export_flow(flow_value)
            origin, destination = _trade_endpoints(metadata, is_export)
            if origin is None or destination is None:
                warnings.append(f"记录 {record.record_id} 的贸易端点无法定位，未绘制")
                stats["unmappedRecordCount"] += 1
                stats["unmappedAmount"] += amount
                unit_key = _normalized_unit(unit) or "unknown"
                unmapped_amount_by_unit[unit_key] = unmapped_amount_by_unit.get(unit_key, 0.0) + amount
                stats["unmappedQuantity"] += amount if measure == "quantity" else 0.0
                stats["unmappedValue"] += amount if measure == "value" else 0.0
                continue
            # Keep the parsed direction with the candidate so rows that only
            # contain ``partnerCode`` still render exports from China to the
            # partner rather than being treated as imports.
            candidate_records.append((record, origin, destination, amount, metadata, is_export))

        # Query allocations for every valid record, not only records selected
        # by the current measure.  This gives the UI a useful unit-mismatch
        # warning while keeping the selected measure's counters isolated.
        allocation_record_ids = sorted(valid_amount_by_id)
        allocation_rows = self._load_trade_allocations(session, allocation_record_ids, warnings) if allocation_record_ids else []
        allocations_by_record: dict[str, list[Any]] = {}
        warehouse_ids: set[str] = set()
        for allocation in allocation_rows:
            source_record_id = str(_row_value(allocation, "source_record_id", "sourceRecordId", "record_id", "recordId", default="") or "").strip()
            warehouse_id = str(_row_value(allocation, "warehouse_id", "warehouseId", default="") or "").strip()
            if not source_record_id or not warehouse_id or source_record_id not in valid_amount_by_id:
                continue
            allocations_by_record.setdefault(source_record_id, []).append(allocation)
            warehouse_ids.add(warehouse_id)
        for source_record_id, source_allocations in allocations_by_record.items():
            if record_measure_by_id.get(source_record_id) not in {measure, None}:
                warnings.append(f"记录 {source_record_id} 与{measure}口径单位不一致，未绘制")
        warehouses = self._load_warehouses(session, sorted(warehouse_ids), warnings) if warehouse_ids else {}

        # City/port provenance is a separate, evidence-backed mapping.  It is
        # used only when a record has no valid warehouse allocation; this
        # prevents the same amount from being rendered twice while allowing a
        # customs port or consignee city to act as an explicit endpoint.
        location_rows = self._load_trade_location_provenance(session, allocation_record_ids, warnings) if allocation_record_ids else []
        locations_by_record: dict[str, list[Any]] = {}
        locode_ids: set[str] = set()
        for provenance in location_rows:
            source_record_id = str(_row_value(provenance, "source_record_id", "sourceRecordId", "record_id", "recordId", default="") or "").strip()
            locode = str(_row_value(provenance, "locode", "location_code", "locationCode", default="") or "").strip().upper()
            if not source_record_id or not locode or source_record_id not in valid_amount_by_id:
                continue
            locations_by_record.setdefault(source_record_id, []).append(provenance)
            locode_ids.add(locode)
        locations = self._load_unlocode_locations(session, sorted(locode_ids), warnings) if locode_ids else {}

        # Customs route facts are the second-priority route source.  They are
        # loaded by commodity/measure rather than by material record id
        # because a Customs export may not contain the dashboard's generated
        # record_id. Port facts remain limited to the selected year, while
        # registered-province CSV aggregates intentionally span all periods.
        customs_facts = self._load_trade_route_facts(session, commodity, None, measure, warnings)
        customs_port_facts: list[Any] = []
        customs_province_facts: list[Any] = []
        for fact in customs_facts:
            location_type = _route_fact_location_type(fact)
            if location_type == "registered_province":
                customs_province_facts.append(fact)
                continue
            if location_type != "port":
                continue
            period = _as_datetime(_row_value(fact, "period"))
            if period is not None and period.year == year:
                customs_port_facts.append(fact)
        customs_by_key: dict[tuple[Any, ...], list[Any]] = {}
        customs_locode_ids: set[str] = set()
        pending_customs_count = self._load_pending_trade_route_facts(session, commodity, year, measure, warnings)
        for fact in customs_port_facts:
            period = _as_datetime(_row_value(fact, "period"))
            if period is None:
                continue
            flow = str(_row_value(fact, "flow", default="imports") or "imports").strip().casefold()
            if flow not in {"imports", "exports"}:
                continue
            partner = _trade_country_code(_row_value(fact, "foreign_country_code", "foreignCountryCode", default=""))
            unit = str(_row_value(fact, "unit", default="") or "").strip()
            fact_measure = _explicit_trade_measure(_row_value(fact, "measure_type", "measureType")) or _trade_measure_type(unit, {})
            if fact_measure != measure or not partner or not unit:
                continue
            fact_key = (period.year, period.month, flow, partner, fact_measure, _normalized_unit(unit))
            customs_by_key.setdefault(fact_key, []).append(fact)
            locode = str(_row_value(fact, "locode", "location_code", "locationCode", default="") or "").strip().upper()
            if locode:
                customs_locode_ids.add(locode)
        missing_customs_locodes = sorted(customs_locode_ids - set(locations))
        if missing_customs_locodes:
            locations.update(self._load_unlocode_locations(session, missing_customs_locodes, warnings))
        stats["unresolvedPortCount"] = sum(
            1 for fact in customs_port_facts
            if (
                str(_row_value(fact, "locode", "location_code", "locationCode", default="") or "").strip().upper().casefold() not in locations
                or str(locations.get(str(_row_value(fact, "locode", "location_code", "locationCode", default="") or "").strip().upper().casefold(), {}).get("countryCode") or "") != "156"
            )
        )

        # An aggregate Customs CSV has an explicit registered province but no
        # port/UNLOCODE.  Render those approved facts as province-endpoint
        # routes directly; they do not consume or duplicate a Comtrade
        # record-id allocation.
        province_route_items, province_source_amount, province_fact_count, province_updated, province_amount_by_unit, province_unit_labels, province_source_periods = self._customs_province_route_items(
            customs_province_facts,
            commodity=commodity,
            measure=measure,
            country=country,
            province=province,
            bbox=bbox,
            warnings=warnings,
        )
        for unit_key, amount in province_amount_by_unit.items():
            units.setdefault(unit_key, province_unit_labels.get(unit_key, unit_key))
            mapped_amount_by_unit[unit_key] = mapped_amount_by_unit.get(unit_key, 0.0) + amount
        if province_route_items:
            route_sources.add("customs_province")
            stats["customsProvinceMappedRecordCount"] += province_fact_count
            stats["customsProvinceMappedAmount"] += province_source_amount
            stats["mappedRecordCount"] += province_fact_count
            stats["mappedAmount"] += province_source_amount
            source_amount += province_source_amount
            stats["sourcePeriodScope"] = "all"
            stats["customsProvincePeriodCount"] = len(province_source_periods)
            stats["customsProvinceSourcePeriods"] = province_source_periods

        if len(units) == 1:
            stats["unit"] = next(iter(units.values()))
        elif len(units) > 1:
            stats["unit"] = "mixed"
            warnings.insert(0, f"{measure}口径包含多个未换算单位，线路按单位分别汇总")

        for record, origin, destination, amount, metadata, is_export in candidate_records:
            valid_allocations: list[tuple[Any, dict[str, Any], float]] = []
            allocated_total = 0.0
            for allocation in allocations_by_record.get(record.record_id, []):
                warehouse_id = str(_row_value(allocation, "warehouse_id", "warehouseId", default="") or "").strip()
                review_status = str(_row_value(allocation, "review_status", "reviewStatus", default="approved") or "approved").strip().casefold()
                if not _is_approved_mapping(review_status):
                    warnings.append(f"记录 {record.record_id} 的仓储分配尚未审核（{review_status}），未绘制")
                    continue
                warehouse = warehouses.get(warehouse_id.casefold())
                allocation_amount = _number(_row_value(allocation, "allocated_quantity", "allocatedQuantity", "allocation_quantity", "quantity"))
                allocation_unit = str(_row_value(allocation, "unit", default="") or "").strip()
                if warehouse is None:
                    warnings.append(f"记录 {record.record_id} 关联了未知或停用仓库 {warehouse_id}，未绘制")
                    continue
                if allocation_amount is None or allocation_amount <= 0:
                    warnings.append(f"记录 {record.record_id} 的仓储分配数量无效，未绘制")
                    continue
                if not allocation_unit or not str(record.unit or "").strip():
                    warnings.append(f"记录 {record.record_id} 或仓储分配缺少单位，未绘制")
                    continue
                if _normalized_unit(allocation_unit) != _normalized_unit(record.unit):
                    warnings.append(f"记录 {record.record_id} 与仓储分配单位不一致，未绘制")
                    continue
                allocated_total += allocation_amount
                valid_allocations.append((allocation, warehouse, allocation_amount))
            if allocated_total > amount + 1e-9:
                warnings.append(f"记录 {record.record_id} 的仓储分配超过贸易数量，未绘制")
                valid_allocations = []
                allocated_total = 0.0

            mapping_kind = "warehouse"
            mapping_rows: list[tuple[Any, dict[str, Any], float]] = valid_allocations
            # A reviewed Customs fact is preferred to the older city
            # provenance path, but only after a valid warehouse allocation has
            # been ruled out for this particular baseline record.  Facts are
            # keyed by month/direction/partner/measure/unit and may be larger
            # or smaller than the Comtrade baseline; both values are retained
            # for coverage diagnostics.
            if not valid_allocations:
                flow = "exports" if is_export else "imports"
                foreign = destination if is_export else origin
                fact_key = (
                    record.period.year if isinstance(record.period, datetime) else year,
                    record.period.month if isinstance(record.period, datetime) else 1,
                    flow,
                    _trade_country_code((foreign or {}).get("code")),
                    measure,
                    _normalized_unit(record.unit),
                )
                valid_customs: list[tuple[Any, dict[str, Any], float]] = []
                for fact in customs_by_key.get(fact_key, []):
                    locode = str(_row_value(fact, "locode", "location_code", "locationCode", default="") or "").strip().upper()
                    mapped_node = locations.get(locode.casefold())
                    fact_amount = _number(_row_value(fact, "amount", "value", "quantity"))
                    fact_unit = str(_row_value(fact, "unit", default="") or "").strip()
                    if mapped_node is None or str(mapped_node.get("countryCode") or "").strip() != "156":
                        warnings.append(f"海关事实 {locode or 'unknown'} 没有有效口岸坐标，未绘制")
                        continue
                    if fact_amount is None or fact_amount <= 0 or _normalized_unit(fact_unit) != _normalized_unit(record.unit):
                        warnings.append(f"记录 {record.record_id} 与海关口岸事实单位或数值不一致，未绘制")
                        continue
                    valid_customs.append((fact, mapped_node, fact_amount))
                if valid_customs:
                    mapping_kind = "customs_port"
                    mapping_rows = valid_customs
                    allocated_total = sum(amount_value for _fact, _node, amount_value in valid_customs)
            # A city/port route is allowed only when the record has no valid
            # warehouse allocation.  The provenance row must point to a
            # usable UN/LOCODE location, carry the same measure/unit and be
            # approved by an operator.  This is an explicit evidence path,
            # not a country-centre or nearest-city fallback.
            if not valid_allocations and mapping_kind != "customs_port" and not customs_port_facts:
                valid_location_allocations: list[tuple[Any, dict[str, Any], float]] = []
                location_total = 0.0
                expected_role = "origin" if is_export else "destination"
                for provenance in locations_by_record.get(record.record_id, []):
                    review_status = str(_row_value(provenance, "review_status", "reviewStatus", default="pending") or "pending").strip().casefold()
                    if not _is_approved_mapping(review_status, default="pending"):
                        warnings.append(f"记录 {record.record_id} 的城市/口岸溯源尚未审核（{review_status}），未绘制")
                        continue
                    role = str(_row_value(provenance, "role", "locationRole", default="") or "").strip().casefold()
                    if role != expected_role:
                        warnings.append(f"记录 {record.record_id} 的城市/口岸溯源方向不匹配，未绘制")
                        continue
                    locode = str(_row_value(provenance, "locode", "location_code", "locationCode", default="") or "").strip().upper()
                    location = locations.get(locode.casefold())
                    provenance_amount = _number(_row_value(provenance, "amount", "allocated_amount", "allocatedAmount", "quantity", "value"))
                    provenance_unit = str(_row_value(provenance, "unit", default="") or "").strip()
                    provenance_measure = str(_row_value(provenance, "measure_type", "measureType", default="") or "").strip()
                    if location is None:
                        warnings.append(f"记录 {record.record_id} 关联了未知或无效 UN/LOCODE {locode}，未绘制")
                        continue
                    if provenance_amount is None or provenance_amount <= 0:
                        warnings.append(f"记录 {record.record_id} 的城市/口岸分配数量无效，未绘制")
                        continue
                    if not provenance_unit or _normalized_unit(provenance_unit) != _normalized_unit(record.unit):
                        warnings.append(f"记录 {record.record_id} 与城市/口岸分配单位不一致，未绘制")
                        continue
                    inferred_measure = _trade_measure_type(provenance_unit, {})
                    explicit_measure = _explicit_trade_measure(provenance_measure)
                    if provenance_measure and explicit_measure is None:
                        warnings.append(f"记录 {record.record_id} 的城市/口岸分配口径无效，未绘制")
                        continue
                    if explicit_measure and explicit_measure != measure:
                        warnings.append(f"记录 {record.record_id} 与城市/口岸分配口径不一致，未绘制")
                        continue
                    if inferred_measure != measure:
                        warnings.append(f"记录 {record.record_id} 的城市/口岸单位不属于当前{measure}口径，未绘制")
                        continue
                    location_total += provenance_amount
                    valid_location_allocations.append((provenance, location, provenance_amount))
                if location_total > amount + 1e-9:
                    warnings.append(f"记录 {record.record_id} 的城市/口岸分配超过贸易数量，未绘制")
                    valid_location_allocations = []
                    location_total = 0.0
                if valid_location_allocations:
                    mapping_kind = "city"
                    mapping_rows = valid_location_allocations
                    allocated_total = location_total
            elif not valid_allocations and mapping_kind != "customs_port" and customs_port_facts:
                warnings.append(f"记录 {record.record_id} 未匹配到有效海关口岸事实，当前筛选已有口岸明细，未混用城市溯源")

            if allocated_total > 0:
                stats["mappedRecordCount"] += 1
                stats["mappedAmount"] += allocated_total
                source_amount += allocated_total
                route_sources.add("customs_port" if mapping_kind == "customs_port" else ("warehouse" if mapping_kind == "warehouse" else "city-provenance"))
                if mapping_kind == "warehouse":
                    stats["warehouseMappedRecordCount"] += 1
                    stats["warehouseMappedAmount"] += allocated_total
                elif mapping_kind == "customs_port":
                    stats.setdefault("customsMappedRecordCount", 0)
                    stats.setdefault("customsMappedAmount", 0.0)
                    stats["customsMappedRecordCount"] += 1
                    stats["customsMappedAmount"] += allocated_total
                else:
                    stats["cityMappedRecordCount"] += 1
                    stats["cityMappedAmount"] += allocated_total
                unit_key = _normalized_unit(record.unit) or "unknown"
                mapped_amount_by_unit[unit_key] = mapped_amount_by_unit.get(unit_key, 0.0) + allocated_total
            remaining = max(amount - allocated_total, 0.0)
            if remaining > 1e-9:
                stats["unmappedRecordCount"] += 1
                stats["unmappedAmount"] += remaining
                unit_key = _normalized_unit(record.unit) or "unknown"
                unmapped_amount_by_unit[unit_key] = unmapped_amount_by_unit.get(unit_key, 0.0) + remaining
                stats["unmappedQuantity"] += remaining if measure == "quantity" else 0.0
                stats["unmappedValue"] += remaining if measure == "value" else 0.0
                warnings.append(
                    f"记录 {record.record_id} 有 {remaining:g} {record.unit or ''} 未关联有效仓库或城市/口岸，未绘制该部分".strip()
                )
            flow = "exports" if is_export else "imports"
            for mapping_row, mapped_node, allocation_amount in mapping_rows:
                route_origin = mapped_node if is_export else origin
                route_destination = destination if is_export else mapped_node
                if country and not (
                    _country_matches(origin.get("code"), origin, country)
                    or _country_matches(destination.get("code"), destination, country)
                    or _country_matches(mapped_node.get("countryCode"), mapped_node, country)
                ):
                    continue
                if province and not (
                    _province_matches(record, province)
                    or _metadata_province_matches(metadata, province, "origin")
                    or _metadata_province_matches(metadata, province, "destination")
                    or self._warehouse_province_matches(mapped_node, province)
                ):
                    continue
                if not (
                    _bbox_contains(route_origin["lon"], route_origin["lat"], bbox)
                    or _bbox_contains(route_destination["lon"], route_destination["lat"], bbox)
                ):
                    continue
                mapped_id = mapped_node.get("warehouseId") or mapped_node.get("locationCode") or mapped_node.get("id")
                key = (flow, route_origin["code"], route_destination["code"], f"{mapped_id}|{_normalized_unit(record.unit)}|{mapping_kind}")
                bucket = grouped.setdefault(
                    key,
                    {
                        "origin": route_origin,
                        "destination": route_destination,
                        "amount": 0.0,
                        "records": [],
                        "flows": set(),
                        "unit": record.unit,
                        "measure": measure,
                         "basis": "warehouse master coordinates" if mapping_kind == "warehouse" else mapped_node.get("geoRef", {}).get("basis") or "UN/LOCODE coordinates",
                         "mappingStatus": "warehouse-mapped" if mapping_kind == "warehouse" else ("customs-port" if mapping_kind == "customs_port" else "city-provenance"),
                         "mappingLabel": "已映射仓储" if mapping_kind == "warehouse" else ("海关口岸明细" if mapping_kind == "customs_port" else "已映射城市/口岸"),
                         "routeSource": "customs_port" if mapping_kind == "customs_port" else ("warehouse" if mapping_kind == "warehouse" else "city-provenance"),
                         "source": _row_value(mapping_row, "source", default=None) if mapping_kind == "customs_port" else None,
                         "sourceUrl": _row_value(mapping_row, "source_url", "sourceUrl", default=None) if mapping_kind == "customs_port" else None,
                         "sourceTable": "trade_route_facts" if mapping_kind == "customs_port" else "material_records",
                        "mappingType": mapping_kind,
                        "warehouseId": mapped_node.get("warehouseId"),
                        "locationCode": mapped_node.get("locationCode"),
                        "updatedAt": None,
                        "matchMethods": set(),
                         "evidenceIds": set(),
                         "confidences": [],
                         "factIds": set(),
                         "batchIds": set(),
                    },
                )
                bucket["amount"] += allocation_amount
                bucket["records"].append(record)
                bucket["flows"].add(flow)
                if mapping_kind == "customs_port":
                    fact_id = _row_value(mapping_row, "route_fact_id", "routeFactId", "id")
                    batch_id = _row_value(mapping_row, "batch_id", "batchId")
                    if fact_id is not None:
                        bucket["factIds"].add(str(fact_id))
                    if batch_id is not None:
                        bucket["batchIds"].add(str(batch_id))
                match_method = _row_value(mapping_row, "match_method", "matchMethod")
                if not match_method and mapping_kind == "city":
                    match_method = "city-provenance"
                if not match_method and mapping_kind == "customs_port":
                    match_method = "customs-port-fact"
                if match_method:
                    bucket["matchMethods"].add(str(match_method))
                evidence_ids = _row_value(mapping_row, "evidence_ids", "evidenceIds")
                if isinstance(evidence_ids, str):
                    try:
                        evidence_ids = json.loads(evidence_ids)
                    except (TypeError, ValueError):
                        evidence_ids = [evidence_ids]
                if isinstance(evidence_ids, (list, tuple, set)):
                    bucket["evidenceIds"].update(str(value) for value in evidence_ids if str(value).strip())
                evidence_id = _row_value(mapping_row, "evidence_id", "evidenceId")
                if evidence_id:
                    bucket["evidenceIds"].add(str(evidence_id))
                confidence = _number(_row_value(mapping_row, "confidence"))
                if confidence is not None:
                    bucket["confidences"].append(confidence)
                update_candidates = [
                    bucket.get("updatedAt"),
                    _iso(record.period),
                    mapped_node.get("updatedAt"),
                    _iso(_row_value(mapping_row, "updated_at", "updatedAt")),
                ]
                bucket["updatedAt"] = max((value for value in update_candidates if value), default=None)

        stats["baselineAmount"] = baseline_amount
        stats["pendingReviewCount"] = pending_customs_count
        stats["routeSource"] = "none" if not route_sources else (next(iter(route_sources)) if len(route_sources) == 1 else "mixed")
        stats["sourceAmount"] = source_amount
        if province_route_items and (not records or not selected_record_count):
            stats["reasonCode"] = "available"
        elif not records or not valid_amount_by_id:
            stats["reasonCode"] = "no_trade_records"
        elif not selected_record_count:
            stats["reasonCode"] = "no_trade_records_for_measure"
        elif not candidate_records:
            stats["reasonCode"] = "no_valid_trade_endpoints"
        elif pending_customs_count and not customs_port_facts and not province_route_items and not allocation_rows and not location_rows:
            stats["reasonCode"] = "port_batch_pending_review"
        elif customs_port_facts and not route_sources and not allocation_rows and not location_rows:
            stats["reasonCode"] = "customs_port_unresolved"
        elif allocation_rows and not warehouses and not location_rows:
            stats["reasonCode"] = "warehouse_master_empty"
        elif location_rows and not locations and not warehouses:
            stats["reasonCode"] = "location_master_empty"
        elif not allocation_rows and not location_rows and not customs_port_facts and not province_route_items:
            stats["reasonCode"] = "no_customs_port_facts"
        elif not stats["mappedRecordCount"]:
            stats["reasonCode"] = "no_valid_allocations"
        elif stats["unmappedRecordCount"]:
            stats["reasonCode"] = "partial_mapping"
        else:
            stats["reasonCode"] = "available"

        # Keep one compact, visible warning ahead of per-record diagnostics.
        # The API limits warning payloads to 20 entries, so appending this
        # summary after hundreds of record-level messages would hide the
        # explanation that the UI needs to show an accurate empty state.
        if stats["unmappedRecordCount"]:
            unmapped_unit = stats.get("unit") or "数据库单位"
            measure_label = "贸易金额" if measure == "value" else "实物数量"
            if unmapped_unit == "mixed":
                warning_amount = "不同单位已分别统计"
            else:
                warning_amount = f"{stats['unmappedAmount']:g} {unmapped_unit}".strip()
            warnings.insert(
                0,
                f"{stats['unmappedRecordCount']} 条贸易记录有未关联有效仓库或城市/口岸的部分，{measure_label}口径未绘制（{warning_amount}）",
            )
        elif stats["reasonCode"] == "no_trade_records":
            measure_label = "贸易金额" if measure == "value" else "实物数量"
            warnings.insert(0, f"当前商品和年份没有可用的{measure_label}贸易记录")

        ranked = sorted(grouped.values(), key=lambda item: item["amount"], reverse=True)[:48]
        items: list[dict[str, Any]] = []
        for bucket in ranked:
            latest = max(bucket["records"], key=_record_sort_key)
            origin = bucket["origin"]
            destination = bucket["destination"]
            amount = round(bucket["amount"], 4)
            warehouse_id = bucket.get("warehouseId") or destination.get("warehouseId") or origin.get("warehouseId")
            location_code = bucket.get("locationCode") or destination.get("locationCode") or origin.get("locationCode")
            mapping_status = bucket.get("mappingStatus") or ("warehouse-mapped" if warehouse_id else "city-provenance")
            mapping_label = bucket.get("mappingLabel") or ("已映射仓储" if warehouse_id else "已映射城市/口岸")
            route_source = bucket.get("routeSource") or ("warehouse" if warehouse_id else "city-provenance")
            is_customs_route = route_source == "customs_port"
            snapshot_year = year
            unit_token = "".join(character if character.isalnum() else "-" for character in str(bucket["unit"] or "unit"))
            route_item = {
                "id": f"map-route-{origin['code']}-{destination['code']}-{warehouse_id or location_code or snapshot_year}-{measure}-{unit_token}-{mapping_status}",
                "recordId": latest.record_id,
                "entityType": "route",
                "name": f"{origin['name']} → {destination['name']}",
                "subtitle": f"{COMMODITY_LABELS.get(commodity, commodity)} · {snapshot_year} 年累计 · {'数量' if measure == 'quantity' else '金额'} · {mapping_label}",
                "origin": origin,
                "destination": destination,
                "from": origin,
                "to": destination,
                "lon": destination["lon"],
                "lat": destination["lat"],
                "commodity": commodity,
                "commodityLabel": COMMODITY_LABELS.get(commodity, commodity),
                "measureType": measure,
                "amount": amount,
                "value": amount,
                "unit": bucket["unit"],
                "metric": f"{bucket['amount']:,.1f} {bucket['unit'] or '数据库单位'}",
                "status": "年度累计",
                "transportMode": "海运" if abs(origin["lon"] - destination["lon"]) > 25 else "陆运/铁路",
                "period": str(snapshot_year),
                "warehouseId": warehouse_id,
                "warehouseCategory": destination.get("category") or origin.get("category"),
                "locationCode": location_code,
                "locationType": bucket.get("mappingType"),
                "mappingStatus": mapping_status,
                "mappingLabel": mapping_label,
                "updatedAt": bucket.get("updatedAt"),
                "source": bucket.get("source") or latest.source,
                "sourceUrl": bucket.get("sourceUrl") or latest.source_url,
                "sourceTable": "trade_route_facts" if is_customs_route else "material_records",
                "sourceRecordIds": sorted(bucket.get("factIds") or {record.record_id for record in bucket["records"]}),
                "baselineRecordIds": sorted({record.record_id for record in bucket["records"]}),
                "sourceBatchIds": sorted(bucket.get("batchIds") or set()),
                "routeSource": route_source,
                "geoRef": {
                    "originCode": origin.get("countryCode") or origin.get("code"),
                    "destinationCode": destination.get("countryCode") or destination.get("code"),
                    "warehouseId": warehouse_id,
                    "locationCode": location_code,
                    "basis": bucket.get("basis") or "warehouse master coordinates",
                },
                "flows": sorted(bucket["flows"]),
                "matchMethods": sorted(bucket["matchMethods"]),
                "mappingEvidenceIds": sorted(bucket["evidenceIds"]),
            }
            if bucket["confidences"]:
                route_item["mappingConfidence"] = round(min(bucket["confidences"]), 4)
            if measure == "quantity":
                route_item["quantity"] = amount
                route_item["volume"] = amount
            else:
                route_item["tradeValue"] = amount
            items.append(route_item)
        stats["mappedAmount"] = round(stats["mappedAmount"], 4)
        stats["unmappedAmount"] = round(stats["unmappedAmount"], 4)
        stats["unmappedQuantity"] = round(stats["unmappedQuantity"], 4)
        stats["unmappedValue"] = round(stats["unmappedValue"], 4)
        stats["mappedAmountByUnit"] = {
            units.get(unit_key, unit_key): round(amount, 4)
            for unit_key, amount in mapped_amount_by_unit.items()
        }
        stats["unmappedAmountByUnit"] = {
            units.get(unit_key, unit_key): round(amount, 4)
            for unit_key, amount in unmapped_amount_by_unit.items()
        }
        # A numeric total is meaningful only when all selected records use the
        # same unit. Keep the per-unit breakdown for mixed data and expose null
        # totals so clients cannot accidentally rank or label incompatible
        # quantities as one number.
        if len(units) > 1:
            stats["mappedAmount"] = None
            stats["unmappedAmount"] = None
            stats["unmappedQuantity"] = None
            stats["unmappedValue"] = None
            stats["baselineAmount"] = None
            stats["sourceAmount"] = None
            stats["coverageRatio"] = None
            stats["sourceDifferenceAmount"] = None
        elif stats.get("sourcePeriodScope") == "all":
            # Registered-province CSV routes aggregate their approved source
            # facts across all imported periods, so they cannot be compared
            # with the selected year's Comtrade baseline as a coverage ratio.
            stats["coverageRatio"] = None
            stats["sourceDifferenceAmount"] = None
        elif baseline_amount > 0:
            stats["coverageRatio"] = round(source_amount / baseline_amount, 6)
            stats["sourceDifferenceAmount"] = round(source_amount - baseline_amount, 4)
        else:
            stats["coverageRatio"] = 0.0
            stats["sourceDifferenceAmount"] = round(source_amount, 4)
        if (customs_port_facts or province_route_items) and source_amount > 0 and len(units) <= 1 and stats.get("sourcePeriodScope") != "all":
            difference = source_amount - baseline_amount
            if abs(difference) > max(1e-9, abs(baseline_amount) * 0.001):
                source_label = "海关注册省份汇总" if province_route_items and not customs_port_facts else "海关线路明细"
                warnings.insert(0, f"{source_label}与 Comtrade 基线存在差异：{difference:g} {stats.get('unit') or ''}".strip())
        items.extend(province_route_items)
        items = sorted(items, key=lambda item: _number(item.get("amount")) or 0.0, reverse=True)[:48]
        updated = max(
            [bucket.get("updatedAt") for bucket in ranked if bucket.get("updatedAt")] + ([province_updated] if province_updated else []),
            default=None,
        )
        return items, updated

    def _latest_metric(self, session: Session, metric: str, commodity: str, year: int, country: str | None, bbox: tuple[float, float, float, float] | None, warnings: list[str], *, province: str | None = None, allow_country_center: bool = True) -> tuple[list[dict[str, Any]], str | None]:
        records = self._material_records(session, commodity, metric, year)
        valid_records: list[MaterialRecord] = []
        for record in records:
            if _number(record.value) is None:
                warnings.append(f"记录 {record.record_id} 缺少有效 {metric} 数值，未绘制")
                continue
            valid_records.append(record)
        latest = _latest_by(valid_records, _record_region_key)
        previous_by_region: dict[str, MaterialRecord] = {}
        if metric == "price":
            _, end = _year_bounds(year)
            previous_records = list(session.exec(select(MaterialRecord).where(MaterialRecord.sub_category == commodity, MaterialRecord.metric_type == metric, MaterialRecord.period < end)).all())
            # "Previous" means the immediately preceding record with the
            # same region/commodity/unit, including an earlier observation in
            # the selected year—not merely the last record of the prior year.
            for current in latest:
                key = _record_region_key(current) or current.record_id
                candidates = [record for record in previous_records if _number(record.value) is not None and (_record_region_key(record) or record.record_id) == key and _record_sort_key(record) < _record_sort_key(current) and str(record.unit or "") == str(current.unit or "")]
                if candidates:
                    previous_by_region[key] = max(candidates, key=_record_sort_key)
        items: list[dict[str, Any]] = []
        for record in latest:
            location = self._location(record, warnings, allow_country_center=allow_country_center)
            if location is None or not _bbox_contains(location["lon"], location["lat"], bbox):
                continue
            if country and not _country_matches(record.region, location, country):
                continue
            if province and not _province_matches(record, province):
                continue
            color = {"price": "#ffab40", "inventory": "#69f0ae", "production": "#8ccfff"}.get(metric, "#c56cff")
            extra: dict[str, Any] = {"subtitle": f"{COMMODITY_LABELS.get(commodity, commodity)} · {record.region or location['code']}", "status": "最新有效记录"}
            if metric == "price":
                previous = previous_by_region.get(_record_region_key(record) or record.record_id)
                current_value, previous_value = _number(record.value), _number(previous.value if previous else None)
                # The map contract is explicitly based on the immediately
                # preceding same-region/unit record.  Prefer that calculation
                # over a provider-supplied mom_change field, which may use a
                # different frequency or denominator.  Keep mom_change only
                # as a traceable fallback when no comparable prior row exists.
                change = None
                if current_value is not None and previous_value not in (None, 0):
                    change = round((current_value - previous_value) / abs(previous_value) * 100, 2)
                if change is None:
                    change = _number(record.mom_change)
                if change is not None:
                    color = "#ff8a65" if change >= 0 else "#69f0ae"
                    extra.update({"change": change, "changePct": change, "status": f"较上一条记录 {'上涨' if change >= 0 else '下跌'} {abs(change):.2f}%"})
            extra["geoRef"] = {
                **_as_dict(record.geo_ref),
                "country_code": location.get("code"),
                "basis": location.get("basis"),
            }
            items.append(_base_item(record, entity_type=metric, name=location["name"], lon=location["lon"], lat=location["lat"], color=color, **extra))
        items.sort(key=lambda item: _number(item.get("value")) or 0, reverse=True)
        return items[:100], max((item.get("period") for item in items), default=None)

    def _supply_demand(self, session: Session, commodity: str, year: int, country: str | None, bbox: tuple[float, float, float, float] | None, warnings: list[str], *, province: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        supply = self._material_records(session, commodity, "supply", year)
        demand = self._material_records(session, commodity, "demand", year)
        valid_supply: list[MaterialRecord] = []
        for record in supply:
            if _number(record.value) is None:
                warnings.append(f"记录 {record.record_id} 缺少有效供给数值，已跳过")
            else:
                valid_supply.append(record)
        valid_demand: list[MaterialRecord] = []
        for record in demand:
            if _number(record.value) is None:
                warnings.append(f"记录 {record.record_id} 缺少有效需求数值，已跳过")
            else:
                valid_demand.append(record)
        supply, demand = valid_supply, valid_demand
        demand_by_key: dict[tuple[str, str | None, str], MaterialRecord] = {}
        demand_regions: set[str] = set()
        for record in demand:
            region_key = _record_region_key(record)
            demand_regions.add(region_key)
            region_period = (region_key, _iso(record.period))
            key = (*region_period, str(record.unit))
            current = demand_by_key.get(key)
            if current is None or _record_sort_key(record) > _record_sort_key(current):
                demand_by_key[key] = record
        supply = _latest_by(supply, lambda record: (_record_region_key(record), _iso(record.period), str(record.unit)))
        items: list[dict[str, Any]] = []
        for record in supply:
            key = (_record_region_key(record), _iso(record.period), str(record.unit))
            counterpart = demand_by_key.get(key)
            if counterpart is None:
                # A counterpart in the same country but a different period or
                # unit is evidence of a mismatched reporting basis.  Report it
                # explicitly instead of silently treating the gap as zero.
                if _record_region_key(record) in demand_regions:
                    warnings.append(f"供需记录 {record.record_id} 与需求记录期间/单位口径不一致，已跳过")
                continue
            if not record.unit or not counterpart.unit:
                warnings.append(f"供需记录 {record.record_id}/{counterpart.record_id} 缺少单位口径，已跳过")
                continue
            location = self._location(record, warnings)
            if location is None or not _bbox_contains(location["lon"], location["lat"], bbox):
                continue
            if country and not _country_matches(record.region, location, country):
                continue
            if province and not _province_matches(record, province):
                continue
            supply_value, demand_value = _number(record.value), _number(counterpart.value)
            if supply_value is None or demand_value is None:
                warnings.append(f"供需记录 {record.record_id}/{counterpart.record_id} 缺少有效数值，已跳过")
                continue
            gap = demand_value - supply_value
            item = _base_item(
                record,
                entity_type="supply-demand",
                name=location["name"],
                lon=location["lon"],
                lat=location["lat"],
                value=gap,
                metric=f"供需缺口 {gap:,.1f} {record.unit or ''}".strip(),
                color="#c56cff",
                status="需求高于供给" if gap > 0 else "供给高于需求",
                supplyValue=record.value,
                demandValue=counterpart.value,
                demandRecordId=counterpart.record_id,
                demandSource=counterpart.source,
                demandSourceUrl=counterpart.source_url,
                sourceRecordIds=[record.record_id, counterpart.record_id],
                geoRef={
                    **_as_dict(record.geo_ref),
                    "country_code": location.get("code"),
                    "basis": location.get("basis"),
                },
            )
            items.append(item)
        items.sort(key=lambda item: abs(_number(item.get("value")) or 0), reverse=True)
        return items[:100], max((item.get("period") for item in items), default=None)

    def _risk(self, session: Session, year: int, country: str | None, bbox: tuple[float, float, float, float] | None, risk_level: str | None, warnings: list[str], *, province: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        start, end = _year_bounds(year)
        level_aliases = {"high": "red", "critical": "red", "medium": "orange", "moderate": "orange", "low": "green"}
        requested_level = level_aliases.get(str(risk_level or "").strip().lower(), str(risk_level or "").strip().lower())
        if province:
            warnings.append("GDACS 真实表未提供省级字段，省级筛选不支持；请改用国家、风险等级或边界框")
            return [], None
        conditions = ["fromdate < :end", "(todate IS NULL OR todate >= :start)"]
        params: dict[str, Any] = {"start": start, "end": end}
        if risk_level:
            conditions.append("LOWER(alertlevel) = :risk_level")
            params["risk_level"] = requested_level
        if bbox is not None:
            conditions.extend([
                "longitude BETWEEN :min_lon AND :max_lon",
                "latitude BETWEEN :min_lat AND :max_lat",
            ])
            params.update({"min_lon": bbox[0], "max_lon": bbox[2], "min_lat": bbox[1], "max_lat": bbox[3]})
        # Country, risk, bounding-box and valid-coordinate predicates are all
        # part of the database query.  The Python pass below is retained only
        # as a defensive guard for legacy adapters/test doubles.
        if country:
            location = _country(country)
            requested_code = str(location.get("code") if location else country).strip().upper()
            requested_iso3 = next((iso3 for iso3, m49 in ISO3_TO_M49.items() if m49 == requested_code), requested_code if len(requested_code) == 3 else "")
            requested_name = str(location.get("name") if location else country).strip().casefold()
            conditions.append("(UPPER(COALESCE(iso3, '')) = :risk_iso3 OR UPPER(COALESCE(country, '')) = :risk_country_code OR LOWER(COALESCE(country, '')) = :risk_country_name)")
            params.update({"risk_iso3": requested_iso3, "risk_country_code": requested_code, "risk_country_name": requested_name})
        conditions.extend([
            "longitude IS NOT NULL",
            "latitude IS NOT NULL",
            "longitude BETWEEN -180 AND 180",
            "latitude BETWEEN -90 AND 90",
        ])
        query = text(f"""SELECT id, eventtype, eventid, eventname, name, description, alertlevel, alertscore, country, fromdate, todate, iso3, source, url_report, severity, severity_text, longitude, latitude, updated_at FROM fact_gdacs_disasters WHERE {' AND '.join(conditions)} ORDER BY CASE LOWER(COALESCE(alertlevel, '')) WHEN 'red' THEN 4 WHEN 'orange' THEN 3 WHEN 'yellow' THEN 2 WHEN 'green' THEN 1 ELSE 0 END DESC, COALESCE(severity, -1) DESC, COALESCE(alertscore, -1) DESC, fromdate DESC LIMIT 101""")
        with session.connection() as connection:
            rows = connection.execute(query, params).mappings().all()
        items: list[dict[str, Any]] = []
        for row in rows:
            row_start = _as_datetime(row.get("fromdate"))
            row_end = _as_datetime(row.get("todate"))
            # The SQL predicate performs this filter in production. Keep the
            # same guard here so adapters/test doubles that return a broader
            # window cannot leak events from another year.
            if row_start is None or row_start >= end or (row_end is not None and row_end < start):
                continue
            lon, lat = _number(row.get("longitude")), _number(row.get("latitude"))
            if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                warnings.append(f"GDACS 记录 {row.get('id')} 缺少有效经纬度，未绘制")
                continue
            if not _bbox_contains(lon, lat, bbox):
                continue
            level = str(row.get("alertlevel") or "").lower()
            requested_level = level_aliases.get(str(risk_level or "").strip().lower(), str(risk_level or "").strip().lower())
            if risk_level and level != requested_level:
                continue
            requested_country = str(country or "").strip().upper()
            risk_code = ISO3_TO_M49.get(str(row.get("iso3") or "").strip().upper())
            risk_location = _country(risk_code or row.get("country") or row.get("affected_country_name"), row.get("affected_country_name") or row.get("country"))
            if country and not (
                requested_country in {str(row.get("iso3") or "").strip().upper(), str(row.get("country") or "").strip().upper(), str(row.get("affected_country_name") or "").strip().upper()}
                or (risk_location is not None and _country_matches(risk_code, risk_location, country))
            ):
                continue
            # GDACS uses the table primary key as its stable database record
            # identity.  Keep that value intact for traceability instead of
            # manufacturing crawler/evidence identifiers.
            record_id = str(row.get("id"))
            event_name_value = _first_value(row.get("eventname"), row.get("name"))
            event_name = str(event_name_value).strip() if event_name_value is not None else ""
            items.append({
                "id": f"map-risk-{record_id}", "recordId": record_id, "entityType": "risk",
                "name": event_name or row.get("eventtype") or "GDACS 灾害事件",
                "eventName": event_name or None,
                "subtitle": f"GDACS · {row.get('country') or row.get('iso3') or '全球'}",
                "lon": lon, "lat": lat, "value": _number(row.get("alertscore")),
                "metric": row.get("severity_text") or row.get("alertlevel") or "风险事件",
                "status": row.get("alertlevel") or "持续监测", "riskLevel": level or "unknown",
                "unit": None,
                "color": {"red": "#ff5252", "orange": "#ffab40", "yellow": "#ffe066", "green": "#69f0ae"}.get(level, "#ff5252"),
                "period": _iso(row.get("fromdate")), "source": row.get("source") or "GDACS", "sourceUrl": row.get("url_report"),
                "sourceRecordIds": [record_id], "sourceTable": "fact_gdacs_disasters", "geoRef": {"iso3": row.get("iso3"), "country": row.get("country"), "basis": "GDACS coordinates"},
                "severity": _number(row.get("severity")), "description": row.get("description"),
            })
        items, deduplicated_count = _deduplicate_risk_items(items)
        items.sort(key=_risk_severity_key, reverse=True)
        if deduplicated_count:
            warnings.append(f"GDACS 同名灾害风险已去重，移除 {deduplicated_count} 条重复记录，保留严重程度最高记录")
        # The SQL query deliberately reads row 101.  Use that sentinel to
        # report truncation instead of the post-filter Python list: defensive
        # coordinate/date guards may remove rows after the database has
        # already established that more than 100 qualified rows exist.
        if len(rows) > 100:
            warnings.append("GDACS 查询结果超过 100 条，仅展示按风险排序前 100 条（第 101 条为截断哨兵）")
        return items[:100], max((item.get("period") for item in items), default=None)

    def _weather(self, session: Session, commodity: str, year: int, country: str | None, bbox: tuple[float, float, float, float] | None, warnings: list[str], *, province: str | None = None, weather_metric: str = "temperature") -> tuple[list[dict[str, Any]], str | None]:
        weather_metric = str(weather_metric or "temperature").strip().casefold()
        metric_type = "weather_precipitation" if weather_metric == "precipitation" else "weather_temperature"
        metric_unit = "mm" if weather_metric == "precipitation" else "°C"
        records = self._material_records(session, commodity, metric_type, year)
        if records:
            valid_records: list[MaterialRecord] = []
            for record in records:
                if _number(record.value) is None:
                    warnings.append(f"记录 {record.record_id} 缺少有效{'降水' if weather_metric == 'precipitation' else '气温'}数值，未绘制")
                else:
                    valid_records.append(record)
            by_position = _latest_by(valid_records, lambda record: (_as_dict(record.geo_ref).get("lat"), _as_dict(record.geo_ref).get("lon"), record.region))
            items: list[dict[str, Any]] = []
            if province:
                warnings.append("NASA POWER 气象记录未提供省级字段，省级筛选无可定位记录")
            for record in by_position:
                location = self._location(record, warnings)
                if location is None or not _bbox_contains(location["lon"], location["lat"], bbox):
                    continue
                if commodity in CROP_REGION_COUNTRY and (not _country(location.get("code")) or location.get("code") == record.region):
                    location = {**location, "code": CROP_REGION_COUNTRY[commodity]}
                if country and (not location.get("code") or not _country_matches(record.region, location, country)):
                    continue
                if province and not _province_matches(record, province):
                    continue
                value = _number(record.value)
                items.append(_base_item(record, entity_type="weather", name=record.region or "气象网格点", lon=location["lon"], lat=location["lat"], color="#72d8ff", subtitle=f"{COMMODITY_LABELS.get(commodity, commodity)} · NASA POWER 再分析", status="NASA POWER 气象再分析", unit=metric_unit, metric=f"{value:.2f} {metric_unit}" if value is not None else "暂无值", geoRef={**_as_dict(record.geo_ref), "country_code": location.get("code"), "basis": "NASA POWER crop region"}, weatherMetric=weather_metric))
            return items[:100], max((item.get("period") for item in items), default=None)

        start, end = _year_bounds(year)
        query = text("""SELECT location_code, location_name, latitude, longitude, period, timezone, t_mean, t_max, t_min, precip FROM openmeteo_land_obs WHERE period >= :start AND period < :end ORDER BY period DESC, location_code LIMIT 1000""")
        marine_query = text("""SELECT location_code, location_name, latitude, longitude, period, timezone, wave_height, wave_period, swell_wave_height, sst FROM openmeteo_marine_obs WHERE period >= :start AND period < :end ORDER BY period DESC, location_code LIMIT 1000""")
        with session.connection() as connection:
            rows = connection.execute(query, {"start": start.date(), "end": end.date()}).mappings().all()
            # Use the same session connection for both observation tables;
            # closing ``Session.connection()`` between the two statements can
            # invalidate the SQLModel session on some MySQL drivers.
            marine_rows = connection.execute(marine_query, {"start": start.date(), "end": end.date()}).mappings().all()
        latest: dict[str, Any] = {}
        for row in rows:
            selected_value = _number(row.get("precip")) if weather_metric == "precipitation" else _number(row.get("t_mean"))
            if selected_value is None:
                warnings.append(f"OpenMeteo 陆地记录 {row.get('location_code')} 缺少有效{'降水' if weather_metric == 'precipitation' else '气温'}数值，未绘制")
                continue
            location_key = str(row.get("location_code"))
            current = latest.get(location_key)
            if current is None or (_as_datetime(row.get("period")) or datetime.min) > (_as_datetime(current.get("period")) or datetime.min):
                latest[location_key] = row
        items = []
        if province:
            warnings.append("OpenMeteo 陆地再分析记录未提供省级字段，省级筛选无可定位记录")
        for row in latest.values():
            lon, lat = _number(row.get("longitude")), _number(row.get("latitude"))
            if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                warnings.append(f"OpenMeteo 陆地记录 {row.get('location_code')} 缺少有效经纬度，未绘制")
                continue
            if not _bbox_contains(lon, lat, bbox):
                continue
            if country:
                location = _country(row.get("location_code"), row.get("location_name"))
                if location is None or not _country_matches(row.get("location_code"), location, country):
                    continue
            if province:
                continue
            value = _number(row.get("precip")) if weather_metric == "precipitation" else _number(row.get("t_mean"))
            if value is None:
                continue
            record_id = f"{row.get('location_code')}|{row.get('period')}"
            items.append({
                "id": f"map-weather-{row.get('location_code')}-{row.get('period')}", "recordId": record_id, "entityType": "weather",
                "name": row.get("location_name") or row.get("location_code"), "subtitle": "Open-Meteo · ERA5/ERA5-Land 再分析", "lon": lon, "lat": lat,
                "value": value, "unit": "mm" if weather_metric == "precipitation" else "°C", "metric": f"{value:.1f} {'mm' if weather_metric == 'precipitation' else '°C'}", "status": "ERA5/ERA5-Land 再分析",
                "period": _iso(row.get("period")), "source": "open_meteo", "sourceRecordIds": [record_id], "sourceTable": "openmeteo_land_obs",
                "geoRef": {"locationCode": row.get("location_code"), "timezone": row.get("timezone"), "basis": "OpenMeteo location coordinates"}, "precip": _number(row.get("precip")), "weatherMetric": weather_metric,
                "temperatureMax": _number(row.get("t_max")), "temperatureMin": _number(row.get("t_min")), "color": "#72d8ff",
            })
        # Non-agricultural commodities also expose the latest marine model
        # records.  The composite primary key is the real row identity
        # (the table has no surrogate id), so it is retained for traceability.
        marine_latest: dict[str, Any] = {}
        for row in marine_rows:
            if _number(row.get("sst")) is None and _number(row.get("wave_height")) is None:
                warnings.append(f"OpenMeteo 海洋模式记录 {row.get('location_code')} 缺少有效模式值，未绘制")
                continue
            location_key = str(row.get("location_code"))
            current = marine_latest.get(location_key)
            if current is None or (_as_datetime(row.get("period")) or datetime.min) > (_as_datetime(current.get("period")) or datetime.min):
                marine_latest[location_key] = row
        for row in marine_latest.values():
            if weather_metric != "temperature":
                continue
            lon, lat = _number(row.get("longitude")), _number(row.get("latitude"))
            if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
                warnings.append(f"OpenMeteo 海洋记录 {row.get('location_code')} 缺少有效经纬度，未绘制")
                continue
            if not _bbox_contains(lon, lat, bbox) or country:
                # Marine locations do not carry a country code.  Do not claim
                # they match a country filter without a reliable mapping.
                continue
            sst = _number(row.get("sst"))
            if sst is None:
                warnings.append(f"OpenMeteo 海洋记录 {row.get('location_code')} 缺少海表温度，温度图层未绘制该记录")
                continue
            wave_height = _number(row.get("wave_height"))
            value, unit, metric = sst, "°C", "海表温度"
            key = f"{row.get('location_code')}|{row.get('period')}"
            items.append({
                "id": f"map-weather-{row.get('location_code')}-{row.get('period')}-marine", "recordId": key, "entityType": "weather",
                "name": row.get("location_name") or row.get("location_code"), "subtitle": "OpenMeteo · 海洋模式值", "lon": lon, "lat": lat,
                "value": value, "unit": unit, "metric": f"{metric} {value:.2f} {unit}", "status": "Open-Meteo 海洋模式值",
                "period": _iso(row.get("period")), "source": "open_meteo", "sourceRecordIds": [key], "sourceTable": "openmeteo_marine_obs",
                "geoRef": {"locationCode": row.get("location_code"), "timezone": row.get("timezone"), "basis": "OpenMeteo marine location coordinates"},
                "waveHeight": wave_height, "wavePeriod": _number(row.get("wave_period")), "swellWaveHeight": _number(row.get("swell_wave_height")), "color": "#72d8ff",
            })
        return items[:100], max((item.get("period") for item in items), default=None)

    def _labels(self, session: Session, commodity: str, year: int, country: str | None, bbox: tuple[float, float, float, float] | None, warnings: list[str], *, province: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
        routes, updated = self._trade(session, commodity, year, country, bbox, warnings, province=province)
        unique: dict[str, dict[str, Any]] = {}
        for route in routes:
            for endpoint in (route.get("origin"), route.get("destination")):
                if not endpoint or endpoint.get("code") in unique:
                    continue
                unique[str(endpoint["code"])] = {
                    "id": f"map-label-{endpoint['code']}", "recordId": route.get("recordId"), "entityType": "node", "name": endpoint.get("name"),
                    "subtitle": "贸易节点 · 数据库派生", "lon": endpoint.get("lon"), "lat": endpoint.get("lat"), "metric": "真实贸易记录派生标签",
                    "status": "真实数据库节点", "color": "#02fff6", "source": route.get("source"), "sourceTable": route.get("sourceTable") or "material_records", "period": route.get("period"), "unit": route.get("unit"), "sourceRecordIds": route.get("sourceRecordIds", []),
                    "geoRef": {"countryCode": endpoint.get("code")},
                }
        # A year without trade records can still have real inventory or
        # production nodes. Derive labels from those nodes rather than
        # maintaining a fixed city list.
        if not unique:
            nodes, node_updated = self._latest_metric(session, "inventory", commodity, year, country, bbox, warnings, province=province)
            updated = updated or node_updated
            for node in nodes:
                code = str(node.get("geoRef", {}).get("country_code") or node.get("geoRef", {}).get("countryCode") or node.get("name") or "")
                if not code or code in unique:
                    continue
                unique[code] = {
                    "id": f"map-label-{code}", "recordId": node.get("recordId"), "entityType": "node", "name": node.get("name"),
                    "subtitle": "库存节点 · 数据库派生", "lon": node.get("lon"), "lat": node.get("lat"), "metric": node.get("metric") or "真实库存记录派生标签",
                    "status": "真实数据库节点", "color": "#02fff6", "source": node.get("source"), "sourceTable": node.get("sourceTable") or "material_records", "period": node.get("period"), "unit": node.get("unit"), "sourceRecordIds": node.get("sourceRecordIds", []),
                    "geoRef": node.get("geoRef", {}),
                }
        return list(unique.values())[:8], updated


def ensure_map_indexes(engine: Any) -> None:
    """Create only the low-risk indexes needed by repeated map snapshots."""
    statements = (
        "CREATE INDEX idx_material_map_metric_period_region ON material_records (sub_category, metric_type, period, region)",
        "CREATE INDEX idx_gdacs_map_window ON fact_gdacs_disasters (fromdate, todate, alertlevel)",
    )
    with engine.begin() as connection:
        for statement in statements:
            try:
                connection.execute(text(statement))
            except Exception as exc:  # duplicate-index behavior varies by MySQL version
                if "duplicate" not in str(exc).lower() and "exists" not in str(exc).lower():
                    raise


def ensure_map_schema(engine: Any) -> None:
    """Create additive warehouse/evidence tables used by real route endpoints.

    The project intentionally has no migration framework for these small
    append-only tables.  ``create_all`` is idempotent, works for both MySQL
    and the SQLite test harness, and never alters the existing material data.
    A checked-in SQL dump is also provided for deployments that restrict
    application DDL permissions.
    """
    SQLModel.metadata.create_all(
        engine,
        tables=[
            WarehouseLocation.__table__,
            TradeWarehouseAllocation.__table__,
            WarehouseSourceRecord.__table__,
            TradeLogisticsEvent.__table__,
            TradeWarehouseMatchCandidate.__table__,
            UNLocodeLocation.__table__,
            TradeLocationProvenance.__table__,
            TradeRouteImportBatch.__table__,
            TradeLocationAlias.__table__,
            TradeRouteFact.__table__,
        ],
        checkfirst=True,
    )

    # ``create_all`` intentionally does not alter an existing table.  The
    # allocation provenance columns were added after the first release, so a
    # deployment that already has ``trade_warehouse_allocations`` needs this
    # small additive migration.  Identifiers and SQL types are constants in
    # this module; no user-provided SQL is interpolated here.
    allocation_columns = {
        "match_method": "VARCHAR(128)",
        "confidence": "DOUBLE",
        "evidence_ids": "JSON",
        "review_status": "VARCHAR(32)",
        "reviewed_by": "VARCHAR(128)",
        "reviewed_at": "DATETIME",
    }
    inspector = sqlalchemy_inspect(engine)
    try:
        existing = {str(column["name"]) for column in inspector.get_columns("trade_warehouse_allocations")}
    except Exception:
        existing = set()
    with engine.begin() as connection:
        for column_name, column_type in allocation_columns.items():
            if column_name in existing:
                continue
            try:
                connection.execute(text(f"ALTER TABLE trade_warehouse_allocations ADD COLUMN {column_name} {column_type}"))
            except Exception as exc:  # pragma: no cover - race/deployment-specific
                lowered = str(exc).lower()
                if "duplicate" not in lowered and "exists" not in lowered:
                    raise

    # The source staging table was introduced in two small revisions; keep
    # its review timestamp fields additive as well for installations that
    # created the first revision before the audit envelope was added.
    source_columns = {
        "updated_at": "DATETIME",
        "reviewed_by": "VARCHAR(128)",
        "reviewed_at": "DATETIME",
    }
    try:
        existing_source = {str(column["name"]) for column in inspector.get_columns("warehouse_source_records")}
    except Exception:
        existing_source = set()
    with engine.begin() as connection:
        for column_name, column_type in source_columns.items():
            if column_name in existing_source:
                continue
            try:
                connection.execute(text(f"ALTER TABLE warehouse_source_records ADD COLUMN {column_name} {column_type}"))
            except Exception as exc:  # pragma: no cover - race/deployment-specific
                lowered = str(exc).lower()
                if "duplicate" not in lowered and "exists" not in lowered:
                    raise

    # Source URLs from Customs query exports can include the complete filter
    # state and exceed the 255-character default SQLModel VARCHAR.  The
    # checked-in schema has always reserved 1024 characters; widen older
    # MySQL installations before staging a long referrer.  SQLite does not
    # enforce VARCHAR length and needs no equivalent ALTER statement.
    if str(getattr(engine.dialect, "name", "")).casefold() in {"mysql", "mariadb"}:
        for table_name in ("warehouse_source_records", "trade_logistics_events"):
            try:
                table_columns = {str(column["name"]): column for column in sqlalchemy_inspect(engine).get_columns(table_name)}
                source_url_type = table_columns.get("source_url", {}).get("type")
                current_length = getattr(source_url_type, "length", None)
                if current_length is None or int(current_length) >= 1024:
                    continue
            except (TypeError, ValueError, AttributeError):
                continue
            try:
                with engine.begin() as connection:
                    connection.execute(text(
                        f"ALTER TABLE {table_name} MODIFY COLUMN source_url VARCHAR(1024) "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci NULL"
                    ))
            except Exception as exc:  # pragma: no cover - deployment-specific
                lowered = str(exc).lower()
                if "duplicate" not in lowered and "exists" not in lowered:
                    raise

        # ``Float`` is not sufficient for Customs amounts: it can change a
        # whole-yuan value or a kilogram-to-tonne conversion by several units.
        # Keep the checked-in additive schema's DOUBLE definitions on older
        # installations as well.
        amount_columns = {
            "trade_warehouse_allocations": ("allocated_quantity", "DOUBLE NOT NULL"),
            "trade_warehouse_match_candidates": ("suggested_amount", "DOUBLE NOT NULL"),
            "trade_location_provenance": ("amount", "DOUBLE NOT NULL"),
            "trade_route_facts": ("amount", "DOUBLE NOT NULL"),
            "trade_logistics_events": ("amount", "DOUBLE NULL"),
        }
        for table_name, (column_name, target_type) in amount_columns.items():
            try:
                column_type = {
                    str(column["name"]): column
                    for column in sqlalchemy_inspect(engine).get_columns(table_name)
                }.get(column_name, {}).get("type")
                amount_precision = str(column_type or "").upper()
            except Exception:
                amount_precision = ""
            if "FLOAT" not in amount_precision or "DOUBLE" in amount_precision:
                continue
            with engine.begin() as connection:
                connection.execute(text(
                    f"ALTER TABLE {table_name} MODIFY COLUMN {column_name} {target_type}"
                ))

    # ``trade_route_facts`` gained short ``port_code``/``port_name`` aliases
    # after the first schema release.  Keep older installations writable while
    # preserving the richer external-code columns used by the importer.  The
    # province endpoint fields are additive too, and locode must be nullable
    # for aggregate registered-province rows.
    route_fact_columns = {
        "port_code": "VARCHAR(64)",
        "port_name": "VARCHAR(255)",
        "location_type": "VARCHAR(32) NOT NULL DEFAULT 'port'",
        "domestic_region_code": "VARCHAR(32)",
        "domestic_region_name": "VARCHAR(128)",
        "domestic_longitude": "DOUBLE",
        "domestic_latitude": "DOUBLE",
    }
    try:
        existing_route_fact = {str(column["name"]) for column in inspector.get_columns("trade_route_facts")}
    except Exception:
        existing_route_fact = set()
    with engine.begin() as connection:
        for column_name, column_type in route_fact_columns.items():
            if column_name in existing_route_fact:
                continue
            try:
                connection.execute(text(f"ALTER TABLE trade_route_facts ADD COLUMN {column_name} {column_type}"))
            except Exception as exc:  # pragma: no cover - race/deployment-specific
                lowered = str(exc).lower()
                if "duplicate" not in lowered and "exists" not in lowered:
                    raise
    if str(getattr(engine.dialect, "name", "")).casefold() in {"mysql", "mariadb"} and "locode" in existing_route_fact:
        try:
            locode_column = {
                str(column["name"]): column
                for column in sqlalchemy_inspect(engine).get_columns("trade_route_facts")
            }.get("locode")
            if locode_column and not bool(locode_column.get("nullable", False)):
                with engine.begin() as connection:
                    connection.execute(text(
                        "ALTER TABLE trade_route_facts MODIFY COLUMN locode VARCHAR(5) NULL"
                    ))
        except Exception as exc:  # pragma: no cover - deployment-specific
            lowered = str(exc).lower()
            if "duplicate" not in lowered and "exists" not in lowered:
                raise
