# LiveHunt — Adaptive Seller Dialogue: Architecture Design

- Ngày: 2026-12-02 · Bản sửa 2 (sau review lần 1)
- Trạng thái: **DRAFT — chờ duyệt lần cuối** (chưa viết code)
- Phạm vi: phía Agent (`livedeal-agent/agent/livedeal/`). Không đổi nền tảng, API Contract, schema DB.
- Thay thế một phần: spec `2026-11-26-livedeal-agent-architecture-design.md` mục 8.4 (Decision Policy, Reply Matcher), 8.6 bước 5–6, 8.7 (luật xác nhận, gap). Các mục khác giữ nguyên.
- Plan đi kèm: `docs/superpowers/plans/2026-12-02-adaptive-seller-dialogue.md`

Định hướng: **Goal-driven Adaptive Agent with Event-driven Tool Selection and Feedback-driven Replanning.** Agent được giao mục tiêu, ngữ cảnh, công cụ và giới hạn; không có kịch bản hội thoại cố định. Hành động được chọn bằng structured action output, không dùng native function calling.

Ký hiệu: **[code]** đã đọc trong mã ở commit `0958374`; **[suy luận]** rút ra từ mã; **[giả thuyết]** chưa kiểm.

---

## 1. Mục tiêu

Agent hiểu lời người bán **theo ngữ cảnh hội thoại** (nhiều lượt, nhiều sản phẩm, phủ định, mơ hồ, xác nhận, đính chính, thời gian). Nó **tự chọn sản phẩm, thông số và cách giao tiếp** trong không gian hành động hợp lệ, và **lập lại kế hoạch** khi môi trường đổi hoặc hành động bị từ chối.

Không đổi: quyền, ngân sách, điều kiện mua, giới hạn hỏi, nguồn bằng chứng, idempotency, luồng đặt đơn.

Thất bại nghiêm trọng nhất là **chấp nhận bằng chứng sai rồi đặt nhầm hàng**. Mọi đánh đổi nghiêng về bỏ lỡ bằng chứng hơn là nhận sai. Không nới guardrail để tăng recall.

## 2. AS-IS (đã kiểm trong mã)

```
LiveKit host track ─► _LiveKitHostRoom._audio_queue (không giới hạn, timestamp = giờ nhận)
                        ─► Listener.run: VAD năng lượng ─► await STT ─► await on_speech ─► TaskInbox
                                         (cùng một vòng lặp)
SSE events / timers / user actions ─────────────────────────────────────────────────────► TaskInbox
TaskWorker ─► graph: perceive ─► evaluate ─► decide (policy.decide) ─► act / prepare_order ─► send_order
```

| Thành phần | Hiện trạng | Vấn đề |
|---|---|---|
| `listener.py` `Listener.run` | `seg = vad.push(chunk)` rồi `await self._handle_segment(seg)` ngay trong `async for chunk` **[code]**. `VadSegmenter`: RMS 300, im 600 ms, tối đa 15 s **[code]**. `_audio_queue` không giới hạn, `AudioChunk.timestamp = self._now()` lúc nhận (`listener.py:176`) **[code]**. | STT chậm → audio dồn, lời đính chính đến muộn **[suy luận]**. STT lỗi → đoạn nói bị bỏ im lặng (`test_listener_ignores_empty_or_failed_stt`) **[code]**. Mất kết nối rồi nối lại không để lại dấu vết gì trong state **[code]**. |
| `stt.py` | `language="vi"`, không `prompt`, chỉ lấy `.text`, không timeout riêng **[code]** | Không có từ vựng sản phẩm, không có độ tin cậy. |
| `perception.py` | LLM `extract_seller_facts_v1` chỉ thấy **một câu** + tên món **[code]**; ~10 regex diễn giải nghĩa **[code]**; `resolve_product` khớp tên/mã/biến thể rồi lùi về món ghim **[code]**; `match_answer` chỉ theo cửa sổ thời gian **[code]**. | Không có khái niệm hành vi lời nói. |
| `graph.py` `perceive` | `recent_speech[-5:]` chỉ chữ **[code]**; LLM chỉ được gọi khi `resolve_product` ra món **[code]**; không chống trùng lời nói (chỉ chống trùng `event_id`) **[code]**. | Lịch sử không dùng để hiểu; lời nói phát lại sẽ được xử lý lại. |
| `policy.py` `decide` | Hàm thuần theo spec 8.6 **[code]**. Bước 5 chọn trước **một** món (`target → pinned → allowed_unpinned` rẻ nhất) và **một** thông số (`askable_attrs[0]`) **[code]**. | Code quyết cả kế hoạch hội thoại. |
| `gateway.py` | `ask_seller` kiểm quyền/ghim/giới hạn/cooldown, trả `ActionResult(REJECTED, code)` **[code]**; `ITEM_NOT_PINNED` trừ khi món là `target_live_product_id` hoặc trong `allowed_unpinned_ids` (`gateway.py:215-220`) **[code]**. | Từ chối không quay lại thành dữ liệu cho lượt sau. |
| `models.py` `Limits.max_llm_calls = 40` | Mỗi **task**; composer cũng cộng vào (`gateway.py:262`) **[code]**. | Người bán nói 10–20 câu/phút → hết 40 lượt sau vài phút; sau đó mọi câu có số làm fact cũ `stale` (nhánh `SPEECH_LLM_SKIPPED`) **[code + suy luận]**. |
| Hợp đồng API | Không có event chat nào trong `agent-api-examples.json` **[code: grep]**. | Agent **không thể biết** người bán đang trả lời ai trong chat. |
| Benchmark | `spikes/stt/RESULT.md`: 20 câu TTS, 2 giọng **[code]** | Không chứng minh được gì cho giọng người thật. |

## 3. Đối chiếu với các ràng buộc đã duyệt

| Ràng buộc | Nguồn | Thiết kế này |
|---|---|---|
| "LLM **không** gọi tool trực tiếp. LLM trả JSON; code kiểm schema rồi quyết." | spec 8.5 | **Giữ.** LLM trả `ProposedAction` có kiểu; code kiểm rồi mới gọi `ToolGateway`. |
| Decision Policy "LLM? Không" | spec 8.4 | **Sửa spec (D6):** chọn hành động hội thoại chuyển sang LLM trong không gian do code giới hạn; giao dịch giữ code. |
| "Chỉ hỏi về món đang ghim" | spec 8.6 bước 5, `gateway.py:219` | **Giữ.** Không gian hành động chỉ chứa món ghim, món người mua nhắm (`target_live_product_id`), món người mua cho phép (`allowed_unpinned_ids`). LLM tự chọn **trong** tập đó. |
| Question Composer chỉ nhận tên món, nhãn thông số, ≤2 câu người bán; chỉ `parse_request` thấy lời người mua và ngân sách | AGENTS.md §6, spec 8.7 | **Giữ.** Context không có ngân sách, ngưỡng, giá, lời gốc người mua, chat. |

