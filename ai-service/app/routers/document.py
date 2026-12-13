import logging
import os
import re
import threading
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from app.config.settings import settings
from app.middleware.auth import require_internal_api_key
from app.services.language_service import detect_language
from app.services.translation_service import translate_sources
from app.services.processing_progress import ProcessingStages
from app.services.extraction_service import extract_text
from app.services.preprocessing_service import clean_text, preprocess_chunks
from app.services.ner_service import extract_entities
from app.services.clause_service import extract_clauses
from app.services.risk_service import analyze_document_risk, LEGAL_DISCLAIMER
from app.services.summary_service import generate_document_summary
from app.services.inlegalbert_service import analyze_legal_nlp, corroborated_clause_labels
from app.services.embedding_service import EmbeddingError, get_embedding_service
from app.services.vector_service import VectorStoreError, get_vector_service, vector_point_id
from app.services.source_evidence import source_passages
from app.services.classification_service import classify_unified_document

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/documents",
    tags=["Document Processing"],
    dependencies=[Depends(require_internal_api_key)],
)


# ─────────────────────────────────────────────
# Response schemas
# ─────────────────────────────────────────────

class ChunkSummary(BaseModel):
    chunk_index:        int
    page:               int
    section:            str | None
    word_count:         int
    has_overlap:        bool
    extraction_method:  str


class ProcessingResponse(BaseModel):
    success:               bool
    document_id:           str
    document_meta:         dict = {}
    message:               str
    # Part 05 — Language
    detected_language:     str | None = None
    language_name:         str | None = None
    language_confidence:   float | None = None
    is_language_supported: bool | None = None
    language_details: dict = {}
    page_languages: list[dict] = []
    translation_segments: list[dict] = []
    ocr_evidence: list[dict] = []
    extraction_warnings: list[str] = []
    extraction_coverage: dict = {}
    # Classification
    classification:        dict = {}
    category:              dict = {}
    # Part 06 — Extraction
    extraction_method:       str | None = None
    total_pages:             int | None = None
    estimated_page_count:    int | None = None
    page_count_is_estimated: bool = False
    # Part 07 — Preprocessing
    raw_chunks:            int | None = None
    processed_chunks:      int | None = None
    total_words:           int | None = None
    extracted_word_count: int | None = None
    translated_word_count: int | None = None
    raw_word_count:        int | None = None
    total_chars:           int | None = None
    cleaning_stats:        dict = {}
    chunk_preview:         list = []
    # Part 08 — Analysis
    legal_nlp: dict = {}
    entities:              list = []
    parties:               list[str] = []
    structured_parties:    list = []
    dates:                 list[str] = []
    structured_dates:      list = []
    amounts:               list[str] = []
    structured_finances:   list = []
    total_entities:        int | None = None
    total_clauses:         int | None = None
    numbered_section_count: int = 0
    clauses_by_type:       dict = {}
    clause_preview:        list = []
    clauses:               list = []
    missing_provisions:    list = []
    # Part 09 — Risk Engine
    overall_risk_score:    int | None = None
    overall_risk_level:    str = "low"
    overall_risk:          dict = {}
    total_risks_found:     int = 0
    risk_findings:         list = []
    disclaimer:            str | None = None
    warnings:              list[str] = []
    # Part 10 — Summary & Vectors
    plain_summary:         str = ""
    full_text:             str = ""
    extracted_text:        str = ""
    key_points:            list[str] = []
    obligations:           list = []
    structured_obligations: list = []
    important_dates:       list = []
    processing_status: str = "failed"
    processing_stage: str = "extracting"
    stage_statuses: dict[str, str] = {}
    embedding_status: str = "pending"
    indexing_status: str = "pending"
    rag_available: bool = False
    expected_chunk_count: int = 0
    indexed_chunk_count: int = 0
    vector_index_id: str | None = None
    processing_error: str | None = None
    processed_at: datetime | None = None


class DocumentHealthResponse(BaseModel):
    status:          str
    pipeline_stages: list[str]
    parts_complete:  list[str]


ANALYSIS_STAGES = (
    "text_extraction", "language_detection", "text_chunking", "named_entity_recognition",
    "clause_extraction", "risk_analysis", "summary_generation",
)
VECTOR_STAGES = ("embedding_generation", "vector_storage")
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _stage_statuses() -> dict[str, str]:
    return dict.fromkeys((*ANALYSIS_STAGES, *VECTOR_STAGES), "pending") | dict.fromkeys(
        ("multilingual_ocr", "text_normalization", "translation", "translation_validation",
         "inlegalbert_model", "inlegalbert_analysis", "inlegalbert_ner",
         "inlegalbert_clause_classification", "evidence_validation"), "not_applicable"
    )


def _extract_upload(file, document_id, file_format, language_override=None, *, stages=None):
    fmt = file_format.lower().lstrip(".")
    if fmt not in {"pdf", "docx", "txt"}:
        raise HTTPException(400, "Unsupported document format.")
    with TemporaryDirectory(prefix="legalmind-extract-") as directory:
        path = Path(directory) / f"document.{fmt}"
        size = 0
        with path.open("wb") as output:
            while block := file.file.read(1024 * 1024):
                size += len(block)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "Document exceeds the 50 MB upload limit.")
                output.write(block)
        return extract_text(path, document_id, fmt, language_override, on_ocr_started=
                            (lambda: stages.__setitem__("multilingual_ocr", "running")) if stages is not None else None)


