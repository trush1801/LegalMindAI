"""Match scoped citations, apply deterministic vetoes and require semantic support."""

from time import monotonic

from app.services.evidence_service import original_excerpt, prompt_evidence, scoped_evidence
from app.services.fact_validation_service import find_parallel_conflict, validate_facts
from app.services.semantic_validation_service import get_semantic_verifier
from app.services.validation_schemas import (
    AnswerDraft,
    Citation,
    ClaimResult,
    ClaimStatus,
    ExtractedClaim,
    ValidationResult,
)

SAFE_RESPONSE_INVALID_CITATIONS = (
    "I could not reliably verify an answer against the uploaded document."
)


def rejected(reason: str, *, retry: bool = True) -> ValidationResult:
    return ValidationResult(validation_status="unable_to_verify", reason=reason, requires_regeneration=retry)


def _citation(claim_id: str, source: dict, excerpt: str, position: int,
              status: ClaimStatus) -> Citation:
    # Earlier DOCX/TXT indexes contain estimated page numbers. Their section/chunk is stable.
    page = source.get("page_number")
    if str(source.get("source_filename", "")).lower().endswith((".docx", ".txt")):
        page = None
    original = source["original_text"]
    slice_start = original.find(excerpt)
    source_start, source_end = source.get("char_start"), source.get("char_end")
    # Multiple occurrences within one passage cannot identify a precise excerpt span.
    unique_span = slice_start >= 0 and original.find(excerpt, slice_start + 1) < 0
    valid_bounds = type(source_start) is int and source_start >= 0 and (
        source_end is None or type(source_end) is int and source_end - source_start == len(original)
    )
    char_start = source_start + slice_start if valid_bounds and unique_span else None
    return Citation(
        char_start=char_start, char_end=char_start + len(excerpt) if char_start is not None else None,
        citation_id=f"{claim_id}_citation_{position}",
        claim_id=claim_id,
        document_id=source["document_id"],
        chunk_id=source["chunk_id"],
        chunk_index=source.get("chunk_index"),
        page_number=page if type(page) is int and page > 0 else None,
        section_title=source.get("section_title") or source.get("section"),
        source_excerpt=excerpt,
        source_language=source.get("language"),
        validation_status=status,
    )


def match_claims(draft: AnswerDraft, claims: list[ExtractedClaim], chunks: list[dict], *,
                 user_id: str, document_id: str, index_id: str) -> tuple[dict[str, dict], dict[str, list[dict]]]:
    sources = scoped_evidence(chunks, user_id, document_id, index_id)
    matches = {}
    for claim, item in zip(claims, draft.claims, strict=True):
        ids = item.chunk_ids
        matches[claim.claim_id] = (
            [sources[chunk_id] for chunk_id in ids]
            if len(set(ids)) == len(ids) and all(chunk_id in sources for chunk_id in ids) else []
        )
    return sources, matches


def deterministic_review(claims: list[ExtractedClaim], matches: dict[str, list[dict]],
                         sources: dict[str, dict]) -> dict[str, ClaimResult]:
    results = {}
    scoped_originals = [item["original_text"] for item in sources.values()]
    for claim in claims:
        claim_id = claim.claim_id
        result = {"claim_id": claim_id, "claim": claim.text, "claim_type": claim.claim_type}
        evidence = matches[claim_id]
        if not evidence:
            results[claim_id] = ClaimResult(
                **result, status=ClaimStatus.INSUFFICIENT_EVIDENCE, reason="INVALID_OR_OUT_OF_SCOPE_CITATION",
            )
            continue
        originals = [item["original_text"] for item in evidence]
        conflict = validate_facts(claim.text, originals)
        reason = f"FACT_MISMATCH_{conflict.field.upper()}" if conflict else ""
        if conflict is None:
            conflict = find_parallel_conflict(claim.text, scoped_originals)
            if conflict:
                reason = "UNRESOLVED_PARALLEL_CLAUSES"
        if conflict:
            source = next((item for item in sources.values() if conflict.source_excerpt in item["original_text"]), None)
            status = ClaimStatus.AMBIGUOUS if conflict.ambiguous else ClaimStatus.CONTRADICTED
            results[claim_id] = ClaimResult(
                **result, status=status, reason=reason,
                expected_value=conflict.expected_value, generated_value=conflict.generated_value,
                evidence=[_citation(claim_id, source, conflict.source_excerpt, 1, status)]
                if source else [],
            )
    return results


