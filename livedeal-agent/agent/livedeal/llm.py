"""LLM Gateway (LangChain ChatOpenAI with structured output) and user request parsing (spec 8.1, 8.7)."""
import asyncio
from datetime import UTC, datetime
import inspect
import logging
import time
from collections.abc import Callable
from typing import Any, Literal, Protocol, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from livedeal.money import clean_price_artifacts, extract_money_amounts_vnd, parse_price_bounds, price_limits
from livedeal.config import Settings
from livedeal.attribute_registry import ATTRIBUTES, KNOWN_SPEC_KEYS
from livedeal.buyer_context import grounded_candidates, product_requirements, spec_grounded
from livedeal.models import BuyerFact, CandidateBuyerFact, SpecConstraint, Wire

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

PARSE_REQUEST_PROMPT_ID = "parse_request_v1"
PARSE_FLEXIBLE_PROMPT_ID = "parse_flexible_request_v1"

_SPEC_GUIDE = "Thông số được hỗ trợ:\n" + "\n".join(
    f"* {d.label} → {key} ({d.value_type}, {d.unit or 'catalog'})" for key, d in ATTRIBUTES.items()
) + '\nToán tử hợp lệ: ">=", "<=", ">", "<", "==", "in".'


_REQUIREMENT_RULE = (
    "unresolved_requirements chỉ chứa thuộc tính bắt buộc của chính sản phẩm mà người mua nói rõ. "
    "KHÔNG đưa vào: mục đích sử dụng thông thường (vd \"để đi làm\", ghi vào buyer_facts), cách thanh toán, "
    "chế độ tự đặt hay hỏi trước, quyền trao đổi với người bán, giá hay ngân sách, tên sản phẩm đã có trong query. "
    "Chỉ đặt specs khi chính tin nhắn này nêu cả thông số lẫn giá trị; không suy ra từ loại sản phẩm, bản nháp cũ hay hồ sơ."
)


def _format_categories_hint(available_categories: list[Any] | None) -> str:
    """Builds a dynamic category hint line from live platform DB categories (never hardcoded)."""
    if not available_categories:
        return (
            "- category: đặt slug ngắn không dấu, phân cách từ bằng dấu gạch dưới (vd từ tên sản phẩm người mua nêu), "
            "hoặc null nếu chưa rõ. Chấp nhận mọi loại sản phẩm, KHÔNG từ chối yêu cầu vì danh mục."
        )
    entries: list[str] = []
    seen: set[str] = set()
    for item in available_categories[:40]:
        if isinstance(item, str):
            label = item.strip()
            key = label.lower()
            if label and key not in seen:
                seen.add(key)
                entries.append(label)
        else:
            slug = str(getattr(item, "slug", "") or "").strip()
            name = str(getattr(item, "name", "") or "").strip()
            token = f"{slug} ({name})" if slug and name and slug.lower() != name.lower() else (slug or name)
            key = (slug or name).lower()
            if token and key not in seen:
                seen.add(key)
                entries.append(token)
    if not entries:
        return (
            "- category: đặt slug ngắn không dấu mô tả loại sản phẩm, hoặc null nếu chưa rõ. "
            "Chấp nhận mọi loại sản phẩm."
        )
    return (
        f"- Danh mục hiện có trên sàn (từ DB nền tảng): {', '.join(entries)}.\n"
        "- category: nếu sản phẩm khớp một danh mục trên sàn thì dùng đúng slug/tên đó; "
        "nếu người mua tìm món ngoài danh sách trên thì đặt slug ngắn gọn hoặc null — TUYỆT ĐỐI KHÔNG từ chối yêu cầu."
    )


