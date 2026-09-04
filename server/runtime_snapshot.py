"""Durable, read-only runtime snapshots for the single-machine deployment.

The primary warehouse remains MySQL.  This module creates an immutable SQLite
projection after a candidate has passed its data and rendering checks.  The
active pointer is switched only after the SQLite file, manifest, hashes and
integrity check all succeed, so a process restart can always recover the last
known-good projection without touching MySQL.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import threading
import uuid
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import quote

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root


PROJECT_ROOT = resource_root()
SNAPSHOT_SCHEMA_VERSION = "runtime-snapshot-v1"
SNAPSHOT_POINTER_NAME = "current.json"
RESPONSE_KINDS = frozenset({"chart", "bundle", "trace", "records", "map", "catalog", "map-catalog"})


class SnapshotError(RuntimeError):
    """Raised when a local snapshot is missing, corrupt or internally unsafe."""


class PublicationActive(SnapshotError):
    """Raised when another data publication owns the single-machine lock."""

    def __init__(self, state: dict[str, Any] | None = None):
        self.state = state or {}
        super().__init__("已有数据发布任务正在运行")


def runtime_root() -> Path:
    """Resolve the mutable runtime directory without using a user home path."""
    configured = os.getenv("WUZIDITU_RUNTIME_DIR", "").strip()
    return (Path(configured).expanduser().resolve() if configured else PROJECT_ROOT / "runtime")


def snapshots_root(root: Path | str | None = None) -> Path:
    return (Path(root) if root is not None else runtime_root() / "snapshots").resolve()


def state_root(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else runtime_root()
    return (base / "state").resolve()


def logs_root(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else runtime_root()
    return (base / "logs").resolve()


def backups_root(root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else runtime_root()
    return (base / "backups").resolve()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def _json_default(value: Any) -> str:
    return _iso(value)


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _key(kind: str, filters: dict[str, Any]) -> str:
    kind_value = str(kind or "").strip().lower()
    if kind_value not in RESPONSE_KINDS:
        raise ValueError(f"未知快照响应类型：{kind}")
    return f"{kind_value}:{sha256_bytes(canonical_json(filters).encode('utf-8'))}"


def chart_request_key(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_ids: Iterable[str],
    scope: str | None = None,
) -> str:
    return _key("chart", {
        "commodity": str(commodity or "").strip(),
        "year": str(year),
        "period": str(period or "month").strip().lower(),
        "scope": str(scope or "").strip(),
        "chartIds": sorted({str(item).strip().upper() for item in chart_ids if str(item).strip()}),
    })


def bundle_request_key(
    *,
    commodity: str,
    period: str,
    chart_ids: Iterable[str],
    scope: str | None = None,
) -> str:
    """Return the immutable key for one commodity/frequency all-years bundle."""
    return _key("bundle", {
        "commodity": str(commodity or "").strip(),
        "period": str(period or "month").strip().lower(),
        "scope": str(scope or "").strip(),
        "chartIds": sorted({str(item).strip().upper() for item in chart_ids if str(item).strip()}),
    })


def trace_request_key(
    *,
    commodity: str,
    year: int | str,
    period: str,
    chart_id: str,
    scope: str | None = None,
) -> str:
    return _key("trace", {
        "commodity": str(commodity or "").strip(),
        "year": str(year),
        "period": str(period or "month").strip().lower(),
        "scope": str(scope or "").strip(),
        "chartId": str(chart_id or "").strip().upper(),
    })


def records_request_key(
    *,
    chart_id: str,
    commodity: str,
    page: int,
    page_size: int,
    year: int | str = "all",
    period: str = "all",
    scope: str | None = None,
) -> str:
    return _key("records", {
        "chartId": str(chart_id or "").strip().upper(),
        "commodity": str(commodity or "").strip(),
        "year": str(year),
        "period": str(period or "all").strip().lower(),
        "scope": str(scope or "").strip(),
        "page": max(1, int(page)),
        "pageSize": max(1, int(page_size)),
    })


def map_request_key(
    *,
    layer_id: str,
    commodity: str,
    year: int,
    country: str | None = None,
    province: str | None = None,
    bbox: str | None = None,
    risk_level: str | None = None,
    measure: str = "quantity",
    weather_metric: str = "temperature",
    include_unmapped: bool = False,
    scope: str | None = None,
    frequency: str = "year",
) -> str:
    return _key("map", {
        "layerId": str(layer_id or "").strip(),
        "commodity": str(commodity or "").strip(),
        "year": int(year),
        "frequency": str(frequency or "year").strip().lower(),
        "scope": str(scope or "").strip(),
        "country": country,
        "province": province,
        "bbox": bbox,
        "riskLevel": risk_level,
        "measure": str(measure or "quantity").strip().lower(),
        "weatherMetric": str(weather_metric or "temperature").strip().lower(),
        "includeUnmapped": bool(include_unmapped),
    })


def map_catalog_request_key(*, commodity: str, year: int) -> str:
    return _key("map-catalog", {"commodity": str(commodity or "").strip(), "year": int(year)})


def catalog_request_key() -> str:
    return _key("catalog", {"version": 1})


def _compressed_payload(payload: dict[str, Any]) -> tuple[bytes, str, int]:
    if not isinstance(payload, dict):
        raise SnapshotError("快照响应必须是 JSON 对象")
    raw = canonical_json(payload).encode("utf-8")
    return zlib.compress(raw, level=6), sha256_bytes(raw), len(raw)


def _decompress_payload(blob: bytes, expected_hash: str | None = None) -> dict[str, Any]:
    try:
        raw = zlib.decompress(blob)
        if expected_hash and sha256_bytes(raw) != expected_hash:
            raise SnapshotError("快照响应哈希不一致")
        payload = json.loads(raw.decode("utf-8"))
    except SnapshotError:
        raise
    except Exception as exc:  # pragma: no cover - corruption path
        raise SnapshotError("快照响应无法解压或解析") from exc
    if not isinstance(payload, dict):
        raise SnapshotError("快照响应不是 JSON 对象")
    return payload


def _safe_child(root: Path, relative: str) -> Path:
    candidate = (root / str(relative)).resolve()
    if candidate.parent != root.resolve():
        raise SnapshotError("快照路径越过运行目录")
    return candidate


def _fsync_file(path: Path) -> None:
    try:
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
    except OSError:
        # Windows and some test filesystems do not expose a synchronizable
        # directory/file handle. Atomic replace remains the safety boundary.
        pass


def _atomic_json_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(canonical_json(payload), encoding="utf-8")
        _fsync_file(temporary)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _connection(path: Path) -> sqlite3.Connection:
    # URI mode=ro prevents a missing/deleted file from being recreated while a
    # request is serving a stale pointer.
    uri = f"file:{quote(str(path), safe='/\\:')}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=1.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


_reader_connections: dict[str, sqlite3.Connection] = {}
_reader_lock = threading.RLock()


def _close_reader_connections(except_path: Path | None = None) -> None:
    keep = str(except_path.resolve()) if except_path else None
    for key, connection in list(_reader_connections.items()):
        if key == keep:
            continue
        try:
            connection.close()
        except Exception:
            pass
        _reader_connections.pop(key, None)


def close_snapshot_readers() -> None:
    """Close process-local read handles (used by shutdown, tests and pruning)."""
    with _reader_lock:
        _close_reader_connections()


def load_current_snapshot(*, root: Path | str | None = None, verify_hash: bool = False) -> dict[str, Any] | None:
    """Load and validate the active pointer and manifest."""
    directory = snapshots_root(root)
    pointer = _read_json(directory / SNAPSHOT_POINTER_NAME)
    if not pointer:
        return None
    try:
        snapshot_id = str(pointer["snapshotId"])
        database_path = _safe_child(directory, str(pointer["sqliteFile"]))
        manifest_path = _safe_child(directory, str(pointer["manifestFile"]))
        manifest = _read_json(manifest_path)
        if not manifest or str(manifest.get("snapshotId")) != snapshot_id:
            raise SnapshotError("当前快照清单缺失或编号不一致")
        manifest_hash = sha256_bytes(canonical_json(manifest).encode("utf-8"))
        if pointer.get("manifestSha256") and not _constant_time_equal(pointer["manifestSha256"], manifest_hash):
            raise SnapshotError("当前快照清单哈希不一致")
        if not database_path.is_file():
            raise SnapshotError("当前快照数据库文件不存在")
        if verify_hash and manifest.get("fileSha256") != sha256_file(database_path):
            raise SnapshotError("当前快照数据库文件哈希不一致")
    except SnapshotError:
        raise
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise SnapshotError("当前快照指针无效") from exc
    return {
        **manifest,
        "pointer": pointer,
        "sqlitePath": database_path,
        "manifestPath": manifest_path,
    }


def _constant_time_equal(left: Any, right: Any) -> bool:
    return hmac.compare_digest(str(left), str(right))


def read_snapshot_response(kind: str, request_key: str, *, root: Path | str | None = None) -> dict[str, Any] | None:
    """Read one exact response from the current immutable snapshot."""
    snapshot = load_current_snapshot(root=root)
    if not snapshot:
        return None
    path = Path(snapshot["sqlitePath"])
    key = str(path.resolve())
    with _reader_lock:
        _close_reader_connections(path)
        connection = _reader_connections.get(key)
        if connection is None:
            connection = _connection(path)
            _reader_connections[key] = connection
        try:
            row = connection.execute(
                "SELECT payload, content_hash FROM responses WHERE kind = ? AND request_key = ?",
                (str(kind).strip().lower(), str(request_key)),
            ).fetchone()
        except sqlite3.Error as exc:
            raise SnapshotError("快照读取失败") from exc
    if row is None:
        return None
    return _decompress_payload(bytes(row[0]), str(row[1]))


def snapshot_age(snapshot: dict[str, Any] | None, *, now: datetime | None = None) -> dict[str, Any]:
    if not snapshot:
        return {"ageSeconds": None, "warningLevel": "unavailable"}
    current = now or _utc_now()
    raw = snapshot.get("createdAt")
    try:
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age_seconds = max(0.0, (current - created.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        age_seconds = None
    if age_seconds is None:
        level = "unknown"
    elif age_seconds > 72 * 3600:
        level = "critical"
    elif age_seconds > 24 * 3600:
        level = "warning"
    else:
        level = "normal"
    return {"ageSeconds": round(age_seconds, 3) if age_seconds is not None else None, "warningLevel": level}


def _create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA journal_mode = DELETE;
        PRAGMA synchronous = FULL;
        CREATE TABLE snapshot_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE responses (
            kind TEXT NOT NULL,
            request_key TEXT NOT NULL,
            payload BLOB NOT NULL,
            content_hash TEXT NOT NULL,
            payload_size INTEGER NOT NULL,
            PRIMARY KEY (kind, request_key)
        );
        CREATE INDEX idx_responses_kind ON responses(kind);
        """
    )


