"""Supervised BERT fine-tuning with original-offset token alignment."""

from dataclasses import asdict, dataclass
from itertools import islice
import json
from pathlib import Path
import platform
import random
from time import monotonic
import hashlib

import torch
from transformers import (
    AutoModelForSequenceClassification, AutoModelForTokenClassification, AutoTokenizer,
    get_linear_schedule_with_warmup,
)

from app.services.inlegalbert_service import CLAUSE_LABELS, ENTITY_LABELS, Checkpoint, InLegalBERT, Passage
from .dataset import Corpus, statistics
from .metrics import calibration, positives, score


@dataclass(frozen=True)
class RunConfig:
    seed: int = 42
    epochs: int = 4
    batch_size: int = 2
    accumulation: int = 4
    learning_rate: float = 2e-5
    patience: int = 2
    mixed_precision: bool = False


def model_factory(task):
    return AutoModelForTokenClassification if task == "ner" else AutoModelForSequenceClassification


def label_names(task):
    if task == "ner":
        return ["O", *(f"{prefix}-{name}" for name in sorted(ENTITY_LABELS) for prefix in ("B", "I"))]
    return sorted(CLAUSE_LABELS)


def passage(row, ordinal=0):
    return Passage(ordinal, row.text, row.original_start, row.page, row.section)


def aligned_tags(window, entities, labels):
    """Ignore special tokens and partially visible spans in overflowing windows."""
    useful = [(start, end) for start, end in window.offsets if end > start]
    first, last = useful[0][0], useful[-1][1]
    tags = []
    for start, end in window.offsets:
        if end <= start:
            tags.append(-100)
            continue
        entity = next((e for e in entities if e.start < end and start < e.end), None)
        if entity is None:
            tags.append(labels["O"])
        elif first <= entity.start <= start and end <= entity.end <= last:
            tags.append(labels[f"{'B' if start == entity.start else 'I'}-{entity.label}"])
        else:
            tags.append(-100)
    return tags


def prepare(runtime, checkpoint, rows):
    samples = []
    for i, row in enumerate(rows):
        windows, truncated = runtime.windows(checkpoint, [passage(row, i)])
        if truncated or not windows or not any(end > start for start, end in windows[0].offsets):
            raise ValueError("Passage exceeds the model window budget or has no tokens")
        offsets = [pair for window in windows for pair in window.offsets if pair[1] > pair[0]]
        if any(not any(start == e.start for start, _ in offsets) or not any(end == e.end for _, end in offsets)
               or not any(min(s for s, e2 in window.offsets if e2 > s) <= e.start
                          and e.end <= max(e2 for s, e2 in window.offsets if e2 > s) for window in windows)
               for e in row.entities):
            raise ValueError("An entity does not align with complete tokenizer boundaries in any window")
        samples.append((row, windows))
    return samples


def forward(runtime, checkpoint, windows):
    """Batch model attention while keeping a clause-wide max over its windows."""
    for start in range(0, len(windows), runtime.config.INLEGALBERT_BATCH_SIZE):
        group = windows[start:start + runtime.config.INLEGALBERT_BATCH_SIZE]
        inputs = checkpoint.tokenizer.pad(
            [{"input_ids": window.tokens} for window in group], return_tensors="pt",
        ).to(next(checkpoint.model.parameters()).device)
        yield group, checkpoint.model(**inputs).logits


def clause_scores(runtime, checkpoint, samples):
    names = checkpoint.model.config.id2label
    with torch.inference_mode():
        for row, windows in samples:
            scores = torch.cat([values for _, values in forward(runtime, checkpoint, windows)]).max(0).values.sigmoid()
            yield row, {names[i]: value for i, value in enumerate(scores.cpu().tolist())}


def ner_predictions(runtime, checkpoint, samples):
    with torch.inference_mode():
        for row, windows in samples:
            batches = ((group, values.cpu()) for group, values in forward(runtime, checkpoint, windows))
            candidates = runtime._entity_candidates(batches, checkpoint.model.config.id2label, limit=None)
            yield row, {(p["label"], p["char_start"]-row.original_start, p["char_end"]-row.original_start)
                        for p in candidates}


