"""LangGraph workflow for scoped retrieval and fail-closed document Q&A."""

import logging
import re
from operator import add
from time import monotonic
from typing import Annotated, Literal, TypedDict
from uuid import uuid4

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, StateGraph
from langgraph.types import Send

from app.config.settings import settings
from app.services.language_service import SUPPORTED_LANGUAGES, detect_language, response_language_matches
from app.services.agent_runtime import AgentRuntime, current_runtime
from app.services.agent_schemas import AgentInput, AgentRequest, AgentResult, RoutingDecision
from app.services.conversation_context_service import memory_for, route_question
from app.services.citation_validator_service import (
    SAFE_RESPONSE_INVALID_CITATIONS,
    deterministic_review,
    finalize_validation,
    match_claims,
    public_citations,
    rejected,
    semantic_review,
)
from app.services.claim_extraction_service import ClaimAuditError, extract_claims
from app.services.evidence_service import SAFE_RESPONSE_MESSAGE, retrieve_additional_evidence, scoped_evidence
from app.services.embedding_service import EmbeddingError
from app.services.generation_service import generate_gemini_answer
from app.services.specialized_agents import aggregate_results, execute_agent, risk_rank_limit
from app.services.validation_schemas import AnswerDraft, DraftClaim, ClaimResult, ClaimStatus, ExtractedClaim, ValidationResult
from app.services.vector_service import VectorStoreError

logger = logging.getLogger(__name__)
_DISCLAIMER = "LegalMind AI provides AI-assisted document analysis. Consult a qualified professional for legal advice."
_PARTIAL_NOTICE = "The document could not substantiate an answer to the remaining parts of this question."


class GraphState(TypedDict, total=False):
    query: str
    document_id: str
    user_id: str
    index_id: str
    expected_chunk_count: int
    request: AgentRequest
    memory: dict
    routing: RoutingDecision
    agent: str
    agent_input: AgentInput
    agent_results: Annotated[list[AgentResult], add]
    agent_hints: list[dict]
    limitations: list[str]
    evidence_conflicting: bool
    ranked_registry_draft: bool
    retrieval_attempts: int
    retrieved_ids: list[str]
    retry_sources: list[dict]
    retrieval_added: bool
    retry_reason: str
    failure_categories: list[str]
    partial_result: dict
    unresolved_claim_count: int
    unresolved_claim_types: list[str]
    execution_status: str
    contextualized_question: str
    evidence_index: str | None
    intent: str
    route_taken: str
    deadline: float
    validation_started: float
    validation_deadline: float
    context: list[dict]
    evidence_sufficient: bool
    evidence_reason: str
    evidence_top_score: float
    evidence_passing_chunks: int
    regeneration_count: int
    feedback: dict | None
    draft: AnswerDraft | None
    extracted_claims: list[ExtractedClaim]
    authorized_sources: dict[str, dict]
    matched_evidence: dict[str, list[dict]]
    claim_results: dict[str, ClaimResult]
    semantic_scope: str
    validation_error: str
    validation: ValidationResult
    final_answer: str
    citations: list[dict]
    answer_items: list[dict]


_ROUTE_NAMES = {
    "summary_agent": "Summary Path", "risk_agent": "Risk Path", "clause_agent": "Clause Path", "rag_agent": "RAG Path",
}
_SAFE_MESSAGES = {
    "CLARIFICATION_REQUIRED": "Which provision or earlier answer do you mean? If it depends on your role, choose your contractual role.",
    "UNSUPPORTED_QUERY": "This chat can only answer questions about the selected document.",
    "GENERAL_LEGAL_INFORMATION": "Ask about a provision in the selected document.",
    "RETRIEVAL_UNAVAILABLE": "Document evidence is temporarily unavailable. Please try again.",
}
_PROVIDER_FAILURES = {"GENERATION_PROVIDER_ERROR", "SEMANTIC_VERIFICATION_FAILED", "CLAIM_EXTRACTION_PROVIDER_ERROR"}
_SAFE_MESSAGES.update(dict.fromkeys(_PROVIDER_FAILURES, "The answer verification service is temporarily unavailable."))
_EXECUTION_STATUS = {
    "CLARIFICATION_REQUIRED": "clarification_required", "UNSUPPORTED_QUERY": "unsupported",
    "GENERAL_LEGAL_INFORMATION": "unsupported", "RETRIEVAL_UNAVAILABLE": "unavailable",
    **dict.fromkeys(_PROVIDER_FAILURES, "provider_unavailable"),
}


