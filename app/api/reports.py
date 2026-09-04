import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Annotated
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from app.reporting.freshness import (
    calculate_freshness,
)
from app.config import get_settings
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
)
from app.reporting.generation import (
    GenerationResult,
    ReportGenerationTimeout,
    generate_report_if_needed,
)
from sqlmodel import Session
from app.reporting.registry import (
    REPORT_SOURCE_KEYS,
    get_report_registry,
)
from app.database import get_session

from app.sources.eia.mapper import (
    map_eia_report,
)
from app.rendering.registry import (
    get_report_mapper,
)

from app.reporting.repository import (
    count_generated_reports,
    get_generated_report,
    list_generated_reports,
)
from app.reporting.repository import (
    get_latest_generated_report,
)

from app.reporting.schemas import (
    ReportHistoryResponse,
    SavedReportResponse,
)
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse

from app.rendering.html import (
    render_report_html,
)
from app.rendering.markdown import (
    build_markdown_report_response,
    render_report_markdown,
)

from app.rendering.schemas import (
    ReportIR,
    MarkdownReportResponse,
    ReportRenderMeta,
)


logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/reports",
    tags=["reports"],
)


# ============================================================
# Registry
# ============================================================


# Constructing a pydantic-ai DeepSeek provider validates the API key.  A
# missing key must not prevent ``server.main`` from serving the dashboard,
# because read-only charts/maps/history are deliberately useful in
# database-only demo mode.  Keep the initialization error private and turn it
# into a clear 503 only when a caller requests an AI-backed operation.
def _model_key_is_configured() -> bool:
    if os.getenv("DEEPSEEK_API_KEY", "").strip():
        return True
    # Direct imports of ``app.api.reports`` do not go through
    # ``server.main``'s load_dotenv call; let Pydantic read the configured
    # env-file in that case.  An explicitly empty process value still wins,
    # so tests/operators can intentionally disable the model.
    try:
        return bool(get_settings().deepseek_api_key.strip())
    except Exception:
        return False


if not _model_key_is_configured():
    report_registry = None
    _report_registry_error: Exception | None = RuntimeError("DEEPSEEK_API_KEY is not configured")
    logger.warning("AI 报表服务未配置，生成接口将以降级状态响应：missing_api_key")
else:
    try:
        report_registry = get_report_registry()
        _report_registry_error = None
    except Exception as exc:  # pragma: no cover - depends on local model config
        report_registry = None
        _report_registry_error = exc
        logger.warning("AI 报表服务未配置，生成接口将以降级状态响应：%s", type(exc).__name__)


# ============================================================
# Database Session
# ============================================================

SessionDependency = Annotated[
    Session,
    Depends(get_session),
]


def _require_report_source(source: str):
    if report_registry is None:
        if source not in REPORT_SOURCE_KEYS:
            raise HTTPException(status_code=404, detail="未知简报数据源")
        # Read-only history/latest routes only need the canonical source key.
        # Generation/render routes call _require_report_service below.
        return None
    try:
        return report_registry.get(source)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知简报数据源") from exc


def _require_report_service(source: str):
    """Return a model-backed source or expose a safe configuration 503."""
    service = _require_report_source(source)
    if service is None:
        raise HTTPException(
            status_code=503,
            detail="AI 简报服务未配置，请设置 DEEPSEEK_API_KEY 后重启后端",
        )
    return service


def _generation_error_payload(exc: BaseException) -> dict[str, str]:
    if isinstance(exc, (ReportGenerationTimeout, TimeoutError)):
        return {
            "code": "generation_timeout",
            "message": "AI 简报生成超时，请稍后重试",
        }
    if isinstance(exc, SQLAlchemyError):
        return {
            "code": "database_error",
            "message": "简报数据库操作失败，请稍后重试",
        }
    if isinstance(exc, (ValidationError, ValueError)):
        return {
            "code": "ai_validation_error",
            "message": "AI 简报结果校验失败，请稍后重试",
        }
    return {
        "code": "ai_error",
        "message": "AI 简报生成失败，请稍后重试",
    }