def _detect_extracted_language(extraction, language_override=None):
    sample = "\n".join(chunk.text[:400] for chunk in extraction.chunks)
    return detect_language(sample, override=language_override)


def _extraction_stages(extraction, stages):
    stages["text_extraction"] = "partially_completed" if extraction.unread_pages else "completed"
    if extraction.ocr_pages:
        stages["multilingual_ocr"] = (
            "failed" if len(extraction.unread_pages) == len(extraction.ocr_pages)
            else "partially_completed" if extraction.unread_pages else "completed"
        )


def _page_texts(extraction):
    pages = {}
    if not extraction.page_count_is_estimated:
        for chunk in extraction.chunks:
            pages.setdefault(chunk.page, []).append(chunk.text)
    return pages


def _aligned_ocr(extraction):
    result, offset = [], 0
    for chunk in extraction.chunks:
        if chunk.ocr_geometry:
            result.append({"page": chunk.page, "char_start": offset, "char_end": offset + len(chunk.text),
                           "language": detect_language(chunk.text).detected_language, **chunk.ocr_geometry})
        offset += len(chunk.text) + 2
    return result


def _coverage(extraction, sources):
    used_ocr = bool(extraction.ocr_pages) or "easyocr" in extraction.extraction_method
    inflated = (extraction.file_format == "pdf" and not used_ocr and extraction.raw_word_count
                and extraction.total_words > extraction.raw_word_count * 1.1)
    uncertain = bool(inflated or extraction.warnings or extraction.unread_pages or used_ocr or any(
        "\ufffd" in source["original_text"] for source in sources
    ))
    return {
        "complete": bool(sources) and not uncertain,
        "expected_pages": extraction.total_pages if not extraction.page_count_is_estimated else None,
        "unread_pages": extraction.unread_pages,
        "source_passage_count": len(sources),
        "method": extraction.extraction_method,
        "ocr_requires_review": used_ocr,
        "possible_duplicate_text": bool(inflated),
    }


def _index_chunks(document_id, user_id, original_name, language, extraction, stages, *, sources=None):
    sources = source_passages(document_id, extraction.chunks, language) if sources is None else sources
    coverage = _coverage(extraction, sources)
    payloads = []
    for source in sources:
        processed = clean_text(source["original_text"], language)
        if not processed.strip():
            # Preserve authoritative source coverage for short fragments and table cells.
            processed = source["original_text"]
        payloads.append(source | {"chunk_index": len(payloads), "processed_text": processed,
                                   "source_filename": Path(original_name).name, "extraction_coverage": coverage})

    result = {"expected_chunk_count": len(payloads), "indexed_chunk_count": 0, "vector_index_id": None}
    vector_service = get_vector_service()
    health_check_fn = getattr(vector_service, "health_check", None)
    if callable(health_check_fn):
        try:
            health_check_fn()
        except Exception as exc:
            stages["vector_storage"] = "failed"
            logger.error("Qdrant health validation failed (%s)", type(exc).__name__)
            result["processing_error"] = str(exc) if isinstance(exc, VectorStoreError) else "Qdrant vector storage is unavailable."
            return result

    try:
        stages["embedding_generation"] = "running"
        embeddings = get_embedding_service().embed_documents([item["processed_text"] for item in payloads])
        stages["embedding_generation"] = "completed"
    except Exception as exc:
        stages["embedding_generation"] = "failed"
        logger.error("Embedding failed (%s)", type(exc).__name__)
        result["processing_error"] = str(exc) if isinstance(exc, EmbeddingError) else "Document embedding failed."
        return result

    try:
        stages["vector_storage"] = "running"
        index_id, count = vector_service.replace_document(user_id, document_id, payloads, embeddings)
        stages["vector_storage"] = "completed"
        result.update(indexed_chunk_count=count, vector_index_id=index_id)
    except Exception as exc:
        stages["vector_storage"] = "failed"
        logger.error("Vector storage failed (%s)", type(exc).__name__)
        result["processing_error"] = str(exc) if isinstance(exc, VectorStoreError) else "Document vector storage failed."
    return result


def _processing_outcome(stages, index_result, *, indexing_only=False):
    required = VECTOR_STAGES if indexing_only else (*ANALYSIS_STAGES, *VECTOR_STAGES)
    incomplete = next((stage for stage in required if stages[stage] not in {"completed", "not_applicable"}), None)
    indexed = (
        bool(index_result.get("vector_index_id"))
        and index_result.get("indexed_chunk_count", 0) > 0
        and index_result.get("indexed_chunk_count") == index_result.get("expected_chunk_count")
    )
    optional_incomplete = next((stage for stage in ("translation", "translation_validation")
                                if stages.get(stage) in {"partially_completed", "failed"}), None)
    incomplete = incomplete or (optional_incomplete if not indexing_only else None)
    retrieval_ready = indexed and stages["text_extraction"] == "completed" and stages["text_chunking"] == "completed"
    completed = not incomplete and retrieval_ready
    failed = not indexing_only and stages["text_extraction"] == "failed"
    status = "completed" if completed else "failed" if failed else "partially_processed"
    error = index_result.get("processing_error") if incomplete in VECTOR_STAGES else None
    if not completed and not error:
        error = f"Document processing did not complete: {(incomplete or 'vector storage').replace('_', ' ')}."
    return {
        **index_result, "success": completed, "processing_status": status,
        "processing_stage": incomplete or ("completed" if completed else "vector_storage"),
        "stage_statuses": stages, "rag_available": retrieval_ready,
        "embedding_status": stages["embedding_generation"], "indexing_status": stages["vector_storage"],
        "processing_error": error, "processed_at": datetime.now(timezone.utc),
    }


