"""Deterministic PASS / FAIL / UNKNOWN. No LLM here: money and hard conditions are code's job."""
import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

from livedeal.models import CartItem, Fact, Quote, ShoppingTask, SpecConstraint

Verdict = Literal["PASS", "FAIL", "UNKNOWN"]
WORST = {"PASS": 0, "UNKNOWN": 1, "FAIL": 2}
TRUSTED_SOURCES = {"cart", "seller_speech"}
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


def _category_matches(task: ShoppingTask, item: CartItem) -> bool:
    category = item.category or item.attributes.get("category")
    if category:
        return _words(category) == _words(task.product.category)
    query, name = _words(task.product.query), _words(item.name)
    # The name must also open with the same noun: "Giấy lót nồi chiên ..." is an accessory, not a fryer.
    return bool(query) and name[:1] == query[:1] and set(query) <= set(name)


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
