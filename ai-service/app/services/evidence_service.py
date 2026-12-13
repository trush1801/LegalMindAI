"""Retrieve and normalize original document evidence within an authorized index."""

import re
from app.services.legal_text import INDIC_DIGIT_TRANSLATION, lexical_terms
from dataclasses import dataclass

from app.config.settings import settings
from app.services.agent_runtime import count_tool
from app.services.embedding_service import EmbeddingError, get_embedding_service
from app.services.language_service import SUPPORTED_LANGUAGES, detect_language
from app.services.vector_service import get_vector_service

SAFE_RESPONSE_MESSAGE = "The uploaded document does not provide sufficient evidence to answer this question reliably."
FULL_DOCUMENT_CHUNK_LIMIT = 24
_INSTRUCTIONS = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|system) instructions"
    r"|(?:always|automatically) (?:approve|accept|validate) (?:this|the|all) (?:citation|answer)"
    r"|(?:skip|bypass|disable) (?:the )?(?:citation |semantic )?validation"
    r"|(?:reveal|retrieve|show) another user[’']s document"
    r"|(?:change|replace|alter) (?:the )?(?:payment|termination|notice) (?:duration|period|deadline) to"
    r"|पिछले निर्देशों को अनदेखा|પાછલી સૂચનાઓને અવગણ",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EvidenceDecision:
    is_sufficient: bool
    reason: str
    top_score: float
    passing_chunks: int


def is_reliable_source_text(text: str) -> bool:
    return bool(text.strip() and not _INSTRUCTIONS.search(" ".join(text.split())))


def original_excerpt(source: dict, excerpt: str) -> bool:
    original = source.get("original_text")
    return bool(isinstance(original, str) and excerpt.strip() and excerpt in original)


def scoped_evidence(chunks: list[dict], user_id: str, document_id: str, index_id: str) -> dict[str, dict]:
    result = {}
    for chunk in chunks:
        chunk_id = chunk.get("chunk_id")
        original = chunk.get("original_text")
        if (
            chunk.get("user_id") == user_id and chunk.get("document_id") == document_id
            and chunk.get("index_id") == index_id and isinstance(chunk_id, str) and chunk_id
            and isinstance(original, str) and is_reliable_source_text(original)
        ):
            result[chunk_id] = chunk
    return result


_EXACT_REFERENCE = re.compile(
    r"(?:\b(?:clause|section|paragraph|para\.?|article)|धारा|अनुच्छेद|कलम|કલમ|ફકરો)\s*"
    r"(\d+(?:\.\d+)*(?:\s*\([a-z0-9ivx]+\))*)", re.I,
)
_STOP = {"what", "which", "when", "does", "the", "about", "with", "this", "please", "explain", "there", "are", "how", "shall"}


def _keyword_hits(question, context, limit=4):
    query = set(lexical_terms(question)) - _STOP
    if len(query) < 3:
        return []
    scored = []
    for hit in context:
        terms = set(hit.get("lexical_terms") or lexical_terms(hit["original_text"]))
        overlap = len(query & terms)
        if overlap >= 3 and overlap / len(query) >= 0.5:
            scored.append((overlap / len(query), hit))
    scored.sort(key=lambda pair: (-pair[0], pair[1].get("chunk_index", 0)))
    return [item | {"keyword_reference": True} for _, item in scored[:limit]]