def _build_parse_system(available_categories: list[Any] | None, *, include_budget_and_qty: bool) -> str:
    cat_rule = _format_categories_hint(available_categories) + (
        "\nTrích buyer_facts về hoàn cảnh hoặc nhu cầu, có quote nguyên văn từ yêu cầu. "
        "Phân biệt explicit với inferred. Không đưa giá, tài khoản, liên hệ hay địa chỉ vào fact. "
        "Đánh dấu shopping_context cho cụm nguyên văn ngắn về cách dùng, sở thích hoặc yêu cầu mua sắm "
        "không nhạy cảm mà người mua nói rõ. Giữ từ phủ định. Không chép toàn bộ yêu cầu. "
        "Đưa điều kiện bắt buộc chưa thể kiểm tra bằng spec chuẩn vào unresolved_requirements. "
        + _REQUIREMENT_RULE
    )
    cat_rule += (
        "\nproduct_objectives: liệt kê từng loại sản phẩm người mua muốn mua đồng thời trong nhiệm vụ này. "
        "Nhiều chiếc cùng loại, các mẫu thay thế (chọn một trong nhiều), phụ kiện chỉ nhắc để mô tả "
        "và bộ sản phẩm bán chung đều là một mục tiêu. Chỉ tách các món được yêu cầu mua riêng."
        "\nGiá và ngân sách do code xử lý. Không ghi điều kiện giá trần vào specs, soft, "
        "custom_notes hay unresolved_requirements."
    )
    if include_budget_and_qty:
        return (
            "Bạn là bộ phân tích yêu cầu mua hàng livestream sang JSON có cấu trúc.\n"
            "Chấp nhận mọi loại sản phẩm người dùng muốn mua.\n\n"
            "Quy tắc:\n"
            "- product_query: tên hoặc cụm từ mô tả sản phẩm chính (ngắn gọn, giữ nguyên mã model nếu có).\n"
            f"{cat_rule}\n"
            "- specs: điều kiện bắt buộc (\"ít nhất\", \"tối thiểu\", \"phải\", \"trên\", \"dưới\", \"không quá\", \"đúng\").\n"
            "- soft: điều kiện ưu tiên (\"ưu tiên\", \"nếu được\", \"càng tốt\", \"thích\").\n"
            f"{_SPEC_GUIDE}\n"
            "- custom_notes: các yêu cầu phụ nằm ngoài danh sách key chuẩn (vd \"chống dính\", \"chính hãng\").\n"
            "- quantity: số lượng nếu người dùng nêu rõ (mặc định null).\n"
            "- max_total_vnd: ngân sách tối đa theo số nguyên VND nếu người dùng nhắc giá, nếu không nhắc đặt null."
        )
    return (
        "Bạn là bộ phân tích yêu cầu mua hàng livestream sang JSON có cấu trúc.\n"
        "Chỉ trích xuất loại sản phẩm, tên truy vấn, thông số cứng (specs) và ưu tiên mềm (soft).\n"
        "KHÔNG trích giá tối đa, số lượng hay link (người dùng đã nhập ở form riêng).\n\n"
        "Quy tắc:\n"
        "- product_query: tên hoặc cụm từ mô tả sản phẩm chính (ngắn gọn, giữ nguyên mã model nếu có).\n"
        f"{cat_rule}\n"
        "- specs: các từ chỉ điều kiện bắt buộc (\"ít nhất\", \"tối thiểu\", \"phải\", \"trên\", \"dưới\", \"không quá\", \"đúng\").\n"
        "- soft: các từ chỉ ưu tiên (\"ưu tiên\", \"nếu được\", \"càng tốt\", \"thích\").\n"
        f"{_SPEC_GUIDE}\n"
        "- Nếu yêu cầu mơ hồ hoặc có thông số lạ không chuẩn hoá được, thêm câu làm rõ tiếng Việt vào clarifications."
    )


class LlmProtocol(Protocol):
    async def json(self, prompt_id: str, system: str, user: str, schema: type[T]) -> T | None: ...


class RequestDraft(Wire):
    buyer_facts: list[BuyerFact] = Field(default_factory=list, max_length=16)
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=16)
    product_query: str = ""
    category: str = ""
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)


