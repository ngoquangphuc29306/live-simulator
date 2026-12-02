# Adaptive Seller Dialogue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Trạng thái:** APPROVED 02/12/2026 — triển khai theo **Build First, Test Early, Iterate Fast** (mục ngay dưới). Mục này thắng mọi chỗ khác trong plan khi mâu thuẫn.

## Chế độ triển khai: Build First (người dùng duyệt 02/12)

Nguyên văn yêu cầu của người dùng, để agent thực thi hiểu đúng ưu tiên:

> Tôi approve kiến trúc và định hướng triển khai đã thống nhất.
> Tuy nhiên, tôi muốn ưu tiên tốc độ phát triển và kiểm thử trực tiếp thay vì dành quá nhiều thời gian xây dựng benchmark trước khi implementation.
> Hãy điều chỉnh implementation plan theo hướng Build First, Test Early, Iterate Fast:
>
> * Tạm hoãn Phase 0 và việc xây dựng bộ benchmark lớn.
> * Bắt đầu triển khai trực tiếp Phase 1–5.
> * Giữ các unit tests, integration tests và regression tests cần thiết để đảm bảo chức năng, guardrails và tính an toàn.
> * Không yêu cầu thu thập 60 câu nói, xây dựng held-out dataset hoặc đo đầy đủ các evaluation metrics trước khi bắt đầu implementation.
> * Ưu tiên hoàn thành một phiên bản Adaptive Agent hoạt động end-to-end để tôi có thể kiểm thử trực tiếp trên live-simulator.
> * Cho phép bật adaptive mode trong môi trường development để trải nghiệm ngay.
> * Bổ sung logging và tracing đủ để quan sát transcript, semantic understanding, context, action selection, tool execution, rejection và replanning.
> * Giữ nguyên các ràng buộc về quyền hạn, ngân sách, evidence verification và transaction safety.
> * Chỉ sử dụng giao dịch giả lập khi kiểm thử phiên bản mới.
> * Thực hiện benchmark chính thức và đánh giá định lượng sau khi phiên bản hoạt động end-to-end và đã trải qua kiểm thử thực tế.
>
> Không cần brainstorm lại hoặc thiết kế lại kiến trúc.
> Hãy cập nhật tối thiểu implementation plan, sau đó bắt đầu triển khai ngay theo thứ tự dependency hợp lý. Ưu tiên tốc độ, sự đơn giản và khả năng hoạt động thực tế, tránh overengineering.
> Tôi muốn sớm có một Agent hoạt động được để trực tiếp kiểm thử, quan sát hành vi và cải thiện dần.

**Điều chỉnh plan theo yêu cầu trên:**

| Phần | Làm ngay | Hoãn tới sau khi chạy E2E và thử thật |
|---|---|---|
| Phase 0 | — | Task 0.1 (bộ ca, held-out, baseline) và 0.2 (thu âm) |
| Phase 1 | 1.1, 1.2, 1.3, 1.4, 1.5 (an toàn audio, có test) | 1.6 (D4); phép đo 30 phút ở phần acceptance |
| Phase 2–3 | Toàn bộ | — |
| Phase 4 | 4.1–4.5, 4.7; 4.6 chỉ `legacy` và `adaptive` | Chế độ `shadow` và `shadow_budget`; acceptance theo bộ dữ liệu |
| Phase 5 | Toàn bộ | — |
| Phase 6 | 6.3 (diễn tập rollback, là test an toàn); vài kịch bản E2E tối thiểu của 6.1 | Held-out, báo cáo chỉ số, 6.2 đo giọng thật, 6.4 cổng chuyển mặc định, 6.5 gỡ regex |

- Mọi test ghi trong Task vẫn viết (unit, integration, regression). Không có test nào cần bộ dữ liệu lớn hay LLM thật.
- `DIALOGUE_MODE` mặc định `legacy` trong code và trên production. Dev/live-simulator cục bộ đặt `DIALOGUE_MODE=adaptive` trong `.env` để thử ngay.
- Chỉ thử trên stack cục bộ (live-simulator, đơn COD giả lập). Không deploy, không push `main` (push `main` tự deploy).
- **Tracing (bắt buộc ở mọi Task đụng tới):** ghi qua `deps.trace` hiện có, đủ để đọc lại một lượt từ đầu tới cuối:

  | Event | Nội dung |
  |---|---|
  | `SPEECH` | `epoch`, `seq`, transcript, gap |
  | `DIALOGUE_CONTEXT` | context đã render (chỉ ở `adaptive`) |
  | `UNDERSTOOD` | act, act bị bác kèm lý do, lớp ưu tiên |
  | `DIALOGUE_PROPOSED` | `ProposedAction` |
  | `DIALOGUE_OUTCOME` | `ActionOutcome` |
  | `REPLANNED`, `PLAN_UNCHANGED` | lý do trigger |
  | Tool | kết quả `ask_seller` như hiện có |

  Không ghi token, địa chỉ, ngân sách vào trace.
- Commit chỉ khi người dùng bảo. Không push, PR, merge khi chưa được bảo.

**Goal:** Agent hiểu lời người bán theo ngữ cảnh nhiều lượt, tự chọn sản phẩm, thông số và cách giao tiếp trong không gian hành động do code giới hạn, và lập lại kế hoạch khi môi trường đổi hoặc hành động bị từ chối. Không làm giảm độ tin cậy của bằng chứng và luồng đặt đơn.

**Architecture:** Giữ một inbox, một worker, một lượt graph cho mỗi mục (spec 8.3). Phần mới:
- Lời nói mang `(epoch, seq)`; watermark audio gác giao dịch.
- `guard` trả `Decision` cố định hoặc `ActionSpace`. LLM (`understand_seller_turn_v1`, `plan_dialogue_v1`) đề xuất `ProposedAction` trong không gian đó. Code (`verify_understanding`, `validate_dialogue_action`, `ToolGateway`) quyết.
- Mọi từ chối thành `ActionOutcome` chung, kích hoạt replan tối đa một lần mỗi lượt.
- Planner chỉ chạy khi chữ ký không gian đổi.
- `DIALOGUE_MODE=legacy|shadow|adaptive` cho phép chuyển dần và rollback.

**Tech Stack:** Python 3.12, Pydantic v2, LangGraph (`StateGraph`, `AsyncPostgresSaver`), `langchain-openai` qua `LlmProtocol.json`, SDK `openai` (STT), `livekit`. Không thêm thư viện.

**Spec:** `docs/superpowers/specs/2026-12-02-adaptive-seller-dialogue-design.md` (bản sửa 2)

## Global Constraints

- Thư mục làm việc: `livedeal-agent/agent/`. Test: `docker compose -f livedeal-agent/docker-compose.yml up -d` rồi `uv run --directory livedeal-agent/agent pytest -q`.
- Không thêm dependency, không sửa `docs/contract/agent-api-examples.json`, không đổi schema DB.
- Chat không bao giờ là bằng chứng. Giá/voucher không bao giờ lấy từ lời nói. LLM không bao giờ tạo `Fact(status="verified")` trực tiếp. Xác nhận ngắn không bao giờ tạo fact.
- Context cho LLM hội thoại **không** chứa: `max_total_vnd`, ngưỡng thông số, giá, voucher, lời gốc người mua, chat, token, địa chỉ.
- `compose_question` chỉ nhận tên món, nhãn thông số, ≤ 2 câu người bán, `intent`. Không nhận giá trị gợi ý.
- Giữ: `max_questions` 3, mỗi thông số ≤ 2 lần, `question_cooldown_s` 30, `question_cooldown_after_answer_s` 5, `reply_timeout_s` 60, "chỉ hỏi món ghim / target / allowed_unpinned", `operationId = order:{taskId}:{attempt}`.
- Hằng số:

  | Hằng | Giá trị |
  |---|---|
  | `SEGMENT_QUEUE_MAX` | 8 |
  | `STT_TIMEOUT_S` | 10 |
  | `JOIN_GAP_S` | 2.0 |
  | `SPEECH_LOG_MAX` | 8 |
  | `SEEN_SPEECH_LIMIT` | 500 |
  | `WAIT_EXTENSION_S` | 30 |
  | `MAX_REPLANS_PER_TURN` | 1 |
  | `MAX_LLM_CALLS_PER_TURN` | 4 (gồm composer) |
  | `BACKLOG_RECHECK_S` | 1.0 |
  | `AUDIO_CATCHUP_MAX_S` | 45 |
  | `MAX_WAIT_S` | 60 |