def conversation_context(state: GraphState) -> dict:
    return {"memory": memory_for(state["request"])}


def route(state: GraphState) -> dict:
    routing = route_question(state["request"], state["memory"], state["deadline"])
    logger.info("document_agent_routing intent=%s agents=%s follow_up=%s",
                routing.intent, routing.agents, routing.follow_up)
    return {
        "routing": routing, "intent": routing.intent, "contextualized_question": routing.question,
        "route_taken": _ROUTE_NAMES[routing.agents[0]] if len(routing.agents) == 1 else
        "Multi-agent Path" if routing.agents else "No agent",
    }


def dispatch(state: GraphState):
    route_result = state["routing"]
    if not route_result.agents:
        return "safe"
    inp = AgentInput(request=state["request"], route=route_result,
                     deadline=min(state["deadline"], monotonic() + settings.AGENT_TIMEOUT_SECONDS))
    return [Send("agent_worker", {"agent": name, "agent_input": inp}) for name in route_result.agents]


def agent_worker(state: GraphState) -> dict:
    return {"agent_results": [execute_agent(state["agent"], state["agent_input"])]}


def aggregate(state: GraphState) -> dict:
    merged = aggregate_results(state["request"], state["agent_results"])
    if state["routing"].agent_limit_reached:
        merged["limitations"].append("The question exceeds the number of analysis sources allowed in one request.")
    return merged


def targeted_retrieval(state: GraphState) -> dict:
    inp = AgentInput(request=state["request"], route=state["routing"],
                     deadline=min(state["deadline"], monotonic() + settings.AGENT_TIMEOUT_SECONDS))
    return {"agent_results": [execute_agent("rag_agent", inp)], "retrieval_attempts": state.get("retrieval_attempts", 0) + 1}


def evidence_check(state: GraphState) -> dict:
    has_source = bool(state["context"])
    results = state["agent_results"]
    unavailable = any(result.status == "unavailable" for result in results)
    incomplete = any(result.status != "ready" for result in results)
    reason = (
        "CONFLICTING_EVIDENCE" if has_source and state["evidence_conflicting"]
        else "PARTIAL_EVIDENCE" if has_source and incomplete
        else "EVIDENCE_SUFFICIENT" if has_source
        else "RETRIEVAL_UNAVAILABLE" if unavailable
        else "INSUFFICIENT_EVIDENCE"
    )
    logger.info("document_evidence status=%s count=%d evidence_ids=%s",
                reason, len(state["context"]), [item["chunk_id"] for item in state["context"]][:32])
    return {
        "evidence_sufficient": has_source, "evidence_reason": reason, "evidence_top_score": 0.0,
        "evidence_passing_chunks": len(state["context"]),
    }


def after_evidence(state: GraphState) -> Literal["generate", "targeted_retrieval", "safe"]:
    # A summary never substitutes top-k results for whole-document coverage.
    missing_specialized = any(result.agent in {"risk_agent", "clause_agent"} and not result.chunks
                              for result in state["agent_results"])
    if state["evidence_sufficient"] and not missing_specialized and monotonic() < state["deadline"]:
        return "generate"
    if (state.get("retrieval_attempts", 0) < min(1, settings.MAX_TARGETED_RETRIEVAL_ATTEMPTS) and state["request"].index_id
        and len(state["agent_results"]) < settings.MAX_AGENTS_PER_REQUEST
        and not any(result.agent == "rag_agent" for result in state["agent_results"])
        and any(name in {"risk_agent", "clause_agent"} for name in state["routing"].agents)
        and (not state["evidence_sufficient"] or missing_specialized)
        and monotonic() < state["deadline"]):
        return "targeted_retrieval"
    return "generate" if state["evidence_sufficient"] and monotonic() < state["deadline"] else "safe"