class FlexibleRequestDraft(Wire):
    product_objectives: list[str] = Field(default_factory=list)
    buyer_facts: list[BuyerFact] = Field(default_factory=list, max_length=16)
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=16)
    product_query: str = ""
    category: str | None = None
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    custom_notes: list[str] = Field(default_factory=list)
    max_total_vnd: int | None = None
    quantity: int | None = None


class _RawParsedRequest(BaseModel):
    product_objectives: list[str] = Field(default_factory=list, description=(
        "One entry per independently requested purchase. Put all alternatives for one purchase "
        "together in ONE string. Two entries mean the buyer intends to buy BOTH."
    ))
    buyer_facts: list[CandidateBuyerFact] = Field(default_factory=list, max_length=16)
    unresolved_requirements: list[str] = Field(default_factory=list, max_length=16)
    product_query: str = ""
    category: str | None = None
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)
    custom_notes: list[str] = Field(default_factory=list)
    max_total_vnd: int | None = None
    quantity: int | None = None


def make_chat_model(api_key: str, model: str = "gpt-5.4-mini") -> BaseChatModel:
    return ChatOpenAI(api_key=api_key, model=model, temperature=0, timeout=20.0, max_retries=0)


class LlmGateway:
    """Thin wrapper over BaseChatModel.with_structured_output with timeout, 1 retry, and trace info.

    Call counting and max_llm_calls enforcement live in LangGraph state, not here.
    """

    def __init__(
        self,
        chat_model: BaseChatModel,
        *,
        timeout_s: float = 20.0,
        trace_cb: Callable[[dict[str, Any]], Any] | None = None,
    ):
        self.chat_model = chat_model
        self.timeout_s = timeout_s
        self.trace_cb = trace_cb
        self.last_trace: dict[str, Any] | None = None

    def _build_runnable(self, schema: type[T]):
        try:
            return self.chat_model.with_structured_output(schema, include_raw=True), True
        except TypeError:
            return self.chat_model.with_structured_output(schema), False

    def _emit_trace(self, entry: dict[str, Any]) -> None:
        self.last_trace = entry
        if self.trace_cb is not None:
            self.trace_cb(entry)

    async def json(
        self,
        prompt_id: str,
        system: str,
        user: str,
        schema: type[T],
        *,
        before_request: Callable[[], bool] | None = None,
    ) -> T | None:
        runnable, includes_raw = self._build_runnable(schema)
        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        started = time.monotonic()
        tokens: dict[str, int] | None = None

        for attempt in range(2):
            if before_request is not None and not before_request():
                log.info("LLM call %s attempt %d skipped: budget/cap exhausted", prompt_id, attempt + 1)
                break
            try:
                result = await asyncio.wait_for(runnable.ainvoke(messages), timeout=self.timeout_s)
            except (TimeoutError, Exception) as exc:
                log.warning("LLM call %s attempt %d failed: %s", prompt_id, attempt + 1, exc)
                continue

            parsed: Any
            if includes_raw and isinstance(result, dict) and "parsed" in result:
                raw = result.get("raw")
                usage = getattr(raw, "usage_metadata", None) if raw is not None else None
                if isinstance(usage, dict):
                    tokens = {k: int(v) for k, v in usage.items() if isinstance(v, (int, float))}
                if result.get("parsing_error") is not None:
                    log.warning("LLM call %s schema parse error on attempt %d", prompt_id, attempt + 1)
                    continue
                parsed = result.get("parsed")
            else:
                parsed = result

            if isinstance(parsed, schema):
                latency_ms = int((time.monotonic() - started) * 1000)
                self._emit_trace({"prompt_id": prompt_id, "tokens": tokens, "latency_ms": latency_ms, "ok": True})
                return parsed
            if isinstance(parsed, dict):
                try:
                    validated = schema.model_validate(parsed)
                    latency_ms = int((time.monotonic() - started) * 1000)
                    self._emit_trace({"prompt_id": prompt_id, "tokens": tokens, "latency_ms": latency_ms, "ok": True})
                    return validated
                except Exception:
                    log.warning("LLM call %s returned invalid dict on attempt %d", prompt_id, attempt + 1)

        latency_ms = int((time.monotonic() - started) * 1000)
        self._emit_trace({"prompt_id": prompt_id, "tokens": tokens, "latency_ms": latency_ms, "ok": False})
        return None


