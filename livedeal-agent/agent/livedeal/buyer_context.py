"""Ground private candidates in buyer messages and authorize minimal quotes at mission start."""
from hashlib import sha256
import re

from livedeal.models import BuyerFact, CandidateBuyerFact, ShoppingTask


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


def task_facts(task: ShoppingTask) -> dict[str, BuyerFact]:
    facts = {f.fact_id: f for f in task.buyer_facts}
    # Compatibility projection also works for pre-V3 checkpoint deserialization.
    if task.shared_household_size is not None and "household_size" not in facts:
        text = f"Nhà mình có {task.shared_household_size} người ạ."
        facts["household_size"] = buyer_statement(text).model_copy(update={"fact_id": "household_size", "provenance": "legacy"})
    return facts
