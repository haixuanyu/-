import unittest

from app.rendering.evidence import cited_evidence_items
from app.search.schemas import EvidenceFinding, SearchCall, SearchEvidence, SearchResult


def _result(source_id: str, title: str) -> SearchResult:
    return SearchResult(
        source_id=source_id,
        title=title,
        url=f"https://example.com/{source_id}",
        snippet="snippet",
        source_domain="example.com",
    )


class CitedEvidenceItemsTests(unittest.TestCase):
    def test_excludes_unreferenced_search_results(self) -> None:
        search = SearchEvidence(
            used=True,
            calls=[
                SearchCall(query="query", success=True, results=[_result("S1", "used"), _result("S2", "unused")]),
                SearchCall(query="duplicate", success=True, results=[_result("S1", "used duplicate"), _result("S3", "also used")]),
                SearchCall(query="failed", success=False, results=[_result("S4", "must not appear")]),
            ],
        )
        findings = [
            EvidenceFinding(claim="claim one", evidence_ids=["S1", "S3"]),
            EvidenceFinding(claim="claim two", evidence_ids=["S1"]),
        ]

        items = cited_evidence_items(findings, search)

        self.assertEqual([item.source_id for item in items], ["S1", "S3"])
        self.assertEqual([item.title for item in items], ["used", "also used"])

    def test_returns_no_sources_without_external_findings(self) -> None:
        search = SearchEvidence(
            used=True,
            calls=[SearchCall(query="query", success=True, results=[_result("S1", "not cited")])],
        )

        self.assertEqual(cited_evidence_items([], search), [])