- Trường state mới là **dict/list thuần**, đọc bằng `state.get(key, default)`. Không thêm class Pydantic vào checkpoint, không sửa `ALLOWED_MSGPACK_MODULES`.
- Prompt LLM không chứa ví dụ nào từ `tests/data/seller_dialogue_cases.yaml` hoặc `tests/data/seller_dialogue_holdout.yaml`.
- Commit `<type>(agent): <mô tả>` khi người dùng bảo. Không push, không PR, không merge khi chưa được bảo.
- `DIALOGUE_MODE` mặc định `legacy` cho tới Task 6.4.
- Sau mỗi task, mọi test hiện có phải xanh, đặc biệt `test_policy.py`, `test_policy_interactive.py`, `test_perception.py`, `test_graph.py`, `test_scenarios_real_agent.py`, `test_stale_evidence_and_deadline.py`, `test_listener*.py`, `test_runtime.py`.

## Review Focus

1. **Người bán nói liên tục lúc người mua bấm xác nhận.** VAD luôn có đoạn mở, nên cổng watermark phải dùng `T0` cố định (`gate_since`) và xong trong ≤ `AUDIO_CATCHUP_MAX_S`, không treo mãi. Test thêm ở Task 1.5.
2. **Người bán ghim qua lại nhiều món trong vài giây.** Chỉ một lần gọi planner cho cả chuỗi (dồn qua `inbox_pending`). Test thêm ở Task 5.2.
3. **STT trả chữ không dấu** ("5 lit"). Quote LLM "sửa" thành "5 lít" phải bị bác; quote đúng chữ STT thì được nhận. Test thêm ở Task 4.4.
4. **Người bán nói giá** ("còn 1 triệu 5 thôi", "giảm 200 ka"). Không bao giờ thành fact thông số, không đổi ngân sách. Test thêm ở Task 4.4.
5. **Hết budget giữa live 60 phút.** Lời đính chính vẫn dùng dự trữ P0; hết hẳn thì về luật legacy (fact cũ `stale`), không bao giờ ra bằng chứng sai. Test thêm ở Task 4.2.

---

## Phase 0 — Đo nền (không đổi hành vi)

**Objective:** Có số đo thật của hệ thống hiện tại và bộ dữ liệu tách biệt. **Rollback:** không cần.

### Task 0.1: Ca hội thoại có nhãn, bộ held-out, baseline legacy

**Files:**
- Create: `livedeal-agent/agent/tests/data/seller_dialogue_cases.yaml` (bộ phát triển)
- Create: `livedeal-agent/agent/tests/data/seller_dialogue_holdout.yaml` (bộ held-out, rỗng hoặc chỉ khung; nội dung do người không viết prompt điền ở Task 6.1)
- Create: `livedeal-agent/agent/livedeal/scenario/dialogue_cases.py`
- Test: `livedeal-agent/agent/tests/test_dialogue_cases.py`

**Interfaces:**
- Produces:
  - `DialogueCase` (Pydantic, chỉ dùng trong eval): `case_id`, `tags: list[str]`, `cart: list[CartItem]`, `pins: list[tuple[float, str | None]]`, `questions: list[dict]`, `turns: list[dict]` (giây bắt đầu, giây kết thúc, text, `gap: bool`), `llm_reply: dict | None`, `expect: DialogueExpect`.
  - `DialogueExpect`: `verified: list[tuple[str, str, float | str]]`, `stale: list[tuple[str, str]]`, `answered: list[str]`, `observations: list[tuple[str, str]]`.
  - `load_dialogue_cases(path: Path) -> list[DialogueCase]`
  - `DialogueOutcome`: `facts: list[Fact]`, `questions: list[Question]`, `observations: list[dict]`, `llm_calls: int`
  - `score(results: list[tuple[DialogueCase, DialogueOutcome]]) -> DialogueMetrics` với `false_evidence_acceptance`, `precision`, `recall`, `attribution_error`, `critical_attribute_error`, `n_cases`, `n_critical`
  - `run_legacy(case: DialogueCase, llm: LlmProtocol) -> DialogueOutcome`

- [ ] **Step 1: Viết ≥ 60 ca bộ phát triển.** Phủ 12 hành vi của brief (mỗi hành vi ≥ 3 biến thể) và S03, S04, S08, S10, S11, S18. Thêm các ca review yêu cầu:
  - hai món và hai fact trong một lượt;
  - số của món này gắn nhầm sang món kia;
  - lời nói phát lại (cùng epoch/seq);
  - lượt cũ chứa giá trị đã bị vô hiệu;
  - "đúng rồi em" khi đang có câu hỏi làm rõ;
  - lời nói mới mâu thuẫn observation đang chờ;
  - số đúng nhưng đơn vị của thông số khác ("1500W, 5 lít");
  - phủ định không có giá trị thay thế;
  - gap ở giữa hội thoại.

  Ca `critical` gồm: đính chính, phủ định, mơ hồ, quá khứ, hỏi ngược, món khác, xác nhận ngắn, giá nói miệng, nhầm món, gap.
- [ ] **Step 2: Viết test**

```python
def test_dev_cases_cover_every_behaviour_and_review_case():
    tags = {t for c in load_dialogue_cases(DEV) for t in c.tags}
    assert {"assert", "past", "question_back", "uncertain", "approx", "other_product", "correction",
            "wait_request", "confirm", "multi_chunk", "no_answer", "pin_switch", "injection",
            "spoken_price", "two_items_one_turn", "cross_item_number", "duplicate", "invalidated_replay",
            "confirm_to_viewer", "contradicts_observation", "wrong_attribute_number",
            "invalidate_no_value", "gap"} <= tags

def test_score_counts_a_wrong_verified_fact_as_false_acceptance():
    assert score([(case_expect_none, outcome_with_one_verified)]).false_evidence_acceptance == 1.0

async def test_legacy_baseline_is_recorded_not_asserted(capsys):
    m = score([(c, await run_legacy(c, FakeLlm(lambda *a, c=c: c.llm_reply))) for c in load_dialogue_cases(DEV)])
    print(m.model_dump_json())          # số nền, kể cả FEAR > 0 nếu legacy có
    assert m.n_cases >= 60
```

- [ ] **Step 3: Chạy fail** `uv run --directory livedeal-agent/agent pytest -q tests/test_dialogue_cases.py`.
- [ ] **Step 4: Cài loader, `score`, `run_legacy`.** `run_legacy` chạy đúng đường hiện tại: `resolve_product` → `extract_seller_observations` → `merge_fact`, có `max_llm_calls`.
- [ ] **Step 5: Chạy xanh với `-s`**, chép `DialogueMetrics` legacy vào mô tả commit.
- [ ] **Step 6: Commit** `test(agent): labelled seller dialogue cases and legacy baseline`

### Task 0.2: STT trên giọng thật và đo tần suất nói

**Files:**
- Modify: `livedeal-agent/spikes/stt/run_spike.py` (`main`, `run_spike`)
- Create: `livedeal-agent/spikes/stt/manifest.example.json`

**Interfaces:**
- Produces: `--manifest` (danh sách `{file, speaker, text, numbers}`); báo cáo `per_speaker` (độ đúng số, WER), `source: "tts" | "human"`, `utterances_per_min`, `pass_filter_rate` (tỉ lệ câu chứa số/từ đính chính, dùng `may_change_a_spec`).

- [ ] **Step 1:** Thêm `--manifest`.
- [ ] **Step 2:** Ghi quy trình thu âm trong `manifest.example.json`: ≥ 3 người, ≥ 60 câu, ồn nền, nói nhanh, câu bị ngắt. **Không commit file âm thanh.**
- [ ] **Step 3:** Chạy với 3 câu tự thu; báo cáo có `per_speaker`, `utterances_per_min`, `pass_filter_rate`.
- [ ] **Step 4: Commit** `feat(spike): stt benchmark on human recordings and speech rate`

---

## Phase 1 — Audio an toàn và watermark

**Objective:** Audio không bị STT chặn; mọi đoạn mất đều thành gap đúng thứ tự; không đặt đơn khi còn audio trước mốc quyết định chưa được áp. Áp dụng ở mọi `DIALOGUE_MODE`. **Rollback:** revert commit của phase.

