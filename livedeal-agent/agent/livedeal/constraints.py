"""Deterministic PASS / FAIL / UNKNOWN. No LLM here: money and hard conditions are code's job."""
import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

from livedeal.models import CartItem, Fact, Quote, ShoppingTask, SpecConstraint

Verdict = Literal["PASS", "FAIL", "UNKNOWN"]
WORST = {"PASS": 0, "UNKNOWN": 1, "FAIL": 2}
TRUSTED_SOURCES = {"cart", "seller_speech", "user_confirmed_speech"}
THOUSANDS = re.compile(r"[1-9]\d{0,2}([.,]\d{3})+")


class Evaluation(BaseModel):
    category: Verdict
    specs: dict[str, Verdict]
    stock: Verdict
    budget: Verdict
    soft_met: int
    missing: list[str]
    reasons: list[str]


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", plain)


def _comparable(value) -> float | str:
    """Numbers (including "5,5") compare as numbers, everything else as accent-free text.

    "1.500" / "1,000" may be 1.5 or 1500, and "inf" is not a measurement: both stay text,
    so a numeric constraint on them is UNKNOWN.
    """
    text = str(value).strip()
    if not THOUSANDS.fullmatch(text):
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            pass
        else:
            if math.isfinite(number):
                return number
    return " ".join(_words(value))


def _known_value(key: str, item: CartItem, facts: list[Fact]) -> tuple[float | str | None, bool]:
    """(value, conflict). Verified sources that disagree give no value."""
    values = {_comparable(f.value) for f in facts
              if f.live_product_id == item.live_product_id and f.attribute == key
              and f.status == "verified" and f.source in TRUSTED_SOURCES}
    if item.attributes.get(key) not in (None, ""):
        values.add(_comparable(item.attributes[key]))
    if len(values) > 1:
        return None, True
    return (values.pop() if values else None), False


def _check(constraint: SpecConstraint, actual: float | str) -> Verdict:
    if constraint.op == "in":
        options = constraint.value if isinstance(constraint.value, list) else [constraint.value]
        return "PASS" if actual in {_comparable(o) for o in options} else "FAIL"
    wanted = _comparable(constraint.value)
    if constraint.op == "==":
        return "PASS" if actual == wanted else "FAIL"
    if not (isinstance(actual, float) and isinstance(wanted, float)):
        return "UNKNOWN"
    if constraint.op == ">=":
        ok = actual >= wanted
    elif constraint.op == "<=":
        ok = actual <= wanted
    elif constraint.op == ">":
        ok = actual > wanted
    else:  # "<"
        ok = actual < wanted
    return "PASS" if ok else "FAIL"


_MISSING_CATEGORIES = frozenset({
    "uncategorized",
    "chua phan loai",
    "gia dung",
    "do gia dung",
    "nha bep",
    "dien tu",
    "thiet bi gia dinh",
    "khac",
})
_CATEGORY_CORE_PHRASES: dict[str, tuple[tuple[str, ...], ...]] = {
    "noi_chien_khong_dau": (("noi", "chien"),),
    "am_sieu_toc": (("am", "sieu", "toc"), ("am", "dun")),
    "tai_nghe": (("tai", "nghe"),),
    "may_xay": (("may", "xay"),),
}


def _real_category(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    words = _words(value)
    if not words or " ".join(words) in _MISSING_CATEGORIES:
        return None
    return value


# "AF-500", "AF500", "K1": letters then digits. "5L" and "1500W" start with digits and are sizes.
# Typed apart ("AF 500") only counts for capitals and three or more digits, so "size 42" stays a size.
_MODEL_CODE_RE = re.compile(r"(?<![^\W_])([A-Z]{1,6}(?= \d{3}) |[A-Za-z]{1,6}-?)(\d{1,5})(?![^\W_])")


def _has_model_codes(query: str, name: str) -> bool:
    """Every model code the buyer named is in the product's name: same letters, same number."""
    return all(
        # shops write the dash as -, an en dash, a non-breaking hyphen, a space, a dot or nothing
        re.search(rf"(?<![^\W_]){letters.strip(' -')}[-\u2010-\u2015 .]?{digits}(?![0-9])", name, re.IGNORECASE)
        for letters, digits in _MODEL_CODE_RE.findall(query)
    )


def _category_matches(task: ShoppingTask, item: CartItem) -> bool:
    if task.product.target_live_product_id:
        return item.live_product_id == task.product.target_live_product_id
    if task.product.target_product_id:
        return item.product_id == task.product.target_product_id
    if not _has_model_codes(task.product.query, item.name):
        return False
    task_cat = (task.product.category or "").strip()
    category = _real_category(item.category) or _real_category(item.attributes.get("category"))
    if category and task_cat:
        return _words(category) == _words(task_cat)
    # model codes were checked above, however the shop writes them
    query, name = _words(_MODEL_CODE_RE.sub(" ", task.product.query)), _words(item.name)
    # The name must also open with the same noun: "Giấy lót nồi chiên ..." is an accessory, not a fryer.
    if bool(query) and name[:1] == query[:1] and set(query) <= set(name):
        return True
    # Allow shortened product names (e.g. "Nồi chiên AF-700" for category "noi_chien_khong_dau")
    # as long as the name opens with the category's core noun phrase and keeps any extra model keywords from query.
    if task_cat:
        cat_key = "_".join(_words(task_cat))
        extra_query_words = set(query) - set(_words(task_cat))
        for phrase in _CATEGORY_CORE_PHRASES.get(cat_key, ()):
            if tuple(name[:len(phrase)]) == phrase and extra_query_words <= set(name):
                return True
    elif query:
        # Open-category chatbot search: head noun matches and >= half of meaningful query words appear in name.
        significant = [w for w in query if len(w) >= 2]
        if significant and name[:1] == query[:1]:
            hits = sum(1 for w in significant if w in name)
            if hits >= max(1, (len(significant) + 1) // 2):
                return True
    return False


def evaluate(task: ShoppingTask, item: CartItem, facts: list[Fact], quote: Quote | None) -> Evaluation:
    reasons: list[str] = []

    category: Verdict = "PASS" if _category_matches(task, item) else "FAIL"
    if category == "FAIL":
        reasons.append("WRONG_CATEGORY")

    specs: dict[str, Verdict] = {}
    for constraint in task.hard.specs:
        value, conflict = _known_value(constraint.key, item, facts)
        verdict: Verdict = "UNKNOWN" if value is None else _check(constraint, value)
        if conflict:
            reasons.append(f"CONFLICT:{constraint.key}")
        specs[constraint.key] = max(verdict, specs.get(constraint.key, "PASS"), key=WORST.__getitem__)
    reasons += [f"SPEC_{v}:{k}" for k, v in specs.items() if v != "PASS"]

    stock: Verdict = "PASS" if item.stock >= task.quantity else "FAIL"
    if stock == "FAIL":
        reasons.append("OUT_OF_STOCK")

    budget: Verdict = "UNKNOWN"
    if quote is not None:
        budget = "PASS" if quote.total <= task.hard.max_total_vnd else "FAIL"
        if budget == "FAIL":
            reasons.append("OVER_BUDGET")

    soft_met = 0
    for constraint in task.soft:
        value, _ = _known_value(constraint.key, item, facts)
        soft_met += value is not None and _check(constraint, value) == "PASS"

    return Evaluation(category=category, specs=specs, stock=stock, budget=budget, soft_met=soft_met,
                      missing=[k for k, v in specs.items() if v == "UNKNOWN"], reasons=reasons)
