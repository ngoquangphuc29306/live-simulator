"""LLM Gateway (LangChain ChatOpenAI with structured output) and user request parsing (spec 8.1, 8.7)."""
import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from livedeal.models import SpecConstraint, Wire

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

CATEGORIES: tuple[str, ...] = (
    "noi_chien_khong_dau",
    "am_sieu_toc",
    "tai_nghe",
    "may_xay",
)

KNOWN_SPEC_KEYS: frozenset[str] = frozenset({
    "capacity_liter",
    "warranty_months",
    "power_w",
    "color",
    "size",
    "storage_gb",
    "weight_kg",
})

PARSE_REQUEST_PROMPT_ID = "parse_request_v1"

PARSE_REQUEST_SYSTEM = f"""Bạn là bộ phân tích yêu cầu mua hàng livestream sang JSON có cấu trúc.
Chỉ trích xuất loại sản phẩm, tên truy vấn, thông số cứng (hard specs) và ưu tiên mềm (soft).
KHÔNG trích giá tối đa, số lượng hay link (người dùng đã nhập ở form riêng).

Quy tắc:
- category PHẢI thuộc danh sách cố định: {", ".join(CATEGORIES)}. Nếu yêu cầu không thuộc danh sách này, đặt category là chuỗi mô tả ngắn và thêm câu hỏi vào clarifications.
- Các từ chỉ điều kiện bắt buộc ("ít nhất", "tối thiểu", "phải", "trên", "dưới", "không quá", "đúng") → đưa vào specs.
- Các từ chỉ ưu tiên ("ưu tiên", "nếu được", "càng tốt", "thích") → đưa vào soft.
- Chuẩn hoá key thông số vào danh sách: {", ".join(sorted(KNOWN_SPEC_KEYS))}:
  * dung tích (lít) → capacity_liter
  * bảo hành (tháng) → warranty_months
  * công suất (W) → power_w
  * màu sắc → color
  * kích cỡ / size → size
  * bộ nhớ (GB) → storage_gb
  * khối lượng (kg) → weight_kg
- Toán tử op hợp lệ: ">=", "<=", ">", "<", "==", "in".
- Nếu yêu cầu mơ hồ hoặc có thông số lạ không chuẩn hoá được, thêm câu làm rõ tiếng Việt vào clarifications."""


class LlmProtocol(Protocol):
    async def json(self, prompt_id: str, system: str, user: str, schema: type[T]) -> T | None: ...


class RequestDraft(Wire):
    product_query: str = ""
    category: str = ""
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)


class _RawRequestDraft(BaseModel):
    product_query: str = ""
    category: str = ""
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)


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

    async def json(self, prompt_id: str, system: str, user: str, schema: type[T]) -> T | None:
        runnable, includes_raw = self._build_runnable(schema)
        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        started = time.monotonic()
        tokens: dict[str, int] | None = None

        for attempt in range(2):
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


# Money expressions in Vietnamese user text (must have an explicit currency/magnitude unit).
_MONEY_MILLION_SHORTHAND = re.compile(
    r"(?<!\d)(\d+)\s*(?:triệu|trieu|tr)\s*(\d{1,3})(?![\d.,a-zA-ZÀ-ỹ])",
    re.IGNORECASE,
)
_MONEY_UNIT = re.compile(
    r"(?<!\d)(\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?)\s*(triệu|trieu|tr|nghìn|nghin|ngàn|ngan|k|vnd|đồng|dong|đ)(?![a-zA-ZÀ-ỹ])",
    re.IGNORECASE,
)


def _parse_number_str(raw: str) -> float | None:
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        return float(re.sub(r"[.,]", "", raw))
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def extract_money_amounts_vnd(text: str) -> list[int]:
    """Extracts explicit VND money amounts from free text (ignoring non-money units like L, kg, W, kW)."""
    amounts: list[int] = []
    consumed: list[tuple[int, int]] = []

    for m in _MONEY_MILLION_SHORTHAND.finditer(text):
        whole = int(m.group(1))
        frac_str = m.group(2)
        if len(frac_str) == 1:
            frac_vnd = int(frac_str) * 100_000
        elif len(frac_str) == 2:
            frac_vnd = int(frac_str) * 10_000
        else:
            frac_vnd = int(frac_str) * 1_000
        amounts.append(whole * 1_000_000 + frac_vnd)
        consumed.append(m.span())

    for m in _MONEY_UNIT.finditer(text):
        start, end = m.span()
        if any(s <= start < e or s < end <= e for s, e in consumed):
            continue
        val = _parse_number_str(m.group(1))
        if val is None:
            continue
        unit = m.group(2).lower()
        if unit in ("triệu", "trieu", "tr"):
            amounts.append(int(round(val * 1_000_000)))
        elif unit in ("nghìn", "nghin", "ngàn", "ngan", "k"):
            amounts.append(int(round(val * 1_000)))
        else:  # vnd, đồng, dong, đ
            amounts.append(int(round(val)))
    return amounts