@router.post("/reindex")
def reindex_document(
    file: UploadFile = File(...),
    document_id: str = Form(..., pattern=r"^[a-zA-Z0-9_-]{1,128}$"),
    user_id: str = Form(..., pattern=r"^[a-zA-Z0-9_-]{1,128}$"),
    original_name: str = Form(...),
    file_format: str = Form(...),
    language_override: Literal["en", "hi", "gu"] | None = Form(None),
    processing_attempt: str | None = Form(None),
    progress_port: int | None = Form(None, ge=1, le=65535),
):
    stages = ProcessingStages(_stage_statuses(), document_id, processing_attempt, progress_port)
    index_result = {}
    stage = "text_extraction"
    try:
        try:
            stages[stage] = "running"
            extraction = _extract_upload(file, document_id, file_format, language_override)
            if not any(chunk.text.strip() for chunk in extraction.chunks):
                raise ValueError("Empty document")
            if extraction.unread_pages:
                raise ValueError("Re-index requires all original pages")
            stages[stage] = "completed"
            stage = "language_detection"
            stages[stage] = "running"
            language = _detect_extracted_language(extraction, language_override).detected_language
            stages[stage] = "completed"
            stage = "text_chunking"
            stages[stage] = "running"
            chunks = preprocess_chunks(extraction.chunks, document_id, language).chunks
            if not chunks:
                raise ValueError("Empty document")
            stages[stage] = "completed"
        except HTTPException:
            raise
        except Exception as exc:
            logger.error("Re-index preparation failed at %s (%s)", stage, type(exc).__name__)
            stages[stage] = "failed"
        else:
            index_result = _index_chunks(document_id, user_id, original_name, language, extraction, stages)
        if stages[stage] == "failed":
            outcome = _processing_outcome(stages, index_result, indexing_only=True)
            return outcome | {"processing_stage": stage, "processing_error": f"Re-index preparation failed: {stage.replace('_', ' ')}."}
        return _processing_outcome(stages, index_result, indexing_only=True)
    finally:
        stages.close()


# ─────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────

@router.post(
    "/process",
    response_model=ProcessingResponse,
    summary="Process uploaded document",
)
def process_document(
    file: UploadFile = File(...),
    document_id: str = Form(..., pattern=r"^[a-zA-Z0-9_-]{1,128}$"),
    user_id: str = Form(..., pattern=r"^[a-zA-Z0-9_-]{1,128}$"),
    document_type: str = Form(...),
    original_name: str = Form(...),
    file_format: str = Form(...),
    language_override: Literal["en", "hi", "gu"] | None = Form(None),
    processing_attempt: str | None = Form(None),
    progress_port: int | None = Form(None, ge=1, le=65535),
) -> ProcessingResponse:
    stages = ProcessingStages(_stage_statuses(), document_id, processing_attempt, progress_port)
    try:
        return _run_process_document(
            file=file,
            document_id=document_id,
            user_id=user_id,
            document_type=document_type,
            original_name=original_name,
            file_format=file_format,
            language_override=language_override,
            stages=stages,
        )
    finally:
        stages.close()


