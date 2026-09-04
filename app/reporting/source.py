from dataclasses import dataclass
from datetime import date
import hashlib
import json
from typing import Protocol
from app.reporting.agent_stream import TextStreamCallback
from pydantic import BaseModel
from sqlmodel import Session


REPORT_PIPELINE_VERSION = "briefing-v2"


class ReportDataUnavailable(ValueError):
    """Raised when a source has no usable input for a report."""


@dataclass(frozen=True)
class PreparedReport:
    """The immutable, deterministic input used by one report generation."""

    source: str
    report_input: BaseModel
    data_as_of: date
    source_revision: str

    @classmethod
    def from_input(
        cls,
        *,
        source: str,
        report_input: BaseModel,
        data_as_of: date,
    ) -> "PreparedReport":
        payload = {
            "pipeline": REPORT_PIPELINE_VERSION,
            "source": source,
            "data_as_of": data_as_of.isoformat(),
            "input": report_input.model_dump(mode="json"),
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return cls(
            source=source,
            report_input=report_input,
            data_as_of=data_as_of,
            source_revision=hashlib.sha256(canonical).hexdigest(),
        )


class ReportSource(Protocol):
    """一个类想成为“简报数据源”，至少必须提供什么能力？"""
    key: str

    def prepare_report(
        self,
        session: Session,
    ) -> PreparedReport | None:
        """读取并规范化一次简报所需的确定性输入。"""
        ...

    async def generate_report(
        self,
        session: Session,
        on_text: TextStreamCallback | None = None,
        *,
        prepared: PreparedReport | None = None,
    ) -> BaseModel:
        """真正生成简报；需要时把 AI 原生文本事件转发给调用方。"""
        ...

    def extract_data_as_of(
            self,
            report: BaseModel,
    ) -> date:
        """生成后确认这份报告实际用了哪天的数据"""
        ...

    def get_current_data_as_of(
        self,
        session: Session,
    ) -> date | None:
        """生成前快速检查数据库"""
        ...
