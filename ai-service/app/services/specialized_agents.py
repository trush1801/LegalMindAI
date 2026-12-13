"""Read-only document agents and their shared evidence aggregation."""

import logging
import re
from time import monotonic

from app.services.agent_runtime import count_tool, current_agent_deadline
from app.services.agent_schemas import AgentInput, AgentRequest, AgentResult
from app.services.evidence_service import check_evidence, retrieve_evidence, scoped_evidence
from app.services.fact_validation_service import find_parallel_conflict
from app.services.query_service import analyze_query
from app.services.vector_service import get_vector_service

logger = logging.getLogger(__name__)
_TERMS = {
    "termination": r"terminat|dismiss|notice period|समाप्त|नोटिस|સમાપ્ત",
    "payment": r"payment|invoice|payable|late fee|भुगतान|ચુકવણી",
    "confidentiality": r"confidential|non.disclosure|गोपनीय|ગોપનીય",
    "liability": r"liabilit|uncapped|exposure|दायित्व|જવાબદારી",
    "indemnity": r"indemni|क्षतिपूर्ति|વળતર",
    "intellectual_property": r"intellectual property|ownership|copyright|work product",
    "dispute_resolution": r"dispute|arbitrat|mediat|विवाद|વિવાદ",
    "arbitration": r"arbitrat|मध्यस्थता|લવાદ",
    "governing_law": r"governing law|choice of law",
    "jurisdiction": r"jurisdiction|venue|forum",
    "data_protection": r"data protection|personal data|privacy|retention|ડેટા",
    "non_compete": r"non.compete|non.solicit",
    "renewal": r"renew|नवीकरण|નવીકરણ",
    "force_majeure": r"force majeure",
    "assignment": r"assign|transfer of rights",
    "warranties": r"warranty|warranties",
    "penalty": r"penalt|liquidated damages|दंड|દંડ",
}
_QUALIFIERS = re.compile(r"\b(?:except|unless|subject to|notwithstanding|supersedes?|amendments?)\b|अपवाद|शर्त|અપવાદ|શરત", re.I)
_SUMMARY_LIMIT = 72
_SUMMARY_BYTES = 72000


def _originals(inp: AgentInput) -> dict:
    req = inp.request
    if not req.analysis:
        return {}
    return scoped_evidence([
        item.model_dump() | {"document_id": req.document_id, "user_id": req.user_id,
                             "index_id": req.index_id or req.document_revision,
                             "original_offset": item.chunk_index}
        for item in req.analysis.sources
    ], req.user_id, req.document_id, req.index_id or req.document_revision)


def _topics(question: str) -> set[str]:
    found = {label for label, pattern in _TERMS.items() if re.search(pattern, question, re.I)}
    if hint := analyze_query(question).clause_hint:
        found.add(hint)
    return found


def _hints(records) -> list[dict]:
    return [item.model_dump(exclude={"corroborated_labels"} if not item.corroborated_labels else None)
            for item in records]


def _matches(record, topics: set) -> bool:
    haystack = " ".join([record.title.casefold(), *record.labels]).replace("-", "_")
    return not topics or any(label in haystack or label.replace("_", " ") in haystack for label in topics)


def _select_evidence(records, originals, *, adjacent=False, references=()):
    chosen = {ref: originals[ref] for item in records for ref in item.source_ids if ref in originals}
    chosen.update({ref: originals[ref] for ref in references if ref in originals})
    ordered = list(originals.values())
    anchors = set(chosen)
    for i, source in enumerate(ordered):
        if source["chunk_id"] not in anchors:
            continue
        if adjacent:
            for neighbor in ordered[max(0, i - 1):i + 2]:
                if neighbor["chunk_index"] != source["chunk_index"] and abs(neighbor["chunk_index"] - source["chunk_index"]) < 1000:
                    chosen.setdefault(neighbor["chunk_id"], neighbor)
    if chosen:
        for source in ordered:
            if _QUALIFIERS.search(source["original_text"]):
                chosen.setdefault(source["chunk_id"], source)
    return sorted(chosen.values(), key=lambda source: source["chunk_index"])[:_SUMMARY_LIMIT]