## 4. TO-BE

### 4.1 Sơ đồ

```
LiveKit host track ─► raw audio queue ─► capture loop (VAD) ─► segment deque (giới hạn) ─► STT worker (FIFO, timeout)
                         │ capture lag           │ VAD đang mở        │ overflow → gap tại chỗ     │ lỗi/timeout → gap
                         └──────────── mất kết nối / khởi động lại → gap ──────────────────────────┘
                                       mọi SellerSpeech mang (epoch, seq) theo thứ tự audio
                                                           │
                                                           ▼
                                   TaskInbox (giữ nguyên: một hàng đợi / task)
                                                           │
perceive ─► [speech] dedupe (epoch, seq) ─► gap? → vô hiệu bằng chứng lời nói
   │                    └► should_understand ─► understand (1 LLM: hiểu + đề xuất hành động) ─► verify_understanding (code)
   ▼
evaluate (giữ nguyên)
   ▼
guard (code) ──► forced Decision (giao dịch, dừng, chờ người mua, xin quyền, vượt ngân sách) ──► act / prepare_order
   │                                                                                                  │
   │                                                                     audio watermark + evidence freshness gate
   ▼
ActionSpace (sản phẩm hợp lệ × thông số × cách hỏi; ứng viên bị chặn kèm ActionOutcome)
   ▼
dialogue: đề xuất lượt này | planner khi có thay đổi đáng kể | legacy_dialogue khi không có / hết budget
   ▼
validate_dialogue_action (code) ─► act ─► ToolGateway ─► Platform API
   ▲                 │ ActionOutcome         │ ActionOutcome      │ ActionOutcome
   └── replan ≤ 1 lần/lượt, context mới ◄────┴────────────────────┘
```

### 4.2 Chia việc

| LLM | Code |
|---|---|
| Hành vi lời nói (nhiều hành vi, nhiều món trong một đoạn) | Quote nguyên văn có trong lượt hiện tại; số có trong quote; đơn vị thuộc đúng thông số |
| Món được nhắc (chọn trong id giỏ) | Luật gán món, cửa sổ gán, đổi ghim, món khác được gọi tên |
| Câu hỏi nào được trả lời | Câu hỏi còn `waiting`, cùng món, trong hạn |
| Chọn sản phẩm, thông số, cách hỏi, chờ, bỏ câu hỏi, báo người mua | Không gian hành động: quyền, ghim, số câu, mỗi thông số ≤2 lần, cooldown, hành động bị chặn |
| Lập lại kế hoạch từ phản hồi | Phân loại phản hồi, giới hạn replan, giới hạn LLM, timer |
| — | Chuẩn hóa số/đơn vị, ngưỡng, ngân sách, quote, thẻ, đặt đơn, idempotency, watermark audio |

**Quote grounding không phải semantic correctness, cũng không phải attribution correctness.** Ba thứ được kiểm riêng (4.5) và đo riêng (mục 7).

### 4.3 Audio pipeline và watermark

**Thứ tự và định danh.** Mỗi `Listener` có `epoch` (uuid mới mỗi lần TaskWorker tạo Listener). Mỗi `SellerSpeech` phát ra (lời nói hoặc gap) mang `seq` tăng dần trong epoch, gán **lúc VAD cắt đoạn** (không phải lúc STT xong). Vì một STT worker FIFO, thứ tự vào inbox = thứ tự `seq` = thứ tự audio.

**Các tầng và cách đo:**

| Tầng | Đo | Nguồn |
|---|---|---|
| Raw audio queue | `heard_until` = `timestamp` của chunk vừa được VAD đọc | `AudioChunk.timestamp` là giờ nhận **[code]** |
| VAD đang thu | `vad_open_since` = `started_at` của đoạn đang mở, hoặc None | `VadSegmenter._started_at` **[code]** |
| Segment deque + STT in-flight | `pending[seq] = started_at` từ lúc cắt đến lúc STT xong | mới |
| TaskInbox | lời nói đã phát nhưng chưa áp: `seq > state.speech_applied.seq` | mới; state ghi `seq` đã áp |
| Semantic processing | nằm trong cùng lượt graph với perceive; một worker nên không chạy song song | spec 8.3 **[code]** |
| Evidence state | `prepare_order` đã đánh giá lại ràng buộc bằng fact hiện tại ngay trước HTTP | `graph.py:890` **[code]** |

**Audio watermark** `W` = mốc thời gian mà mọi audio trước đó đã được nghe, chép lời **và áp vào state** (hoặc đã thành gap):

```
W = min( heard_until,
         vad_open_since            (nếu có),
         min started_at của pending (deque + in-flight),
         min started_at của lời nói đã phát nhưng seq > speech_applied.seq )
```

`TaskWorker.audio_watermark(state) -> datetime | None` tính `W`; None khi Listener không chạy. Lời nói đang trong inbox có `seq` lớn hơn `speech_applied.seq` nên kéo `W` lùi lại. Đây chính là trường hợp "lời đính chính đã nhận nhưng chưa xử lý".

**Cổng giao dịch.** Ở `prepare_order` (ngay trước `send_order`) và trước khi tạo thẻ (`PROPOSE`):
- `audio_mode == "off"` (không có Listener, ví dụ scenario runner) → qua cổng.
- `W` là None khi đáng lẽ đang nghe → D4.
- `W < T0` → `WAIT reason=SPEECH_NOT_CAUGHT_UP`, timer `BACKLOG_RECHECK` 1 s. Ở đây `T0` = mốc quyết định đầu tiên, lưu ở `gate_since` để chờ không bị đẩy lùi mãi.
- Quá `AUDIO_CATCHUP_MAX_S` (45 s) → `AUDIO_NOT_CAUGHT_UP`: không đặt; thẻ giữ lại để người mua bấm lại; `auto_order` không đặt.
- Thời gian chờ có giới hạn tự nhiên: ≤ `max_utterance_s` (15 s) + STT timeout (10 s) + thời gian xử lý các lượt trước trong inbox.
- Qua cổng thì vẫn chạy kiểm hiện có: đọc lại giỏ, `evaluate_constraints` với fact hiện tại (fact đã `stale` → `CONSTRAINT_NO_LONGER_MET`).