async def _parse_request_core(
    llm: LlmProtocol | None,
    text: str,
    *,
    prompt_id: str,
    available_categories: list[Any] | None = None,
    include_budget_and_qty: bool = False,
) -> _RawParsedRequest | None:
    """Single shared buyer-request parser backed by dynamic platform categories."""
    if llm is None:
        return None
    system = _build_parse_system(available_categories, include_budget_and_qty=include_budget_and_qty)
    return await llm.json(prompt_id, system, text, _RawParsedRequest)


def _product_objectives(parsed: _RawParsedRequest) -> list[str]:
    unique: dict[str, str] = {}
    for label in parsed.product_objectives:
        label = " ".join(label.split())
        if label:
            unique.setdefault(label.casefold(), label)
    return list(unique.values())


async def parse_request(
    llm: LlmProtocol,
    text: str,
    max_total_vnd: int,
    *,
    available_categories: list[Any] | None = None,
) -> RequestDraft:
    """Parses natural-language buyer request into a validated RequestDraft without hardcoding product categories."""
    parsed = await _parse_request_core(
        llm,
        text,
        prompt_id=PARSE_REQUEST_PROMPT_ID,
        available_categories=available_categories,
        include_budget_and_qty=False,
    )
    if parsed is None:
        return RequestDraft(
            clarifications=["Không thể phân tích yêu cầu lúc này, vui lòng nhập lại rõ ràng hơn."]
        )

    clarifications = list(parsed.clarifications)
    category = (parsed.category or "").strip()
    if not available_categories:
        category = category.replace("-", "_")

    objectives = _product_objectives(parsed)
    if len(objectives) > 1:
        clarifications.append("Bạn muốn săn món nào trước: " + ", ".join(objectives) + "?")
    bounds = parse_price_bounds(text)
    clarifications.extend(bounds.clarifications)
    parsed.specs, parsed.custom_notes, parsed.unresolved_requirements = clean_price_artifacts(
        parsed.specs, parsed.custom_notes, parsed.unresolved_requirements, min(max_total_vnd, bounds.total or max_total_vnd), bounds.unit)
    valid_specs: list[SpecConstraint] = []
    for spec in parsed.specs:
        if spec.key in KNOWN_SPEC_KEYS:
            if spec_grounded(spec, text):
                valid_specs.append(spec)
        else:
            clarifications.append(f"Thông số '{spec.key}' chưa nằm trong danh sách hỗ trợ, vui lòng làm rõ.")

    valid_soft: list[SpecConstraint] = []
    for spec in parsed.soft:
        if spec.key in KNOWN_SPEC_KEYS:
            valid_soft.append(spec)
        else:
            clarifications.append(f"Ưu tiên '{spec.key}' chưa nằm trong danh sách hỗ trợ, vui lòng làm rõ.")

    if bounds.nominal_total is not None and bounds.nominal_total != max_total_vnd:
        clarifications.append(
            f"Trong yêu cầu có nhắc số tiền {bounds.nominal_total:,}đ khác với giá tối đa {max_total_vnd:,}đ trên form."
        )

    return RequestDraft(
        buyer_facts=grounded_candidates(text, parsed.buyer_facts),
        unresolved_requirements=list(dict.fromkeys([*bounds.clarifications, *product_requirements(
            [*parsed.unresolved_requirements, *parsed.custom_notes,
             *(f"{s.key} {s.op} {s.value}" for s in parsed.specs if s.key not in KNOWN_SPEC_KEYS)],
            text, parsed.product_query)])),
        product_query=parsed.product_query.strip(),
        category=category,
        specs=valid_specs,
        soft=valid_soft,
        clarifications=clarifications,
    )


