"""SetFit alone, without the LLM (reference only): its top label is the answer.

    python scripts/rag/setfit_only.py [predictions.json]

SetFit has no notion of "sprout": a sprout sentence counts as correct only if
it says 「無」 (no token), and as a token leak if it names a strength.
"""

import json
import sys
from collections import defaultdict

from common import RAG_DATA_DIR
from evaluate import RECORD_TYPE, build_test_set
from services.rag_service import NO_STRENGTH


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else RAG_DATA_DIR / "setfit_predictions.json"
    preds = json.loads(open(path, encoding="utf-8").read())
    by_type = defaultdict(list)
    records, none_leak, sprout_leak = [], [], []
    for row in build_test_set():
        top = preds[row["text"]][0][0]
        if row["type"] == RECORD_TYPE:
            records.append(top in row["expected"])
            continue
        if row["class"] == "demonstrated":
            ok = top in row["expected"]
        else:
            ok = top == NO_STRENGTH
            (none_leak if row["class"] == "none" else sprout_leak).append(top != NO_STRENGTH)
        by_type[row["type"]].append(ok)
    mean = lambda xs: sum(xs) / len(xs) if xs else 0
    print(f"老師標註紀錄命中率 {mean(records):.1%}（{len(records)} 題）")
    print(f"無品格題誤給代幣 {mean(none_leak):.1%}；萌芽題誤給代幣 {mean(sprout_leak):.1%}")
    for name, xs in sorted(by_type.items()):
        print(f"  {name}：{mean(xs):.1%}（{len(xs)} 題）")


if __name__ == "__main__":
    main()
