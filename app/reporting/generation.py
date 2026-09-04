import asyncio
import logging
from datetime import date
from weakref import WeakKeyDictionary

from typing import Literal
from app.reporting.agent_stream import TextStreamCallback

from pydantic import BaseModel
from sqlmodel import Session

from app.reporting.repository import (
    create_generated_report,
    get_latest_generated_report,
)
from app.reporting.registry import get_report_registry
from app.reporting.source import ReportDataUnavailable
from app.config import get_settings

from app.rendering.registry import (
    get_report_mapper,
)


logger = logging.getLogger(__name__)


class GenerationResult(BaseModel):
    source: str

    status: Literal[
        "generated",
        "skipped",
        "no_data",
    ]

    message: str

    report_id: int | None = None


_generation_locks: WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    dict[str, asyncio.Lock],
] = WeakKeyDictionary()


def _get_generation_lock(source: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    source_locks = _generation_locks.setdefault(loop, {})
    return source_locks.setdefault(source, asyncio.Lock())


def has_new_source_data(
    *,
    current_data_as_of: date | None,
    previous_data_as_of: date | None,
    current_source_revision: str | None = None,
    previous_source_revision: str | None = None,
) -> bool:

    # 源数据库连时间都没有
    if current_data_as_of is None:
        return False

    # 从来没有生成过报告
    if previous_data_as_of is None:
        return True

    if current_data_as_of > previous_data_as_of:
        return True

    # A nullable revision keeps old rows compatible while ensuring they are
    # refreshed once.  A changed revision also catches same-day corrections.
    if current_source_revision is None:
        return False
    return current_source_revision != previous_source_revision


class ReportGenerationTimeout(TimeoutError):
    """The complete source-to-report operation exceeded its time budget."""

async def generate_report_if_needed(
    *,
    source: str,
    session: Session,
    force: bool = False,
    on_text: TextStreamCallback | None = None,
) -> GenerationResult:

    timeout = get_settings().report_generation_timeout_seconds
    try:
        async with asyncio.timeout(timeout):
            async with _get_generation_lock(source):
                kwargs = {
                    "source": source,
                    "session": session,
                    "force": force,
                }
                if on_text is not None:
                    kwargs["on_text"] = on_text
                return await _generate_report_if_needed_unlocked(
                    **kwargs,
                )
    except TimeoutError as exc:
        _rollback_session(session)
        raise ReportGenerationTimeout(
            f"{source} 简报生成超时，请稍后重试"
        ) from exc
    except asyncio.CancelledError:
        _rollback_session(session)
        raise


def _rollback_session(session: Session) -> None:
    rollback = getattr(session, "rollback", None)
    if callable(rollback):
        rollback()


async def _generate_report_if_needed_unlocked(
    *,
    source: str,
    session: Session,
    force: bool = False,
    on_text: TextStreamCallback | None = None,
) -> GenerationResult:

    # ================================================
    # 1. 找 Source
    # ================================================
    report_source=get_report_registry().get(source)


    mapper = get_report_mapper(
        source
    )


    # ================================================
    # 2. 准备一次确定性输入并计算版本
    # ================================================
    try:
        prepared = report_source.prepare_report(session)
    except ReportDataUnavailable as exc:
        _rollback_session(session)
        return GenerationResult(
            source=source,
            status="no_data",
            message=str(exc) or "当前没有可用于生成简报的数据",
        )
    except asyncio.CancelledError:
        _rollback_session(session)
        raise
    except Exception:
        _rollback_session(session)
        logger.exception("Report input preparation failed source=%s", source)
        raise

    if prepared is None:
        _rollback_session(session)
        return GenerationResult(
            source=source,
            status="no_data",
            message="当前没有可用于生成简报的数据",
        )

    current_data_as_of = prepared.data_as_of


    # ================================================
    # 3. 查询最近一份已生成报告
    # ================================================

    try:
        latest_report = get_latest_generated_report(
            session,
            source=source,
        )
    except asyncio.CancelledError:
        _rollback_session(session)
        raise
    except Exception:
        _rollback_session(session)
        logger.exception("Report history lookup failed source=%s", source)
        raise


    previous_data_as_of = (
        latest_report.data_as_of
        if latest_report is not None
        else None
    )


    # ================================================
    # 4. 判断是否有新数据
    # ================================================

    has_new_data = has_new_source_data(
        current_data_as_of=current_data_as_of,
        previous_data_as_of=previous_data_as_of,
        current_source_revision=prepared.source_revision,
        previous_source_revision=(
            latest_report.source_revision
            if latest_report is not None
            else None
        ),
    )


    if (
        not force
        and not has_new_data
    ):
        # The read above may have opened a transaction.  Do not leave it
        # attached to the request/session when no model call is needed.
        _rollback_session(session)
        return GenerationResult(
            source=source,
            status="skipped",
            message=(
                "源数据没有更新，跳过简报生成"
            ),
            report_id=(
                latest_report.id
                if latest_report
                else None
            ),
        )


    # ================================================
    # 5. 真正调用 Source Service
    # ================================================

    # All information needed by the model is now in memory.  End the read
    # transaction before waiting on the external model/search services.
    _rollback_session(session)
    try:
        if on_text is None:
            response = await report_source.generate_report(
                session,
                prepared=prepared,
            )
        else:
            response = await report_source.generate_report(
                session,
                on_text=on_text,
                prepared=prepared,
            )


    # ================================================
    # 6. 确认报告实际数据时间
    # ================================================

        data_as_of = report_source.extract_data_as_of(response)
        if data_as_of != prepared.data_as_of:
            raise RuntimeError(
                "简报输入在生成过程中发生变化，请重试"
            )


    # ================================================
    # 7. 转 ReportIR
    # ================================================

        report_ir = mapper(response)


    # ================================================
    # 8. 保存
    # ================================================

        saved_report = create_generated_report(
            session,
            source=source,
            data_as_of=data_as_of,
            source_revision=prepared.source_revision,
            report_response=response.model_dump(mode="json"),
            report_ir=report_ir.model_dump(mode="json"),
        )
    except asyncio.CancelledError:
        _rollback_session(session)
        raise
    except Exception:
        _rollback_session(session)
        logger.exception("Report generation failed source=%s", source)
        raise


    return GenerationResult(
        source=source,
        status="generated",
        message="简报生成成功",
        report_id=saved_report.id,
    )
