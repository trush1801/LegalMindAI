"""Independently audit every generated item before it can become visible output."""

from app.config.settings import settings
from app.services.generation_service import request_structured
from app.services.validation_schemas import AnswerDraft, ClaimAudit, ExtractedClaim

_SYSTEM = """
Extract and classify every factual proposition presented by the answer items, including legal
interpretations, risks, implicit facts and unclassified propositions. Return one audit entry
for each supplied claim_id, in input order. Each audit entry has claim_id, claim_type, and
atomic. Do not copy, rewrite or translate the text. Set atomic=false for multiple independent
propositions or instructions. Parties, amounts, timing, negations, necessary conditions and
exceptions can belong to one proposition. A single risk inference with its essential sourced
premise can also be one proposition. Use other when no category applies.
"""


class ClaimAuditError(ValueError):
    """The claim audit rejected application-owned draft items."""


def extract_claims(draft: AnswerDraft, *, timeout: float) -> list[ExtractedClaim]:
    entries = [
        {"claim_id": f"claim_{position}", "text": claim.text, "kind": claim.kind}
        for position, claim in enumerate(draft.claims, start=1)
    ]
    audit = request_structured(
        _SYSTEM, {"answer_items": entries}, ClaimAudit,
        model=settings.VERIFICATION_MODEL or settings.GEMINI_MODEL, timeout=timeout,
    ).claims
    if len(audit) != len(entries) or any(
        item.claim_id != entry["claim_id"] or not item.atomic
        for item, entry in zip(audit, entries)
    ):
        raise ClaimAuditError("Incomplete or non-atomic claim extraction.")
    # The source of claim text is the original draft. A reviewer can classify
    # or reject an item, but cannot silently edit a value or qualification.
    return [
        ExtractedClaim(claim_id=item.claim_id, claim_type=item.claim_type, atomic=True, text=entry["text"])
        for item, entry in zip(audit, entries, strict=True)
    ]
