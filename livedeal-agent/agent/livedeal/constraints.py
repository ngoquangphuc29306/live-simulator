"""Deterministic PASS / FAIL / UNKNOWN. No LLM here: money and hard conditions are code's job."""
import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

from livedeal.attribute_registry import ATTRIBUTES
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
    return re.findall(r"[^\W_]+", plain)


def _choice_text(value: str) -> str:
    text = unicodedata.normalize("NFD", value.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _comparable(value, key: str | None = None) -> float | str:
    """Numbers (including "5,5") compare as numbers, everything else as accent-free text.

    "1.500" / "1,000" may be 1.5 or 1500, and "inf" is not a measurement: both stay text,
    so a numeric constraint on them is UNKNOWN.
    """
    if key in ATTRIBUTES and ATTRIBUTES[key].value_type == "choice":
        return _choice_text(value) if isinstance(value, str) else ""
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
    definition = ATTRIBUTES.get(key)
    if definition is None:
        return None, False
    values = {_comparable(f.value, key) for f in facts
              if f.live_product_id == item.live_product_id and f.attribute == key
              and f.status == "verified" and f.source in TRUSTED_SOURCES}
    if item.attributes.get(key) not in (None, ""):
        values.add(_comparable(item.attributes[key], key))
    if len(values) > 1:
        return None, True
    value = values.pop() if values else None
    if value == "":
        return None, False
    if definition.value_type == "number" and not isinstance(value, float):
        return None, False
    return value, False


def _check(constraint: SpecConstraint, actual: float | str) -> Verdict:
    definition = ATTRIBUTES.get(constraint.key)
    if definition is None:
        return "UNKNOWN"
    if definition.value_type == "number":
        if constraint.op == "in" or not isinstance(_comparable(constraint.value), float):
            return "UNKNOWN"
    elif constraint.op == "==":
        if not isinstance(constraint.value, str) or not constraint.value.strip():
            return "UNKNOWN"
    elif constraint.op != "in" or not isinstance(constraint.value, list) or not constraint.value:
        return "UNKNOWN"
    if constraint.op == "in":
        options = constraint.value if isinstance(constraint.value, list) else [constraint.value]
        return "PASS" if actual in {_comparable(o, constraint.key) for o in options} else "FAIL"
    wanted = _comparable(constraint.value, constraint.key)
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
# Explicit shortened shop-name aliases where trailing words are routinely omitted in demo/catalog titles
# without changing the product subtype. Arbitrary dynamic categories are never truncated here.
_SHORT_NAME_ALIASES: dict[str, tuple[tuple[str, ...], ...]] = {
    "noi_chien_khong_dau": (("noi", "chien"),),
    "am_sieu_toc": (("am", "sieu", "toc"), ("am", "dun")),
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

    # Model codes were checked above, however the shop writes them.
    query = _words(_MODEL_CODE_RE.sub(" ", task.product.query))
    name = _words(item.name)
    name_set = set(name)
    cat_words = _words(task_cat) if task_cat else []

    # When inferring category from product name, preserve every specific requirement word from the
    # buyer's query (and from the category slug when it shares the same head noun) and require the
    # name to open with the same head noun ("Giấy lót nồi chiên ..." is an accessory, not a fryer).
    if query:
        required = set(query)
        if cat_words and cat_words[:1] == query[:1]:
            required |= set(cat_words)
        if name[:1] == query[:1] and required <= name_set:
            return True
    elif cat_words:
        if name[:1] == cat_words[:1] and set(cat_words) <= name_set:
            return True

    # Allow well-known shortened shop names (e.g. "Nồi chiên AF-700" for "noi_chien_khong_dau")
    # without truncating arbitrary dynamic categories whose trailing words distinguish subtypes
    # (e.g. "may_giat_cua_truoc", "dieu_hoa_2_chieu", "bep_tu_doi").
    if cat_words:
        cat_key = "_".join(cat_words)
        extra_query_words = set(query) - set(cat_words)
        for phrase in _SHORT_NAME_ALIASES.get(cat_key, ()):
            if tuple(name[:len(phrase)]) == phrase and extra_query_words <= name_set:
                omitted_tail = set(cat_words) - set(phrase)
                # Reject names that partially match the omitted tail with a conflicting modifier
                # (e.g. "Nồi chiên ngập dầu" contains "dau" without "khong").
                if not (omitted_tail & name_set) or omitted_tail <= name_set:
                    return True
    return False


def unit_price_failure(task: ShoppingTask, live_product_id: str, quote: Quote) -> str | None:
    unit_limit = task.hard.max_unit_price_vnd
    if unit_limit is not None:
        if len(quote.lines) != 1:
            return "UNIT_PRICE_UNVERIFIED"
        line = quote.lines[0]
        if line.live_product_id != live_product_id or line.quantity != task.quantity or line.unit_price < 0:
            return "UNIT_PRICE_UNVERIFIED"
        if line.unit_price > unit_limit:
            return "OVER_UNIT_PRICE"
    return None


def quote_budget_failure(task: ShoppingTask, live_product_id: str, quote: Quote) -> str | None:
    return unit_price_failure(task, live_product_id, quote) or (
        "OVER_BUDGET" if quote.total > task.hard.max_total_vnd else None
    )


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

    # Not a spec: an unverifiable requirement must not stop quoting, only autonomous checkout (policy).
    if task.unresolved_requirements:
        reasons.append("UNVERIFIED_REQUIREMENT")

    stock: Verdict = "PASS" if item.stock >= task.quantity else "FAIL"
    if stock == "FAIL":
        reasons.append("OUT_OF_STOCK")

    budget: Verdict = "UNKNOWN"
    if quote is not None:
        failure = quote_budget_failure(task, item.live_product_id, quote)
        budget = "FAIL" if failure else "PASS"
        if failure:
            reasons.append(failure)

    soft_met = 0
    for constraint in task.soft:
        value, _ = _known_value(constraint.key, item, facts)
        soft_met += value is not None and _check(constraint, value) == "PASS"

    return Evaluation(category=category, specs=specs, stock=stock, budget=budget, soft_met=soft_met,
                      missing=[k for k, v in specs.items() if v == "UNKNOWN"], reasons=reasons)
