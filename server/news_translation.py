"""On-demand news translation backed by Baidu's general translation API.

The browser never receives the Baidu credentials.  Requests are deliberately
small (a title and an already-normalized news summary), serialized to respect
the standard plan's QPS limit, and cached in the local event warehouse.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Callable

import httpx

try:
    from server.event_store import EventStore, get_event_store
except ImportError:  # pragma: no cover - supports direct script execution
    from event_store import EventStore, get_event_store


logger = logging.getLogger(__name__)

BAIDU_TRANSLATE_ENDPOINT = "https://fanyi-api.baidu.com/api/trans/vip/translate"
BAIDU_TRANSLATE_PROVIDER = "baidu-general-v1"
TARGET_LANGUAGE = "zh"
MAX_QUERY_CHARACTERS = 1_000
DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_MIN_INTERVAL_SECONDS = 1.0


class TranslationError(RuntimeError):
    """Base class for errors that can be presented safely by the API."""


class TranslationNotConfigured(TranslationError):
    """The required environment credentials are absent."""


class TranslationInputTooLong(TranslationError):
    """The standard Baidu plan cannot accept the submitted text."""

    def __init__(self, message: str = "标题和摘要合计不能超过 1000 个字符") -> None:
        super().__init__(message)


class TranslationRateLimited(TranslationError):
    """Baidu rejected the request because of QPS or quota limits."""


class TranslationUpstreamError(TranslationError):
    """The provider could not return a valid translation."""


def _env_float(name: str, default: float, minimum: float, maximum: float) -> float:
    try:
        return max(minimum, min(maximum, float(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


def _clean_text(value: Any) -> str:
    return str(value or "").replace("\x00", "").strip()


def is_likely_chinese(text: str) -> bool:
    """Return true for text that is already predominantly Han-script text."""
    value = _clean_text(text)
    han_count = len(re.findall(r"[\u3400-\u9fff]", value))
    if han_count < 2:
        return False
    non_han_letters = len(re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]", value))
    return han_count >= max(1, non_han_letters * 2)


def translation_cache_key(title: str, summary: str, target_language: str = TARGET_LANGUAGE) -> str:
    """Build a stable key that changes when the provider contract changes."""
    payload = {
        "provider": BAIDU_TRANSLATE_PROVIDER,
        "targetLanguage": str(target_language),
        "title": _clean_text(title),
        "summary": _clean_text(summary),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _split_translated_parts(
    rows: list[dict[str, Any]],
    *,
    title_present: bool,
    summary_present: bool,
) -> tuple[str, str]:
    parts = [_clean_text(row.get("dst")) for row in rows if isinstance(row, dict)]
    parts = [part for part in parts if part]
    if not parts:
        raise TranslationUpstreamError("百度翻译未返回译文")
    if not title_present:
        return "", "\n".join(parts).strip()
    if not summary_present:
        return parts[0], ""
    # Baidu returns one result per newline-separated segment for the general
    # endpoint.  A few compatible gateways collapse the response back into a
    # single string, so retain a newline if one was preserved in that form.
    if len(parts) >= 2:
        return parts[0], "\n".join(parts[1:]).strip()
    lines = [line.strip() for line in parts[0].splitlines() if line.strip()]
    if len(lines) >= 2:
        return lines[0], "\n".join(lines[1:]).strip()
    # The API normally takes the multi-line path above.  Keeping the complete
    # response in the title is safer than silently presenting the source
    # summary as if it had been translated when a non-standard gateway drops
    # the segment boundary.
    return parts[0], ""


class NewsTranslationService:
    def __init__(
        self,
        *,
        store: EventStore | None = None,
        request_fn: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        min_interval_seconds: float | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.store = store or get_event_store()
        self.request_fn = request_fn or httpx.post
        self.sleep_fn = sleep_fn
        self.monotonic_fn = monotonic_fn
        self.min_interval_seconds = (
            # The standard plan is QPS=1; an environment override may only
            # make the interval more conservative, never faster.
            _env_float("BAIDU_TRANSLATE_MIN_INTERVAL", DEFAULT_MIN_INTERVAL_SECONDS, 1.0, 10.0)
            if min_interval_seconds is None else max(0.0, float(min_interval_seconds))
        )
        self.timeout_seconds = (
            _env_float("BAIDU_TRANSLATE_TIMEOUT", DEFAULT_TIMEOUT_SECONDS, 1.0, 30.0)
            if timeout_seconds is None else max(1.0, min(30.0, float(timeout_seconds)))
        )
        self._request_lock = threading.Lock()
        self._last_request_started: float | None = None

    @staticmethod
    def _credentials() -> tuple[str, str] | None:
        app_id = str(os.getenv("BAIDU_TRANSLATE_APP_ID", "")).strip()
        secret = str(os.getenv("BAIDU_TRANSLATE_SECRET", "")).strip()
        if not app_id or not secret:
            return None
        return app_id, secret

    def status(self) -> dict[str, Any]:
        credentials = self._credentials()
        return {
            "configured": credentials is not None,
            "provider": BAIDU_TRANSLATE_PROVIDER,
            "targetLanguage": TARGET_LANGUAGE,
            "maxCharacters": MAX_QUERY_CHARACTERS,
            "qps": 1,
            "credentialSource": "environment" if credentials else "none",
        }

    def _wait_for_provider_slot(self) -> None:
        now = self.monotonic_fn()
        wait_seconds = 0.0 if self._last_request_started is None else self.min_interval_seconds - (now - self._last_request_started)
        if wait_seconds > 0:
            self.sleep_fn(wait_seconds)
        self._last_request_started = self.monotonic_fn()

    def _request_translation(self, title: str, summary: str) -> tuple[str, str, str | None]:
        credentials = self._credentials()
        if credentials is None:
            raise TranslationNotConfigured("百度翻译未配置，请设置 BAIDU_TRANSLATE_APP_ID 和 BAIDU_TRANSLATE_SECRET")
        app_id, secret = credentials
        # The general endpoint accepts newline-separated segments and returns
        # a matching trans_result entry for each segment.
        query = f"{title}\n{summary}" if title and summary else (title or summary)
        salt = secrets.token_hex(8)
        sign = hashlib.md5(f"{app_id}{query}{salt}{secret}".encode("utf-8")).hexdigest()
        data = {
            "q": query,
            "from": "auto",
            "to": TARGET_LANGUAGE,
            "appid": app_id,
            "salt": salt,
            "sign": sign,
        }
        try:
            response = self.request_fn(
                BAIDU_TRANSLATE_ENDPOINT,
                data=data,
                timeout=self.timeout_seconds,
                headers={"Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise TranslationUpstreamError("百度翻译请求超时，请稍后重试") from exc
        except httpx.HTTPError as exc:
            raise TranslationUpstreamError("百度翻译服务暂时不可用，请稍后重试") from exc
        except Exception as exc:  # pragma: no cover - defensive transport boundary
            raise TranslationUpstreamError("百度翻译服务暂时不可用，请稍后重试") from exc

        status_code = int(getattr(response, "status_code", 200) or 200)
        if status_code == 429:
            raise TranslationRateLimited("百度翻译访问频率或额度受限，请稍后重试")
        if status_code >= 500:
            raise TranslationUpstreamError("百度翻译服务暂时不可用，请稍后重试")
        try:
            payload = response.json()
        except Exception as exc:
            raise TranslationUpstreamError("百度翻译返回格式无效") from exc
        if not isinstance(payload, dict):
            raise TranslationUpstreamError("百度翻译返回格式无效")
        error_code = str(payload.get("error_code") or "").strip()
        if error_code:
            if error_code in {"54003", "54004", "54005", "58003", "59004"}:
                raise TranslationRateLimited("百度翻译访问频率或额度受限，请稍后重试")
            if error_code in {"59003"}:
                raise TranslationInputTooLong("百度翻译拒绝了当前文本长度")
            raise TranslationUpstreamError("百度翻译请求失败，请检查翻译配置")
        rows = payload.get("trans_result")
        if not isinstance(rows, list):
            raise TranslationUpstreamError("百度翻译未返回译文")
        translated_title, translated_summary = _split_translated_parts(
            rows,
            title_present=bool(title),
            summary_present=bool(summary),
        )
        source_language = _clean_text(payload.get("from")) or None
        return translated_title, translated_summary, source_language

    def translate(self, title: Any, summary: Any) -> dict[str, Any]:
        source_title = _clean_text(title)
        source_summary = _clean_text(summary)
        if not source_title and not source_summary:
            raise TranslationInputTooLong("标题和摘要不能同时为空")
        query_length = len(source_title) + (1 if source_title and source_summary else 0) + len(source_summary)
        if query_length > MAX_QUERY_CHARACTERS:
            raise TranslationInputTooLong()

        if is_likely_chinese(f"{source_title} {source_summary}"):
            return {
                "translatedTitle": source_title,
                "translatedSummary": source_summary,
                "sourceLanguage": "zh",
                "targetLanguage": TARGET_LANGUAGE,
                "provider": "local",
                "cacheHit": False,
                "alreadyTargetLanguage": True,
            }

        cache_key = translation_cache_key(source_title, source_summary)
        try:
            cached = self.store.load_news_translation(cache_key)
        except Exception as exc:  # pragma: no cover - filesystem dependent
            logger.warning("news translation cache read failed: %s", type(exc).__name__)
            cached = None
        if cached and cached.get("sourceTitle") == source_title and cached.get("sourceSummary") == source_summary:
            return {
                "translatedTitle": cached.get("translatedTitle", ""),
                "translatedSummary": cached.get("translatedSummary", ""),
                "sourceLanguage": cached.get("sourceLanguage"),
                "targetLanguage": cached.get("targetLanguage") or TARGET_LANGUAGE,
                "provider": cached.get("provider") or BAIDU_TRANSLATE_PROVIDER,
                "cacheHit": True,
            }

        with self._request_lock:
            # A second caller may have filled the cache while this request was
            # waiting for the serialized provider slot.
            try:
                cached = self.store.load_news_translation(cache_key)
            except Exception as exc:  # pragma: no cover - filesystem dependent
                logger.warning("news translation cache read failed: %s", type(exc).__name__)
                cached = None
            if cached and cached.get("sourceTitle") == source_title and cached.get("sourceSummary") == source_summary:
                return {
                    "translatedTitle": cached.get("translatedTitle", ""),
                    "translatedSummary": cached.get("translatedSummary", ""),
                    "sourceLanguage": cached.get("sourceLanguage"),
                    "targetLanguage": cached.get("targetLanguage") or TARGET_LANGUAGE,
                    "provider": cached.get("provider") or BAIDU_TRANSLATE_PROVIDER,
                    "cacheHit": True,
                }
            self._wait_for_provider_slot()
            translated_title, translated_summary, source_language = self._request_translation(source_title, source_summary)
            try:
                self.store.save_news_translation(
                    cache_key=cache_key,
                    source_title=source_title,
                    source_summary=source_summary,
                    translated_title=translated_title,
                    translated_summary=translated_summary,
                    source_language=source_language,
                    target_language=TARGET_LANGUAGE,
                    provider=BAIDU_TRANSLATE_PROVIDER,
                )
            except Exception as exc:  # pragma: no cover - filesystem dependent
                logger.warning("news translation cache write failed: %s", type(exc).__name__)
            return {
                "translatedTitle": translated_title,
                "translatedSummary": translated_summary,
                "sourceLanguage": source_language,
                "targetLanguage": TARGET_LANGUAGE,
                "provider": BAIDU_TRANSLATE_PROVIDER,
                "cacheHit": False,
            }


_SERVICE: NewsTranslationService | None = None
_SERVICE_LOCK = threading.Lock()


def get_news_translation_service() -> NewsTranslationService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = NewsTranslationService()
        return _SERVICE
