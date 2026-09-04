"""实时新闻检索、清洗、白名单校验和区域定位。"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

import certifi
import httpx

try:  # Optional at development time; the service degrades without them.
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover - exercised by minimal local installs
    BeautifulSoup = None

try:
    from ddgs import DDGS
except ImportError:  # pragma: no cover - exercised by minimal local installs
    DDGS = None

try:
    from tavily import TavilyClient
except ImportError:  # pragma: no cover - exercised by minimal local installs
    TavilyClient = None

try:
    from server.news_provider_store import (
        CredentialStoreUnavailable,
        NewsProviderStore,
        get_news_provider_store,
    )
except ImportError:  # pragma: no cover - supports direct script execution
    from news_provider_store import CredentialStoreUnavailable, NewsProviderStore, get_news_provider_store


logger = logging.getLogger(__name__)
_UNSET = object()

DEFAULT_NEWS_DAYS = 2
DEFAULT_NEWS_LIMIT = 120
MAX_NEWS_LIMIT = 200
DEFAULT_NEWS_TIMEOUT = 26
MAX_RSS_BYTES = 8_000_000
NEWS_ENRICH_LIMIT = 12
NEWS_MEDIA_ENRICH_LIMIT = 2
DEFAULT_RSS_FEED_TIMEOUT = 6
DEFAULT_PAID_TRIGGER = 15
DEFAULT_PAID_DAILY_LIMIT = 20
BING_NEWS_RSS_URL = "https://www.bing.com/news/search"
CURATED_RSS_AUDIT_DATE = "2026-09-02"
# These feeds are intentionally kept as a server-side curated set.  They are
# public RSS/Atom endpoints that were checked for direct access and recent
# publication timestamps, so they can still provide a useful news layer when
# the deployment has no usable proxy or third-party search API.
CHINA_DIRECT_RSS_FEEDS = (
    {
        "name": "国家统计局 · 最新发布",
        "source": "国家统计局",
        "url": "https://www.stats.gov.cn/sj/zxfb/rss.xml",
        "query": "国家统计局 · 最新发布",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "国家统计局官方发布，提供宏观经济与物资相关基础数据更新",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "国家统计局 · 数据解读",
        "source": "国家统计局",
        "url": "https://www.stats.gov.cn/sj/sjjd/rss.xml",
        "query": "国家统计局 · 数据解读",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "国家统计局官方数据解读，帮助识别宏观与价格变化的结构性信号",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "中新网 · 财经",
        "source": "中新网",
        "url": "https://www.chinanews.com.cn/rss/finance.xml",
        "query": "中新网 · 财经",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "主流中文财经栏目，补充中国市场、贸易与企业动态",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
)

# Public international feeds that were checked for direct access from the
# deployment network. They complement the domestic catalog without relying on
# a proxy, an API key, or a third-party feed mirror.
GLOBAL_DIRECT_RSS_FEEDS = (
    {
        "name": "半岛电视台 · 国际",
        "source": "半岛电视台",
        "url": "https://www.aljazeera.com/xml/rss/all.xml",
        "query": "Al Jazeera International",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "国际新闻 RSS，补充中东、非洲与全球南方视角下的地缘风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "BBC News · 世界",
        "source": "BBC News",
        "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
        "query": "BBC News World",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "编辑部世界新闻 RSS，用于战争、制裁、灾害等供应链外部风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "BBC News · 商业",
        "source": "BBC News",
        "url": "https://feeds.bbci.co.uk/news/business/rss.xml",
        "query": "BBC News Business",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "编辑部商业新闻 RSS，补充宏观经济、企业与市场动态",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "The Guardian · 世界",
        "source": "The Guardian",
        "url": "https://www.theguardian.com/world/rss",
        "query": "The Guardian World",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "世界新闻栏目 RSS，补充气候、灾害与国际政策风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "联合国新闻",
        "source": "联合国新闻",
        "url": "https://news.un.org/feed/subscribe/en/news/all/rss.xml",
        "query": "UN News",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "联合国官方新闻，覆盖人道、冲突、气候与全球治理风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "国际原子能机构",
        "source": "国际原子能机构",
        "url": "https://www.iaea.org/feeds/news",
        "query": "IAEA News",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "核能与核安全官方信息，覆盖能源安全和地缘风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "CISA · 安全公告",
        "source": "CISA",
        "url": "https://www.cisa.gov/cybersecurity-advisories/all.xml",
        "query": "CISA Cybersecurity Advisories",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "美国网络安全与基础设施安全官方公告，覆盖关键基础设施供应链风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "CNBC · 头条",
        "source": "CNBC",
        "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
        "query": "CNBC Top News",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "商业与市场头条，补充商品价格、企业和金融市场变化",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "欧洲央行 · 新闻稿",
        "source": "欧洲央行",
        "url": "https://www.ecb.europa.eu/rss/press.html",
        "query": "ECB Press Releases",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "欧元区央行官方新闻稿，提供货币政策与欧洲宏观环境信号",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "美国能源信息署 · 今日能源",
        "source": "美国能源信息署",
        "url": "https://www.eia.gov/rss/todayinenergy.xml",
        "query": "EIA Today in Energy",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "美国能源信息署官方能源分析，直接服务能源与商品供需判断",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "美国能源信息署 · 新闻稿",
        "source": "美国能源信息署",
        "url": "https://www.eia.gov/rss/press_rss.xml",
        "query": "EIA Press Releases",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "美国能源信息署官方发布，补充能源统计、政策与市场数据更新",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "美联储 · 货币政策",
        "source": "美联储",
        "url": "https://www.federalreserve.gov/feeds/press_monetary.xml",
        "query": "Federal Reserve Monetary Policy",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "美联储货币政策官方公告，提供美元流动性与融资环境信号",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "MarketWatch · 头条",
        "source": "MarketWatch",
        "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "query": "MarketWatch Top Stories",
        "_bypassProxy": True,
        "qualityTier": "editorial",
        "qualityBasis": "市场头条栏目，补充商品、企业与金融市场即时变化",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
    {
        "name": "世界卫生组织 · 新闻",
        "source": "世界卫生组织",
        "url": "https://www.who.int/rss-feeds/news-english.xml",
        "query": "WHO News",
        "_bypassProxy": True,
        "qualityTier": "official",
        "qualityBasis": "全球公共卫生官方新闻，覆盖疫情与跨境供应链中断风险",
        "verifiedAt": CURATED_RSS_AUDIT_DATE,
    },
)
NEWS_CLUSTER_SIMILARITY_THRESHOLD = 0.5
NEWS_CLUSTER_SAME_SOURCE_DAYS = 3
NEWS_QUERY_SET = (
    "world news today",
    "latest international headlines",
    "global news today",
    "business and economy news today",
    "politics and policy news today",
    "climate science technology news today",
    "energy commodities markets news today",
    "health security news today",
    "cybersecurity news today",
    "transport logistics shipping news today",
    "science research news today",
    "Asia Europe Americas Africa news today",
)

NEWS_PROVIDER_CATALOG = (
    {
        "id": "china_rss",
        "name": "中国境内直连 RSS",
        "label": "免代理中文资讯",
        "kind": "free",
        "capabilities": ["news", "rss", "direct"],
        "requiresApiKey": False,
        "defaultEnabled": True,
        "description": "直连国家统计局和中国新闻网公开 RSS，仅保留官方统计与主流综合资讯。",
    },
    {
        "id": "global_rss",
        "name": "国外直连 RSS",
        "label": "国际聚合资讯",
        "kind": "free",
        "capabilities": ["news", "rss", "direct", "international"],
        "requiresApiKey": False,
        "defaultEnabled": True,
        "description": "直连精选国际媒体、国际组织、央行、能源与公共安全机构 RSS，聚焦供应链外部风险与宏观环境。",
    },
    {
        "id": "bing_news",
        "name": "Bing News RSS",
        "label": "新闻聚合检索",
        "kind": "free",
        "capabilities": ["news", "rss"],
        "requiresApiKey": False,
        "defaultEnabled": False,
        "description": "可选的 Bing News RSS 聚合检索，获取带发布时间和原始来源链接的资讯，不需要密钥。",
    },
    {
        "id": "ddgs",
        "name": "DDGS",
        "label": "内部兼容检索",
        "kind": "free",
        "capabilities": ["web_search", "news"],
        "requiresApiKey": False,
        "defaultEnabled": False,
        "hidden": True,
        "description": "仅保留兼容能力，不进入默认资讯配置或后台采集。",
    },
    {
        "id": "gdelt",
        "name": "GDELT",
        "label": "内部兼容事件检索",
        "kind": "free",
        "capabilities": ["news", "events"],
        "requiresApiKey": False,
        "defaultEnabled": False,
        "hidden": True,
        "description": "仅保留兼容能力，不进入默认资讯配置或后台采集。",
    },
    {
        "id": "rss",
        "name": "RSS / Atom",
        "label": "网站订阅源",
        "kind": "free",
        "capabilities": ["rss", "atom"],
        "requiresApiKey": False,
        "defaultEnabled": False,
        "description": "读取用户添加的公开 RSS 或 Atom 订阅。",
    },
    {
        "id": "tavily",
        "name": "Tavily",
        "label": "智能资讯检索",
        "kind": "paid",
        "capabilities": ["news_search"],
        "requiresApiKey": True,
        "defaultEnabled": False,
        "description": "需要用户自行填写 Tavily API 密钥。",
    },
    {
        "id": "gnews",
        "name": "GNews",
        "label": "新闻 API",
        "kind": "paid",
        "capabilities": ["news_search"],
        "requiresApiKey": True,
        "defaultEnabled": False,
        "description": "需要用户自行填写 GNews API 密钥。",
    },
)
NEWS_PROVIDER_IDS = frozenset(item["id"] for item in NEWS_PROVIDER_CATALOG)
FREE_NEWS_PROVIDER_IDS = frozenset(item["id"] for item in NEWS_PROVIDER_CATALOG if item["kind"] == "free")
PAID_NEWS_PROVIDER_IDS = frozenset(item["id"] for item in NEWS_PROVIDER_CATALOG if item["kind"] == "paid")
DEFAULT_NEWS_PROVIDER_ORDER = tuple(item["id"] for item in NEWS_PROVIDER_CATALOG)

RETIRED_NEWS_DOMAINS = {
    "mohrss.gov.cn", "sastind.gov.cn",
    "ithome.com", "solidot.org", "oschina.net", "sspai.com",
    "expreview.com", "geekpark.net", "ifanr.com", "tmtpost.com",
    "arstechnica.com", "cointelegraph.com", "hackaday.com",
    "phys.org", "sciencedaily.com", "techcrunch.com",
    "mining.com", "oilprice.com",
}

DEFAULT_ALLOWLIST = {
    "apnews.com",
    "abcnews.go.com",
    "abcnews.com",
    "bbc.com",
    "bbc.co.uk",
    "cbsnews.com",
    "cnn.com",
    "cfr.org",
    "csis.org",
    "economist.com",
    "gov.cn",
    "chinanews.com.cn",
    "stats.gov.cn",
    "customs.gov.cn",
    "mofcom.gov.cn",
    "ndrc.gov.cn",
    "nea.gov.cn",
    "cma.gov.cn",
    "mnr.gov.cn",
    "chinadaily.com.cn",
    "xinhuanet.com",
    "people.com.cn",
    "reuters.com",
    "cnbc.com",
    "ft.com",
    "bloomberg.com",
    "caixin.com",
    "yicai.com",
    "cls.cn",
    "spglobal.com",
    "argusmedia.com",
    "opec.org",
    "fao.org",
    "iea.org",
    "worldbank.org",
    "imf.org",
    "aljazeera.com",
    "dw.com",
    "france24.com",
    "euronews.com",
    "foreignpolicy.com",
    "marketwatch.com",
    "dowjones.io",
    "nbcnews.com",
    "nytimes.com",
    "politico.com",
    "rfi.fr",
    "sky.com",
    "skynews.com",
    "theguardian.com",
    "pewresearch.org",
    "pbs.org",
    "insideclimatenews.org",
    "washingtonpost.com",
    "npr.org",
    "scmp.com",
    "voanews.com",
    "un.org",
    "aa.com.tr",
    "iaea.org",
    "nasa.gov",
    "tass.com",
    "cisa.gov",
    "ecb.europa.eu",
    "eia.gov",
    "federalreserve.gov",
    "sec.gov",
    "who.int",
}

# The catalog is deliberately metadata-only.  Provider credentials and
# request policy stay on the server; the browser only receives the sources a
# user may enable for their own news view.
NEWS_SOURCE_CATALOG = (
    {"id": "gov-cn", "name": "中国政府网", "domain": "gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "chinanews", "name": "中国新闻网", "domain": "chinanews.com.cn", "category": "media", "defaultEnabled": True},
    {"id": "customs-gov-cn", "name": "海关总署", "domain": "customs.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "mofcom-gov-cn", "name": "商务部", "domain": "mofcom.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "stats-gov-cn", "name": "国家统计局", "domain": "stats.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "ndrc-gov-cn", "name": "国家发展改革委", "domain": "ndrc.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "nea-gov-cn", "name": "国家能源局", "domain": "nea.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "cma-gov-cn", "name": "中国气象局", "domain": "cma.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "mnr-gov-cn", "name": "自然资源部", "domain": "mnr.gov.cn", "category": "official", "defaultEnabled": True},
    {"id": "china-daily", "name": "China Daily", "domain": "chinadaily.com.cn", "category": "media", "defaultEnabled": True},
    {"id": "france24", "name": "法国24", "domain": "france24.com", "category": "media", "defaultEnabled": True},
    {"id": "aljazeera", "name": "半岛电视台", "domain": "aljazeera.com", "category": "media", "defaultEnabled": True},
    {"id": "npr", "name": "NPR", "domain": "npr.org", "category": "media", "defaultEnabled": True},
    {"id": "bbc", "name": "BBC News", "domain": "bbc.com", "category": "media", "defaultEnabled": True},
    {"id": "bbc-uk", "name": "BBC News UK", "domain": "bbc.co.uk", "category": "media", "defaultEnabled": True},
    {"id": "guardian", "name": "The Guardian", "domain": "theguardian.com", "category": "media", "defaultEnabled": True},
    {"id": "dw", "name": "Deutsche Welle", "domain": "dw.com", "category": "media", "defaultEnabled": True},
    {"id": "skynews", "name": "Sky News", "domain": "sky.com", "category": "media", "defaultEnabled": True},
    {"id": "un-news", "name": "联合国新闻", "domain": "un.org", "category": "official", "defaultEnabled": True},
    {"id": "anadolu", "name": "安纳多卢通讯社", "domain": "aa.com.tr", "category": "media", "defaultEnabled": True},
    {"id": "iaea", "name": "国际原子能机构", "domain": "iaea.org", "category": "official", "defaultEnabled": True},
    {"id": "nasa", "name": "NASA", "domain": "nasa.gov", "category": "official", "defaultEnabled": True},
    {"id": "tass", "name": "塔斯社", "domain": "tass.com", "category": "media", "defaultEnabled": True},
    {"id": "abc-news", "name": "ABC News", "domain": "abcnews.go.com", "category": "media", "defaultEnabled": True},
    {"id": "cisa", "name": "CISA", "domain": "cisa.gov", "category": "official", "defaultEnabled": True},
    {"id": "ecb", "name": "欧洲央行", "domain": "ecb.europa.eu", "category": "official", "defaultEnabled": True},
    {"id": "eia", "name": "美国能源信息署", "domain": "eia.gov", "category": "official", "defaultEnabled": True},
    {"id": "federal-reserve", "name": "美联储", "domain": "federalreserve.gov", "category": "official", "defaultEnabled": True},
    {"id": "marketwatch", "name": "MarketWatch", "domain": "marketwatch.com", "category": "media", "defaultEnabled": True},
    {"id": "sec", "name": "美国证监会", "domain": "sec.gov", "category": "official", "defaultEnabled": True},
    {"id": "who", "name": "世界卫生组织", "domain": "who.int", "category": "official", "defaultEnabled": True},
    {"id": "xinhuanet", "name": "新华网", "domain": "xinhuanet.com", "category": "media", "defaultEnabled": True},
    {"id": "people", "name": "人民网", "domain": "people.com.cn", "category": "media", "defaultEnabled": True},
    {"id": "reuters", "name": "Reuters", "domain": "reuters.com", "category": "media", "defaultEnabled": True},
    {"id": "cnbc", "name": "CNBC", "domain": "cnbc.com", "category": "media", "defaultEnabled": True},
    {"id": "ft", "name": "Financial Times", "domain": "ft.com", "category": "media", "defaultEnabled": True},
    {"id": "bloomberg", "name": "Bloomberg", "domain": "bloomberg.com", "category": "media", "defaultEnabled": True},
    {"id": "caixin", "name": "财新", "domain": "caixin.com", "category": "media", "defaultEnabled": True},
    {"id": "yicai", "name": "第一财经", "domain": "yicai.com", "category": "media", "defaultEnabled": True},
    {"id": "cls", "name": "财联社", "domain": "cls.cn", "category": "media", "defaultEnabled": True},
    {"id": "spglobal", "name": "S&P Global", "domain": "spglobal.com", "category": "industry", "defaultEnabled": True},
    {"id": "argusmedia", "name": "Argus Media", "domain": "argusmedia.com", "category": "industry", "defaultEnabled": True},
    {"id": "opec", "name": "OPEC", "domain": "opec.org", "category": "industry", "defaultEnabled": True},
    {"id": "fao", "name": "FAO", "domain": "fao.org", "category": "industry", "defaultEnabled": True},
    {"id": "iea", "name": "IEA", "domain": "iea.org", "category": "industry", "defaultEnabled": True},
    {"id": "worldbank", "name": "世界银行", "domain": "worldbank.org", "category": "industry", "defaultEnabled": True},
    {"id": "imf", "name": "IMF", "domain": "imf.org", "category": "industry", "defaultEnabled": True},
)

NEWS_SOURCE_CATEGORY_LABELS = {
    "official": "官方机构",
    "media": "财经媒体",
    "industry": "行业机构",
}

_DOMAIN_RE = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")

COMMODITY_META = {
    "all": ("综合物资", "commodity market"),
    "crude_oil": ("原油", "crude oil"),
    "soybean": ("大豆", "soybean"),
    "corn": ("玉米", "corn"),
    "iron_ore": ("铁矿石", "iron ore"),
    "natural_gas": ("天然气", "natural gas"),
}

# Ordered from specific facilities to broad regions so a title such as
# “宁波舟山港” is not prematurely matched as “中国”.
NEWS_GEO_ALIASES = (
    ("宁波舟山港", "宁波舟山港", 121.90, 29.90),
    ("杰贝阿里港", "杰贝阿里港", 55.10, 25.00),
    ("Jebel Ali", "杰贝阿里港", 55.10, 25.00),
    ("鹿特丹港", "鹿特丹", 4.50, 51.90),
    ("Rotterdam", "鹿特丹", 4.50, 51.90),
    ("上海港", "上海", 121.50, 31.20),
    ("Shanghai", "上海", 121.50, 31.20),
    ("上海", "上海", 121.50, 31.20),
    ("北京", "北京", 116.40, 39.90),
    ("Beijing", "北京", 116.40, 39.90),
    ("广州", "广州", 113.30, 23.10),
    ("Guangzhou", "广州", 113.30, 23.10),
    ("深圳", "深圳", 114.10, 22.60),
    ("Shenzhen", "深圳", 114.10, 22.60),
    ("天津", "天津", 117.20, 39.10),
    ("Tianjin", "天津", 117.20, 39.10),
    ("成都", "成都", 104.10, 30.60),
    ("Chengdu", "成都", 104.10, 30.60),
    ("乌鲁木齐", "乌鲁木齐", 87.60, 43.80),
    ("Urumqi", "乌鲁木齐", 87.60, 43.80),
    ("新加坡", "新加坡", 103.80, 1.40),
    ("Singapore", "新加坡", 103.80, 1.40),
    ("休斯敦", "休斯敦", -95.30, 29.70),
    ("Houston", "休斯敦", -95.30, 29.70),
    ("迪拜", "迪拜", 55.30, 25.30),
    ("Dubai", "迪拜", 55.30, 25.30),
    ("洛杉矶", "洛杉矶", -118.24, 34.05),
    ("Los Angeles", "洛杉矶", -118.24, 34.05),
    ("L.A.", "洛杉矶", -118.24, 34.05),
    ("纽约", "纽约", -74.00, 40.71),
    ("New York", "纽约", -74.00, 40.71),
    ("华盛顿", "华盛顿", -77.04, 38.91),
    ("Washington", "华盛顿", -77.04, 38.91),
    ("伦敦", "伦敦", -0.13, 51.51),
    ("London", "伦敦", -0.13, 51.51),
    ("巴黎", "巴黎", 2.35, 48.86),
    ("Paris", "巴黎", 2.35, 48.86),
    ("法兰西", "法国", 2.21, 46.23),
    ("France", "法国", 2.21, 46.23),
    ("加拿大", "加拿大", -106.35, 56.13),
    ("Canadian", "加拿大", -106.35, 56.13),
    ("Canada", "加拿大", -106.35, 56.13),
    ("尼泊尔", "尼泊尔", 84.12, 28.39),
    ("Nepal", "尼泊尔", 84.12, 28.39),
    ("委内瑞拉", "委内瑞拉", -66.59, 7.12),
    ("Venezuela", "委内瑞拉", -66.59, 7.12),
    ("印度", "印度", 78.96, 20.59),
    ("India", "印度", 78.96, 20.59),
    ("日本", "日本", 138.25, 36.20),
    ("Japan", "日本", 138.25, 36.20),
    ("韩国", "韩国", 127.77, 36.50),
    ("South Korea", "韩国", 127.77, 36.50),
    ("俄罗斯", "俄罗斯", 105.32, 61.52),
    ("Russia", "俄罗斯", 105.32, 61.52),
    ("乌克兰", "乌克兰", 31.17, 48.38),
    ("Ukraine", "乌克兰", 31.17, 48.38),
    ("伊朗", "伊朗", 53.69, 32.43),
    ("Iran", "伊朗", 53.69, 32.43),
    ("以色列", "以色列", 34.85, 31.05),
    ("Israel", "以色列", 34.85, 31.05),
    ("南非", "南非", 24.68, -28.48),
    ("South Africa", "南非", 24.68, -28.48),
    ("尼日利亚", "尼日利亚", 8.68, 9.08),
    ("Nigeria", "尼日利亚", 8.68, 9.08),
    ("印度尼西亚", "印度尼西亚", 117.00, -2.50),
    ("Indonesia", "印度尼西亚", 117.00, -2.50),
    ("巴西", "巴西", -51.90, -12.40),
    ("Brazil", "巴西", -51.90, -12.40),
    ("澳大利亚", "澳大利亚", 134.00, -25.00),
    ("Australia", "澳大利亚", 134.00, -25.00),
    ("美国", "美国", -101.00, 38.40),
    ("United States", "美国", -101.00, 38.40),
    ("欧洲", "欧洲", 12.20, 50.80),
    ("Europe", "欧洲", 12.20, 50.80),
    ("中东", "中东", 48.00, 29.00),
    ("Middle East", "中东", 48.00, 29.00),
    ("亚洲", "亚洲", 111.00, 30.80),
    ("Asia", "亚洲", 111.00, 30.80),
    ("中国", "中国", 104.20, 35.80),
    ("China", "中国", 104.20, 35.80),
)

# ``regionName`` is intentionally kept for the map label, while this additive
# lookup gives country-overview consumers a stable M49 identity. Broad areas
# such as Europe, the Middle East, and Asia stay unresolved because they do
# not identify one country.
NEWS_REGION_COUNTRY_CODES = {
    "宁波舟山港": "156", "鹿特丹": "528", "上海": "156", "北京": "156", "广州": "156",
    "深圳": "156", "天津": "156", "成都": "156", "乌鲁木齐": "156", "新加坡": "702",
    "休斯敦": "840", "迪拜": "784", "洛杉矶": "840", "纽约": "840", "华盛顿": "840",
    "伦敦": "826", "巴黎": "250", "法国": "250", "加拿大": "124", "尼泊尔": "524",
    "委内瑞拉": "862", "印度": "356", "日本": "392", "韩国": "410", "俄罗斯": "643",
    "乌克兰": "804", "伊朗": "364", "以色列": "376", "南非": "710", "尼日利亚": "566",
    "印度尼西亚": "360", "巴西": "076", "澳大利亚": "036", "美国": "840", "中国": "156",
}

EVENT_GROUPS = (
    ("政策", ("政策", "关税", "制裁", "法规", "tariff", "sanction", "regulation")),
    ("价格", ("价格", "涨价", "降价", "price", "pricing", "market")),
    ("供应", ("供应", "产量", "库存", "短缺", "supply", "production", "inventory", "shortage")),
    ("物流", ("港口", "航运", "铁路", "运力", "拥堵", "延迟", "port", "shipping", "rail", "congestion", "delay")),
    ("天气", ("天气", "暴雨", "干旱", "台风", "洪水", "weather", "drought", "storm", "flood")),
)

HIGH_RISK_WORDS = (
    "战争", "冲突", "制裁", "禁运", "断供", "短缺", "罢工", "封锁", "暴雨", "干旱", "洪水",
    "延迟", "拥堵", "war", "conflict", "sanction", "embargo", "shortage", "strike", "blockade",
    "drought", "flood", "delay", "congestion",
)
MEDIUM_RISK_WORDS = (
    "关注", "调整", "检修", "预警", "波动", "政策", "变化", "watch", "maintenance", "warning",
    "volatility", "policy", "change",
)


@dataclass(slots=True)
class RawNewsResult:
    title: str
    url: str
    snippet: str
    source: str
    published_at: datetime | None
    score: float | None
    provider: str
    query: str
    media: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class PageMeta:
    title: str = ""
    summary: str = ""
    published_at: datetime | None = None
    media: list[dict[str, Any]] = field(default_factory=list)


class RssFeedBatchError(RuntimeError):
    """Raised when no RSS endpoint completed successfully."""


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


def _news_proxy_url() -> str | None:
    """Return the explicit proxy used by every external news transport."""
    value = (
        os.getenv("NEWS_PROXY")
        or os.getenv("DDGS_PROXY")
        or os.getenv("HTTPS_PROXY")
        or os.getenv("HTTP_PROXY")
        or ""
    ).strip()
    return value or None


def _news_ca_bundle() -> str:
    """Avoid relying on the Windows user certificate store in local runs."""
    return os.getenv("NEWS_CA_BUNDLE", "").strip() or certifi.where()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError, OverflowError):
                parsed = None
                for pattern in (
                    "%Y-%m-%d %H:%M:%S",
                    "%Y-%m-%d %H:%M",
                    "%Y%m%dT%H%M%SZ",
                    "%Y%m%d%H%M%S",
                    "%Y-%m-%d",
                ):
                    try:
                        parsed = datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
                        break
                    except ValueError:
                        continue
                if parsed is None:
                    return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def canonicalize_url(url: str) -> str:
    """Remove fragments and common tracking parameters before deduplication."""
    try:
        parsed = urlsplit(str(url).strip())
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.lower().removeprefix("www.")
    try:
        parsed_port = parsed.port
    except ValueError:
        return ""
    netloc = host
    if parsed_port and parsed_port not in {80, 443}:
        netloc = f"{host}:{parsed_port}"
    ignored = {"fbclid", "gclid", "ref", "ref_src"}
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in ignored
    ]
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit((parsed.scheme.lower(), netloc, path, urlencode(sorted(query)), ""))


def normalize_source_domain(value: str) -> str:
    """Return a safe hostname suitable for provider domain filtering.

    The UI accepts a hostname or a plain https/http URL, but the service only
    stores the hostname.  This keeps query construction and source matching
    deterministic and prevents a user-supplied URL from becoming a server
    side fetch target with credentials, ports, or a path.
    """
    text = str(value or "").strip().lower()
    if not text:
        raise ValueError("资讯源域名不能为空")
    candidate = text if "://" in text else f"//{text}"
    try:
        parsed = urlsplit(candidate)
    except ValueError as exc:
        raise ValueError("资讯源域名格式无效") from exc
    if "://" in text and parsed.scheme not in {"http", "https"}:
        raise ValueError("资讯源只支持 HTTP 或 HTTPS")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("资讯源域名不得包含无效端口") from exc
    if parsed.username or parsed.password or port:
        raise ValueError("资讯源域名不得包含账号、密码或端口")
    host = (parsed.hostname or "").rstrip(".").removeprefix("www.")
    if not host or host in {"localhost", "testserver", "testclient"}:
        raise ValueError("资讯源域名不得使用本机地址")
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None
    if parsed_ip is not None:
        raise ValueError("资讯源域名不得使用 IP 地址")
    if not _DOMAIN_RE.fullmatch(host) or ".." in host:
        raise ValueError("资讯源域名格式无效")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("资讯源只接受域名，不接受路径或查询参数")
    return host


def normalize_source_domains(values: list[str] | tuple[str, ...] | set[str] | None) -> set[str] | None:
    if values is None:
        return None
    normalized: set[str] = set()
    for value in values:
        normalized.add(normalize_source_domain(value))
    return normalized


def normalize_provider_ids(values: list[str] | tuple[str, ...] | set[str] | None) -> list[str] | None:
    if values is None:
        return None
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        provider_id = str(value or "").strip().lower()
        if provider_id not in NEWS_PROVIDER_IDS or provider_id in seen:
            continue
        seen.add(provider_id)
        normalized.append(provider_id)
    return normalized


def normalize_feed_url(value: Any) -> str:
    """Normalize an RSS/Atom URL while preserving its feed path and query."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if parsed.username or parsed.password or port:
        return ""
    host = parsed.hostname.rstrip(".").lower()
    try:
        parsed_ip = ipaddress.ip_address(host)
    except ValueError:
        parsed_ip = None
    if parsed_ip is not None or host in {"localhost", "testserver", "testclient"}:
        return ""
    if not _DOMAIN_RE.fullmatch(host) or ".." in host:
        return ""
    return urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", parsed.query, ""))


