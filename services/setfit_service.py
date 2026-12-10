"""Candidate strengths from the SetFit classifier (experimental, see scripts/rag/train_setfit.py).

Evaluation reads cross-validated predictions from SETFIT_PREDICTIONS, so no
sentence is scored by a model that was trained on it. Otherwise the model
trained on all data (data/private/rag/setfit_model) is loaded once.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parents[1] / "data" / "private" / "rag" / "setfit_model"


@lru_cache(maxsize=1)
def _lookup() -> dict[str, list]:
    path = os.getenv("SETFIT_PREDICTIONS", "")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path and Path(path).exists() else {}


@lru_cache(maxsize=1)
def _model():
    from setfit import SetFitModel

    return SetFitModel.from_pretrained(str(MODEL_DIR))


def top_labels(message: str, k: int = 5) -> list[tuple[str, float]]:
    """[(label, probability)], best first; the label may be 「無」."""
    if message in _lookup():
        return [tuple(pair) for pair in _lookup()[message][:k]]
    model = _model()
    probs = model.predict_proba([message], as_numpy=True)[0]
    order = probs.argsort()[::-1][:k]
    return [(model.labels[i], float(probs[i])) for i in order]