def rag_agent(inp: AgentInput) -> AgentResult:
    req = inp.request
    if not req.index_id:
        return AgentResult(agent="rag_agent", source="qdrant", status="unavailable",
                           limitations=["Vector indexing is unavailable for this document."])
    primary, context = retrieve_evidence(
        req.user_id, req.document_id, req.index_id, req.expected_chunk_count, inp.route.question,
        "risk" if "risk_agent" in inp.route.agents else "general",
        **({"risk_source_ids": req.risk_source_ids} if req.risk_source_ids else {}),
        **({"document_language": req.document_language} if req.document_language else {}),
    )
    # Stored originals complement vector retrieval for precise amounts and competing deadlines.
    financial_queries = (
        (r"\b(?:monthly payment|monthly fee)\b", r"\b(?:pay|payment|fee)\b.{0,85}\b(?:per month|monthly)\b"),
        (r"\btotal contract value\b", r"\btotal (?:contract value|price|consideration)\b"),
        (r"\b(?:payment|invoice) deadlines?\b", r"\b(?:payment|invoice).{0,65}\bwithin \d+ (?:calendar |business )?days"),
    )
    for question_pattern, evidence_pattern in financial_queries:
        if re.search(question_pattern, inp.route.question, re.I):
            matches = [source for source in _originals(inp).values()
                       if re.search(evidence_pattern, " ".join(source["original_text"].split()), re.I)]
            if matches:
                if re.search(r"\b(?:conflict|contradict|inconsistent)", inp.route.question, re.I):
                    sections = {item.get("section") for item in matches if item.get("section")}
                    matches.extend(item for item in _originals(inp).values() if item.get("section") in sections
                                   and re.search(r"\b(?:priority|overrides?|supersedes?|prevails?)\b", item["original_text"], re.I)
                                   and item not in matches)
                ids = {source["chunk_id"] for source in matches}
                return AgentResult(agent="rag_agent", source="qdrant_and_stored_originals", status="ready",
                                   chunks=matches + [source for source in context if source.get("chunk_id") not in ids][:3])
    decision = check_evidence(primary)
    return AgentResult(agent="rag_agent", source="qdrant", status="ready" if decision.is_sufficient else "empty",
                       chunks=context if decision.is_sufficient else [])


def risk_rank_limit(question: str) -> int:
    if re.search(r"\b(?:top (?:three|3)(?: supported)? risks?|highest risks)\b", question, re.I):
        return 3
    return 1 if re.search(r"\b(?:highest risk|greatest exposure)\b", question, re.I) else 0


def risk_agent(inp: AgentInput) -> AgentResult:
    analysis = inp.request.analysis
    topics = _topics(re.sub(r"\bgreatest exposure\b", "", inp.route.question, flags=re.I))
    severity = re.search(r"\b(critical|high|medium|low)(?:[- ](?:severity|risk)|\b.*\brisks?\b)", inp.route.question, re.I)
    party = inp.route.party.casefold()
    if not party:
        requested = re.search(r"\b(?:affect\w*|risks? for|exposure (?:for|to))\s+(?:the\s+)?(employee|employer|supplier|customer|tenant|landlord|borrower|lender)\b",
                              inp.route.question, re.I)
        party = requested[1].casefold() if requested else ""
    rows = [
        row for row in analysis.risks if _matches(row, topics)
        and (not severity or row.severity == severity[1].casefold())
        and (not party or re.search(r"(?<!\w)" + re.escape(party) + r"(?!\w)", row.party, re.I)
             or row.party.casefold() == "both parties")
    ] if analysis else []
    ranking = risk_rank_limit(inp.route.question)
    if ranking:
        rows = [row for row in rows if row.status == "SUPPORTED" and row.source_ids]
    originals = _originals(inp)
    # Language-model agreement can order original-backed evidence within a severity,
    # while the ranked-risk path retains the recorded severity order and tie-breaks.
    supporting = {
        source_id for clause in analysis.clauses
        if topics.intersection(clause.corroborated_labels).intersection(clause.labels)
        for source_id in clause.source_ids if source_id in originals
    } if analysis and not ranking else set()
    rows.sort(key=lambda row: ({"critical": 0, "high": 1, "medium": 2, "low": 3}.get(row.severity, 4),
                               not supporting.intersection(row.source_ids),
                               row.title.casefold(), tuple(row.source_ids)))
    rows = rows[:ranking or 12]
    chunks = _select_evidence(rows, originals, adjacent=True, references=inp.route.reference_source_ids)
    status = analysis.risk_status if analysis else "unavailable"
    limitations = [] if status == "complete" else ["Stored risk analysis is incomplete or unavailable."]
    if any(row.status == "REQUIRES_REVIEW" for row in rows):
        limitations.append("Some stored findings are marked for review. Treat them as potential concerns.")
    if rows and any(not row.source_ids for row in rows):
        limitations.append("Some stored risk or missing-provision assessments lack original passage support.")
    return AgentResult(agent="risk_agent", source="stored_risk_analysis",
                       status=("partial" if limitations else "ready") if chunks else "empty",
                       chunks=chunks, hints=_hints(rows), limitations=limitations)