def publish_snapshot(
    responses: Iterable[dict[str, Any]],
    *,
    snapshot_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    root: Path | str | None = None,
    activate: bool = True,
) -> dict[str, Any]:
    """Write an immutable snapshot and optionally atomically activate it.

    ``activate=False`` is used by the maintenance runner for a candidate:
    all data and audit checks can finish while the serving pointer remains on
    the previous verified generation.
    """
    directory = snapshots_root(root)
    directory.mkdir(parents=True, exist_ok=True)
    selected_id = str(snapshot_id or f"snapshot-{_utc_now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}")
    if not selected_id or any(char in selected_id for char in "\\/.."):
        raise SnapshotError("快照编号包含非法路径字符")
    previous = load_current_snapshot(root=directory)
    previous_id = previous.get("snapshotId") if previous else None
    temporary = directory / f".{selected_id}.{uuid.uuid4().hex}.sqlite3.tmp"
    database_name = f"{selected_id}.sqlite3"
    manifest_name = f"{selected_id}.manifest.json"
    database_path = directory / database_name
    manifest_path = directory / manifest_name
    counts: dict[str, int] = {}
    response_count = 0
    seen: dict[tuple[str, str], str] = {}
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(str(temporary), timeout=5.0)
        _create_schema(connection)
        for item in responses:
            if not isinstance(item, dict):
                raise SnapshotError("快照响应记录格式无效")
            kind = str(item.get("kind") or "").strip().lower()
            request_key = str(item.get("requestKey") or "").strip()
            payload = item.get("payload")
            if kind not in RESPONSE_KINDS or not request_key:
                raise SnapshotError("快照响应缺少有效类型或请求键")
            compressed, content_hash, payload_size = _compressed_payload(payload)
            unique_key = (kind, request_key)
            previous_hash = seen.get(unique_key)
            if previous_hash is not None:
                if previous_hash != content_hash:
                    raise SnapshotError(f"候选快照存在冲突响应：{kind}/{request_key}")
                continue
            seen[unique_key] = content_hash
            connection.execute(
                "INSERT INTO responses(kind, request_key, payload, content_hash, payload_size) VALUES (?, ?, ?, ?, ?)",
                (kind, request_key, sqlite3.Binary(compressed), content_hash, payload_size),
            )
            counts[kind] = counts.get(kind, 0) + 1
            response_count += 1
        created_at = _utc_now().isoformat()
        metadata_payload = {
            "snapshotId": selected_id,
            "createdAt": created_at,
            "schemaVersion": SNAPSHOT_SCHEMA_VERSION,
            "previousSnapshotId": previous_id,
            "responseCount": response_count,
            "responseCounts": counts,
            **(metadata or {}),
        }
        for key, value in metadata_payload.items():
            connection.execute(
                "INSERT INTO snapshot_meta(key, value) VALUES (?, ?)",
                (str(key), canonical_json(value)),
            )
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            raise SnapshotError("候选快照 SQLite 完整性检查失败")
        connection.close()
        connection = None
        _fsync_file(temporary)
        os.replace(temporary, database_path)
        file_hash = sha256_file(database_path)
        manifest = {
            **metadata_payload,
            "sqliteFile": database_name,
            "manifestFile": manifest_name,
            "fileSha256": file_hash,
        }
        _atomic_json_write(manifest_path, manifest)
        manifest_hash = sha256_bytes(canonical_json(manifest).encode("utf-8"))
        result = {
            **manifest,
            "manifestSha256": manifest_hash,
            "sqlitePath": database_path,
            "manifestPath": manifest_path,
            "activated": bool(activate),
        }
        if activate:
            activate_snapshot(result, root=directory)
        return result
    except Exception:
        if connection is not None:
            try:
                connection.rollback()
                connection.close()
            except Exception:
                pass
        for candidate in (temporary, database_path, manifest_path):
            try:
                if candidate.exists() and candidate.name.startswith((f".{selected_id}", selected_id)):
                    candidate.unlink()
            except OSError:
                pass
        raise