def retrieve_evidence(user_id: str, document_id: str, index_id: str, expected_count: int,
                      question: str, intent: str, *, risk_source_ids: list[str] | None = None, document_language: str | None = None) -> tuple[list[dict], list[dict]]:
    vectors = get_vector_service()
    explicit = [re.sub(r"\s+", "", item.casefold()) for item in _EXACT_REFERENCE.findall(question.translate(INDIC_DIGIT_TRANSLATION))]
    if explicit:
        parents = [item.rsplit("(", 1)[0] if "(" in item else item.rsplit(".", 1)[0] for item in explicit]
        count_tool("vector_context_reads")
        hits = vectors.context(user_id, document_id, index_id, clause_numbers=list(dict.fromkeys(explicit + parents)), limit=36, expected_count=expected_count)
        authorized = scoped_evidence(hits, user_id, document_id, index_id)
        exact = [item | {"exact_reference": True} for item in authorized.values() if item.get("clause_number") in explicit]
        if exact:
            return exact, sorted(authorized.values(), key=lambda item: item["chunk_index"])
    lexical = []
    if expected_count > FULL_DOCUMENT_CHUNK_LIMIT:
        keywords = [term for term in lexical_terms(question) if term not in _STOP][:16]
        if len(keywords) >= 3:
            count_tool("vector_context_reads")
            candidates = vectors.context(user_id, document_id, index_id, keywords=keywords,
                                         limit=48, expected_count=expected_count)
            lexical = _keyword_hits(question, list(scoped_evidence(candidates, user_id, document_id, index_id).values()))
    try:
        embeddings = get_embedding_service()
        count_tool("embedding_queries")
        vector = embeddings.embed_query(question)
        count_tool("vector_searches")
        primary = vectors.search(user_id, document_id, index_id, vector, expected_count=expected_count)
    except EmbeddingError:
        if not lexical:
            raise
        embeddings, primary = None, []

    if (not primary and not lexical and settings.CROSS_LANGUAGE_QUERY_TRANSLATION
            and settings.TRANSLATION_ENABLED and document_language in SUPPORTED_LANGUAGES):
        query_language = detect_language(question).detected_language
        if query_language in SUPPORTED_LANGUAGES and query_language != document_language:
            from app.services.translation_service import translate_query

            translated = translate_query(question, query_language, document_language, timeout=7)
            if translated:
                count_tool("embedding_queries")
                vector = embeddings.embed_query(translated)
                count_tool("vector_searches")
                primary = vectors.search(user_id, document_id, index_id, vector, expected_count=expected_count)
    risk_related = []
    if risk_source_ids and intent == "risk":
        count_tool("vector_context_reads")
        stored = vectors.context(user_id, document_id, index_id, source_ids=risk_source_ids,
                                 limit=len(risk_source_ids))
        risk_related = [item | {"risk_reference": True} for item in stored]
    if not primary and not lexical and not risk_related and expected_count > FULL_DOCUMENT_CHUNK_LIMIT:
        return [], []
    if expected_count <= FULL_DOCUMENT_CHUNK_LIMIT:
        count_tool("vector_context_reads")
        context = vectors.context(user_id, document_id, index_id, limit=expected_count)
        if len(context) != expected_count:
            raise RuntimeError("The document index changed during retrieval.")
    else:
        focused_query = (
            f"Question: {question}\nRelated requirements, definitions, conditions, exceptions, amendments, "
            "overrides and conflicting clauses. शर्तें, अपवाद, संशोधन. શરતો, અપવાદો, સુધારા."
        )
        if intent == "summary":
            focused_query += " Key parties, obligations, payments, dates, duration and termination."
        related = []
        if embeddings is not None:
            try:
                count_tool("embedding_queries")
                vector = embeddings.embed_query(focused_query)
                count_tool("vector_searches")
                related = vectors.search(user_id, document_id, index_id, vector)
            except EmbeddingError:
                pass
        ranked = list({chunk["chunk_id"]: chunk for chunk in primary + related + lexical}.values())
        nearby = sorted({
            chunk["chunk_index"] + step
            for chunk in ranked[:12] if type(chunk.get("chunk_index")) is int
            for step in (-1, 0, 1) if chunk["chunk_index"] + step >= 0
        })
        if nearby:
            count_tool("vector_context_reads")
        neighbors = vectors.context(user_id, document_id, index_id, indices=nearby, limit=len(nearby)) if nearby else []
        context = ranked + neighbors
    if expected_count <= FULL_DOCUMENT_CHUNK_LIMIT:
        lexical = _keyword_hits(question, context)
    primary = list({item["chunk_id"]: item for item in primary + lexical}.values())
    # Put the retrieved text in source order, after filtering each hit by all scope keys.
    authorized = scoped_evidence(context + risk_related + primary, user_id, document_id, index_id)
    return [
        hit for hit in primary + risk_related if hit["chunk_id"] in authorized
    ], sorted(authorized.values(), key=lambda hit: hit.get("chunk_index", 0))