def clause_agent(inp: AgentInput) -> AgentResult:
    analysis = inp.request.analysis
    topics = _topics(inp.route.question)
    reference = re.search(r"\b(?:section|clause)\s+(\d+(?:\.\d+)*)", inp.route.question, re.I)
    originals = _originals(inp)
    rows = [
        row for row in [*analysis.clauses, *analysis.provisions]
        if (_matches(row, topics) and not reference) or (
            reference and any(originals.get(key, {}).get("section") == reference[1] for key in row.source_ids)
        )
    ] if analysis and (topics or reference) else []
    if not reference and topics:
        # Agreement can prioritize existing original-backed clauses, never add an evidence source.
        rows.sort(key=lambda row: not (
            any(key in originals for key in row.source_ids)
            and topics.intersection(row.corroborated_labels).intersection(row.labels)
        ))
    rows = rows[:16]
    chunks = _select_evidence(rows, originals, adjacent=True, references=inp.route.reference_source_ids)
    if reference:
        exact = [item for item in originals.values() if str(item.get("clause_number") or item.get("section")) == reference[1]]
        if exact:
            chunks = exact
    if not chunks and analysis:
        # Legacy primary labels can be too broad. A scoped literal clause
        # search is available before spending an embedding request.
        chunks = [item for item in originals.values() if _topics(item["original_text"]) & topics][:_SUMMARY_LIMIT]
    limits = [] if chunks else ["The requested provision could not be located in the stored clause analysis."]
    hints = _hints(rows)
    if analysis and getattr(analysis, "legal_nlp", None):
        hints.append({"inlegalbert_context": analysis.legal_nlp.model_dump(mode="json")})
    return AgentResult(agent="clause_agent", source="stored_clause_analysis", status="ready" if chunks else "empty",
                       chunks=chunks, hints=hints, limitations=limits)


