"""Trigger the existing report API after a datasource persists new rows."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from pydantic_settings import BaseSettings, SettingsConfigDict


logger = logging.getLogger(__name__)


class AutoReportSettings(BaseSettings):
    auto_report_enabled: bool = True
    report_app_base_url: str = "http://127.0.0.1:8765"
    report_trigger_timeout_seconds: float = 600

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def count_persisted_changes(
    results: Sequence[Mapping[str, Any]],
    *,
    count_fields: Sequence[str],
) -> int:
    """Sum positive MySQL row counts and ignore no-ops or failed branches."""

    total = 0
    for result in results:
        for field in count_fields:
            value = result.get(field, 0)
            if isinstance(value, bool):
                continue
            try:
                count = int(value)
            except (TypeError, ValueError):
                continue
            if count > 0:
                total += count
    return total


def _enabled(value: str | None) -> bool:
    return (value or "true").strip().lower() not in {"0", "false", "no", "off"}


def trigger_report_if_updated(
    *,
    source: str,
    results: Sequence[Mapping[str, Any]],
    count_fields: Sequence[str],
    environ: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Call the app's idempotent report endpoint when committed rows changed.

    This function never raises for callback/configuration failures. The datasource
    update has already committed at this point and remains successful even when
    automatic report generation is temporarily unavailable.
    """

    changed_rows = count_persisted_changes(results, count_fields=count_fields)
    if changed_rows == 0:
        return {
            "status": "skipped",
            "reason": "no_changes",
            "changed_rows": 0,
            "message": "数据源没有写入新数据，跳过自动简报",
        }

    if environ is None:
        settings = AutoReportSettings()
        enabled = settings.auto_report_enabled
        base_url = settings.report_app_base_url.rstrip("/")
        timeout = settings.report_trigger_timeout_seconds
    else:
        enabled = _enabled(environ.get("AUTO_REPORT_ENABLED"))
        base_url = environ.get("REPORT_APP_BASE_URL", "http://127.0.0.1:8765").rstrip("/")
        try:
            timeout = float(environ.get("REPORT_TRIGGER_TIMEOUT_SECONDS", "600"))
        except ValueError:
            timeout = -1

    if not enabled:
        return {
            "status": "disabled",
            "reason": "auto_report_disabled",
            "changed_rows": changed_rows,
            "message": "自动简报已通过配置关闭",
        }

    try:
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        url = f"{base_url}/api/reports/{quote(source, safe='')}/generate"
        request = Request(
            url,
            data=b"",
            method="POST",
            headers={"Accept": "application/json"},
        )
        open_request = urlopen if opener is None else opener
        with open_request(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("report API response must be a JSON object")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
        logger.exception("Automatic report callback failed source=%s", source)
        return {
            "status": "error",
            "reason": "report_callback_failed",
            "changed_rows": changed_rows,
            "message": str(exc),
        }

    return {
        "status": payload.get("status", "unknown"),
        "changed_rows": changed_rows,
        "report_id": payload.get("report_id"),
        "message": payload.get("message", "自动简报请求已完成"),
    }
