"""Data contracts for contractual risk findings and independent reviews."""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, StringConstraints
from typing_extensions import Annotated

from app.services.validation_schemas import StrictModel

Severity = Literal["informational", "low", "medium", "high", "critical"]
Confidence = Literal["HIGH", "MEDIUM", "LOW", "UNVERIFIABLE"]
FindingStatus = Literal["SUPPORTED", "REQUIRES_REVIEW", "POTENTIALLY_MISSING"]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=600)]


class RiskEvidence(BaseModel):
    document_id: str
    chunk_id: str
    vector_chunk_id: str | None = None
    clause_id: str
    clause_number: str | None
    sentence_id: str
    page_number: int | None
    section_title: str | None
    source_excerpt: str
    source_language: str
    char_start: int
    char_end: int
    surrounding_context: list[str] = Field(default_factory=list)


class SemanticCandidate(StrictModel):
    title: ShortText
    risk_type: ShortText
    clause_labels: list[ShortText] = Field(min_length=1, max_length=5)
    affected_party: ShortText
    description: ShortText
    why_it_matters: ShortText
    potential_impact: ShortText
    suggested_severity: Severity
    source_ids: list[ShortText] = Field(min_length=1, max_length=5)
    conditions: list[ShortText] = Field(max_length=5)
    exceptions: list[ShortText] = Field(max_length=5)
    assumptions: list[ShortText] = Field(max_length=5)
    mitigation: ShortText
    suggested_revision: Annotated[str, StringConstraints(max_length=600)]
    clarification_questions: list[ShortText] = Field(max_length=3)


class SemanticCandidates(StrictModel):
    candidates: list[SemanticCandidate] = Field(max_length=12)


class RiskVerdict(StrictModel):
    candidate_id: str
    verdict: Literal["SUPPORTED", "CONTRADICTED", "INSUFFICIENT_EVIDENCE", "AMBIGUOUS"]


class RiskReview(StrictModel):
    decisions: list[RiskVerdict] = Field(max_length=12)


class RiskFinding(BaseModel):
    risk_id: str
    document_id: str
    category: str
    risk_category: str
    risk_type: str
    risk_title: str
    risk_level: Severity
    risk_score: int
    score_contribution: int = 0
    clause_type: str
    clause_labels: list[str]
    clause_text: str = ""
    page_number: int | None = None
    section: str | None = None
    explanation: str
    contractual_concern: str
    commercial_impact: str
    severity_rationale: str = ""
    recommendation: str
    evidence: str = ""
    original_wording: str = ""
    identified_concern: str = ""
    potential_impact: str = ""
    suggested_improvement: str = ""
    source_evidence: list[RiskEvidence] = Field(default_factory=list)
    affected_party: str
    affected_party_role: str
    party_perspective: str
    confidence_level: Confidence
    evidence_validation: dict = Field(default_factory=dict)
    contradiction_status: Literal["CONFIRMED_TEXTUAL_CONFLICT", "POTENTIAL_CONFLICT", "RESOLVED_BY_PRECEDENCE", "NO_CONFLICT", "INSUFFICIENT_EVIDENCE"] | None = None
    score_reason: str = ""
    validation_status: FindingStatus
    rule_id: str | None = None
    rule_ids: list[str] = Field(default_factory=list)
    rule_versions: dict[str, str] = Field(default_factory=dict)
    conditions: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)
    detection_methods: list[str]
    assumptions: list[str] = Field(default_factory=list)
    severity_factors: dict = Field(default_factory=dict)
    absence_assessment: dict | None = None
    suggested_revision: str = ""
    clarification_questions: list[str] = Field(default_factory=list)
    requires_legal_review: bool
    analysis_version: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return self.model_dump(mode="json")


class RiskAnalysisResult(BaseModel):
    document_id: str
    overall_risk_score: int | None
    overall_risk_level: Severity
    total_risks_found: int
    risk_breakdown: dict[str, int]
    category_counts: dict[str, int]
    findings: list[RiskFinding]
    provisions: list[dict]
    disclaimer: str
    summary: str
    sub_scores: dict[str, int]
    perspective: str
    analysis_status: Literal["complete", "partial", "unverifiable"]
    stages: dict[str, str]
    limitations: list[str]
    extraction_coverage: dict
    analysis_version: str
    provider_calls: int
    labels_by_source: dict[str, list[str]] = Field(default_factory=dict, exclude=True)