def normalize_rss_feeds(values: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None) -> list[dict[str, Any]]:
    if not values:
        return []
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, dict):
            continue
        source_type = "video-feed" if value.get("sourceType") == "video-feed" else "rss"
        platform = "youtube" if source_type == "video-feed" and value.get("platform") == "youtube" else "rss"
        raw_url = str(value.get("url") or "")
        if platform == "youtube":
            try:
                parsed = urlsplit(raw_url)
                match = re.fullmatch(r"/channel/(UC[A-Za-z0-9_-]{20,30})/?", parsed.path)
                channel_id = match.group(1) if match else dict(parse_qsl(parsed.query)).get("channel_id", "")
                raw_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}" if re.fullmatch(r"UC[A-Za-z0-9_-]{20,30}", channel_id) else ""
            except ValueError:
                raw_url = ""
        url = normalize_feed_url(raw_url)
        if not url or url in seen:
            continue
        seen.add(url)
        normalized.append({
            "url": url,
            "name": str(value.get("name") or _source_from_url(url)).strip()[:80],
            "keywords": normalize_news_keywords(value.get("keywords")),
            "commodities": normalize_news_keywords(value.get("commodities"))[:8],
            "sourceType": source_type,
            "platform": platform,
            "mediaCapabilities": [
                capability for capability in value.get("mediaCapabilities", [])
                if capability in {"text", "image", "video"}
            ] or (["text", "image", "video"] if source_type == "video-feed" else ["text", "image"]),
        })
        if len(normalized) >= 20:
            break
    return normalized