def _run_process_document(
    *,
    file: UploadFile,
    document_id: str,
    user_id: str,
    document_type: str,
    original_name: str,
    file_format: str,
    language_override: Literal["en", "hi", "gu"] | None,
    stages: ProcessingStages,
) -> ProcessingResponse:
    detected_language = "unknown"
    language_name = "Unknown"
    language_confidence = None
    is_language_supported = False
    language_details = {}
    extraction_result = None

    try:
        stages["text_extraction"] = "running"
        extraction_result = _extract_upload(file, document_id, file_format, language_override, stages=stages)
        _extraction_stages(extraction_result, stages)
        if not any(chunk.text.strip() for chunk in extraction_result.chunks):
            raise ValueError("No readable document text")
        extraction_method = extraction_result.extraction_method
        total_pages = extraction_result.total_pages
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Document extraction failed (%s)", type(exc).__name__)
        stages["text_extraction"] = "failed"
        return ProcessingResponse(
            document_id=document_id, message="No readable text could be extracted.",
            extraction_warnings=extraction_result.warnings if extraction_result else [],
            **_processing_outcome(stages, {}),
        )

    try:
        stages["language_detection"] = "running"
        lang_result = _detect_extracted_language(extraction_result, language_override)
        language_details = lang_result.to_dict()
        detected_language = lang_result.detected_language
        language_name = lang_result.language_name
        language_confidence = lang_result.confidence
        is_language_supported = lang_result.is_supported
        stages["language_detection"] = "completed" if is_language_supported else "partially_completed"
    except Exception as exc:
        logger.error("Language detection failed (%s)", type(exc).__name__)
        stages["language_detection"] = "failed"

    # ── Preprocessing (Part 07) ───────────────────────────────────
    processed_chunks   = []
    raw_chunk_count    = 0
    total_words        = 0
    total_chars        = 0
    cleaning_stats     = {}
    chunk_preview      = []

    try:
        if extraction_result and extraction_result.chunks:
            raw_chunk_count = len(extraction_result.chunks)

            stages["text_chunking"] = "running"
            stages["text_normalization"] = "running"
            preprocess_result = preprocess_chunks(
                chunks=extraction_result.chunks,
                document_id=document_id,
                language_code=detected_language,
            )

            processed_chunks = preprocess_result.chunks
            stages["text_normalization"] = "completed" if processed_chunks else "failed"
            stages["text_chunking"] = "completed" if processed_chunks else "failed"
            total_words      = preprocess_result.total_words
            total_chars      = preprocess_result.total_chars
            cleaning_stats   = preprocess_result.cleaning_stats

            # Build preview (first 5)
            chunk_preview = [
                ChunkSummary(
                    chunk_index=c.chunk_index,
                    page=c.page,
                    section=c.section,
                    word_count=c.word_count,
                    has_overlap=c.has_overlap,
                    extraction_method=c.extraction_method,
                )
                for c in processed_chunks[:5]
            ]

            logger.info(
                f"Preprocessing complete: {raw_chunk_count} → "
                f"{len(processed_chunks)} chunks | {total_words} words"
            )

    except Exception as exc:
        stages["text_chunking"] = "failed"
        if stages["text_normalization"] == "running":
            stages["text_normalization"] = "failed"
        logger.error("Chunking failed (%s)", type(exc).__name__)

    # ── Unified Document Classification (Issue A: single immutable pipeline) ──
    stages["document_classification"] = "running"
    raw_classification_dict, profile = classify_unified_document(
        extraction_result.chunks,
        document_id,
        original_name=original_name,
        declared_type=document_type or "",
    )
    classification_dict = MappingProxyType(raw_classification_dict)
    selected_category = {
        "category_id": classification_dict["category_id"],
        "display_name": classification_dict["selected_category"],
    }
    category_selection = {
        "selected": selected_category,
        "detected": {
            "category_id": classification_dict["detected_category_id"],
            "display_name": classification_dict["detected_category"],
        },
        "confidence": classification_dict["category_confidence"],
        "warnings": list(classification_dict["warnings"]),
    }
    logger.info(
        "Unified classification: %s / %s (family=%s, conf=%s, method=%s)",
        classification_dict["primary_category"],
        classification_dict["subtype"],
        classification_dict["document_family"],
        classification_dict["classification_confidence"],
        classification_dict["classification_method"],
    )
    stages["document_classification"] = "completed"
    legal_nlp = analyze_legal_nlp(
        extraction_result.chunks, detected_language, stages,
        preserve_pages=not extraction_result.page_count_is_estimated,
    )
    precomputed_anchor_scores = legal_nlp.pop("passage_anchor_scores", None)

    # ── Analysis Stage (Part 08) ─────────────────────────
    parties, dates, amounts = [], [], []
    structured_parties, structured_dates, structured_finances = [], [], []
    total_entities, total_clauses = 0, 0
    clauses_by_type, clause_preview, all_clauses = {}, [], []
    numbered_section_count = 0
    missing_provisions = []
    ner_res = None
    clause_res = None   # hoisted so risk stage can access it

    try:
        if processed_chunks:
            stages["named_entity_recognition"] = "running"
            ner_head_active = legal_nlp.get("task_statuses", {}).get("ner") in {"completed", "partially_completed"}
            ner_res    = extract_entities(
                processed_chunks,
                document_id,
                detected_language,
                category_id=selected_category["category_id"],
                legal_nlp_entities=legal_nlp.get("entity_candidates") if ner_head_active else None,
            )
            parties             = ner_res.parties
            structured_parties  = [p.to_dict() for p in ner_res.structured_parties]
            dates               = ner_res.dates
            structured_dates    = [d.to_dict() for d in ner_res.structured_dates]
            amounts             = ner_res.amounts
            structured_finances = [f.to_dict() for f in ner_res.structured_finances]
            total_entities      = ner_res.total_entities
            stages["named_entity_recognition"] = "completed"
            stages["clause_extraction"] = "running"
            clause_head_active = legal_nlp.get("task_statuses", {}).get("clauses") in {"completed", "partially_completed"}
            clause_res = extract_clauses(
                processed_chunks,
                document_id,
                ner_res.entities,
                detected_language,
                profile.contract_analysis,
                category_id=selected_category["category_id"],
                document_family=profile.family,
                clause_candidates=legal_nlp.get("clause_candidates") if clause_head_active else None,
                precomputed_anchor_scores=precomputed_anchor_scores or {},
                ner_dates=ner_res.structured_dates,
                ner_finances=ner_res.structured_finances,
            )

            total_clauses       = clause_res.total_clauses
            numbered_section_count = int(clause_res.stats.get("numbered_section_count", 0))
            clauses_by_type     = clause_res.clauses_by_type
            all_clauses         = [c.to_dict() for c in clause_res.clauses]

            stages["clause_extraction"] = "completed"
            clause_preview = [
                {
                    "clause_type": c.clause_type,
                    "labels":      c.labels,
                    "page":        c.page,
                    "section":     c.section,
                    "confidence":  c.confidence,
                    "text":        c.text[:200],
                }
                for c in clause_res.clauses[:8]
            ]

            logger.info(
                f"Analysis complete ({profile.family}): {total_entities} entities | {total_clauses} clauses"
            )
        if not profile.contract_analysis:
            missing_provisions = list(profile.completeness_checks)
    except Exception as exc:
        failed_stage = "clause_extraction" if stages["named_entity_recognition"] == "completed" else "named_entity_recognition"
        stages[failed_stage] = "failed"
        logger.error("Analysis stage %s failed (%s)", failed_stage, type(exc).__name__)

    # ── Risk Analysis Stage (Part 09) ────────────────────
    overall_risk_score = None
    overall_risk_level = "low"
    risk_findings = []
    total_risks_found = 0
    overall_risk = {}

    sources = []
    risk_result = None
    try:
        sources = source_passages(document_id, extraction_result.chunks, detected_language)
        starts = [unit.char_start for unit in profile.structure]
        for source in sources:
            ordinal = bisect_right(starts, source["char_start"]) - 1
            if ordinal < 0:
                continue
            unit = profile.structure[ordinal]
            if source["char_end"] <= unit.char_end:
                source["structural_unit_id"] = unit.evidence_id
                if unit.kind in {"subsection", "nested_subsection", "paragraph", "order_paragraph"}:
                    source["clause_number"] = unit.number
        if not profile.contract_analysis:
            stages["risk_analysis"] = "not_applicable"
            overall_risk = {"analysis_status": "not_applicable", "limitations": profile.limitations}
        if sources and profile.contract_analysis:
            stages["risk_analysis"] = "running"
            risk_result = analyze_document_risk(
                sources, document_id, category_id=selected_category["category_id"],
                category_confirmed=not category_selection["warnings"],
                coverage=_coverage(extraction_result, sources),
                parties=structured_parties,
            )
            overall_risk_score = risk_result.overall_risk_score
            overall_risk_level = risk_result.overall_risk_level
            overall_risk = {
                "score": overall_risk_score, "level": overall_risk_level,
                "sub_scores": risk_result.sub_scores, "perspective": risk_result.perspective,
                "analysis_status": risk_result.analysis_status, "limitations": risk_result.limitations,
                "stages": risk_result.stages, "extraction_coverage": risk_result.extraction_coverage,
                "analysis_version": risk_result.analysis_version, "provider_calls": risk_result.provider_calls,
                "category_counts": risk_result.category_counts, "severity_counts": risk_result.risk_breakdown,
                "summary": risk_result.summary,
            }
            total_risks_found = risk_result.total_risks_found
            missing_provisions = risk_result.provisions
            labels = risk_result.labels_by_source
            sources_by_chunk = {}
            for source in sources:
                sources_by_chunk.setdefault(source["source_chunk_index"], []).append(source)
            processed_by_index = {chunk.chunk_index: chunk.source_chunk_index for chunk in processed_chunks}
            canonical_text = "\n\n".join(chunk.text for chunk in extraction_result.chunks)
            for clause in all_clauses:
                original_indices = sorted({
                    processed_by_index[index]
                    for index in range(clause["start_chunk_index"], clause["end_chunk_index"] + 1)
                    if index in processed_by_index
                })
                matches = [source for original_index in original_indices
                           for source in sources_by_chunk.get(original_index, [])]
                if matches:
                    first, last = matches[0], matches[-1]
                    clause["source_span"] = {
                        "original_text": canonical_text[first["char_start"]:last["char_end"]], "clause_id": first["clause_id"],
                        "first_page": first["page_number"], "last_page": last["page_number"],
                        "char_start": first["char_start"], "char_end": last["char_end"],
                        "parent_section": str(clause["section"]).rsplit(".", 1)[0] if "." in str(clause["section"]) else None,
                        "sentence_ids": list(dict.fromkeys(item["sentence_id"] for item in matches)),
                    }
                risk_labels = [
                    label
                    for source in matches
                    for label in labels.get(source["source_chunk_id"], ())
                ]
                clause["labels"] = list(dict.fromkeys([
                    *(clause.get("labels") or [clause["clause_type"]]),
                    *risk_labels,
                ]))
                sentence_id_set = {item["sentence_id"] for item in matches}
                clause["related_risk_ids"] = list(dict.fromkeys(
                    finding.risk_id
                    for finding in risk_result.findings
                    if any(ev.sentence_id in sentence_id_set for ev in finding.source_evidence)
                ))
                if legal_nlp.get("clause_candidates"):
                    clause["inlegalbert_corroborated_labels"] = corroborated_clause_labels(
                        matches, labels, legal_nlp["clause_candidates"],
                    )
                clause["label_evidence"] = [
                    {"sentence_id": source["sentence_id"], "clause_id": source["clause_id"],
                     "source_chunk_id": source["source_chunk_id"], "excerpt": source["original_text"],
                     "page_number": source["page_number"], "char_start": source["char_start"],
                     "char_end": source["char_end"], "labels": labels[source["source_chunk_id"]]}
                    for source in matches if labels[source["source_chunk_id"]]
                ]
            failed_risk_stage = any(value in {"failed", "unavailable", "timed_out"} for value in risk_result.stages.values())
            stages["risk_analysis"] = "partially_completed" if failed_risk_stage or not risk_result.extraction_coverage.get("complete") else "completed"
    except Exception as exc:
        stages["risk_analysis"] = "failed"
        logger.error("Risk analysis failed (%s)", type(exc).__name__)

    # Summary and vector processing have separate outcomes.
    plain_summary          = ""
    key_points             = []
    obligations            = []
    structured_obligations = []
    important_dates        = []
    index_result = {}

    if settings.TRANSLATION_ENABLED and any(
        any(language in {"en", "hi", "gu"} and language != settings.TRANSLATION_PIVOT_LANGUAGE
            for language in source.get("detected_languages", [source["language"]])) for source in sources
    ):
        stages["translation"] = "running"
    translation_segments = translate_sources(sources, settings.TRANSLATION_PIVOT_LANGUAGE)
    translation_statuses = {item["translation_status"] for item in translation_segments}
    if translation_statuses - {"not_required", "skipped"}:
        complete_translation = translation_statuses <= {"validated", "not_required"}
        partial_translation = "validated" in translation_statuses
        stages["translation"] = stages["translation_validation"] = (
            "completed" if complete_translation else "partially_completed" if partial_translation else "failed"
        )
    elif stages["translation"] == "running":
        stages["translation"] = "not_applicable"
    aligned = {item["source_chunk_id"]: item for item in translation_segments}
    validated_translations = {}
    for source in sources:
        if segment := aligned.get(source["source_chunk_id"]):
            source.update(translation_status=segment["translation_status"], translated_language=segment["translated_language"])
            if segment.get("translation_status") == "validated" and segment.get("translated_text"):
                validated_translations[source["source_chunk_id"]] = segment["translated_text"]

    try:
        if processed_chunks:
            # 1. Generate Structured Summary
            stages["summary_generation"] = "running"
            summary_res = generate_document_summary(
                document_id=document_id,
                document_type=classification_dict.get("primary_category", document_type),
                chunks=[c.to_dict() for c in processed_chunks],
                parties=parties,
                dates=dates,
                amounts=amounts,
                clauses=[c.to_dict() for c in (clause_res.clauses if clause_res else [])],
                risk_score=overall_risk_score,
                risk_level=overall_risk_level,
                sources=sources if profile.contract_analysis else (), structured_parties=structured_parties,
                typed_dates=structured_dates, risk_result=risk_result,
                validated_translations=validated_translations,
            )

            plain_summary = summary_res.plain_language_summary
            if not profile.contract_analysis:
                plain_summary = f"{profile.category}. {len(profile.structure)} numbered structural units recovered."
                court_lines = profile.court_record.get("court", [])
                if court_lines:
                    plain_summary += f" {court_lines[0].original_text.strip()}."
                plain_summary += " " + " ".join(profile.limitations)
            key_points             = summary_res.key_points
            obligations            = summary_res.obligations
            structured_obligations = [
                o.to_dict() if hasattr(o, "to_dict") else o
                for o in getattr(summary_res, "structured_obligations", [])
            ]
            important_dates        = summary_res.important_dates
            for clause in all_clauses:
                c_start, c_end = clause.get("char_start", 0), clause.get("char_end", 0)
                clause["related_obligations"] = list(dict.fromkeys(
                    ob.get("action", "")[:140]
                    for ob in structured_obligations
                    if ob.get("action") and (
                        (ob.get("section") and ob.get("section") == clause.get("section"))
                        or (c_end > c_start and c_start <= int(ob.get("char_start") or -1) < c_end)
                    )
                ))[:8]

            originals = {item["source_chunk_id"]: item for item in sources}
            malformed = any(
                not item.get("action") or not (source := originals.get(item.get("source_chunk_id")))
                or item.get("supporting_evidence") != source["original_text"]
                or (item.get("char_start"), item.get("char_end")) != (source["char_start"], source["char_end"])
                for item in structured_obligations
            )
            stages["summary_generation"] = "failed" if malformed or not plain_summary.strip() else "completed"
            if malformed:
                extraction_result.warnings.append("Some extracted obligations could not be matched to their original evidence.")
                obligations, structured_obligations = [], []
    except Exception as exc:
        stages["summary_generation"] = "failed"
        logger.error("Summary generation failed (%s)", type(exc).__name__)

    if processed_chunks:
        index_result = _index_chunks(
            document_id, user_id, original_name, detected_language,
            extraction_result, stages, sources=sources or None,
        )
    if risk_result:
        if index_id := index_result.get("vector_index_id"):
            indexed = {source["source_chunk_id"]: vector_point_id(index_id, source["chunk_index"]) for source in sources}
            for finding in risk_result.findings:
                for evidence in finding.source_evidence:
                    evidence.vector_chunk_id = indexed.get(evidence.chunk_id)
        risk_findings = [finding.to_dict() for finding in risk_result.findings]
    if profile.contract_analysis:
        if stages.get("summary_generation") == "failed" or stages.get("risk_analysis") == "failed":
            stages["evidence_validation"] = "failed"
        elif (
            stages.get("summary_generation") == "completed"
            and stages.get("risk_analysis") == "completed"
        ):
            stages["evidence_validation"] = "completed"
        elif stages.get("summary_generation") in {"completed", "partially_completed"} or stages.get("risk_analysis") in {"completed", "partially_completed"}:
            stages["evidence_validation"] = "partially_completed"
    outcome = _processing_outcome(stages, index_result)

    # Construct complete extracted text from all extraction chunks (ERR-DATA-001)
    full_extracted_text = ""
    if extraction_result and getattr(extraction_result, "chunks", None):
        full_extracted_text = "\n\n".join(
            c.text for c in extraction_result.chunks
        )
    elif processed_chunks:
        full_extracted_text = "\n\n".join(
            getattr(c, "text", "") if hasattr(c, "text") else c.get("text", "")
            for c in processed_chunks
        ).strip()

    return ProcessingResponse(
        **outcome,
        document_id=document_id,
        document_meta={
            "document_id": document_id,
            "original_name": original_name,
            "file_format": file_format.lower().lstrip("."),
            "document_type": selected_category["category_id"],
            "language": detected_language,
            "total_pages": total_pages,
        },
        message=outcome["processing_error"] or "Document analysis and indexing completed.",
        detected_language=detected_language,
        language_name=language_name,
        language_confidence=language_confidence,
        is_language_supported=is_language_supported,
        language_details=language_details,
        page_languages=[
            {"page": page, **detect_language("\n".join(parts)).to_dict()}
            for page, parts in _page_texts(extraction_result).items()
        ],
        translation_segments=[item for item in translation_segments if item["translation_status"] != "not_required"],
        ocr_evidence=_aligned_ocr(extraction_result),
        extraction_warnings=extraction_result.warnings,
        extraction_coverage=_coverage(extraction_result, sources),
        classification=dict(classification_dict),
        category={
            "selected": {
                "category_id": selected_category["category_id"],
                "display_name": selected_category["display_name"],
            },
            "detected": {
                "category_id": category_selection["detected"]["category_id"],
                "display_name": category_selection["detected"]["display_name"],
            },
            "confidence": category_selection["confidence"],
        },
        extraction_method=extraction_method,
        total_pages=total_pages,
        estimated_page_count=getattr(extraction_result, "estimated_page_count", total_pages) if extraction_result else total_pages,
        page_count_is_estimated=getattr(extraction_result, "page_count_is_estimated", False) if extraction_result else False,
        raw_chunks=raw_chunk_count,
        processed_chunks=len(processed_chunks),
        total_words=total_words,
        extracted_word_count=extraction_result.total_words if extraction_result else None,
        translated_word_count=sum(len(segment["translated_text"].split()) for segment in translation_segments
                                  if segment.get("translation_status") == "validated" and segment.get("translated_text")),
        raw_word_count=getattr(extraction_result, "raw_word_count", total_words) if extraction_result else total_words,
        total_chars=total_chars,
        cleaning_stats=cleaning_stats,
        chunk_preview=chunk_preview,
        legal_nlp=legal_nlp,
        entities=[e.to_dict() for e in ner_res.entities[:150]] if ner_res else [],
        parties=parties,
        structured_parties=structured_parties,
        dates=dates,
        structured_dates=structured_dates,
        amounts=amounts,
        structured_finances=structured_finances,
        total_entities=total_entities,
        total_clauses=total_clauses,
        numbered_section_count=numbered_section_count,
        clauses_by_type=clauses_by_type,
        clause_preview=clause_preview,
        clauses=all_clauses,
        missing_provisions=missing_provisions,
        overall_risk_score=overall_risk_score,
        overall_risk_level=overall_risk_level,
        overall_risk=overall_risk,
        total_risks_found=total_risks_found,
        risk_findings=risk_findings,
        disclaimer=LEGAL_DISCLAIMER,
        warnings=list(dict.fromkeys(
            (category_selection["warnings"] or [])
            + (getattr(extraction_result, "warnings", []) if extraction_result else [])
        )),
        plain_summary=plain_summary,
        full_text=full_extracted_text,
        extracted_text=full_extracted_text,
        key_points=key_points,
        obligations=obligations,
        structured_obligations=structured_obligations,
        important_dates=important_dates,
    )


