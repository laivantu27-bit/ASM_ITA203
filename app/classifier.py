from pathlib import Path
from functools import lru_cache

import joblib

MODEL_PATH = Path(__file__).parent / "model" / "order_priority.pkl"


@lru_cache(maxsize=1)
def _load_model():
    if not MODEL_PATH.is_file():
        raise FileNotFoundError(
            f"Classifier not found at {MODEL_PATH}. Run `python train_model.py` first."
        )
    return joblib.load(MODEL_PATH)


def classify_priority(description: str) -> str:
    if not description.strip():
        raise ValueError("Product description cannot be empty.")
    return str(_load_model().predict([description])[0])