def news_source_catalog() -> list[dict[str, Any]]:
    return [
        {
            **source,
            "categoryLabel": NEWS_SOURCE_CATEGORY_LABELS.get(source["category"], source["category"]),
        }
        for source in NEWS_SOURCE_CATALOG
    ]


def news_provider_catalog(store: NewsProviderStore | None = None) -> list[dict[str, Any]]:
    """Return provider metadata and safe-to-display runtime status."""
    provider_store = store or get_news_provider_store()
    service = get_news_service()
    catalog: list[dict[str, Any]] = []
    for definition in NEWS_PROVIDER_CATALOG:
        if definition.get("hidden"):
            continue
        provider_id = definition["id"]
        status = service.provider_status(provider_id)
        usage = provider_store.usage(provider_id) if provider_id in PAID_NEWS_PROVIDER_IDS else None
        entry = {
            **definition,
            **status,
            "dailyUsage": usage.used if usage else 0,
            "dailyLimit": usage.limit if usage else None,
            "remainingToday": usage.remaining if usage else None,
        }
        if provider_id in PAID_NEWS_PROVIDER_IDS:
            credential = provider_store.credential_status(provider_id)
            # Keep service availability (including injected test clients) and
            # credential configuration as separate safe status fields.
            entry.update({
                "credentialConfigured": credential["configured"],
                "envName": credential["envName"],
                "secureStorageAvailable": credential["secureStorageAvailable"],
            })
        catalog.append(entry)
    return catalog


def _public_url_allowed(url: str) -> bool:
    """Reject private/reserved destinations before server-side enrichment."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username or parsed.password or (parsed.port and parsed.port not in {80, 443}):
            return False
        host = parsed.hostname.rstrip(".").lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            return address.is_global
        if host in {"localhost", "testserver", "testclient"}:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses:
            return False
        return all(ipaddress.ip_address(item[4][0]).is_global for item in addresses)
    except (OSError, ValueError, UnicodeError):
        return False


_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_BILIBILI_ID_RE = re.compile(r"^(?:BV[A-Za-z0-9]{10}|av\d+)$", re.IGNORECASE)


def _media_url_allowed(url: str) -> bool:
    """Validate browser-facing media URLs without fetching or following them."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username or parsed.password or (parsed.port and parsed.port not in {80, 443}):
            return False
        host = parsed.hostname.rstrip(".").lower()
        if host in {"localhost", "testserver", "testclient"}:
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            return address.is_global
        return bool(_DOMAIN_RE.fullmatch(host)) and ".." not in host
    except (ValueError, UnicodeError):
        return False