async def parse_request_flexible(
    llm: LlmProtocol | None,
    text: str,
    max_total_vnd: int | None = None,
    *,
    available_categories: list[Any] | None = None,
) -> FlexibleRequestDraft:
    """Flexible buyer-request view over the unified parser (accepts any product category, extracts budget & quantity)."""
    bounds = parse_price_bounds(text)
    budget = bounds.nominal_total if bounds.nominal_total is not None else max_total_vnd

    parsed = await _parse_request_core(
        llm,
        text,
        prompt_id=PARSE_FLEXIBLE_PROMPT_ID,
        available_categories=available_categories,
        include_budget_and_qty=True,
    )
    if parsed is None:
        return FlexibleRequestDraft(product_query=text.strip(), max_total_vnd=budget,
                                    unresolved_requirements=bounds.clarifications)

    parsed.specs, parsed.custom_notes, parsed.unresolved_requirements = clean_price_artifacts(
        parsed.specs, parsed.custom_notes, parsed.unresolved_requirements, bounds.total, bounds.unit)
    valid_specs: list[SpecConstraint] = []
    custom_notes = product_requirements(list(parsed.custom_notes), text, parsed.product_query)
    for spec in parsed.specs:
        if spec.key in KNOWN_SPEC_KEYS:
            if spec_grounded(spec, text):
                valid_specs.append(spec)
        else:
            custom_notes.append(f"{spec.key} {spec.op} {spec.value}")

    valid_soft = [s for s in parsed.soft if s.key in KNOWN_SPEC_KEYS]
    category = (parsed.category or "").strip() or None
    if category and not available_categories:
        category = category.replace("-", "_")
    qty = parsed.quantity if parsed.quantity and parsed.quantity >= 1 else None

    return FlexibleRequestDraft(
        product_objectives=_product_objectives(parsed),
        buyer_facts=grounded_candidates(text, parsed.buyer_facts),
        unresolved_requirements=[*bounds.clarifications, *product_requirements(
            parsed.unresolved_requirements, text, parsed.product_query)],
        product_query=parsed.product_query.strip() or text.strip(),
        category=category,
        specs=valid_specs,
        soft=valid_soft,
        custom_notes=custom_notes,
        max_total_vnd=budget,
        quantity=qty,
    )


# ---- Token-bucket LLM budget with P0 reserve for corrections (Spec 4.10) ----

BudgetClass = Literal["P0", "P1", "P2"]


def new_budget(
    settings: Settings | None = None,
    *,
    shadow: bool = False,
    now: datetime | None = None,
    capacity: int | None = None,
    refill_per_min: float | None = None,
    reserve_p0: int | None = None,
) -> dict[str, Any]:
    """Creates a plain-dict LLM token bucket safe for checkpoint serialization."""
    cfg = settings or Settings()
    ts = (now or datetime.now(UTC)).isoformat()
    if shadow:
        cap = int(cfg.shadow_budget_capacity if capacity is None else capacity)
        rate = float(cfg.shadow_budget_refill_per_min if refill_per_min is None else refill_per_min)
        return {
            "tokens": float(cap),
            "capacity": cap,
            "refill_per_min": rate,
            "reserve_p0": 0,
            "updated_at": ts,
            "spent": {"P2": 0},
        }
    cap = int(cfg.llm_budget_capacity if capacity is None else capacity)
    rate = float(cfg.llm_budget_refill_per_min if refill_per_min is None else refill_per_min)
    res = int(cfg.llm_budget_reserve_p0 if reserve_p0 is None else reserve_p0)
    return {
        "tokens": float(cap),
        "capacity": cap,
        "refill_per_min": rate,
        "reserve_p0": res,
        "updated_at": ts,
        "spent": {"P0": 0, "P1": 0},
    }