def _conflict_draft(state: GraphState):
    """Attribute each competing term separately so verification can check every citation."""
    request = state.get("request")
    if (not request or not request.analysis or state["routing"].language != "en"
            or not re.search(r"\b(?:conflict|contradict|inconsistent)", request.query, re.I)):
        return None
    context = scoped_evidence(state["context"], request.user_id, request.document_id,
                              request.index_id or request.document_revision)
    for record in request.analysis.risks:
        if not any(label.startswith("conflicting_") for label in record.labels):
            continue
        if not any(re.search(r"\b" + re.escape(label) + r"\b", request.query, re.I) for label in record.labels):
            continue
        sources = [context[key] for key in record.source_ids if key in context]
        sections = {item.get("section") for item in sources}
        if len(sources) < 2 or None in sections or len(sections) != 2:
            continue
        claims = []
        for source in sources:
            text = source["original_text"]
            if source.get("section_title") and "\n" in text and text.split("\n", 1)[0].endswith(source["section_title"]):
                text = text.split("\n", 1)[1]
            text = " ".join(text.split())
            if len(text) > 1000:
                return None
            claims.append(DraftClaim(text=f"Clause {source['section']} states: {text}",
                                     kind="document_fact", chunk_ids=[source["chunk_id"]]))
        confirmed = (record.status == "SUPPORTED" and "confirmed_textual_conflict" in record.labels
                     and len(sources) == len(record.source_ids))
        simple_question = re.fullmatch(r"(?i)(?:do|does|are|is) [^?;,]+(?:conflict(?:ing)?|contradict(?:ory)?|inconsistent)\??", request.query.strip())
        return AnswerDraft(scope="full" if confirmed and simple_question else "partial", claims=claims)

    return None


def _ranked_risk_draft(state: GraphState) -> AnswerDraft | None:
    request = state["request"]
    result = next((item for item in state["agent_results"] if item.agent == "risk_agent"), None)
    if not request.analysis or not result or not result.hints:
        return None
    context = scoped_evidence(state["context"], request.user_id, request.document_id,
                              request.index_id or request.document_revision)
    claims = []
    for row in result.hints:
        ids = row["source_ids"]
        if not row["title"] or not row["severity"] or not 1 <= len(ids) <= 6 or not all(key in context for key in ids):
            # A missing higher-ranked finding prevents releasing the list as ranked.
            return None
        party = f" Affected party: {row['party']}." if row["party"] else ""
        text = f"{row['title']} ({row['severity']} severity).{party} {row['detail']}".strip()
        if len(text) > 1200:
            return None
        claims.append(DraftClaim(text=text, kind="risk", chunk_ids=ids))
    complete = request.analysis.risk_status == "complete" and request.analysis.coverage == "complete"
    return AnswerDraft(scope="full" if complete else "partial", claims=claims)


def generate(state: GraphState) -> dict:
    timeout = min(settings.ANSWER_GENERATION_TIMEOUT_SECONDS, state["deadline"] - monotonic())
    conflict = _conflict_draft(state) if not state.get("regeneration_count") else None
    ranked = (not conflict and state["routing"].language == "en" and "risk_agent" in state["routing"].agents
              and bool(risk_rank_limit(state["routing"].question)))
    if ranked:
        draft = _ranked_risk_draft(state) or AnswerDraft(scope="insufficient", claims=[])
    else:
        draft = conflict or generate_gemini_answer(
            state["contextualized_question"], state["intent"], state["context"], state.get("feedback"), timeout=timeout,
            assistant_context={
                "original_question": state["query"], "language": state["routing"].language,
                "response_language_name": SUPPORTED_LANGUAGES[state["routing"].language],
                "selected_party": state["routing"].party, "memory": state["memory"],
                "agent_outputs": state["agent_hints"], "limitations": state["limitations"],
            },
        )
    error = "" if draft is not None else "GENERATION_PROVIDER_ERROR"
    if draft and draft.claims and not all(
        response_language_matches(item.text, state["routing"].language) for item in draft.claims
    ):
        error = "RESPONSE_LANGUAGE_UNAVAILABLE"
        draft = None
    now = monotonic()
    return {
        "draft": draft,
        "validation_started": now,
        "validation_deadline": min(state["deadline"], now + settings.VALIDATION_TIMEOUT_SECONDS),
        "validation_error": error,
        "extracted_claims": [], "authorized_sources": {}, "matched_evidence": {},
        "claim_results": {}, "semantic_scope": "incomplete",
        "ranked_registry_draft": ranked,
    }


