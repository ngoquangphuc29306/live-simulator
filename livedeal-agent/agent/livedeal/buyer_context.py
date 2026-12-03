"""Ground private candidates in buyer messages and authorize minimal quotes at mission start."""
from hashlib import sha256
import re
import unicodedata

from livedeal.attribute_registry import ATTRIBUTES
from livedeal.models import BuyerFact, CandidateBuyerFact, ShoppingTask, SpecConstraint
from livedeal.money import extract_money_amounts_vnd


PRIVATE_CONTEXT = re.compile(
    r"[@:/\\$€£₫]|(?:\d[ .(),-]?){6,}|\d[.,]\d{3}\b|\d\s*(?:k|tr|đ)\b|"
    r"\b(?:budget|afford|pay(?:ment)?|spend|salary|limit|maximum|money|dollars?|usd|vnd|"
    r"password|passcode|pin code|otp|token|secret|credential|api[_ -]?key|bearer|account|address|"
    r"phone|email|diagnos\w*|medical|allerg\w*|religio\w*|employer|my name|i live|"
    r"ngân sách|tối đa|hạn mức|thanh toán|triệu|nghìn|ngàn|đồng|mật khẩu|địa chỉ|"
    r"điện thoại|liên hệ|tài khoản|bệnh|dị ứng|tôn giáo|căn cước)\b", re.I,
)


def _shopping_fragment(request: str, candidate: CandidateBuyerFact) -> bool:
    quote = candidate.quote
    if not candidate.shopping_context or candidate.kind != "explicit" or not 1 < len(quote) <= 150:
        return False
    if (request.strip(" .!?\n") == quote.strip(" .!?\n") or PRIVATE_CONTEXT.search(quote)
            or not any(char.isalpha() for char in quote)):
        return False
    # A short substring of a password, address or negated preference can look harmless by itself.
    for match in re.finditer(re.escape(quote), request):
        if ((match.start() and request[match.start()-1].isalnum() and quote[0].isalnum())
                or (match.end() < len(request) and request[match.end()].isalnum() and quote[-1].isalnum())):
            return False
        prefix = re.split(r"[,;.!?\n]", request[:match.start()])[-1]
        if PRIVATE_CONTEXT.search(prefix) or re.search(r"\b(not|never|không|đừng)\s+$", prefix, re.I):
            return False
    return True


def fact_id(source: str, text: str) -> str:
    return "bf_" + sha256((source + "|" + text).encode()).hexdigest()[:24]


def buyer_statement(text: str) -> BuyerFact:
    text = text.strip()
    return BuyerFact(fact_id=fact_id("buyer", text), content=text, quote=text, kind="explicit",
                     provenance="buyer", public_text=text)


def grounded_candidates(request: str, candidates: list[CandidateBuyerFact]) -> list[BuyerFact]:
    facts = {}
    for candidate in candidates:
        if candidate.quote not in request:
            continue
        key = fact_id("request", candidate.kind + "|" + candidate.quote + "|" + candidate.content)
        fields = candidate.model_dump()
        fields["shopping_context"] = _shopping_fragment(request, candidate)
        facts[key] = BuyerFact(**fields, fact_id=key, provenance="request")
    return list(facts.values())


def authorize_context(task: ShoppingTask) -> None:
    if task.permissions.ask_seller:
        task.buyer_facts = [
            fact.model_copy(update={"public_text": fact.quote})
            if fact.provenance == "request" and fact.kind == "explicit" and fact.shopping_context
            and not PRIVATE_CONTEXT.search(fact.quote) else fact
            for fact in task.buyer_facts
        ]


def _words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    return re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c)))


# Things the buyer tells the agent, not properties the product must have: money is enforced by
# code, checkout mode and payment by the mission's authorization, seller dialogue by its permission.
_NOT_PRODUCT = re.compile(
    r"\b(?:thanh toan|tra tien|momo|cod|vi dien tu|chuyen khoan|dat hang|dat don|chot don|len don|"
    r"tu dong|tu dat|tu chot|tu mua|tu san|san deal|ngan sach|tong tien|tong don|phi ship|phi giao hang|"
    r"phi van chuyen|gia (?:ban|tien|toi da|duoi|tren)|price|budget|total|vnd|"
    r"trao doi voi (?:nguoi ban|shop)|hoi (?:nguoi ban|shop)|pay|payment|checkout|order)\b")
_USAGE = r"(?:de|dung de|dung cho|cho|mang|phu hop(?: de| voi| cho)?|nhu cau su dung)"
_MANDATORY = re.compile(r"\b(?:bat buoc|phai|chi mua|chi lay|nhat dinh|khong duoc|khong chap nhan|can co|"
                        r"toi thieu|it nhat|must|required|only if)\b")
