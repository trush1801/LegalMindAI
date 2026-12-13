from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", env_ignore_empty=True, extra="ignore")

    APP_NAME: str = "LegalMind AI — FastAPI AI Service"
    APP_VERSION: str = "0.2.0"
    FASTAPI_PORT: int = 8000
    INTERNAL_API_KEY: str = ""
    GEMINI_API_KEY: str = ""
    HUGGINGFACE_API_KEY: SecretStr | None = Field(default=None, exclude=True, repr=False)
    HF_TOKEN: SecretStr | None = Field(default=None, exclude=True, repr=False)
    GEMINI_STRUCTURED_CONCURRENCY: int = Field(default=4, ge=1, le=32)
    GEMINI_STRUCTURED_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=4)
    CATEGORY_EMBEDDING_MODEL: str = ""
    INLEGALBERT_ENABLED: bool = False
    INLEGALBERT_MODEL_ID: str = "law-ai/InLegalBERT"
    INLEGALBERT_REVISION: str = "b5ecfed8ed6cf9d25a3cb8225a8c52f161f7401a"
    INLEGALBERT_CACHE_DIR: str = ""
    INLEGALBERT_DEVICE: Literal["auto", "cpu", "cuda"] = "auto"
    INLEGALBERT_MAX_LENGTH: int = Field(default=512, ge=32, le=512)
    INLEGALBERT_BATCH_SIZE: int = Field(default=8, ge=1, le=16)
    INLEGALBERT_WINDOW_OVERLAP: int = Field(default=64, ge=0, le=256)
    INLEGALBERT_MAX_WINDOWS: int = Field(default=96, ge=1, le=256)
    INLEGALBERT_LOCAL_FILES_ONLY: bool = True
    INLEGALBERT_INIT_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    INLEGALBERT_INIT_BACKOFF_SECONDS: float = Field(default=5.0, ge=0.1, le=300.0)
    INLEGALBERT_NER_CHECKPOINT: str = ""
    INLEGALBERT_CLAUSE_CHECKPOINT: str = ""
    INLEGALBERT_CLAUSE_THRESHOLD: float = Field(default=0.65, gt=0, lt=1)
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    SEMANTIC_VERIFICATION_PROVIDER: Literal["gemini"] = "gemini"
    VERIFICATION_MODEL: str = ""
    MAX_TARGETED_RETRIEVAL_ATTEMPTS: int = Field(default=1, ge=0, le=4)
    MAX_REGENERATION_ATTEMPTS: int = Field(default=2, ge=0, le=4)
    VALIDATION_TIMEOUT_SECONDS: int = Field(default=30, ge=1, le=60)
    ANSWER_GENERATION_TIMEOUT_SECONDS: int = Field(default=25, ge=1, le=60)
    RAG_ANSWER_TIMEOUT_SECONDS: int = Field(default=100, ge=5, le=105)
    AGENT_ROUTING_MODE: Literal["hybrid", "deterministic"] = "hybrid"
    MAX_AGENTS_PER_REQUEST: int = Field(default=3, ge=1, le=4)
    MAX_AGENT_TOOL_CALLS: int = Field(default=8, ge=1, le=24)
    MAX_GRAPH_STEPS: int = Field(default=42, ge=15, le=80)
    AGENT_TIMEOUT_SECONDS: int = Field(default=40, ge=1, le=90)
    CHAT_HISTORY_MAX_MESSAGES: int = Field(default=12, ge=2, le=24)
    CHAT_CONTEXT_MAX_TOKENS: int = Field(default=6000, ge=300, le=12000)
    CHAT_SUMMARY_ENABLED: bool = True
    RISK_SEMANTIC_ENABLED: bool = True
    RISK_MODEL_BUDGET_SECONDS: int = Field(default=75, ge=1, le=180)
    RISK_MAX_SEMANTIC_BATCHES: int = Field(default=4, ge=1, le=12)
    PROCESSING_PROGRESS_URL: str = ""
    DEFAULT_RESPONSE_LANGUAGE: Literal["en", "hi", "gu"] = "en"
    MAX_LANGUAGE_REGENERATION_ATTEMPTS: int = Field(default=1, ge=0, le=3)
    OCR_ENGINE: Literal["tesseract", "disabled"] = "tesseract"
    OCR_LANGUAGES: str = Field(default="eng+hin+guj", pattern=r"^(?:eng|hin|guj)(?:\+(?:eng|hin|guj))*$")
    OCR_AUTO_LANGUAGE_SELECTION: bool = True
    OCR_TIMEOUT_SECONDS: int = Field(default=45, ge=1, le=120)
    OCR_DPI: int = Field(default=275, ge=150, le=400)
    CROSS_LANGUAGE_QUERY_TRANSLATION: bool = False
    TRANSLATION_ENABLED: bool = False
    TRANSLATION_PROVIDER: Literal["gemini"] = "gemini"
    TRANSLATION_PIVOT_LANGUAGE: Literal["en", "hi", "gu"] = "en"
    TRANSLATION_MAX_RETRIES: int = Field(default=1, ge=0, le=2)
    TRANSLATION_TIMEOUT_SECONDS: int = Field(default=45, ge=1, le=120)
    TRANSLATION_MAX_SEGMENTS: int = Field(default=60, ge=1, le=300)
    UPLOAD_DIR: str = str(PROJECT_ROOT / "storage")

    VECTOR_DB_PROVIDER: Literal["qdrant"] = "qdrant"
    QDRANT_MODE: Literal["local", "docker", "cloud"] = "docker"
    QDRANT_URL: str = "http://127.0.0.1:6333"
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION: str = "legalmind_documents"
    QDRANT_LOCAL_PATH: Path = PROJECT_ROOT / "storage" / "qdrant"
    QDRANT_TIMEOUT_SECONDS: int = Field(default=15, ge=1, le=120)

    EMBEDDING_PROVIDER: Literal["gemini"] = "gemini"
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIMENSION: int = Field(default=768, ge=128, le=3072)
    EMBEDDING_BATCH_SIZE: int = Field(default=32, ge=1, le=100)
    EMBEDDING_TIMEOUT_SECONDS: int = Field(default=20, ge=1, le=120)
    RAG_TOP_K: int = Field(default=5, ge=1, le=20)
    RAG_SCORE_THRESHOLD: float = Field(default=0.68, ge=-1.0, le=1.0)

    @property
    def huggingface_token(self) -> SecretStr | None:
        """Return the preferred Hub credential without exporting it to the environment."""
        for secret in (self.HUGGINGFACE_API_KEY, self.HF_TOKEN):
            if secret is not None and secret.get_secret_value().strip():
                return secret
        return None

    @model_validator(mode="after")
    def resolve_storage_paths(self):
        upload_path = Path(self.UPLOAD_DIR)
        if not upload_path.is_absolute():
            normalized = self.UPLOAD_DIR.replace("\\", "/")
            if normalized.startswith("../"):
                upload_path = (PROJECT_ROOT / "ai-service" / upload_path).resolve()
            else:
                upload_path = (PROJECT_ROOT / upload_path).resolve()
        else:
            upload_path = upload_path.resolve()
        self.UPLOAD_DIR = str(upload_path)
        if not self.QDRANT_LOCAL_PATH.is_absolute():
            self.QDRANT_LOCAL_PATH = PROJECT_ROOT / self.QDRANT_LOCAL_PATH
        return self


settings = Settings()