def extract(state: GraphState) -> dict:
    draft = state["draft"]
    if draft is None:
        return {}
    if (draft.scope == "insufficient") != (not draft.claims):
        return {"validation_error": "INVALID_DRAFT"}
    if not draft.claims:
        return {}
    if state.get("ranked_registry_draft"):
        # Evaluate each complete stored finding, including its party and severity.
        return {"extracted_claims": [
            ExtractedClaim(claim_id=f"claim_{index}", text=item.text, claim_type="risk", atomic=False)
            for index, item in enumerate(draft.claims, start=1)
        ]}
    try:
        return {"extracted_claims": extract_claims(draft, timeout=state["validation_deadline"] - monotonic())}
    except ClaimAuditError:
        return {"validation_error": "CLAIM_EXTRACTION_FAILED"}
    except Exception as exc:
        logger.warning("document_answer_provider_error stage=extraction error_type=%s", type(exc).__name__)
        return {"validation_error": "CLAIM_EXTRACTION_PROVIDER_ERROR"}


def match(state: GraphState) -> dict:
    if not state["extracted_claims"]:
        return {}
    sources, mappings = match_claims(
        state["draft"], state["extracted_claims"], state["context"],
        user_id=state["user_id"], document_id=state["document_id"], index_id=state["evidence_index"],
    )
    return {"authorized_sources": sources, "matched_evidence": mappings}


def deterministic(state: GraphState) -> dict:
    return {"claim_results": deterministic_review(state["extracted_claims"], state["matched_evidence"], state["authorized_sources"])}


def semantic(state: GraphState) -> dict:
    if not state["extracted_claims"]:
        return {}
    try:
        claims, scope = semantic_review(
            state["contextualized_question"], state["draft"], state["extracted_claims"], state["authorized_sources"],
            state["matched_evidence"], state["claim_results"], deadline=state["validation_deadline"],
            stored_risk_ranking=state.get("ranked_registry_draft", False),
        )
        return {"claim_results": claims, "semantic_scope": scope}
    except Exception as exc:
        logger.warning("document_answer_provider_error stage=semantic error_type=%s", type(exc).__name__)
        return {"validation_error": "SEMANTIC_VERIFICATION_FAILED"}


def coverage(state: GraphState) -> dict:
    draft = state["draft"]
    validation = (
        rejected(state["validation_error"]) if draft is None else
        finalize_validation(
            draft, state["extracted_claims"], state["claim_results"],
            state["semantic_scope"], error=state["validation_error"],
        )
    )
    return {"validation": validation}


_FACT_FAILURES = {
    "DATE": "INCORRECT_DATE", "DURATION": "INCORRECT_DATE", "MONEY": "INCORRECT_AMOUNT",
    "PERCENTAGE": "INCORRECT_AMOUNT", "PARTY": "INCORRECT_PARTY",
    "OBLIGATION": "OBLIGATION_MISMATCH", "CONDITION": "CONDITION_OMITTED", "EXCEPTION": "EXCEPTION_OMITTED",
}


def failure_category(claim: ClaimResult) -> str:
    if claim.reason.startswith("INVALID_"):
        return "INVALID_CITATION"
    if claim.reason.startswith("FACT_MISMATCH_"):
        return _FACT_FAILURES.get(claim.reason.removeprefix("FACT_MISMATCH_"), "FACTUAL_MISMATCH")
    if claim.reason == "UNRESOLVED_PARALLEL_CLAUSES":
        return "CROSS_CLAUSE_CONFLICT"
    if claim.failure_category and (claim.failure_category != "MISSING_EVIDENCE"
                                   or claim.status is ClaimStatus.INSUFFICIENT_EVIDENCE):
        return claim.failure_category
    return "MISSING_EVIDENCE" if claim.status is ClaimStatus.INSUFFICIENT_EVIDENCE else "SEMANTIC_MISMATCH"


