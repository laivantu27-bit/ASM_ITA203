import re
from pathlib import Path
from functools import lru_cache

import joblib

MODEL_PATH = Path(__file__).parent / "model" / "order_priority.pkl"
NUMBER_WORDS = {
    "một": 1,
    "mot": 1,
    "hai": 2,
    "ba": 3,
    "bốn": 4,
    "bon": 4,
    "tư": 4,
    "tu": 4,
    "năm": 5,
    "nam": 5,
    "sáu": 6,
    "sau": 6,
    "bảy": 7,
    "bay": 7,
    "tám": 8,
    "tam": 8,
    "chín": 9,
    "chin": 9,
    "mười": 10,
    "muoi": 10,
    "one": 1,
    "a": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
NUMBER_PATTERN = r"(?:\d{1,3}|" + "|".join(NUMBER_WORDS) + r")"
TIMEFRAME_PATTERN = re.compile(
    r"(?:trong\s+(?:vòng\s+)?|trước\s+|within\s+|in\s+|by\s+)"
    rf"({NUMBER_PATTERN})(?:\s*(?:đến|tới|[-–])\s*({NUMBER_PATTERN}))?\s*"
    r"(giờ|gio|hours?|hrs?|h|ngày|ngay|days?|tuần|tuan|weeks?)"
)
HIGH_IMPACT_PATTERN = re.compile(
    r"\b(?:bị\s+(?:lỗi|hỏng|rách|vỡ|thiếu)|gửi\s+nhầm|sai\s+(?:sản phẩm|hàng)|"
    r"broken|damaged|missing\s+(?:item|product)|wrong\s+(?:item|product)|defective)\b"
)
NO_RUSH_PATTERN = re.compile(
    r"\b(?:không\s+(?:cần\s+)?(?:gấp|vội)|không\s+quá\s+vội|giao\s+tiêu\s+chuẩn|"
    r"no\s+rush|standard\s+delivery|not\s+urgent)\b"
)
STANDARD_SHIPPING_PATTERN = re.compile(r"\b(?:giao\s+tiêu\s+chuẩn|standard\s+delivery)\b")
REQUESTED_DEADLINE_PATTERN = re.compile(
    r"\b(?:cần|phải|gấp|need|must|required|require)\b"
)
THIS_WEEK_PATTERN = re.compile(r"\b(?:trong\s+)?tuần này\b|\bthis week\b")


def _number_value(value: str) -> int:
    return int(value) if value.isdecimal() else NUMBER_WORDS[value]


def _is_high_impact(text: str) -> bool:
    for match in HIGH_IMPACT_PATTERN.finditer(text):
        prefix = text[max(0, match.start() - 16) : match.start()]
        if not re.search(r"\b(?:không|chưa|not|no)\s+(?:bị\s+)?$", prefix):
            return True
    return False


def _priority_for_deadline(days: int) -> str:
    if days <= 2:
        return "High"
    if days <= 7:
        return "Medium"
    return "Low"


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

    text = description.lower()
    if _is_high_impact(text):
        return "High"

    has_requested_deadline = bool(REQUESTED_DEADLINE_PATTERN.search(text))
    is_standard_shipping = bool(STANDARD_SHIPPING_PATTERN.search(text))
    if is_standard_shipping and not has_requested_deadline:
        return "Low"

    if re.search(r"\b(?:hôm nay|hom nay|today|trong ngày)\b", text):
        return "High"
    if re.search(r"\b(?:ngày mai|ngay mai|tomorrow)\b", text):
        return "High"
    if re.search(r"\b(?:ngày kia|ngay kia)\b", text):
        return "High"

    timeframe = TIMEFRAME_PATTERN.search(text)
    if timeframe:
        amount = _number_value(timeframe.group(2) or timeframe.group(1))
        unit = timeframe.group(3)
        if unit in {"giờ", "gio", "hour", "hours", "hr", "hrs", "h"}:
            if amount <= 48:
                return "High"
            if amount <= 168:
                return "Medium"
            return "Low"
        if unit in {"tuần", "tuan", "week", "weeks"}:
            days = amount * 7
        else:
            days = amount
        return _priority_for_deadline(days)

    if THIS_WEEK_PATTERN.search(text):
        return "Medium"
    if NO_RUSH_PATTERN.search(text):
        return "Low"

    return str(_load_model().predict([description])[0])