class CachedPageRenderRequest(BaseModel):
    user_id: str
    document_id: str
    relative_path: str | None = None
    file_path: str | None = None
    revision: str = "rev-1"
    page: int = 1


_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")
_SAFE_REV_RE = re.compile(r"^[a-zA-Z0-9._-]{1,80}$")
_PAGE_RENDER_LOCK_GUARD = threading.Lock()
_PAGE_RENDER_LOCKS: dict[str, threading.Lock] = {}
_PAGE_RENDER_SEMAPHORE = threading.Semaphore(4)


def _get_page_render_lock(cache_key: str) -> threading.Lock:
    with _PAGE_RENDER_LOCK_GUARD:
        if cache_key not in _PAGE_RENDER_LOCKS:
            if len(_PAGE_RENDER_LOCKS) > 512:
                _PAGE_RENDER_LOCKS.clear()
            _PAGE_RENDER_LOCKS[cache_key] = threading.Lock()
        return _PAGE_RENDER_LOCKS[cache_key]


def _assert_no_symlinks_under_root(storage_root: Path, rel_parts: list[str]) -> Path:
    cursor = storage_root
    for part in rel_parts:
        if not part or part in {".", ".."} or "/" in part or "\\" in part:
            raise HTTPException(403, "Invalid storage path segment.")
        cursor = cursor / part
        if cursor.exists() and cursor.is_symlink():
            raise HTTPException(403, "Symbolic links are not permitted in document storage.")
    resolved = cursor.resolve()
    try:
        resolved.relative_to(storage_root)
    except ValueError as exc:
        raise HTTPException(403, "Resolved path escapes storage root.") from exc
    return cursor