def summary_agent(inp: AgentInput) -> AgentResult:
    req = inp.request
    analysis = req.analysis
    chunks = list(_originals(inp).values())
    complete = bool(analysis and analysis.coverage == "complete" and len(chunks) == len(analysis.sources))
    source = "stored_document_analysis"
    if not chunks and req.index_id and req.expected_chunk_count <= _SUMMARY_LIMIT:
        count_tool("vector_context_reads")
        stored = get_vector_service().context(req.user_id, req.document_id, req.index_id, limit=req.expected_chunk_count + 1)
        chunks = list(scoped_evidence(stored, req.user_id, req.document_id, req.index_id).values())
        complete = len(chunks) == req.expected_chunk_count
        source = "qdrant"
    chunks.sort(key=lambda item: item["chunk_index"])
    byte_count = sum(len(chunk["original_text"].encode("utf-8")) for chunk in chunks)
    if len(chunks) > _SUMMARY_LIMIT or byte_count > _SUMMARY_BYTES:
        # Spread the bounded summary sample across the available original
        # sections. The prompt and user-facing result disclose partial coverage.
        count = max(1, min(_SUMMARY_LIMIT, len(chunks) * _SUMMARY_BYTES // max(1, byte_count)))
        chunks = [chunks[index * len(chunks) // count] for index in range(count)]
        complete = False
    hints = [{"title": analysis.title, "document_type": analysis.document_type, "existing_summary": analysis.summary,
              "structured_facts": analysis.facts, "key_clauses": _hints(analysis.clauses[:20]),
              "major_risks": _hints(analysis.risks[:12]), "provisions": _hints(analysis.provisions[:16]),
              **({"inlegalbert_context": analysis.legal_nlp.model_dump(mode="json")} if getattr(analysis, "legal_nlp", None) else {})}] if analysis else []
    limits = [] if complete else ["Original source coverage is incomplete for a whole-document summary."]
    return AgentResult(agent="summary_agent", source=source, status=("ready" if complete else "partial") if chunks else "empty",
                       chunks=chunks, hints=hints, limitations=limits)


_AGENTS = {fn.__name__: fn for fn in (rag_agent, risk_agent, summary_agent, clause_agent)}


def execute_agent(name: str, inp: AgentInput) -> AgentResult:
    start = monotonic()
    token = current_agent_deadline.set(inp.deadline)
    try:
        if start >= inp.deadline:
            raise TimeoutError
        result = _AGENTS[name](inp)
        if monotonic() >= inp.deadline:
            raise TimeoutError
    except Exception as exc:
        logger.warning("document_agent_error agent=%s category=%s", name, type(exc).__name__)
        source = "qdrant" if name == "rag_agent" else "stored_document_analysis"
        result = AgentResult(agent=name, source=source, status="unavailable",
                             limitations=["A selected document analysis source is temporarily unavailable."])
    finally:
        current_agent_deadline.reset(token)
    result.elapsed_ms = round((monotonic() - start) * 1000, 2)
    logger.info("document_agent agent=%s status=%s source=%s evidence=%d elapsed_ms=%.2f",
                name, result.status, result.source, len(result.chunks), result.elapsed_ms)
    return result


def aggregate_results(req: AgentRequest, results: list[AgentResult]) -> dict:
    distinct_passages = {}
    origins = {}
    aliases = {}
    for result in results:
        for chunk in scoped_evidence(result.chunks, req.user_id, req.document_id,
                                     req.index_id or req.document_revision).values():
            key = (" ".join(chunk["original_text"].split()), chunk.get("char_start"))
            aliases[chunk["chunk_id"]] = key
            if key not in distinct_passages or chunk.get("page_number") and not distinct_passages[key].get("page_number"):
                distinct_passages[key] = chunk
            origins.setdefault(key, set()).add(result.agent)
    limitations = list(dict.fromkeys(item for result in results for item in result.limitations))
    chunks, ids, size = [], {}, 0
    for key, chunk in distinct_passages.items():
        size += len(chunk["original_text"].encode("utf-8"))
        if size > _SUMMARY_BYTES:
            limitation = "Some evidence exceeded the request context budget."
            if limitation not in limitations:
                limitations.append(limitation)
            break
        chunks.append(chunk | {"originating_agents": sorted(origins[key])})
        ids[key] = chunk["chunk_id"]
    def remap(record):
        if isinstance(record, list):
            return [remap(item) for item in record]
        if isinstance(record, dict):
            return {
                key: list(dict.fromkeys(ids[aliases[ref]] for ref in value if aliases.get(ref) in ids))
                if key == "source_ids" else remap(value)
                for key, value in record.items()
            }
        return record

    originals = [chunk["original_text"] for chunk in chunks]
    conflicting = any(find_parallel_conflict(text, originals) for text in originals[:16]) if len(chunks) > 1 else False
    if conflicting:
        limitations.append("Original passages contain apparently conflicting terms. A conclusion requires evidence of which term controls.")
    return {"context": chunks, "limitations": limitations, "evidence_conflicting": conflicting,
            "agent_hints": [{"agent": result.agent, "status": result.status, "records": remap(result.hints)} for result in results]}
