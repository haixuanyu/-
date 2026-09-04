"""Persistent event, source-health and last-known-good news storage."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


SOURCE_FRESHNESS_SECONDS = {
    "gdacs": 600, "usgs_earthquake": 600, "nws_alerts": 600, "firms": 600,
    "marad": 7200, "ofac": 7200, "ucdp": 7200, "reliefweb": 1800,
    "china_rss": 1800, "global_rss": 1800, "bing_news": 1800,
    "ddgs": 1800, "gdelt": 1800, "news_collection": 1800,
}

# Translations are content-addressed and intentionally retained across news
# refreshes.  Keep a generous but bounded local index so a long-running
# desktop installation cannot grow without limit.
NEWS_TRANSLATION_CACHE_LIMIT = 10_000
NEWS_ANALYSIS_CACHE_LIMIT = 100


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.astimezone(timezone.utc).isoformat()


class EventStore:
    """Small WAL-backed warehouse that remains available when MySQL is down."""

    def __init__(self, path: str | Path | None = None) -> None:
        configured = path or os.getenv("EVENT_STORE_PATH")
        self.path = Path(configured) if configured else Path(__file__).resolve().parent.parent / "tmp" / "event_intelligence.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._fts_available = False
        self._ensure_schema()

    @contextmanager
    def connect(self):
        # WAL readers do not need to wait for an ingestion transaction.  Do
        # not renegotiate journal_mode on every short-lived read connection:
        # that pragma itself can contend with BEGIN IMMEDIATE writers and
        # make the API-level 1.5s fallback fire even though the data is local.
        connection = sqlite3.connect(self.path, timeout=1, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=1000")
        try:
            yield connection
        finally:
            connection.close()

    def _ensure_schema(self) -> None:
        with self._lock, self.connect() as db:
            # Set WAL once during schema setup.  Re-running this pragma for
            # every API read turns an otherwise non-blocking WAL reader into
            # a writer-lock participant.
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS event_records (
                    event_id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
                    external_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    source_version TEXT,
                    title TEXT NOT NULL, summary TEXT, starts_at TEXT,
                    ends_at TEXT, published_at TEXT, severity TEXT,
                    source_quality REAL NOT NULL, country TEXT, iso3 TEXT,
                    longitude REAL, latitude REAL, source_url TEXT,
                    content_hash TEXT NOT NULL, raw_payload TEXT NOT NULL,
                    fetched_at TEXT NOT NULL, first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                    UNIQUE(source_id, external_id)
                );
                CREATE INDEX IF NOT EXISTS idx_event_time ON event_records(published_at DESC);
                CREATE INDEX IF NOT EXISTS idx_event_source ON event_records(source_id, published_at DESC);
                CREATE INDEX IF NOT EXISTS idx_event_type ON event_records(event_type, published_at DESC);
                CREATE TABLE IF NOT EXISTS event_revisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, previous_hash TEXT,
                    content_hash TEXT NOT NULL, raw_payload TEXT NOT NULL,
                    revised_at TEXT NOT NULL,
                    UNIQUE(event_id, content_hash)
                );
                CREATE TABLE IF NOT EXISTS source_health (
                    source_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'never',
                    last_attempt_at TEXT, last_success_at TEXT, latency_ms INTEGER,
                    candidate_count INTEGER NOT NULL DEFAULT 0,
                    accepted_count INTEGER NOT NULL DEFAULT 0,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    circuit_open_until TEXT, route TEXT, error_type TEXT,
                    error_summary TEXT, freshness TEXT NOT NULL DEFAULT 'no_history'
                );
                CREATE TABLE IF NOT EXISTS news_snapshots (
                    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL,
                    generated_at TEXT NOT NULL, last_success_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS news_translations (
                    cache_key TEXT PRIMARY KEY,
                    source_title TEXT NOT NULL,
                    source_summary TEXT NOT NULL,
                    translated_title TEXT NOT NULL,
                    translated_summary TEXT NOT NULL,
                    source_language TEXT,
                    target_language TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_accessed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_news_translations_access
                    ON news_translations(last_accessed_at);
                CREATE TABLE IF NOT EXISTS news_analyses (
                    cache_key TEXT PRIMARY KEY,
                    model TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    document_count INTEGER NOT NULL,
                    analysis TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    last_accessed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_news_analyses_access
                    ON news_analyses(last_accessed_at);
                CREATE TABLE IF NOT EXISTS ingestion_locks (
                    lock_name TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at TEXT NOT NULL
                );
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(event_records)").fetchall()}
            if "source_version" not in columns:
                db.execute("ALTER TABLE event_records ADD COLUMN source_version TEXT")
            try:
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS event_text_fts USING fts5(event_id UNINDEXED, title, summary, country, iso3, tokenize='unicode61')")
                event_count = int(db.execute("SELECT COUNT(*) FROM event_records").fetchone()[0])
                fts_count = int(db.execute("SELECT COUNT(*) FROM event_text_fts").fetchone()[0])
                if event_count != fts_count:
                    db.execute("DELETE FROM event_text_fts")
                    db.execute("INSERT INTO event_text_fts(event_id,title,summary,country,iso3) SELECT event_id,title,COALESCE(summary,''),COALESCE(country,''),COALESCE(iso3,'') FROM event_records")
                self._fts_available = True
            except sqlite3.OperationalError:
                # Some embedded SQLite builds omit FTS5. The indexed query
                # path below falls back to bounded LIKE matching in that case.
                self._fts_available = False

    @staticmethod
    def event_identity(source_id: str, external_id: str) -> str:
        return hashlib.sha256(f"{source_id}:{external_id}".encode("utf-8")).hexdigest()[:32]

    def upsert_events(self, events: Iterable[dict[str, Any]]) -> dict[str, int]:
        accepted = revisions = unchanged = 0
        now = iso(utc_now())
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for event in events:
                    source_id = str(event["sourceId"])
                    external_id = str(event["externalId"])
                    event_id = str(event.get("eventId") or self.event_identity(source_id, external_id))
                    raw = event.get("rawPayload", event)
                    raw_json = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
                    content_hash = str(event.get("contentHash") or hashlib.sha256(raw_json.encode("utf-8")).hexdigest())
                    existing = db.execute("SELECT content_hash, revision FROM event_records WHERE event_id=?", (event_id,)).fetchone()
                    if existing and existing["content_hash"] == content_hash:
                        db.execute("UPDATE event_records SET last_seen_at=?, fetched_at=? WHERE event_id=?", (now, iso(event.get("fetchedAt")) or now, event_id))
                        unchanged += 1
                        continue
                    revision = int(existing["revision"] if existing else 0) + 1
                    db.execute(
                        "INSERT OR IGNORE INTO event_revisions(event_id,revision,previous_hash,content_hash,raw_payload,revised_at) VALUES(?,?,?,?,?,?)",
                        (event_id, revision, existing["content_hash"] if existing else None, content_hash, raw_json, now),
                    )
                    if existing:
                        revisions += 1
                    values = (
                        event_id, source_id, external_id, str(event.get("eventType") or "news"), str(event.get("sourceVersion") or "v1"),
                        str(event.get("title") or "未命名事件"), str(event.get("summary") or ""),
                        iso(event.get("startsAt")), iso(event.get("endsAt")), iso(event.get("publishedAt")),
                        str(event.get("severity") or "unknown"), float(event.get("sourceQuality") or 0.65),
                        event.get("country"), event.get("iso3"), event.get("longitude"), event.get("latitude"),
                        event.get("sourceUrl"), content_hash, raw_json, iso(event.get("fetchedAt")) or now,
                        now, now, revision,
                    )
                    db.execute(
                        """INSERT INTO event_records(event_id,source_id,external_id,event_type,source_version,title,summary,starts_at,ends_at,published_at,severity,source_quality,country,iso3,longitude,latitude,source_url,content_hash,raw_payload,fetched_at,first_seen_at,last_seen_at,revision)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(event_id) DO UPDATE SET event_type=excluded.event_type,source_version=excluded.source_version,title=excluded.title,summary=excluded.summary,starts_at=excluded.starts_at,ends_at=excluded.ends_at,published_at=excluded.published_at,severity=excluded.severity,source_quality=excluded.source_quality,country=excluded.country,iso3=excluded.iso3,longitude=excluded.longitude,latitude=excluded.latitude,source_url=excluded.source_url,content_hash=excluded.content_hash,raw_payload=excluded.raw_payload,fetched_at=excluded.fetched_at,last_seen_at=excluded.last_seen_at,revision=excluded.revision""",
                        values,
                    )
                    if self._fts_available:
                        db.execute("DELETE FROM event_text_fts WHERE event_id=?", (event_id,))
                        db.execute(
                            "INSERT INTO event_text_fts(event_id,title,summary,country,iso3) VALUES(?,?,?,?,?)",
                            (event_id, str(event.get("title") or "未命名事件"), str(event.get("summary") or ""), str(event.get("country") or ""), str(event.get("iso3") or "")),
                        )
                    accepted += 1
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        return {"accepted": accepted, "revisions": revisions, "unchanged": unchanged}

    def list_events(self, *, start: str | None = None, end: str | None = None, source_ids: list[str] | None = None, event_types: list[str] | None = None, region: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        clauses, params = [], []
        if start:
            clauses.append("COALESCE(published_at, starts_at, fetched_at) >= ?")
            params.append(start)
        if end:
            clauses.append("COALESCE(published_at, starts_at, fetched_at) <= ?")
            params.append(end)
        if source_ids:
            clauses.append(f"source_id IN ({','.join('?' for _ in source_ids)})")
            params.extend(source_ids)
        if event_types:
            clauses.append(f"event_type IN ({','.join('?' for _ in event_types)})")
            params.extend(event_types)
        if region and str(region).strip():
            region_value = f"%{str(region).strip()}%"
            clauses.append("(country LIKE ? OR iso3 LIKE ? OR title LIKE ? OR summary LIKE ?)")
            params.extend([region_value, region_value, region_value, region_value])
        sql = "SELECT * FROM event_records" + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY COALESCE(published_at, starts_at, fetched_at) DESC LIMIT ?"
        params.append(max(1, min(5000, int(limit))))
        with self.connect() as db:
            rows = db.execute(sql, params).fetchall()
        return [self._event_payload(row) for row in rows]

    def list_events_for_windows(
        self,
        windows: Iterable[tuple[str, str]],
        *,
        search_terms: Iterable[str] | None = None,
        source_ids: list[str] | None = None,
        event_types: list[str] | None = None,
        region: str | None = None,
        limit: int = 5000,
        per_source_limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Read evidence candidates from a union of historical time windows.

        A plain ``ORDER BY ... LIMIT`` query is not suitable for attribution:
        a high-volume source such as the USGS earthquake feed can push a 2022
        event out of the latest-N rows even when the price anomaly is in 2022.
        This query keeps the request local while preserving every anomaly
        window and optionally narrows candidates by evidence text. Results are
        naturally deduplicated by the primary-key row returned by SQLite.
        """
        normalized_windows: list[tuple[str, str]] = []
        for window in windows:
            try:
                window_start, window_end = str(window[0]).strip(), str(window[1]).strip()
            except (IndexError, TypeError):
                continue
            if window_start and window_end and window_start <= window_end:
                normalized_windows.append((window_start, window_end))
        if not normalized_windows:
            return []

        clauses: list[str] = []
        params: list[Any] = []
        window_clauses = []
        for window_start, window_end in normalized_windows:
            window_clauses.append("COALESCE(published_at, starts_at, fetched_at) BETWEEN ? AND ?")
            params.extend([window_start, window_end])
        clauses.append("(" + " OR ".join(window_clauses) + ")")

        if source_ids:
            clauses.append(f"source_id IN ({','.join('?' for _ in source_ids)})")
            params.extend(source_ids)
        if event_types:
            clauses.append(f"event_type IN ({','.join('?' for _ in event_types)})")
            params.extend(event_types)
        if region and str(region).strip():
            region_value = f"%{str(region).strip()}%"
            clauses.append("(country LIKE ? OR iso3 LIKE ? OR title LIKE ? OR summary LIKE ?)")
            params.extend([region_value, region_value, region_value, region_value])

        terms: list[str] = []
        for value in search_terms or ():
            normalized = str(value or "").strip().lower()
            if len(normalized) >= 2 and normalized not in terms:
                terms.append(normalized)
        fts_terms = []
        like_terms = []
        for term in terms:
            if term.isascii():
                cleaned = re.sub(r"[^A-Za-z0-9]+", " ", term).strip()
                if cleaned:
                    fts_terms.append(f'"{cleaned.replace(chr(34), "")}"')
            else:
                like_terms.append(term)
        search_clauses = []
        if self._fts_available and fts_terms:
            search_clauses.append("event_id IN (SELECT event_id FROM event_text_fts WHERE event_text_fts MATCH ?)")
            params.append(" OR ".join(fts_terms))
        if like_terms:
            term_clauses = []
            for term in like_terms:
                pattern = f"%{term}%"
                term_clauses.append("(title LIKE ? COLLATE NOCASE OR summary LIKE ? COLLATE NOCASE OR country LIKE ? COLLATE NOCASE OR iso3 LIKE ? COLLATE NOCASE)")
                params.extend([pattern, pattern, pattern, pattern])
            search_clauses.append("(" + " OR ".join(term_clauses) + ")")
        if search_clauses:
            clauses.append("(" + " OR ".join(search_clauses) + ")")

        where_sql = " AND ".join(clauses)
        normalized_limit = max(1, min(5000, int(limit)))
        if per_source_limit is not None:
            source_limit = max(1, min(2000, int(per_source_limit)))
            sql = (
                "SELECT * FROM (SELECT event_records.*, ROW_NUMBER() OVER ("
                "PARTITION BY source_id ORDER BY COALESCE(published_at, starts_at, fetched_at) DESC"
                ") AS _source_rank FROM event_records WHERE " + where_sql + ") "
                "WHERE _source_rank <= ? ORDER BY COALESCE(published_at, starts_at, fetched_at) DESC LIMIT ?"
            )
            params.extend([source_limit, normalized_limit])
        else:
            sql = "SELECT * FROM event_records WHERE " + where_sql + " ORDER BY COALESCE(published_at, starts_at, fetched_at) DESC LIMIT ?"
            params.append(normalized_limit)
        with self.connect() as db:
            rows = db.execute(sql, params).fetchall()
        return [self._event_payload(row) for row in rows]

    @staticmethod
    def _event_payload(row: sqlite3.Row) -> dict[str, Any]:
            return {
            "eventId": row["event_id"], "sourceId": row["source_id"], "externalId": row["external_id"],
            "eventType": row["event_type"], "sourceVersion": row["source_version"], "title": row["title"], "summary": row["summary"],
            "startsAt": row["starts_at"], "endsAt": row["ends_at"], "publishedAt": row["published_at"],
            "severity": row["severity"], "sourceQuality": row["source_quality"], "country": row["country"],
            "iso3": row["iso3"], "longitude": row["longitude"], "latitude": row["latitude"],
            "sourceUrl": row["source_url"], "fetchedAt": row["fetched_at"], "revision": row["revision"],
        }

    def record_source_success(self, source_id: str, *, latency_ms: int, candidate_count: int, accepted_count: int, route: str) -> None:
        now = iso(utc_now())
        with self.connect() as db:
            db.execute(
                """INSERT INTO source_health(source_id,status,last_attempt_at,last_success_at,latency_ms,candidate_count,accepted_count,consecutive_failures,circuit_open_until,route,error_type,error_summary,freshness)
                   VALUES(?,?,?,?,?,?,?,0,NULL,?,NULL,NULL,'fresh') ON CONFLICT(source_id) DO UPDATE SET status='normal',last_attempt_at=excluded.last_attempt_at,last_success_at=excluded.last_success_at,latency_ms=excluded.latency_ms,candidate_count=excluded.candidate_count,accepted_count=excluded.accepted_count,consecutive_failures=0,circuit_open_until=NULL,route=excluded.route,error_type=NULL,error_summary=NULL,freshness='fresh'""",
                (source_id, "normal", now, now, latency_ms, candidate_count, accepted_count, route),
            )

    def record_source_failure(self, source_id: str, *, latency_ms: int, route: str, error: Exception | str) -> None:
        now_dt = utc_now()
        current = self.get_source_health(source_id)
        failures = int(current.get("consecutiveFailures") or 0) + 1
        open_until = iso(now_dt + timedelta(minutes=15)) if failures >= 3 else None
        message = str(error).replace("\n", " ")[:240]
        with self.connect() as db:
            db.execute(
                """INSERT INTO source_health(source_id,status,last_attempt_at,latency_ms,consecutive_failures,circuit_open_until,route,error_type,error_summary,freshness)
                   VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET status=excluded.status,last_attempt_at=excluded.last_attempt_at,latency_ms=excluded.latency_ms,consecutive_failures=excluded.consecutive_failures,circuit_open_until=excluded.circuit_open_until,route=excluded.route,error_type=excluded.error_type,error_summary=excluded.error_summary,freshness=excluded.freshness""",
                (source_id, "circuit_open" if open_until else "degraded", iso(now_dt), latency_ms, failures, open_until, route, type(error).__name__ if isinstance(error, Exception) else "Error", message, "cached" if current.get("lastSuccessAt") else "no_history"),
            )

    def get_source_health(self, source_id: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT * FROM source_health WHERE source_id=?", (source_id,)).fetchone()
        return self._health_payload(row) if row else {"sourceId": source_id, "status": "never", "freshness": "no_history", "consecutiveFailures": 0}

    def source_health(self, source_ids: list[str] | None = None) -> list[dict[str, Any]]:
        with self.connect() as db:
            if source_ids:
                placeholders = ",".join("?" for _ in source_ids)
                rows = db.execute(f"SELECT * FROM source_health WHERE source_id <> 'unknown' AND source_id IN ({placeholders}) ORDER BY source_id", source_ids).fetchall()
            else:
                rows = db.execute("SELECT * FROM source_health WHERE source_id <> 'unknown' ORDER BY source_id").fetchall()
        return [self._health_payload(row) for row in rows]

    @staticmethod
    def _health_payload(row: sqlite3.Row) -> dict[str, Any]:
        age_seconds = None
        if row["last_success_at"]:
            try:
                age_seconds = max(0, int((utc_now() - datetime.fromisoformat(row["last_success_at"].replace("Z", "+00:00"))).total_seconds()))
            except ValueError:
                pass
        freshness = row["freshness"]
        if age_seconds is not None:
            freshness = "fresh" if age_seconds <= SOURCE_FRESHNESS_SECONDS.get(row["source_id"], 3600) else "stale"
        return {
            "sourceId": row["source_id"], "status": row["status"], "lastAttemptAt": row["last_attempt_at"],
            "lastSuccessAt": row["last_success_at"], "latencyMs": row["latency_ms"],
            "candidateCount": row["candidate_count"], "acceptedCount": row["accepted_count"],
            "consecutiveFailures": row["consecutive_failures"], "circuitOpenUntil": row["circuit_open_until"],
            "route": row["route"], "errorType": row["error_type"], "errorSummary": row["error_summary"],
            "freshness": freshness, "ageSeconds": age_seconds,
        }

    def circuit_open(self, source_id: str) -> bool:
        value = self.get_source_health(source_id).get("circuitOpenUntil")
        if not value:
            return False
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")) > utc_now()
        except ValueError:
            return False

    def save_news_snapshot(self, payload: dict[str, Any], cache_key: str = "default") -> None:
        now = iso(utc_now())
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        with self.connect() as db:
            db.execute(
                "INSERT INTO news_snapshots(cache_key,payload,generated_at,last_success_at) VALUES(?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,generated_at=excluded.generated_at,last_success_at=excluded.last_success_at",
                (cache_key, encoded, now, now),
            )

    def load_news_snapshot(self, cache_key: str = "default") -> tuple[dict[str, Any] | None, str | None]:
        with self.connect() as db:
            row = db.execute("SELECT payload,last_success_at FROM news_snapshots WHERE cache_key=?", (cache_key,)).fetchone()
        if not row:
            return None, None
        try:
            return json.loads(row["payload"]), row["last_success_at"]
        except json.JSONDecodeError:
            return None, None

    def load_news_translation(self, cache_key: str) -> dict[str, Any] | None:
        """Return a cached translation and mark it as recently accessed."""
        key = str(cache_key or "").strip()
        if not key:
            return None
        now = iso(utc_now())
        with self._lock, self.connect() as db:
            row = db.execute(
                "SELECT cache_key,source_title,source_summary,translated_title,translated_summary,source_language,target_language,provider,created_at,last_accessed_at FROM news_translations WHERE cache_key=?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE news_translations SET last_accessed_at=? WHERE cache_key=?",
                (now, key),
            )
        return {
            "cacheKey": row["cache_key"],
            "sourceTitle": row["source_title"],
            "sourceSummary": row["source_summary"],
            "translatedTitle": row["translated_title"],
            "translatedSummary": row["translated_summary"],
            "sourceLanguage": row["source_language"],
            "targetLanguage": row["target_language"],
            "provider": row["provider"],
            "createdAt": row["created_at"],
            "lastAccessedAt": now,
        }

    def load_news_analysis(self, cache_key: str) -> dict[str, Any] | None:
        """Return an exact content-addressed AI analysis cache entry."""
        key = str(cache_key or "").strip()
        if not key:
            return None
        now = iso(utc_now())
        with self._lock, self.connect() as db:
            row = db.execute(
                "SELECT cache_key,model,prompt_version,document_count,analysis,generated_at FROM news_analyses WHERE cache_key=?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE news_analyses SET last_accessed_at=? WHERE cache_key=?", (now, key))
        try:
            analysis = json.loads(row["analysis"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(analysis, dict):
            return None
        return {
            "cacheKey": row["cache_key"],
            "model": row["model"],
            "promptVersion": row["prompt_version"],
            "documentCount": int(row["document_count"]),
            "analysis": analysis,
            "generatedAt": row["generated_at"],
            "lastAccessedAt": now,
        }

    def save_news_analysis(
        self, *, cache_key: str, model: str, prompt_version: str,
        document_count: int, analysis: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist an AI analysis and prune the least-recently-used tail."""
        key = str(cache_key or "").strip()
        if not key:
            raise ValueError("资讯分析缓存键不能为空")
        now = iso(utc_now())
        encoded = json.dumps(analysis, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self._lock, self.connect() as db:
            db.execute(
                """
                INSERT INTO news_analyses(
                    cache_key,model,prompt_version,document_count,analysis,
                    generated_at,last_accessed_at
                ) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    model=excluded.model,
                    prompt_version=excluded.prompt_version,
                    document_count=excluded.document_count,
                    analysis=excluded.analysis,
                    generated_at=excluded.generated_at,
                    last_accessed_at=excluded.last_accessed_at
                """,
                (key, str(model), str(prompt_version), int(document_count), encoded, now, now),
            )
            db.execute(
                """
                DELETE FROM news_analyses
                WHERE cache_key IN (
                    SELECT cache_key FROM news_analyses
                    ORDER BY last_accessed_at ASC, cache_key ASC
                    LIMIT MAX(0, (SELECT COUNT(*) FROM news_analyses) - ?)
                )
                """,
                (NEWS_ANALYSIS_CACHE_LIMIT,),
            )
        return {
            "cacheKey": key,
            "model": str(model),
            "promptVersion": str(prompt_version),
            "documentCount": int(document_count),
            "analysis": analysis,
            "generatedAt": now,
            "lastAccessedAt": now,
        }

    def save_news_translation(
        self,
        *,
        cache_key: str,
        source_title: str,
        source_summary: str,
        translated_title: str,
        translated_summary: str,
        source_language: str | None,
        target_language: str,
        provider: str,
    ) -> dict[str, Any]:
        """Persist one translation and prune the least-recently-used tail."""
        key = str(cache_key or "").strip()
        if not key:
            raise ValueError("翻译缓存键不能为空")
        now = iso(utc_now())
        with self._lock, self.connect() as db:
            db.execute(
                """
                INSERT INTO news_translations(
                    cache_key,source_title,source_summary,translated_title,
                    translated_summary,source_language,target_language,provider,
                    created_at,last_accessed_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    source_title=excluded.source_title,
                    source_summary=excluded.source_summary,
                    translated_title=excluded.translated_title,
                    translated_summary=excluded.translated_summary,
                    source_language=excluded.source_language,
                    target_language=excluded.target_language,
                    provider=excluded.provider,
                    last_accessed_at=excluded.last_accessed_at
                """,
                (
                    key, str(source_title), str(source_summary),
                    str(translated_title), str(translated_summary),
                    str(source_language or "") or None, str(target_language),
                    str(provider), now, now,
                ),
            )
            db.execute(
                """
                DELETE FROM news_translations
                WHERE cache_key IN (
                    SELECT cache_key FROM news_translations
                    ORDER BY last_accessed_at ASC, cache_key ASC
                    LIMIT MAX(0, (SELECT COUNT(*) FROM news_translations) - ?)
                )
                """,
                (NEWS_TRANSLATION_CACHE_LIMIT,),
            )
        return {
            "cacheKey": key,
            "sourceTitle": str(source_title),
            "sourceSummary": str(source_summary),
            "translatedTitle": str(translated_title),
            "translatedSummary": str(translated_summary),
            "sourceLanguage": str(source_language or "") or None,
            "targetLanguage": str(target_language),
            "provider": str(provider),
            "createdAt": now,
            "lastAccessedAt": now,
        }

    def acquire_lock(self, lock_name: str, owner: str, ttl_seconds: int = 300) -> bool:
        now, expires = utc_now(), utc_now() + timedelta(seconds=max(10, ttl_seconds))
        with self._lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("DELETE FROM ingestion_locks WHERE expires_at <= ?", (iso(now),))
                inserted = db.execute("INSERT OR IGNORE INTO ingestion_locks(lock_name,owner,expires_at) VALUES(?,?,?)", (lock_name, owner, iso(expires))).rowcount
                db.execute("COMMIT")
                return bool(inserted)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def release_lock(self, lock_name: str, owner: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM ingestion_locks WHERE lock_name=? AND owner=?", (lock_name, owner))


_STORE: EventStore | None = None
_STORE_LOCK = threading.Lock()


def get_event_store() -> EventStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = EventStore()
        return _STORE
