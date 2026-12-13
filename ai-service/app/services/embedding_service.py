"""Gemini text embeddings with a provider interface shared by indexing and search."""

import logging
import math
from functools import lru_cache
from threading import Lock
from time import sleep
from typing import Protocol

import httpx
from google import genai
from google.genai import errors, types

from app.services.agent_runtime import provider_usage
from app.config.settings import Settings, settings

logger = logging.getLogger(__name__)


class EmbeddingError(RuntimeError):
    pass


class EmbeddingProvider(Protocol):
    model: str
    dimension: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class EmbeddingService:
    def __init__(self, config: Settings, client=None):
        self.model = config.EMBEDDING_MODEL.removeprefix("models/").strip()
        self.dimension = config.EMBEDDING_DIMENSION
        self.batch_size = config.EMBEDDING_BATCH_SIZE
        if not self.model:
            raise EmbeddingError("An embedding model must be configured.")
        if client is None:
            if not config.GEMINI_API_KEY.strip():
                raise EmbeddingError("Gemini embeddings are unavailable because the API key is missing.")
            client = genai.Client(
                api_key=config.GEMINI_API_KEY,
                vertexai=False,
                http_options=types.HttpOptions(
                    timeout=config.EMBEDDING_TIMEOUT_SECONDS * 1000,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
        self.client = client

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts or any(not text.strip() for text in texts):
            raise EmbeddingError("Document embeddings require nonempty text for every chunk.")
        vectors = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(self._embed(texts[start:start + self.batch_size], "RETRIEVAL_DOCUMENT"))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        if not text.strip():
            raise EmbeddingError("Query embeddings require a nonempty question.")
        return self._embed([text], "RETRIEVAL_QUERY")[0]

    def _embed(self, texts: list[str], task: str) -> list[list[float]]:
        if self.model == "gemini-embedding-2":
            prefix = (
                "task: question answering | query: " if task == "RETRIEVAL_QUERY"
                else "title: none | text: "
            )
            contents = [prefix + text for text in texts]
            config = types.EmbedContentConfig(output_dimensionality=self.dimension)
        else:
            contents = texts
            config = types.EmbedContentConfig(output_dimensionality=self.dimension, task_type=task)

        for attempt in range(3):
            try:
                provider_usage(gemini_embedding_calls=1)
                response = self.client.models.embed_content(model=self.model, contents=contents, config=config)
                break
            except (errors.APIError, httpx.TransportError, TimeoutError) as exc:
                code = getattr(exc, "code", None)
                retryable = not isinstance(exc, errors.APIError) or code in {408, 429, 500, 502, 503, 504}
                if not retryable or attempt == 2:
                    message = "Gemini embedding rate limit reached." if code == 429 else "Gemini embedding request failed."
                    raise EmbeddingError(message) from None
                logger.warning("Gemini embedding request failed transiently (attempt %s, status %s)", attempt + 1, code)
                sleep(0.5 * 2**attempt)
        embeddings = getattr(response, "embeddings", None)
        if not embeddings or len(embeddings) != len(texts):
            raise EmbeddingError("Gemini returned an unexpected number of embeddings.")
        vectors = [getattr(item, "values", None) for item in embeddings]
        if any(
            not vector or len(vector) != self.dimension
            or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in vector)
            or not any(vector)
            for vector in vectors
        ):
            raise EmbeddingError("Gemini returned an invalid embedding or unexpected vector dimension.")
        return vectors

    def close(self):
        self.client.close()


@lru_cache(maxsize=1)
def _create_embedding_service() -> EmbeddingService:
    return EmbeddingService(settings)


_client_lock = Lock()


def get_embedding_service() -> EmbeddingService:
    with _client_lock:
        return _create_embedding_service()


def close_embedding_service():
    with _client_lock:
        if _create_embedding_service.cache_info().currsize:
            _create_embedding_service().close()
            _create_embedding_service.cache_clear()