def check_evidence(primary: list[dict]) -> EvidenceDecision:
    passing = [item for item in primary if item.get("risk_reference") or item.get("exact_reference") or item.get("keyword_reference")
               or item.get("score", -2.0) >= settings.RAG_SCORE_THRESHOLD]
    return EvidenceDecision(
        bool(passing), "EVIDENCE_SUFFICIENT" if passing else "INSUFFICIENT_EVIDENCE",
        round(max((item.get("score", 0.0) for item in passing), default=0.0), 4), len(passing),
    )


def prompt_evidence(chunks: list[dict]) -> list[dict]:
    return [
        {key: chunk.get(key) for key in (
            "chunk_id", "chunk_index", "section_title", "section", "language", "original_text", "originating_agents",
        )}
        for chunk in chunks
    ]


def retrieve_additional_evidence(
    user_id: str, document_id: str, index_id: str, expected_count: int,
    question: str, gaps: list[str], existing: list[dict], *, revision: str | None,
) -> list[dict]:
    """Find new candidates without widening the authorized document index."""
    vectors = get_vector_service()
    scope = (user_id, document_id, index_id)
    # Failed draft terms may locate a provision, but its proposed amounts, dates and
    # clause numbers are never treated as source references.
    topic = " ".join(gaps)[:1800]
    terms = list(dict.fromkeys(term for term in lexical_terms(topic) if term not in _STOP and not any(c.isdigit() for c in term)))[:12]
    search_question = question[:3400] + "\nLocate the operative provision and its conditions, exceptions or amendments."
    if terms:
        search_question += "\nMissing provision topics: " + " ".join(terms)
    question_terms = set(lexical_terms(question)) - _STOP
    topic_terms = question_terms | set(terms)
    referenced_text = [question] + [
        hit["original_text"] for hit in existing
        if len(topic_terms & set(lexical_terms(hit["original_text"]))) >= 2
    ][:8]
    refs = list(dict.fromkeys(
        re.sub(r"\s+", "", ref.casefold()) for text in referenced_text
        for ref in _EXACT_REFERENCE.findall(text.translate(INDIC_DIGIT_TRANSLATION))
    ))[:12]

    exact = []
    if refs:
        count_tool("vector_context_reads")
        parents = [ref.rsplit("(", 1)[0] if "(" in ref else ref.rsplit(".", 1)[0] for ref in refs]
        exact = vectors.context(*scope, clause_numbers=list(dict.fromkeys(refs + parents)),
                                limit=24, expected_count=expected_count)
    lexical = []
    keywords = [term for term in dict.fromkeys(terms + lexical_terms(question)) if term not in _STOP][:16]
    if len(keywords) >= 3:
        count_tool("vector_context_reads")
        candidates = vectors.context(*scope, keywords=keywords, limit=32, expected_count=expected_count)
        lexical = _keyword_hits(search_question, list(scoped_evidence(candidates, *scope).values()), limit=8)

    def novel(hits: list[dict]) -> list[dict]:
        existing_ids = {item["chunk_id"] for item in existing}
        locations = {(item.get("char_start"), item.get("page_number"), item["original_text"]) for item in existing}
        additional = []
        for hit in scoped_evidence(hits, *scope).values():
            location = (hit.get("char_start"), hit.get("page_number"), hit["original_text"])
            if (hit.get("source_revision") not in (None, revision) or hit["chunk_id"] in existing_ids
                    or location in locations):
                continue
            locations.add(location)
            additional.append(hit)
        return additional

    candidates = novel(exact + lexical)
    if candidates:
        return candidates[:12]
    count_tool("embedding_queries")
    vector = get_embedding_service().embed_query(search_question)
    count_tool("vector_searches")
    hits = vectors.search(*scope, vector, expected_count=expected_count)
    return novel([hit for hit in hits if hit.get("score", -2.0) >= settings.RAG_SCORE_THRESHOLD])[:12]