def decision(state: GraphState) -> dict:
    result = state["validation"]
    failed = [claim for claim in result.claims if claim.status is not ClaimStatus.SUPPORTED]
    categories = {failure_category(claim) for claim in failed}
    if result.reason in _PROVIDER_FAILURES:
        categories.add("PROVIDER_ERROR")
    elif result.reason == "GENERATION_ABSTAINED":
        categories.add("MISSING_EVIDENCE")
    elif result.reason == "INCOMPLETE_ANSWER":
        categories.add("INSUFFICIENT_COVERAGE")
        if state["semantic_scope"] in {"partial", "insufficient"}:
            categories.add("MISSING_EVIDENCE")
    logger.info(
        "document_answer_validation status=%s reason=%s categories=%s claims=%d supported=%d "
        "regenerations=%d targeted_retrievals=%d evidence_ids=%s latency_ms=%.1f",
        result.validation_status, result.reason, sorted(categories), result.total_claims, result.supported_claims,
        state["regeneration_count"], state.get("retrieval_attempts", 0),
        [item["chunk_id"] for item in state["context"]][:32], (monotonic() - state["validation_started"]) * 1000,
    )

    # Keep a previously verified subset across a failed provider attempt only while
    # the sources are unchanged. Never release a partial ranking or conflict analysis.
    partial = state.get("partial_result", {})
    if ("CROSS_CLAUSE_CONFLICT" in categories or state["evidence_conflicting"]
            or state.get("ranked_registry_draft") or any(
                claim.status is ClaimStatus.AMBIGUOUS for claim in failed)):
        partial = {}
    elif (not result.validation_passed and not state["validation_error"] and failed
          and state["semantic_scope"] in {"full", "partial", "incomplete"}
          and monotonic() < state["deadline"]):
        supported = [
            (claim, item) for extracted, item in zip(state["extracted_claims"], state["draft"].claims, strict=True)
            if item.kind == "document_fact" and (claim := state["claim_results"].get(extracted.claim_id))
            and claim.status is ClaimStatus.SUPPORTED and claim.evidence
        ]
        if supported:
            checked = [claim for claim, _ in supported]
            validation = ValidationResult(
                validation_passed=True, validation_status="partially_supported",
                reason="VERIFIED_CLAIM_SUBSET", total_claims=len(checked), supported_claims=len(checked),
                citation_coverage=1.0, claims=checked,
            )
            kept_ids = {claim.claim_id for claim in checked}
            unresolved = [claim for claim in state["extracted_claims"] if claim.claim_id not in kept_ids]
            partial = render_verified(validation, supported, unresolved=unresolved)
    regeneration_limit = settings.MAX_REGENERATION_ATTEMPTS
    if result.reason == "RESPONSE_LANGUAGE_UNAVAILABLE":
        regeneration_limit = min(regeneration_limit, settings.MAX_LANGUAGE_REGENERATION_ATTEMPTS)
    if not result.validation_passed and (
        state["regeneration_count"] >= regeneration_limit
        or "MISSING_EVIDENCE" in categories and state["request"].index_id
        and state.get("retrieval_attempts", 0) >= settings.MAX_TARGETED_RETRIEVAL_ATTEMPTS
    ):
        categories.add("RETRY_LIMIT_REACHED")
    return {"failure_categories": sorted(categories), "partial_result": partial}


def after_validation(state: GraphState) -> Literal["verified", "retry", "retrieve_for_retry", "safe"]:
    validation = state["validation"]
    if monotonic() >= state["deadline"]:
        return "safe"
    if validation.validation_passed:
        return "verified"
    if state.get("ranked_registry_draft") or validation.reason in _PROVIDER_FAILURES:
        return "safe"
    if "RETRY_LIMIT_REACHED" in state["failure_categories"]:
        return "safe"
    if "MISSING_EVIDENCE" in state["failure_categories"]:
        req = state["request"]
        if req.index_id and state.get("retrieval_attempts", 0) < settings.MAX_TARGETED_RETRIEVAL_ATTEMPTS:
            return "retrieve_for_retry"
        return "safe"
    return "retry" if validation.requires_regeneration else "safe"


