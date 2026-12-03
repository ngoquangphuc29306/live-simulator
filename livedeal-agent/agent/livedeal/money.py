"""Deterministic Vietnamese VND ceilings. Keep the stated amount for display."""
from dataclasses import dataclass
import re
import unicodedata

from livedeal.models import SpecConstraint


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
                   if not unicodedata.combining(c))


_NUMBER = r"[0-9]+(?:[.,][0-9]+)*"
_THOUSAND = r"(?:nghin|ngan|k)"
_CURRENCY = r"(?:vnd|dong|d|₫)"
_AMOUNT = re.compile(
    rf"(?<!\w)(?P<number>{_NUMBER})\s*(?:"
    rf"(?P<million>trieu|tr|cu)(?:\s*(?:(?P<half>ruoi)|(?P<tail>[0-9]{{1,3}})(?:\s*(?P<thousands>{_THOUSAND}))?))?"
    rf"|(?P<k>{_THOUSAND})|(?P<vnd>{_CURRENCY}))"
    rf"(?:\s*{_CURRENCY})?(?!\w)", re.I,
)
_STRICT = r"duoi|nho hon|it hon|less than|under|<"
_INCLUSIVE = r"khong (?:duoc )?(?:qua|vuot(?: qua)?|hon)|toi da|at most|up to|<=|≤"
_UPPER = rf"(?:{_INCLUSIVE}|{_STRICT})"
_COMPARISON = re.compile(rf"(?<!\w)({_UPPER})\s*[:=]?\s*$|([<≤]=?)\s*$", re.I)
_ITEM = r"(?:cai|chiec|san pham|sp|mon|hop|bo|goi|chai|doi|quyen|suat)"
_UNIT_LABEL = rf"(?:don gia|(?:gia\s+)?moi\s+{_ITEM}|unit price)"
_TOTAL_LABEL = r"(?:ngan sach|tong(?: tien| don| cong| thanh toan)?|gia tong|budget|total)"
_LABEL = rf"(?:{_UNIT_LABEL}|{_TOTAL_LABEL}|gia|price)"
_BARE = re.compile(rf"(?<!\w){_LABEL}\s*[:=]?\s*(?:{_UPPER})?\s*(?P<number>{_NUMBER})(?![\w]|[.,]\d)", re.I)
_EDIT = rf"\b(?:nang|ha|doi|tang|giam|sua|cap nhat|chinh)\s+(?:lai\s+)?(?:tran\s+)?(?P<label>{_LABEL})"
_EDIT_TO = re.compile(rf"{_EDIT}\s+(?:len|xuong|thanh|sang|la)\s*(?P<op>{_UPPER})?\s*$")
_EDIT_FROM = re.compile(rf"{_EDIT}\s+tu\s*$")
_REPLACEMENT = re.compile(rf"\s*(?:len|xuong|thanh|sang)\s*(?P<op>{_UPPER})?\s*")
_SCOPE = re.compile(rf"\b(?P<unit>{_UNIT_LABEL})\b|\b{_TOTAL_LABEL}\b", re.I)
_PER_ITEM = re.compile(rf"\s*(?:/\s*(?:1\s*)?{_ITEM}\b|(?:cho\s+)?moi\s+{_ITEM}\b)", re.I)
_OTHER = re.compile(r"\b(?:ship|van chuyen|voucher|giam gia|giam|tiet kiem|dat coc|gia cu|gia goc|gia niem yet)\b")
_UNCERTAIN = re.compile(r"(?:\b(?:khoang|tam|xap xi|it nhat|toi thieu|tren|tu|hon|hoac|den|toi|khong duoi|khong nho hon)|[>≥~–-])\s*$")
_CLARIFY = PRICE_CLARIFICATION = "Bạn xác nhận giúp mức giá tối đa cho mỗi món hoặc tổng đơn (gồm phí ship) nhé."