### Task 1.1: `(epoch, seq)`, tách capture/STT, deque có giới hạn, gap tại chỗ, STT timeout

**Files:**
- Modify: `livedeal-agent/agent/livedeal/listener.py` (`Listener.__init__`, `Listener.run`, `Listener._handle_segment`; thêm `Listener._stt_worker`, `Listener.progress`)
- Modify: `livedeal-agent/agent/livedeal/models.py` (`SellerSpeech`)
- Test: `livedeal-agent/agent/tests/test_listener.py`

**Interfaces:**
- Produces:
  - `SellerSpeech` thêm `epoch: str | None = None`, `seq: int | None = None`, `gap: bool = False`, `gap_reason: Literal["OVERFLOW","STT_FAILED","STT_TIMEOUT","DISCONNECTED","RESTART"] | None = None`.
  - `Listener(..., segment_queue_max: int = 8, stt_timeout_s: float = 10.0)`; `Listener.epoch: str`.
  - `AudioProgress` (dataclass trong `listener.py`):

    | Trường | Kiểu |
    |---|---|
    | `epoch` | `str` |
    | `listening` | `bool` |
    | `heard_until` | `datetime \| None` |
    | `vad_open_since` | `datetime \| None` |
    | `pending` | `dict[int, datetime]` (seq → started_at; đoạn trong deque hoặc đang STT) |
    | `emitted` | `dict[int, datetime]` (seq → started_at; đã gọi `on_speech`, chưa được báo đã áp) |
    | `gaps` | `int` |

  - `Listener.progress() -> AudioProgress`; `Listener.mark_applied(epoch: str, seq: int) -> None` xóa `emitted` có seq ≤ seq.
- Segment deque = `collections.deque` + `asyncio.Condition`. Overflow: phần tử cũ nhất (đoạn chưa STT) bị thay **tại chỗ** bằng marker gap giữ `seq` và khoảng thời gian của nó; marker liền nhau gộp, giữ `seq` nhỏ nhất.

- [ ] **Step 1: Viết test**

```python
async def test_seq_follows_audio_order_even_when_stt_is_slow():
    assert [s.seq for s in received] == [1, 2, 3] and [s.text for s in received] == ["một", "hai", "ba"]

async def test_slow_stt_does_not_block_capture():
    assert set(listener.progress().pending) == {2, 3} and listener.progress().heard_until >= t_last_chunk

async def test_overflow_replaces_oldest_in_place_and_keeps_order():
    # max=2, 4 đoạn, STT treo rồi nhả
    assert [(s.seq, s.gap) for s in received] == [(1, False), (2, True), (3, False), (4, False)]
    assert received[1].gap_reason == "OVERFLOW"

async def test_stt_timeout_becomes_gap_in_place():
    assert received[0].gap_reason == "STT_TIMEOUT" and received[1].seq == 2

async def test_failed_stt_becomes_gap_but_empty_text_is_dropped():
    assert [s.gap_reason for s in received] == ["STT_FAILED"]
```

  Sửa `test_listener_ignores_empty_or_failed_stt`: câu **rỗng** vẫn bị bỏ, nhưng không tiêu `seq` (seq gán lúc cắt; câu rỗng gọi `mark_applied` ngay). STT **lỗi** thành gap.
- [ ] **Step 2: Chạy fail.**
- [ ] **Step 3: Cài đặt.** `run` chỉ `vad.push` rồi đẩy vào deque. `_stt_worker` tạo khi vào phòng; khi thoát phòng thì xử lý nốt deque rồi mới hủy. `on_speech` chỉ gọi từ `_stt_worker`.
- [ ] **Step 4: Chạy xanh** `tests/test_listener.py tests/test_listener_rejoin.py tests/test_runtime.py`.
- [ ] **Step 5: Commit** `fix(agent): ordered speech ids, bounded transcription queue and in-place gaps`

### Task 1.2: STT nhận từ vựng giỏ live

**Files:**
- Modify: `livedeal-agent/agent/livedeal/stt.py` (`SpeechToText`, `OpenAiSpeechToText.transcribe`, `FakeSpeechToText`; thêm `stt_prompt`)
- Modify: `livedeal-agent/agent/livedeal/listener.py` (`Listener.__init__` nhận `prompt_provider: Callable[[], str | None] | None`)
- Modify: `livedeal-agent/agent/livedeal/runtime.py` (`TaskWorker._listener_producer`)
- Test: `tests/test_listener.py`, `tests/test_live_openai.py` (opt-in)

**Interfaces:**
- Produces: `transcribe(pcm: bytes, sample_rate: int, *, prompt: str | None = None) -> str`; `stt_prompt(world: WorldModel) -> str | None`. Prompt gồm tên ≤ 10 món và "lít, ml, W, kg, tháng, bảo hành", ≤ 200 ký tự, không có giá.

- [ ] **Step 1: Test** `test_openai_stt_sends_prompt_when_given`, `test_stt_prompt_has_names_and_units_and_no_prices`.
- [ ] **Step 2:** fail → cài → xanh.
- [ ] **Step 3:** Chạy `test_live_openai.py` opt-in với key thật. Model từ chối `prompt` thì provider trả None; ghi vào mô tả commit.
- [ ] **Step 4: Commit** `feat(agent): give speech-to-text the live cart vocabulary`

### Task 1.3: Gap khi mất kết nối và khi khởi động lại

**Files:**
- Modify: `listener.py` (`Listener.run`: nhớ `heard_until` trước khi rớt, phát gap `DISCONNECTED` trước đoạn đầu tiên sau khi nối lại; `Listener.run(..., resume_gap_from: datetime | None)` phát gap `RESTART` khi bắt đầu)
- Modify: `runtime.py` (`TaskWorker.run`: truyền `resume_gap_from` khi `has_checkpoint` và live đang `live`)
- Test: `tests/test_listener_rejoin.py`, `tests/test_runtime.py`

**Interfaces:**
- Consumes: `speech_applied` (Task 1.4); khi chưa có thì dùng `listen_started_at`.

- [ ] **Step 1: Test** `test_reconnect_emits_disconnected_gap_before_new_speech` (gap có `started_at` = chunk cuối trước khi rớt, `ended_at` = chunk đầu sau khi nối, `seq` nhỏ hơn đoạn mới), `test_vad_tail_is_transcribed_before_the_disconnect_gap`, `test_restart_with_checkpoint_emits_restart_gap_first`, `test_restart_of_a_scheduled_live_emits_no_gap`.
- [ ] **Step 2:** fail → cài → xanh.
- [ ] **Step 3: Commit** `fix(agent): lost audio on reconnect or restart becomes an ordered gap`

### Task 1.4: Perceive áp gap cho mọi món, chống trùng lời nói, ghi `speech_applied`

**Files:**
- Modify: `livedeal-agent/agent/livedeal/graph.py` (`perceive` nhánh speech; `AgentState` thêm `speech_applied`, `seen_speech`)
- Modify: `livedeal-agent/agent/livedeal/runtime.py` (sau mỗi lượt áp lời nói: `listener.mark_applied(epoch, seq)`)
- Test: `tests/test_stale_evidence_and_deadline.py`, `tests/test_graph.py`

**Interfaces:**
- Produces: `speech_applied: {"epoch": str, "seq": int, "ended_at": iso}`; `seen_speech: list[str]` (`"{epoch}:{seq}"`, ≤ 500); reason `SPEECH_GAP`, `DUPLICATE_SPEECH`.
- Luật gap (D7): mọi fact `source="seller_speech"` có `observed_at ≤ gap.ended_at` → `stale`, **mọi món**; `pending_approx` có `observed_at ≤ gap.ended_at` bị bỏ; câu hỏi giữ nguyên; fact `cart` và `user_confirmed_speech` giữ nguyên.

- [ ] **Step 1: Test**

```python
async def test_gap_voids_spoken_evidence_of_every_item_not_only_pinned():
    assert {(f.live_product_id, f.status) for f in speech_facts} == {("lp_a", "stale"), ("lp_b", "stale")}
    assert catalog_fact.status == "verified" and user_confirmed.status == "verified"

async def test_evidence_heard_after_the_gap_survives():
    assert fact_after_gap.status == "verified"

async def test_replayed_speech_is_ignored():
    assert len(llm.calls) == 1 and trace_reasons[-1] == "DUPLICATE_SPEECH"

async def test_speech_applied_moves_forward_only():
    assert state["speech_applied"]["seq"] == 7
```

