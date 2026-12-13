"""Reanalyze authoritative passages from a scoped, verified document index."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from app.middleware.auth import require_internal_api_key
from app.routers.vector import DocumentScope
from app.services.category_registry import select_category
from app.services.risk_service import analyze_document_risk, LEGAL_DISCLAIMER, risk_config
from app.services.vector_service import get_vector_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/risk", tags=["Risk Analysis Engine"], dependencies=[Depends(require_internal_api_key)])


class RiskAnalyzeRequest(DocumentScope):
    index_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_chunk_count: int = Field(gt=0, le=2048)
    perspective: str | None = Field(default=None, max_length=80)
    category_id: str | None = Field(default=None, max_length=64)


@router.post("/analyze")
def analyze_risk(request: RiskAnalyzeRequest) -> dict:
    try:
        stored = get_vector_service().context(
            request.user_id, request.document_id, request.index_id, limit=request.expected_chunk_count + 1,
        )
    except Exception as exc:
        logger.warning("risk_retrieval_failed type=%s", type(exc).__name__)
        raise HTTPException(503, "Document evidence retrieval is temporarily unavailable.") from None
    if len(stored) != request.expected_chunk_count:
        raise HTTPException(409, "The requested verified document index is unavailable.")
    if not all("source_chunk_id" in item and "char_start" in item for item in stored):
        raise HTTPException(409, "Re-index this document to establish sentence-level risk evidence.")
    ordered = sorted(stored, key=lambda source: source["chunk_index"])
    coverage = ordered[0].get("extraction_coverage") or {"complete": False}
    preferred_category = (request.category_id or ordered[0].get("category_id") or "").strip()
    selection = select_category(
        " ".join(source["original_text"] for source in ordered),
        ordered[0].get("source_filename", ""),
        user_choice=preferred_category,
    )
    result = analyze_document_risk(
        [source | {"vector_chunk_id": source["chunk_id"]} for source in ordered], request.document_id,
        category_id=selection["selected"]["category_id"], category_confirmed=not selection["warnings"],
        coverage=coverage, perspective=request.perspective,
    )
    return {"success": True, **result.model_dump(mode="json")}


@router.get("/categories")
def list_risk_categories():
    return {"categories": list(risk_config()["labels"]), "disclaimer": LEGAL_DISCLAIMER}


@router.get("/health")
def risk_health():
    return {"status": "operational", "analysis_version": risk_config()["version"]}
