"""Local CLI for dataset validation, model provisioning, training and evaluation."""

import argparse
import json
from pathlib import Path

from app.config.settings import settings
from app.services.inlegalbert_service import InLegalBERT

from .dataset import load_corpus, statistics
from .evaluation import evaluate
from .trainer import RunConfig, train


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    provision = commands.add_parser("provision")
    provision.add_argument("--authenticated", action="store_true")
    for command in ("validate", "train", "evaluate"):
        operation = commands.add_parser(command)
        operation.add_argument("data", type=Path, help="Directory containing the three protected JSONL splits")
        operation.add_argument("--synthetic-smoke", action="store_true", help="Validate or exercise synthetic fixtures only")
        if command in {"train", "evaluate"}:
            operation.add_argument("task", choices=("ner", "clauses"))
            operation.add_argument("checkpoint", type=Path)
        if command == "train":
            operation.add_argument("--seed", type=int, default=42)
            operation.add_argument("--epochs", type=int, default=4)
            operation.add_argument("--batch-size", type=int, default=2)
            operation.add_argument("--accumulation", type=int, default=4)
            operation.add_argument("--learning-rate", type=float, default=2e-5)
            operation.add_argument("--patience", type=int, default=2)
            operation.add_argument("--mixed-precision", action="store_true")
        if command == "evaluate":
            operation.add_argument("--output", type=Path, help="Private report location (defaults inside checkpoint)")
    args = parser.parse_args()
    if args.command == "provision":
        from huggingface_hub import snapshot_download

        credential = settings.huggingface_token if args.authenticated else None
        if args.authenticated and credential is None:
            parser.error("Set HUGGINGFACE_API_KEY, or the legacy HF_TOKEN, in the root environment")
        try:
            snapshot_download(
                settings.INLEGALBERT_MODEL_ID, revision=settings.INLEGALBERT_REVISION,
                cache_dir=settings.INLEGALBERT_CACHE_DIR or None,
                token=credential.get_secret_value() if credential is not None else False,
                allow_patterns=["config.json", "model.safetensors", "pytorch_model.bin", "tokenizer.json",
                                "tokenizer_config.json", "vocab.txt", "special_tokens_map.json"],
            )
        except Exception as exc:
            parser.exit(1, f"Provisioning failed ({type(exc).__name__}).\n")
        print("Model files cached.")
        return

    try:
        corpus = load_corpus(args.data, synthetic=args.synthetic_smoke, require_all_families=not args.synthetic_smoke)
        if args.command == "validate":
            print(json.dumps({name: statistics(rows) for name, rows in corpus.splits.items()}, indent=2))
        elif args.command == "train":
            if min(args.epochs, args.batch_size, args.accumulation, args.patience) < 1 or not 0 < args.learning_rate < 1:
                parser.error("Use positive training budgets and a learning rate between zero and one")
            report = train(corpus, args.task, InLegalBERT(settings), RunConfig(
                args.seed, args.epochs, args.batch_size, args.accumulation, args.learning_rate,
                args.patience, args.mixed_precision,
            ), args.checkpoint)
            print(f"Saved {report['artifact_kind']} checkpoint and run report.")
        else:
            report = evaluate(corpus, args.task, InLegalBERT(settings), args.checkpoint)
            path = args.output or args.checkpoint / "evaluation.json"
            with path.open("x", encoding="utf-8") as f:
                json.dump(report, f, indent=2, ensure_ascii=False)
            print("Saved held-out comparison report.")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    except OSError as exc:
        parser.exit(1, f"File operation failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