def _value(m: re.Match) -> int | None:
    raw = m["number"]
    if len(raw) > 18:
        return None
    groups = m.groupdict()
    if "vnd" not in groups and len(raw) < 4:
        return None
    scale = 1_000_000 if groups.get("million") else 1_000 if groups.get("k") else 1
    if raw.isdigit():
        value = int(raw) * scale
    elif scale == 1 and re.fullmatch(r"\d{1,3}([.,])\d{3}(?:\1\d{3})*", raw):
        value = int(re.sub("[.,]", "", raw))
    elif scale > 1 and re.fullmatch(r"\d+[.,]\d{1,2}", raw):
        whole, fraction = re.split("[.,]", raw)
        value = int(whole) * scale + int(fraction) * scale // 10**len(fraction)
    else:
        return None
    tail = groups.get("tail")
    if groups.get("half") or tail:
        if not raw.isdigit():
            return None
        if tail:
            value += int(tail) * 1_000 if groups.get("thousands") else int(tail.ljust(3, "0")) * 1_000
        else:
            value += 500_000
    return value


def _mentions(text: str):
    explicit = list(_AMOUNT.finditer(text))
    # Avoid treating a bare prefix of "giá < 4 kg" or "giá < 1,2 triệu" as VND.
    bare = [m for m in _BARE.finditer(text)
            if not any(a.start() == m.start("number") for a in explicit)
            and not re.match(r"\s*(?:kg|g|kw|w|l|lit|cm|mm|gb|mb|m|thang|nam)\b", text[m.end():], re.I)]
    return sorted(explicit + bare, key=lambda m: m.start("number"))


def _resolution(m: re.Match) -> bool:
    return m.groupdict().get("k") == "K" and m["number"] in {"2", "4", "8", "16"}


def extract_money_amounts_vnd(text: str) -> list[int]:
    return [v for m in _mentions(_plain(text)) if not _resolution(m) and (v := _value(m)) is not None]


@dataclass(frozen=True)
class PriceBounds:
    nominal_total: int | None
    total: int | None
    unit: int | None
    needs_clarification: bool

    @property
    def clarifications(self) -> list[str]:
        return [_CLARIFY] if self.needs_clarification else []


def parse_price_bounds(text: str) -> PriceBounds:
    text = _plain(text)
    totals: list[tuple[int, int]] = []
    units: list[int] = []
    unclear = False
    previous = 0
    mentions = [m for m in _mentions(text) if not _resolution(m)]
    edit_prefix = None
    for index, m in enumerate(mentions):
        before = text[previous:m.start("number")].lower()
        clause = edit_prefix or re.split(r"[.,;!?\n]|\bva\b", before)[-1].strip()
        edit_prefix = None
        clause = re.sub(r"\b(?:ca|ke ca|gom|tinh ca|bao gom)\s+(?:phi\s+)?(?:ship|van chuyen)\b", "", clause).strip()
        after = text[m.end():].lower()
        previous = m.end()
        if index + 1 < len(mentions) and (old := _EDIT_FROM.search(clause)):
            bridge = text[m.end():mentions[index + 1].start("number")].lower()
            if new := _REPLACEMENT.fullmatch(bridge):
                edit_prefix = old["label"] + " " + (new["op"] or "")
                continue
        if edit := _EDIT_TO.search(clause):
            clause = edit["label"] + " " + (edit["op"] or "")
        cmp = _COMPARISON.search(clause)
        qualifier = clause[:cmp.start()].rstrip() if cmp else clause
        comparison = cmp.group(0).strip().rstrip(":").strip() if cmp else ""
        explicit_label = re.search(rf"\b{_LABEL}\s*[:=]?$", qualifier)
        per_item = bool(_PER_ITEM.match(after))
        scopes = list(_SCOPE.finditer(clause))
        value = _value(m)
        if (_UNCERTAIN.search(qualifier) or re.search(r"\b(?:khong(?: duoc)?|chang|chua|gan|khoang|tam)$", qualifier)
                or _OTHER.search(clause) or re.match(r"\s*(?:[-–~]|(?:hoac|den|toi|tro len)\b)", after)
                or re.match(r"\s*(?:(?:usd|eur|do la|dollar|euro|yen|te)\b|[$€¥])", after)
                or value is None):
            unclear = True
            continue
        # An isolated amount can answer a budget question. Other descriptions need a price cue.
        isolated = not before.strip() and not after.strip(" .!?")
        inclusive_suffix = re.match(r"\s*(?:tro xuong|do lai)\b", after)
        if not (cmp or explicit_label or per_item or isolated or inclusive_suffix):
            unclear = True
            continue
        strict = re.fullmatch(_STRICT, comparison) is not None
        ceiling = value - int(strict)
        if ceiling <= 0:
            unclear = True
        elif per_item or (scopes and scopes[-1].lastgroup == "unit"):
            units.append(ceiling)
        else:
            totals.append((ceiling, value))
    if not mentions and (re.search(rf"\b{_LABEL}\s*(?:{_UPPER}|[>≥])", text, re.I)
                         or re.search(rf"(?:{_UPPER})\s*{_NUMBER}\s*(?:$|[,;!?])", text, re.I)):
        unclear = True
    total, nominal = min(totals, default=(None, None))
    return PriceBounds(nominal, total, min(units, default=None), unclear)


