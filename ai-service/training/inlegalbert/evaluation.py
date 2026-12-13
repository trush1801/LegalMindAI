"""Frozen held-out evaluation against checkout-native rule and spaCy baselines."""

from collections import defaultdict
import hashlib
import json

import torch
from transformers import AutoTokenizer

from app.services.clause_service import extract_clauses
from app.services.extraction_service import TextChunk
from app.services.inlegalbert_service import CLAUSE_LABELS, ENTITY_LABELS, Checkpoint, InLegalBERT
from app.services.ner_service import _get_nlp, extract_entities
from app.services.risk_service import classify_risk_clauses
from app.services.category_registry import resolve_category

from .dataset import Corpus, statistics
from .metrics import calibration, entity_type_accuracy, group_interval, positives, score
from .trainer import clause_scores, model_factory, ner_predictions, prepare


def baseline(row, task):
    chunk = TextChunk("evaluation", 0, row.page or 1, row.section, None, row.text,
                      len(row.text), len(row.text.split()), "reviewed_original")
    category = resolve_category(row.category) or "general_other"
    if task == "clauses":
        classifications = extract_clauses([chunk], "evaluation", language_code=row.language,
                                          use_legal_bert=False, category_id=category)
        risk_labels = classify_risk_clauses([{"original_text": row.text, "source_chunk_id": "one"}], category)["one"]
        aliases = {"indemnity": "indemnification", "warranties": "representations_and_warranties"}
        return {aliases.get(label, label) for label in [c.clause_type for c in classifications.clauses] + risk_labels} & CLAUSE_LABELS

    entities = set()
    if row.language == "en":
        aliases = {"ORG": "ORGANIZATION", "GPE": "JURISDICTION", "LAW": "LEGAL_PROVISION"}
        entities |= {(aliases.get(e.label_, e.label_), e.start_char, e.end_char)
                     for e in _get_nlp()(row.text).ents}
    structured = extract_entities([chunk], "evaluation", row.language, category_id=category)
    terms = [(p.name, p.role.upper().replace(" ", "_")) for p in structured.structured_parties]
    terms += [(item.original_text, "DATE" if item.semantic_category in {"DEADLINE", "EFFECTIVE_DATE", "EXPIRY_DATE"}
               else "CONTRACT_TERM") for item in structured.structured_dates]
    terms += [(item.original_text, "MONEY") for item in structured.structured_finances]
    terms += [(item, "JURISDICTION") for item in structured.jurisdictions]
    terms += [(item, "STATUTE") for item in structured.laws]
    for text, label in terms:
        if text and row.text.count(text) == 1:
            start = row.text.index(text)
            entities.add((label if label in ENTITY_LABELS else "PARTY", start, start + len(text)))
    return {item for item in entities if item[0] in ENTITY_LABELS}


