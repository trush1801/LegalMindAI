# ============================================================
# Internal API Key — Standardized Dependency
# Only Node.js/Express backend should call FastAPI
# ============================================================
# pyrefly: ignore [missing-import]
from fastapi import Depends, HTTPException, status
# pyrefly: ignore [missing-import]
from fastapi.security import APIKeyHeader
from app.config.settings import settings
import logging
from secrets import compare_digest

logger = logging.getLogger(__name__)

_api_key_header = APIKeyHeader(name="X-Internal-API-Key", auto_error=False)


# ── Used by routers as Depends(require_internal_api_key) ──
async def require_internal_api_key(
    api_key: str | None = Depends(_api_key_header),
) -> None:
    """
    FastAPI dependency — use this in router dependencies=[Depends(require_internal_api_key)].
    Raises 403 if the key is missing or wrong using constant-time comparison.
    """
    if not api_key or not settings.INTERNAL_API_KEY or not compare_digest(api_key.encode(), settings.INTERNAL_API_KEY.encode()):
        logger.warning("Unauthorized: invalid or missing X-Internal-API-Key")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"success": False, "error": "Forbidden — invalid or missing internal API key"},
        )