def _video_reference(url: str) -> tuple[str, str] | None:
    """Return a trusted provider and video id for known public video URLs."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path_parts = [part for part in parsed.path.split("/") if part]
    video_id = ""
    if host in {"youtu.be"} and path_parts:
        video_id = path_parts[0]
    elif host.endswith("youtube.com"):
        if parsed.path == "/watch":
            video_id = dict(parse_qsl(parsed.query)).get("v", "")
        elif len(path_parts) >= 2 and path_parts[0] in {"shorts", "embed", "live"}:
            video_id = path_parts[1]
    if video_id and _YOUTUBE_ID_RE.fullmatch(video_id):
        return "youtube", video_id
    if host in {"bilibili.com", "m.bilibili.com", "player.bilibili.com", "b23.tv"}:
        match = re.search(r"/(BV[A-Za-z0-9]{10}|av\d+)(?:/|$)", parsed.path, re.IGNORECASE)
        query_values = dict(parse_qsl(parsed.query))
        query_id = query_values.get("bvid") or (f"av{query_values['aid']}" if str(query_values.get("aid") or "").isdigit() else "")
        bilibili_id = match.group(1) if match else query_id
        if bilibili_id and _BILIBILI_ID_RE.fullmatch(bilibili_id):
            return "bilibili", bilibili_id
    return None


def normalize_news_media(candidates: list[dict[str, Any]] | None, base_url: str = "") -> list[dict[str, Any]]:
    """Normalize, validate and deduplicate image/video metadata."""
    normalized: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        kind = str(candidate.get("kind") or "").lower()
        if kind not in {"image", "video"}:
            continue
        raw_url = str(candidate.get("url") or "").strip()
        url = urljoin(base_url, raw_url) if raw_url else ""
        provider = str(candidate.get("provider") or "").lower()
        video_id = str(candidate.get("videoId") or "").strip()
        reference = _video_reference(url) if kind == "video" and url else None
        if reference:
            provider, video_id = reference
        if kind == "video" and provider in {"youtube", "bilibili"}:
            valid_id = _YOUTUBE_ID_RE.fullmatch(video_id) if provider == "youtube" else _BILIBILI_ID_RE.fullmatch(video_id)
            if not valid_id:
                continue
            url = (
                f"https://www.youtube.com/watch?v={video_id}"
                if provider == "youtube"
                else f"https://www.bilibili.com/video/{video_id}"
            )
        elif not url or not _media_url_allowed(url):
            continue
        mime_type = str(candidate.get("mimeType") or "").split(";", 1)[0].strip().lower()
        if kind == "image" and mime_type and not mime_type.startswith("image/"):
            continue
        if kind == "video" and provider not in {"youtube", "bilibili"}:
            if mime_type and not mime_type.startswith("video/"):
                continue
            provider = "html5"
            # Active media is never embedded over insecure HTTP.
            if urlsplit(url).scheme.lower() != "https":
                continue
        thumbnail = str(candidate.get("thumbnailUrl") or "").strip()
        thumbnail_url = urljoin(base_url, thumbnail) if thumbnail else ""
        if thumbnail_url and not _media_url_allowed(thumbnail_url):
            thumbnail_url = ""
        key = (kind, provider, video_id or canonicalize_url(url))
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, Any] = {"kind": kind, "url": url}
        if thumbnail_url:
            item["thumbnailUrl"] = thumbnail_url
        if kind == "video":
            item["provider"] = provider or "html5"
            if video_id:
                item["videoId"] = video_id
        if mime_type:
            item["mimeType"] = mime_type
        for dimension in ("width", "height"):
            try:
                value = int(candidate.get(dimension))
            except (TypeError, ValueError):
                continue
            if 0 < value <= 20_000:
                item[dimension] = value
        normalized.append(item)
        if len(normalized) >= 6:
            break
    return normalized


def domain_allowed(url: str, allowlist: set[str] | None = None, blocklist: set[str] | None = None) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return False
    if not host:
        return False
    if any(host == domain or host.endswith(f".{domain}") for domain in RETIRED_NEWS_DOMAINS):
        return False
    allowed = allowlist if allowlist is not None else get_allowlist()
    blocked = blocklist if blocklist is not None else get_blocklist()
    if any(host == domain or host.endswith(f".{domain}") for domain in blocked):
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in allowed)


def get_allowlist() -> set[str]:
    configured = _split_domains(os.getenv("NEWS_SOURCE_ALLOWLIST", ""))
    return DEFAULT_ALLOWLIST | configured


def get_blocklist() -> set[str]:
    return _split_domains(os.getenv("NEWS_SOURCE_BLOCKLIST", ""))


def _split_domains(value: str) -> set[str]:
    return {
        item.strip().lower().removeprefix("www.").lstrip(".")
        for item in value.split(",")
        if item.strip()
    }


def resolve_news_location(text: str) -> dict[str, Any] | None:
    normalized = str(text or "").lower()
    for alias, region_name, lon, lat in sorted(NEWS_GEO_ALIASES, key=lambda item: len(item[0]), reverse=True):
        if alias.lower() in normalized:
            location = {
                "regionName": region_name,
                "lon": lon,
                "lat": lat,
            }
            country_code = NEWS_REGION_COUNTRY_CODES.get(region_name)
            if country_code:
                location["countryCode"] = country_code
            return location
    return None


def classify_news(text: str) -> tuple[str, str, list[str], str]:
    normalized = str(text or "").lower()
    event_type = "资讯"
    tags: list[str] = []
    for label, words in EVENT_GROUPS:
        if any(word.lower() in normalized for word in words):
            if event_type == "资讯":
                event_type = label
            tags.append(label)
    if any(word.lower() in normalized for word in HIGH_RISK_WORDS):
        risk_level = "high"
    elif any(word.lower() in normalized for word in MEDIUM_RISK_WORDS):
        risk_level = "medium"
    else:
        risk_level = "low"
    color = {"high": "#ff5252", "medium": "#ffab40", "low": "#ff72b6"}[risk_level]
    return event_type, risk_level, tags or ["行业"], color


def normalize_news_keywords(values: list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    if not values:
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        keyword = re.sub(r"\s+", " ", str(value or "").strip())[:80]
        if not keyword:
            continue
        key = keyword.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(keyword)
        if len(normalized) >= 12:
            break
    return normalized


def build_news_queries(commodity: str = "all", keywords: list[str] | None = None) -> list[str]:
    """Return broad news queries; the news layer is intentionally unscoped.

    The selected commodity still belongs to the material-data layers, but it
    must not narrow the global information feed.  Time-window filtering is
    applied after provider responses are normalized, so every news category
    can reach the same clustering pipeline.
    """
    del commodity, keywords
    return list(NEWS_QUERY_SET)


NEWS_CLUSTER_STOP_WORDS = frozenset({
    "a", "an", "and", "as", "at", "be", "by", "for", "from", "in", "is", "it",
    "latest", "of", "on", "or", "report", "reports", "the", "this", "to", "update",
    "updates", "with", "world", "news", "global", "international", "market", "markets",
    "今日", "最新", "新闻", "资讯", "报道", "消息", "发布", "相关",
})


def _news_title_tokens(value: Any) -> set[str]:
    """Create language-tolerant title tokens for lightweight clustering."""
    folded = str(value or "").casefold()
    tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", folded)
        if token not in NEWS_CLUSTER_STOP_WORDS
    }
    # Chinese titles do not have whitespace boundaries. Bigrams preserve
    # enough context for "港口拥堵" and "港口供应" without a tokenizer
    # dependency, while still allowing mixed Chinese/English headlines.
    for run in re.findall(r"[\u3400-\u9fff]+", folded):
        if len(run) <= 2:
            tokens.add(run)
        else:
            tokens.update(run[index:index + 2] for index in range(len(run) - 1))
    return {token for token in tokens if token not in NEWS_CLUSTER_STOP_WORDS}


def _news_item_datetime(item: dict[str, Any]) -> datetime:
    parsed = parse_datetime(item.get("publishedAt"))
    return parsed or datetime.min.replace(tzinfo=timezone.utc)


def _news_location_key(item: dict[str, Any]) -> tuple[float, float] | None:
    lon = _to_float(item.get("lon", item.get("longitude")))
    lat = _to_float(item.get("lat", item.get("latitude")))
    if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    # A coarse key joins articles mapped to the same city/region while
    # avoiding false merges between nearby but distinct places.
    return round(lon, 1), round(lat, 1)


def _news_source_key(item: dict[str, Any]) -> str:
    source = str(item.get("source") or "").strip().casefold()
    if source:
        return source.removeprefix("www.")
    return _source_from_url(str(item.get("sourceUrl") or item.get("url") or "")).casefold()


def _news_similarity(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    intersection = left & right
    if len(intersection) < 2:
        return 0.0
    return len(intersection) / len(left | right)


def _news_same_source_context(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_source = _news_source_key(left)
    right_source = _news_source_key(right)
    if not left_source or left_source != right_source:
        return False
    left_location = _news_location_key(left)
    right_location = _news_location_key(right)
    if left_location != right_location:
        return False
    left_time = _news_item_datetime(left)
    right_time = _news_item_datetime(right)
    if left_time == datetime.min.replace(tzinfo=timezone.utc) or right_time == datetime.min.replace(tzinfo=timezone.utc):
        return False
    return abs(left_time - right_time) <= timedelta(days=NEWS_CLUSTER_SAME_SOURCE_DAYS)


def cluster_news_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group duplicate event coverage while retaining every source article.

    The map receives one marker per cluster. Similar titles can cluster across
    providers; articles from the same source additionally cluster when they
    share a mapped position and a short time window. The original article
    dictionaries remain under ``members`` for the drawer and audit trail.
    """
    ordered = sorted(items, key=_news_item_datetime, reverse=True)
    clusters: list[dict[str, Any]] = []
    for item in ordered:
        tokens = _news_title_tokens(item.get("title") or item.get("name"))
        best_index: int | None = None
        best_score = 0.0
        best_reason: str | None = None
        for index, cluster in enumerate(clusters):
            similarities = [
                _news_similarity(tokens, member_tokens)
                for member_tokens in cluster["tokens"]
            ]
            similarity = max(similarities, default=0.0)
            same_source = any(_news_same_source_context(item, member) for member in cluster["members"])
            if similarity < NEWS_CLUSTER_SIMILARITY_THRESHOLD and not same_source:
                continue
            score = similarity + (1.0 if same_source else 0.0)
            if best_index is None or score > best_score:
                best_index = index
                best_score = score
                if same_source and similarity >= NEWS_CLUSTER_SIMILARITY_THRESHOLD:
                    best_reason = "相似报道 / 同源同位置"
                elif same_source:
                    best_reason = "同源同位置"
                else:
                    best_reason = "相似报道"
        if best_index is None:
            clusters.append({"members": [item], "tokens": [tokens], "reasons": set()})
        else:
            clusters[best_index]["members"].append(item)
            clusters[best_index]["tokens"].append(tokens)
            if best_reason:
                clusters[best_index]["reasons"].add(best_reason)

    severity = {"low": 0, "medium": 1, "high": 2}
    result: list[dict[str, Any]] = []
    for cluster in clusters:
        members = sorted(cluster["members"], key=_news_item_datetime, reverse=True)
        primary = dict(members[0])
        source_names = list(dict.fromkeys(
            str(member.get("source") or _source_from_url(str(member.get("url") or "")) or "公开来源").strip()
            for member in members
        ))
        source_names = [name for name in source_names if name]
        provider_ids = list(dict.fromkeys(
            str(member.get("providerId") or "").strip()
            for member in members
            if str(member.get("providerId") or "").strip()
        ))
        source_record_ids = list(dict.fromkeys(
            str(value)
            for member in members
            for value in (member.get("sourceRecordIds") or [])
            if value is not None and str(value).strip()
        ))
        evidence_ids = list(dict.fromkeys(
            str(value)
            for member in members
            for value in (member.get("evidenceIds") or [])
            if value is not None and str(value).strip()
        ))
        tags = list(dict.fromkeys(
            str(value)
            for member in members
            for value in (member.get("tags") or [])
            if value is not None and str(value).strip()
        ))
        location_groups: dict[tuple[float, float], list[dict[str, Any]]] = {}
        for member in members:
            key = _news_location_key(member)
            if key is not None:
                location_groups.setdefault(key, []).append(member)
        if location_groups:
            location_members = max(
                location_groups.values(),
                key=lambda group: (len(group), _news_item_datetime(group[0])),
            )
            location = location_members[0]
            primary.update({
                "regionName": location.get("regionName"),
                "lon": _to_float(location.get("lon", location.get("longitude"))),
                "lat": _to_float(location.get("lat", location.get("latitude"))),
                "isLocated": True,
            })
            if location.get("countryCode"):
                primary["countryCode"] = location["countryCode"]
            else:
                primary.pop("countryCode", None)
        else:
            primary.pop("lon", None)
            primary.pop("lat", None)
            primary["isLocated"] = False
        risk_level = max(
            (str(member.get("riskLevel") or "low") for member in members),
            key=lambda value: severity.get(value, 0),
            default="low",
        )
        cluster_id = "news-cluster-" + hashlib.sha256(
            "|".join(sorted(str(member.get("id") or member.get("url") or "") for member in members)).encode("utf-8")
        ).hexdigest()[:16]
        article_count = len(members)
        primary.update({
            "id": cluster_id,
            "clusterId": cluster_id,
            "entityType": "news-event",
            "isCluster": article_count > 1,
            "clusterSize": article_count,
            "articleCount": article_count,
            "sourceCount": len(source_names),
            "uniquePublisherCount": len(source_names),
            "sourceNames": source_names,
            "sources": source_names,
            "providerIds": provider_ids,
            "sourceRecordIds": source_record_ids,
            "evidenceIds": evidence_ids,
            "tags": tags,
            "riskLevel": risk_level,
            "members": members,
            "clusterReason": " / ".join(sorted(cluster["reasons"])) if cluster["reasons"] else "单条资讯",
        })
        if article_count > 1:
            primary["subtitle"] = f"聚合资讯 · {article_count} 条 · {len(source_names)} 个来源"
            primary["metric"] = f"发布时间 {str(primary.get('publishedAt') or '')[:10]} · 聚合 {article_count} 条"
        result.append(primary)
    return sorted(result, key=_news_item_datetime, reverse=True)