`reconcile_order`/gửi lại y nguyên một `operationId` đã lưu **không** qua cổng (spec: gửi lại y nguyên); quyết định đặt đã được gác trước đó. **[giới hạn đã biết]** Lời đính chính đến trong lúc `ORDERING` không hủy được đơn đã gửi; huỷ đơn vẫn qua đường người mua.

**SpeechGap.** Một `SellerSpeech(gap=True, text="", gap_reason=…, started_at, ended_at, epoch, seq)` theo đúng thứ tự:

| Nguồn | Cách giữ thứ tự |
|---|---|
| `OVERFLOW` | Segment deque đầy → đoạn **cũ nhất** được thay **tại chỗ** bằng marker gap (giữ `seq` của nó); marker liền nhau gộp lại |
| `STT_FAILED`, `STT_TIMEOUT` (10 s) | STT worker phát gap thay cho đoạn đó |
| `DISCONNECTED` | Phòng đóng/lỗi: flush VAD (đoạn cuối vẫn đi STT), rồi khi nối lại phát gap `[chunk cuối trước khi rớt, chunk đầu sau khi nối]` trước mọi đoạn mới |
| `RESTART` | TaskWorker khởi động lại với checkpoint khi live đang chạy: gap từ `speech_applied.ended_at` (hoặc `listen_started_at`) tới lúc Listener nghe lại |

Gap không có nội dung, nên **không biết món nào bị nhắc**. Mặc định đề xuất (D7): mọi fact `source="seller_speech"` có `observed_at ≤ gap.ended_at`, **mọi món**, → `stale`; `pending_approx` có `observed_at ≤ gap.ended_at` bị bỏ; câu hỏi đang chờ giữ nguyên (người bán có thể trả lời lại). Fact catalog và `user_confirmed_speech` không bị ảnh hưởng. Phương án hẹp hơn (chỉ món ghim + món có câu hỏi mở) **không** được đề xuất: đúng lúc mất audio người bán có thể đính chính món khác.

**STT prompt.** `prompt` = tên ≤ 10 món trong giỏ + đơn vị (≤ 200 ký tự, không giá). **[giả thuyết]** `gpt-transcribe` nhận `prompt` — kiểm ở Task 1.2; không nhận thì bỏ.

**Câu bị cắt đôi** ("Năm…" + "lít rưỡi nha em") ghép ở tầng chữ (4.5), không ghép audio.

**Không đổi** VAD, không streaming STT ở đợt này; chỉ đổi khi số đo Phase 0/6 cho thấy cắt câu hoặc độ trễ gây lỗi.

### 4.4 State và Context Builder

**Tương thích checkpoint và rollback.** Trường state mới đều tùy chọn và lưu dạng **dict/list thuần** (không thêm class Pydantic vào checkpoint). Lý do: class mới phải vào `ALLOWED_MSGPACK_MODULES` (`graph.py:53`), và bản code cũ không có class đó sẽ không đọc được checkpoint mới khi rollback mã. Trường mới của `Question` thì an toàn khi code cũ đọc, vì `Wire` không đặt `extra` nên Pydantic mặc định bỏ qua trường lạ (`models.py:11`) **[code; kiểm lại qua serde ở Task 2.1]**.

| Trường state | Kiểu | Ý nghĩa |
|---|---|---|
| `speech_log` | `list[dict]` | ≤ 8 lượt: `speech_id, epoch, seq, text, started_at, ended_at, pinned_live_product_id, gap` |
| `speech_applied` | `dict \| None` | `{epoch, seq, ended_at}` của lời nói cuối đã áp |
| `seen_speech` | `list[str]` | `"{epoch}:{seq}"` đã áp (≤ 500, như `seen_event_ids`) |
| `blocked_actions` | `dict[str, dict]` | `action_key → ActionOutcome` còn hiệu lực |
| `last_outcomes` | `list[dict]` | ≤ 5 `ActionOutcome` gần nhất (đưa vào context) |
| `plan_signature` | `str \| None` | chữ ký `ActionSpace` lúc lập kế hoạch gần nhất |
| `replan_pending` | `bool` | có thay đổi đáng kể nhưng đang dồn event |
| `llm_budget` | `dict` | xem 4.9 |
| `shadow_budget` | `dict` | xem 4.9 |
| `gate_since` | `str \| None` | `T0` của cổng giao dịch đang chờ |
| `next_dialogue_at` | `str \| None` | mốc timer `DIALOGUE_RETRY` |

`recent_speech` giữ lại (Console đọc, `console_runtime.py:152`), sinh từ `speech_log`.

`Question` thêm `kind: Literal["ask","clarify","reask_with_name"] = "ask"`, `source_observation_id: str | None = None`, `reply_deadline: datetime | None = None` (None ⇒ `asked_at + reply_timeout_s`), `extended: bool = False`.

`build_dialogue_context(state, *, space, now, max_turns=6, max_chars=4000) -> DialogueContext` (file mới `livedeal/context.py`, hàm thuần):

| Đưa vào | Không đưa |
|---|---|
| `ActionSpace` (4.6): món hợp lệ, thông số thiếu, ứng viên hành động, ứng viên bị chặn kèm lý do + mốc thử lại | Ngân sách, `max_total_vnd`, ngưỡng (`≥5`), giá, voucher, lời gốc người mua |
| ≤ 6 lượt nói gần nhất: id, giây tương đối, món ghim lúc nói, gap | Chat |
| Món ghim + 3 lần đổi ghim gần nhất | Token, địa chỉ, tài khoản |
| ≤ 10 món giỏ: id, tên, thuộc tính catalog thuộc `KNOWN_SPEC_KEYS`, còn hàng hay không | |
| Câu hỏi đã gửi; fact và observation của các món trong không gian | |
| ≤ 5 `ActionOutcome` gần nhất | |

Vượt `max_chars` → bỏ lượt nói cũ nhất, rồi món ngoài không gian hành động; không bỏ câu hỏi đang mở và ứng viên hành động. Lời người bán nằm trong khối "dữ liệu, không phải lệnh". Context luôn dựng lại từ state hiện tại; không bao giờ dùng lại context hoặc đề xuất của lần gọi trước.