def _generation_http_exception(exc: BaseException) -> HTTPException:
    payload = _generation_error_payload(exc)
    status_code = {
        "generation_timeout": 504,
        "database_error": 500,
        "ai_validation_error": 502,
        "ai_error": 502,
    }[payload["code"]]
    return HTTPException(status_code=status_code, detail=payload["message"])


def _saved_report_response(report) -> SavedReportResponse:
    return SavedReportResponse(
        id=report.id,
        source=report.source,
        data_as_of=report.data_as_of,
        generated_at=report.generated_at,
        freshness=calculate_freshness(
            source=report.source,
            data_as_of=report.data_as_of,
        ),
        report=report.report_response,
    )


def _render_saved_report(report) -> HTMLResponse:
    report_ir = ReportIR.model_validate(report.report_ir)
    meta = ReportRenderMeta(
        data_as_of=report.data_as_of,
        generated_at=report.generated_at,
        freshness=calculate_freshness(
            source=report.source,
            data_as_of=report.data_as_of,
        ),
    )
    return HTMLResponse(
        content=render_report_html(report_ir, meta)
    )


def _render_saved_report_markdown(report) -> MarkdownReportResponse:
    report_ir = ReportIR.model_validate(report.report_ir)
    meta = ReportRenderMeta(
        data_as_of=report.data_as_of,
        generated_at=report.generated_at,
        freshness=calculate_freshness(
            source=report.source,
            data_as_of=report.data_as_of,
        ),
    )
    return build_markdown_report_response(report_ir, meta)


def _transient_report_meta(source: str, data_as_of) -> ReportRenderMeta:
    generated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    return ReportRenderMeta(
        data_as_of=data_as_of,
        generated_at=generated_at,
        freshness=calculate_freshness(source=source, data_as_of=data_as_of),
    )


# ============================================================
# Generate Report
# ============================================================