def _resolve_confined_pdf_path(storage_root: Path, relative_path: str | None, file_path: str | None) -> Path:
    raw = relative_path or file_path or ""
    if not raw or "\x00" in raw:
        raise HTTPException(400, "Missing document path.")
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            rel_parts = list(candidate.resolve(strict=False).relative_to(storage_root).parts)
        except ValueError as exc:
            raise HTTPException(403, "Document path outside storage directory.") from exc
    else:
        rel_parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if not rel_parts or any(part in {".", ".."} for part in rel_parts):
        raise HTTPException(403, "Invalid document relative path.")
    safe_path = _assert_no_symlinks_under_root(storage_root, rel_parts)
    if not safe_path.exists() or not safe_path.is_file():
        raise HTTPException(404, "Original PDF unavailable.")
    resolved_file = safe_path.resolve(strict=True)
    try:
        resolved_file.relative_to(storage_root)
    except ValueError as exc:
        raise HTTPException(403, "Document symlink resolves outside storage directory.") from exc
    return resolved_file


def _resolve_cache_png_path(storage_root: Path, user_id: str, document_id: str, revision: str, page: int) -> Path:
    if not _SAFE_ID_RE.match(user_id or "") or not _SAFE_ID_RE.match(document_id or ""):
        raise HTTPException(400, "Invalid user or document cache identifier.")
    if not _SAFE_REV_RE.match(revision or "") or ".." in (revision or ""):
        raise HTTPException(400, "Invalid revision identifier.")
    if page < 1 or page > 5000:
        raise HTTPException(400, "Invalid page number.")
    return _assert_no_symlinks_under_root(
        storage_root,
        [user_id, ".cache", document_id, revision, f"page_{page}.png"],
    )


