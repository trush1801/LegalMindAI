# InLegalBERT training tools

Run from `ai-service/` with its Python environment. The tools use the absolute project-root environment file and local Hugging Face cache. The public checkpoint can be provisioned without credentials.

```sh
python -m training.inlegalbert provision
python -m training.inlegalbert validate training/inlegalbert/datasets
python -m training.inlegalbert train training/inlegalbert/datasets ner training/inlegalbert/checkpoints/ner-v1
python -m training.inlegalbert train training/inlegalbert/datasets clauses training/inlegalbert/checkpoints/clauses-v1
python -m training.inlegalbert evaluate training/inlegalbert/datasets ner training/inlegalbert/checkpoints/ner-v1
python -m training.inlegalbert evaluate training/inlegalbert/datasets clauses training/inlegalbert/checkpoints/clauses-v1
```

Data goes in a dedicated ignored directory as `train.jsonl`, `validation.jsonl` and `held_out.jsonl`. The record model is `Annotation` in [dataset.py](dataset.py). Use human-reviewed, licensed or authorized anonymized original text. Give every document lineage one group ID across all revisions and derivative copies. Use template-group IDs for related contract templates. The loader also checks text fingerprints and long overlapping shingles jointly across splits.

The two training commands export separate checkpoints. Clause thresholds come from validation only. Held-out evaluation checks the original split and weight digests before scoring. Successful training alone does not enable either head. A tool-trained reviewed checkpoint requires its matching `evaluation.json` before the app will load it. Review the evaluation before setting either checkpoint path.

The `--synthetic-smoke` option exercises the training mechanics using test-only records and produces checkpoints rejected by runtime. Never publish private corpus manifests or checkpoints trained on restricted material without clearance.
