"""Bounded legal translation and independent review with the configured Gemini provider."""
from collections import Counter
import re
from time import monotonic
from typing import Literal

from pydantic import BaseModel, Field

from app.config.settings import settings
from app.services.fact_validation_service import _facts, _normalize, validate_facts
from app.services.generation_service import request_structured
from app.services.language_service import SUPPORTED_LANGUAGES, detect_language

_TRANSLATE = """Translate each supplied segment into the specified target language. Return each
ID exactly once. Preserve meaning, names (keep their original spelling), roles, clause identifiers,
dates, quantities, currencies, mandatory and optional language, negatives, conditions, and exceptions.
Translate every sentence in each segment, including mixed-language input. Preserve questions as questions. Never interpret or amend terms."""
_REVIEW = """Independently compare each original and translation. Decide whether every legal fact
and obligation is equivalent, including names, roles, jurisdiction, dates, values, currencies,
modality, prohibitions, conditions and exceptions. Reject omissions and additions. Return one
verdict per ID. Use unverifiable where either text is illegible or meaning is uncertain."""


class TranslationItem(BaseModel):
    id: str
    text: str = Field(min_length=1, max_length=8000)


class Translations(BaseModel):
    items: list[TranslationItem]


class TranslationReview(BaseModel):
    id: str
    verdict: Literal["equivalent", "contradicted", "unverifiable"]


class TranslationReviews(BaseModel):
    items: list[TranslationReview]


def _unique(items, allowed):
    counts = Counter(item.id for item in items)
    return {item.id: item for item in items if item.id in allowed and counts[item.id] == 1}


def _numeric_literals(text):
    return {value.replace(",", "") for value in re.findall(r"\d[\d,]*(?:\.\d+)?", _normalize(text))}


_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|neither|nor|without|prohibited|forbidden|shall\s+not|must\s+not|may\s+not|cannot)\b"
    r"|(?:नहीं|ना|मत|बिना|वर्जित|निषिद्ध)"
    r"|(?:નહીં|ના|વગર|પ્રતિબંધિત|મનાઈ)",
    re.I | re.U,
)


def _has_negation(text: str) -> bool:
    return bool(_NEGATION_RE.search(text or ""))


def _deterministic_agreement(original, translated):
    if validate_facts(translated, [original]) or validate_facts(original, [translated]):
        return False
    if _has_negation(original) != _has_negation(translated):
        return False
    left, right = _facts(original), _facts(translated)
    for field in {"date", "money", "percentage", "duration", "clause_reference"} & (left.keys() | right.keys()):
        if left.get(field) != right.get(field):
            # Different currencies and newly introduced or dropped critical fields require review
            # by a person. Reject rather than displaying an uncertain rendering.
            return False
    return _numeric_literals(original) == _numeric_literals(translated)


def translate_sources(sources, target, *, enabled=None, timeout=None, purpose="document", document_id=None, document_revision=None):
    """Produce one aligned record per passage. Expose only independently verified translations."""
    enabled = settings.TRANSLATION_ENABLED if enabled is None else enabled
    records = [{
        "source_chunk_id": source["source_chunk_id"], "passage_id": source["source_chunk_id"],
        "sentence_id": source["sentence_id"], "clause_id": source["clause_id"],
        "document_id": document_id, "document_revision": document_revision,
        "section": source.get("section"), "source_section": source.get("section"),
        "page_number": source["page_number"], "source_page": source["page_number"],
        "source_language": source["language"], "original_language": source["language"],
        "original_text": source["original_text"],
        "char_start": source["char_start"], "char_end": source["char_end"],
        "source_start": source["char_start"], "source_end": source["char_end"],
        "translated_language": target, "translation_status": "not_required",
        "translation_provider": settings.TRANSLATION_PROVIDER,
        "translation_model": settings.GEMINI_MODEL,
        "translation_confidence": None,
    } for source in sources]
    pending = {}
    indexed = {record["source_chunk_id"]: record for record in records}
    for source in sources:
        languages = source.get("detected_languages") or [source["language"]]
        if not any(language in SUPPORTED_LANGUAGES and language != target for language in languages):
            continue
        key = source["source_chunk_id"]
        indexed[key]["translation_status"] = "unverifiable" if enabled else "skipped"
        if enabled and not source.get("continuation") and len(pending) < settings.TRANSLATION_MAX_SEGMENTS:
            pending[key] = source["original_text"]

    target_name = f"{SUPPORTED_LANGUAGES[target]} ({target})"
    deadline = monotonic() + (settings.TRANSLATION_TIMEOUT_SECONDS if timeout is None else timeout)
    keys = list(pending)
    for start in range(0, len(keys), 8):
        batch = {key: pending[key] for key in keys[start:start + 8]}
        for _ in range(settings.TRANSLATION_MAX_RETRIES + 1):
            if not batch or monotonic() >= deadline:
                break
            try:
                segments = [{"id": key, "original": text} for key, text in batch.items()]
                drafts = request_structured(_TRANSLATE, {"target": target_name, "segments": segments, "purpose": purpose},
                                            Translations, model=settings.GEMINI_MODEL,
                                            timeout=deadline - monotonic())
                review_input = []
                for key, draft in _unique(drafts.items, batch).items():
                    language = detect_language(draft.text)
                    target_matches = language.detected_language == target or language.detected_language == "unknown"
                    if not target_matches or not _deterministic_agreement(batch[key], draft.text):
                        indexed[key]["translation_status"] = "validation_failed"
                        continue
                    review_input.append({"id": key, "original": batch[key], "translation": draft.text})
                if not review_input:
                    continue
                reviewable = {item["id"]: item["translation"] for item in review_input}
                reviews = request_structured(_REVIEW, {"target": target_name, "segments": review_input},
                                             TranslationReviews, model=settings.VERIFICATION_MODEL or settings.GEMINI_MODEL,
                                             timeout=deadline - monotonic())
                for key, review in _unique(reviews.items, reviewable).items():
                    if review.verdict == "equivalent":
                        indexed[key].update(translation_status="validated", translated_text=reviewable[key])
                        batch.pop(key)
                    elif review.verdict == "contradicted":
                        indexed[key]["translation_status"] = "validation_failed"
            except Exception:
                # Provider errors may contain request data. Preserve originals and report status.
                continue
    return records


def translate_query(question, source_language, target_language, timeout):
    source = {
        "source_chunk_id": "question", "sentence_id": "question", "clause_id": "question",
        "page_number": None, "language": source_language, "char_start": 0, "char_end": len(question),
        "original_text": question,
    }
    return translate_sources([source], target_language, timeout=timeout, purpose="query")[0].get("translated_text")