def evaluate(corpus: Corpus, task: str, runtime: InLegalBERT, directory) -> dict:
    training = json.loads((directory / "training_report.json").read_text())
    expected_kind = "synthetic_smoke" if corpus.synthetic else "reviewed_training"
    if training["task"] != task or training["digests"] != corpus.digests or training["artifact_kind"] != expected_kind:
        raise ValueError("Checkpoint and frozen split manifests do not match")
    with (directory / "model.safetensors").open("rb") as weights:
        weights_sha256 = hashlib.file_digest(weights, "sha256").hexdigest()
    if weights_sha256 != training["weights_sha256"]:
        raise ValueError("Checkpoint weights differ from the training report")
    options = {"local_files_only": True, "trust_remote_code": False, "token": False}
    tokenizer = AutoTokenizer.from_pretrained(directory, use_fast=True, **options)
    model = model_factory(task).from_pretrained(directory, use_safetensors=True, **options).eval()
    if model.config.legalmind_artifact_kind != expected_kind:
        raise ValueError("Checkpoint model provenance does not match its report")
    checkpoint = Checkpoint(tokenizer, model)
    rows = corpus.splits["held_out"]
    english = [r for r in rows if r.language == "en"]
    if not english:
        raise ValueError("English held-out data is required for model evaluation")
    prepared = prepare(runtime, checkpoint, english)

    def identity(row):
        return row.document_group_id, row.revision_id, row.passage_id

    if task == "ner":
        predictions = {identity(row): preds for row, preds in ner_predictions(runtime, checkpoint, prepared)}
        threshold_report = None
    else:
        raw = list(clause_scores(runtime, checkpoint, prepared))
        thresholds = model.config.legalmind_thresholds
        _, curves = calibration([
            (set(r.clause_labels), set(r.ambiguous_clause_labels), values) for r, values in raw
        ], thresholds)
        threshold_report = {"thresholds_from_validation": thresholds, "held_out_curves": curves}
        predictions = {identity(row): positives(values, thresholds) for row, values in raw}

    strata = defaultdict(list)
    errors = []
    label_of = (lambda item: item[0]) if task == "ner" else (lambda item: item)
    for ordinal, row in enumerate(rows, 1):
        gold = {(e.label, e.start, e.end) for e in row.entities} if task == "ner" else set(row.clause_labels)
        ambiguous = set(row.ambiguous_clause_labels) if task == "clauses" else set()
        rule = baseline(row, task) - ambiguous
        prediction = predictions.get(identity(row))
        outcomes = {"existing_baseline": rule}
        if prediction is not None:
            prediction -= ambiguous
            outcomes |= {"model": prediction, "model_rule_agreement": rule & prediction}
        for system, values in outcomes.items():
            labels = ("all_languages", f"family:{row.family}", f"language:{row.language}")
            for group in labels:
                strata[system, group].append((row.document_group_id, gold, values))
        if prediction is not None and prediction != gold and len(errors) < 24:
            errors.append({"held_out_row": ordinal, "family": row.family, "missing": sorted(gold-prediction),
                           "unexpected": sorted(prediction-gold)})

    comparison = {}
    for (system, group), samples in strata.items():
        pairs = [(gold, result) for _, gold, result in samples]
        counts = score(pairs, label_of)
        grouped = defaultdict(list)
        for doc, gold, result in samples:
            grouped[doc].append((gold, result))
        counts["document_group_bootstrap_micro_f1_ci95"] = group_interval(grouped, label_of)
        counts["passages"] = len(samples)
        counts["document_groups"] = len(grouped)
        if task == "ner":
            counts["entity_type_matching"] = entity_type_accuracy(pairs)
        else:
            for label, counts_by_label in counts["per_label"].items():
                counts_by_label["positive"] = counts_by_label["true_positive"] + counts_by_label["false_negative"]
                eligible = sum(
                    1 for row in rows
                    if (group == "all_languages" or group == f"family:{row.family}" or group == f"language:{row.language}")
                    and (system == "existing_baseline" or row.language == "en")
                    and label not in row.ambiguous_clause_labels
                )
                counts_by_label["negative"] = eligible - counts_by_label["positive"]
                counts_by_label["true_negative"] = counts_by_label["negative"] - counts_by_label["false_positive"]
        comparison.setdefault(system, {})[group] = counts
    return {
        "task": task, "artifact_kind": expected_kind,
        "independent_held_out": not corpus.synthetic, "model_version": model.config.legalmind_model_version,
        "held_out_sha256": corpus.digests["held_out"], "weights_sha256": weights_sha256,
        "statistics": statistics(rows), "comparison": comparison, "threshold_report": threshold_report,
        "error_examples_without_source_text": errors,
        "notes": [
            "Baseline uses existing spaCy and rule helpers with exact uniquely located rule spans for NER.",
            "Clause baseline uses existing extraction and rule-label helpers with the legacy remote scorer disabled.",
            "Model-rule agreement is a conservative offline proxy, not an evaluation of complete legal answer verification.",
            "Compare systems on the same English stratum. Other language strata show only the existing baseline.",
            "Model eligibility is English original text. Multilingual results do not imply native model accuracy.",
        ],
    }
