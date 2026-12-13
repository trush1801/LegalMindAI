"""Optional InLegalBERT analysis of original English legal passages."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import logging
import math
import re
from threading import Lock
from time import monotonic
from typing import Any

from app.config.settings import PROJECT_ROOT, Settings, settings

logger = logging.getLogger(__name__)
_MODEL_ID = re.compile(r"^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$")
ENTITY_LABELS = frozenset({
    "PERSON", "ORGANIZATION", "PARTY", "PARTY_ROLE", "COURT", "JUDGE", "ADVOCATE",
    "DATE", "MONEY", "LEGAL_PROVISION", "STATUTE", "CASE_NUMBER", "ADDRESS", "JURISDICTION",
    "LANDLORD", "TENANT", "EMPLOYER", "EMPLOYEE", "BUYER", "SELLER", "SUPPLIER", "CUSTOMER",
    "BORROWER", "LENDER", "DISCLOSING_PARTY", "RECEIVING_PARTY", "CONTRACT_TERM", "DOCUMENT_REFERENCE",
})
CLAUSE_LABELS = frozenset({
    "payment", "termination", "confidentiality", "indemnification", "liability",
    "intellectual_property", "data_protection", "governing_law", "jurisdiction",
    "dispute_resolution", "employment", "compensation", "lease_and_rent", "security_deposit",
    "maintenance", "insurance", "representations_and_warranties", "obligations", "rights",
    "conditions", "exceptions", "renewal", "force_majeure", "signatures_and_execution",
    "rent", "non_disclosure", "limitation_of_liability", "privacy", "leave_and_benefits", "property_rights",
    "assignment", "non_compete", "regulatory_compliance", "statutory_provisions", "judicial_findings", "court_orders",
})
_INDIC = re.compile(r"[\u0900-\u097f\u0a80-\u0aff]")
_LATIN = re.compile(r"[A-Za-z]")
_MAX_PASSAGE_CHARS = 32_000
_MAX_PROPOSALS = 128


@dataclass(frozen=True)
class Passage:
    ordinal: int
    text: str
    start: int
    page: int | None
    section: str | None

    def span(self, start: int, end: int) -> dict:
        return {
            "char_start": self.start + start, "char_end": self.start + end,
            "page": self.page, "section": self.section, "passage_index": self.ordinal,
            "passage_id": f"original:c{self.ordinal}",
        }


@dataclass(frozen=True)
class Window:
    passage: Passage
    tokens: list[int]
    offsets: list[tuple[int, int]]


@dataclass(frozen=True)
class Checkpoint:
    tokenizer: Any
    model: Any


def english_passages(chunks, language: str, *, preserve_pages: bool = True) -> list[Passage]:
    if language != "en":
        return []
    passages = []
    start = 0
    for ordinal, chunk in enumerate(chunks):
        text = chunk.text if hasattr(chunk, "text") else str(chunk.get("text", ""))
        page = getattr(chunk, "page", getattr(chunk, "page_number", None)) if preserve_pages else None
        section = getattr(chunk, "section", getattr(chunk, "section_number", None))
        if _LATIN.search(text) and not _INDIC.search(text):
            passages.append(Passage(ordinal, text, start, page, section))
        # ProcessingResponse.full_text joins extraction chunks with two newlines.
        start += len(text) + 2
    return passages


class InLegalBERT:
    def __init__(self, config: Settings):
        self.config = config
        self._init_lock = Lock()
        self._inference_lock = Lock()
        self._base: Checkpoint | None = None
        self._term_features: tuple[list[str], Any] | None = None
        self._heads: dict[str, Checkpoint] = {}
        self._state = "pending" if config.INLEGALBERT_ENABLED else "disabled"
        self._device: str | None = None
        self._initialization_ms: int | None = None
        self._tokenizer_loaded = False
        self._head_status = {
            "ner": "pending" if config.INLEGALBERT_NER_CHECKPOINT else "not_configured",
            "clauses": "pending" if config.INLEGALBERT_CLAUSE_CHECKPOINT else "not_configured",
        }
        self._last_inference: str | None = None
        self._last_task_status: dict[str, str] = {}
        self._retry_count: int = 0
        self._max_retries: int = getattr(config, "INLEGALBERT_INIT_MAX_RETRIES", 3)
        self._next_retry_mono: float | None = None
        self._retry_after: str | None = None
        self._failure_category: str | None = None
        self._last_initialized_at: str | None = None

    @staticmethod
    def _to_lifecycle_state(state: str) -> str:
        return {
            "pending": "not_initialized",
            "running": "initializing",
            "completed": "ready",
            "retry_wait": "retry_wait",
            "failed": "unavailable",
            "disabled": "disabled",
        }.get(state, "unavailable")

    def _classify_init_error(self, exc: Exception) -> str:
        msg = str(exc).casefold()
        permanent_markers = (
            "incomplete or incompatible",
            "fast tokenizer required",
            "not a local folder and is not a valid model identifier",
            "invalid model identifier",
            "unrecognized model",
            "config.json",
            "tokenizer",
        )
        if isinstance(exc, ValueError) or any(marker in msg for marker in permanent_markers):
            return "permanent"
        if "cuda unavailable" in msg and self.config.INLEGALBERT_DEVICE == "cuda":
            return "permanent"
        if isinstance(exc, (MemoryError, TimeoutError, BlockingIOError, InterruptedError, OSError, RuntimeError)):
            return "transient"
        return "permanent"

    def health(self) -> dict:
        retry_after_secs = None
        if self._state == "retry_wait" and self._next_retry_mono is not None:
            retry_after_secs = round(max(0.0, self._next_retry_mono - monotonic()), 3)
        return {
            "enabled": self.config.INLEGALBERT_ENABLED,
            "model_id": self.config.INLEGALBERT_MODEL_ID
            if _MODEL_ID.fullmatch(self.config.INLEGALBERT_MODEL_ID) else "local_checkpoint",
            "initialization_status": self._state,
            "lifecycle_state": self._to_lifecycle_state(self._state),
            "initialization_ms": self._initialization_ms,
            "model_loaded": self._base is not None,
            "tokenizer_loaded": self._tokenizer_loaded,
            "device": self._device,
            "inference_available": self._state == "completed" and self._last_inference != "failed",
            "last_inference_status": self._last_inference,
            "fallback_active": self._state != "completed" or self._last_inference == "failed"
            or any(status != "completed" for status in self._head_status.values())
            or "failed" in self._last_task_status.values(),
            "task_heads": dict(self._head_status),
            "task_heads_ready": {task: status == "completed" for task, status in self._head_status.items()},
            "task_inference_available": {
                task: status == "completed" and self._last_task_status.get(task) != "failed"
                for task, status in self._head_status.items()
            },
            "last_task_statuses": dict(self._last_task_status),
            "retry_count": self._retry_count,
            "max_retries": self._max_retries,
            "retry_after": self._retry_after,
            "retry_after_seconds": retry_after_secs,
            "failure_category": self._failure_category,
            "last_initialized_at": self._last_initialized_at,
            "base_revision": self.config.INLEGALBERT_REVISION
            if re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", self.config.INLEGALBERT_REVISION) else "custom",
            "head_versions": {task: self._head_version(model) for task, model in self._heads.items()},
        }

    def initialize(self, *, force: bool = False) -> bool:
        if not self.config.INLEGALBERT_ENABLED:
            return False
        with self._init_lock:
            if self._state == "completed":
                return True
            if self._state in {"failed", "disabled"}:
                return False
            if self._state == "retry_wait":
                if not force and self._next_retry_mono is not None and monotonic() < self._next_retry_mono:
                    return False

            self._state = "running"
            started = monotonic()
            try:
                import torch
                from transformers import AutoModel, AutoTokenizer

                preference = self.config.INLEGALBERT_DEVICE
                if preference == "cuda" and not torch.cuda.is_available():
                    raise RuntimeError("CUDA unavailable")
                self._device = "cuda" if preference != "cpu" and torch.cuda.is_available() else "cpu"
                hub_token: Any = False
                if not self.config.INLEGALBERT_LOCAL_FILES_ONLY and self.config.huggingface_token is not None:
                    hub_token = self.config.huggingface_token.get_secret_value()
                options = {
                    "local_files_only": self.config.INLEGALBERT_LOCAL_FILES_ONLY,
                    "revision": self.config.INLEGALBERT_REVISION,
                    "cache_dir": self.config.INLEGALBERT_CACHE_DIR or None,
                    "trust_remote_code": False,
                    "token": hub_token,
                }
                tokenizer = AutoTokenizer.from_pretrained(self.config.INLEGALBERT_MODEL_ID, use_fast=True, **options)
                if not tokenizer.is_fast:
                    raise ValueError("Fast tokenizer required for original offsets")
                tokenizer.padding_side = "right"
                self._tokenizer_loaded = True
                model, info = AutoModel.from_pretrained(
                    self.config.INLEGALBERT_MODEL_ID, output_loading_info=True, **options,
                )
                if model.config.model_type != "bert" or info.get("missing_keys") or info.get("mismatched_keys"):
                    raise ValueError("Incomplete or incompatible encoder checkpoint")
                model.eval()
                try:
                    model.to(self._device)
                except (RuntimeError, MemoryError):
                    if preference != "auto" or self._device != "cuda":
                        raise
                    model.to("cpu")
                    self._device = "cpu"
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    logger.warning("inlegalbert_cuda_encoder_fallback device=cpu")
                self._base = Checkpoint(tokenizer, model)
                self._heads.clear()
                for task, path in (
                    ("ner", self.config.INLEGALBERT_NER_CHECKPOINT),
                    ("clauses", self.config.INLEGALBERT_CLAUSE_CHECKPOINT),
                ):
                    if path:
                        self._load_head(task, path)
                self._state = "completed"
                self._failure_category = None
                self._next_retry_mono = None
                self._retry_after = None
                self._last_initialized_at = datetime.now(timezone.utc).isoformat()
                logger.info("inlegalbert_initialized device=%s task_heads=%s retries=%d", self._device, self._head_status, self._retry_count)
            except Exception as exc:
                self._base = None
                self._tokenizer_loaded = False
                self._device = None
                self._failure_category = self._classify_init_error(exc)
                if self._failure_category == "transient" and self._retry_count < self._max_retries:
                    self._retry_count += 1
                    base_backoff = float(getattr(self.config, "INLEGALBERT_INIT_BACKOFF_SECONDS", 5.0))
                    delay = min(300.0, base_backoff * (2 ** (self._retry_count - 1)))
                    self._next_retry_mono = monotonic() + delay
                    self._retry_after = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                    self._state = "retry_wait"
                    logger.warning(
                        "inlegalbert_init_retry_wait attempt=%d/%d delay_s=%.2f type=%s",
                        self._retry_count, self._max_retries, delay, type(exc).__name__,
                    )
                else:
                    self._next_retry_mono = None
                    self._retry_after = None
                    self._state = "failed"
                    logger.warning(
                        "inlegalbert_initialization_failed category=%s attempts=%d type=%s",
                        self._failure_category, self._retry_count, type(exc).__name__,
                    )
            finally:
                self._initialization_ms = round((monotonic() - started) * 1000)
        return self._state == "completed"

    def _load_head(self, task: str, path: str) -> None:
        try:
            from transformers import AutoModelForSequenceClassification, AutoModelForTokenClassification, AutoTokenizer

            checkpoint = Path(path).expanduser()
            if not checkpoint.is_absolute():
                checkpoint = PROJECT_ROOT / checkpoint
            if not checkpoint.is_dir():
                raise ValueError("Task checkpoint must be a local directory")
            options = {"local_files_only": True, "trust_remote_code": False, "token": False}
            tokenizer = AutoTokenizer.from_pretrained(checkpoint, use_fast=True, **options)
            factory = AutoModelForTokenClassification if task == "ner" else AutoModelForSequenceClassification
            model, info = factory.from_pretrained(checkpoint, output_loading_info=True, **options)
            labels = set(model.config.id2label.values())
            if (not tokenizer.is_fast or model.config.model_type != "bert" or info.get("missing_keys")
                    or info.get("mismatched_keys") or len(labels) < 2):
                raise ValueError("Incomplete or incompatible trained head")
            if getattr(model.config, "legalmind_artifact_kind", None) == "synthetic_smoke":
                raise ValueError("Synthetic smoke checkpoints are excluded from runtime")
            if getattr(model.config, "legalmind_artifact_kind", None) == "reviewed_training":
                evaluation = json.loads((checkpoint / "evaluation.json").read_text())
                with (checkpoint / "model.safetensors").open("rb") as weights:
                    digest = hashlib.file_digest(weights, "sha256").hexdigest()
                if (evaluation.get("independent_held_out") is not True or evaluation.get("task") != task
                        or evaluation.get("model_version") != model.config.legalmind_model_version
                        or evaluation.get("weights_sha256") != digest):
                    raise ValueError("Reviewed checkpoint requires a matching independent evaluation")
            tokenizer_digest = getattr(model.config, "legalmind_tokenizer_sha256", None)
            if tokenizer_digest and hashlib.sha256((checkpoint / "tokenizer.json").read_bytes()).hexdigest() != tokenizer_digest:
                raise ValueError("Checkpoint tokenizer digest mismatch")
            if task == "ner":
                allowed = {"O"} | {f"{prefix}-{label}" for prefix in ("B", "I") for label in ENTITY_LABELS}
                if "O" not in labels or not labels <= allowed:
                    raise ValueError("Expected supported BIO entity labels")
            elif not labels <= CLAUSE_LABELS or model.config.problem_type != "multi_label_classification":
                raise ValueError("Expected a multi-label clause checkpoint with known labels")
            thresholds = getattr(model.config, "legalmind_thresholds", {})
            if task == "clauses" and thresholds and (
                not isinstance(thresholds, dict) or set(thresholds) != labels
                or not all(type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1
                           for value in thresholds.values())
            ):
                raise ValueError("Invalid per-label thresholds")
            tokenizer.padding_side = "right"
            self._heads[task] = Checkpoint(tokenizer, model.eval().to(self._device))
            self._head_status[task] = "completed"
        except Exception as exc:
            self._head_status[task] = "failed"
            logger.warning("inlegalbert_head_unavailable task=%s type=%s", task, type(exc).__name__)

    def windows(self, checkpoint: Checkpoint, passages: list[Passage]) -> tuple[list[Window], bool]:
        tokenizer = checkpoint.tokenizer
        limit = min(self.config.INLEGALBERT_MAX_LENGTH, checkpoint.model.config.max_position_embeddings)
        overlap = min(self.config.INLEGALBERT_WINDOW_OVERLAP, (limit - tokenizer.num_special_tokens_to_add()) // 2)
        windows = []
        truncated = False
        for passage in passages:
            if len(windows) >= self.config.INLEGALBERT_MAX_WINDOWS:
                return windows, True
            truncated |= len(passage.text) > _MAX_PASSAGE_CHARS
            encoded = tokenizer(
                passage.text[:_MAX_PASSAGE_CHARS], max_length=limit, truncation=True, stride=overlap,
                return_overflowing_tokens=True, return_offsets_mapping=True, verbose=False,
            )
            for tokens, offsets in zip(encoded["input_ids"], encoded["offset_mapping"], strict=True):
                if len(windows) >= self.config.INLEGALBERT_MAX_WINDOWS:
                    return windows, True
                windows.append(Window(passage, tokens, offsets))
        return windows, truncated

    def _batches(self, checkpoint: Checkpoint, windows: list[Window], *, features: bool):
        import torch

        size = self.config.INLEGALBERT_BATCH_SIZE
        pad_id = checkpoint.tokenizer.pad_token_id if checkpoint.tokenizer.pad_token_id is not None else 0
        for start in range(0, len(windows), size):
            group = windows[start:start + size]
            max_len = max(len(item.tokens) for item in group)
            input_ids = torch.full((len(group), max_len), pad_id, dtype=torch.long, device=self._device)
            attention_mask = torch.zeros((len(group), max_len), dtype=torch.long, device=self._device)
            for idx, item in enumerate(group):
                seq = item.tokens
                input_ids[idx, :len(seq)] = torch.tensor(seq, dtype=torch.long, device=self._device)
                attention_mask[idx, :len(seq)] = 1
            inputs = {"input_ids": input_ids, "attention_mask": attention_mask}
            with torch.inference_mode():
                output = checkpoint.model(**inputs)
                if features:
                    mask = torch.zeros_like(inputs["attention_mask"])
                    for index, window in enumerate(group):
                        mask[index, :len(window.offsets)] = torch.tensor(
                            [int(end > begin) for begin, end in window.offsets], device=self._device,
                        )
                    hidden = output.last_hidden_state
                    pooled = (hidden * mask.unsqueeze(-1)).sum(dim=1) / mask.sum(dim=1, keepdim=True).clamp_min(1)
                    values = torch.nn.functional.normalize(pooled, dim=-1)
                else:
                    values = output.logits
                result = values.cpu()
            yield group, result

    def _ensure_term_features(self):
        import torch

        if self._term_features is None:
            from app.services.clause_service import LEGAL_ANCHOR_DESCRIPTIONS

            anchors = list(LEGAL_ANCHOR_DESCRIPTIONS.items())
            names = [name for name, _ in anchors]
            encoded = self._base.tokenizer(
                [text for _, text in anchors], max_length=min(
                    self.config.INLEGALBERT_MAX_LENGTH, self._base.model.config.max_position_embeddings,
                ),
                truncation=True, return_offsets_mapping=True,
            )
            windows = [
                Window(Passage(index, text, 0, None, None), tokens, offsets)
                for index, ((_, text), tokens, offsets) in enumerate(zip(
                    anchors, encoded["input_ids"], encoded["offset_mapping"], strict=True,
                ))
            ]
            vectors = torch.cat([batch for _, batch in self._batches(self._base, windows, features=True)])
            self._term_features = names, vectors
        return self._term_features

    def _terminology_matches(self, passages, features) -> tuple[list[dict], dict[int, dict[str, float]]]:
        names, vectors = self._ensure_term_features()
        sim_matrix = features @ vectors.T
        top_k = min(3, vectors.shape[0])
        scores, indices = sim_matrix[:12].topk(top_k, dim=-1)
        matches = [
            {"passage_index": passage, "terms": [
                {"name": names[index], "cosine": round(score, 4)}
                for score, index in zip(row_scores, row_indices, strict=True)
            ]}
            for passage, row_scores, row_indices in zip(passages[:12], scores.tolist(), indices.tolist(), strict=True)
        ]
        # Precompute normalized anchor scores [0, 1] across ALL passages so clause classification reuses them without extra BERT calls
        anchor_lookup = {
            int(passage): {
                name: round(max(0.0, (float(sim) + 1.0) / 2.0), 3)
                for name, sim in zip(names, row, strict=True)
            }
            for passage, row in zip(passages, sim_matrix.tolist(), strict=True)
        }
        return matches, anchor_lookup

    def _context_features(self, batches) -> dict:
        import torch

        vectors = {}
        count = 0
        for windows, features in batches:
            for window, vector in zip(windows, features, strict=True):
                count += 1
                ordinal = window.passage.ordinal
                vectors[ordinal] = vectors.get(ordinal, 0) + vector
        ordered = list(vectors)
        features = torch.nn.functional.normalize(torch.stack(list(vectors.values())), dim=-1)
        scores = features @ features.T
        # Report local candidates only. These scores carry no classification confidence.
        pairs = sorted(
            ((float(scores[i, j]), ordered[i], ordered[j]) for i in range(len(ordered)) for j in range(i + 1, len(ordered))),
            reverse=True,
        )
        terminology_matches, passage_anchor_scores = self._terminology_matches(ordered, features)
        return {
            "windows_processed": count,
            "terminology_matches": terminology_matches,
            "passage_anchor_scores": passage_anchor_scores,
            "similar_passages": [
                {"left_passage": i, "right_passage": j, "cosine": round(score, 4)} for score, i, j in pairs[:5]
            ],
        }

    @staticmethod
    def _head_version(checkpoint: Checkpoint) -> str:
        version = getattr(checkpoint.model.config, "legalmind_model_version", "")
        return version if isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", version) else "unversioned"

    @staticmethod
    def _entity_candidates(batches, labels, *, limit=_MAX_PROPOSALS) -> list[dict]:
        proposals = {}
        for windows, logits in batches:
            scores, tags = logits.softmax(dim=-1).max(dim=-1)
            for window, predictions, confidences in zip(windows, tags.tolist(), scores.tolist(), strict=True):
                span = None
                def save_entity():
                    label, start, end, score = span
                    key = (window.passage.ordinal, label, start, end)
                    if key not in proposals or score > proposals[key]["score"]:
                        proposals[key] = window.passage.span(start, end) | {
                            "label": label, "text": window.passage.text[start:end], "score": score,
                        }

                for (start, end), tag, score in zip(
                    window.offsets, predictions[:len(window.offsets)], confidences[:len(window.offsets)], strict=True,
                ):
                    label = labels[tag]
                    if end <= start:
                        continue
                    if span and label == f"I-{span[0]}":
                        span = (span[0], span[1], end, min(score, span[3]))
                        continue
                    if span:
                        save_entity()
                    span = (label[2:], start, end, score) if label.startswith("B-") else None
                if span:
                    save_entity()
        return [item for item in proposals.values() if 0 < len(item["text"]) <= 300][:limit]

    def _clause_candidates(self, batches, labels, thresholds=None, *, limit=_MAX_PROPOSALS) -> list[dict]:
        proposals = {}
        for windows, logits in batches:
            for window, scores in zip(windows, logits.sigmoid().tolist(), strict=True):
                content = [(start, end) for start, end in window.offsets if end > start]
                if not content:
                    continue
                for index, score in enumerate(scores):
                    cutoff = (thresholds or {}).get(labels[index], self.config.INLEGALBERT_CLAUSE_THRESHOLD)
                    if cutoff < 1 and score >= cutoff:
                        key = (window.passage.ordinal, labels[index])
                        if key not in proposals or score > proposals[key]["score"]:
                            proposals[key] = window.passage.span(content[0][0], content[-1][1]) | {
                                "label": labels[index], "score": score,
                            }
        return sorted(proposals.values(), key=lambda item: (-item["score"], item["char_start"], item["label"]))[:limit]

    def semantic_anchor_scores(self, text: str) -> dict[str, float]:
        """Compute contextual similarity to clause-type anchors across full overflowing windows (no 1024-char truncation)."""
        import torch

        snippet = (text or "").strip()[:_MAX_PASSAGE_CHARS]
        if not snippet or _INDIC.search(snippet) or not _LATIN.search(snippet):
            return {}
        if not self.initialize() or self._base is None:
            return {}
        with self._inference_lock:
            try:
                names, vectors = self._ensure_term_features()
                windows, _ = self.windows(self._base, [Passage(0, snippet, 0, None, None)])
                if not windows:
                    return {}
                pooled = [batch for _, batch in self._batches(self._base, windows, features=True)]
                if not pooled:
                    return {}
                combined = torch.cat(pooled, dim=0).mean(dim=0)
                vec = torch.nn.functional.normalize(combined, dim=-1)
                sims = (vectors @ vec).tolist()
                return {
                    name: round(max(0.0, (float(sim) + 1.0) / 2.0), 3)
                    for name, sim in zip(names, sims, strict=True)
                }
            except Exception as exc:
                logger.warning("inlegalbert_anchor_scoring_failed type=%s", type(exc).__name__)
                return {}

    def analyze(self, passages: list[Passage], on_task=None) -> dict:
        if self._base is None:
            return {"status": "failed", "reason": "model_unavailable"}
        with self._inference_lock:
            try:
                windows, partial = self.windows(self._base, passages)
                if not windows:
                    raise ValueError("No legal NLP input windows")
                result = self._context_features(self._batches(self._base, windows, features=True))
                result.update(entity_candidates=[], clause_candidates=[], task_statuses=dict(self._head_status))
                partial |= any(status == "failed" for status in self._head_status.values())
                for task, head in self._heads.items():
                    if on_task:
                        on_task(task, "running")
                    try:
                        windows, head_partial = self.windows(head, passages)
                        batches = self._batches(head, windows, features=False)
                        labels = head.model.config.id2label
                        if task == "ner":
                            result["entity_candidates"] = self._entity_candidates(batches, labels)
                        else:
                            result["clause_candidates"] = self._clause_candidates(
                                batches, labels, getattr(head.model.config, "legalmind_thresholds", None),
                            )
                        output_key = "entity_candidates" if task == "ner" else "clause_candidates"
                        for proposal in result[output_key]:
                            proposal.update(model_version=self._head_version(head), validation_status="candidate")
                        result["task_statuses"][task] = "partially_completed" if head_partial else "completed"
                        partial |= head_partial
                    except Exception as exc:
                        partial = True
                        result["task_statuses"][task] = "failed"
                        logger.warning("inlegalbert_head_inference_failed task=%s type=%s", task, type(exc).__name__)
                    if on_task:
                        on_task(task, result["task_statuses"][task])
                self._last_task_status = result["task_statuses"]
                self._last_inference = "partially_completed" if partial else "completed"
                logger.info("inlegalbert_analysis status=%s windows=%d", self._last_inference, result["windows_processed"])
                return result | {"status": self._last_inference}
            except Exception as exc:
                self._last_inference = "failed"
                self._last_task_status = {task: "failed" for task in self._heads}
                if on_task:
                    for task in self._heads:
                        on_task(task, "failed")
                logger.warning("inlegalbert_inference_failed type=%s", type(exc).__name__)
                return {"status": "failed", "reason": "inference_failed"}


def corroborated_clause_labels(sources: list[dict], labels: dict, candidates: list[dict]) -> list[str]:
    """Use trained agreement only for an existing label on the same original span."""
    return sorted({
        candidate["label"]
        for source in sources for candidate in candidates
        if candidate["label"] in labels.get(source["source_chunk_id"], ())
        and candidate["char_start"] <= source["char_start"] < source["char_end"] <= candidate["char_end"]
        and (candidate["page"] is None or candidate["page"] == source["page_number"])
    })


inlegalbert = InLegalBERT(settings)


def analyze_legal_nlp(chunks, language: str, stages, *, preserve_pages: bool = True) -> dict:
    task_stages = {"ner": "inlegalbert_ner", "clauses": "inlegalbert_clause_classification"}
    if not inlegalbert.config.INLEGALBERT_ENABLED:
        return {"status": "not_applicable", "reason": "disabled"}
    passages = english_passages(chunks, language, preserve_pages=preserve_pages)
    if not passages:
        return {"status": "not_applicable", "reason": "no_eligible_english_text"}
    initial_heads = inlegalbert.health()["task_heads"]
    for task, stage in task_stages.items():
        if initial_heads[task] == "not_configured":
            stages[stage] = "not_configured"
    if inlegalbert.health()["initialization_status"] in {"pending", "running", "retry_wait"}:
        stages["inlegalbert_model"] = "running"
    available = inlegalbert.initialize()
    post_init_status = inlegalbert.health()["initialization_status"]
    stages["inlegalbert_model"] = (
        "completed" if available else ("retry_wait" if post_init_status == "retry_wait" else "failed")
    )
    if available:
        stages["inlegalbert_analysis"] = "running"
    def progress(task, status):
        stages[task_stages[task]] = status

    result = inlegalbert.analyze(passages, on_task=progress)
    for task, status in inlegalbert.health()["task_heads"].items():
        if status == "failed" or (not available and status == "pending"):
            stages[task_stages[task]] = "failed"
    stages["inlegalbert_analysis"] = result["status"]
    return {"model_id": inlegalbert.health()["model_id"], "candidate_outputs_only": True, **result}
