"""SetFit comparison: a small fine-tuned classifier that proposes candidate strengths.

    python scripts/rag/train_setfit.py            # cross-validated predictions for the eval sets
    python scripts/rag/train_setfit.py --full     # one model on all data, for the app

Runs locally (only the base model is downloaded). Training data is the same
strength_kb the RAG uses (teacher records + seeds + generated sentences),
25 classes: 24 strengths + 「無」. Intention (sprout) sentences are labelled with
their strength, because SetFit only proposes candidates; the LLM still decides
whether the child actually did it.

No evaluation sentence is ever trained on. Students are split into 3 groups;
each model is trained without one group's records (and the generated
paraphrases of them) and predicts that group's evaluation records. The
hand-written items have no student and are predicted by the first model.
Note this is stricter than the RAG setup, which only leaves out the one
student being tested.
"""

import argparse
import json
import random
import time
from pathlib import Path
from collections import Counter, defaultdict

from common import RAG_DATA_DIR
from evaluate import build_test_set
from tune_dev import build_dev_set, build_holdout_set

from services.rag_service import NO_STRENGTH, load_store

BASE_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
PER_CLASS = 64  # cap per class: balances 勤奮 (hundreds) against 靈性 (a few)
PREDICTIONS = RAG_DATA_DIR / "setfit_predictions.json"
FULL_MODEL_DIR = RAG_DATA_DIR / "setfit_model"
FOLDS = 3


def _label(item: dict) -> str:
    return NO_STRENGTH if item.get("evidence_type") == "none" else item["label"]


def _training_rows(items: list[dict], banned_students: set[str], banned_texts: set[str], seed: int) -> list[dict]:
    rows = [
        {"text": it["text"], "label": _label(it)}
        for it in items
        if it["text"] not in banned_texts
        and it.get("student_id", "") not in banned_students
        and not banned_students & set(it.get("derived_from_students", ()))
    ]
    rng = random.Random(seed)
    rng.shuffle(rows)
    per = Counter()
    kept = []
    for row in rows:
        if per[row["label"]] < PER_CLASS:
            per[row["label"]] += 1
            kept.append(row)
    return kept


def train(rows: list[dict], base: str = BASE_MODEL):
    from datasets import Dataset
    from setfit import SetFitModel, Trainer, TrainingArguments

    labels = sorted({r["label"] for r in rows})
    model = SetFitModel.from_pretrained(base, labels=labels)
    args = TrainingArguments(batch_size=32, num_epochs=1, max_steps=800, seed=7, show_progress_bar=False)
    trainer = Trainer(model=model, args=args, train_dataset=Dataset.from_list(rows))
    trainer.train()
    return model


def top_labels(model, texts: list[str], k: int = 5) -> list[list[tuple[str, float]]]:
    probs = model.predict_proba(texts, as_numpy=True)
    labels = model.labels
    out = []
    for row in probs:
        order = row.argsort()[::-1][:k]
        out.append([(labels[i], round(float(row[i]), 4)) for i in order])
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="train one model on everything (for the app)")
    parser.add_argument("--base", default=BASE_MODEL, help="sentence-transformers base model")
    parser.add_argument("--out", default=str(PREDICTIONS))
    parser.add_argument("--all-records", action="store_true", help="predict every teacher record (for group A/B)")
    args = parser.parse_args()
    items, _ = load_store("strength_kb")
    eval_rows = build_test_set() + build_dev_set() + build_holdout_set()
    if args.all_records:
        from tune_dev import build_all_records

        eval_rows += build_all_records()
    eval_texts = {r["text"] for r in eval_rows}

    if args.full:
        rows = _training_rows(items, set(), set(), seed=7)
        print(f"訓練 {len(rows)} 句（全部資料）")
        model = train(rows, args.base)
        model.save_pretrained(str(FULL_MODEL_DIR))
        print("模型存到", FULL_MODEL_DIR)
        return

    students = sorted({r["student_id"] for r in eval_rows if r.get("student_id")})
    random.Random(7).shuffle(students)
    folds = [set(students[i::FOLDS]) for i in range(FOLDS)]
    predictions: dict[str, list] = {}
    for n, fold in enumerate(folds):
        # With --all-records every record is evaluated, so only this group's sentences are held out.
        banned = {r["text"] for r in eval_rows if r.get("student_id") in fold or not r.get("student_id")} if args.all_records else eval_texts
        rows = _training_rows(items, fold, banned, seed=n)
        started = time.time()
        print(f"第 {n + 1} 組：排除 {len(fold)} 位學生，訓練 {len(rows)} 句，{len(Counter(r['label'] for r in rows))} 類", flush=True)
        model = train(rows, args.base)
        targets = [r for r in eval_rows if r.get("student_id") in fold or (n == 0 and not r.get("student_id"))]
        texts = sorted({r["text"] for r in targets})
        for text, top in zip(texts, top_labels(model, texts)):
            predictions[text] = top
        print(f"  完成，{time.time() - started:.0f} 秒，預測 {len(texts)} 句", flush=True)
    Path(args.out).write_text(json.dumps(predictions, ensure_ascii=False, indent=1), encoding="utf-8")

    if args.all_records:
        return
    # Quick, LLM-free check: is SetFit's best guess the teacher's label?
    for name, rows in (("測試集", build_test_set()), ("開發集", build_dev_set()), ("保留集", build_holdout_set())):
        records = [r for r in rows if r["type"] == "輔導紀錄改寫"]
        top1 = sum(predictions[r["text"]][0][0] in r["expected"] for r in records) / len(records)
        top5 = sum(bool({l for l, _ in predictions[r["text"]]} & set(r["expected"])) for r in records) / len(records)
        print(f"{name} 老師標註紀錄：SetFit 第一名命中 {top1:.1%}，前五名命中 {top5:.1%}")


if __name__ == "__main__":
    main()