def retrieve_for_retry(state: GraphState) -> dict:
    req = state["request"]
    gaps = [claim.claim for claim in state["validation"].claims
            if claim.status is not ClaimStatus.SUPPORTED and failure_category(claim) == "MISSING_EVIDENCE"]
    update = {"retrieval_attempts": state.get("retrieval_attempts", 0) + 1, "retrieval_added": False,
              "retry_reason": "MISSING_EVIDENCE"}
    try:
        new_sources = retrieve_additional_evidence(req.user_id, req.document_id, req.index_id, req.expected_chunk_count,
                                                   state["contextualized_question"], gaps, state["context"],
                                                   revision=req.document_revision)
    except (EmbeddingError, VectorStoreError, TimeoutError) as exc:
        logger.info("document_retry_retrieval_unavailable error_type=%s", type(exc).__name__)
        return update | {"retry_reason": "RETRIEVAL_UNAVAILABLE"}
    if not new_sources or monotonic() >= state["deadline"]:
        return update | {"retry_reason": "NO_ADDITIONAL_EVIDENCE" if not new_sources else "GRAPH_DEADLINE"}

    # Reuse normal aggregation and its context budget. Preserve old passages first.
    augmented = aggregate_results(req, [
        *state["agent_results"],
        AgentResult(agent="rag_agent", source="qdrant", status="ready",
                    chunks=state.get("retry_sources", []) + new_sources),
    ])
    before = {item["chunk_id"] for item in state["context"]}
    added = [item["chunk_id"] for item in augmented["context"] if item["chunk_id"] not in before]
    logger.info("document_retry_retrieval reason=MISSING_EVIDENCE attempt=%d added_ids=%s",
                update["retrieval_attempts"], added)
    if not added:
        return update | {"retry_reason": "NO_ADDITIONAL_EVIDENCE"}
    augmented["limitations"] = list(dict.fromkeys(state["limitations"] + augmented["limitations"]))
    retrieved_ids = list(dict.fromkeys(state.get("retrieved_ids", []) + added))
    return update | augmented | {
        "retrieval_added": True, "retrieved_ids": retrieved_ids,
        "retry_sources": [item for item in augmented["context"] if item["chunk_id"] in retrieved_ids],
        "partial_result": {},
    }


def after_retry_retrieval(state: GraphState) -> Literal["retry", "safe"]:
    return "retry" if state["retrieval_added"] and monotonic() < state["deadline"] else "safe"


def retry(state: GraphState) -> dict:
    validation = state["validation"]
    reason = "ADDITIONAL_EVIDENCE" if state.get("retrieval_added") else "EXISTING_EVIDENCE"
    logger.info("document_answer_retry reason=%s categories=%s", reason, state["failure_categories"])
    return {
        "regeneration_count": state["regeneration_count"] + 1, "retry_reason": reason, "retrieval_added": False,
        "feedback": {
            "reason": validation.reason, "failure_categories": state["failure_categories"],
            "response_language": state["routing"].language,
            "required_change": "Use one independently verifiable proposition per item and preserve its qualifications."
            if validation.reason == "CLAIM_EXTRACTION_FAILED" else None,
            "claims": [claim.model_dump(mode="json") | {"failure_category": failure_category(claim)}
                       for claim in validation.claims if claim.status is not ClaimStatus.SUPPORTED],
        },
    }


def render_verified(validation: ValidationResult, checked, *, unresolved: list[ExtractedClaim] = ()) -> dict:
    notice = _PARTIAL_NOTICE if validation.validation_status == "partially_supported" else None
    items = [{"claim_id": claim.claim_id, "text": claim.claim, "kind": item.kind} for claim, item in checked]
    answer = [
        {"document_fact": "", "interpretation": "Interpretation: ", "risk": "Document-based risk: "}[item["kind"]]
        + item["text"] for item in items
    ]
    if notice:
        answer.append(notice if not unresolved else f"{notice} Unverified draft items withheld: {len(unresolved)}.")
    answer.append(_DISCLAIMER)
    return {"final_answer": "\n\n".join(answer), "answer_items": items, "citations": public_citations(validation),
            "validation": validation, "unresolved_claim_count": len(unresolved),
            "unresolved_claim_types": list(dict.fromkeys(claim.claim_type for claim in unresolved)),
            "execution_status": "partial" if notice else "completed"}


