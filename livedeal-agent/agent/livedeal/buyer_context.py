"""Buyer-owned disclosure records. Model extraction can only create private candidates."""
from hashlib import sha256

from livedeal.models import BuyerFact, CandidateBuyerFact, ShoppingTask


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
        facts[key] = BuyerFact(**candidate.model_dump(), fact_id=key, provenance="request")
    return list(facts.values())


def task_facts(task: ShoppingTask) -> dict[str, BuyerFact]:
    facts = {f.fact_id: f for f in task.buyer_facts}
    # Compatibility projection also works for pre-V3 checkpoint deserialization.
    if task.shared_household_size is not None and "household_size" not in facts:
        text = f"Nhà mình có {task.shared_household_size} người ạ."
        facts["household_size"] = buyer_statement(text).model_copy(update={"fact_id": "household_size", "provenance": "legacy"})
    return facts