def budget_refill(b: dict[str, Any], *, listening_s: float) -> dict[str, Any]:
    """Refills tokens strictly proportionally to active listening duration (never idle wall clock)."""
    if not b:
        return {}
    if listening_s <= 0:
        return {**b, "spent": dict(b.get("spent") or {})}
    capacity = float(b.get("capacity", 30))
    refill_per_min = float(b.get("refill_per_min", 0.0))
    tokens = min(capacity, float(b.get("tokens", 0.0)) + (listening_s / 60.0) * refill_per_min)
    return {
        **b,
        "tokens": round(tokens, 6),
        "spent": dict(b.get("spent") or {}),
    }


def budget_allows(b: dict[str, Any], cls: BudgetClass) -> bool:
    """P0/P2 may spend down to 0; P1 stops once tokens reach reserve_p0."""
    if not b:
        return True
    tokens = float(b.get("tokens", 0.0))
    if cls == "P1":
        reserve = float(b.get("reserve_p0", 0.0))
        return tokens > reserve and tokens >= 1.0
    return tokens >= 1.0


def budget_spend(b: dict[str, Any], cls: BudgetClass) -> dict[str, Any]:
    """Deducts one token and increments class spend counter without mutating the input dict."""
    if not b:
        return {}
    tokens = max(0.0, float(b.get("tokens", 0.0)) - 1.0)
    spent = dict(b.get("spent") or {})
    spent[cls] = int(spent.get(cls, 0)) + 1
    return {
        **b,
        "tokens": round(tokens, 6),
        "spent": spent,
    }


class LlmCallMeter:
    """Per-request cap and token-bucket gate checked and charged BEFORE every model invocation (including retries)."""

    def __init__(
        self,
        *,
        llm_calls: int,
        max_llm_calls: int,
        turn_llm_calls: int,
        max_turn_calls: int,
        budget: dict[str, Any] | None = None,
        budget_cls: BudgetClass | None = None,
    ):
        self.llm_calls = int(llm_calls)
        self.max_llm_calls = int(max_llm_calls)
        self.turn_llm_calls = int(turn_llm_calls)
        self.max_turn_calls = int(max_turn_calls)
        self.budget: dict[str, Any] = dict(budget) if budget else {}
        self.budget_cls = budget_cls
        self.attempts = 0
        self.blocked = False

    def can_spend(self) -> bool:
        if self.llm_calls >= self.max_llm_calls:
            return False
        if self.turn_llm_calls >= self.max_turn_calls:
            return False
        if self.budget and self.budget_cls is not None and not budget_allows(self.budget, self.budget_cls):
            return False
        return True

    def try_spend(self) -> bool:
        if not self.can_spend():
            self.blocked = True
            return False
        self.llm_calls += 1
        self.turn_llm_calls += 1
        if self.budget and self.budget_cls is not None:
            self.budget = budget_spend(self.budget, self.budget_cls)
        self.attempts += 1
        return True


def _accepts_before_request(fn: Any) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    params = sig.parameters
    return "before_request" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


async def call_llm_json(
    llm: LlmProtocol,
    prompt_id: str,
    system: str,
    user: str,
    schema: type[T],
    *,
    before_request: Callable[[], bool] | None = None,
) -> T | None:
    """Invokes llm.json while gating every actual model request (including LlmGateway retries) via before_request."""
    if before_request is None:
        return await llm.json(prompt_id, system, user, schema)
    if _accepts_before_request(llm.json):
        return await llm.json(prompt_id, system, user, schema, before_request=before_request)  # type: ignore[call-arg]
    if not before_request():
        return None
    return await llm.json(prompt_id, system, user, schema)