def semantic_review(query: str, draft: AnswerDraft, claims: list[ExtractedClaim],
                    sources: dict[str, dict], matches: dict[str, list[dict]],
                    results: dict[str, ClaimResult], *, deadline: float,
                    stored_risk_ranking: bool = False) -> tuple[dict[str, ClaimResult], str]:
    pending = [claim for claim in claims if claim.claim_id not in results]
    if not pending:
        return results, "incomplete"

    kinds = {claim.claim_id: item.kind for claim, item in zip(claims, draft.claims, strict=True)}
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Document answer validation deadline expired.")
    review = get_semantic_verifier().verify({
        "question": query,
        **({"stored_risk_ranking": {"maximum_answer_scope": draft.scope}} if stored_risk_ranking else {}),
        "answer_items": [
            {**claim.model_dump(exclude={"atomic"}), "kind": kinds[claim.claim_id],
             "allowed_chunk_ids": [item["chunk_id"] for item in matches[claim.claim_id]]}
            for claim in pending
        ],
        "original_passages": prompt_evidence(list(sources.values())),
    }, timeout=remaining)
    if monotonic() > deadline:
        raise TimeoutError("Document answer validation deadline expired.")
    if [decision.claim_id for decision in review.claims] != [claim.claim_id for claim in pending]:
        raise ValueError("Semantic verifier returned an incomplete claim review.")

    combined = results.copy()
    for claim, decision in zip(pending, review.claims, strict=True):
        claim_id = claim.claim_id
        status = ClaimStatus(decision.status)
        allowed = {item["chunk_id"]: item for item in matches[claim_id]}
        excerpts = decision.evidence
        reason = decision.reason
        if (any(
            quote.chunk_id not in allowed or not original_excerpt(allowed[quote.chunk_id], quote.source_excerpt)
            for quote in excerpts
        ) or (status is ClaimStatus.SUPPORTED and {quote.chunk_id for quote in excerpts} != allowed.keys())):
            status = ClaimStatus.INSUFFICIENT_EVIDENCE
            reason = "INVALID_OR_INCOMPLETE_SOURCE_EXCERPT"
            excerpts = []

        values = {}
        if status is ClaimStatus.SUPPORTED:
            conflict = validate_facts(claim.text, [quote.source_excerpt for quote in excerpts])
            if conflict:
                status = ClaimStatus.AMBIGUOUS if conflict.ambiguous else ClaimStatus.CONTRADICTED
                reason = f"FACT_MISMATCH_{conflict.field.upper()}"
                values = {"expected_value": conflict.expected_value, "generated_value": conflict.generated_value}
        combined[claim_id] = ClaimResult(
            claim_id=claim_id, claim=claim.text, claim_type=claim.claim_type, status=status, reason=reason,
            evidence=[
                _citation(claim_id, allowed[quote.chunk_id], quote.source_excerpt, position, status)
                for position, quote in enumerate(excerpts, start=1)
            ],
            failure_category=decision.failure_category if reason == decision.reason and status is not ClaimStatus.SUPPORTED else None,
            **values,
        )
    return combined, review.scope


def finalize_validation(draft: AnswerDraft, claims: list[ExtractedClaim],
                        results: dict[str, ClaimResult], semantic_scope: str,
                        *, error: str = "") -> ValidationResult:
    if error and not claims:
        return rejected(error)
    if draft.scope == "insufficient" and not draft.claims:
        return ValidationResult(validation_status="insufficient_evidence", reason="GENERATION_ABSTAINED")

    ordered = [results[claim.claim_id] for claim in claims if claim.claim_id in results]
    supported = sum(item.status is ClaimStatus.SUPPORTED for item in ordered)
    contradicted = sum(item.status is ClaimStatus.CONTRADICTED for item in ordered)
    # A retrievable cited excerpt can still contradict a claim. Track the two metrics independently.
    covered = sum(bool(item.evidence) for item in ordered)
    total = len(claims)
    passed = (
        not error and total > 0 and total == supported == covered
        and semantic_scope == draft.scope and semantic_scope in {"full", "partial"}
    )
    reason = error
    if not reason:
        if passed:
            reason = "ALL_CLAIMS_VERIFIED"
        elif total == 0:
            reason = "INVALID_DRAFT"
        elif contradicted:
            reason = "CONTRADICTED_CLAIMS"
        elif supported != total:
            reason = "UNSUPPORTED_CLAIMS"
        else:
            reason = "INCOMPLETE_ANSWER"
    return ValidationResult(
        validation_passed=passed,
        validation_status=(
            ("verified" if semantic_scope == "full" else "partially_supported") if passed else "unable_to_verify"
        ),
        reason=reason, total_claims=total, supported_claims=supported, contradicted_claims=contradicted,
        unsupported_claims=total - supported - contradicted, citation_coverage=covered / total if total else 0.0,
        claims=ordered, requires_regeneration=not passed,
    )


def public_citations(result: ValidationResult) -> list[dict]:
    if not result.validation_passed:
        return []
    return [
        {**citation.model_dump(mode="json"), "page": citation.page_number, "section": citation.section_title,
         "excerpt": citation.source_excerpt}
        for claim in result.claims
        for citation in claim.evidence
    ]