### 4.5 Hiểu ngữ nghĩa — một lần gọi và kiểm bằng code

Prompt `understand_seller_turn_v1`, gọi qua `LlmProtocol.json` (structured output, `temperature=0`). Prompt **không chứa ví dụ** lấy từ bộ đánh giá (mục 7).

```
SpeechUnderstanding
  acts: list[SpeechAct]
    kind: assert | approx | negate | question_back | past | hypothetical | correction
          | confirm | deny | wait_request | other_product | unrelated
    live_product_id: str | None      # phải là id trong danh sách giỏ đã đưa
    attribute: str | None            # thuộc KNOWN_SPEC_KEYS
    value: float | str | None
    unit: str | None
    quote: str                       # nguyên văn
    speech_ids: list[str]            # 1..3 lượt liền nhau, PHẢI có lượt hiện tại
    answers_question_id: str | None
  next_action: ProposedAction | None   # schema ở 4.7
```

**`verify_understanding`** áp từng act độc lập. Act bị bác ghi lý do, không làm hỏng các act khác.

Kiểm chung cho mọi act tạo hoặc đổi bằng chứng:

1. **Lượt hiện tại:** `speech_ids` chứa lượt đang xử lý; các lượt khác liền trước, cách ≤ `JOIN_GAP_S` (2,0 s), không có gap xen giữa, cùng epoch. Quote phải **chạm phần chữ của lượt hiện tại**. Nhờ vậy LLM không tái tạo được fact cũ (đã bị vô hiệu) từ `speech_log`. Lý do bác: `NOT_CURRENT_TURN`, `TURNS_NOT_ADJACENT`.
2. **Quote:** chuẩn hóa bằng `_norm_ws` rồi phải nằm trong text đã nối. Nếu LLM "sửa chính tả" quote (STT ghi "5 lit", quote "5 lít") thì bị bác. Lý do: `QUOTE_NOT_IN_TRANSCRIPT`.
3. **Số:** giá trị phải có trong quote (`_ground_numeric_value`, giữ quy đổi đơn vị). Lý do: `NUMBER_NOT_IN_QUOTE`.
4. **Số thuộc đúng thông số:** với thông số có đơn vị (`capacity_liter`, `power_w`, `weight_kg`, `warranty_months`), quote phải chứa đơn vị của thông số đó và không chứa đơn vị của thông số khác (mở rộng `_ATTRIBUTE_UNITS`). Ngoại lệ duy nhất là số trần ("5 nha em"): chỉ nhận khi lời này trả lời câu hỏi `waiting` hỏi **đúng một** thông số đó của đúng món đó, và lượt không có số nào khác. Lý do: `UNIT_MISMATCH`, `BARE_NUMBER`.
5. **Gán món, cửa sổ gán:** cửa sổ là mệnh đề chứa quote cộng mệnh đề liền trước, tách theo `_CLAUSE_BREAK`. Món của act phải thuộc giỏ và thỏa một trong:
   - (a) món đó được gọi tên trong cửa sổ (`_item_match_specificity ≥ 1`), và không có món khác được gọi tên trong cửa sổ;
   - (b) không món nào được gọi tên trong cửa sổ, và món đó là món ghim lúc bắt đầu lượt đầu tiên, không đổi ghim trong cửa sổ 3 s (`_pinned_at_speech`);
   - (c) `answers_question_id` trỏ câu hỏi `waiting` của đúng món, không đổi ghim từ lúc hỏi tới lúc nói, và không món nào được gọi tên trong cửa sổ.

   Lý do bác: `UNKNOWN_ITEM`, `ITEM_NOT_ATTRIBUTABLE`, `NAMED_OTHER_ITEM`, `PIN_CHANGED`.
6. **Nhiều fact trong một lượt:**
   - Hai act gán **giá trị khác nhau** cho cùng món + thông số → giữ act có `kind="correction"` nằm sau trong text; nếu không có thì bác cả hai (`CONFLICTING_ACTS`).
   - Hai act gán **cùng một quote số** cho hai món khác nhau → bác cả hai (`SAME_NUMBER_TWO_ITEMS`).
   - Câu nói về hai món mà mỗi món có tên trong cửa sổ riêng → mỗi act được xét riêng.
7. **Lưới an toàn regex:** act `assert`/`correction` bị hạ thành không-fact nếu `_quote_is_statement` = False, hoặc `_quote_itself_hedges` = True, hoặc `_quote_disqualifies_value` = True. Bất đồng giữa LLM và regex ghi trace `SEMANTIC_VETO`. Chỉ gỡ regex theo Task 6.5.
8. **Chống trùng:** lời nói có `"{epoch}:{seq}"` đã có trong `seen_speech`, hoặc `seq ≤ speech_applied.seq` cùng epoch, → bỏ cả lượt (`DUPLICATE_SPEECH`), không gọi LLM. Kiểm ở `perceive` trước khi gọi LLM (Task 1.4).
9. **Tham chiếu hợp lệ:** `answers_question_id` phải trỏ câu hỏi đang `waiting` (`QUESTION_NOT_OPEN`); `attribute` phải thuộc `KNOWN_SPEC_KEYS` (`UNKNOWN_ATTRIBUTE`).

Kết quả theo loại act:

| Act | Kết quả nếu qua kiểm |
|---|---|
| `assert`, `other_product` | Fact `verified` (hoặc `observed` khi `SPEECH_NEEDS_CONFIRM`) qua `merge_fact` |
| `correction` | Như `assert`; `merge_fact` chuyển fact cũ thành `stale` |
| `approx` | `ApproxObservation` (đã có), không thành fact |
| `negate` không có giá trị thay thế, `past` | Vô hiệu: fact `seller_speech` cùng món + thông số → `stale`. Vô hiệu là chiều an toàn nên chỉ cần kiểm 1, 2, 5; không cần số |
| `question_back`, `hypothetical`, `unrelated` | Không gì |
| `wait_request` | Câu hỏi đang mở của món đó: `reply_deadline += 30 s`, chỉ một lần (`extended`) |
| `confirm` | Xem dưới |
| `deny` | Observation liên quan bị bỏ; câu hỏi liên quan → `answered` |

