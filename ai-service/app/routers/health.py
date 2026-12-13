"""Liveness is process-only. Readiness verifies the vector stack."""

import logging
from importlib import import_module

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse

from app.config.settings import settings
from app.middleware.auth import require_internal_api_key
from app.services.inlegalbert_service import inlegalbert
from app.services.embedding_service import get_embedding_service
from app.services.vector_service import get_vector_service
from app.services.ocr_service import OCRError, installed_languages

logger = logging.getLogger(__name__)
router = APIRouter()
internal = [Depends(require_internal_api_key)]


@router.get("/")
def health_check():
    return {"success": True, "service": settings.APP_NAME, "version": settings.APP_VERSION}


@router.get("/nlp-model", dependencies=internal)
def nlp_model_health():
    return inlegalbert.health()


@router.get("/chain-test", dependencies=internal)
def chain_test():
    return health_check()


@router.get("/gemini-probe", dependencies=internal)
def gemini_probe():
    configured = bool(settings.GEMINI_API_KEY.strip() and settings.GEMINI_MODEL.strip())
    return {"success": configured, "configured": configured,
            "status": "configured" if configured else "not_configured", "model": settings.GEMINI_MODEL}


@router.get("/qdrant", dependencies=internal)
def qdrant_health() -> Response:
    try:
        get_vector_service().ensure_collection(refresh=True)
        return JSONResponse(status_code=200, content={
            "success": True,
            "status": "healthy",
            "mode": settings.QDRANT_MODE,
            "collection": settings.QDRANT_COLLECTION,
        })
    except Exception as exc:
        logger.warning("Qdrant health check failed (%s)", type(exc).__name__)
        return JSONResponse(status_code=503, content={
            "success": False,
            "status": "unavailable",
            "mode": settings.QDRANT_MODE,
            "collection": settings.QDRANT_COLLECTION,
        })


@router.get("/status", dependencies=internal)
@router.get("/ready", dependencies=internal)
def readiness() -> Response:
    checks = {}
    for module in ("fastapi", "langgraph", "google.genai", "pymupdf", "docx", "PIL"):
        try:
            import_module(module)
            checks[module] = True
        except Exception as exc:
            logger.warning("Readiness import failed for %s (%s)", module, type(exc).__name__)
            checks[module] = False

    checks["internal_auth"] = bool(settings.INTERNAL_API_KEY)
    checks["gemini_generation_configured"] = gemini_probe()["configured"]
    for name, check in (
        ("qdrant_collection", lambda: get_vector_service().ensure_collection(refresh=True)),
        ("embedding_provider", lambda: get_embedding_service().embed_query("LegalMind readiness probe.")),
    ):
        try:
            check()
            checks[name] = True
        except Exception as exc:
            logger.warning("Readiness check %s failed (%s)", name, type(exc).__name__)
            checks[name] = False

    ready = all(checks.values())
    try:
        ocr_ready = settings.OCR_ENGINE == "tesseract" and set(settings.OCR_LANGUAGES.split("+")) <= installed_languages()
    except OCRError:
        ocr_ready = False
    return JSONResponse(status_code=200 if ready else 503, content={
        "success": ready, "checks": checks, "ocr_ready": ocr_ready,
        "embedding_model": settings.EMBEDDING_MODEL, "embedding_dimension": settings.EMBEDDING_DIMENSION,
        "vector_provider": settings.VECTOR_DB_PROVIDER, "vector_mode": settings.QDRANT_MODE,
        "vector_collection": settings.QDRANT_COLLECTION,
        "inlegalbert": inlegalbert.health(),
    })
