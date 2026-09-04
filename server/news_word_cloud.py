"""Deterministic bilingual keyword aggregation for the news layer.

The news API stores clustered articles.  This module expands those clusters
only for analysis, de-duplicates syndicated copies, and returns the cluster
IDs that contain each keyword so the UI can filter without re-tokenizing text.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

try:  # The production/server requirements include jieba; local smoke tests may not.
    import jieba
except ImportError:  # pragma: no cover - exercised only by minimal installs
    jieba = None


MAX_WORD_CLOUD_TERMS = 40
LOGGER = logging.getLogger(__name__)
_STANDARD_STOPWORD_FILENAMES = ("zh.txt", "en.txt")
_COUNTRY_STOPWORD_FILENAMES = ("countries_zh.txt", "countries_en.txt")

# A small embedded safety net keeps the API useful if a user copies only the
# executable and not its optional resource directory.  The complete ISO
# 3166-1 snapshot is loaded from the bundled files below during normal runs.
_COUNTRY_REGION_FALLBACK = frozenset({
    "中国", "美国", "俄罗斯", "英国", "法国", "德国", "日本", "韩国", "朝鲜", "印度", "伊朗", "伊拉克", "以色列",
    "土耳其", "乌克兰", "台湾", "香港", "澳门",
    "china", "united states", "united states of america", "usa", "u.s.", "us", "united kingdom", "uk",
    "great britain", "britain", "russia", "russian federation", "france", "germany", "japan", "south korea",
    "republic of korea", "korea", "north korea", "india", "iran", "iraq", "israel", "turkey", "ukraine",
    "taiwan", "hong kong", "hong kong sar china", "macao", "macao sar china",
})


def _default_stopword_resource_dir() -> Path:
    """Resolve source and frozen-desktop resource layouts."""

    configured = resource_root() / "server" / "resources" / "stopwords"
    bundled = Path(__file__).resolve().parent / "resources" / "stopwords"
    required = _STANDARD_STOPWORD_FILENAMES + _COUNTRY_STOPWORD_FILENAMES
    if all((configured / filename).is_file() for filename in required):
        return configured
    if all((bundled / filename).is_file() for filename in required):
        return bundled
    if all((configured / filename).is_file() for filename in _STANDARD_STOPWORD_FILENAMES):
        return configured
    return bundled


_STOPWORD_RESOURCE_DIR = _default_stopword_resource_dir()

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:['’-][A-Za-z0-9]+)*")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)

# Keep a small built-in fallback so a missing/corrupt packaged resource never
# makes the news endpoint unavailable.  The normal path augments this set with
# the versioned MIT word-list snapshots in server/resources/stopwords.
_CORE_STOPWORDS = frozenset({
    # Chinese function words and news boilerplate.
    "的", "了", "在", "和", "与", "及", "等", "将", "为", "从", "对", "中", "是", "有", "被", "并",
    "其", "这", "那", "一个", "一种", "以及", "由于", "通过", "关于", "表示", "称", "指出", "认为", "相关",
    "目前", "今日", "近日", "日前", "最新", "消息", "资讯", "新闻", "报道", "记者", "发布", "此前", "同时",
    "已经", "可以", "可能", "正在", "进行", "其中", "来自", "当地", "各地", "方面", "据悉", "显示", "文号",
    # English function words and common wire-copy boilerplate.
    "a", "an", "the", "and", "or", "but", "if", "for", "from", "to", "of", "in", "on", "at", "by", "with",
    "as", "is", "are", "was", "were", "be", "been", "being", "this", "that", "these", "those", "it", "its",
    "their", "they", "them", "we", "our", "you", "your", "about", "into", "over", "after", "before", "than",
    "said", "says", "according", "report", "reports", "reported", "news", "today", "latest", "update", "updates",
})

# The upstream bilingual lists intentionally contain mostly grammatical words.
# News headlines still produce a second layer of high-frequency, low-signal
# vocabulary (wire-service names, dates, generic roles, and article framing).
# Keep this layer in code so it remains available when a desktop build is run
# without its external list snapshots.  Proper names and business terms are
# deliberately omitted here; ``PROTECTED_TERMS`` is applied after both lists.
_NEWS_NOISE_STOPWORDS = frozenset({
    # Chinese source names and editorial framing.
    "日电", "日本电", "中新网", "中新社", "中国新闻网", "环球网", "央视", "新华社", "路透社", "美联社",
    "彭博社", "本报", "本台", "外媒", "据报道", "报道称", "消息人士", "知情人士", "分析人士", "专家",
    "当地时间", "当前", "时间", "发展", "合作", "组织", "国家", "国际", "国内", "情况", "问题", "工作",
    "行动", "事件", "声明", "方面", "期间", "随后", "之后", "目前", "此前", "同时", "此外", "因此",
    "相关", "此次", "该", "各", "一名", "多名", "据悉", "显示", "透露", "介绍", "公布", "成为",
    "发生", "进行", "继续", "持续", "进一步", "包括", "以及", "通过", "由于", "对于", "其中", "可能", "已经",
    "发布会", "正式", "举行", "推进", "不断", "成功", "完成", "实现", "回答", "实施", "宣布", "开展", "总统", "提问",
    "总理", "部长", "官员", "负责人", "发言人", "企业", "综合", "网站", "近期",
    "推动", "造成", "引发",
    # English source/editorial framing and generic actors.
    "president", "presidential", "government", "governments", "official", "officials", "minister", "ministers", "ceo",
    "department", "departments", "agency", "agencies", "authority", "authorities", "people", "person", "persons",
    "house", "secretary",
    "country", "countries", "state", "states", "foreign", "international", "global", "world", "region", "regions",
    "regional", "local", "area", "areas", "situation", "issue", "issues", "case", "cases", "event", "events",
    "statement", "statements", "announcement", "announcements", "source", "sources", "story", "stories",
    "according", "reported", "reporting", "news", "latest", "update", "updates", "view", "people", "including",
    # Calendar, ordinal, and common headline filler.
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
    "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "year", "years",
    "month", "months", "week", "weeks", "day", "days", "yesterday", "tomorrow", "monthly", "annual", "annually",
    "weekly", "quarterly", "first", "second", "third",
    "fourth", "fifth", "more", "less", "many", "much", "new", "newly", "recent", "recently", "following",
    "since", "will", "would", "could", "might", "must", "also", "still", "already", "just", "now", "time",
    "continue", "continues", "continued", "summary", "summaries", "version", "versions", "hold", "holds", "levels",
    "level", "mark", "marks", "meeting", "meetings",
    # Identifiers and attack wording commonly copied from feeds rather than
    # describing the topic itself.
    "attack", "attacks", "cve", "cves", "http", "https", "www", "com",
})

# Generic stopword lists can contain words that are meaningful in this
# dashboard's commodity and logistics domain.  Keep these terms even when an
# upstream list includes them.
PROTECTED_TERMS = frozenset({
    "市场", "供应", "供应链", "贸易", "价格", "物流", "港口", "航运", "运输", "库存", "产量", "进口", "出口",
    "原油", "大豆", "玉米", "铁矿石", "天然气",
    "market", "supply", "supplychain", "trade", "price", "logistics", "port", "shipping", "transport",
    "inventory", "stock", "production", "import", "export", "crude", "oil", "soybean", "corn", "iron", "ore", "gas",
})


def _normalize_stopword(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "").strip()).casefold()


def _read_stopword_file(path: Path) -> set[str]:
    words: set[str] = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        value = _normalize_stopword(line.strip())
        if value and not value.startswith("#"):
            words.add(value)
    return words


def _load_stopwords(resource_dir: Path = _STOPWORD_RESOURCE_DIR) -> frozenset[str]:
    """Load versioned bilingual lists, falling back safely when unavailable."""

    standard_paths = tuple(resource_dir / filename for filename in _STANDARD_STOPWORD_FILENAMES)
    country_paths = tuple(resource_dir / filename for filename in _COUNTRY_STOPWORD_FILENAMES)
    try:
        loaded = set(_CORE_STOPWORDS) | set(_NEWS_NOISE_STOPWORDS) | set(_COUNTRY_REGION_FALLBACK)
        for path in standard_paths:
            loaded.update(_read_stopword_file(path))
    except (OSError, UnicodeError) as error:
        LOGGER.warning("news word-cloud stopword resources unavailable; using built-in fallback: %s", error)
        loaded = set(_CORE_STOPWORDS) | set(_NEWS_NOISE_STOPWORDS) | set(_COUNTRY_REGION_FALLBACK)
    for path in country_paths:
        try:
            loaded.update(_read_stopword_file(path))
        except (OSError, UnicodeError) as error:
            LOGGER.warning("news word-cloud country stopword resource unavailable; using fallback names: %s", error)
    return frozenset(loaded - PROTECTED_TERMS)


STOPWORDS = _load_stopwords()


def _load_country_region_names(resource_dir: Path = _STOPWORD_RESOURCE_DIR) -> frozenset[str]:
    """Load canonical country/area names for phrase-aware token masking."""

    names = set(_COUNTRY_REGION_FALLBACK)
    for filename in _COUNTRY_STOPWORD_FILENAMES:
        try:
            names.update(_read_stopword_file(resource_dir / filename))
        except (OSError, UnicodeError):
            # ``_load_stopwords`` already emits the user-facing warning.  The
            # phrase matcher can safely operate with the embedded fallback.
            continue
    return frozenset(names)


COUNTRY_REGION_NAMES = _load_country_region_names()


def _country_phrase_pattern(names: Iterable[str]) -> re.Pattern[str] | None:
    phrases = {
        str(name).strip()
        for name in names
        if str(name).strip() and any(character.isspace() for character in str(name))
    }
    if not phrases:
        return None
    # Longest-first prevents a short alias from consuming the start of a
    # longer country name such as ``United States of America``.
    alternatives = "|".join(re.escape(value) for value in sorted(phrases, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z])(?:{alternatives})(?![A-Za-z])", re.IGNORECASE)


_COUNTRY_REGION_PHRASE_RE = _country_phrase_pattern(COUNTRY_REGION_NAMES)


def empty_word_cloud() -> dict[str, Any]:
    """Return the stable empty API shape used by degraded responses."""

    return {"status": "empty", "documentCount": 0, "terms": []}


def _text(value: Any) -> str:
    return str(value or "").strip()


def news_item_id(item: dict[str, Any]) -> str:
    """Mirror the frontend card key for cluster-to-term associations."""

    explicit = item.get("id") or item.get("url") or item.get("sourceUrl")
    if explicit:
        return str(explicit)
    title = _text(item.get("title") or item.get("name"))
    summary = _text(item.get("summary") or item.get("subtitle"))
    return f"{title}\x00{summary}"


def canonical_news_url(value: Any) -> str:
    """Normalize article URLs enough to collapse tracking/syndicated copies."""

    raw = _text(value)
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return ""
    host = parsed.hostname.casefold().removeprefix("www.")
    try:
        parsed_port = parsed.port
    except ValueError:
        return ""
    netloc = host
    if parsed_port and parsed_port not in {80, 443}:
        netloc = f"{host}:{parsed_port}"
    query = [(key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
             if not key.casefold().startswith("utm_") and key.casefold() not in {"fbclid", "gclid", "ref", "ref_src"}]
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit((parsed.scheme.casefold(), netloc, path, urlencode(sorted(query)), ""))


def _normalize_token(value: Any) -> str:
    token = unicodedata.normalize("NFKC", _text(value)).casefold().strip("_-'’")
    # English feeds frequently append possessive ``'s`` to otherwise generic
    # nouns (for example, ``agency's``).  Collapse that suffix before the
    # stopword check so it cannot bypass the curated newsroom vocabulary.
    if token.endswith(("'s", "’s")):
        token = token[:-2]
    return token.strip("_-'’")


def _is_valid_token(token: str) -> bool:
    if not token or token in STOPWORDS or any(character.isspace() for character in token):
        return False
    if token.isdigit() or len(token) < 2:
        return False
    if _CJK_RE.fullmatch(token):
        return len(token) >= 2
    if not _LATIN_RE.fullmatch(token):
        return False
    # Keep meaningful alphanumeric terms such as COP28, but remove one-letter
    # fragments and two-letter connective abbreviations.
    letters = re.sub(r"[^a-z]", "", token)
    return len(letters) >= 3 or (len(token) >= 3 and any(character.isdigit() for character in token))


def _fallback_cjk_tokens(value: str) -> Iterable[str]:
    """Small deterministic fallback for minimal development environments."""

    for segment in _CJK_RE.findall(value):
        if len(segment) <= 2:
            yield segment
            continue
        # Pairing is only a fallback; production uses jieba's dictionary.
        for index in range(0, len(segment) - 1, 2):
            yield segment[index:index + 2]


def tokenize_news_text(value: Any) -> set[str]:
    """Return normalized bilingual tokens from one title/summary document."""

    text = _URL_RE.sub(" ", unicodedata.normalize("NFKC", _text(value)))
    if _COUNTRY_REGION_PHRASE_RE is not None:
        text = _COUNTRY_REGION_PHRASE_RE.sub(" ", text)
    if not text:
        return set()
    tokens: list[str] = []
    if jieba is not None:
        tokens.extend(jieba.lcut(text, cut_all=False))
    else:  # pragma: no cover - only used when requirements are not installed
        tokens.extend(_fallback_cjk_tokens(text))
    tokens.extend(_LATIN_RE.findall(text))
    result: set[str] = set()
    for raw in tokens:
        token = _normalize_token(raw)
        if _is_valid_token(token):
            result.add(token)
    return result


def _cluster_documents(item: dict[str, Any]) -> list[dict[str, Any]]:
    members = item.get("members")
    if isinstance(members, list) and members:
        return [member for member in members if isinstance(member, dict)] or [item]
    return [item]


def _document_key(document: dict[str, Any]) -> str:
    url = canonical_news_url(document.get("url") or document.get("sourceUrl"))
    if url:
        return f"url:{url}"
    title = _normalize_token(document.get("title") or document.get("name"))
    summary = _normalize_token(document.get("summary") or document.get("subtitle"))
    return f"text:{title}\x00{summary}"


def _document_text(document: dict[str, Any]) -> str:
    title = _text(document.get("title") or document.get("name"))
    summary = _text(document.get("summary") or document.get("subtitle"))
    return f"{title} {summary}".strip()


def build_news_word_cloud(items: Iterable[dict[str, Any]] | None, *, max_terms: int = MAX_WORD_CLOUD_TERMS) -> dict[str, Any]:
    """Build a compact word-cloud payload for clustered news items.

    Counts are document frequencies: a token contributes at most once per
    de-duplicated article. ``itemIds`` retain the visible cluster associations,
    while ``articleIds`` let clients that expand clusters filter exact reports.
    """

    rows = [item for item in (items or []) if isinstance(item, dict)]
    if not rows:
        return empty_word_cloud()
    try:
        limit = max(1, min(MAX_WORD_CLOUD_TERMS, int(max_terms)))
    except (TypeError, ValueError):
        limit = MAX_WORD_CLOUD_TERMS

    counts: defaultdict[str, int] = defaultdict(int)
    term_clusters: defaultdict[str, set[str]] = defaultdict(set)
    term_articles: defaultdict[str, set[str]] = defaultdict(set)
    seen_documents: set[str] = set()
    document_count = 0
    for item in rows:
        cluster_id = news_item_id(item)
        for document in _cluster_documents(item):
            document_key = _document_key(document)
            if document_key in seen_documents:
                continue
            seen_documents.add(document_key)
            document_count += 1
            article_id = news_item_id(document)
            tokens = tokenize_news_text(_document_text(document))
            for token in tokens:
                counts[token] += 1
                term_clusters[token].add(cluster_id)
                term_articles[token].add(article_id)

    ordered = sorted(counts, key=lambda token: (-counts[token], token.casefold(), token))[:limit]
    status = "available" if ordered else "no_terms"
    return {
        "status": status,
        "documentCount": document_count,
        "terms": [
            {
                "text": token,
                "count": counts[token],
                "itemIds": sorted(term_clusters[token]),
                "articleIds": sorted(term_articles[token]),
            }
            for token in ordered
        ],
    }


__all__ = [
    "MAX_WORD_CLOUD_TERMS",
    "COUNTRY_REGION_NAMES",
    "build_news_word_cloud",
    "canonical_news_url",
    "empty_word_cloud",
    "news_item_id",
    "tokenize_news_text",
]
