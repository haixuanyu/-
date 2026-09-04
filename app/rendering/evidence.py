from collections.abc import Iterable
from urllib.parse import urlparse

from app.rendering.schemas import EvidenceItem
from app.search.schemas import EvidenceFinding, SearchEvidence


def is_safe_http_url(url: str | None) -> bool:
    parsed = urlparse(str(url or "").strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def cited_evidence_items(
    findings: Iterable[EvidenceFinding],
    search: SearchEvidence,
) -> list[EvidenceItem]:
    """Return only successful search results explicitly cited by a finding."""

    cited_ids = {
        source_id
        for finding in findings
        for source_id in finding.evidence_ids
    }
    if not cited_ids:
        return []

    seen_ids: set[str] = set()
    items: list[EvidenceItem] = []
    for call in search.calls:
        if not call.success:
            continue
        for result in call.results:
            source_id = result.source_id
            if (
                source_id is None
                or source_id not in cited_ids
                or source_id in seen_ids
                or not is_safe_http_url(result.url)
            ):
                continue
            seen_ids.add(source_id)
            items.append(
                EvidenceItem(
                    source_id=source_id,
                    title=result.title,
                    url=result.url,
                    source_domain=result.source_domain,
                )
            )
    return items