def activate_snapshot(snapshot: dict[str, Any] | str, *, root: Path | str | None = None) -> dict[str, Any]:
    """Atomically point ``current.json`` at an already verified generation."""
    directory = snapshots_root(root)
    if isinstance(snapshot, str):
        selected_id = str(snapshot).strip()
        if not selected_id or any(char in selected_id for char in "\\/.."):
            raise SnapshotError("快照编号包含非法路径字符")
        manifest_path = _safe_child(directory, f"{selected_id}.manifest.json")
        manifest = _read_json(manifest_path)
        if not manifest:
            raise SnapshotError("待切换快照清单不存在")
    else:
        manifest = dict(snapshot)
        manifest_path = _safe_child(directory, str(manifest.get("manifestFile") or ""))
        selected_id = str(manifest.get("snapshotId") or "").strip()
        # The caller may pass the enriched return value from
        # ``publish_snapshot`` (which contains sqlitePath/activated fields).
        # Hash the immutable on-disk manifest, never those runtime-only fields.
        stored_manifest = _read_json(manifest_path)
        if stored_manifest:
            manifest = stored_manifest
            selected_id = str(manifest.get("snapshotId") or selected_id).strip()
    if not selected_id or not manifest.get("sqliteFile") or not manifest.get("manifestFile"):
        raise SnapshotError("待切换快照清单无效")
    database_path = _safe_child(directory, str(manifest["sqliteFile"]))
    if not database_path.is_file() or not manifest_path.is_file():
        raise SnapshotError("待切换快照文件不存在")
    file_hash = sha256_file(database_path)
    if manifest.get("fileSha256") and not _constant_time_equal(manifest["fileSha256"], file_hash):
        raise SnapshotError("待切换快照数据库文件哈希不一致")
    manifest_hash = sha256_bytes(canonical_json(manifest).encode("utf-8"))
    pointer = {
        "snapshotId": selected_id,
        "sqliteFile": str(manifest["sqliteFile"]),
        "manifestFile": str(manifest["manifestFile"]),
        "manifestSha256": manifest_hash,
        "fileSha256": file_hash,
        "switchedAt": _utc_now().isoformat(),
    }
    _atomic_json_write(directory / SNAPSHOT_POINTER_NAME, pointer)
    with _reader_lock:
        _close_reader_connections(database_path)
    return {
        **manifest,
        "manifestSha256": manifest_hash,
        "sqlitePath": database_path,
        "manifestPath": manifest_path,
        "activated": True,
        "pointer": pointer,
    }