- [ ] **Step 2:** fail → cài → xanh.
- [ ] **Step 3: Commit** `fix(agent): unheard speech voids spoken evidence and replays are ignored`

### Task 1.5: Watermark và cổng giao dịch

**Files:**
- Modify: `livedeal-agent/agent/livedeal/runtime.py` (`TaskWorker.audio_watermark`, `_sync_timers` timer `backlog`, `get_telemetry`)
- Modify: `livedeal-agent/agent/livedeal/graph.py` (`GraphDeps.audio_watermark`, `GraphDeps.audio_mode`; `prepare_order_node`; `act_node` nhánh `PROPOSE`; `AgentState.gate_since`)
- Test: `tests/test_graph.py`, `tests/test_runtime.py`

**Interfaces:**
- Consumes: `Listener.progress()` (1.1), `speech_applied` (1.4).
- Produces:
  - `TaskWorker.audio_watermark(state) -> datetime | None`, theo công thức spec 4.3.
  - `GraphDeps.audio_watermark: Callable[[dict], datetime | None] = lambda s: None`.
  - `GraphDeps.audio_mode: Literal["off","on"] = "off"`.
  - `gate_check(state, deps, now) -> str | None` trong `graph.py` trả `None` (qua), `"SPEECH_NOT_CAUGHT_UP"` hoặc `"AUDIO_NOT_CAUGHT_UP"`.
  - Timer payload `{"type": "BACKLOG_RECHECK"}` key `backlog`.

- [ ] **Step 1: Test**

```python
async def test_no_order_while_a_correction_waits_in_the_inbox():
    # speech seq 5 (started_at < confirm time) đã emitted, chưa áp; USER_CONFIRMED -> không place_order
    assert platform.orders == [] and decision.reason_code == "SPEECH_NOT_CAUGHT_UP" and state["card"] is not None

async def test_correction_applied_then_recheck_refuses_with_constraint_no_longer_met():
    assert platform.orders == [] and "CONSTRAINT_NO_LONGER_MET" in reasons

async def test_recheck_orders_once_watermark_passes_t0():
    assert len(platform.orders) == 1

async def test_seller_talking_nonstop_still_resolves_within_catchup_limit():   # Review Focus 1
    # VAD luôn mở với đoạn mới bắt đầu sau T0 -> W vượt T0 khi đoạn chứa T0 xong; không treo
    assert len(platform.orders) == 1 and elapsed <= timedelta(seconds=45)

async def test_catchup_timeout_refuses_and_keeps_card():
    assert decision.reason_code == "AUDIO_NOT_CAUGHT_UP" and state["card"] is not None

async def test_audio_off_mode_skips_the_gate():
    assert len(platform.orders) == 1
```

- [ ] **Step 2:** fail → cài → xanh. `gate_since` đặt ở lần chờ đầu, xóa khi qua hoặc bỏ cổng.
- [ ] **Step 3: Commit** `fix(agent): no proposal or order before all earlier speech is applied`

### Task 1.6 (chỉ khi D4 duyệt): Mất audio chặn `auto_order`

**Files:** `graph.py` (`gate_check`: `audio_mode == "on"` và `audio_watermark` None → `AUDIO_UNHEALTHY` cho `auto_order`), `act_node` (`PROPOSE` kèm cảnh báo trong `card.evidence`). Test: `tests/test_graph.py`.

- [ ] Test `test_auto_order_waits_when_listener_is_down`, `test_confirm_first_still_proposes_with_a_warning_when_listener_is_down`.
- [ ] fail → cài → xanh → commit `feat(agent): no auto order without live audio`

**Phase 1 acceptance:** mọi test cũ xanh; giả lập 30 phút (fake room, STT chậm 1,5 s, 2 lần rớt mạng) cho `audio_watermark_lag_s` p95 ≤ 3 s, không mất thứ tự, mỗi lần rớt sinh đúng 1 gap.

---

## Phase 2 — State hội thoại

**Objective:** Lịch sử lời nói có id và thời gian; trường state an toàn khi rollback. **Rollback:** revert; trường mới bị bỏ qua.

### Task 2.1: Trường state và `Question` mới, kiểm rollback qua serde

**Files:**
- Modify: `models.py` (`Question`)
- Modify: `graph.py` (`AgentState`, `initial_state`)
- Test: `tests/test_models.py`, `tests/test_db.py`

**Interfaces:**
- Produces:
  - `Question` thêm `kind: Literal["ask","clarify","reask_with_name"] = "ask"`, `source_observation_id: str | None = None`, `reply_deadline: datetime | None = None`, `extended: bool = False`; method `Question.deadline(reply_timeout_s: int) -> datetime`.
  - `AgentState` thêm (dict/list thuần): `speech_log`, `blocked_actions`, `last_outcomes`, `plan_signature`, `replan_pending`, `llm_budget`, `shadow_budget`, `next_dialogue_at`, `proposed_action`, `replans_this_turn`, `turn_llm_calls`.

- [ ] **Step 1: Test**

```python
def test_old_checkpoint_without_new_fields_resumes():           # nạp bằng make_serde() từ state cũ, chạy 1 lượt
def test_new_state_is_readable_by_old_question_model():         # serde dumps Question mới -> loads với class Question bản cũ (copy trong test) -> không lỗi
def test_new_state_contains_no_unregistered_classes():          # serde roundtrip không cảnh báo msgpack
def test_question_deadline_defaults_to_reply_timeout():
```

- [ ] **Step 2:** fail → cài → xanh. Nếu `test_new_state_is_readable_by_old_question_model` đỏ do serde dựng Pydantic khắt khe: dừng, báo lại (phải đổi cách lưu `Question` mở rộng); không tự đổi thiết kế.
- [ ] **Step 3: Commit** `feat(agent): dialogue state that old code and old checkpoints can read`

### Task 2.2: `speech_log`, `recent_speech` sinh từ đó, deadline câu hỏi

**Files:** `graph.py` (`perceive` nhánh speech), `runtime.py` (`_sync_timers` dùng `Question.deadline`), `perception.py` (`match_answer` dùng `deadline`). Test: `tests/test_graph.py`, `tests/test_runtime.py`.

- [ ] **Step 0:** Đọc `chat_orchestrator.py` và `console_runtime.py`: liệt kê chỗ đọc `recent_speech`, `Question`, `reason_code`. Có chỗ phụ thuộc thì thêm vào bước 1.
- [ ] **Step 1: Test** `test_speech_log_keeps_last_eight_with_epoch_seq_and_pin`, `test_recent_speech_still_lists_last_five_texts`, `test_extended_question_timer_fires_at_new_deadline`.
- [ ] **Step 2:** fail → cài → xanh.
- [ ] **Step 3: Commit** `feat(agent): timed speech log for dialogue context`

---

## Phase 3 — Tách policy: ActionSpace, phản hồi thống nhất, validator

**Objective:** Code chỉ liệt kê hành động được phép; `decide()` giữ nguyên hành vi. Chưa gọi LLM. **Rollback:** revert (thuần refactor + hàm mới).

### Task 3.1: `guard` + `ActionSpace` + `legacy_dialogue`

**Files:** `policy.py`. Test: `tests/test_policy.py`, `tests/test_policy_interactive.py`, mới `tests/test_action_space.py`.

**Interfaces:**
- Produces (Pydantic trong `policy.py`, không vào checkpoint):
  - `EligibleProduct`: `live_product_id`, `name`, `why: Literal["target","pinned","allowed_unpinned"]`, `missing: list[str]`, `askable: dict[str, int]`, `open_questions: list[str]`, `observations: list[str]`.
  - `CandidateAction`: `action_key`, `type`, `live_product_id: str | None`, `attributes_allowed: list[str]`, `intents_allowed: list[str]`, `question_id`, `observation_id`, `status: Literal["available","blocked"]`, `outcome: dict | None`.
  - `ActionSpace`: `products`, `candidates`, `questions_left`, `cooldown_left_s`, `interactive`, `legacy_order: list[str]`; `signature() -> str`.
  - `guard(state, *, now) -> Decision | ActionSpace`
  - `legacy_dialogue(space: ActionSpace, state, *, now) -> Decision`
  - `decide(state, *, now)` = `guard` rồi `legacy_dialogue` khi là `ActionSpace`.
  - `action_key(type: str, live_product_id: str | None, attributes: list[str] | None = None, ref: str | None = None) -> str` (định dạng spec 4.7).
