from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    source_id: str | None = None
    title: str
    url: str
    snippet: str
    source_domain: str


class SearchCall(BaseModel):
    query: str

    success: bool

    results: list[SearchResult] = Field(
        default_factory=list
    )

    error: str | None = None


class SearchTrace(BaseModel):
    calls: list[SearchCall] = Field(
        default_factory=list
    )

    @property
    def used(self) -> bool:
        return any(
            call.success and bool(call.results)
            for call in self.calls
        )


class SearchEvidence(BaseModel):
    used: bool

    calls: list[SearchCall]

class EvidenceFinding(BaseModel):
    claim: str

    evidence_ids: list[str] = Field(
        min_length=1
    )
