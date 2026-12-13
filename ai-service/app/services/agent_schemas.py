"""Bounded contracts for the internal document-assistant request."""

from typing import Literal

from pydantic import Field, StringConstraints, model_validator
from typing_extensions import Annotated

from app.services.validation_schemas import StrictModel

AgentName = Literal["rag_agent", "risk_agent", "summary_agent", "clause_agent"]
Intent = Literal[
    "DOCUMENT_QUESTION", "RISK_ANALYSIS", "DOCUMENT_SUMMARY", "CLAUSE_ANALYSIS", "MULTI_INTENT", "FOLLOW_UP",
    "CLARIFICATION_REQUIRED", "GENERAL_LEGAL_INFORMATION", "UNSUPPORTED_QUERY",
]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9:_-]{1,192}$")]
Language = Literal["en", "hi", "gu"]
Text = Annotated[str, StringConstraints(max_length=4000)]


class PreviousItem(StrictModel):
    text: Text
    source_ids: list[Identifier] = Field(default_factory=list, max_length=8)


class ConversationMessage(StrictModel):
    role: Literal["user", "assistant"]
    content: Text = ""
    claims: list[PreviousItem] = Field(default_factory=list, max_length=12)
    agents: list[AgentName] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def validate_role(self):
        if self.role == "assistant" and (self.content or not self.claims):
            raise ValueError("Assistant memory requires verified claim items.")
        if self.role == "user" and (self.claims or self.agents or not self.content):
            raise ValueError("User memory takes only question text.")
        return self


class ConversationContext(StrictModel):
    conversation_id: Identifier
    actor_id: Identifier
    document_id: Identifier
    revision: Identifier
    recent: list[ConversationMessage] = Field(default_factory=list, max_length=24)
    earlier_topics: list[Text] = Field(default_factory=list, max_length=16)
    earlier_claims: list[PreviousItem] = Field(default_factory=list, max_length=12)


class SourcePassage(StrictModel):
    chunk_id: Identifier
    original_text: Annotated[str, StringConstraints(min_length=1, max_length=2800)]
    chunk_index: int = Field(ge=0)
    page_number: int | None = Field(default=None, gt=0)
    section_title: str | None = Field(default=None, max_length=300)
    section: str | None = Field(default=None, max_length=300)
    language: str | None = Field(default=None, max_length=20)
    char_start: int | None = Field(default=None, ge=0)


class AnalysisRecord(StrictModel):
    title: Annotated[str, StringConstraints(max_length=300)]
    labels: list[Identifier] = Field(default_factory=list, max_length=20)
    corroborated_labels: list[Identifier] = Field(default_factory=list, max_length=20)
    source_ids: list[Identifier] = Field(default_factory=list, max_length=12)
    detail: Text = ""
    party: str = Field(default="", max_length=200)
    severity: Literal["", "informational", "low", "medium", "high", "critical"] = ""
    status: str = Field(default="", max_length=32)


class LegalNlpContext(StrictModel):
    status: str = Field(default="not_applicable", max_length=40)
    model_id: str = Field(default="", max_length=120)
    task_statuses: dict[str, Annotated[str, StringConstraints(max_length=40)]] = Field(default_factory=dict)
    terminology_topics: list[Identifier] = Field(default_factory=list, max_length=24)


class DocumentAnalysis(StrictModel):
    document_id: Identifier
    owner_id: Identifier
    revision: Identifier
    title: str = Field(default="", max_length=300)
    document_type: str = Field(default="", max_length=100)
    document_family: str = Field(default="contractual", max_length=40)
    processing_status: str = Field(default="", max_length=40)
    analysis_version: str = Field(default="", max_length=40)
    coverage: Literal["complete", "partial", "unavailable"] = "unavailable"
    risk_status: str = Field(default="", max_length=40)
    summary: Text = ""
    legal_nlp: LegalNlpContext | None = None
    facts: list[Text] = Field(default_factory=list, max_length=80)
    sources: list[SourcePassage] = Field(default_factory=list, max_length=112)
    clauses: list[AnalysisRecord] = Field(default_factory=list, max_length=80)
    risks: list[AnalysisRecord] = Field(default_factory=list, max_length=60)
    provisions: list[AnalysisRecord] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_refs(self):
        ids = {item.chunk_id for item in self.sources}
        if len(ids) != len(self.sources) or any(
            ref not in ids for record in [*self.clauses, *self.risks, *self.provisions] for ref in record.source_ids
        ):
            raise ValueError("Analysis sources do not match their evidence references.")
        return self


class AgentRequest(StrictModel):
    user_id: Identifier
    document_id: Identifier
    index_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None
    expected_chunk_count: int = Field(default=0, ge=0)
    query: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
    actor_id: Identifier | None = None
    authorized_document_ids: list[Identifier] | None = None
    document_revision: Identifier | None = None
    request_id: Identifier | None = None
    conversation: ConversationContext | None = None
    analysis: DocumentAnalysis | None = None
    preferred_language: Language | None = None
    saved_response_language: Language | None = None
    document_language: str | None = Field(default=None, max_length=15)
    selected_party_role: str = Field(default="", max_length=100)
    risk_source_ids: list[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,128}:c\d+:p\d+$")]] = Field(
        default_factory=list, max_length=12,
    )

    @model_validator(mode="after")
    def validate_scope(self):
        if bool(self.index_id) != bool(self.expected_chunk_count):
            raise ValueError("An index and passage count must be provided together.")
        if self.authorized_document_ids is not None and self.authorized_document_ids != [self.document_id]:
            raise ValueError("This endpoint accepts one authorized document.")
        if self.analysis and (self.analysis.owner_id, self.analysis.document_id, self.analysis.revision) != (
            self.user_id, self.document_id, self.document_revision,
        ):
            raise ValueError("Analysis has a different owner, document or revision.")
        if self.conversation and (
            self.conversation.actor_id, self.conversation.document_id, self.conversation.revision
        ) != (self.actor_id or self.user_id, self.document_id, self.document_revision):
            raise ValueError("Conversation has a different actor, document or revision.")
        if any(not key.startswith(self.document_id + ":") for key in self.risk_source_ids):
            raise ValueError("Risk references have a different document.")
        return self


class RoutingProposal(StrictModel):
    intent: Intent
    agents: list[AgentName] = Field(max_length=4)


class RoutingDecision(StrictModel):
    intent: Intent
    agents: list[AgentName] = Field(max_length=4)
    question: str
    language: Language
    party: str = ""
    follow_up: bool = False
    reference_source_ids: list[Identifier] = Field(default_factory=list, max_length=8)
    needs_vector_search: bool = False
    needs_stored_analysis: bool = False
    agent_limit_reached: bool = False


class AgentInput(StrictModel):
    request: AgentRequest
    route: RoutingDecision
    deadline: float


class AgentResult(StrictModel):
    agent: AgentName
    status: Literal["ready", "partial", "empty", "unavailable"]
    source: str
    chunks: list[dict] = Field(default_factory=list)
    hints: list[dict] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    elapsed_ms: float = 0