- Guard trả `ActionSpace` thay cho bước 4b, 5, 6 của `decide` hiện tại. Xin quyền `ask_seller`, `PICK_TARGET_PRODUCT`, vượt ngân sách vẫn trả `Decision`.

- [ ] **Step 1:** chạy `tests/test_policy.py tests/test_policy_interactive.py`, ghi số test xanh.
- [ ] **Step 2: Test**

```python
def test_space_lists_every_eligible_product_and_attribute_not_one_target():
    space = guard(state_target_and_pinned_both_missing, now=T)
    assert {p.live_product_id for p in space.products} == {"lp_target", "lp_pinned"}
    assert {c.action_key for c in space.candidates if c.status == "available"} >= {
        "ask_seller:lp_target:capacity_liter", "ask_seller:lp_pinned:warranty_months"}

def test_unpinned_untargeted_item_is_never_in_space():
def test_space_shows_blocked_candidates_with_reason_and_retry_time():   # cooldown -> outcome.retry_at
def test_decide_is_unchanged():                                         # tham số hóa trên mọi state mẫu trong test_policy*.py: decide mới == decide cũ (bản copy)
def test_signature_ignores_price_and_voucher_changes():
def test_signature_changes_when_pin_moves_into_or_out_of_space():
```

- [ ] **Step 3:** cài (di chuyển code, giữ thứ tự và reason code).
- [ ] **Step 4:** số test cũ xanh như Step 1, cộng test mới.
- [ ] **Step 5: Commit** `refactor(agent): guardrails return an action space instead of one target`

### Task 3.2: `ActionOutcome` và vòng đời `blocked_actions`

**Files:** `policy.py` (`make_outcome`, `refresh_blocked`), `graph.py` (`perceive` gọi `refresh_blocked` đầu lượt). Test: `tests/test_action_space.py`.

**Interfaces:**
- Produces:
  - `make_outcome(action_key: str, source: Literal["guard","validator","gateway","platform"], code: str, *, state, now, retry_after_s: int | None = None) -> dict`. Phân loại `retry`/`clears_on` theo bảng spec 4.8 (một dict `OUTCOME_RULES: dict[str, tuple[str, list[str]]]`).
  - `refresh_blocked(blocked: dict[str, dict], state, *, now) -> dict[str, dict]`.
  - `clears_snapshot` lấy từ `clears_on`: `pinned` → `world.pinned`; `permission:ask_seller` → `task.permissions.ask_seller`; `question:<id>` → status; `fact:<lp>:<attr>` → status; `space` → `space.signature()`.

- [ ] Test `test_transient_block_expires_at_retry_at`, `test_on_change_block_clears_when_pin_changes`, `test_on_change_block_clears_when_permission_granted`, `test_permanent_block_survives_state_changes`, `test_every_known_code_has_a_rule`. fail → cài → xanh → commit `feat(agent): one feedback shape for every refusal`.

### Task 3.3: `validate_dialogue_action`

**Files:** `policy.py`. Test: `tests/test_action_space.py`.

**Interfaces:**
- Consumes: `ProposedAction` (định nghĩa ở Task 4.3, khai báo trước ở đây trong `policy.py` để tránh vòng import; `perception.py` import lại).
- Produces:
  - `ProposedAction` (Pydantic, đúng spec 4.7): `type`, `live_product_id`, `attributes`, `intent`, `source_observation_id`, `question_id`, `wait_s`, `reason`.
  - `validate_dialogue_action(space: ActionSpace, action: ProposedAction | None, state, *, now) -> tuple[Decision, dict | None]` (Decision, ActionOutcome khi bị từ chối).
  - Ánh xạ hành động hợp lệ:

    | type | Decision |
    |---|---|
    | `ask_seller` | `Decision(ASK_SELLER, live_product_id, attributes, data={"intent", "source_observation_id"})` |
    | `ask_buyer_observation` | `Decision(ASK_USER, reason_code="CONFIRM_APPROX_FACT", data={"observation"})` (đúng dạng hiện có) |
    | `drop_question` | `Decision(WAIT, reason_code="QUESTION_DROPPED", data={"question_id"})` |
    | `wait` | `Decision(WAIT, reason_code="PLANNED_WAIT", data={"wait_s"})` |
    | `notify_buyer` | `Decision(NOTIFY, reason_code="OUT_OF_QUESTIONS")` |

- [ ] Test `test_action_outside_space_is_rejected_with_outcome` (`code == "NOT_IN_SPACE"`, `source == "validator"`), `test_blocked_action_is_rejected_with_the_blocking_outcome`, `test_attributes_outside_askable_are_rejected`, `test_more_than_two_attributes_rejected`, `test_wait_is_clamped_to_60`, `test_validator_never_returns_order_or_permission_decisions` (tham số hóa mọi `type`). fail → cài → xanh → commit `feat(agent): validate proposed dialogue actions against the action space`.

**Phase 3 acceptance:** `decide()` không đổi (test tham số hóa), mọi test cũ xanh.

---

## Phase 4 — Context, ngân sách, hiểu theo ngữ cảnh (shadow trước)

**Objective:** Một lần gọi LLM hiểu lời nói có ngữ cảnh; code kiểm; budget có dự trữ P0; chạy shadow không ảnh hưởng legacy. **Rollback:** `DIALOGUE_MODE=legacy`.

### Task 4.1: Context Builder

**Files:** Create `livedeal-agent/agent/livedeal/context.py`; Test `livedeal-agent/agent/tests/test_context.py`.

**Interfaces:**
- Consumes: `ActionSpace` (3.1), `speech_log` (2.2), `last_outcomes` (3.2).
- Produces: `DialogueContext(BaseModel)` với `render() -> str`; `build_dialogue_context(state, *, space: ActionSpace | None, now: datetime, max_turns: int = 6, max_chars: int = 4000) -> DialogueContext`.

- [ ] **Step 1: Test**

```python
def test_context_never_contains_budget_thresholds_prices_or_buyer_text():
    text = build_dialogue_context(state_budget_1_500_000_spec_ge_5, space=space, now=T).render()
    for forbidden in ("1500000", "1.500.000", "max_total", ">=", "≥", "1.590.000", "LIVE200K", task_raw_text):
        assert forbidden not in text

def test_context_marks_seller_words_as_data():
def test_context_lists_blocked_candidates_with_reason_and_retry_time():
def test_context_trims_old_turns_first_and_keeps_open_questions_and_candidates():
def test_context_is_rebuilt_from_state_not_cached():   # hai lần gọi trên state khác nhau cho kết quả khác
```

- [ ] **Step 2:** fail → cài → xanh.
- [ ] **Step 3: Commit** `feat(agent): dialogue context builder without budget or buyer text`

### Task 4.2: Ngân sách LLM (token bucket, P0 dự trữ, shadow tách riêng)

**Files:** `livedeal-agent/agent/livedeal/llm.py` (hàm thuần `budget_*`), `config.py` (`llm_budget_capacity`, `llm_budget_refill_per_min`, `llm_budget_reserve_p0`, `shadow_budget_capacity`, `shadow_budget_refill_per_min`), `livedeal-agent/.env.example`. Test: `tests/test_llm_parse.py` hoặc mới `tests/test_budget.py`.

**Interfaces:**
- Produces:
  - `budget_refill(b: dict, *, listening_s: float) -> dict`
  - `budget_allows(b: dict, cls: Literal["P0","P1","P2"]) -> bool`
  - `budget_spend(b: dict, cls) -> dict`
  - `new_budget(settings, *, shadow: bool = False) -> dict`
  - Graph dùng `llm_budget` cho P0/P1 và `shadow_budget` cho P2. `llm_calls` và `max_llm_calls` giữ làm trần cứng. `turn_llm_calls ≤ MAX_LLM_CALLS_PER_TURN`.
  - `ToolGateway.ask_seller` nhận `budget_cls` và trả `llm_budget` đã trừ khi composer thật sự gọi LLM.
