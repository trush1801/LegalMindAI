"""Internal vector lifecycle endpoints. Express supplies the document's owner."""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.middleware.auth import require_internal_api_key
from app.services.vector_service import get_vector_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/vector", dependencies=[Depends(require_internal_api_key)])


class DocumentScope(BaseModel):
    document_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    user_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")


@router.post("/delete")
def delete_document_vectors(scope: DocumentScope):
    try:
        get_vector_service().delete_document(scope.user_id, scope.document_id)
    except Exception as exc:
        logger.error("Vector deletion failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Document vectors could not be deleted.") from None
    return {"success": True}