**Xác nhận ngắn ("đúng rồi em") — thay đổi so với bản 1.** Hợp đồng API không có event chat **[code]**. Vì vậy Agent không phân biệt được người bán đang trả lời câu hỏi của Agent hay của người xem khác. Do đó:

- `confirm` **không bao giờ** tạo fact.
- Act `confirm` kèm một `ApproxObservation` cùng món + thông số trong 60 s qua sẽ gắn `confirm_quote` vào observation đó.
  - Ở `interactive_mode`, đường `CONFIRM_APPROX_FACT` sẵn có hỏi người mua, hiển thị cả câu mơ hồ lẫn câu xác nhận. Người mua chấp nhận → `user_confirmed_speech` (đường sẵn có, `graph.py:544-575`).
  - Ở chế độ khác, Agent có thể chọn hỏi làm rõ (`intent="clarify"`, yêu cầu người bán **nói con số**), không gợi ý giá trị.
- Người bán nhắc lại số ("đúng rồi, 5 lít nha") thì đó là `assert` bình thường.

Bỏ luôn câu hỏi kiểu "đúng 5 lít không ạ?" (`proposed_value`): gợi ý giá trị chỉ mời một câu "ừ" không kiểm được. Thay đổi này **xóa D3 của bản 1**.

**Lời nói mới mâu thuẫn với observation hoặc câu hỏi làm rõ đang mở** (đang hỏi rõ sau "tầm 5 lít", người bán nói "4 lít"): đi theo `assert` bình thường. Observation cũ bị bỏ, câu hỏi → `answered`.

**Lọc trước khi gọi LLM** (`should_understand`): gọi khi thỏa **một** trong các điều kiện sau, kèm lớp ưu tiên (4.9).

| Điều kiện | Lớp |
|---|---|
| Có số hoặc từ đính chính/phủ định (`may_change_a_spec`) **và** (món ghim có fact lời nói, hoặc có câu hỏi `waiting`, hoặc có thẻ/ứng viên đang chờ) | P0 |
| Có câu hỏi `waiting` còn hạn | P0 |
| Có số hoặc từ đính chính ở trường hợp khác; gọi tên món trong giỏ | P1 |
| Lượt liền trước (≤ `JOIN_GAP_S`) đã được hiểu (để ghép câu) | lớp của lượt trước |

Không thỏa → không gọi, không đổi gì. Bộ lọc thiên về *gọi*.

### 4.6 Không gian hành động (ActionSpace) — thay cho `target_id` duy nhất

Code không chọn món, thông số hay cách hỏi. Code chỉ liệt kê những gì **được phép**; LLM chọn trong đó.

`guard(state, now) -> Decision | ActionSpace`. Mọi nhánh giao dịch, dừng, chờ người mua, xin quyền, vượt ngân sách vẫn là `Decision` cố định, đúng thứ tự spec 8.6. Ba nhánh đổi so với `decide` hiện tại:
- Bước 4b (observation mơ hồ ở `interactive_mode`) **chuyển vào** không gian: hỏi người mua về observation hay hỏi lại người bán là lựa chọn giao tiếp.
- Bước 5 (hỏi/chờ) và bước 6 (hết lượt) **chuyển vào** không gian.
- Xin quyền `ask_seller` vẫn là `Decision` của guard: đó là đường quyền hạn, không phải chiến lược.

```
ActionSpace
  products: list[EligibleProduct]
    live_product_id, name, why: target | pinned | allowed_unpinned,
    missing: list[str], askable: dict[attr, asked_count], open_questions: list[question_id],
    observations: list[observation_id]
  candidates: list[CandidateAction]
    action_key, type, live_product_id?, attributes_allowed?, intents_allowed?, question_id?, observation_id?,
    status: available | blocked, outcome: ActionOutcome | None   # lý do bị chặn, retry, mốc
  questions_left: int, cooldown_left_s: float, interactive: bool
  legacy_order: list[str]          # action_key theo thứ tự ưu tiên của decide() hiện tại
  signature() -> str
```

**Món hợp lệ** = {`target_live_product_id`, món ghim, `allowed_unpinned_ids`} lọc bởi `_eligible_for_ask` hiện có: không FAIL loại/kho/thông số, còn `missing`. Ở chế độ thường không có target, tập này chỉ là món ghim. Đây là business invariant (mục 3), không phải code chọn hộ.

**Loại ứng viên:**

| type | Tham số LLM chọn | Điều kiện có mặt |
|---|---|---|
| `ask_seller` | món ∈ products; 1–2 thông số ⊆ `askable` (hỏi < 2 lần); `intent ∈ {ask, clarify, reask_with_name}` | quyền `ask_seller` (thiếu → guard xin quyền), `questions_left > 0`, không cooldown, không bị chặn |
| `ask_buyer_observation` | `observation_id` | `interactive_mode`, observation còn hiệu lực, thông số vẫn thiếu |
| `drop_question` | `question_id` | câu hỏi `waiting` |
| `wait` | `wait_s ≤ 60` | luôn có |
| `notify_buyer` | `reason ∈ {OUT_OF_QUESTIONS}` | hết lượt hỏi mà còn thiếu, chưa báo |

Ứng viên `blocked` vẫn được liệt kê kèm `ActionOutcome`, để LLM thấy *vì sao* và *bao giờ* được làm lại.

**`legacy_dialogue(space)`** chọn đúng như `decide` hiện tại. Nó đi theo `legacy_order`: observation (4b) → target → ghim → allowed_unpinned rẻ nhất, `askable[0]`, ghép 2 thông số ở `interactive_mode`, `WAITING_REPLY`/`QUESTION_COOLDOWN`/`OUT_OF_QUESTIONS` như cũ. `decide()` = `guard` rồi `legacy_dialogue` → mọi test policy cũ giữ nguyên.

**Chữ ký không gian** `signature()` = hash của các thành phần sau, đã sắp xếp:
- tập `action_key` `available`;
- tập ứng viên `blocked` kèm trạng thái `clears_on` của chúng;
- món ghim; trạng thái các câu hỏi;
- trạng thái fact (`live_product_id`, `attribute`) và observation của các món trong không gian.

Giá, voucher, kho của món ngoài không gian **không** nằm trong chữ ký.

### 4.7 ProposedAction (schema duy nhất, dùng chung cho understand và planner)