def verified(state: GraphState) -> dict:
    validation = state["validation"]
    if any(result.agent == "summary_agent" and result.status != "ready" for result in state["agent_results"]):
        validation = validation.model_copy(update={"validation_status": "partially_supported"})
    result = render_verified(validation, zip(validation.claims, state["draft"].claims, strict=True))
    if state["limitations"]:
        result["execution_status"] = "partial"
    return result


def safe(state: GraphState) -> dict:
    if state.get("partial_result"):
        return state["partial_result"]
    reason = state["intent"] if not state["routing"].agents else state.get("evidence_reason", "INSUFFICIENT_EVIDENCE")
    validation = state.get("validation") or ValidationResult(
        validation_status="insufficient_evidence", reason=reason,
    )
    # A verified draft that arrived after the deadline cannot reach the caller.
    if validation.validation_passed:
        validation = rejected("GRAPH_DEADLINE", retry=False)
    if "MISSING_EVIDENCE" in state.get("failure_categories", ()) and not validation.validation_passed:
        validation = validation.model_copy(update={"validation_status": "insufficient_evidence"})
    if validation.requires_regeneration:
        validation = validation.model_copy(update={"requires_regeneration": False})
    message = _SAFE_MESSAGES.get(validation.reason) or (
        SAFE_RESPONSE_MESSAGE if validation.validation_status == "insufficient_evidence"
        else SAFE_RESPONSE_INVALID_CITATIONS
    )
    return {"final_answer": message, "citations": [], "answer_items": [], "validation": validation,
            "execution_status": _EXECUTION_STATUS.get(validation.reason, validation.validation_status)}


workflow = StateGraph(GraphState)
for node in (
    conversation_context, route, agent_worker, aggregate, evidence_check, targeted_retrieval, generate, extract, match,
    deterministic, semantic, coverage, decision, verified, retrieve_for_retry, retry, safe,
):
    workflow.add_node(node.__name__, node)
workflow.set_entry_point("conversation_context")
workflow.add_edge("conversation_context", "route")
workflow.add_conditional_edges("route", dispatch, ["agent_worker", "safe"])
workflow.add_edge("agent_worker", "aggregate")
workflow.add_edge("aggregate", "evidence_check")
workflow.add_conditional_edges("evidence_check", after_evidence)
workflow.add_edge("targeted_retrieval", "aggregate")
for start, finish in zip(
    ("generate", "extract", "match", "deterministic", "semantic", "coverage"),
    ("extract", "match", "deterministic", "semantic", "coverage", "decision"),
):
    workflow.add_edge(start, finish)
workflow.add_conditional_edges("decision", after_validation)
workflow.add_conditional_edges("retrieve_for_retry", after_retry_retrieval)
workflow.add_edge("retry", "generate")
workflow.add_edge("verified", END)
workflow.add_edge("safe", END)
agent_graph = workflow.compile()