# Wording an extractor adds around a requirement; it never identifies a product property by itself.
_FILLER = frozenset(
    "can xac nhan minh kiem tra san pham cu the phu hop voi mo ta yeu cau la co va cua nay do duoc mot chiec "
    "cai nguoi mua nhu khong hay giup toi ban tim mon loai dang neu du dieu kien biet lieu hoac cho thi se de "
    "dung nhu cau su".split())


def product_requirements(items: list[str], request: str, query: str = "") -> list[str]:
    """Keeps only mandatory product requirements the buyer actually stated in `request`.

    Drops payment, checkout and money instructions, restatements of the product itself, intended
    usage the buyer did not make mandatory, and anything with no word from the request.
    An empty request (no text to ground against) only applies the first two filters.
    """
    request_plain = " ".join(_words(request))
    clauses = [" ".join(_words(c)) for c in re.split(r"[.;!?\n]+", request) if c.strip()]
    identity = set(_words(query))
    kept: list[str] = []
    for item in items:
        words = _words(item)
        plain = " ".join(words)
        content = [w for w in words if w not in _FILLER]
        if (not content or _NOT_PRODUCT.search(plain) or extract_money_amounts_vnd(item)
                or set(content) <= identity):
            continue
        if not request_plain and re.search(rf"\b{_USAGE}\b", plain) and not _MANDATORY.search(plain):
            continue
        if request_plain:
            clause = max(clauses, key=lambda c: len(set(c.split()) & set(content)), default="")
            if not set(clause.split()) & set(content):
                continue
            mandatory = _MANDATORY.search(plain) or _MANDATORY.search(clause)
            usage = re.search(rf"\b{_USAGE}\b", plain) or re.search(
                rf"\b{_USAGE}\s+(?:\w+\s+)?{re.escape(content[0])}\b", request_plain)
            if usage and not mandatory:
                continue
        if item not in kept:
            kept.append(item)
    return kept


def _number_pattern(value: float) -> str:
    whole, _, fraction = f"{value:g}".partition(".")
    return rf"(?<![\d.,]){whole}(?:[.,]{fraction})?(?![\d]|[.,]\d)" if fraction else rf"(?<![\d.,]){whole}(?:[.,]0+)?(?![\d]|[.,]\d)"


def spec_grounded(spec: SpecConstraint, request: str) -> bool:
    """A hard spec counts only when the request names its attribute and its value."""
    definition = ATTRIBUTES.get(spec.key)
    if definition is None:
        return False
    words = _words(request)
    text = " ".join(words)
    raw = "".join(c for c in unicodedata.normalize("NFD", request.lower().replace("đ", "d"))
                  if not unicodedata.combining(c))
    # "dung tích bao nhiêu lít" -> "dung tich": the attribute's name without the question words.
    name = _words(definition.label)
    name = name[1:] if name[:1] == ["co"] else name
    for i, word in enumerate(name):
        if word in ("nhieu", "may", "gi", "nao"):
            name = name[:i - 1] if i and name[i - 1] == "bao" else name[:i]
            break
    named = bool(name) and f" {' '.join(name)} " in f" {text} "
    unit =" ".join(_words(definition.unit or ""))
    # "5l" for lít; two-letter units such as kg are never abbreviated ("5k" is money).
    units = "|".join(re.escape(u) for u in {unit, unit[:1] if len(unit) > 2 else unit} if u)
    values = spec.value if isinstance(spec.value, list) else [spec.value]
    if not values:
        return False
    for value in values:
        if definition.value_type == "number":
            try:
                number = float(str(value).replace(",", "."))
            except ValueError:
                return False
            pattern = _number_pattern(number)
            if not re.search(pattern, raw):
                return False
            if not (named or (units and re.search(rf"{pattern}\s*(?:{units})(?![a-z])", raw))):
                return False
        else:
            wanted = " ".join(_words(str(value)))
            if not wanted or f" {wanted} " not in f" {text} " or not named:
                return False
    return True


def task_facts(task: ShoppingTask) -> dict[str, BuyerFact]:
    facts = {f.fact_id: f for f in task.buyer_facts}
    # Compatibility projection also works for pre-V3 checkpoint deserialization.
    if task.shared_household_size is not None and "household_size" not in facts:
        text = f"Nhà mình có {task.shared_household_size} người ạ."
        facts["household_size"] = buyer_statement(text).model_copy(update={"fact_id": "household_size", "provenance": "legacy"})
    return facts