def discard_snapshot(snapshot: dict[str, Any] | str, *, root: Path | str | None = None) -> dict[str, Any]:
    """Remove one exact, non-active candidate generation."""
    directory = snapshots_root(root)
    current = load_current_snapshot(root=directory)
    current_id = str(current.get("snapshotId")) if current else None
    if isinstance(snapshot, str):
        selected_id = str(snapshot).strip()
        if not selected_id or any(char in selected_id for char in "\\/.."):
            raise SnapshotError("快照编号包含非法路径字符")
        manifest = _read_json(_safe_child(directory, f"{selected_id}.manifest.json")) or {}
    else:
        manifest = dict(snapshot)
        selected_id = str(manifest.get("snapshotId") or "").strip()
    if not selected_id:
        return {"removed": False, "reason": "invalid_snapshot_id"}
    if selected_id == current_id:
        raise SnapshotError("不能删除当前生效快照")
    paths = [
        _safe_child(directory, f"{selected_id}.manifest.json"),
        _safe_child(directory, str(manifest.get("sqliteFile") or f"{selected_id}.sqlite3")),
    ]
    removed = False
    for path in paths:
        try:
            if path.is_file():
                path.unlink()
                removed = True
        except OSError as exc:
            raise SnapshotError("删除候选快照失败") from exc
    return {"removed": removed, "snapshotId": selected_id}


