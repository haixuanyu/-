from pathlib import Path
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    from server.paths import resource_root
except ImportError:  # pragma: no cover - supports direct script execution
    from paths import resource_root

PROJECT_ROOT = resource_root()


class Settings(BaseSettings):
    # 数据库
    report_scheduler_enabled: bool = True

    report_scheduler_interval_minutes: int = Field(default=60, gt=0, le=1440)
    # Comma-separated source allowlist for the report scheduler.  None or a
    # blank value means every registered source.
    report_scheduler_sources: str | None = Field(
        default=None,
        validation_alias=AliasChoices("REPORT_SCHEDULER_SOURCES"),
    )
    database_url: str = Field(min_length=1)
    # The dashboard and map remain useful without an LLM key. Readiness marks
    # report generation as degraded instead of preventing the whole service
    # from starting during a local demo.
    deepseek_api_key: str = ""

    agent_protocol: Literal["openai", "anthropic"] = "openai"
    agent_model: str = Field(
        default="deepseek-v4-flash",
        validation_alias=AliasChoices(
            "AGENT_MODEL",
            "DEEPSEEK_MODEL",
        ),
    )
    report_generation_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        le=3600.0,
    )
    report_stream_heartbeat_seconds: float = Field(
        default=15.0,
        gt=0,
        le=300.0,
    )
    # News analysis has a deliberately small, independent model budget. An
    # explicit empty value keeps deployments that only configure AGENT_MODEL
    # backwards compatible; the default uses the fast chat model.
    news_analysis_model: str = Field(
        default="deepseek-chat",
        validation_alias=AliasChoices("NEWS_ANALYSIS_MODEL"),
    )
    news_analysis_max_documents: int = Field(default=16, ge=1, le=64)
    news_analysis_max_output_tokens: int = Field(default=1200, ge=256, le=4096)
    news_analysis_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    news_analysis_timeout_seconds: float = Field(default=12.0, gt=0.0, le=120.0)
    news_analysis_concurrency: int = Field(default=2, ge=1, le=8)
    news_analysis_stream_heartbeat_seconds: float = Field(default=3.0, gt=0.0, le=60.0)

    def get_report_scheduler_sources(self) -> tuple[str, ...] | None:
        """Return a de-duplicated scheduler allowlist.

        Source validation belongs to the scheduler because the registry is
        the single source of truth and may be replaced by tests or plugins.
        """
        if self.report_scheduler_sources is None or not self.report_scheduler_sources.strip():
            return None
        return tuple(dict.fromkeys(
            item.strip()
            for item in self.report_scheduler_sources.split(",")
            if item.strip()
        ))

    @field_validator("agent_model", mode="before")
    @classmethod
    def normalize_agent_model(cls, value: object) -> str:
        model = str(value or "").strip()
        if model.lower().startswith("deepseek:"):
            model = model.split(":", 1)[1].strip()
        if not model:
            raise ValueError("AGENT_MODEL/DEEPSEEK_MODEL 不能为空")
        return model

    @field_validator("news_analysis_model", mode="before")
    @classmethod
    def normalize_news_analysis_model(cls, value: object) -> str:
        model = str(value or "").strip()
        if model.lower().startswith("deepseek:"):
            model = model.split(":", 1)[1].strip()
        return model

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: object) -> str:
        url = str(value or "").strip()
        if not url:
            raise ValueError("DATABASE_URL 不能为空")
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        if not scheme or "://" not in url:
            raise ValueError("DATABASE_URL 必须包含数据库协议和地址")
        if scheme.startswith(("mysql", "postgres", "postgresql")) and not parsed.netloc:
            raise ValueError("DATABASE_URL 必须包含数据库主机地址")
        return url

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