```
ProposedAction
  type: ask_seller | ask_buyer_observation | drop_question | wait | notify_buyer
  live_product_id: str | None
  attributes: list[str]                  # ≤ 2, chỉ ask_seller
  intent: ask | clarify | reask_with_name | None
  source_observation_id: str | None      # clarify gắn với observation nào (tùy chọn); ask_buyer_observation bắt buộc
  question_id: str | None                # drop_question
  wait_s: int | None                     # ≤ 60
  reason: str                            # ≤ 120 ký tự, chỉ để trace/Console
```

Không có `proposed_value` (xem 4.5). `action_key = f"{type}:{live_product_id or '-'}:{'+'.join(sorted(attributes)) or question_id or source_observation_id or '-'}"`.

`validate_dialogue_action(space, action, state, now) -> tuple[Decision, ActionOutcome]`: hợp lệ khi `action_key` khớp một ứng viên `available` và mọi tham số nằm trong giới hạn của ứng viên đó. `wait_s > 60` bị kẹp về 60, không coi là lỗi. Không bao giờ trả `PLACE_ORDER`, `PROPOSE`, `ASK_USER` xin quyền.

### 4.8 Phản hồi thống nhất và lập lại kế hoạch

**`ActionOutcome`** (dict trong state) là dạng chung cho mọi lớp:

```
ActionOutcome
  action_key: str
  source: guard | validator | gateway | platform
  status: accepted | rejected | failed
  code: str
  retry: transient | on_change | permanent
  retry_at: ISO time | None              # transient
  clears_on: list[str]                   # on_change: "pinned", "permission:ask_seller", "question:<id>", "fact:<lp>:<attr>", "space"
  clears_snapshot: dict                  # giá trị của các thành phần clears_on lúc bị chặn
  state: {pinned, questions_left, cooldown_left_s}
  at: ISO time
```

| Nguồn | Mã | retry |
|---|---|---|
| guard (ứng viên bị chặn) | `NO_PERMISSION` | on_change `permission:ask_seller` |
| guard | `COOLDOWN` | transient, `retry_at` = hết cooldown |
| guard | `NO_QUESTIONS_LEFT`, `ATTRIBUTE_ASKED_TWICE` | permanent |
| validator | `NOT_IN_SPACE`, `PARAM_OUT_OF_RANGE` | on_change `space` |
| validator | `BLOCKED` | lặp lại outcome đang chặn |
| gateway | `COOLDOWN_ACTIVE` | transient, `retry_at` từ cooldown còn lại (làm tròn lên giây) |
| gateway | `MAX_QUESTIONS_REACHED`, `MAX_ATTRIBUTE_QUESTIONS`, `TASK_STOPPED` | permanent |
| gateway | `PERMISSION_DENIED` | on_change `permission:ask_seller` |
| gateway | `ITEM_NOT_PINNED` | on_change `pinned` |
| platform (`post_comment`) | `RATE_LIMITED`, `NETWORK_ERROR`, 5xx | transient, 5 s; lần thứ 3 cùng key → on_change `space` |
| platform | `LIVE_ENDED`, `SCOPE_MISSING`, `GRANT_*` | permanent |
| platform | mã khác | on_change `space` |

**Không đưa vào vòng lập kế hoạch:** phản hồi của luồng đặt đơn (`send_order`, `reconcile_order`, `quote`). LLM không có hành động đặt đơn để chọn lại. Máy trạng thái đặt đơn đã xử lý đủ (`RETRYABLE_REFUSALS`, `FINAL_REFUSALS`, reconcile) **[code]**. Kết quả của nó chỉ được đưa vào context dạng thông tin (ví dụ "đơn bị từ chối: hết hàng").

**Vòng đời `blocked_actions`** — đầu mỗi lượt, trong `perceive`:
- `transient` quá `retry_at` → xóa.
- `on_change` có một thành phần `clears_on` khác `clears_snapshot` → xóa. Nhờ vậy hành động bị chặn tạm thời được xét lại khi trạng thái đổi.
- `permanent` giữ tới hết task.

**Replan trong một lượt:**

1. Có đề xuất (từ `understand` lượt này hoặc từ planner) → validate.
2. Bị validator hoặc gateway/platform từ chối → ghi outcome, cập nhật `blocked_actions`, **xóa `proposed_action`**, dựng lại `ActionSpace` và context **từ state mới nhất**, gọi planner một lần.
3. Đề xuất của replan bị từ chối tiếp → `WAIT` kèm outcome, kết thúc lượt.
4. `replans_this_turn ≤ 1` dùng chung cho mọi nguồn từ chối.

Hành động bị chặn không còn `available` trong không gian, nên LLM không thể "thử lại kiểu khác cùng hành động". Validator chỉ thu hẹp, không bao giờ nới.

**Timer `DIALOGUE_RETRY`:** `next_dialogue_at` = `retry_at` nhỏ nhất trong các entry `transient` mà `action_key` vẫn còn trong không gian (hoặc `wait_s` của đề xuất `wait`). `_sync_timers` dựng lại mỗi lượt theo mẫu sẵn có (hủy key không còn), nên timer bị hủy hoặc dời khi kế hoạch không còn phù hợp. Timer bắn mà không gian đã đổi → coi như một trigger bình thường.

### 4.9 Kích hoạt lập kế hoạch theo sự kiện

Không có luật "event không bao giờ gọi planner". Một lượt gọi planner khi **có thay đổi đáng kể** và **không có đề xuất từ `understand` trong lượt**:

| Trigger | Điều kiện |
|---|---|
| Không gian đổi | `space.signature() != state.plan_signature`. Bao trùm: đổi ghim vào/ra món hợp lệ, món hợp lệ hết hàng hoặc bị gỡ, món mới được ghim, fact/observation của món hợp lệ đổi, quyền đổi, câu hỏi được trả lời hoặc hết hạn, entry bị chặn được gỡ |
| `QUESTION_TIMEOUT` | luôn là thay đổi (câu hỏi → `timeout`) |
| `DIALOGUE_RETRY` | mốc đã tới và `action_key` vẫn có mặt |
| Phản hồi bị từ chối | replan theo 4.8 |

Không gọi planner khi: event không đổi chữ ký (giá, voucher, kho món khác, event trùng), có `Decision` cố định từ guard, chế độ `legacy`, hoặc budget không cho.

**Dồn sự kiện:** event đổi chữ ký trong lúc inbox còn mục chờ (`GraphDeps.inbox_pending() > 0`) → đặt `replan_pending = True`, không gọi LLM. Mục cuối của chuỗi (inbox rỗng) mới gọi planner một lần với state cuối. Ví dụ người bán ghim qua lại 4 món liên tục chỉ tốn một lần gọi.