def restore_snapshot(snapshot_id: str, *, root: Path | str | None = None) -> dict[str, Any]:
    """Restore a known generation by changing only the active pointer."""
    return activate_snapshot(snapshot_id, root=root)


def verify_snapshot(*, root: Path | str | None = None) -> dict[str, Any]:
    """Verify the active pointer, file hash, SQLite integrity and row hashes."""
    snapshot = load_current_snapshot(root=root, verify_hash=True)
    if not snapshot:
        return {"valid": False, "reason": "snapshot_missing"}
    path = Path(snapshot["sqlitePath"])
    checked = 0
    connection = sqlite3.connect(str(path), timeout=5.0)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            return {"valid": False, "reason": "integrity_check_failed", "snapshotId": snapshot["snapshotId"]}
        for row in connection.execute("SELECT kind, request_key, payload, content_hash FROM responses"):
            _decompress_payload(bytes(row[2]), str(row[3]))
            checked += 1
    finally:
        connection.close()
    return {
        "valid": True,
        "snapshotId": snapshot["snapshotId"],
        "responseCount": checked,
        "fileSha256": snapshot.get("fileSha256"),
        **snapshot_age(snapshot),
    }


def prune_snapshots(
    *,
    root: Path | str | None = None,
    retain_days: int = 30,
    retain_successful: int = 12,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Remove only old, valid snapshot generations; never delete active/previous."""
    directory = snapshots_root(root)
    current = load_current_snapshot(root=directory)
    protected = {str(current.get("snapshotId"))} if current else set()
    if current and current.get("previousSnapshotId"):
        protected.add(str(current["previousSnapshotId"]))
    manifests: list[tuple[datetime, str, Path, Path]] = []
    for manifest_path in directory.glob("*.manifest.json"):
        manifest = _read_json(manifest_path)
        if not manifest or not manifest.get("snapshotId") or not manifest.get("sqliteFile"):
            continue
        try:
            created = datetime.fromisoformat(str(manifest["createdAt"]).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        manifests.append((created, str(manifest["snapshotId"]), manifest_path, directory / str(manifest["sqliteFile"])))
    manifests.sort(reverse=True)
    keep_ids = protected | {item[1] for item in manifests[: max(0, int(retain_successful))]}
    cutoff = (now or _utc_now()).timestamp() - max(0, int(retain_days)) * 86400
    removed: list[str] = []
    for created, snapshot_id, manifest_path, database_path in manifests:
        if snapshot_id in keep_ids or created.timestamp() >= cutoff:
            continue
        for path in (manifest_path, database_path):
            try:
                if path.exists() and path.parent == directory:
                    path.unlink()
            except OSError:
                continue
        removed.append(snapshot_id)
    return {"removed": removed, "kept": len(manifests) - len(removed), "protected": sorted(protected)}


def read_runtime_status(*, root: Path | str | None = None) -> dict[str, Any] | None:
    return _read_json(state_root(root) / "latest.json")


def write_runtime_status(payload: dict[str, Any], *, root: Path | str | None = None) -> dict[str, Any]:
    result = {**payload, "updatedAt": _utc_now().isoformat()}
    _atomic_json_write(state_root(root) / "latest.json", result)
    return result


def read_publication_state(*, root: Path | str | None = None) -> dict[str, Any] | None:
    return _read_json(state_root(root) / "publication.json")


def _write_publication_state(payload: dict[str, Any], *, root: Path | str | None = None) -> None:
    _atomic_json_write(state_root(root) / "publication.json", payload)


def update_publication_state(
    *,
    run_id: str,
    status: str,
    root: Path | str | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Update the exact active publication marker without changing its owner."""
    current = read_publication_state(root=root)
    if not current or str(current.get("runId")) != str(run_id):
        return None
    updated = {**current, **fields, "runId": str(run_id), "status": str(status)}
    _write_publication_state(updated, root=root)
    return updated


def _publication_lock_path(root: Path | str | None = None) -> Path:
    return state_root(root) / "publication.lock"


@contextmanager
def publication_guard(run_id: str, *, root: Path | str | None = None) -> Iterator[dict[str, Any]]:
    """Own the update lock and expose a heartbeat marker for API readers."""
    lock_path = _publication_lock_path(root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    state = read_publication_state(root=root)
    try:
        descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise PublicationActive(state) from exc
    started = _utc_now().isoformat()
    token = {"runId": str(run_id), "pid": os.getpid(), "startedAt": started, "heartbeatAt": started, "status": "publishing"}
    try:
        os.write(descriptor, canonical_json(token).encode("utf-8"))
        os.close(descriptor)
        _write_publication_state(token, root=root)
        yield token
    except BaseException as exc:
        current = read_publication_state(root=root)
        if current and str(current.get("runId")) == str(run_id):
            _write_publication_state({
                **current,
                "status": "failed",
                "finishedAt": _utc_now().isoformat(),
                "failureType": type(exc).__name__,
            }, root=root)
        raise
    else:
        current = read_publication_state(root=root)
        if current and str(current.get("runId")) == str(run_id):
            _write_publication_state({
                **current,
                "status": "completed",
                "finishedAt": _utc_now().isoformat(),
            }, root=root)
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def heartbeat_publication(run_id: str, *, root: Path | str | None = None, **fields: Any) -> dict[str, Any] | None:
    state = read_publication_state(root=root)
    if not state or str(state.get("runId")) != str(run_id):
        return None
    updated = {**state, **fields, "heartbeatAt": _utc_now().isoformat()}
    _write_publication_state(updated, root=root)
    return updated


def recover_interrupted_publication(*, root: Path | str | None = None) -> dict[str, Any]:
    """Return the recovery decision without deleting an unknown lock."""
    lock_path = _publication_lock_path(root)
    state = read_publication_state(root=root)
    if not lock_path.exists():
        return {"status": "none", "state": state}
    return {"status": "interrupted", "state": state, "lockPath": str(lock_path)}


def append_runtime_log(event: dict[str, Any], *, root: Path | str | None = None) -> Path:
    path = logs_root(root) / f"runtime-{_utc_now().strftime('%Y-%m-%d')}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(canonical_json({"loggedAt": _utc_now().isoformat(), **event}) + "\n")
    return path


def snapshot_response_records(
    *,
    charts: Iterable[tuple[str, dict[str, Any]]] = (),
    bundles: Iterable[tuple[str, dict[str, Any]]] = (),
    traces: Iterable[tuple[str, dict[str, Any]]] = (),
    records: Iterable[tuple[str, dict[str, Any]]] = (),
    maps: Iterable[tuple[str, dict[str, Any]]] = (),
    catalogs: Iterable[tuple[str, dict[str, Any]]] = (),
    map_catalogs: Iterable[tuple[str, dict[str, Any]]] = (),
) -> Iterator[dict[str, Any]]:
    for kind, items in (
        ("chart", charts),
        ("bundle", bundles),
        ("trace", traces),
        ("records", records),
        ("map", maps),
        ("catalog", catalogs),
        ("map-catalog", map_catalogs),
    ):
        for request_key, payload in items:
            yield {"kind": kind, "requestKey": request_key, "payload": payload}


__all__ = [
    "PublicationActive",
    "RESPONSE_KINDS",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotError",
    "append_runtime_log",
    "activate_snapshot",
    "backups_root",
    "bundle_request_key",
    "catalog_request_key",
    "canonical_json",
    "chart_request_key",
    "close_snapshot_readers",
    "discard_snapshot",
    "heartbeat_publication",
    "load_current_snapshot",
    "logs_root",
    "map_catalog_request_key",
    "map_request_key",
    "publication_guard",
    "prune_snapshots",
    "read_current_snapshot",
    "read_runtime_status",
    "read_snapshot_response",
    "update_publication_state",
    "records_request_key",
    "recover_interrupted_publication",
    "runtime_root",
    "snapshot_age",
    "snapshots_root",
    "state_root",
    "trace_request_key",
    "verify_snapshot",
    "write_runtime_status",
    "publish_snapshot",
    "snapshot_response_records",
]


# Backwards-friendly alias for callers that naturally phrase this as reading
# the current snapshot.
read_current_snapshot = load_current_snapshot