@router.post("/render-page-cached")
def render_page_cached(req: CachedPageRenderRequest):
    import pymupdf

    storage_root = Path(settings.UPLOAD_DIR).resolve()
    storage_root.mkdir(parents=True, exist_ok=True)
    cache_path = _resolve_cache_png_path(storage_root, req.user_id, req.document_id, req.revision, req.page)
    safe_pdf = _resolve_confined_pdf_path(storage_root, req.relative_path, req.file_path)

    if cache_path.exists() and cache_path.is_file() and cache_path.stat().st_size > 0:
        return Response(
            cache_path.read_bytes(),
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=3600", "X-PDF-Cache": "hit"},
        )

    lock_key = f"{req.user_id}:{req.document_id}:{req.revision}:{req.page}"
    lock = _get_page_render_lock(lock_key)
    with lock:
        if cache_path.exists() and cache_path.is_file() and cache_path.stat().st_size > 0:
            return Response(
                cache_path.read_bytes(),
                media_type="image/png",
                headers={"Cache-Control": "private, max-age=3600", "X-PDF-Cache": "hit"},
            )

        cache_path.parent.mkdir(parents=True, exist_ok=True)

        with _PAGE_RENDER_SEMAPHORE:
            try:
                with pymupdf.open(str(safe_pdf)) as pdf:
                    if req.page > len(pdf):
                        raise HTTPException(404, "Page unavailable.")
                    source = pdf[req.page - 1]
                    scale = min(2, 1600 / max(source.rect.width, source.rect.height))
                    image = source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    png_bytes = image.tobytes("png")
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(422, "Unable to render the original page.") from None

        tmp_path = cache_path.parent / f".tmp.{uuid4().hex}.png"
        try:
            tmp_path.write_bytes(png_bytes)
            os.replace(tmp_path, cache_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return Response(
            png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=3600", "X-PDF-Cache": "miss"},
        )


@router.post("/page-image")
def page_image(page: int = Form(..., ge=1), file: UploadFile = File(...)):
    import pymupdf

    payload = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Document exceeds the upload limit.")
    try:
        with pymupdf.open(stream=payload, filetype="pdf") as pdf:
            if page > len(pdf):
                raise HTTPException(404, "Page unavailable.")
            source = pdf[page - 1]
            scale = min(2, 1600 / max(source.rect.width, source.rect.height))
            image = source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return Response(image.tobytes("png"), media_type="image/png",
                            headers={"Cache-Control": "private, no-store"})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Unable to render the original page.") from None


@router.get(
    "/health",
    response_model=DocumentHealthResponse,
)
async def document_service_health() -> DocumentHealthResponse:
    return DocumentHealthResponse(
        status="operational",
        pipeline_stages=[
            "05_language_detection",   # ✅
            "06_ocr_extraction",       # ✅
            "07_preprocessing",        # ✅
            "08_ner_clauses",          # ✅
            "09_risk_analysis",        # ✅
            "10_embeddings_qdrant",     # ✅
        ],
        parts_complete=["01", "02", "03", "04", "05", "06", "07", "08", "09", "10"],
    )