Sau khi planner chạy (thành công hoặc fallback), `plan_signature` = chữ ký hiện tại, `replan_pending = False`.

Không có đề xuất và không có trigger → **giữ kế hoạch hiện tại**: câu hỏi đang chờ tiếp tục chờ, timer giữ nguyên, `WAIT reason=PLAN_UNCHANGED`. Riêng chế độ `legacy` vẫn gọi `legacy_dialogue` mỗi lượt như hiện nay.

### 4.10 Ngân sách LLM

Mọi lần gọi LLM thật đều tính: understanding, planner, replan, composer (đã tính ở `gateway.py:262`), retry thật sự gọi lại. Lần không gọi (fallback, bị lọc) thì không tính.

**Cơ chế đề xuất: token bucket theo thời gian nghe, có dự trữ cho lời đính chính.**

```
llm_budget = {tokens, capacity, refill_per_min, reserve_p0, updated_at, spent: {P0, P1}}
```

- Nạp lại theo phút **đang nghe** (Listener `listening`), không theo phút đồng hồ.
- **P0** (đính chính/phủ định/số khi đang có bằng chứng hoặc câu hỏi; trả lời câu hỏi đang mở) được tiêu tới 0.
- **P1** (lời nói liên quan khác, planner do thay đổi không gian, composer, replan) chỉ tiêu khi `tokens > reserve_p0`.
- Câu nói chuyện phiếm không qua bộ lọc nên không tốn token.
- Trần cứng: `max_llm_calls` vẫn áp dụng (giá trị mới do D5 quyết).
- Trần mỗi lượt: tối đa 4 lần gọi (understanding + planner/replan + composer), đếm ở `turn_llm_calls`. Chặn vòng replan và chi phí bất thường của một lượt.
- Hết token P0 → về luật legacy an toàn có sẵn: câu có số hoặc đính chính chưa đọc được làm fact cũ `stale` (`SPEECH_LLM_SKIPPED`). Chiều này không bao giờ tạo bằng chứng sai.

Giới hạn context: `max_chars` 4000 cho mỗi lần gọi, nên chi phí mỗi lần gọi bị chặn trên. Token thực tế ghi trace để tính chi phí/giờ ngoài Agent. Không tính tiền bên trong Agent.

**Shadow mode:** bucket riêng `shadow_budget` với lớp **P2**, không bao giờ trừ `llm_calls` hay `llm_budget`. Hành vi legacy vì vậy giống hệt khi tắt shadow. Shadow chỉ chạy lượt P0/P1; hết `shadow_budget` thì ngừng shadow, ghi `SHADOW_BUDGET_EXHAUSTED`.

**Không chốt con số ở đây.** Phase 0 đo số câu/phút và tỉ lệ qua bộ lọc trên live thật hoặc giả lập. Task 4.2 đặt giá trị ban đầu để thử (gợi ý: `capacity=30`, `refill_per_min=4`, `reserve_p0=10`), D5 chốt sau đo.

### 4.11 Đồng thời và thứ tự

- Một inbox, một worker, một lượt graph tại một thời điểm (spec 8.3). Listener, capture và STT worker chỉ ghi vào inbox.
- Thứ tự lời nói = `seq`; gap đi cùng luồng nên cũng đúng thứ tự.
- Đổi ghim đến muộn: cửa sổ 3 s (`_pinned_at_speech`).
- `proposed_action` chỉ sống trong lượt; không checkpoint qua lượt sau, xóa trước mỗi replan.
- Cổng giao dịch dùng watermark (4.3) ngay trước HTTP.

### 4.12 Quan sát

Trace mới (bảng `trace` sẵn có):
- Hiểu lời nói: `UNDERSTOOD` (acts, bị bác + lý do, lớp ưu tiên, độ trễ, token), `SEMANTIC_VETO`, `DUPLICATE_SPEECH`.
- Lập kế hoạch: `DIALOGUE_PROPOSED`, `DIALOGUE_OUTCOME` (mọi `ActionOutcome`), `REPLANNED`, `PLAN_UNCHANGED`.
- Audio: `SPEECH_GAP` (lý do, khoảng, số fact bị vô hiệu), `SPEECH_NOT_CAUGHT_UP`, `AUDIO_NOT_CAUGHT_UP`.
- Ngân sách và shadow: `BUDGET_FALLBACK`, `SHADOW_DIFF`, `SHADOW_BUDGET_EXHAUSTED`.

Telemetry `TaskWorker.get_telemetry` thêm `audio_watermark_lag_s`, `stt_pending`, `gaps`, `llm_budget`.

`console_api.describe` thuộc P1: gửi yêu cầu thêm câu mô tả cho các mã hiển thị với người mua, không tự sửa.

### 4.13 Chế độ và rollback

`Settings.dialogue_mode: Literal["legacy","shadow","adaptive"] = "legacy"` (env `DIALOGUE_MODE`, đọc lúc TaskWorker khởi động).

- `legacy`: hành vi hiện nay, cộng các sửa an toàn của Phase 1 (gap, watermark) vì chúng sửa rủi ro có thật ở mọi chế độ.
- `shadow`: chạy hiểu + lập kế hoạch bằng bucket riêng, ghi so sánh, **áp kết quả legacy**.
- `adaptive`: áp kết quả mới.

**Rollback adaptive → legacy trên checkpoint đang chạy** (đổi env, khởi động lại worker):

| Thứ adaptive để lại | Legacy xử lý |
|---|---|
| `Question.kind = clarify/reask_with_name`, `source_observation_id` | `decide`/`match_answer` không đọc `kind`; câu hỏi được chờ và hết hạn như cũ |
| `reply_deadline` đã gia hạn | Runtime dùng `Question.deadline()` ở mọi chế độ |
| Timer `DIALOGUE_RETRY` đang hẹn | `_sync_timers` không lập timer này ở `legacy`, nên timer bị hủy khi khởi động; nếu timer đã nằm trong inbox thì nhánh timer lạ là no-op (`TIMER_DIALOGUE_RETRY`) |
| `blocked_actions`, `plan_signature`, `llm_budget` | Bị bỏ qua |
| Fact từ nhiều lượt (`evidence_event_id = "s_a+s_b"`) | `constraints` đọc fact theo `status`/`source` như mọi fact khác |
| `pending_approx` có `confirm_quote` | Đường `CONFIRM_APPROX_FACT` sẵn có, trường thừa bị bỏ qua |

