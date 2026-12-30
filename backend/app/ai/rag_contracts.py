"""Strongly typed Pydantic v2 contracts for Phase 4.4 Knowledge Base & Hybrid RAG."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


RetrievalMode = Literal[
    "KEYWORD_ONLY_PGVECTOR_UNAVAILABLE",
    "HYBRID_PGVECTOR",
]


class RAGModelAnswerOutput(BaseModel):
    """Strict structured output returned by LLMGateway for grounded policy answers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    answer: str = Field(min_length=5, max_length=2500)
    cited_chunk_ids: list[str] = Field(default_factory=list, max_length=10)
    insufficient_evidence: bool = False
    conflicting_evidence_notes: list[str] = Field(default_factory=list, max_length=5)
    recommended_officer_action: str = Field(min_length=5, max_length=400)

    @field_validator("answer", "recommended_officer_action", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            trimmed = value.strip()
            return trimmed if trimmed else None
        return value

    @field_validator("cited_chunk_ids", "conflicting_evidence_notes")
    @classmethod
    def _dedupe_list(cls, items: list[str]) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for item in items:
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                out.append(cleaned[:240])
        return out


class RetrievedChunkEvidence(BaseModel):
    """Verified evidence chunk returned by the retriever (never fabricated by LLM)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    chunk_id: str
    document_id: str
    source_key: str
    title: str
    version: int
    status: str
    department_id: str | None
    category_id: str | None
    source_origin: str
    is_synthetic: bool
    access_scope: str
    excerpt: str
    score: float = Field(ge=0.0)
    retrieval_source: Literal["KEYWORD_FTS", "KEYWORD_LEXICAL", "VECTOR_PGVECTOR", "HYBRID_RRF"]


class HistoricalCaseEvidence(BaseModel):
    """RBAC-scoped, PII-redacted similar historical grievance retrieved from case memory."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grievance_id: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str
    status: str
    priority: str
    sla_days: int
    resolution_actor: str
    data_origin: str
    complaint_excerpt: str
    resolution_excerpt: str | None = None
    score: float = Field(ge=0.0)
    retrieval_source: Literal[
        "HISTORICAL_FTS", "HISTORICAL_LEXICAL", "HISTORICAL_VECTOR", "HISTORICAL_HYBRID_RRF"
    ]
