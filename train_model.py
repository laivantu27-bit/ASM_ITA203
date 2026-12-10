import csv
from pathlib import Path

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

ROOT = Path(__file__).parent
DATA_PATH = ROOT / "data" / "training_orders.csv"
MODEL_PATH = ROOT / "app" / "model" / "order_priority.pkl"


def main() -> None:
    with DATA_PATH.open(encoding="utf-8", newline="") as csv_file:
        rows = list(csv.DictReader(csv_file))
    descriptions = [row["product_description"] for row in rows]
    priorities = [row["priority"] for row in rows]
    if len(set(priorities)) != 3:
        raise ValueError("Training data must include High, Medium, and Low examples.")

    model = Pipeline(
        [
            ("tfidf", TfidfVectorizer(ngram_range=(1, 2), lowercase=True, strip_accents="unicode")),
            ("classifier", LogisticRegression(max_iter=1000, class_weight="balanced")),
        ]
    )
    model.fit(descriptions, priorities)
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, MODEL_PATH)
    print(f"Trained model on {len(rows)} examples and saved it to {MODEL_PATH}")


if __name__ == "__main__":
    main()