def run_agent_graph(
    document_id: str, user_id: str, index_id: str | None, expected_chunk_count: int, query: str, *,
    risk_source_ids: list[str] | None = None, request: AgentRequest | None = None,
) -> dict:
    req = request or AgentRequest.model_construct(
        document_id=document_id, user_id=user_id, index_id=index_id,
        expected_chunk_count=expected_chunk_count, query=query, risk_source_ids=risk_source_ids or [],
    )
    started = monotonic()
    deadline = started + settings.RAG_ANSWER_TIMEOUT_SECONDS
    runtime = AgentRuntime(deadline=deadline, max_tools=settings.MAX_AGENT_TOOL_CALLS)
    request_id = req.request_id or str(uuid4())
    token = current_runtime.set(runtime)
    try:
        final = agent_graph.invoke({
            "query": req.query, "document_id": req.document_id, "user_id": req.user_id,
            "index_id": req.index_id, "evidence_index": req.index_id or req.document_revision,
            "expected_chunk_count": req.expected_chunk_count, "regeneration_count": 0,
            "request": req, "deadline": deadline, "agent_results": [], "context": [], "limitations": [],
        }, config={"recursion_limit": settings.MAX_GRAPH_STEPS})
    except GraphRecursionError:
        return limited_response(req, "GRAPH_STEP_LIMIT")
    finally:
        current_runtime.reset(token)
    counts = runtime.snapshot()
    elapsed = round((monotonic() - started) * 1000, 2)
    logger.info(
        "document_agent_trace request_id=%s conversation_id=%s intent=%s agents=%s status=%s "
        "validation=%s regenerations=%d targeted_retrievals=%d retry_reason=%s question_chars=%d elapsed_ms=%.2f usage=%s",
        request_id, req.conversation.conversation_id if req.conversation else None,
        final["intent"], [r.agent for r in final["agent_results"]], final["execution_status"],
        final["validation"].validation_status, final["regeneration_count"], final.get("retrieval_attempts", 0),
        final.get("retry_reason"), len(req.query), elapsed, counts,
    )
    validation = final["validation"]
    # Rejects stay private, including claim text, verifier feedback and original evidence.
    return {
        "query": req.query, "document_id": req.document_id, "intent": final["intent"],
        "document_language": req.document_language, "query_language": detect_language(req.query).detected_language,
        "response_language": final["routing"].language,
        "language_validation_status": "validated" if validation.validation_passed else
        "unavailable" if validation.reason == "RESPONSE_LANGUAGE_UNAVAILABLE" else "not_applicable", "route_taken": final["route_taken"],
        "conversation_id": req.conversation.conversation_id if req.conversation else None,
        "agents_used": list(dict.fromkeys(r.agent for r in final["agent_results"])),
        "data_sources": list(dict.fromkeys(
            [r.source for r in final["agent_results"] if r.chunks] + (["qdrant"] if final.get("retrieved_ids") else [])
        )),
        "execution_status": final["execution_status"], "limitations": final["limitations"],
        "execution_metrics": {"latency_ms": elapsed, **counts},
        "evidence_sufficient": final.get("evidence_sufficient", False),
        "evidence_reason": final.get("evidence_reason", validation.reason),
        "evidence_top_score": final.get("evidence_top_score", 0.0),
        "evidence_passing_chunks": final.get("evidence_passing_chunks", 0),
        "filtered_chunk_count": len(final["context"]), "final_answer": final["final_answer"],
        "citations": final["citations"], "answer_items": final["answer_items"],
        "disclaimer": _DISCLAIMER, "partial_notice": _PARTIAL_NOTICE
        if validation.validation_status == "partially_supported" else None,
        "citations_valid": validation.validation_passed, "citation_validation_reason": validation.reason,
        "validation_status": validation.validation_status,
        "validation": validation.model_dump(mode="json", exclude={"claims", "requires_regeneration"}),
        "regeneration_count": final["regeneration_count"],
        "targeted_retrieval_attempts": final.get("retrieval_attempts", 0),
        "retry_reason": final.get("retry_reason"),
        "failure_categories": final.get("failure_categories", []),
        "unresolved_claim_count": final.get("unresolved_claim_count", 0),
        "unresolved_claim_types": final.get("unresolved_claim_types", []),
        "blocked_by_evidence_gate": validation.validation_status == "insufficient_evidence",
        "blocked_by_citation_gate": validation.validation_status == "unable_to_verify",
    }



def limited_response(req: AgentRequest, reason: str) -> dict:
    validation = rejected(reason, retry=False)
    return {
        "query": req.query, "document_id": req.document_id, "intent": "DOCUMENT_QUESTION",
        "execution_status": "unavailable", "route_taken": "No agent",
        "agents_used": [], "data_sources": [], "limitations": ["The document analysis request exceeded its execution budget."],
        "citations_valid": False, "validation_status": validation.validation_status,
        "citation_validation_reason": reason, "validation": validation.model_dump(exclude={"claims"}),
        "final_answer": SAFE_RESPONSE_INVALID_CITATIONS, "citations": [], "answer_items": [], "regeneration_count": 0,
    }
