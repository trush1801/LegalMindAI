"""Schemas for document Q&A candidates, verifier decisions, and released citations."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing_extensions import Annotated


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


ChunkId = Annotated[str, StringConstraints(min_length=1, max_length=128)]
ClaimText = Annotated[str, StringConstraints(min_length=1, max_length=1200)]


class DraftClaim(StrictModel):
    text: ClaimText
    kind: Literal["document_fact", "interpretation", "risk"]
    chunk_ids: list[ChunkId] = Field(min_length=1, max_length=6)


class AnswerDraft(StrictModel):
    scope: Literal["full", "partial", "insufficient"]
    claims: list[DraftClaim] = Field(max_length=12)


ClaimType = Literal[
    "amount", "date", "duration", "percentage", "party", "payment", "termination",
    "penalty", "liability", "confidentiality", "jurisdiction", "renewal",
    "rights_and_obligations", "legal_interpretation", "risk", "other",
]


class ExtractedClaim(StrictModel):
    claim_id: str
    text: ClaimText
    claim_type: ClaimType
    atomic: bool


class ClaimAuditItem(StrictModel):
    claim_id: str
    claim_type: ClaimType
    atomic: bool


class ClaimAudit(StrictModel):
    claims: list[ClaimAuditItem] = Field(max_length=12)


class ClaimStatus(str, Enum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    AMBIGUOUS = "AMBIGUOUS"


class EvidenceQuote(StrictModel):
    chunk_id: ChunkId
    source_excerpt: Annotated[str, StringConstraints(min_length=1, max_length=1600)]


SemanticFailure = Literal[
    "MISSING_EVIDENCE", "INVALID_CITATION", "FACTUAL_MISMATCH", "INCORRECT_DATE", "INCORRECT_AMOUNT",
    "INCORRECT_PARTY", "OBLIGATION_MISMATCH", "CONDITION_OMITTED", "EXCEPTION_OMITTED",
    "SEMANTIC_MISMATCH", "CROSS_CLAUSE_CONFLICT",
]


class SemanticClaimDecision(StrictModel):
    claim_id: str
    status: Literal["SUPPORTED", "CONTRADICTED", "INSUFFICIENT_EVIDENCE", "AMBIGUOUS"]
    reason: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    failure_category: SemanticFailure | None = None
    evidence: list[EvidenceQuote] = Field(max_length=6)


class SemanticReview(StrictModel):
    claims: list[SemanticClaimDecision] = Field(max_length=12)
    scope: Literal["full", "partial", "insufficient", "incomplete"]


class Citation(BaseModel):
    citation_id: str
    claim_id: str
    document_id: str
    chunk_id: str
    chunk_index: int | None = None
    page_number: int | None = None
    section_title: str | None = None
    source_excerpt: str
    source_language: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    validation_status: ClaimStatus


class ClaimResult(BaseModel):
    claim_id: str
    claim: str
    claim_type: ClaimType
    status: ClaimStatus
    reason: str
    failure_category: SemanticFailure | None = None
    expected_value: str | None = None
    generated_value: str | None = None
    evidence: list[Citation] = Field(default_factory=list)


class ValidationResult(BaseModel):
    validation_passed: bool = False
    validation_status: Literal["verified", "partially_supported", "insufficient_evidence", "unable_to_verify"]
    reason: str
    total_claims: int = 0
    supported_claims: int = 0
    contradicted_claims: int = 0
    unsupported_claims: int = 0
    citation_coverage: float = 0.0
    claims: list[ClaimResult] = Field(default_factory=list)
    requires_regeneration: bool = False
