"""Internal, bounded document assistant API."""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.config.settings import settings
from app.middleware.auth import require_internal_api_key
from app.services.agent_schemas import AgentRequest, Intent
from app.services.graph_service import limited_response, run_agent_graph
from app.services.query_service import analyze_query
from typing import get_args

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/query", dependencies=[Depends(require_internal_api_key)])
_MAX_BODY_BYTES = 320_000


@router.post("/router-test")
@router.post("/ask")
async def ask_question(request: Request):
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > _MAX_BODY_BYTES:
            raise HTTPException(413, "Document assistant context exceeds its request limit.")
        body.extend(part)
    try:
        req = AgentRequest.model_validate_json(body)
    except ValidationError:
        # Avoid echoing a rejected document excerpt or history entry in error details.
        raise HTTPException(422, "Invalid document assistant payload or authorization scope.") from None
    try:
        result = await asyncio.wait_for(
            run_in_threadpool(run_agent_graph, req.document_id, req.user_id, req.index_id,
                              req.expected_chunk_count, req.query, request=req),
            timeout=settings.RAG_ANSWER_TIMEOUT_SECONDS + 0.5,
        )
    except TimeoutError:
        result = limited_response(req, "GRAPH_DEADLINE")
    except Exception as exc:
        logger.error("document_assistant_failed type=%s", type(exc).__name__)
        raise HTTPException(503, "Document analysis is temporarily unavailable.") from None
    return {"success": True, "data": result}


@router.get("/categories")
def list_categories():
    return {"success": True, "data": {
        "intents": get_args(Intent),
        "routes": ["RAG Path", "Risk Path", "Summary Path", "Clause Path", "Multi-agent Path"],
        "evidence_gate": True,
    }}


@router.get("/health")
def query_health():
    return {"status": "healthy", "analyzer_smoke": analyze_query("what is the risk of early termination")}