def _mini_batches(items, size):
    iterator = iter(items)
    while batch := list(islice(iterator, size)):
        yield batch


def train(corpus: Corpus, task: str, runtime: InLegalBERT, config: RunConfig, output: Path) -> dict:
    if output.exists():
        raise ValueError("Choose a new checkpoint directory")
    train_rows, validation_rows = ([r for r in corpus.splits[name] if r.language == "en"]
                                   for name in ("train", "validation"))
    if not train_rows or not validation_rows:
        raise ValueError("English training and validation data are required")
    targets = (lambda row: row.entities) if task == "ner" else (lambda row: row.clause_labels)
    if not any(map(targets, train_rows)) or not any(map(targets, validation_rows)):
        raise ValueError("Both supervised splits require positive examples for the selected task")
    if not corpus.synthetic and min(len({r.document_group_id for r in validation_rows}),
                                    len({r.document_group_id for r in corpus.splits["held_out"] if r.language == "en"})) < 2:
        raise ValueError("Validation and held-out splits each require multiple independent English groups")
    random.seed(config.seed)
    torch.manual_seed(config.seed)
    use_cuda = runtime.config.INLEGALBERT_DEVICE != "cpu" and torch.cuda.is_available()
    if runtime.config.INLEGALBERT_DEVICE == "cuda" and not use_cuda:
        raise ValueError("CUDA requested but unavailable")
    device = torch.device("cuda" if use_cuda else "cpu")
    options = {
        "local_files_only": True, "trust_remote_code": False, "token": False,
        "revision": runtime.config.INLEGALBERT_REVISION,
        "cache_dir": runtime.config.INLEGALBERT_CACHE_DIR or None,
    }
    base = runtime.config.INLEGALBERT_MODEL_ID
    tokenizer = AutoTokenizer.from_pretrained(base, use_fast=True, **options)
    tokenizer.padding_side = "right"
    names = label_names(task)
    labels = {name: i for i, name in enumerate(names)}
    model, info = model_factory(task).from_pretrained(
        base, id2label=dict(enumerate(names)), label2id=labels,
        output_loading_info=True, **({"problem_type": "multi_label_classification"} if task == "clauses" else {}),
        **options,
    )
    if set(info.get("missing_keys", ())) - {"classifier.weight", "classifier.bias"} or info.get("mismatched_keys"):
        raise ValueError("The base encoder has missing or mismatched parameters")
    model.to(device)
    checkpoint = Checkpoint(tokenizer, model)
    samples, validation = (prepare(runtime, checkpoint, rows) for rows in (train_rows, validation_rows))
    if task == "ner":
        items = [(window, aligned_tags(window, row.entities, labels)) for row, windows in samples for window in windows]
    else:
        items = samples
    weights = torch.tensor([
        min(10.0, max(1.0, sum(label not in r.clause_labels and label not in r.ambiguous_clause_labels for r in train_rows)
            / max(1, sum(label in r.clause_labels for r in train_rows)))) for label in names
    ], device=device) if task == "clauses" else None
    if task == "clauses":
        items = [(row, windows) for row, windows in items if len(row.ambiguous_clause_labels) < len(names)]

    def loss(batch):
        if task == "ner":
            windows, tags = zip(*batch, strict=True)
            inputs = tokenizer.pad([{"input_ids": item.tokens} for item in windows], return_tensors="pt").to(device)
            size = inputs["input_ids"].shape[1]
            target = torch.tensor([row + [-100] * (size - len(row)) for row in tags], device=device)
            logits = model(**inputs).logits
            active = (target != -100).sum().clamp_min(1)
            return torch.nn.functional.cross_entropy(logits.flatten(0, 1), target.flatten(), reduction="sum") / active
        predictions, expected, mask = [], [], []
        for row, windows in batch:
            predictions.append(torch.cat([values for _, values in forward(runtime, checkpoint, windows)]).max(0).values)
            expected.append([float(label in row.clause_labels) for label in names])
            mask.append([float(label not in row.ambiguous_clause_labels) for label in names])
        active = torch.tensor(mask, device=device)
        losses = torch.nn.functional.binary_cross_entropy_with_logits(
            torch.stack(predictions), torch.tensor(expected, device=device), pos_weight=weights, reduction="none",
        )
        return (losses * active).sum() / active.sum().clamp_min(1)

    optimizer = torch.optim.AdamW(model.parameters(), lr=config.learning_rate)
    batches_per_epoch = (len(items) + config.batch_size - 1) // config.batch_size
    steps = ((batches_per_epoch + config.accumulation - 1) // config.accumulation) * config.epochs
    scheduler = get_linear_schedule_with_warmup(optimizer, steps // 10, steps)
    amp = config.mixed_precision and use_cuda
    scaler = torch.amp.GradScaler("cuda", enabled=amp)
    best_f1, run_history, bad_epochs = -1.0, [], 0
    output.mkdir(parents=True, exist_ok=False)
    started = monotonic()
    for epoch in range(config.epochs):
        model.train()
        random.shuffle(items)
        batches = _mini_batches(items, config.batch_size)
        running_loss = 0.0
        while group := list(islice(batches, config.accumulation)):
            optimizer.zero_grad(set_to_none=True)
            for batch in group:
                with torch.autocast("cuda", enabled=amp):
                    error = loss(batch)
                if not torch.isfinite(error):
                    raise ValueError("Training loss became non-finite")
                running_loss += float(error.detach())
                scaler.scale(error / len(group)).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            old_scale = scaler.get_scale()
            scaler.step(optimizer)
            scaler.update()
            if scaler.get_scale() >= old_scale:
                scheduler.step()
        model.eval()
        if task == "ner":
            validation_pairs = [({(e.label, e.start, e.end) for e in row.entities}, preds)
                                for row, preds in ner_predictions(runtime, checkpoint, validation)]
            validation_score = score(validation_pairs, lambda item: item[0])["micro"]["f1"]
            thresholds, curves = {}, {}
        else:
            records = [(set(r.clause_labels), set(r.ambiguous_clause_labels), outputs)
                       for r, outputs in clause_scores(runtime, checkpoint, validation)]
            thresholds, curves = calibration(records, names)
            validation_score = score([(gold, positives(outputs, thresholds) - ambiguous)
                                      for gold, ambiguous, outputs in records])["micro"]["f1"]
        run_history.append({"epoch": epoch + 1, "loss": running_loss / batches_per_epoch,
                            "validation_micro_f1": validation_score})
        if validation_score > best_f1:
            best_f1, bad_epochs = validation_score, 0
            tokenizer.save_pretrained(output)
            model.config.legalmind_tokenizer_sha256 = hashlib.sha256((output / "tokenizer.json").read_bytes()).hexdigest()
            model.config.legalmind_artifact_kind = "synthetic_smoke" if corpus.synthetic else "reviewed_training"
            model.config.legalmind_thresholds = thresholds
            run_id = {"task": task, "digests": corpus.digests, "config": asdict(config),
                      "base_revision": runtime.config.INLEGALBERT_REVISION, "epoch": epoch + 1}
            model.config.legalmind_model_version = hashlib.sha256(json.dumps(run_id, sort_keys=True).encode()).hexdigest()[:24]
            model.save_pretrained(output, safe_serialization=True)
            best = run_id | {"thresholds": thresholds, "validation_curves": curves}
        else:
            bad_epochs += 1
            if bad_epochs >= config.patience:
                break
    report = best | {
        "history": run_history, "artifact_kind": model.config.legalmind_artifact_kind,
        "base_model": base, "device": str(device), "hardware": torch.cuda.get_device_name() if use_cuda else platform.machine(),
        "torch": torch.__version__, "mixed_precision": amp, "duration_seconds": round(monotonic() - started, 2),
        "eligible_split_statistics": {"train": statistics(train_rows), "validation": statistics(validation_rows)},
    }
    with (output / "model.safetensors").open("rb") as weights_file:
        report["weights_sha256"] = hashlib.file_digest(weights_file, "sha256").hexdigest()
    (output / "training_report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report
