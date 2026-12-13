"""
Document Summarization & Obligations Service — Part 10 (v2)

Generates evidence-grounded summary payloads using extracted document structure,
NER entities, classified clauses, and risk assessment findings:
  - Plain-language summary
  - Key points
  - Extracted obligations list (with responsible party, required action, deadline, condition, citation)
  - Important dates & deadlines (with citations)
"""

import logging
import re
from app.services.obligation_service import extract_obligations
from dataclasses import dataclass, field, asdict

from app.services.ner_service import classify_temporal_semantics

logger = logging.getLogger(__name__)


@dataclass
class DocumentSummary:
    document_id:            str
    plain_language_summary: str
    key_points:             list[str] = field(default_factory=list)
    obligations:            list[dict] = field(default_factory=list)
    structured_obligations: list[dict] = field(default_factory=list)
    important_dates:        list[dict] = field(default_factory=list)
    parties_involved:       list[str] = field(default_factory=list)
    overall_risk_level:     str = "low"
    overall_risk_score:     int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def generate_document_summary(
    document_id: str,
    document_type: str,
    chunks: list[dict],
    parties: list[str],
    dates: list[str],
    amounts: list[str],
    clauses: list[dict],
    risk_score: int | None,
    risk_level: str,
    *, sources=(), structured_parties=(), typed_dates=(), risk_result=None,
    validated_translations: dict[str, str] | None = None,
) -> DocumentSummary:
    logger.info(f"Generating summary for document: {document_id}")

    structured_obs = extract_obligations(sources, structured_parties, validated_translations=validated_translations)

    # 1. Plain-Language Summary
    doc_type_clean = document_type.replace("_", " ").title()
    sections = {str(chunk.get("section") or "") for chunk in chunks}
    numbered_count = sum(bool(re.fullmatch(r"(?:\d+(?:\.\d+)*|[IVXLCDM]+)", section, re.I)) for section in sections)
    plain_summary = f"Document category: {doc_type_clean}. "
    if parties:
        plain_summary += f"The named parties are {' and '.join(parties[:2])}. "
    if numbered_count:
        plain_summary += f"The document contains {numbered_count} numbered sections. "
    if amounts:
        plain_summary += f"Financial terms include {', '.join(amounts)}. "
    _DATE_LABELS = {
        "EXECUTION_DATE": "Execution date",
        "EFFECTIVE_DATE": "Effective date",
        "COMMENCEMENT_DATE": "Commencement date",
        "POSSESSION_DATE": "Possession date",
        "EXPIRY_DATE": "Expiry date",
    }
    seen_summary_dates: set[tuple[str, str]] = set()
    for date in typed_dates:
        dt_type = date.get("date_type") if isinstance(date, dict) else getattr(date, "date_type", None)
        orig = date.get("original_text") if isinstance(date, dict) else getattr(date, "original_text", None)
        if dt_type in _DATE_LABELS and orig and (dt_type, orig) not in seen_summary_dates:
            seen_summary_dates.add((dt_type, orig))
            plain_summary += f"{_DATE_LABELS[dt_type]} {orig}. "
    deliverables = [item["action"] for item in structured_obs if item["validation_status"] == "SUPPORTED"
                    and item["obligation_type"] in {"services", "delivery", "reporting"}]
    if deliverables:
        plain_summary += f"Main deliverables include {', '.join(deliverables[:4])}. "
    if risk_result:
        highest = sorted((f for f in risk_result.findings if f.validation_status == "SUPPORTED"),
                         key=lambda f: (-f.risk_score, f.risk_id))[:3]
        if highest:
            plain_summary += f"Principal risks include {', '.join(f.risk_title.lower() for f in highest)}. "
        conflicts = [f for f in risk_result.findings if f.contradiction_status == "CONFIRMED_TEXTUAL_CONFLICT"]
        for conflict in conflicts:
            references = [e.clause_number for e in conflict.source_evidence[:2] if e.clause_number]
            deadlines = [item["deadline"] for item in structured_obs if item["clause_number"] in references
                         and item["obligation_type"] == "payment" and item["deadline"]]
            values = f" ({' and '.join(dict.fromkeys(deadlines))})" if deadlines else ""
            plain_summary += f"Clauses {' and '.join(references)} specify competing terms{values}. "
        reviews = sum(f.validation_status == "REQUIRES_REVIEW" for f in risk_result.findings)
        if reviews:
            plain_summary += f"{reviews} findings await evidence review. "
        if risk_result.analysis_status != "complete":
            plain_summary += f"Analysis coverage is {risk_result.analysis_status}. "
    if risk_score is None:
        plain_summary += "An evidence-supported risk score is unavailable."
    else:
        plain_summary += f"The current risk analysis reports {risk_score}/100 ({risk_level.upper()})."

    # 2. Key Points
    key_points = []
    if parties:
        key_points.append(f"Parties Identified: {', '.join(parties[:2])}")
    if amounts:
        key_points.append(f"Financial Terms/Amounts: {'; '.join(amounts)}")

    clause_types_found = list(dict.fromkeys(
        c.get("clause_name") or c.get("clause_type", "").replace("_", " ").title()
        for c in clauses
        if c.get("clause_type") not in ("other", "parties", "signatures", "preamble", "schedule_doc", "")
    ))
    if clause_types_found:
        key_points.append(f"Key Legal Clauses Present: {', '.join(clause_types_found[:6])}")

    if risk_score is not None:
        key_points.append(f"Overall Risk Level: {risk_level.upper()} (Score: {risk_score}/100)")

    formatted_obs = [
        {"type": item["responsible_party"], "text": item["action"], "page": item["source_page"],
         "section": item["source_clause"], "supporting_evidence": item["supporting_evidence"],
         "deadline": item["deadline"]}
        for item in structured_obs
    ]

    # 4. Important Dates & Deadlines
    structured_dates = []
    for d in dates:
        d_str = str(d)
        matching_page = 1
        matching_sec = None
        for c in clauses:
            if any(term in c.get("text", "").lower() for term in d_str.lower().split()[:2]):
                matching_page = c.get("page", 1)
                matching_sec = c.get("section")
                break

        cit = f"Page {matching_page}" + (f", Section {matching_sec}" if matching_sec else "")
        sem_cat = classify_temporal_semantics(d_str, "")
        structured_dates.append({
            "date_text": d_str,
            "citation": cit,
            "page": matching_page,
            "section": matching_sec,
            "temporal_classification": sem_cat,
        })

    return DocumentSummary(
        document_id=document_id,
        plain_language_summary=plain_summary,
        key_points=key_points,
        obligations=formatted_obs,
        structured_obligations=structured_obs,
        important_dates=structured_dates[:15],
        parties_involved=parties,
        overall_risk_level=risk_level,
        overall_risk_score=risk_score,
    )
