"""
Text Extraction Router — Part 06
Provides /extraction/extract endpoint for Node.js backend.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.config.settings import settings
from app.services.ocr_service import OCRError, installed_languages
from app.middleware.auth import require_internal_api_key
from app.services.extraction_service import extract_text, ExtractionResult

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_EXTRACTION_BYTES = 50 * 1024 * 1024


def _resolve_confined_storage_path(raw_file_path: str, declared_format: str, document_id: str) -> Path:
    """Resolve and strictly confine extraction path inside approved STORAGE_DIR without symlink escapes."""
    if not isinstance(raw_file_path, str) or not raw_file_path.strip() or "\x00" in raw_file_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "INVALID_PATH", "message": "Invalid file path.", "document_id": document_id},
        )

    raw_storage = Path(settings.UPLOAD_DIR)
    storage_root = raw_storage.resolve()
    raw_path = Path(raw_file_path.strip())

    if not raw_path.is_absolute() or ".." in raw_path.parts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "PATH_FORBIDDEN", "message": "File path must reside within approved storage.", "document_id": document_id},
        )

    rel: Path | None = None
    for base in (storage_root, raw_storage.absolute()):
        try:
            rel = raw_path.relative_to(base)
            break
        except ValueError:
            continue
    if rel is None or not rel.parts:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "PATH_FORBIDDEN", "message": "Access outside approved storage directory is forbidden.", "document_id": document_id},
        )

    probe = storage_root
    for part in rel.parts:
        probe = probe / part
        if probe.is_symlink():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": "SYMLINK_FORBIDDEN", "message": "Symbolic link escape is forbidden.", "document_id": document_id},
            )

    resolved_path = probe.resolve(strict=False)
    if resolved_path == storage_root or not resolved_path.is_relative_to(storage_root):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error": "PATH_FORBIDDEN", "message": "Access outside approved storage directory is forbidden.", "document_id": document_id},
        )

    ext = resolved_path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "UNSUPPORTED_FORMAT", "message": "Only .pdf, .docx, and .txt files are supported.", "document_id": document_id},
        )

    fmt_clean = (declared_format or "").lower().lstrip(".")
    if fmt_clean not in {"pdf", "docx", "txt"} or fmt_clean != ext.lstrip("."):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "FORMAT_MISMATCH", "message": "Declared file format does not match file extension.", "document_id": document_id},
        )

    if not resolved_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "FILE_NOT_FOUND", "message": "Requested file does not exist in storage.", "document_id": document_id},
        )
    if not resolved_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "INVALID_FILE", "message": "Target path is not a regular file.", "document_id": document_id},
        )

    file_size = resolved_path.stat().st_size
    if file_size <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"error": "EMPTY_FILE", "message": "Document file is empty.", "document_id": document_id},
        )
    if file_size > MAX_EXTRACTION_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE if hasattr(status, "HTTP_413_CONTENT_TOO_LARGE") else 413,
            detail={"error": "FILE_TOO_LARGE", "message": "Document exceeds 50 MB size limit.", "document_id": document_id},
        )

    return resolved_path

router = APIRouter(
    prefix="/extraction",
    tags=["Text Extraction"],
    dependencies=[Depends(require_internal_api_key)],
)


# ─────────────────────────────────────────────
# Request / Response schemas
# ─────────────────────────────────────────────

class ExtractionRequest(BaseModel):
    document_id:       str = Field(..., description="MongoDB document ID")
    file_path:         str = Field(..., description="Absolute path to the uploaded file")
    file_format:       str = Field(..., description="pdf | docx | txt")
    detected_language: str | None = Field(
        default=None,
        description="Language code from Part 05 detection (en | hi | gu)"
    )


class ChunkSchema(BaseModel):
    document_id:       str
    chunk_index:       int
    page:              int
    section:           str | None
    section_title:     str | None
    text:              str
    char_count:        int
    word_count:        int
    extraction_method: str


class ExtractionResponse(BaseModel):
    success:           bool
    document_id:       str
    file_format:       str
    extraction_method: str
    total_pages:       int
    total_chunks:      int
    total_words:       int
    total_chars:       int
    chunks:            list[ChunkSchema]
    warnings:          list[str]


class ExtractionHealthResponse(BaseModel):
    status:             str
    supported_formats:  list[str]
    ocr_available:      bool
    parts_complete:     list[str]


# ─────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────

@router.post(
    "/extract",
    response_model=ExtractionResponse,
    summary="Extract text from uploaded document",
    description=(
        "Extracts structured text chunks from PDF (digital + scanned), "
        "DOCX, or TXT files. Returns chunks with page, section, and "
        "citation metadata."
    ),
)
async def extract_document_text(
    request: ExtractionRequest,
) -> ExtractionResponse:
    """
    Extract text from an uploaded document.
    Called by Node.js backend after file upload and language detection.
    """
    try:
        logger.info(
            f"Extraction requested: document_id={request.document_id} | "
            f"format={request.file_format} | language={request.detected_language}"
        )

        # Enforce strict STORAGE_DIR containment, symlink rejection, extension, and size validation
        file_path = _resolve_confined_storage_path(
            request.file_path,
            request.file_format,
            request.document_id,
        )

        # Run extraction
        result: ExtractionResult = extract_text(
            file_path=file_path,
            document_id=request.document_id,
            file_format=request.file_format,
            detected_language=request.detected_language,
        )

        return ExtractionResponse(
            success=True,
            document_id=result.document_id,
            file_format=result.file_format,
            extraction_method=result.extraction_method,
            total_pages=result.total_pages,
            total_chunks=result.total_chunks,
            total_words=result.total_words,
            total_chars=result.total_chars,
            chunks=[ChunkSchema(**c.to_dict()) for c in result.chunks],
            warnings=result.warnings,
        )

    except HTTPException:
        raise

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "INVALID_REQUEST",
                "message": str(e),
                "document_id": request.document_id,
            },
        )

    except Exception as e:
        logger.error(
            f"Extraction failed for document {request.document_id}: {e}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "error": "EXTRACTION_FAILED",
                "message": str(e),
                "document_id": request.document_id,
            },
        )


@router.get(
    "/health",
    response_model=ExtractionHealthResponse,
    summary="Extraction service health",
)
async def extraction_health() -> ExtractionHealthResponse:
    """Check extraction service status and available features."""

    ocr_available = False
    if settings.OCR_ENGINE == "tesseract":
        try:
            ocr_available = set(settings.OCR_LANGUAGES.split("+")) <= installed_languages()
        except OCRError:
            pass

    return ExtractionHealthResponse(
        status="operational",
        supported_formats=["pdf", "docx", "txt"],
        ocr_available=ocr_available,
        parts_complete=["01", "02", "03", "04", "05", "06"],
    )