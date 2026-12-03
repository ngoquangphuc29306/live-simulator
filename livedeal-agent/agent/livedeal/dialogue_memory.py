"""Small checkpoint projections for conversational goals; transaction state is independent."""
from datetime import datetime
import re

from livedeal.buyer_context import task_facts
from livedeal.models import ShoppingTask

# Keep credentials, contact information, monetary limits and links outside the public context.
_SENSITIVE = re.compile(r"[@:/\\]|(?:\d[ .-]?){8,}|\b(?:token|password|api[_ -]?key|bearer|mật khẩu|ngân sách|triệu|nghìn|vnd|đồng)\b|\d\s*(?:k|tr|đ)\b", re.I)


def public_facts(state: dict) -> dict[str, str]:
    task: ShoppingTask = state["task"]
    values = {key: fact.public_text for key, fact in task_facts(task).items() if fact.public_text}
    return {key: text for key, text in values.items()
            if len(text) <= 150 and not _SENSITIVE.search(text) and str(task.hard.max_total_vnd) not in text}


def pending_requests(state: dict, now: datetime) -> list[dict]:
    """Read V2 checkpoints through a compatibility projection until the first V3 turn."""
    rows = state.get("seller_requests")
    if rows is None:
        history = state.get("speech_log") or []
        turn = history[-1] if history else {}
        if (not turn.get("seller_question") or turn.get("turn_state") != "complete" or
                turn.get("addressee") != "agent" or "question_back" not in turn.get("intents", [])):
            return []
        products = turn.get("referenced_products") or [turn.get("pinned_live_product_id")]
        rows = [{"id": turn["speech_id"], "speech_id": turn["speech_id"], "at": turn["ended_at"],
                 "quote": turn["seller_question"], "meaning": turn["seller_question"], "fact_ids": [turn.get("requested_buyer_info")],
                 "product": products[0] if len(products) == 1 else None}]
    world = state["world"]
    task = state["task"]
    answered = {c["reference"] for c in state.get("agent_comments", []) if c["kind"] == "answer_seller"}
    previous = state.get("last_seller_reply") or {}
    answered.add(previous.get("request_id", previous.get("speech_id")))
    result = []
    for row in rows:
        epoch = (state.get("speech_applied") or {}).get("epoch")
        if epoch and row.get("epoch") and epoch != row["epoch"]:
            continue
        at = datetime.fromisoformat(row["at"])
        lp = row["product"]
        if row["id"] in answered or any(q.reply_to_speech_id == row["speech_id"] for q in state.get("questions", [])):
            continue
        if not 0 <= (now - at).total_seconds() <= task.limits.reply_timeout_s:
            continue
        if lp not in world.cart or lp not in (world.pinned, task.product.target_live_product_id, *(state.get("allowed_unpinned_ids") or [])):
            continue
        if any(changed > at for changed, _ in world.pinned_history):
            continue
        result.append(row)
    return result


def outgoing(state: dict, kind: str, product: str | None, reference: str, text: str, at: datetime, comment_id: str | None) -> list[dict]:
    return [*state.get("agent_comments", []), {"kind": kind, "product": product, "reference": reference,
            "text": text, "at": at.isoformat(), "comment_id": comment_id}][-32:]


def permitted_clauses(state: dict, row: dict) -> dict[str, str]:
    public = public_facts(state)
    ids = row["fact_ids"]
    uncertain = set(row.get("uncertain_fact_ids", []))
    return {key: public[key] for key in ids if key in public and key not in uncertain}


def render_disclosure(clauses: dict[str, str], selected: list[str], proposed_text: str | None) -> str | None:
    """The planner can order approved clauses. Its wording must equal their actual text."""
    ids = selected or list(clauses)
    if not ids or any(key not in clauses for key in ids):
        return None
    texts = list(dict.fromkeys(clauses[key].strip() for key in dict.fromkeys(ids)))
    # Overlapping quotes ("để đi làm", "đi làm") are said once.
    texts = [t for t in texts if not any(t != other and t.casefold() in other.casefold() for other in texts)]
    grounded = " ".join(texts)
    if len(grounded) > 150:
        return None
    # Bound the model's composition to buyer-approved clauses and non-disclosing courtesy text.
    if proposed_text and len(proposed_text) <= 150:
        allowed = {lead + grounded + tail for lead in ("", "Dạ, ", "Vâng, ")
                   for tail in ("", " Cảm ơn shop.")}
        if proposed_text.strip() in allowed:
            return proposed_text.strip()
    return grounded


def questions_remaining(state: dict) -> int:
    """Verified progress can unlock extra attempts within the separately delegated ceiling."""
    task = state["task"]
    limits = task.limits
    questions = state.get("questions") or []
    spent = len(questions) + state.get("open_question_count", 0)
    ceiling = limits.max_mission_questions
    if ceiling is None:
        return max(0, limits.max_questions - spent)
    verified = {(q.live_product_id, key) for q in questions for key in (q.attributes or [q.attribute])
                if ((state.get("evaluations") or {}).get(q.live_product_id) or {}).get("specs", {}).get(key) == "PASS"}
    return max(0, min(ceiling, limits.max_questions + len(verified)) - spent)


def inquiry_objectives(state: dict, product_id: str, now: datetime) -> dict[str, str]:
    """Public anchors for new information gaps. Private requirement text stays in the task."""
    if product_id not in state["world"].cart:
        return {}
    objectives = public_facts(state)
    for row in pending_requests(state, now):
        if row["product"] == product_id:
            objectives[row["id"]] = row["quote"]
    ev = (state.get("evaluations") or {}).get(product_id) or {}
    for key in ev.get("missing", []):
        objectives[f"spec:{key}"] = key
    if state["task"].unresolved_requirements:
        objectives[f"product:{product_id}"] = state["world"].cart[product_id].name
    return objectives