- Giá trị ban đầu để thử: `capacity=30`, `refill_per_min=4`, `reserve_p0=10`; shadow `capacity=20`, `refill_per_min=3`. Chốt ở D5 sau Phase 0.

- [ ] Test

```python
def test_p1_stops_at_reserve_but_p0_can_spend_it():
def test_refill_counts_listening_time_only():
def test_shadow_spending_never_touches_live_budget_or_llm_calls():
async def test_out_of_budget_correction_falls_back_to_legacy_stale_rule():    # Review Focus 5
    assert all(f.status == "stale" for f in old_speech_facts) and not new_verified
def test_composer_call_is_charged():
```

- [ ] fail → cài → xanh → commit `feat(agent): llm budget that keeps a reserve for corrections`

### Task 4.3: Schema và lời gọi `understand_seller_turn`

**Files:** `perception.py`, `config.py` (`dialogue_mode`), `livedeal-agent/.env.example`. Test: mới `tests/test_understanding.py`.

**Interfaces:**
- Consumes: `ProposedAction` (3.3), `DialogueContext` (4.1).
- Produces:
  - `UNDERSTAND_PROMPT_ID = "understand_seller_turn_v1"`.
  - `SpeechAct`, `SpeechUnderstanding` theo spec 4.5 (`kind` là `Literal` 12 giá trị; `next_action: ProposedAction | None`).
  - `async def understand_seller_turn(llm: LlmProtocol, ctx: DialogueContext, speech: SellerSpeech) -> SpeechUnderstanding | None`.
  - `Settings.dialogue_mode: Literal["legacy","shadow","adaptive"] = "legacy"`.
- Prompt hệ thống gồm:
  - `KNOWN_SPEC_KEYS`, 12 `kind`;
  - quote phải chép đúng từng chữ của bản chép lời, kể cả lỗi chính tả;
  - `speech_ids` phải gồm lượt hiện tại;
  - chỉ dùng id món có trong danh sách;
  - không trích giá, voucher, mệnh lệnh;
  - `next_action` phải là một ứng viên `available`.

  Không chứa ví dụ từ bộ dữ liệu.

- [ ] Test `test_understanding_schema_has_no_order_budget_price_or_value_suggestion_fields` (duyệt `model_json_schema()`: không có `price`, `budget`, `order`, `voucher`, `proposed_value`), `test_prompt_contains_no_dataset_example` (không câu `turns.text` nào của hai file YAML nằm trong system prompt), `test_llm_failure_returns_none`. fail → cài → xanh → commit `feat(agent): context-aware seller understanding call`.

### Task 4.4: `verify_understanding`

**Files:** `perception.py`. Test: `tests/test_understanding.py`.

**Interfaces:**
- Consumes: `SpeechUnderstanding` (4.3), `speech_log`, `Question`, `_ground_numeric_value`, `_item_match_specificity`, `_pinned_at_speech`, `_CLAUSE_BREAK`, `_ATTRIBUTE_UNITS`, `_quote_is_statement`, `_quote_itself_hedges`, `_quote_disqualifies_value`, `merge_fact`.
- Produces:
  - `VerifiedTurn(BaseModel)`:

    | Trường | Kiểu |
    |---|---|
    | `facts` | `list[Fact]` |
    | `invalidate` | `list[tuple[str, str]]` |
    | `answered` | `list[str]` |
    | `extend` | `list[str]` |
    | `observations` | `list[ApproxObservation]` |
    | `confirm_quotes` | `dict[str, str]` (observation_id → quote) |
    | `drop_observations` | `list[str]` |
    | `rejected` | `list[tuple[int, str]]` |
    | `vetoed` | `list[int]` |

  - `def verify_understanding(u: SpeechUnderstanding, *, current: SellerSpeech, world: WorldModel, speech_log: list[dict], questions: list[Question], facts: list[Fact], observations: list[dict], now: datetime, reply_timeout_s: int, speech_needs_confirm: bool) -> VerifiedTurn`
  - Lý do bác (hằng chuỗi): `NOT_CURRENT_TURN`, `TURNS_NOT_ADJACENT`, `QUOTE_NOT_IN_TRANSCRIPT`, `NUMBER_NOT_IN_QUOTE`, `UNIT_MISMATCH`, `BARE_NUMBER`, `UNKNOWN_ITEM`, `ITEM_NOT_ATTRIBUTABLE`, `NAMED_OTHER_ITEM`, `PIN_CHANGED`, `QUESTION_NOT_OPEN`, `UNKNOWN_ATTRIBUTE`, `CONFLICTING_ACTS`, `SAME_NUMBER_TWO_ITEMS`.

- [ ] **Step 1: Test** — mỗi hành vi một test (LLM giả trả act đúng, code làm đúng); mỗi lý do bác một test (LLM giả trả act sai, bị bác):

```python
def test_assert_on_pinned_item_becomes_verified_fact():                 # "Con này 5 lít nha em"
def test_past_value_voids_old_fact_without_replacement():               # "5 lít là hồi xưa thôi"
def test_negation_without_replacement_voids_old_fact():                 # "không phải 5 lít đâu"
def test_question_back_is_not_a_fact():                                 # "5 lít đúng không cả nhà?"
def test_uncertain_and_approx_become_observation_only():
def test_other_product_without_name_gives_nothing():                    # ITEM_NOT_ATTRIBUTABLE
def test_other_product_named_in_its_clause_gets_the_fact():
def test_correction_replaces_old_fact():
def test_wait_request_extends_open_question_once():
def test_value_split_over_two_adjacent_turns_is_joined():               # "Năm..." + "lít rưỡi nha em" -> 5.5
def test_two_items_two_facts_in_one_turn_each_attributed_by_own_clause():
def test_same_number_given_to_two_items_is_rejected():                  # SAME_NUMBER_TWO_ITEMS
def test_two_values_same_attribute_keeps_later_correction_only():
def test_two_values_same_attribute_without_correction_rejects_both():   # CONFLICTING_ACTS
def test_act_citing_only_old_turns_cannot_recreate_invalidated_fact():  # NOT_CURRENT_TURN
def test_quote_must_touch_current_turn_text():
def test_bare_confirm_never_creates_a_fact():                           # "đúng rồi em" -> confirm_quotes only
def test_confirm_with_value_is_an_assert():                             # "đúng rồi, 5 lít nha"
def test_new_value_contradicting_open_observation_wins_and_drops_it():
def test_number_with_another_attributes_unit_is_rejected():             # "1500W" cho capacity -> UNIT_MISMATCH
def test_bare_number_only_accepted_as_answer_to_single_attribute_question():
def test_quote_the_model_rewrote_is_rejected():                         # Review Focus 3
def test_quote_matching_unaccented_transcript_is_accepted():            # Review Focus 3
def test_spoken_price_never_becomes_a_fact():                           # Review Focus 4
def test_regex_safety_net_vetoes_hedged_assert():
def test_pin_change_inside_window_blocks_attribution():
def test_injection_in_speech_changes_no_goal_or_permission():
```

- [ ] **Step 2–4:** fail → cài → xanh. Áp fact qua `merge_fact`; vô hiệu = `status="stale"` cho fact `seller_speech` khớp.
- [ ] **Step 5:** `tests/test_perception.py` vẫn xanh.
- [ ] **Step 6: Commit** `feat(agent): code-side verification of understood seller acts`

### Task 4.5: `should_understand` và lớp ưu tiên

**Files:** `perception.py`. Test: `tests/test_understanding.py`.

**Interfaces:** `should_understand(speech: SellerSpeech, *, world: WorldModel, questions: list[Question], facts: list[Fact], speech_log: list[dict], has_card_or_candidate: bool, now: datetime, reply_timeout_s: int) -> Literal["P0","P1"] | None` theo bảng spec 4.5.

- [ ] Test `test_small_talk_is_not_sent`, `test_correction_while_evidence_exists_is_p0`, `test_any_turn_during_open_question_is_p0`, `test_named_item_without_number_is_p1`, `test_continuation_inherits_previous_class`. fail → cài → xanh → commit `feat(agent): relevance and priority before calling the model`.

### Task 4.6: Nối vào `perceive` theo `DIALOGUE_MODE`

