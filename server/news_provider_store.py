"""Local configuration and quota storage for external news providers.

Provider API keys are deliberately kept out of the browser and out of the
SQLite file.  On Windows the ``keyring`` package uses Credential Manager;
other supported keyring backends may be used by deployments that provide one.
The SQLite database contains only provider settings and non-sensitive usage
counters.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import logging
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

try:  # Optional during minimal test installs.
    import keyring
except ImportError:  # pragma: no cover - exercised by minimal local installs
    keyring = None


DEFAULT_PAID_DAILY_LIMIT = 20
KEYRING_SERVICE = "material-insight.news"
PROVIDER_ENV_KEYS = {
    "tavily": "TAVILY_API_KEY",
    "gnews": "GNEWS_API_KEY",
}
logger = logging.getLogger(__name__)


class CredentialStoreUnavailable(RuntimeError):
    """Raised when the configured OS credential backend cannot be used."""


class ProviderNotSupported(ValueError):
    """Raised when a credential or quota is requested for an unknown source."""


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    provider_id: str
    day: str
    used: int
    limit: int

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


def default_state_path() -> Path:
    configured = str(os.getenv("NEWS_PROVIDER_STATE_PATH", "")).strip()
    if configured:
        return Path(configured).expanduser()
    # ``tmp`` is ignored by this repository and remains writable for the local
    # desktop deployment. Operators can point this at an application-data
    # directory with NEWS_PROVIDER_STATE_PATH when packaging the service.
    return Path("tmp") / "news_provider_state.sqlite3"


class NewsProviderStore:
    """Persist non-secret provider settings and atomic daily call counters."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        keyring_module: Any = None,
        now_fn: Any = None,
    ) -> None:
        self.path = Path(path).expanduser() if path else default_state_path()
        self._keyring = keyring if keyring_module is None else keyring_module
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._initialized = False

    def _ensure_database(self) -> None:
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=5)) as connection:
                with connection:
                    connection.execute(
                        """
                        CREATE TABLE IF NOT EXISTS news_provider_settings (
                            provider_id TEXT PRIMARY KEY,
                            daily_limit INTEGER NOT NULL,
                            updated_at TEXT NOT NULL
                        )
                        """
                    )
                    connection.execute(
                        """
                        CREATE TABLE IF NOT EXISTS news_provider_usage (
                            provider_id TEXT NOT NULL,
                            usage_day TEXT NOT NULL,
                            calls INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (provider_id, usage_day)
                        )
                        """
                    )
            self._initialized = True

    @staticmethod
    def _validate_provider(provider_id: str) -> str:
        value = str(provider_id or "").strip().lower()
        if value not in PROVIDER_ENV_KEYS:
            raise ProviderNotSupported(value or "unknown")
        return value

    def get_credential(self, provider_id: str) -> tuple[str | None, str]:
        provider_id = self._validate_provider(provider_id)
        env_name = PROVIDER_ENV_KEYS[provider_id]
        stored, keyring_available = self._read_secure_credential(provider_id)
        if stored:
            return str(stored), "secure_store"
        env_value = str(os.getenv(env_name, "")).strip()
        if env_value:
            return env_value, "environment"
        return None, "unavailable" if not keyring_available else "none"

    def _read_secure_credential(self, provider_id: str) -> tuple[str | None, bool]:
        if self._keyring is None:
            return None, False
        try:
            return self._keyring.get_password(KEYRING_SERVICE, provider_id), True
        except Exception as exc:  # Do not expose backend details to callers.
            # The exception type is useful for diagnostics but the credential
            # itself is never included in the message.
            logger.warning("news credential backend unavailable: %s", type(exc).__name__)
            return None, False

    def credential_status(self, provider_id: str) -> dict[str, Any]:
        provider_id = self._validate_provider(provider_id)
        stored, secure_storage_available = self._read_secure_credential(provider_id)
        env_value = str(os.getenv(PROVIDER_ENV_KEYS[provider_id], "")).strip()
        if stored:
            origin = "secure_store"
        elif env_value:
            origin = "environment"
        else:
            origin = "none" if secure_storage_available else "unavailable"
        return {
            "configured": bool(stored or env_value),
            "source": origin,
            "envName": PROVIDER_ENV_KEYS[provider_id],
            "secureStorageAvailable": secure_storage_available,
        }

    def set_credential(self, provider_id: str, value: str) -> None:
        provider_id = self._validate_provider(provider_id)
        credential = str(value or "").strip()
        if not credential or len(credential) > 512:
            raise ValueError("密钥不能为空且长度不能超过 512 个字符")
        if self._keyring is None:
            raise CredentialStoreUnavailable("操作系统凭据库不可用")
        try:
            self._keyring.set_password(KEYRING_SERVICE, provider_id, credential)
        except Exception as exc:
            raise CredentialStoreUnavailable("操作系统凭据库不可用") from exc

    def delete_credential(self, provider_id: str) -> None:
        provider_id = self._validate_provider(provider_id)
        if self._keyring is None:
            raise CredentialStoreUnavailable("操作系统凭据库不可用")
        try:
            self._keyring.delete_password(KEYRING_SERVICE, provider_id)
        except Exception as exc:
            # keyring uses PasswordDeleteError for an absent entry. Treat it as
            # an idempotent delete, but surface all other backend failures.
            if type(exc).__name__ not in {"PasswordDeleteError", "NotFoundError"}:
                raise CredentialStoreUnavailable("操作系统凭据库不可用") from exc

    def get_daily_limit(self, provider_id: str) -> int:
        provider_id = self._validate_provider(provider_id)
        self._ensure_database()
        with self._lock, closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                "SELECT daily_limit FROM news_provider_settings WHERE provider_id = ?",
                (provider_id,),
            ).fetchone()
        return max(1, min(1000, int(row[0]))) if row else DEFAULT_PAID_DAILY_LIMIT

    def set_daily_limit(self, provider_id: str, daily_limit: int) -> int:
        provider_id = self._validate_provider(provider_id)
        try:
            normalized = max(1, min(1000, int(daily_limit)))
        except (TypeError, ValueError) as exc:
            raise ValueError("每日调用上限必须是 1 到 1000 的整数") from exc
        self._ensure_database()
        now = self._now_fn()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        with self._lock, closing(sqlite3.connect(self.path, timeout=5)) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO news_provider_settings(provider_id, daily_limit, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(provider_id) DO UPDATE SET
                        daily_limit = excluded.daily_limit,
                        updated_at = excluded.updated_at
                    """,
                    (provider_id, normalized, now.astimezone(timezone.utc).isoformat()),
                )
        return normalized

    def usage(self, provider_id: str, *, day: str | None = None) -> UsageSnapshot:
        provider_id = self._validate_provider(provider_id)
        self._ensure_database()
        current = self._now_fn()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        usage_day = day or current.astimezone(timezone.utc).date().isoformat()
        with self._lock, closing(sqlite3.connect(self.path, timeout=5)) as connection:
            row = connection.execute(
                "SELECT calls FROM news_provider_usage WHERE provider_id = ? AND usage_day = ?",
                (provider_id, usage_day),
            ).fetchone()
        return UsageSnapshot(provider_id, usage_day, int(row[0]) if row else 0, self.get_daily_limit(provider_id))

    def reserve_call(self, provider_id: str, *, amount: int = 1) -> UsageSnapshot | None:
        """Atomically reserve calls; return None when the daily cap is reached."""
        provider_id = self._validate_provider(provider_id)
        try:
            requested = max(1, int(amount))
        except (TypeError, ValueError) as exc:
            raise ValueError("调用次数必须是正整数") from exc
        self._ensure_database()
        current = self._now_fn()
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        usage_day = current.astimezone(timezone.utc).date().isoformat()
        limit = self.get_daily_limit(provider_id)
        with self._lock, closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT calls FROM news_provider_usage WHERE provider_id = ? AND usage_day = ?",
                (provider_id, usage_day),
            ).fetchone()
            used = int(row[0]) if row else 0
            if used + requested > limit:
                connection.rollback()
                return None
            connection.execute(
                """
                INSERT INTO news_provider_usage(provider_id, usage_day, calls)
                VALUES (?, ?, ?)
                ON CONFLICT(provider_id, usage_day) DO UPDATE SET calls = calls + excluded.calls
                """,
                (provider_id, usage_day, requested),
            )
            connection.commit()
        return UsageSnapshot(provider_id, usage_day, used + requested, limit)


_DEFAULT_STORE: NewsProviderStore | None = None


def get_news_provider_store() -> NewsProviderStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = NewsProviderStore()
    return _DEFAULT_STORE
