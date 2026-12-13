"""Persistent Qdrant storage scoped to an authorized owner and document."""

import hashlib
import json
import logging
import threading
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import lru_cache
from time import sleep
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.config.settings import Settings, settings
from app.services.legal_text import lexical_terms

logger = logging.getLogger(__name__)


class VectorStoreError(RuntimeError):
    pass


def vector_point_id(index_id: str, chunk_index: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"legalmind:{index_id}:{chunk_index}"))


class VectorService:
    def __init__(self, config: Settings, client=None):
        self.config = config
        self.collection = config.QDRANT_COLLECTION
        if not self.collection.strip():
            raise VectorStoreError("A Qdrant collection must be configured.")
        model = config.EMBEDDING_MODEL.removeprefix("models/").strip()
        self.vector_name = "embedding_" + hashlib.sha256(
            f"{config.EMBEDDING_PROVIDER}:{model}:{config.EMBEDDING_DIMENSION}".encode()
        ).hexdigest()[:24]
        self.model = model
        self.dimension = config.EMBEDDING_DIMENSION
        self._lock = threading.RLock()
        self._local_lock = threading.RLock()
        self._initialized = False
        if client is not None:
            self.client = client
        elif config.QDRANT_MODE == "local":
            self.client = QdrantClient(path=str(config.QDRANT_LOCAL_PATH))
        else:
            url = urlsplit(config.QDRANT_URL)
            if config.QDRANT_MODE == "cloud":
                if url.scheme != "https" or not url.hostname or not config.QDRANT_API_KEY:
                    raise VectorStoreError("Qdrant Cloud requires an HTTPS URL and API key.")
            elif url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise VectorStoreError("Docker Qdrant requires a loopback HTTP URL.")
            self.client = QdrantClient(
                url=config.QDRANT_URL, api_key=config.QDRANT_API_KEY or None,
                timeout=config.QDRANT_TIMEOUT_SECONDS,
            )

    def _request(self, operation, *args, **kwargs):
        operation_name = getattr(operation, "__name__", type(operation).__name__)
        for attempt in range(3):
            try:
                return operation(*args, **kwargs)
            except (ResponseHandlingException, UnexpectedResponse) as exc:
                code = getattr(exc, "status_code", None)
                if attempt == 2 or code not in {None, 408, 429, 500, 502, 503, 504}:
                    raise VectorStoreError(f"Qdrant {operation_name} failed.") from None
                logger.warning("Qdrant %s failed transiently (attempt %s, status %s)", operation_name, attempt + 1, code)
                sleep(0.5 * 2**attempt)

    def _io_guard(self):
        return self._local_lock if self.config.QDRANT_MODE == "local" else nullcontext()

    def ensure_collection(self, *, refresh=False):
        if self._initialized and not refresh:
            return
        with self._lock:
            if self._initialized and not refresh:
                return
            self._initialized = False
            if not self._request(self.client.collection_exists, self.collection):
                try:
                    self._request(
                        self.client.create_collection, self.collection,
                        vectors_config={self.vector_name: models.VectorParams(size=self.dimension, distance=models.Distance.COSINE)},
                    )
                except VectorStoreError:
                    if not self._request(self.client.collection_exists, self.collection):
                        raise
            info = self._request(self.client.get_collection, self.collection)
            vectors = info.config.params.vectors
            expected = vectors.get(self.vector_name) if isinstance(vectors, dict) and len(vectors) == 1 else None
            if expected is None or expected.size != self.dimension or expected.distance != models.Distance.COSINE:
                raise VectorStoreError("Qdrant collection embedding settings differ. Use a new collection and re-index.")
            if self.config.QDRANT_MODE != "local":
                payload_indexes = (
                    ("user_id", models.PayloadSchemaType.KEYWORD),
                    ("document_id", models.PayloadSchemaType.KEYWORD),
                    ("index_id", models.PayloadSchemaType.KEYWORD),
                    ("clause_number", models.PayloadSchemaType.KEYWORD),
                    ("source_chunk_id", models.PayloadSchemaType.KEYWORD),
                    ("lexical_terms", models.PayloadSchemaType.KEYWORD),
                    ("chunk_index", models.PayloadSchemaType.INTEGER),
                )
                existing_schema = info.payload_schema or {}
                for field, schema_type in payload_indexes:
                    if field not in existing_schema:
                        self._request(
                            self.client.create_payload_index, self.collection,
                            field_name=field, field_schema=schema_type, wait=True,
                        )
            self._initialized = True

    def health_check(self) -> dict:
        self.ensure_collection()
        return {"ok": True, "collection": self.collection, "mode": self.config.QDRANT_MODE}

    @staticmethod
    def _match(field: str, value: str):
        return models.FieldCondition(key=field, match=models.MatchValue(value=value))

    def _scope(self, user_id: str, document_id: str, index_id: str | None = None):
        if not user_id.strip() or not document_id.strip():
            raise VectorStoreError("Vector access requires a document and its owner.")
        conditions = [self._match("user_id", user_id), self._match("document_id", document_id)]
        if index_id:
            conditions.append(self._match("index_id", index_id))
        return models.Filter(must=conditions)

    def replace_document(self, user_id: str, document_id: str, chunks: list[dict], vectors: list[list[float]]) -> tuple[str, int]:
        scope = self._scope(user_id, document_id)
        if not chunks or len(chunks) != len(vectors):
            raise VectorStoreError("Vector and chunk counts must match and be nonzero.")
        if len({chunk["chunk_index"] for chunk in chunks}) != len(chunks):
            raise VectorStoreError("Document chunk indexes must be unique.")
        index_id = hashlib.sha256(json.dumps(
            [self.collection, self.vector_name, "lexical-v1", user_id, document_id, chunks],
            sort_keys=True, ensure_ascii=False,
        ).encode()).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat()
        points = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            point_id = vector_point_id(index_id, chunk["chunk_index"])
            points.append(models.PointStruct(
                id=point_id, vector={self.vector_name: vector},
                payload={
                    **chunk, "chunk_id": point_id, "passage_id": chunk.get("source_chunk_id") or point_id,
                    "document_id": document_id, "user_id": user_id,
                    "source_page": chunk.get("page_number"), "source_section": chunk.get("section"),
                    "lexical_terms": lexical_terms(chunk["original_text"]),
                    "index_id": index_id, "embedding_model": self.model,
                    "embedding_version": self.vector_name, "embedding_dimension": self.dimension,
                    "created_at": created_at,
                },
            ))

        self.ensure_collection()
        with self._io_guard():
            for start in range(0, len(points), 64):
                self._request(
                    self.client.upsert, self.collection, points=points[start:start + 64], wait=True,
                )
            count = self._request(
                self.client.count, self.collection, count_filter=self._scope(user_id, document_id, index_id),
                exact=True,
            ).count
            if count != len(points):
                raise VectorStoreError("Qdrant could not verify the expected vector count.")
            stale = models.Filter(must=scope.must, must_not=[self._match("index_id", index_id)])
            self._delete(stale)
            return index_id, count

    def search(
        self, user_id: str, document_id: str, index_id: str, query_vector: list[float],
        *, expected_count: int | None = None,
    ) -> list[dict]:
        if not index_id:
            raise VectorStoreError("Search requires a verified document index.")
        scope = self._scope(user_id, document_id, index_id)
        self.ensure_collection()
        with self._io_guard():
            if expected_count is not None:
                actual_count = self._request(
                    self.client.count, self.collection, count_filter=scope, exact=True,
                ).count
                if actual_count != expected_count:
                    raise VectorStoreError("The verified document index is unavailable. Re-index the document.")
            hits = self._request(
                self.client.query_points, self.collection,
                query=query_vector, using=self.vector_name, query_filter=scope,
                limit=self.config.RAG_TOP_K, score_threshold=self.config.RAG_SCORE_THRESHOLD,
                with_payload=True,
            ).points
        return [
            {**hit.payload, "score": hit.score, "text": hit.payload["original_text"],
             "page": hit.payload.get("page_number")}
            for hit in hits
            if hit.payload and hit.payload.get("user_id") == user_id
            and hit.payload.get("document_id") == document_id and hit.payload.get("index_id") == index_id
            and hit.payload.get("chunk_id") == str(hit.id)
        ]

    @staticmethod
    def cross_language_lexical_terms(query_text: str) -> list[str]:
        """Expand legal query terms across English, Hindi, and Gujarati for lexical recall."""
        synonyms = {
            ("payment", "pay", "fee", "भुगतान", "किराया", "ચુકવણી", "ભાડું"): ["payment", "भुगतान", "ચુકવણી", "rent", "किराया", "ભાડું"],
            ("termination", "terminate", "cancel", "समाप्ति", "रद्द", "સમાપ્તિ", "રદ"): ["termination", "समाप्ति", "સમાપ્તિ"],
            ("notice", "notify", "सूचना", "नोटिस", "નોટિસ", "સૂચના"): ["notice", "सूचना", "नोटिस", "નોટિસ"],
            ("confidential", "confidentiality", "गोपनीयता", "ગુપ્તતા"): ["confidential", "गोपनीयता", "ગુપ્તતા"],
            ("indemnify", "indemnity", "क्षतिपूर्ति", "નુકસાન"): ["indemnify", "क्षतिपूर्ति", "નુકસાન"],
            ("dispute", "arbitration", "विवाद", "मध्यस्थता", "તકરાર", "મધ્યસ્થી"): ["dispute", "विवाद", "તકરાર"],
            ("renewal", "renew", "नवीनीकरण", "નવીકરણ"): ["renewal", "नवीनीकरण", "નવીકરણ"],
        }
        base = set(lexical_terms(query_text or ""))
        q_low = (query_text or "").lower()
        expanded = set(base)
        for keys, targets in synonyms.items():
            if any(k in q_low or k in base for k in keys):
                expanded.update(targets)
        return sorted(expanded)[:24]

    def hybrid_search(
        self, user_id: str, document_id: str, index_id: str,
        query_vector: list[float], query_text: str,
        *, expected_count: int | None = None, k: int = 60,
    ) -> list[dict]:
        """Combine dense semantic retrieval and cross-language lexical retrieval via Reciprocal Rank Fusion."""
        dense_hits = self.search(
            user_id, document_id, index_id, query_vector, expected_count=expected_count,
        )
        kw = self.cross_language_lexical_terms(query_text)
        lexical_hits = []
        if kw:
            lexical_hits = self.context(
                user_id, document_id, index_id,
                limit=self.config.RAG_TOP_K, keywords=kw, expected_count=expected_count,
            )

        rrf_scores: dict[str, float] = {}
        by_id: dict[str, dict] = {}
        for rank, item in enumerate(dense_hits, start=1):
            cid = item.get("chunk_id") or item.get("source_chunk_id")
            if not cid:
                continue
            by_id[cid] = item
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (k + rank)

        for rank, item in enumerate(lexical_hits, start=1):
            cid = item.get("chunk_id") or item.get("source_chunk_id")
            if not cid:
                continue
            if cid not in by_id:
                by_id[cid] = {
                    **item,
                    "score": float(item.get("score") or 0.0),
                    "text": item["original_text"],
                    "page": item.get("page_number"),
                }
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (k + rank)

        ranked_ids = sorted(rrf_scores, key=lambda cid: rrf_scores[cid], reverse=True)[:self.config.RAG_TOP_K]
        return [{**by_id[cid], "rrf_score": round(rrf_scores[cid], 6)} for cid in ranked_ids]

    def context(
        self, user_id: str, document_id: str, index_id: str, *, limit: int,
        indices: list[int] | None = None, source_ids: list[str] | None = None,
        clause_numbers: list[str] | None = None, keywords: list[str] | None = None,
        expected_count: int | None = None,
    ) -> list[dict]:
        if not index_id:
            raise VectorStoreError("Context lookup requires a verified document index.")
        if limit <= 0:
            return []
        scope = self._scope(user_id, document_id, index_id)
        if indices is not None:
            scope.must.append(models.FieldCondition(
                key="chunk_index", match=models.MatchAny(any=indices),
            ))
        if clause_numbers:
            scope.must.append(models.FieldCondition(key="clause_number", match=models.MatchAny(any=clause_numbers)))
        if source_ids:
            scope.must.append(models.FieldCondition(key="source_chunk_id", match=models.MatchAny(any=source_ids)))
        if keywords:
            scope.must.append(models.FieldCondition(key="lexical_terms", match=models.MatchAny(any=keywords)))
        self.ensure_collection()
        with self._io_guard():
            if expected_count is not None:
                verified_count = self._request(
                    self.client.count, self.collection,
                    count_filter=self._scope(user_id, document_id, index_id), exact=True,
                ).count
                if verified_count != expected_count:
                    raise VectorStoreError("The verified document index is unavailable. Re-index the document.")
            records, _ = self._request(
                self.client.scroll, self.collection, scroll_filter=scope, limit=limit,
                with_payload=True, with_vectors=False,
            )
        return [
            hit.payload for hit in records
            if hit.payload and hit.payload.get("user_id") == user_id
            and hit.payload.get("document_id") == document_id and hit.payload.get("index_id") == index_id
            and hit.payload.get("chunk_id") == str(hit.id)
        ]

    def _delete(self, scope):
        self._request(self.client.delete, self.collection, models.FilterSelector(filter=scope), wait=True)

    def delete_document(self, user_id: str, document_id: str):
        self.ensure_collection()
        with self._io_guard():
            self._delete(self._scope(user_id, document_id))

    def close(self):
        self.client.close()


@lru_cache(maxsize=1)
def _create_vector_service() -> VectorService:
    try:
        return VectorService(settings)
    except (RuntimeError, ValueError, OSError) as exc:
        if isinstance(exc, VectorStoreError):
            raise
        raise VectorStoreError("Qdrant could not open the configured storage.") from None


_client_lock = threading.Lock()


def get_vector_service() -> VectorService:
    with _client_lock:
        return _create_vector_service()


def close_vector_service():
    with _client_lock:
        if _create_vector_service.cache_info().currsize:
            _create_vector_service().close()
            _create_vector_service.cache_clear()