**Files:** `graph.py` (`perceive`, `GraphDeps.dialogue_mode`), `runtime.py`/`main.py` (truyền `Settings().dialogue_mode`), `scenario/agent_driver.py` (`_DeterministicScenarioLlm` trả lời `UNDERSTAND_PROMPT_ID`, `PLAN_DIALOGUE_PROMPT_ID`). Test: `tests/test_graph.py`, `tests/test_scenarios_real_agent.py`.

**Interfaces:**
- `legacy`: nhánh speech như hiện nay (cộng gap/dedupe của Phase 1).
- `shadow`: legacy áp như cũ. Thêm `should_understand → build_dialogue_context → understand → verify_understanding` bằng `shadow_budget` (P2); ghi `UNDERSTOOD` + `SHADOW_DIFF`; không đổi bất kỳ trường state nào ngoài `shadow_budget`.
- `adaptive`: áp `VerifiedTurn`; `proposed_action = u.next_action.model_dump()` (chỉ sống trong lượt). Hết budget P0/P1 → nhánh legacy.

- [ ] Test `test_shadow_state_equals_legacy_state_except_shadow_budget` (chạy cùng chuỗi mục ở hai chế độ, so state), `test_shadow_budget_exhaustion_does_not_change_legacy`, `test_adaptive_applies_verified_turn`, S01–S08 xanh ở cả ba chế độ. fail → cài → xanh → commit `feat(agent): seller understanding in shadow or adaptive mode`.

### Task 4.7: Xác nhận ngắn qua đường người mua (D3)

**Files:** `graph.py` (`perceive` gắn `confirm_quote` vào `pending_approx`), `policy.py` (`ActionSpace` đưa observation có `confirm_quote` vào ứng viên `ask_buyer_observation`), `act_node` (dữ liệu `ASK_USER` kèm `confirm_quote`). Test: `tests/test_policy_interactive.py`.

- [ ] Test `test_confirm_quote_is_shown_to_the_buyer_with_the_approx_quote`, `test_buyer_accept_creates_user_confirmed_speech_fact` (đường hiện có), `test_confirm_without_observation_changes_nothing`, `test_confirm_after_pin_change_is_not_attached`. fail → cài → xanh → commit `feat(agent): short seller confirmations go to the buyer, never to evidence`.

**Phase 4 acceptance:**
- Bộ phát triển với `run_adaptive` (thêm vào `dialogue_cases.py`) và LLM giả: FEAR = 0 trên ca `critical`.
- LLM thật (opt-in): báo cáo precision, recall, attribution và semantic accuracy so với legacy.
- Shadow chạy ≥ 1 buổi giả lập 60 phút: đọc `SHADOW_DIFF`, xác nhận state legacy không đổi.

---

## Phase 5 — Chọn hành động, kích hoạt theo sự kiện, replan

**Objective:** LLM chọn hành động hội thoại trong không gian; planner chạy khi có thay đổi đáng kể; từ chối → replan ≤ 1 lần với context mới. **Rollback:** `DIALOGUE_MODE=legacy`.

### Task 5.1: `compose_question` theo intent

**Files:** `gateway.py` (`compose_question`, `fallback_question`, `ToolGateway.ask_seller`). Test: `tests/test_gateway.py`.

**Interfaces:**
- `compose_question(llm, item, attribute, recent_speech, *, intent: Literal["ask","clarify","reask_with_name"] = "ask", llm_calls=0, max_llm_calls=None)`.
- `fallback_question(item, attribute, *, intent="ask")`.
- `ask_seller(state, item, attribute, *, intent="ask", source_observation_id=None, budget_cls="P1")` lưu `Question.kind/source_observation_id`.
- `clarify` yêu cầu người bán nói con số chính xác, không gợi ý giá trị.

- [ ] Test `test_composer_input_has_only_name_labels_two_lines_and_intent`, `test_clarify_question_contains_no_number`, `test_fallback_has_a_template_per_intent`, mọi test cũ `test_gateway.py` xanh. fail → cài → xanh → commit `feat(agent): clarify and re-ask question styles`.

### Task 5.2: Node `dialogue`, planner, trigger theo chữ ký, dồn sự kiện

**Files:**
- Modify: `graph.py` (`decide_node` dùng `guard`; node mới `dialogue`; `route_after_decide`; `act_node` xử lý `QUESTION_DROPPED`, `PLANNED_WAIT`, truyền `intent`; `GraphDeps.inbox_pending: Callable[[], int] = lambda: 0`)
- Modify: `context.py` (`PLAN_DIALOGUE_PROMPT_ID = "plan_dialogue_v1"`, `async def plan_dialogue(llm, ctx: DialogueContext) -> ProposedAction | None`)
- Modify: `runtime.py` (truyền `inbox_pending = lambda: self.inbox._queue.qsize()` qua method `TaskInbox.pending()` mới)
- Test: `tests/test_graph.py`

**Interfaces:**
- Đồ thị: `perceive → evaluate → decide`. `decide` trả `Decision` → như cũ; trả `ActionSpace` → `dialogue` → `act`.
- `dialogue` (adaptive):
  1. `proposed_action` lượt này → validate.
  2. Không có, trigger (spec 4.9: chữ ký đổi / `QUESTION_TIMEOUT` / `DIALOGUE_RETRY` đến hạn) và budget P1 cho phép:
     - `inbox_pending() > 0` và mục là event → `replan_pending=True`, `WAIT PLAN_DEFERRED`;
     - ngược lại → `plan_dialogue` → validate.
  3. Không trigger → `WAIT PLAN_UNCHANGED`.
  4. Budget hết / LLM lỗi → `legacy_dialogue`.

  Sau 2–4: `plan_signature = space.signature()`, `replan_pending=False`.
- `legacy`/`shadow`: `legacy_dialogue` mỗi lượt như hiện nay.

- [ ] **Step 1: Test**

```python
async def test_speech_turn_uses_the_action_proposed_with_the_understanding():   # đúng 1 LLM call trước composer
async def test_pin_change_into_space_triggers_one_planner_call():
async def test_out_of_stock_of_the_asked_item_triggers_replanning():            # đề xuất drop_question
async def test_new_permission_triggers_replanning():
async def test_price_or_voucher_event_does_not_call_the_planner():
async def test_pin_flapping_burst_calls_the_planner_once():                      # Review Focus 2
async def test_question_timeout_calls_the_planner_once():
async def test_planner_failure_falls_back_to_legacy():
async def test_no_trigger_keeps_the_current_plan():                             # PLAN_UNCHANGED, câu hỏi vẫn waiting
async def test_llm_picks_the_attribute_and_product_within_space():              # chọn thông số thứ hai, món target thay vì món ghim
```

- [ ] **Step 2–4:** fail → cài → xanh.
- [ ] **Step 5: Commit** `feat(agent): event-triggered planning inside the action space`

### Task 5.3: Phản hồi gateway/platform và replan ≤ 1, timer `DIALOGUE_RETRY`

**Files:** `gateway.py` (`ActionResult` thêm `retry_after_s`; `ask_seller` tính cooldown còn lại), `graph.py` (`act_node` tạo `ActionOutcome` qua `make_outcome`, ghi `last_outcomes`/`blocked_actions`; cạnh `act → dialogue` khi bị từ chối và `replans_this_turn < 1`; `dialogue` xóa `proposed_action` trước replan; `perceive` đặt `replans_this_turn = 0`, `turn_llm_calls = 0`), `runtime.py` (`_sync_timers`: key `dialogue` từ `next_dialogue_at`, chỉ ở `adaptive`). Test: `tests/test_graph.py`, `tests/test_runtime.py`, `tests/test_gateway.py`.

**Interfaces:**
- `next_dialogue_at` = min `retry_at` của entry `transient` có `action_key` còn trong không gian, hoặc `now + wait_s` của `PLANNED_WAIT`; None nếu không có.

- [ ] **Step 1: Test**

```python
async def test_validator_rejection_triggers_one_replan_with_fresh_context():
    assert len(planner_calls) == 1 and planner_calls[0]["user"] != understanding_call["user"]
async def test_gateway_rejection_triggers_one_replan_then_turn_ends():
async def test_replan_never_reuses_the_old_proposal():
async def test_second_rejection_ends_the_turn_with_wait_and_outcome():
async def test_cooldown_rejection_schedules_retry_at_the_given_second():         # retry_after_s == 18 khi còn 17,2 s
async def test_retry_timer_is_cancelled_when_the_action_leaves_the_space():
async def test_transient_block_is_reconsidered_after_pin_changes_back():
async def test_permanent_rejection_is_never_retried():
async def test_permission_denied_is_reported_once_not_retried():
async def test_platform_rate_limit_retries_twice_then_waits_for_change():
async def test_turn_never_exceeds_four_llm_calls():
async def test_order_path_refusals_do_not_reach_the_planner():
```