**Rollback mã** (về commit trước khi đổi) với checkpoint mới: được, vì state mới là dict/list thuần và trường mới của `Question` bị Pydantic bỏ qua. Task 2.1 phải kiểm bằng serde thật.

## 5. Ảnh hưởng

| Hạng mục | Ảnh hưởng |
|---|---|
| API Contract | Không |
| DB nền tảng | Không |
| DB Agent | Không đổi schema; thêm `reason_code` mới trong `trace` |
| Checkpoint | Trường tùy chọn dạng dict; không thêm class vào allowlist |
| Console | Mã lý do mới; `recent_speech` giữ |
| Thư viện | Không thêm |
| Env | `DIALOGUE_MODE`, `SEGMENT_QUEUE_MAX`, `STT_TIMEOUT_S`, các tham số budget |
| Chi phí | Theo bucket; đo ở Phase 0/6 |

## 6. Rủi ro còn lại

| Rủi ro | Mức | Giảm |
|---|---|---|
| LLM hiểu sai nghĩa mà quote vẫn khớp | Cao | Kiểm 4–7 mục 4.5; đo semantic accuracy riêng; FEAR = 0 là cổng |
| Gán sai món hoặc nhầm số giữa hai món | Cao | Cửa sổ gán, `SAME_NUMBER_TWO_ITEMS`, `CONFLICTING_ACTS` |
| STT nghe nhầm số (giọng thật) | Cao, **chưa đo** | Phase 0; thẻ ở `confirm_first`; D4 |
| Gap làm mất nhiều bằng chứng hợp lệ (live hay rớt mạng) | Trung bình | Chiều an toàn; đo tỉ lệ gap; D7 |
| Cổng watermark làm chậm hoặc chặn đặt đơn | Trung bình | Giới hạn 45 s, thẻ giữ lại; đo p95 |
| Budget sai làm hết P0 | Trung bình | Dự trữ P0; fallback legacy an toàn |
| Planner chọn chiến lược kém (hỏi thừa) | Trung bình | Unnecessary Question Rate là cổng; giới hạn hỏi không đổi |
| Đính chính trong lúc `ORDERING` | Thấp | Giới hạn đã biết; người mua huỷ |
| Rollback hỏng checkpoint | Thấp | State dạng dict; test 2.1 và 6.3 |

## 7. Đánh giá và tiêu chí nghiệm thu

**Đo tách lớp:**
- (1) STT: WER và độ đúng số trên giọng thật.
- (2) Hiểu ngữ nghĩa: độ đúng `kind` của act trên transcript chuẩn.
- (3) Gán món: Product Attribution Error.
- (4) Độ tin cậy bằng chứng: FEAR, Precision/Recall của fact.
- (5) Hội thoại: Dialogue Task Success, Unnecessary Question Rate, Replanning Success.
- (6) Hiệu năng: speech→decision p50/p95, audio watermark lag, LLM calls/task, LLM calls/giờ nghe, chi phí/giờ.

**Baseline phản ánh đúng legacy.** Đo legacy như nó đang chạy, kể cả khi có false acceptance. Baseline là số để so, không phải cổng; không yêu cầu legacy hoàn hảo mới được làm tiếp.

**Ba bộ dữ liệu tách biệt:**
- Bộ phát triển: ca có nhãn dùng cho test, được xem khi viết mã.
- **Bộ giữ riêng (held-out):** ≥ 40 ca do người khác viết hoặc lấy từ transcript live thật. Không đưa vào prompt, fixture hay `_DeterministicScenarioLlm`; chỉ chạy ở Phase 6, không chỉnh prompt theo nó. Prompt không chứa ví dụ từ hai bộ.
- Bộ giọng thật: ≥ 60 câu, ≥ 3 người nói.

**Cổng chuyển mặc định sang `adaptive`** (LLM thật; đề xuất, cần duyệt):
1. Mọi test hiện có xanh ở `legacy` và `adaptive`.
2. FEAR = 0 trên ca `critical` của bộ phát triển **và** bộ held-out; FEAR adaptive ≤ FEAR legacy trên toàn bộ.
3. Product Attribution Error ≤ 1 %; Critical Attribute Error = 0 trong kịch bản có đặt đơn.
4. Recall fact ≥ legacy + 15 điểm % trên ca nhiều lượt của bộ held-out; Precision ≥ 0,98.
5. Unnecessary Question Rate ≤ legacy.
6. Speech→decision p95 ≤ 4 s; audio watermark lag p95 ≤ 3 s trong 30 phút nghe.
7. Không phiên nào vượt `max_llm_calls`; không lượt P0 nào bị từ chối vì budget trong 60 phút nghe giả lập.
8. Rollback adaptive → legacy trên checkpoint đang chạy đúng như bảng 4.13 (Task 6.3).

## 8. Quyết định cần duyệt lần cuối

| # | Quyết định | Đề xuất |
|---|---|---|
| D0 | Sở hữu: specs/plans của Lead, mã Agent của P3 (OWNERSHIP.md) | Lead và P3 duyệt trước khi code; Lead thêm Task ID vào TASKS.md |
| D1 | Thời điểm (code freeze 20:00 02/12, nộp 03/12) | Làm sau khi nộp; nếu trước freeze thì chỉ Task 1.1 và 1.4 (audio không bị chặn, gap vô hiệu bằng chứng) |
| D2 | Context không chứa ngân sách/ngưỡng | Giữ (AGENTS.md §6) |
| D3 | Xác nhận ngắn không bao giờ tạo fact; bỏ câu hỏi gợi ý giá trị | Duyệt (thay luật D3 của bản 1) |
| D4 | Listener lẽ ra phải nghe mà watermark là None (mất audio) | Không `auto_order`; `confirm_first` vẫn hiện thẻ kèm cảnh báo |
| D5 | Ngân sách LLM: token bucket theo phút nghe + dự trữ P0 + trần cứng | Duyệt cơ chế; con số chốt sau Phase 0 |
| D6 | Sửa spec cũ 8.4, 8.6 bước 5–6, 8.7 | Sau khi plan được duyệt |
| D7 | Gap vô hiệu bằng chứng lời nói của **mọi món** | Duyệt |
| D8 | Ngưỡng nghiệm thu mục 7 | Duyệt hoặc chỉnh |
