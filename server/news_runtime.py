"""Background news refresh with a fast last-known-good read path."""

from __future__ import annotations

import copy
import os
import socket
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from server.event_intelligence import infer_event_impacts
    from server.event_store import EventStore, get_event_store
    from server.news_service import DEFAULT_NEWS_DAYS, domain_allowed, search_news
    from server.news_word_cloud import build_news_word_cloud, empty_word_cloud
except ImportError:  # pragma: no cover
    from event_intelligence import infer_event_impacts
    from event_store import EventStore, get_event_store
    from news_service import DEFAULT_NEWS_DAYS, domain_allowed, search_news
    from news_word_cloud import build_news_word_cloud, empty_word_cloud


NEWS_PROVIDER_IDS = ("china_rss", "global_rss")


class NewsRuntime:
    def __init__(self, store: EventStore | None = None) -> None:
        self.store = store or get_event_store()
        self._refresh_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.refresh_minutes = max(2, min(60, int(os.getenv("NEWS_REFRESH_MINUTES", "10"))))

    def refresh(self, *, force: bool = False) -> dict[str, Any]:
        owner = f"{socket.gethostname()}:{os.getpid()}"
        if not self._refresh_lock.acquire(blocking=False):
            return {"status": "already_running"}
        if not self.store.acquire_lock("news:default", owner, ttl_seconds=300):
            self._refresh_lock.release()
            return {"status": "locked"}
        try:
            providers = list(NEWS_PROVIDER_IDS)
            payload = search_news(commodity="all", days=DEFAULT_NEWS_DAYS, limit=200, provider_ids=providers)
            items = list(payload.get("items") or [])
            # A reachable source returning zero candidates is still a
            # successful probe. Record this before the snapshot branch so an
            # empty feed cannot be mistaken for a transport failure.
            for run in payload.get("providerRuns") or payload.get("providerState", {}).get("runs") or []:
                source_id = str(run.get("providerId") or run.get("provider") or run.get("id") or "").strip()
                if not source_id:
                    continue
                candidates = int(run.get("candidateCount") or run.get("rawCount") or run.get("resultCount") or 0)
                accepted = int(run.get("acceptedCount") or run.get("resultCount") or 0)
                status = str(run.get("status") or "").lower()
                if status in {"ok", "success", "available", "completed", "empty"} or candidates > 0:
                    self.store.record_source_success(source_id, latency_ms=int(run.get("latencyMs") or 0), candidate_count=candidates, accepted_count=accepted, route=str(run.get("route") or "configured"))
                elif status in {"error", "degraded", "circuit_open", "quota"}:
                    self.store.record_source_failure(source_id, latency_ms=int(run.get("latencyMs") or 0), route=str(run.get("route") or "configured"), error=str(run.get("reason") or run.get("error") or "provider failed"))
            if items:
                for item in items:
                    item["impactHints"] = infer_event_impacts({
                        "title": item.get("title"), "summary": item.get("summary") or item.get("subtitle"),
                        "country": (item.get("geoRef") or {}).get("country"),
                    })[:5]
                payload["items"] = items
                payload["collectionMode"] = "background"
                self.store.save_news_snapshot(payload)
            return {"status": "refreshed" if items else "empty", "count": len(items)}
        except Exception as exc:
            self.store.record_source_failure("news_collection", latency_ms=0, route="configured", error=exc)
            return {"status": "failed", "errorType": type(exc).__name__}
        finally:
            self.store.release_lock("news:default", owner)
            self._refresh_lock.release()

    def trigger_refresh(self, *, force: bool = False) -> bool:
        if self._thread and self._thread.is_alive():
            return False
        self._thread = threading.Thread(target=self.refresh, kwargs={"force": force}, name="news-background-refresh", daemon=True)
        self._thread.start()
        return True

    def read(self, *, days: int = DEFAULT_NEWS_DAYS, limit: int = 120) -> dict[str, Any]:
        payload, last_success = self.store.load_news_snapshot()
        if payload is None:
            self.trigger_refresh()
            return {
                "status": "warming", "provider": "persistent-cache", "degraded": True,
                "warnings": ["资讯仓库正在首次采集；完成后将自动显示"], "items": [],
                "totalCount": 0, "clusterCount": 0, "locatedCount": 0,
                "wordCloud": empty_word_cloud(),
                "locatedClusterCount": 0, "unlocatedCount": 0,
                "providerState": {"selected": "persistent-cache", "servedFromCache": False, "lastSuccessAt": None, "freshness": "no_history", "runs": self.store.source_health()},
                "providerRuns": self.store.source_health(),
            }
        result = copy.deepcopy(payload)
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, min(365, int(days))))
        kept = []
        for item in result.get("items") or []:
            if not domain_allowed(str(item.get("url") or item.get("sourceUrl") or "")):
                continue
            raw_date = item.get("publishedAt") or item.get("period")
            try:
                parsed = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                if parsed < cutoff:
                    continue
            except (TypeError, ValueError):
                pass
            kept.append(item)
        result["items"] = kept[:max(1, min(200, int(limit)))]
        result["wordCloud"] = build_news_word_cloud(result["items"])
        result["totalCount"] = sum(int(item.get("articleCount") or 1) for item in result["items"])
        result["clusterCount"] = len(result["items"])
        result["locatedCount"] = sum(int(item.get("articleCount") or 1) for item in result["items"] if item.get("lon") is not None and item.get("lat") is not None)
        result["locatedClusterCount"] = sum(1 for item in result["items"] if item.get("lon") is not None and item.get("lat") is not None)
        result["unlocatedCount"] = max(0, result["totalCount"] - result["locatedCount"])
        generated = datetime.fromisoformat(last_success.replace("Z", "+00:00")) if last_success else None
        age_minutes = (datetime.now(timezone.utc) - generated).total_seconds() / 60 if generated else None
        stale = age_minutes is None or age_minutes > self.refresh_minutes * 2
        configured_runs = result.get("providerState", {}).get("runs") or []
        configured_ids = [str(row.get("providerId") or row.get("provider") or "") for row in configured_runs if row.get("providerId") or row.get("provider")]
        # Include the optional enrichment sources in diagnostics even when a
        # previous circuit caused this snapshot to be refreshed by core RSS
        # only.  Their failure must be visible, but must not make a fresh core
        # snapshot appear to have been served from cache.
        provider_ids = list(dict.fromkeys([*configured_ids, *NEWS_PROVIDER_IDS]))
        runs = self.store.source_health(provider_ids)
        failed = [row for row in runs if row.get("status") in {"degraded", "circuit_open"}]
        core_failed = [row for row in failed if row.get("sourceId") in NEWS_PROVIDER_IDS[:3]]
        served_from_cache = bool(stale or core_failed)
        provider_state = dict(result.get("providerState") or {})
        provider_state.update({
            "selected": "persistent-cache", "servedFromCache": served_from_cache, "lastSuccessAt": last_success,
            "freshness": "stale" if stale else "fresh", "candidateCount": sum(int(row.get("candidateCount") or 0) for row in runs),
            "acceptedCount": sum(int(row.get("acceptedCount") or 0) for row in runs), "runs": runs,
            "failureSummary": [{"sourceId": row["sourceId"], "errorType": row.get("errorType"), "message": row.get("errorSummary")} for row in failed],
        })
        result["providerState"] = provider_state
        result["providerRuns"] = runs
        result["provider"] = "persistent-cache"
        result["servedFromCache"] = served_from_cache
        result["lastSuccessAt"] = last_success
        result["degraded"] = bool(failed) or stale
        result["status"] = "cached" if stale else "degraded" if failed else "available"
        if stale:
            self.trigger_refresh()
        return result


_RUNTIME: NewsRuntime | None = None
_LOCK = threading.Lock()


def get_news_runtime() -> NewsRuntime:
    global _RUNTIME
    with _LOCK:
        if _RUNTIME is None:
            _RUNTIME = NewsRuntime()
        return _RUNTIME
