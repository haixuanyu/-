"""Agent Web Search 工具及其运行时依赖。"""

import asyncio
import logging
from dataclasses import dataclass, field

from pydantic_ai import RunContext

from app.search.client import DDGSSearchClient
from app.search.schemas import (
    SearchCall,
    SearchTrace,
)


logger = logging.getLogger(__name__)


@dataclass
class ReportAgentDeps:
    """一次 Agent 运行所需要的外部依赖。"""

    search_client: DDGSSearchClient

    search_trace: SearchTrace = field(
        default_factory=SearchTrace
    )


async def web_search(
    ctx: RunContext[ReportAgentDeps],
    query: str,
) -> SearchCall:
    """搜索必要的公开网络背景信息。

    仅在数据库和确定性统计不足以解释背景时使用。
    """

    try:
        results = await asyncio.to_thread(
            ctx.deps.search_client.search,
            query,
        )
        # ================================================
        # 给本次报告中的搜索结果分配唯一 source_id
        # ================================================

        existing_result_count = sum(
            len(call.results)
            for call in ctx.deps.search_trace.calls
        )

        numbered_results = [
            result.model_copy(
                update={
                    "source_id": (
                        f"S{existing_result_count + index + 1}"
                    )
                }
            )
            for index, result in enumerate(results)
        ]

        call = SearchCall(
            query=query,
            success=True,
            results=numbered_results,
        )

        ctx.deps.search_trace.calls.append(
            call
        )

        logger.info(
            "Web Search success query=%r results=%s",
            query,
            len(numbered_results),
        )

        return call

    except Exception as exc:
        logger.exception(
            "Web Search failed query=%r",
            query,
        )

        call = SearchCall(
            query=query,
            success=False,
            results=[],
            error=str(exc),
        )

        ctx.deps.search_trace.calls.append(
            call
        )

        return call