class NewsSearchService:
    def __init__(
        self,
        *,
        tavily_client: Any = _UNSET,
        ddgs_client: Any = _UNSET,
        gdelt_client: Any = _UNSET,
        gnews_client: Any = _UNSET,
        rss_fetcher: Callable[..., list[RawNewsResult]] | None = None,
        provider_store: NewsProviderStore | None = None,
        page_fetcher: Callable[[str], PageMeta | None] | None = None,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.timeout = _env_int("NEWS_SEARCH_TIMEOUT", DEFAULT_NEWS_TIMEOUT, 3, 30)
        self.free_provider_wait = _env_int("NEWS_FREE_PROVIDER_WAIT", 22, 2, 30)
        self.rss_feed_timeout = _env_int("NEWS_RSS_FEED_TIMEOUT", DEFAULT_RSS_FEED_TIMEOUT, 1, 10)
        self.news_proxy = _news_proxy_url()
        self.news_ca_bundle = _news_ca_bundle()
        self.provider_store = provider_store or get_news_provider_store()
        self._tavily_injected = tavily_client is not _UNSET
        self._ddgs_injected = ddgs_client is not _UNSET
        self._gdelt_injected = gdelt_client is not _UNSET
        self._gnews_injected = gnews_client is not _UNSET
        # Injected clients are test doubles in the unit-test surface. Avoid
        # mutating the deployment-wide quota file from those compatibility
        # calls unless the test explicitly supplies its own provider store.
        self._enforce_paid_quota = provider_store is not None or not (self._tavily_injected or self._gnews_injected)
        self.tavily_client = self._build_tavily_client() if tavily_client is _UNSET else tavily_client
        self.ddgs_client = DDGS if ddgs_client is _UNSET else ddgs_client
        self.gdelt_client = None if gdelt_client is _UNSET else gdelt_client
        self.gnews_client = None if gnews_client is _UNSET else gnews_client
        self.rss_fetcher = rss_fetcher or self._fetch_rss_feed
        self.page_timeout = max(1.0, min(2.0, self.timeout / 4))
        self.page_fetcher = page_fetcher or self._fetch_page
        self.now_fn = now_fn
        self.last_external_success_at: datetime | None = None
        self.last_external_attempt_at: datetime | None = None
        self.last_external_error_type: str | None = None
        self.last_external_error_provider: str | None = None
        self.last_external_provider: str | None = None

    def _build_tavily_client(self) -> Any:
        api_key, _origin = self.provider_store.get_credential("tavily")
        if not api_key or TavilyClient is None:
            return None
        try:
            return TavilyClient(api_key=api_key)
        except Exception:
            logger.exception("Tavily client initialization failed")
            return None

    def reload_provider_credentials(self) -> None:
        if not self._tavily_injected:
            self.tavily_client = self._build_tavily_client()

    def provider_status(self, provider_id: str) -> dict[str, Any]:
        definition = next((item for item in NEWS_PROVIDER_CATALOG if item["id"] == provider_id), None)
        if definition is None:
            return {"available": False, "configured": False, "credentialSource": "none", "status": "unknown"}
        if provider_id in {"china_rss", "global_rss"}:
            return {"available": True, "configured": True, "credentialSource": "none", "status": "ready"}
        if provider_id == "bing_news":
            return {"available": True, "configured": True, "credentialSource": "none", "status": "ready"}
        if provider_id == "ddgs":
            available = self.ddgs_client is not None
            return {"available": available, "configured": available, "credentialSource": "none", "status": "ready" if available else "unavailable"}
        if provider_id == "gdelt":
            available = self.gdelt_client is not None if self._gdelt_injected else True
            return {"available": available, "configured": available, "credentialSource": "none", "status": "ready" if available else "unavailable"}
        if provider_id == "rss":
            return {"available": True, "configured": True, "credentialSource": "none", "status": "ready"}
        if provider_id == "tavily":
            if self._tavily_injected:
                if self.tavily_client is not None:
                    return {"available": True, "configured": True, "credentialSource": "injected", "status": "ready"}
                return {"available": False, "configured": False, "credentialSource": "injected", "status": "unavailable"}
            _value, origin = self.provider_store.get_credential("tavily")
            configured = bool(_value)
            available = self.tavily_client is not None
            status = "ready" if available else "unconfigured" if not configured else "unavailable"
            return {"available": available, "configured": configured, "credentialSource": origin, "status": status}
        if provider_id == "gnews":
            if self._gnews_injected:
                if self.gnews_client is not None:
                    return {"available": True, "configured": True, "credentialSource": "injected", "status": "ready"}
                return {"available": False, "configured": False, "credentialSource": "injected", "status": "unavailable"}
            if self.gnews_client is not None:
                return {"available": True, "configured": True, "credentialSource": "injected", "status": "ready"}
            value, origin = self.provider_store.get_credential("gnews")
            configured = bool(value)
            return {"available": configured, "configured": configured, "credentialSource": origin, "status": "ready" if configured else "unconfigured"}
        return {"available": False, "configured": False, "credentialSource": "none", "status": "unavailable"}

    def test_provider(self, provider_id: str, rss_feeds: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        provider_id = str(provider_id or "").strip().lower()
        if provider_id not in NEWS_PROVIDER_IDS:
            raise ValueError("资讯供应商不存在")
        availability = self.provider_status(provider_id)
        if not availability.get("available"):
            return {"status": "unconfigured", "providerId": provider_id, "message": "供应商尚未配置或当前不可用"}
        if provider_id == "rss":
            rss_feeds = normalize_rss_feeds(rss_feeds)
            if not rss_feeds:
                return {"status": "unconfigured", "providerId": provider_id, "message": "请先添加 RSS / Atom 订阅"}
        if provider_id in PAID_NEWS_PROVIDER_IDS and self._enforce_paid_quota:
            reservation = self.provider_store.reserve_call(provider_id)
            if reservation is None:
                return {"status": "quota", "providerId": provider_id, "message": "已达到今日调用上限"}
        now = self.now_fn()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        deadline = time.monotonic() + min(8.0, self.timeout)
        try:
            raw = self._run_provider(
                provider_id,
                ["commodity market supply"],
                1,
                days=7,
                source_domains=None,
                rss_feeds=rss_feeds or [],
                commodity="all",
                keywords=[],
                deadline=deadline,
            )
        except Exception as exc:  # pragma: no cover - provider/network dependent
            return {
                "status": "error",
                "providerId": provider_id,
                "error": type(exc).__name__,
                "message": str(exc) if isinstance(exc, RssFeedBatchError) else "连接测试失败",
            }
        return {
            "status": "available" if raw else "empty",
            "providerId": provider_id,
            "resultCount": len(raw),
            "message": "连接成功" if raw else "连接成功，但没有返回结果",
        }

    def search(
        self,
        *,
        commodity: str = "all",
        days: int = DEFAULT_NEWS_DAYS,
        limit: int = DEFAULT_NEWS_LIMIT,
        bbox: str | None = None,
        risk_level: str | None = None,
        source_domains: list[str] | tuple[str, ...] | set[str] | None = None,
        keywords: list[str] | tuple[str, ...] | set[str] | None = None,
        provider_ids: list[str] | tuple[str, ...] | set[str] | None = None,
        rss_feeds: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
        paid_trigger: int = DEFAULT_PAID_TRIGGER,
    ) -> dict[str, Any]:
        days = max(1, min(365, int(days or DEFAULT_NEWS_DAYS)))
        limit = max(1, min(MAX_NEWS_LIMIT, int(limit or DEFAULT_NEWS_LIMIT)))
        source_domains = normalize_source_domains(source_domains)
        # Product and keyword preferences belong to the material layers. News
        # is intentionally time-scoped only; keep the arguments for API
        # compatibility but do not let them narrow the information feed.
        del keywords
        keywords = []
        rss_feeds = normalize_rss_feeds(rss_feeds)
        requested_providers = normalize_provider_ids(provider_ids)
        legacy_provider_selection = requested_providers is None
        if requested_providers is None:
            # Keep injected test/directory callers deterministic. A normal
            # process with no injected clients gets the curated free news set
            # even when the API caller omits the provider parameter.
            if self._tavily_injected or self._ddgs_injected or self._gdelt_injected or self._gnews_injected:
                requested_providers = ["tavily", "ddgs"] if self.tavily_client is not None else ["ddgs"]
            else:
                requested_providers = ["china_rss", "global_rss"]
        paid_trigger = max(1, min(30, int(paid_trigger or DEFAULT_PAID_TRIGGER)))
        now = self.now_fn()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        start = now - timedelta(days=days)
        queries = build_news_queries(commodity, keywords)
        warnings: list[str] = []
        deadline = time.monotonic() + max(1.0, self.timeout - 0.75)
        # Provider requests and result normalization share one HTTP budget.
        # Always reserve enough time to validate and emit already-fetched RSS
        # candidates; an optional slow web-search provider must not turn
        # hundreds of direct-feed candidates into only a few visible cards.
        normalization_reserve = max(1.0, min(8.0, self.timeout * 0.3))
        provider_phase_deadline = deadline - normalization_reserve

        provider_runs: list[dict[str, Any]] = []
        raw_by_provider: dict[str, list[RawNewsResult]] = {}
        ordered_providers = [provider_id for provider_id in requested_providers if provider_id in NEWS_PROVIDER_IDS]
        free_providers = [provider_id for provider_id in ordered_providers if provider_id in FREE_NEWS_PROVIDER_IDS]
        paid_providers = [provider_id for provider_id in ordered_providers if provider_id in PAID_NEWS_PROVIDER_IDS]
        if ordered_providers:
            self.last_external_attempt_at = now

        def run_provider(provider_id: str) -> tuple[str, dict[str, Any], list[RawNewsResult]]:
            definition = next(item for item in NEWS_PROVIDER_CATALOG if item["id"] == provider_id)
            status = {
                "providerId": provider_id,
                "name": definition["name"],
                "kind": definition["kind"],
                "status": "ready",
                "resultCount": 0,
                "error": None,
            }
            if provider_id == "rss" and not rss_feeds:
                status.update({"status": "skipped", "reason": "未添加 RSS / Atom 订阅"})
                return provider_id, status, []
            availability = self.provider_status(provider_id)
            if not availability.get("available"):
                status.update({"status": "skipped", "reason": "未配置或不可用"})
                return provider_id, status, []
            provider_queries = queries if provider_id in FREE_NEWS_PROVIDER_IDS else queries[:6]
            if provider_id in PAID_NEWS_PROVIDER_IDS and self._enforce_paid_quota:
                request_count = len(provider_queries)
                try:
                    reservation = self.provider_store.reserve_call(provider_id, amount=request_count)
                except Exception as exc:
                    status.update({"status": "error", "reason": "调用额度存储不可用", "error": type(exc).__name__})
                    warnings.append(f"{definition['name']} 调用额度记录失败")
                    logger.warning("news provider %s quota storage failed: %s", provider_id, type(exc).__name__)
                    return provider_id, status, []
                if reservation is None:
                    usage = self.provider_store.usage(provider_id)
                    status.update({
                        "status": "quota",
                        "reason": "已达到今日调用上限",
                        "dailyUsage": usage.used,
                        "dailyLimit": usage.limit,
                    })
                    return provider_id, status, []
                status.update({
                    "dailyUsage": reservation.used,
                    "dailyLimit": reservation.limit,
                    "reservedCalls": request_count,
                })
            try:
                # Curated RSS providers have their own nested executor. Give
                # that executor a short hand-off margin so its partial
                # successes are returned before the outer provider deadline.
                handoff_margin = 0.8 if provider_id in {"china_rss", "global_rss", "rss"} else 0.0
                provider_deadline = max(time.monotonic() + 0.2, provider_phase_deadline - handoff_margin)
                raw = self._run_provider(
                    provider_id,
                    provider_queries,
                    limit,
                    days=days,
                    source_domains=source_domains,
                    rss_feeds=rss_feeds,
                    commodity=commodity,
                    keywords=keywords,
                    deadline=provider_deadline,
                )
                status["resultCount"] = len(raw)
                status["status"] = "available" if raw else "empty"
                return provider_id, status, raw
            except Exception as exc:  # pragma: no cover - network/provider dependent
                status.update({"status": "error", "error": type(exc).__name__})
                if isinstance(exc, RssFeedBatchError):
                    status["reason"] = str(exc)
                warnings.append(f"{definition['name']} 检索失败：{type(exc).__name__}")
                logger.warning("news provider %s search failed: %s", provider_id, type(exc).__name__)
                return provider_id, status, []

        # Free providers are independent network calls. Running them together
        # keeps the added sources within the existing map request budget.
        if free_providers:
            # Every selected free provider must start immediately. A smaller
            # pool previously left the last provider queued behind slow web
            # searches until the shared deadline had already expired.
            executor = ThreadPoolExecutor(max_workers=min(6, len(free_providers)))
            futures = {executor.submit(run_provider, provider_id): provider_id for provider_id in free_providers}
            results = {}
            wait_budget = min(
                float(self.free_provider_wait),
                max(0.2, provider_phase_deadline - time.monotonic()),
            )
            try:
                for future in as_completed(futures, timeout=wait_budget):
                    provider_id, status, raw = future.result()
                    results[provider_id] = (status, raw)
            except FuturesTimeoutError:
                pass
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            for provider_id in free_providers:
                definition = next(item for item in NEWS_PROVIDER_CATALOG if item["id"] == provider_id)
                status, raw = results.get(provider_id, ({
                    "providerId": provider_id,
                    "name": definition["name"],
                    "kind": definition["kind"],
                    "status": "error",
                    "resultCount": 0,
                    "error": "TimeoutError",
                    "reason": "超过并行检索时间预算",
                }, []))
                provider_runs.append(status)
                raw_by_provider[provider_id] = raw

        # Interleave providers before normalization so a high-volume direct
        # feed cannot occupy all ``limit`` slots and hide the other free
        # sources.  The final list is still sorted by publication time after
        # date/allowlist validation.
        raw_results: list[RawNewsResult] = []
        for index in range(max((len(raw_by_provider.get(provider_id, [])) for provider_id in free_providers), default=0)):
            for provider_id in free_providers:
                provider_results = raw_by_provider.get(provider_id, [])
                if index < len(provider_results):
                    raw_results.append(provider_results[index])
        # Source selections are no longer content filters. The allowlist is a
        # server-side safety boundary; explicitly supplied domains only extend
        # that boundary so a custom source can still be audited safely.
        normalization_allowlist = get_allowlist()
        normalization_allowlist.update(source_domains or set())
        normalization_allowlist.update(_source_from_url(feed["url"]) for feed in rss_feeds)
        # Curated feeds can publish article links on their feed host (not only
        # on the publisher's public domain), especially for RSS 1.0/RDF and
        # section feeds.  Treat those explicitly configured endpoints as
        # trusted normalization boundaries as well.
        normalization_allowlist.update(
            _source_from_url(feed["url"])
            for feed in (*CHINA_DIRECT_RSS_FEEDS, *GLOBAL_DIRECT_RSS_FEEDS)
        )
        article_items = self._normalize_results(
            raw_results,
            commodity,
            start,
            now,
            limit,
            None,
            None,
            deadline=deadline,
            allowlist=normalization_allowlist,
        ) if raw_results else []
        items = cluster_news_items(article_items)
        article_count = len(article_items)

        paid_triggered = False
        trigger_target = min(paid_trigger, limit)
        if article_count < trigger_target:
            paid_triggered = bool(paid_providers)
            for provider_id in paid_providers:
                if article_count >= limit or time.monotonic() >= deadline:
                    break
                provider_id, status, raw = run_provider(provider_id)
                provider_runs.append(status)
                raw_by_provider[provider_id] = raw
                raw_results.extend(raw)
                article_items = self._normalize_results(
                    raw_results,
                    commodity,
                    start,
                    now,
                    limit,
                    None,
                    None,
                    deadline=deadline,
                    allowlist=normalization_allowlist,
                ) if raw_results else []
                items = cluster_news_items(article_items)
                article_count = len(article_items)

        successful_providers = [run["providerId"] for run in provider_runs if run.get("status") in {"available", "empty"} and run.get("resultCount", 0)]
        if items:
            provider = successful_providers[0] if len(successful_providers) == 1 else "aggregate"
        else:
            # A provider can return transport-level results that are all
            # rejected by the source/date/location contract.  That is not an
            # intentional empty feed: it is an unavailable usable result and
            # must not be presented as if the provider had supplied an empty
            # but valid dataset.  The explicit empty-source branch above
            # remains the only ``empty`` state.
            provider = "unavailable"
            warnings.append("外部检索无可用资讯")
        if legacy_provider_selection and provider == "aggregate" and successful_providers:
            provider = successful_providers[0]

        failed_runs = [run for run in provider_runs if run.get("status") == "error"]
        if items:
            self.last_external_success_at = now
            self.last_external_error_type = None
            self.last_external_error_provider = None
            self.last_external_provider = provider
        elif failed_runs:
            self.last_external_error_type = str(failed_runs[0].get("error") or "ProviderError")
            self.last_external_error_provider = str(failed_runs[0].get("providerId") or "") or None

        return self._build_payload(
            now=now,
            start=start,
            provider=provider,
            items=items,
            warnings=warnings,
            queries=queries,
            source_domains=source_domains,
            keywords=keywords,
            provider_runs=provider_runs,
            selected_providers=ordered_providers,
            paid_trigger=paid_trigger,
            paid_triggered=paid_triggered,
            article_count=article_count,
        )

    def _run_provider(
        self,
        provider_id: str,
        queries: list[str],
        limit: int,
        *,
        days: int,
        source_domains: set[str] | None,
        rss_feeds: list[dict[str, Any]],
        commodity: str,
        keywords: list[str],
        deadline: float,
    ) -> list[RawNewsResult]:
        if provider_id == "bing_news":
            return self._search_bing_news(
                queries,
                limit,
                days=days,
                source_domains=source_domains,
                commodity=commodity,
                keywords=keywords,
                deadline=deadline,
            )
        if provider_id == "china_rss":
            return self._search_china_rss(limit, deadline=deadline)
        if provider_id == "global_rss":
            return self._search_global_rss(limit, deadline=deadline)
        if provider_id == "ddgs":
            return self._search_ddgs(queries, limit, days=days, deadline=deadline, source_domains=source_domains)
        if provider_id == "gdelt":
            return self._search_gdelt(queries, limit, days=days, source_domains=source_domains, deadline=deadline)
        if provider_id == "rss":
            return self._search_rss(
                rss_feeds,
                commodity=commodity,
                keywords=keywords,
                limit=limit,
                deadline=deadline,
            )
        if provider_id == "tavily":
            return self._search_tavily(queries, limit, days=days, source_domains=source_domains)
        if provider_id == "gnews":
            return self._search_gnews(queries, limit, days=days, source_domains=source_domains, deadline=deadline)
        return []

    def _search_bing_news(
        self,
        queries: list[str],
        limit: int,
        *,
        days: int,
        source_domains: set[str] | None,
        commodity: str,
        keywords: list[str],
        deadline: float | None,
    ) -> list[RawNewsResult]:
        del days, source_domains, commodity, keywords
        search_queries = list(dict.fromkeys(queries or NEWS_QUERY_SET))[:10]
        results: list[RawNewsResult] = []
        seen_urls: set[str] = set()
        def fetch_query(query: str) -> tuple[str, ElementTree.Element | None]:
            if deadline is not None and time.monotonic() >= deadline:
                return query, None
            remaining = max(0.2, (deadline - time.monotonic()) if deadline is not None else self.timeout)
            try:
                response = httpx.get(
                    BING_NEWS_RSS_URL,
                    params={
                        "q": query,
                        "format": "rss",
                        "setlang": "en-US",
                    },
                    timeout=min(self.timeout, remaining),
                    follow_redirects=True,
                    headers={"User-Agent": "MaterialInsightBot/1.0 (+news aggregation)"},
                    proxy=self.news_proxy,
                    verify=self.news_ca_bundle,
                    trust_env=self.news_proxy is None,
                )
                response.raise_for_status()
                root = ElementTree.fromstring(response.content[:2_000_000])
            except (httpx.HTTPError, ElementTree.ParseError) as exc:
                logger.debug("bing news query failed query=%s error=%s", query, type(exc).__name__)
                return query, None
            return query, root

        roots: dict[str, ElementTree.Element] = {}
        executor = ThreadPoolExecutor(max_workers=min(6, len(search_queries))) if search_queries else None
        futures = {
            executor.submit(fetch_query, query): query
            for query in search_queries
        } if executor is not None else {}
        try:
            wait_budget = max(0.2, (deadline - time.monotonic()) if deadline is not None else self.timeout)
            for future in as_completed(futures, timeout=wait_budget):
                query, root = future.result()
                if root is not None:
                    roots[query] = root
        except FuturesTimeoutError:
            pass
        finally:
            if executor is not None:
                executor.shutdown(wait=False, cancel_futures=True)

        # Process in query order so a faster but less relevant response cannot
        # make the result order nondeterministic between refreshes.
        for query in search_queries:
            root = roots.get(query)
            if root is None:
                continue
            for entry in root.findall(".//item"):
                link = self._xml_link(entry)
                if not link:
                    continue
                query_values = dict(parse_qsl(urlsplit(link).query, keep_blank_values=True))
                target_url = str(query_values.get("url") or link).strip()
                canonical_url = canonicalize_url(target_url)
                if not canonical_url or canonical_url in seen_urls:
                    continue
                title = self._xml_value(entry, "title")
                summary = self._xml_value(entry, "description")
                if BeautifulSoup is not None and "<" in summary:
                    summary = BeautifulSoup(summary, "html.parser").get_text(" ", strip=True)
                source = self._xml_value(entry, "Source") or _source_from_url(target_url)
                seen_urls.add(canonical_url)
                results.append(RawNewsResult(
                    title=title,
                    url=target_url,
                    snippet=summary,
                    source=source,
                    published_at=parse_datetime(self._xml_value(entry, "pubDate")),
                    score=None,
                    provider="bing_news",
                    query=query,
                ))
                if len(results) >= limit * 2:
                    return results
        return results

    def _search_gdelt(
        self,
        queries: list[str],
        limit: int,
        *,
        days: int,
        source_domains: set[str] | None,
        deadline: float | None,
    ) -> list[RawNewsResult]:
        results: list[RawNewsResult] = []
        for query in queries:
            if deadline is not None and time.monotonic() >= deadline:
                break
            if self.gdelt_client is not None:
                payload = self.gdelt_client.search(
                    query=query,
                    days=days,
                    limit=max(10, min(50, limit * 2)),
                ) or {}
            else:
                remaining = max(1.0, (deadline - time.monotonic()) if deadline is not None else self.timeout)
                response = httpx.get(
                    "https://api.gdeltproject.org/api/v2/doc/doc",
                    params={
                        "query": query,
                        "mode": "artlist",
                        "format": "json",
                        "maxrecords": max(10, min(50, limit * 2)),
                        "sort": "datedesc",
                        "timespan": f"{days}d",
                    },
                    timeout=min(self.timeout, remaining),
                    headers={"User-Agent": "MaterialInsightBot/1.0 (+news aggregation)"},
                    proxy=self.news_proxy,
                    verify=self.news_ca_bundle,
                    trust_env=self.news_proxy is None,
                )
                response.raise_for_status()
                payload = response.json() or {}
            articles = payload.get("articles", []) if isinstance(payload, dict) else []
            for article in articles:
                if not isinstance(article, dict):
                    continue
                url = str(article.get("url") or article.get("url_mobile") or "").strip()
                results.append(RawNewsResult(
                    title=str(article.get("title") or "").strip(),
                    url=url,
                    snippet=str(article.get("seendescription") or article.get("socialimage") or "").strip(),
                    source=str(article.get("domain") or _source_from_url(url)).strip(),
                    published_at=parse_datetime(article.get("seendate") or article.get("date")),
                    score=None,
                    provider="gdelt",
                    query=query,
                    media=normalize_news_media([{"kind": "image", "url": article.get("socialimage")}]),
                ))
            if len(results) >= limit * 2:
                break
        return results

    def _search_gnews(
        self,
        queries: list[str],
        limit: int,
        *,
        days: int,
        source_domains: set[str] | None,
        deadline: float | None,
    ) -> list[RawNewsResult]:
        results: list[RawNewsResult] = []
        api_key, _origin = self.provider_store.get_credential("gnews")
        for query in queries:
            if deadline is not None and time.monotonic() >= deadline:
                break
            if self.gnews_client is not None:
                payload = self.gnews_client.search(
                    query=query,
                    days=days,
                    limit=max(10, min(10, limit)),
                ) or {}
            else:
                if not api_key:
                    return results
                remaining = max(1.0, (deadline - time.monotonic()) if deadline is not None else self.timeout)
                response = httpx.get(
                    "https://gnews.io/api/v4/search",
                    params={
                        "q": query,
                        "max": max(10, min(10, limit)),
                        "from": (_utc_now() - timedelta(days=days)).isoformat(),
                        "to": _utc_now().isoformat(),
                        "sortby": "publishedAt",
                    },
                    timeout=min(self.timeout, remaining),
                    headers={
                        "User-Agent": "MaterialInsightBot/1.0 (+news aggregation)",
                        "X-Api-Key": api_key,
                    },
                    proxy=self.news_proxy,
                    verify=self.news_ca_bundle,
                    trust_env=self.news_proxy is None,
                )
                response.raise_for_status()
                payload = response.json() or {}
            articles = payload.get("articles", []) if isinstance(payload, dict) else []
            for article in articles:
                if not isinstance(article, dict):
                    continue
                source_data = article.get("source") if isinstance(article.get("source"), dict) else {}
                url = str(article.get("url") or "").strip()
                results.append(RawNewsResult(
                    title=str(article.get("title") or "").strip(),
                    url=url,
                    snippet=str(article.get("description") or article.get("content") or "").strip(),
                    source=str(source_data.get("name") or _source_from_url(url)).strip(),
                    published_at=parse_datetime(article.get("publishedAt")),
                    score=None,
                    provider="gnews",
                    query=query,
                    media=normalize_news_media([{"kind": "image", "url": article.get("image")}]),
                ))
            if len(results) >= limit * 2:
                break
        return results

    def _search_rss(
        self,
        feeds: list[dict[str, Any]],
        *,
        commodity: str,
        keywords: list[str],
        limit: int,
        deadline: float | None,
        provider_id: str = "rss",
        max_per_feed: int | None = None,
    ) -> list[RawNewsResult]:
        results: list[RawNewsResult] = []
        feed_results: list[list[RawNewsResult]] = []
        feed_outcomes: dict[int, tuple[list[RawNewsResult], str | None]] = {}

        def fetch_feed(feed: dict[str, Any]) -> tuple[list[RawNewsResult], str | None]:
            if deadline is not None and time.monotonic() >= deadline:
                return [], "TimeoutError"
            try:
                return self.rss_fetcher(feed, [], deadline), None
            except Exception as exc:  # one bad feed must not hide the others
                logger.debug("rss feed failed name=%s error=%s", feed.get("name"), type(exc).__name__)
                # Curated domestic/international feeds prefer a direct route,
                # but some deployments only permit outbound traffic through
                # NEWS_PROXY. Retry through that configured route instead of
                # reporting a false empty feed.
                if feed.get("_bypassProxy") and self.news_proxy and (deadline is None or time.monotonic() < deadline):
                    fallback_feed = {**feed, "_bypassProxy": False}
                    try:
                        return self.rss_fetcher(fallback_feed, [], deadline), None
                    except Exception as fallback_exc:
                        logger.debug("rss proxy fallback failed name=%s error=%s", feed.get("name"), type(fallback_exc).__name__)
                        return [], type(fallback_exc).__name__
                return [], type(exc).__name__

        feed_items_by_index: dict[int, list[RawNewsResult]] = {}
        if provider_id in {"china_rss", "global_rss"} and len(feeds) > 1:
            # The direct catalog has enough independent endpoints to fetch in
            # parallel; otherwise a slow site can consume the whole API budget
            # before later official/media sources are even attempted.
            executor = ThreadPoolExecutor(max_workers=min(12, len(feeds)))
            futures = {
                executor.submit(fetch_feed, feed): index
                for index, feed in enumerate(feeds)
            }
            try:
                wait_budget = max(0.2, (deadline - time.monotonic()) if deadline is not None else self.timeout)
                for future in as_completed(futures, timeout=wait_budget):
                    index = futures[future]
                    try:
                        feed_outcomes[index] = future.result()
                    except Exception as exc:  # pragma: no cover - defensive future boundary
                        logger.debug("rss feed future failed index=%s error=%s", index, type(exc).__name__)
                        feed_outcomes[index] = ([], type(exc).__name__)
            except FuturesTimeoutError:
                pass
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            for index in range(len(feeds)):
                feed_outcomes.setdefault(index, ([], "TimeoutError"))
        else:
            for index, feed in enumerate(feeds):
                if deadline is not None and time.monotonic() >= deadline:
                    feed_outcomes[index] = ([], "TimeoutError")
                    break
                feed_outcomes[index] = fetch_feed(feed)

        for index, (items, _error) in feed_outcomes.items():
            feed_items_by_index[index] = items

        for index, feed in enumerate(feeds):
            feed_items = feed_items_by_index.get(index, [])
            current_results: list[RawNewsResult] = []
            for raw in feed_items:
                if raw.provider != provider_id:
                    raw = RawNewsResult(
                        title=raw.title,
                        url=raw.url,
                        snippet=raw.snippet,
                        source=raw.source,
                        published_at=raw.published_at,
                        score=raw.score,
                        provider=provider_id,
                        query=raw.query,
                        media=raw.media,
                    )
                current_results.append(raw)
                if max_per_feed and len(current_results) >= max_per_feed:
                    break
                if not max_per_feed and len(results) + len(current_results) >= limit * 2:
                    results.extend(current_results)
                    return results[:limit * 2]
            if max_per_feed:
                feed_results.append(current_results)
            else:
                results.extend(current_results)
        if not max_per_feed:
            if not results and feed_outcomes and not any(error is None for _items, error in feed_outcomes.values()):
                raise RssFeedBatchError("全部 RSS 订阅连接失败或超时")
            return results
        # Keep the curated direct provider representative across publishers.
        # A single high-volume feed should not consume the whole dashboard
        # limit before the other direct sources are considered.
        for index in range(max((len(bucket) for bucket in feed_results), default=0)):
            for bucket in feed_results:
                if index < len(bucket):
                    results.append(bucket[index])
                    if len(results) >= limit * 2:
                        return results
        if not results and feed_outcomes and not any(error is None for _items, error in feed_outcomes.values()):
            raise RssFeedBatchError("全部直连 RSS 连接失败或超时")
        return results

    def _search_china_rss(self, limit: int, *, deadline: float | None) -> list[RawNewsResult]:
        per_feed = max(4, min(20, ((limit + len(CHINA_DIRECT_RSS_FEEDS) - 1) // len(CHINA_DIRECT_RSS_FEEDS)) * 2))
        return self._search_rss(
            list(CHINA_DIRECT_RSS_FEEDS),
            commodity="all",
            keywords=[],
            limit=limit,
            deadline=deadline,
            provider_id="china_rss",
            max_per_feed=per_feed,
        )

    def _search_global_rss(self, limit: int, *, deadline: float | None) -> list[RawNewsResult]:
        per_feed = max(4, min(20, ((limit + len(GLOBAL_DIRECT_RSS_FEEDS) - 1) // len(GLOBAL_DIRECT_RSS_FEEDS)) * 2))
        return self._search_rss(
            list(GLOBAL_DIRECT_RSS_FEEDS),
            commodity="all",
            keywords=[],
            limit=limit,
            deadline=deadline,
            provider_id="global_rss",
            max_per_feed=per_feed,
        )

    def _build_payload(
        self,
        *,
        now: datetime,
        start: datetime,
        provider: str,
        items: list[dict[str, Any]],
        warnings: list[str],
        queries: list[str],
        source_domains: set[str] | None,
        keywords: list[str],
        provider_runs: list[dict[str, Any]],
        selected_providers: list[str],
        paid_trigger: int,
        paid_triggered: bool = False,
        article_count: int | None = None,
    ) -> dict[str, Any]:
        cluster_count = len(items)
        article_count = article_count if article_count is not None else sum(
            max(1, int(item.get("articleCount") or 1))
            for item in items
        )
        located_cluster_count = sum(
            item.get("lon") is not None and item.get("lat") is not None
            for item in items
        )
        located_count = sum(
            max(1, int(item.get("articleCount") or 1))
            for item in items
            if item.get("lon") is not None and item.get("lat") is not None
        )
        return {
            "status": "available" if items else provider,
            "window": {
                "days": (now - start).days,
                "start": start.isoformat(),
                "end": now.isoformat(),
            },
            "provider": provider,
            "degraded": provider in {"unavailable", "empty"} or any(run.get("status") in {"error", "quota"} for run in provider_runs),
            "providerState": {
                "selected": provider,
                "selectedProviders": selected_providers,
                "runs": provider_runs,
                "paidTrigger": paid_trigger,
                "paidTriggered": paid_triggered,
                "lastExternalSuccessAt": self.last_external_success_at.isoformat() if self.last_external_success_at else None,
                "lastExternalAttemptAt": self.last_external_attempt_at.isoformat() if self.last_external_attempt_at else None,
                "lastExternalErrorType": self.last_external_error_type,
                "lastExternalErrorProvider": self.last_external_error_provider,
                "lastExternalProvider": self.last_external_provider,
                "fallback": any(run.get("providerId") in PAID_NEWS_PROVIDER_IDS and run.get("status") in {"quota", "error"} for run in provider_runs),
            },
            "items": items,
            # totalCount remains the article count for backwards-compatible
            # dashboard totals; clusterCount describes the marker/list rows.
            "totalCount": article_count,
            "clusterCount": cluster_count,
            "locatedCount": located_count,
            "locatedClusterCount": located_cluster_count,
            "unlocatedCount": article_count - located_count,
            "sourceDomains": sorted(source_domains) if source_domains is not None else None,
            "keywords": keywords,
            "warnings": warnings,
            "query": " / ".join(queries),
        }

    def _search_tavily(
        self,
        queries: list[str],
        limit: int,
        *,
        days: int = DEFAULT_NEWS_DAYS,
        source_domains: set[str] | None = None,
    ) -> list[RawNewsResult]:
        results: list[RawNewsResult] = []
        per_query = max(3, min(10, (limit + len(queries) - 1) // len(queries)))
        for query in queries:
            search_kwargs = {
                "query": query,
                "search_depth": os.getenv("TAVILY_SEARCH_DEPTH", "basic"),
                "topic": "news",
                "max_results": per_query,
                "include_answer": False,
                "include_raw_content": False,
            }
            if days <= 7:
                search_kwargs["time_range"] = "d"
            elif days <= 30:
                search_kwargs["time_range"] = "m"
            response = self.tavily_client.search(**search_kwargs) or {}
            for item in response.get("results", []) if isinstance(response, dict) else []:
                if not isinstance(item, dict):
                    continue
                results.append(RawNewsResult(
                    title=str(item.get("title") or "").strip(),
                    url=str(item.get("url") or "").strip(),
                    snippet=str(item.get("content") or "").strip(),
                    source=_source_from_url(str(item.get("url") or "")),
                    published_at=parse_datetime(item.get("published_date")),
                    score=_to_float(item.get("score")),
                    provider="tavily",
                    query=query,
                ))
            if len(results) >= limit * 2:
                break
        return results

    def _search_ddgs(
        self,
        queries: list[str],
        limit: int,
        *,
        days: int = DEFAULT_NEWS_DAYS,
        deadline: float | None = None,
        source_domains: set[str] | None = None,
    ) -> list[RawNewsResult]:
        if self.ddgs_client is None:
            return []
        results: list[RawNewsResult] = []
        # DDGS 的 auto backend 会并行探测多个引擎，网络受限时单次调用
        # 也可能接近超时。因此只取两条最宽的英文查询，避免多个长等待
        # 叠加；Bing/GDELT/Tavily 仍负责更广的查询扇出。
        search_queries = queries[:2] if len(queries) > 1 else queries
        per_query = max(3, min(10, limit))
        # DDGS 可能对 query 等待网络超时；预留少量收尾时间，保证降级通道
        # 的总预算小于前端为新闻接口设置的 12 秒超时。
        deadline = deadline or (time.monotonic() + max(1.0, self.timeout - 1.0))
        for query in search_queries:
            remaining = deadline - time.monotonic()
            if remaining <= 0.2:
                break
            request_timeout = min(6.0, remaining)
            client = self.ddgs_client(
                timeout=request_timeout,
                proxy=self.news_proxy,
                verify=self.news_ca_bundle,
            ) if callable(self.ddgs_client) else self.ddgs_client
            timelimit = "w" if days <= 7 else "m" if days <= 30 else None
            search_kwargs = {
                "region": os.getenv("WEB_SEARCH_REGION", "wt-wt"),
                "safesearch": os.getenv("WEB_SEARCH_SAFESEARCH", "moderate"),
                "max_results": per_query,
                "backend": os.getenv("WEB_SEARCH_BACKEND", "auto"),
            }
            if timelimit:
                search_kwargs["timelimit"] = timelimit
            raw_items = client.text(
                query,
                **search_kwargs,
            )
            for item in raw_items or []:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("href") or item.get("url") or "").strip()
                results.append(RawNewsResult(
                    title=str(item.get("title") or "").strip(),
                    url=url,
                    snippet=str(item.get("body") or item.get("snippet") or "").strip(),
                    source=_source_from_url(url),
                    published_at=parse_datetime(item.get("date")),
                    score=None,
                    provider="ddgs",
                    query=query,
                ))
            if len(results) >= limit * 2:
                break
        return results

    def _normalize_results(
        self,
        raw_results: list[RawNewsResult],
        commodity: str,
        start: datetime,
        now: datetime,
        limit: int,
        bbox: str | None,
        risk_level: str | None,
        deadline: float | None = None,
        allowlist: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        seen_urls: set[str] = set()
        seen_titles: set[str] = set()
        normalized: list[dict[str, Any]] = []
        enriched = 0
        media_enriched = 0
        for raw in raw_results:
            if deadline is not None and time.monotonic() >= deadline:
                break
            url = canonicalize_url(raw.url)
            if not url or not domain_allowed(url, allowlist=allowlist) or url in seen_urls:
                continue
            seen_urls.add(url)
            page_meta = None
            remaining = deadline - time.monotonic() if deadline is not None else self.page_timeout + 1
            needs_core_enrichment = not raw.published_at or not raw.title or not raw.snippet
            needs_media_enrichment = not raw.media and media_enriched < NEWS_MEDIA_ENRICH_LIMIT
            can_enrich = (needs_core_enrichment and enriched < NEWS_ENRICH_LIMIT) or needs_media_enrichment
            # Page enrichment is optional. Preserve a tail budget for the
            # remaining candidates instead of spending it all on thumbnails.
            if can_enrich and remaining > self.page_timeout * 3:
                try:
                    page_meta = self.page_fetcher(url)
                except Exception as exc:  # pragma: no cover - page dependent
                    logger.debug("news page enrichment failed url=%s error=%s", url, type(exc).__name__)
                enriched += 1
                if needs_media_enrichment:
                    media_enriched += 1
            published_at = page_meta.published_at if page_meta and page_meta.published_at else raw.published_at
            if not published_at or published_at < start or published_at > now + timedelta(days=1):
                continue
            title = (page_meta.title if page_meta and page_meta.title else raw.title).strip() or url
            title_key = re.sub(r"\W+", "", title.lower())
            if not title_key or title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            summary = ((page_meta.summary if page_meta and page_meta.summary else raw.snippet).strip() or title)[:360]
            media = normalize_news_media([
                *raw.media,
                *(page_meta.media if page_meta else []),
            ], url)
            # The news board is an unclassified information stream. Keep
            # stable compatibility fields for map rendering, but do not infer
            # a topic/risk label or discard an article because of one.
            event_type, risk, tags, color = "资讯", "low", [], "#ff72b6"
            location = resolve_news_location(f"{title} {summary}")
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            item: dict[str, Any] = {
                "id": f"news-{digest}",
                "entityType": "news-event",
                "title": title,
                "name": title,
                "summary": summary,
                "subtitle": f"{raw.source or '公开来源'} · 公开资讯",
                "url": url,
                "sourceUrl": url,
                "source": raw.source or _source_from_url(url),
                "providerId": raw.provider,
                "publishedAt": published_at.isoformat(),
                "retrievedAt": now.isoformat(),
                "eventType": event_type,
                "riskLevel": risk,
                "tags": tags,
                "query": raw.query,
                "metric": published_at.astimezone(timezone.utc).strftime("发布时间 %Y-%m-%d"),
                "status": "已收录",
                "color": color,
                "sourceRecordIds": [f"news-record-{digest}"],
                "evidenceIds": [f"evidence-news-{digest}"],
                "dataWindow": f"{start.date()}~{now.date()}",
                "isDemo": False,
                "media": media,
            }
            if location:
                item.update(location)
            item["isLocated"] = bool(location)
            normalized.append(item)
            if len(normalized) >= limit:
                break
        normalized.sort(key=lambda item: item.get("publishedAt", ""), reverse=True)
        return normalized

    def _fetch_rss_feed(
        self,
        feed: dict[str, Any],
        keywords: list[str],
        deadline: float | None = None,
    ) -> list[RawNewsResult]:
        current_url = str(feed.get("url") or "")
        bypass_proxy = bool(feed.get("_bypassProxy"))
        request_proxy = None if bypass_proxy else self.news_proxy
        request_trust_env = False if bypass_proxy else self.news_proxy is None
        response = None
        for _ in range(4):
            if not _public_url_allowed(current_url):
                raise ValueError("RSS 订阅地址不是公开网络地址")
            remaining = max(1.0, (deadline - time.monotonic()) if deadline is not None else self.timeout)
            response = httpx.get(
                current_url,
                follow_redirects=False,
                timeout=min(self.rss_feed_timeout, remaining),
                headers={"User-Agent": "MaterialInsightBot/1.0 (+news aggregation)"},
                proxy=request_proxy,
                verify=self.news_ca_bundle,
                trust_env=request_trust_env,
            )
            if not getattr(response, "is_redirect", False):
                break
            location = getattr(response, "headers", {}).get("location")
            if not location:
                raise ValueError("RSS 订阅重定向地址无效")
            current_url = normalize_feed_url(urljoin(current_url, location))
            if not current_url:
                raise ValueError("RSS 订阅重定向地址无效")
        if response is None or getattr(response, "is_redirect", False):
            raise ValueError("RSS 订阅重定向次数过多")
        final_url = str(getattr(response, "url", None) or current_url)
        if not _public_url_allowed(final_url):
            raise ValueError("RSS 订阅重定向到了非公开地址")
        response.raise_for_status()
        content_type = str(getattr(response, "headers", {}).get("content-type", "")).lower()
        if content_type and not any(token in content_type for token in ("xml", "rss", "atom", "text/plain")):
            raise ValueError("RSS 订阅返回的不是 XML 内容")
        content = getattr(response, "content", b"")
        if isinstance(content, str):
            content = content.encode("utf-8", errors="replace")
        # Some official feeds (notably the NBS feeds) publish a long archive
        # and are larger than 2 MB even though each item is well-formed.
        content = content[:MAX_RSS_BYTES]
        root = ElementTree.fromstring(content)
        entries = list(root.findall(".//item"))
        if not entries:
            entries = list(root.findall(".//{*}entry"))
        if not entries:
            # RSS 1.0/RDF feeds (for example Deutsche Welle) namespace their
            # ``item`` elements.  Match the local name so those high-quality
            # feeds are not silently treated as an empty source.
            entries = [
                element for element in root.iter()
                if str(element.tag).rsplit("}", 1)[-1].lower() in {"item", "entry"}
            ]
        results: list[RawNewsResult] = []
        feed_name = str(feed.get("source") or feed.get("name") or _source_from_url(final_url)).strip()[:80]
        feed_query = str(feed.get("query") or "RSS / Atom").strip()[:120]
        keyword_keys = [keyword.casefold() for keyword in keywords if keyword]
        for entry in entries:
            title = self._xml_value(entry, "title")
            summary = self._xml_value(entry, "description") or self._xml_value(entry, "summary") or self._xml_value(entry, "content")
            text = f"{title} {summary}".casefold()
            if keyword_keys and not any(keyword in text for keyword in keyword_keys):
                continue
            link = self._xml_link(entry)
            if not link:
                continue
            article_url = urljoin(final_url, link)
            entry_media = self._rss_entry_media(entry, final_url, article_url)
            if BeautifulSoup is not None and "<" in summary:
                summary = BeautifulSoup(summary, "html.parser").get_text(" ", strip=True)
            results.append(RawNewsResult(
                title=title,
                url=article_url,
                snippet=summary,
                source=feed_name,
                published_at=parse_datetime(
                    self._xml_value(entry, "pubDate")
                    or self._xml_value(entry, "published")
                    or self._xml_value(entry, "updated")
                    or self._xml_value(entry, "publishTime")
                    or self._xml_value(entry, "date")
                ),
                score=None,
                provider="rss",
                query=feed_query,
                media=entry_media,
            ))
        return results

    @staticmethod
    def _xml_value(element: ElementTree.Element, name: str) -> str:
        child = element.find(name)
        if child is None:
            child = element.find(f"{{*}}{name}")
        if child is None:
            return ""
        return " ".join("".join(child.itertext()).split())

    @staticmethod
    def _xml_link(element: ElementTree.Element) -> str:
        child = element.find("link")
        if child is None:
            child = element.find("{*}link")
        if child is None:
            return ""
        return str(child.get("href") or child.text or "").strip()

    @staticmethod
    def _rss_entry_media(entry: ElementTree.Element, base_url: str, article_url: str) -> list[dict[str, Any]]:
        candidates: list[dict[str, Any]] = []
        thumbnails: list[str] = []
        for node in entry.iter():
            local_name = str(node.tag).rsplit("}", 1)[-1].lower()
            attrs = node.attrib
            node_url = str(attrs.get("url") or attrs.get("href") or "").strip()
            mime_type = str(attrs.get("type") or "").lower()
            medium = str(attrs.get("medium") or "").lower()
            if local_name == "thumbnail" and node_url:
                thumbnails.append(node_url)
                candidates.append({
                    "kind": "image", "url": node_url, "mimeType": mime_type,
                    "width": attrs.get("width"), "height": attrs.get("height"),
                })
            elif local_name in {"content", "enclosure"} and node_url:
                kind = "video" if medium == "video" or mime_type.startswith("video/") else "image" if medium == "image" or mime_type.startswith("image/") else ""
                if kind:
                    candidates.append({
                        "kind": kind, "url": node_url, "mimeType": mime_type,
                        "thumbnailUrl": thumbnails[0] if thumbnails else "",
                        "width": attrs.get("width"), "height": attrs.get("height"),
                    })
            elif local_name == "link" and str(attrs.get("rel") or "").lower() == "enclosure" and node_url:
                kind = "video" if mime_type.startswith("video/") else "image" if mime_type.startswith("image/") else ""
                if kind:
                    candidates.append({"kind": kind, "url": node_url, "mimeType": mime_type})
            elif local_name == "videoid" and (node.text or "").strip():
                video_id = (node.text or "").strip()
                candidates.append({
                    "kind": "video",
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "provider": "youtube",
                    "videoId": video_id,
                    "thumbnailUrl": thumbnails[0] if thumbnails else "",
                })
        for field_name in ("description", "summary", "content"):
            child = entry.find(field_name)
            if child is None:
                child = entry.find(f"{{*}}{field_name}")
            if child is None:
                continue
            raw_html = "".join(child.itertext())
            if BeautifulSoup is not None and "<" in raw_html:
                fragment = BeautifulSoup(raw_html, "html.parser")
                first_image = fragment.find("img", src=True)
                if first_image:
                    candidates.append({"kind": "image", "url": first_image.get("src")})
                for anchor in fragment.find_all("a", href=True):
                    href = urljoin(base_url, str(anchor.get("href")))
                    if _video_reference(href):
                        candidates.append({"kind": "video", "url": href})
                for frame in fragment.find_all("iframe", src=True):
                    frame_url = urljoin(base_url, str(frame.get("src")))
                    if _video_reference(frame_url):
                        candidates.append({"kind": "video", "url": frame_url})
        if _video_reference(article_url):
            candidates.append({"kind": "video", "url": article_url, "thumbnailUrl": thumbnails[0] if thumbnails else ""})
        return normalize_news_media(candidates, base_url)

    def _fetch_page(self, url: str) -> PageMeta | None:
        current_url = url
        response = None
        for _ in range(4):
            if not _public_url_allowed(current_url):
                return None
            response = httpx.get(
                current_url,
                follow_redirects=False,
                timeout=self.page_timeout,
                headers={"User-Agent": "MaterialInsightBot/1.0 (+news aggregation)"},
                proxy=self.news_proxy,
                verify=self.news_ca_bundle,
                trust_env=self.news_proxy is None,
            )
            if not getattr(response, "is_redirect", False):
                break
            location = getattr(response, "headers", {}).get("location")
            if not location:
                return None
            current_url = urljoin(current_url, location)
        if response is None or getattr(response, "is_redirect", False):
            return None
        if not _public_url_allowed(str(getattr(response, "url", None) or current_url)):
            return None
        response.raise_for_status()
        if "text/html" not in response.headers.get("content-type", "").lower():
            return None
        html = response.text[:2_000_000]
        if BeautifulSoup is None:
            return PageMeta()
        soup = BeautifulSoup(html, "html.parser")
        title = ""
        for selector in (("meta", {"property": "og:title"}), ("meta", {"name": "title"})):
            node = soup.find(*selector)
            if node and node.get("content"):
                title = str(node["content"]).strip()
                break
        if not title and soup.title:
            title = soup.title.get_text(" ", strip=True)
        summary = ""
        description = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
        if description and description.get("content"):
            summary = str(description["content"]).strip()
        published_at = None
        for attrs in (
            {"property": "article:published_time"},
            {"property": "og:published_time"},
            {"name": "datePublished"},
            {"itemprop": "datePublished"},
        ):
            node = soup.find("meta", attrs=attrs)
            if node and node.get("content"):
                published_at = parse_datetime(node["content"])
                if published_at:
                    break
        if not published_at:
            node = soup.find("time", attrs={"datetime": True})
            if node:
                published_at = parse_datetime(node.get("datetime"))
        media_candidates: list[dict[str, Any]] = []
        image_nodes = (
            soup.find("meta", attrs={"property": "og:image"}),
            soup.find("meta", attrs={"property": "og:image:secure_url"}),
            soup.find("meta", attrs={"name": "twitter:image"}),
            soup.find("meta", attrs={"name": "twitter:image:src"}),
        )
        for node in image_nodes:
            if node and node.get("content"):
                media_candidates.append({"kind": "image", "url": node.get("content")})
        video_url = ""
        video_type = ""
        for attrs in ({"property": "og:video:secure_url"}, {"property": "og:video"}, {"property": "og:video:url"}):
            node = soup.find("meta", attrs=attrs)
            if node and node.get("content"):
                video_url = str(node.get("content"))
                break
        type_node = soup.find("meta", attrs={"property": "og:video:type"})
        if type_node and type_node.get("content"):
            video_type = str(type_node.get("content"))
        if video_url:
            media_candidates.append({"kind": "video", "url": video_url, "mimeType": video_type})
        for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
            try:
                payload = json.loads(script.string or script.get_text() or "null")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            stack = payload if isinstance(payload, list) else [payload]
            while stack:
                node = stack.pop()
                if not isinstance(node, dict):
                    continue
                graph = node.get("@graph")
                if isinstance(graph, list):
                    stack.extend(graph)
                node_type = node.get("@type")
                types = node_type if isinstance(node_type, list) else [node_type]
                if "VideoObject" not in types:
                    continue
                thumbnails_value = node.get("thumbnailUrl")
                thumbnail = thumbnails_value[0] if isinstance(thumbnails_value, list) and thumbnails_value else thumbnails_value
                media_candidates.append({
                    "kind": "video",
                    "url": node.get("contentUrl") or node.get("embedUrl") or "",
                    "thumbnailUrl": thumbnail or "",
                    "mimeType": node.get("encodingFormat") or "",
                    "width": node.get("width"),
                    "height": node.get("height"),
                })
        if _video_reference(url):
            media_candidates.append({"kind": "video", "url": url})
        return PageMeta(
            title=title,
            summary=summary,
            published_at=published_at,
            media=normalize_news_media(media_candidates, current_url),
        )


def _filter_items(items: list[dict[str, Any]], *, bbox: str | None, risk_level: str | None) -> list[dict[str, Any]]:
    filtered = items
    if risk_level:
        filtered = [item for item in filtered if item.get("riskLevel") == risk_level]
    if not bbox:
        return filtered
    try:
        min_lon, min_lat, max_lon, max_lat = [float(value.strip()) for value in bbox.split(",")]
    except (TypeError, ValueError):
        return filtered
    return [
        item for item in filtered
        if item.get("lon") is not None
        and item.get("lat") is not None
        and min_lon <= float(item["lon"]) <= max_lon
        and min_lat <= float(item["lat"]) <= max_lat
    ]


def _source_from_url(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _to_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


_DEFAULT_SERVICE: NewsSearchService | None = None


def get_news_service() -> NewsSearchService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = NewsSearchService()
    return _DEFAULT_SERVICE


def search_news(**kwargs: Any) -> dict[str, Any]:
    return get_news_service().search(**kwargs)