def price_limits(text: str, proposed: int | None = None) -> tuple[int | None, int | None]:
    """Inclusive checkout ceilings. A model proposal alone cannot establish a buyer's budget."""
    bounds = parse_price_bounds(text)
    return bounds.total, bounds.unit


_UNIT_KEYS = {"unit_price", "unit_price_vnd", "max_unit_price_vnd"}
_TOTAL_KEYS = {"max_total_vnd", "budget", "budget_vnd", "total_price", "total_price_vnd", "total_vnd"}
_PRICE_KEYS = {"price", "price_vnd", "max_price", "max_price_vnd"}
_ARTIFACT = re.compile(rf"(?P<key>[a-z_]+|{_LABEL})\s*(?P<op>{_UPPER})\s*(?P<amount>\d.*)", re.I)


def clean_price_artifacts(specs: list[SpecConstraint], notes: list[str], unresolved: list[str],
                          total: int | None, unit: int | None = None
                          ) -> tuple[list[SpecConstraint], list[str], list[str]]:
    """Discard only complete price comparisons implied by a ceiling of the same scope."""
    def covered(key: str, op: str, raw) -> bool:
        key = _plain(key).lower()
        if key in _UNIT_KEYS or re.fullmatch(_UNIT_LABEL, key):
            bound = unit
        elif key in _TOTAL_KEYS or re.fullmatch(_TOTAL_LABEL, key):
            bound = total
        elif key in _PRICE_KEYS or key == "gia":
            bound = unit if unit is not None else total
        else:
            return False
        if bound is None or not re.fullmatch(_UPPER, op):
            return False
        amount = _plain(str(raw)).strip()
        m = _AMOUNT.fullmatch(amount)
        if m:
            number = _value(m)
        elif re.fullmatch(r"\d{1,18}(?:\.0)?", amount):
            number = int(amount.split(".")[0])
        elif re.fullmatch(r"\d{1,3}([.,])\d{3}(?:\1\d{3})*", amount) and len(amount) < 24:
            number = int(re.sub("[.,]", "", amount))
        else:
            return False
        return number is not None and 0 < bound <= number - bool(re.fullmatch(_STRICT, op))

    removed = set()
    retained = set()
    kept_specs = []
    for spec in specs:
        if covered(spec.key, spec.op, spec.value):
            removed.add(spec.key)
        else:
            retained.add(spec.key)
            kept_specs.append(spec)

    def keep(note: str) -> bool:
        m = _ARTIFACT.fullmatch(_plain(note.strip()).lower())
        if m and covered(*m.groups()):
            removed.add(m["key"])
            return False
        if match := re.match(r"([a-z_]+)\s*[<>=≤≥]", note.lower()):
            retained.add(match[1])
        return True

    kept_notes = [s for s in notes if keep(s)]
    remaining = [s for s in unresolved if keep(s)]
    # Bare unknown-key markers accompany structured specs or serialized notes.
    return kept_specs, kept_notes, [s for s in remaining if s not in removed or s in retained]