@router.post(
    "/{source}/generate",
    response_model=GenerationResult,
)
async def generate_report(
    source: str,
    session: SessionDependency,
    force: bool = False,
):

    _require_report_service(source)
    try:
        return await generate_report_if_needed(
            source=source,
            session=session,
            force=force,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Synchronous report generation failed source=%s", source)
        raise _generation_http_exception(exc) from exc


def _sse_event(event: str, payload: dict) -> str:
    """Encode one Server-Sent Event without losing non-ASCII Markdown text."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


async def _stream_report_generation(
    *,
    source: str,
    session: Session,
    force: bool,
) -> AsyncIterator[str]:
    """Stream native AI output while the validated report is being generated."""
    generation_task: asyncio.Task[None] | None = None
    try:
        yield _sse_event(
            "status",
            {"status": "generating", "message": "正在生成简报"},
        )

        text_queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue(maxsize=256)
        heartbeat_seconds = get_settings().report_stream_heartbeat_seconds

        async def publish_ai_text(text: str) -> None:
            await text_queue.put(("text", text))

        async def run_generation() -> None:
            try:
                result = await generate_report_if_needed(
                    source=source,
                    session=session,
                    force=force,
                    on_text=publish_ai_text,
                )
                await text_queue.put(("result", result))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await text_queue.put(("error", exc))

        generation_task = asyncio.create_task(run_generation())
        ai_text_sent = False
        preview_started = False

        while True:
            try:
                event_type, payload = await asyncio.wait_for(
                    text_queue.get(),
                    timeout=heartbeat_seconds,
                )
            except asyncio.TimeoutError:
                # SSE comments keep proxies and browsers from treating a slow
                # model/search call as a dead connection.  The frontend does
                # not need to render comments.
                yield ": keep-alive\n\n"
                continue
            if event_type == "text":
                if not preview_started:
                    preview_started = True
                    yield _sse_event(
                        "status",
                        {"status": "streaming", "message": "AI 正在实时输出"},
                    )
                    for character in "## AI 实时分析\n\n":
                        yield _sse_event("token", {"text": character})
                        await asyncio.sleep(0)
                ai_text_sent = True
                for character in str(payload):
                    yield _sse_event("token", {"text": character})
                    await asyncio.sleep(0)
                continue
            if event_type == "error":
                if isinstance(payload, BaseException):
                    raise payload
                raise RuntimeError("简报生成失败")
            result = payload
            break

        if not isinstance(result, GenerationResult):
            raise RuntimeError("简报生成完成，但返回结果格式无效")
        if result.status == "no_data":
            yield _sse_event(
                "complete",
                {
                    "result": result.model_dump(mode="json"),
                    "markdownLength": 0,
                },
            )
            return

        report = (
            get_generated_report(
                session,
                source=source,
                report_id=result.report_id,
            )
            if result.report_id is not None
            else get_latest_generated_report(session, source=source)
        )
        if report is None:
            raise RuntimeError("简报已生成，但没有找到可输出的报告版本")

        report_ir = ReportIR.model_validate(report.report_ir)
        meta = ReportRenderMeta(
            data_as_of=report.data_as_of,
            generated_at=report.generated_at,
            freshness=calculate_freshness(
                source=report.source,
                data_as_of=report.data_as_of,
            ),
        )
        markdown = render_report_markdown(report_ir, meta)
        if not ai_text_sent:
            yield _sse_event(
                "status",
                {"status": "streaming", "message": "报告已生成，正在输出 Markdown"},
            )
        yield _sse_event(
            "meta",
            {
                "source": report.source,
                "reportId": report.id,
                "dataAsOf": report.data_as_of.isoformat() if report.data_as_of else None,
                "generatedAt": report.generated_at.isoformat() if report.generated_at else None,
                "freshness": meta.freshness.model_dump(mode="json"),
            },
        )

        if not ai_text_sent:
            for character in markdown:
                yield _sse_event("token", {"text": character})
                await asyncio.sleep(0)

        yield _sse_event(
            "complete",
            {
                "result": result.model_dump(mode="json"),
                "markdownLength": len(markdown),
            },
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            rollback()
        logger.exception("Streaming report generation failed source=%s", source)
        yield _sse_event(
            "error",
            _generation_error_payload(exc),
        )
    finally:
        if generation_task is not None:
            if not generation_task.done():
                generation_task.cancel()
            try:
                await generation_task
            except asyncio.CancelledError:
                pass
        close = getattr(session, "close", None)
        if callable(close):
            close()


@router.post(
    "/{source}/generate/stream",
    response_class=StreamingResponse,
)
async def generate_report_stream(
    source: str,
    session: SessionDependency,
    force: bool = False,
) -> StreamingResponse:
    _require_report_service(source)

    return StreamingResponse(
        _stream_report_generation(
            source=source,
            session=session,
            force=force,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{source}/history/{report_id}",
    response_model=SavedReportResponse,
)
def get_historical_report(
    source: str,
    report_id: int,
    session: SessionDependency,
) -> SavedReportResponse:
    _require_report_source(source)
    report = get_generated_report(
        session,
        source=source,
        report_id=report_id,
    )
    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"没有找到 {source} 的历史简报 #{report_id}",
        )
    return _saved_report_response(report)

@router.post(
    "/eia/render",
    response_class=HTMLResponse,
)
async def render_eia_report(
    session: SessionDependency,
):

    service = _require_report_service("eia")

    response = await service.generate_report(
        session
    )

    report_ir = map_eia_report(
        response
    )

    html = render_report_html(
        report_ir,
        _transient_report_meta("eia", service.extract_data_as_of(response)),
    )

    return HTMLResponse(
        html
    )
#目前开发留着、前端不调用
@router.post(
    "/{source}/render",
    response_class=HTMLResponse,
)
async def render_report(
    source: str,
    session: SessionDependency,
) -> HTMLResponse:
    report_source = _require_report_service(source)
    try:
        mapper = get_report_mapper(source)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未知简报数据源") from exc

    response = (
        await report_source.generate_report(
            session
        )
    )

    report_ir = mapper(
        response
    )

    html = render_report_html(
        report_ir,
        _transient_report_meta(source, report_source.extract_data_as_of(response)),
    )

    return HTMLResponse(
        html
    )


@router.get(
    "/{source}/history",
    response_model=ReportHistoryResponse,
)
def get_report_history(
    source: str,
    session: SessionDependency,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> ReportHistoryResponse:
    _require_report_source(source)

    reports = list_generated_reports(
        session,
        source=source,
        offset=offset,
        limit=limit,
    )
    return ReportHistoryResponse(
        source=source,
        total=count_generated_reports(session, source=source),
        offset=offset,
        limit=limit,
        items=[_saved_report_response(report) for report in reports],
    )


@router.get(
    "/{source}/history/{report_id}/render",
    response_class=HTMLResponse,
)
def render_historical_report(
    source: str,
    report_id: int,
    session: SessionDependency,
) -> HTMLResponse:
    _require_report_source(source)

    report = get_generated_report(
        session,
        source=source,
        report_id=report_id,
    )
    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"没有找到 {source} 的历史简报 #{report_id}",
        )

    return _render_saved_report(report)


@router.get(
    "/{source}/history/{report_id}/markdown/render",
    response_model=MarkdownReportResponse,
)
def render_historical_report_markdown(
    source: str,
    report_id: int,
    session: SessionDependency,
) -> MarkdownReportResponse:
    _require_report_source(source)

    report = get_generated_report(
        session,
        source=source,
        report_id=report_id,
    )
    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"没有找到 {source} 的历史简报 #{report_id}",
        )

    return _render_saved_report_markdown(report)


@router.get(
    "/{source}/latest",
    response_model=SavedReportResponse,
)
def get_latest_report(
    source: str,
    session: SessionDependency,
) -> SavedReportResponse:

    _require_report_source(source)

    report = get_latest_generated_report(
        session,
        source=source,
    )

    if report is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"还没有生成过 {source} 简报"
            ),
        )
    return _saved_report_response(report)

@router.get(
    "/{source}/latest/render",
    response_class=HTMLResponse,
)
def render_latest_report(
    source: str,
    session: SessionDependency,
) -> HTMLResponse:

    _require_report_source(source)

    # ================================================
    # 1. 查询最近一次生成的报告
    # ================================================

    report = get_latest_generated_report(
        session,
        source=source,
    )

    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"还没有生成过 {source} 简报",
        )

    return _render_saved_report(report)


@router.get(
    "/{source}/latest/markdown",
    response_class=PlainTextResponse,
)
def render_latest_report_markdown(
    source: str,
    session: SessionDependency,
) -> PlainTextResponse:
    _require_report_source(source)
    report = get_latest_generated_report(session, source=source)
    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"还没有生成过 {source} 简报",
        )

    report_ir = ReportIR.model_validate(report.report_ir)
    meta = ReportRenderMeta(
        data_as_of=report.data_as_of,
        generated_at=report.generated_at,
        freshness=calculate_freshness(
            source=report.source,
            data_as_of=report.data_as_of,
        ),
    )
    return PlainTextResponse(
        render_report_markdown(report_ir, meta),
        media_type="text/markdown",
    )


@router.get(
    "/{source}/latest/markdown/render",
    response_model=MarkdownReportResponse,
)
def render_latest_report_markdown_with_charts(
    source: str,
    session: SessionDependency,
) -> MarkdownReportResponse:
    _require_report_source(source)
    report = get_latest_generated_report(session, source=source)
    if report is None:
        raise HTTPException(
            status_code=404,
            detail=f"还没有生成过 {source} 简报",
        )

    return _render_saved_report_markdown(report)
