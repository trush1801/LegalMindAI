"""Exact set metrics and validation-only threshold selection."""

from collections import Counter
import random


THRESHOLDS = tuple(i / 20 for i in range(1, 20)) + (1.0,)


def positives(scores, thresholds):
    return {label for label, score in scores.items() if thresholds[label] < 1 and score >= thresholds[label]}


def _rates(tp, fp, fn):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "precision": precision, "recall": recall,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else 0.0,
        "true_positive": tp, "false_positive": fp, "false_negative": fn,
    }


def score(pairs, label_of=lambda item: item):
    counts = Counter()
    labels = set()
    for gold, predicted in pairs:
        for kind, values in (("tp", gold & predicted), ("fp", predicted - gold), ("fn", gold - predicted)):
            for value in values:
                label = label_of(value)
                labels.add(label)
                counts[label, kind] += 1
    by_label = {label: _rates(*(counts[label, kind] for kind in ("tp", "fp", "fn"))) for label in sorted(labels)}
    return {
        "micro": _rates(*(sum(counts[label, kind] for label in labels) for kind in ("tp", "fp", "fn"))),
        "macro_f1": sum(item["f1"] for item in by_label.values()) / len(labels) if labels else 0.0,
        "per_label": by_label,
    }


def calibration(records, labels):
    """Calculate validation curves and choose the most conservative tied cutoff."""
    thresholds, curves = {}, {}
    for label in labels:
        usable = [(label in gold, scores[label]) for gold, ambiguous, scores in records if label not in ambiguous]
        curve = []
        for cutoff in THRESHOLDS:
            tp = sum(actual and cutoff < 1 and value >= cutoff for actual, value in usable)
            fp = sum(not actual and cutoff < 1 and value >= cutoff for actual, value in usable)
            fn = sum(actual for actual, _ in usable) - tp
            curve.append({"threshold": cutoff, **_rates(tp, fp, fn), "true_negative": len(usable) - tp - fp - fn})
        curves[label] = curve
        thresholds[label] = max(curve, key=lambda entry: (entry["f1"], entry["threshold"]))["threshold"]
    return thresholds, curves


def entity_type_accuracy(pairs):
    matched = correct = 0
    for expected, actual in pairs:
        gold_spans = {(start, end): label for label, start, end in expected}
        actual_spans = {}
        for label, start, end in actual:
            actual_spans.setdefault((start, end), set()).add(label)
        matched += len(gold_spans.keys() & actual_spans.keys())
        correct += sum(actual_spans.get(span) == {label} for span, label in gold_spans.items())
    return {"matched_spans": matched, "accuracy_on_matched": correct / matched if matched else None}


def group_interval(groups, label_of):
    """95% document-group bootstrap CI for micro-F1 where enough groups exist."""
    if len(groups) < 5:
        return None
    randomizer = random.Random(71)
    values = list(groups.values())
    estimates = []
    for _ in range(300):
        sample = [pair for _ in values for pair in randomizer.choice(values)]
        estimates.append(score(sample, label_of)["micro"]["f1"])
    estimates.sort()
    return [estimates[7], estimates[292]]
