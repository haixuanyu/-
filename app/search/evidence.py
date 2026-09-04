from typing import Protocol

from pydantic_ai import (
    ModelRetry,
    RunContext,
)

from app.search.schemas import (
    EvidenceFinding,
)
from app.search.tool import (
    ReportAgentDeps,
)


class HasExternalFindings(Protocol):
    external_findings: list[
        EvidenceFinding
    ]


def validate_evidence_output(
    ctx: RunContext[ReportAgentDeps],
    data: HasExternalFindings,
):
    """验证模型引用的 evidence_ids 是否真实存在。"""

    # ================================================
    # 1. 收集真实 source_id
    # ================================================

    valid_source_ids = {
        result.source_id
        for call in ctx.deps.search_trace.calls
        if call.success
        for result in call.results
        if result.source_id is not None
    }

    # ================================================
    # 2. 检查模型引用
    # ================================================

    for finding in data.external_findings:

        invalid_ids = [
            source_id
            for source_id in finding.evidence_ids
            if source_id not in valid_source_ids
        ]

        if invalid_ids:
            raise ModelRetry(
                "external_findings 引用了不存在的 "
                f"evidence_ids: {invalid_ids}。"
                "只能使用 Web Search 实际返回的 "
                "source_id。"
            )

    return data