async def parse_request(llm: LlmProtocol, text: str, max_total_vnd: int) -> RequestDraft:
    """Parses natural-language buyer request into a validated RequestDraft with clarifications."""
    parsed = await llm.json(
        PARSE_REQUEST_PROMPT_ID,
        PARSE_REQUEST_SYSTEM,
        text,
        _RawRequestDraft,
    )
    if parsed is None:
        return RequestDraft(
            clarifications=["Không thể phân tích yêu cầu lúc này, vui lòng nhập lại rõ ràng hơn."]
        )

    clarifications = list(parsed.clarifications)
    category = parsed.category.strip()
    if category not in CATEGORIES:
        clarifications.append(
            f"Danh mục '{category or 'chưa rõ'}' không thuộc danh sách hỗ trợ ({', '.join(CATEGORIES)})."
        )
        category = ""

    valid_specs: list[SpecConstraint] = []
    for spec in parsed.specs:
        if spec.key in KNOWN_SPEC_KEYS:
            valid_specs.append(spec)
        else:
            clarifications.append(f"Thông số '{spec.key}' chưa nằm trong danh sách hỗ trợ, vui lòng làm rõ.")

    valid_soft: list[SpecConstraint] = []
    for spec in parsed.soft:
        if spec.key in KNOWN_SPEC_KEYS:
            valid_soft.append(spec)
        else:
            clarifications.append(f"Ưu tiên '{spec.key}' chưa nằm trong danh sách hỗ trợ, vui lòng làm rõ.")

    for mentioned in extract_money_amounts_vnd(text):
        if mentioned != max_total_vnd:
            clarifications.append(
                f"Trong yêu cầu có nhắc số tiền {mentioned:,}đ khác với giá tối đa {max_total_vnd:,}đ trên form."
            )
            break

    return RequestDraft(
        product_query=parsed.product_query.strip(),
        category=category,
        specs=valid_specs,
        soft=valid_soft,
        clarifications=clarifications,
    )


PARSE_FLEXIBLE_PROMPT_ID = "parse_flexible_request_v1"

PARSE_FLEXIBLE_SYSTEM = f"""Bạn phân tích yêu cầu mua hàng livestream tự nhiên sang JSON có cấu trúc.
Không giới hạn 4 danh mục cũ — chấp nhận mọi loại sản phẩm người dùng muốn mua.

Quy tắc:
- product_query: tên hoặc cụm từ mô tả sản phẩm chính (ngắn gọn, giữ nguyên mã model nếu có, vd "nồi chiên AF-500", "son môi", "áo khoác gió").
- category: nếu thuộc một trong ({", ".join(CATEGORIES)}) thì dùng đúng slug đó; nếu là loại sản phẩm khác thì đặt null hoặc slug không dấu ngắn gọn (vd "my_pham", "thoi_trang"), KHÔNG từ chối.
- specs: điều kiện bắt buộc chuẩn hoá theo các key {", ".join(sorted(KNOWN_SPEC_KEYS))} với op thuộc ">=", "<=", ">", "<", "==", "in".
- soft: điều kiện ưu tiên ("ưu tiên", "nếu có", "thích").
- custom_notes: các yêu cầu phụ nằm ngoài danh sách key chuẩn (vd "chống dính", "chính hãng").
- quantity: số lượng nếu người dùng nêu rõ (mặc định None).
- max_total_vnd: ngân sách tối đa theo số nguyên VND nếu người dùng nhắc giá (vd "dưới 1,5 triệu" -> 1500000), nếu không nhắc đặt None."""


class FlexibleRequestDraft(Wire):
    product_query: str = ""
    category: str | None = None
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    custom_notes: list[str] = Field(default_factory=list)
    max_total_vnd: int | None = None
    quantity: int | None = None


class _RawFlexibleDraft(BaseModel):
    product_query: str = ""
    category: str | None = None
    specs: list[SpecConstraint] = Field(default_factory=list)
    soft: list[SpecConstraint] = Field(default_factory=list)
    custom_notes: list[str] = Field(default_factory=list)
    max_total_vnd: int | None = None
    quantity: int | None = None


async def parse_request_flexible(
    llm: LlmProtocol | None,
    text: str,
    max_total_vnd: int | None = None,
) -> FlexibleRequestDraft:
    """Open-category request parser for the conversational chatbot (never blocks on fixed 4 categories)."""
    extracted_money = extract_money_amounts_vnd(text)
    fallback_budget = max_total_vnd if max_total_vnd is not None else (extracted_money[0] if extracted_money else None)

    if llm is None:
        return FlexibleRequestDraft(product_query=text.strip(), max_total_vnd=fallback_budget)

    parsed = await llm.json(
        PARSE_FLEXIBLE_PROMPT_ID,
        PARSE_FLEXIBLE_SYSTEM,
        text,
        _RawFlexibleDraft,
    )
    if parsed is None:
        return FlexibleRequestDraft(product_query=text.strip(), max_total_vnd=fallback_budget)

    valid_specs: list[SpecConstraint] = []
    custom_notes = list(parsed.custom_notes)
    for spec in parsed.specs:
        if spec.key in KNOWN_SPEC_KEYS:
            valid_specs.append(spec)
        else:
            custom_notes.append(f"{spec.key} {spec.op} {spec.value}")

    valid_soft = [s for s in parsed.soft if s.key in KNOWN_SPEC_KEYS]
    category = (parsed.category or "").strip() or None
    budget = max_total_vnd if max_total_vnd is not None else (
        extracted_money[0] if extracted_money else (parsed.max_total_vnd if (parsed.max_total_vnd or 0) > 0 else None)
    )
    qty = parsed.quantity if parsed.quantity and parsed.quantity >= 1 else None

    return FlexibleRequestDraft(
        product_query=parsed.product_query.strip() or text.strip(),
        category=category,
        specs=valid_specs,
        soft=valid_soft,
        custom_notes=custom_notes,
        max_total_vnd=budget,
        quantity=qty,
    )