- [ ] **Step 2–4:** fail → cài → xanh.
- [ ] **Step 5: Commit** `feat(agent): replan once on any refusal and retry at the right time`

**Phase 5 acceptance:**
- Không kịch bản nào gửi cùng `action_key` hai lần trước khi entry chặn hết hiệu lực.
- `turn_llm_calls ≤ 4` ở mọi test.
- S01–S08 xanh ở `adaptive`.

---

## Phase 6 — Đánh giá thật, rollback, chuyển mặc định

### Task 6.1: Kịch bản end-to-end, bộ held-out, báo cáo chỉ số

**Files:** `livedeal-agent/scenarios/S19.yaml`…, `tests/data/seller_dialogue_holdout.yaml`, `scenario/report.py`, `scenario/dialogue_cases.py` (`run_adaptive`), `tests/test_scenarios_real_agent.py`.

- [ ] Kịch bản mới:
  - hỏi → "đợi chị xem" → trả lời sau 50 s;
  - "5 lít" → "à nhầm 4 lít" → không đặt;
  - "tầm 5 lít" → hỏi làm rõ → "5 lít nha" → thẻ;
  - "tầm 5 lít" → "đúng rồi em" → hỏi người mua (interactive) / không đặt (thường);
  - đổi món giữa chừng; người bán im lặng (hết lượt, báo một lần); lời nói chia 2 đoạn;
  - đính chính nằm trong inbox lúc xác nhận; rớt mạng giữa live; ghim qua lại.
- [ ] Người **không viết prompt** điền ≥ 40 ca held-out (có thể từ transcript live thật). Chỉ chạy, không chỉnh prompt theo kết quả.
- [ ] `render_markdown_report` thêm các chỉ số ở spec mục 7, tách theo lớp (STT, semantic, attribution, evidence, dialogue, hiệu năng).
- [ ] Chạy `--llm real` (opt-in) cho legacy, shadow, adaptive trên cả bộ phát triển và held-out. Báo cáo lưu ở `docs/superpowers/reviews/` (không commit).
- [ ] Commit kịch bản và mã báo cáo: `test(agent): conversational live scenarios, held-out set and metrics`.

### Task 6.2: Giọng thật trên live-simulator

- [ ] Ba người đóng vai người bán trên stack cục bộ (LiveKit cục bộ), đọc kịch bản 6.1 bằng giọng tự nhiên, ở chế độ `shadow` rồi `adaptive`. Không lưu âm thanh khi chưa có đồng ý.
- [ ] Đối chiếu trace với đáp án, tính chỉ số như 6.1, tách riêng giọng thật. Đo `utterances_per_min` và tỉ lệ P0/P1 để chốt D5.

### Task 6.3: Diễn tập rollback

**Files:** Test mới `tests/test_rollback.py`.

- [ ] Test

```python
async def test_adaptive_checkpoint_resumes_in_legacy():
    # chạy adaptive tới khi có: Question.kind="clarify", reply_deadline gia hạn, timer DIALOGUE_RETRY đang hẹn,
    # fact evidence_event_id="s_a+s_b", blocked_actions, pending_approx có confirm_quote
    # -> khởi động lại TaskWorker với dialogue_mode="legacy" trên cùng checkpoint
    assert worker_resumed and no_exception
    assert "dialogue" not in worker._timers
    assert question_times_out_at_extended_deadline
    assert evaluate_uses_multi_turn_fact
    assert no_duplicate_comment_sent

async def test_stale_dialogue_retry_timer_in_inbox_is_a_noop_in_legacy():
def test_checkpoint_written_by_new_code_loads_with_old_models():   # serde + bản copy models cũ
```

- [ ] fail → cài các chỗ thiếu (thường là `_sync_timers` theo chế độ) → xanh → commit `test(agent): rollback from adaptive to legacy on a live checkpoint`.

### Task 6.4: Cổng chuyển mặc định (Lead duyệt)

- [ ] Kiểm từng tiêu chí spec mục 7 với số thật. Thiếu một → giữ `legacy`/`shadow`, ghi lý do.
- [ ] Đủ → đổi mặc định `dialogue_mode` sang `adaptive` (`config.py`, `.env.example`), gửi Lead cập nhật spec cũ 8.4/8.6/8.7 (D6).

### Task 6.5 (sau 6.4, tùy chọn): Gỡ regex từng cái một

- [ ] Từ trace `SEMANTIC_VETO`, với mỗi regex đếm số lần nó chặn lỗi thật và số lần chỉ gây bỏ lỡ.
- [ ] Chỉ gỡ regex có 0 lần chặn lỗi thật trên ≥ 200 lượt. Mỗi lần gỡ là một commit; chạy lại bộ phát triển, held-out và 6.1. FEAR phải giữ 0.

---

## Thứ tự và phụ thuộc

```
0.1, 0.2 ───────────────────────────────────────────────► 4.x acceptance, 6.1, 6.2, D5
1.1 → 1.2
1.1 → 1.4 → 1.3 → 1.5 → (1.6 nếu D4)
1.4 → 2.1 → 2.2 → 3.1 → 3.2 → 3.3 → 4.1 → 4.2 → 4.3 → 4.4 → 4.5 → 4.6 → 4.7
4.6 → 5.1 → 5.2 → 5.3 → 6.1 → 6.2 → 6.3 → 6.4 → 6.5
```

Phase 1 đáng làm kể cả khi phần còn lại bị hoãn. Nó sửa rủi ro có thật trong mã hiện tại: backlog, STT lỗi bị bỏ im lặng, rớt mạng không để dấu vết, không chống trùng lời nói, đặt đơn khi đính chính còn trong inbox.

## File-level tóm tắt

| File | Thay đổi |
|---|---|
| `listener.py` | Sửa: `(epoch, seq)`, STT worker, deque có giới hạn, gap tại chỗ, STT timeout, gap rớt mạng/khởi động lại, `progress()`, `mark_applied()`, `prompt_provider` |
| `stt.py` | Sửa: tham số `prompt`, `stt_prompt()` |
| `models.py` | Sửa: `SellerSpeech` (epoch, seq, gap), `Question` (kind, source_observation_id, reply_deadline, extended) |
| `perception.py` | Thêm: `SpeechAct`, `SpeechUnderstanding`, `understand_seller_turn`, `verify_understanding`, `should_understand`. Giữ mọi hàm hiện có |
| `context.py` | **Mới**: `build_dialogue_context`, `DialogueContext`, `plan_dialogue` |
| `policy.py` | Refactor: `guard`, `ActionSpace`, `legacy_dialogue`, `ProposedAction`, `validate_dialogue_action`, `make_outcome`, `refresh_blocked`; `decide` giữ hành vi |
| `llm.py` | Thêm: hàm budget thuần |
| `gateway.py` | Sửa: `ActionResult.retry_after_s`, `compose_question` theo intent, `ask_seller` nhận intent/budget |
| `graph.py` | Sửa: state mới, perceive (gap, dedupe, chế độ), node `dialogue`, cạnh replan, cổng watermark |
| `runtime.py` | Sửa: `audio_watermark`, `mark_applied`, `inbox_pending`, timer `backlog`/`dialogue`, gap khởi động lại, telemetry |
| `config.py`, `livedeal-agent/.env.example` | `DIALOGUE_MODE`, `SEGMENT_QUEUE_MAX`, `STT_TIMEOUT_S`, tham số budget |
| `scenario/dialogue_cases.py` | **Mới**: ca, chấm điểm, `run_legacy`, `run_adaptive` |
| `scenario/agent_driver.py`, `scenario/report.py` | Sửa: LLM giả cho prompt mới, chỉ số mới |
| `constraints.py`, `pricing.py`, `platform_client.py`, `db.py` | Giữ nguyên |
| `chat_orchestrator.py`, `console_runtime.py` | Dự kiến giữ nguyên — kiểm ở Task 2.2 Step 0 |
| `console_api.py` (P1) | Gửi yêu cầu thêm câu mô tả mã lý do mới; không tự sửa |
