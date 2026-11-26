# Điều tra review kỹ thuật — LiveDeal (26/11/2026)

Đối chiếu từng nhận định của bản review với code thật (nhánh `feat/first-tasks`, commit `57343a9`), spec (`docs/superpowers/specs/2026-11-26-livedeal-agent-architecture-design.md`, viết tắt **Spec**) và hai plan (**PA** = `plans/2026-11-26-platform-agent-api.md`, **PB** = `plans/2026-11-26-livedeal-agent.md`).

**Kết luận:** `CONFIRMED` (đúng, có bằng chứng) · `PARTIAL` (đúng một phần) · `NOT_AN_ISSUE` · `RUNTIME` (cần chạy thử mới biết).
**Mức:** 🔴 chặn (phải sửa trước khi code phần liên quan) · 🟠 nên sửa trong MVP · 🟢 để sau MVP.

Phần lớn vấn đề nằm ở **thiết kế chưa code** (A2–A12, B3–B10). Code đã có: B0–B2 (Python), A0–A1 (.NET).

---

## Ba thay đổi thiết kế giải quyết nhiều vấn đề cùng lúc

Đọc phần này trước; các dòng bên dưới tham chiếu về đây.

**D1. Một hàng đợi cho mỗi task, bỏ `interrupt()`.** Mọi thứ tác động lên task (event nền tảng, câu nói người bán, timer, nút bấm của người dùng) đi vào **một hàng đợi** của `TaskWorker`; chỉ worker gọi `graph.ainvoke`. Xác nhận đơn không dùng `interrupt()`: graph lưu thẻ xác nhận vào state, kết thúc lượt với trạng thái `AWAITING_CONFIRMATION`; khi người dùng bấm, Console đẩy event `USER_CONFIRMED`/`USER_REJECTED` vào hàng đợi. Con trỏ SSE và danh sách event đã xử lý nằm **trong state LangGraph**, nên checkpoint là nguồn sự thật duy nhất. Giải quyết: R1–R11, S2, S11.

**D2. Luồng event của AgentApi = poll + so sánh, không relay.** AgentApi poll giỏ live, voucher live và đơn của grant mỗi 1–2 giây, so với lần trước, phát event. Seq giữ trong bộ nhớ theo live. Agent mất cursor hoặc AgentApi khởi động lại → AgentApi trả `CURSOR_EXPIRED` → Agent lấy snapshot mới. Bỏ SignalR relay, Redis Stream, RabbitMQ consumer. Độ trễ 1–2 giây vẫn trong mục tiêu 3 giây. Giải quyết: S3–S9, I8, I9.

**D3. Một mã thao tác (operation ID) xuyên suốt khi đặt đơn.** Agent sinh `operationId = order:{taskId}` (một đơn tối đa cho mỗi task). AgentApi chuyển nguyên cho OrderService. OrderService có ràng buộc duy nhất trên `operationId`; gửi lại cùng mã → trả đơn đã có. Giữ tồn và trừ voucher cũng theo `operationId`, nên nhả lại nhiều lần không sai. Checkout nhận `expectedTotal` và tự từ chối nếu tổng tính lại khác. Giải quyết: P5, O1–O16.

---

## 1. Thiết kế chi tiết

### Agent Runtime & LangGraph

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| R1 | Race giữa `ainvoke`, `aupdate_state`, `Command(resume)` khi worker và Console cùng chạm một thread | CONFIRMED | PB B7: worker gọi `ainvoke`/`aupdate_state`, Console gọi `runtime.resume` trực tiếp (PB:198, PB:216). Hai coroutine chạy cùng `thread_id`, không có khoá | 🔴 | D1 |
| R2 | Dùng Task Event Inbox + một TaskWorker | CONFIRMED (nên làm) | Như R1 | 🔴 | D1 |
| R3 | Một node `wait_event` với `interrupt()` chung | NOT_AN_ISSUE nếu theo D1 | D1 bỏ `interrupt()`; graph kết thúc mỗi lượt và chờ event mới ở hàng đợi | — | Không cần |
| R4 | Cập nhật World Model khi graph đang dừng ở `interrupt()` | CONFIRMED | PB B7: event đến khi đang interrupt được ghi bằng `aupdate_state` riêng, rồi worker tự `resume(approve=False)` — hai đường cập nhật state | 🔴 | D1: không còn trạng thái "đang dừng" |
| R5 | Side effect chạy lại khi resume node có `interrupt()` | PARTIAL | LangGraph chạy lại node từ đầu khi resume. PB đặt `add_to_cart` ở node riêng trước `confirm` nên không lặp; nhưng node `confirm` quote lại sau resume, và `ask_user` cập nhật quyền sau resume — đúng ý. Rủi ro chỉ khi ai đó thêm lệnh trước `interrupt()` | 🟢 | D1 loại bỏ hẳn |
| R6 | Khôi phục task, câu hỏi chờ, thẻ xác nhận, timer sau restart | PARTIAL | Checkpoint giữ câu hỏi và thẻ. Timer chỉ là asyncio task (PB:197) → mất khi restart | 🟠 | Khi worker khởi động, tạo lại timer từ `asked_at`/`card.expires_at` trong state |
| R7 | Nhất quán giữa checkpoint, `tasks`, `processed_events`, `sse_cursor` | CONFIRMED | PB B7: ghi `processed_events` + `sse_cursor` (bảng SQLAlchemy, `db.py`) **sau** `ainvoke` (checkpointer, kết nối khác) — hai giao dịch. Crash ở giữa → event xử lý hai lần hoặc cursor lùi | 🔴 | D1: cursor và id event đã xử lý nằm trong state graph; bỏ bảng `processed_events`; bảng `tasks` chỉ giữ tóm tắt cho Console |
| R8 | Trùng trách nhiệm quản lý trạng thái giữa LangGraph và TaskWorker | CONFIRMED | Như R7; thêm `status` có ở cả bảng `tasks` lẫn state | 🟠 | State graph là nguồn sự thật; `tasks.status` là bản sao chỉ để liệt kê |
| R9 | Serialize Pydantic/WorldModel trong checkpoint | RUNTIME | `models.py` toàn Pydantic v2; `WorldModel` định nghĩa là dataclass (PB B5). Serializer mặc định của LangGraph xử lý được Pydantic, dataclass có tuple lồng thì chưa chắc | 🟠 | Một test: lưu và đọc lại state qua `AsyncPostgresSaver` thật; nếu lỗi, đổi `WorldModel` sang Pydantic |
| R10 | `Deps` trong config có ảnh hưởng checkpoint/tracing | PARTIAL | `configurable` không vào checkpoint. LangSmith có thể ghi metadata của config. LangSmith tắt mặc định (PB:24) | 🟢 | Giữ `Deps` ngoài config: biến của worker truyền qua closure khi build graph |
| R11 | Người dùng dừng hoặc thu hồi grant khi Agent đang gọi LLM/tool | PARTIAL | PB policy bước 1 xử lý **lượt sau**; lượt đang chạy vẫn có thể gọi tool. Nền tảng chặn tool khi grant bị thu hồi (401) | 🟠 | ToolGateway kiểm cờ `stopped` trong state ngay trước mỗi tool có side effect; nền tảng là lớp chặn cuối |

### SSE & xử lý event

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| S1 | Tách `received_cursor` và `committed_cursor` | NOT_AN_ISSUE trong tiến trình; CONFIRMED khi restart | `platform_client.py:153` cập nhật cursor trước `yield`, nhưng async generator chỉ chạy tiếp khi event trước đã được tiêu thụ, nên trong một tiến trình received = processed. Khi restart, worker dùng cursor đã lưu (R7) | 🟠 | D1: cursor đã commit nằm trong state |
| S2 | Atomic giữa xử lý event, checkpoint và cursor | CONFIRMED | Như R7 | 🔴 | D1 |
| S3 | Snapshot ban đầu khi Agent bắt đầu theo dõi live đang diễn ra | CONFIRMED | PB B7 chỉ mở `stream_events` từ `sse_cursor` (None lần đầu); Spec 6.5 chỉ phát event mới. Agent không biết giỏ hiện tại | 🔴 | Lượt đầu tiên: `get_live` + `get_cart` → WorldModel. `GET /cart` trả thêm `cursor` hiện tại; SSE mở từ cursor đó |
| S4 | Race giữa lấy snapshot và subscribe | CONFIRMED | Như S3 | 🔴 | Như S3: cursor đi kèm snapshot |
| S5 | Resync khi cursor hết hạn / buffer hết TTL | CONFIRMED | Spec 6.5 có TTL 1 giờ nhưng không nói khi cursor quá cũ | 🔴 | D2: `CURSOR_EXPIRED` → Agent lấy snapshot lại |
| S6 | Mất event khi SignalR phía AgentApi rớt | CONFIRMED (theo thiết kế cũ) | PA A9: relay SignalR, poll chỉ là dự phòng cho giá/tồn | 🟠 | D2: không dùng SignalR relay |
| S7 | Redis `INCR` và `XADD` không atomic | CONFIRMED (thiết kế cũ) | PA A9: `seq = INCR riêng` + Stream | 🟢 | D2: seq trong bộ nhớ một tiến trình |
| S8 | Dedupe theo `(liveProductId, entityVersion)` bỏ nhầm event khác loại | CONFIRMED | PA A9 `CartPoller`: cùng một version có thể vừa đổi giá vừa đổi tồn | 🟠 | D2: một loại event `LIVE_PRODUCT_CHANGED` mang toàn bộ item mới |
| S9 | Event sai thứ tự, cũ, replay nhiều lần | NOT_AN_ISSUE (thiết kế) | PB B5: bỏ event có `entity_version` cũ; dedupe theo `event_id` | 🟢 | Giữ; có test `test_stale_entity_version_ignored` |
| S10 | Timer và hành động người dùng xử lý tuần tự với event nền tảng | CONFIRMED | Timer vào hàng đợi (PB:197) nhưng nút bấm đi thẳng `resume` | 🔴 | D1 |
| S11 | At-least-once + xử lý idempotent | PARTIAL | Thiết kế đã dedupe nhưng không nói rõ mô hình giao nhận | 🟢 | Ghi một câu vào Spec 6.5 |
| S12 | Đánh giá lại cả catalog sau mỗi event gây gọi API thừa | CONFIRMED | PB B7: `evaluate` mọi item; PB B3: tối đa 5 quote **mỗi item mỗi lần gọi** | 🟠 | Chỉ đánh giá item bị event chạm tới; cache quote theo `(live_product_id, version, voucher)` trong state |

### AI Engineering & Perception

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| I1 | Trích sai từ câu phủ định, mơ hồ, so sánh, nhiều thông số | CONFIRMED | PB B5 schema `{attribute, value, unit, quote}`; kiểm câu trích + số có trong câu không bắt được "không phải 5 lít", "tầm 5 lít", "to hơn bản 4 lít" | 🔴 | Thêm một trường `certainty: exact \| approx \| negated`; chỉ `exact` thành fact; test với câu phủ định và so sánh |
| I2 | Câu trích nguyên văn chưa đủ chứng minh đúng nghĩa | PARTIAL | Như I1 | 🟠 | Như I1 |
| I3 | Thêm `assertion`, `precision`, `subject_relation` | PARTIAL | Cần một trường (I1); `subject_relation` đã do `resolve_product` lo | 🟢 | Chỉ thêm `certainty` |
| I4 | Chuẩn hoá đơn vị (ml→lít, năm→tháng, g→kg) | CONFIRMED | PB B5 chỉ xử lý số chữ và dấu phẩy, không đổi đơn vị | 🟠 | Bảng đổi đơn vị nhỏ trong code theo từng key ở `KNOWN_SPEC_KEYS` |
| I5 | Điều kiện cứng ngoài `KNOWN_SPEC_KEYS` bị bỏ mà task vẫn chạy | PARTIAL | PB B4 đưa key lạ vào `clarifications`; PB B8 vẫn cho `start` | 🟠 | Không cho start khi còn `clarifications`; người dùng xoá điều kiện đó hoặc sửa câu |
| I6 | Thiếu toán tử `>` và `<` | CONFIRMED | `models.py:16` `op: Literal[">=", "<=", "==", "in"]` | 🟢 | Thêm `>`/`<` vào Literal và `_check` (vài dòng) |
| I7 | Mâu thuẫn giữa câu tự nhiên và form | PARTIAL | Spec 8.1: tiền, số lượng lấy từ form; câu "dưới 1 triệu" bị bỏ qua im lặng | 🟢 | Parser trả clarification khi câu có số tiền khác ô giá |
| I8 | Luồng làm rõ, sửa, duyệt task | PARTIAL | Có draft → start; không có sửa draft | 🟢 | Sửa = tạo draft mới |
| I9 | Category match bằng từ khoá kém với viết tắt, đồng nghĩa | CONFIRMED | `constraints.py:82` đòi mọi từ của query có trong tên và cùng từ đầu | 🟠 | Danh sách category cố định (theo catalog mẫu A11); parser chọn trong danh sách; sản phẩm có `attributes.category`; khớp tên chỉ là dự phòng |
| I10 | Alias dictionary thay cho đủ từ khoá | PARTIAL | Như I9 | 🟢 | Như I9 là đủ |
| I11 | Fact gắn theo `product_id` nhầm giữa biến thể | CONFIRMED | `models.py:86` `Fact.product_id`; `constraints.py:54` so `f.product_id == item.product_id`. Hai biến thể Đen/Trắng của cùng sản phẩm dùng chung fact màu | 🔴 | Khoá mọi thứ theo `live_product_id` (mỗi dòng giỏ live = một sản phẩm + biến thể) |
| I12 | Dùng `live_product_id` làm khoá ứng viên | CONFIRMED | Như I11 | 🔴 | Như I11 |
| I13 | Định danh sản phẩm không thống nhất giữa Fact, Question, Evaluation, Offer, Card | CONFIRMED | `Question.live_product_id` (`models.py:122`) khác `Fact.product_id` | 🔴 | Như I11 |
| I14 | Người bán chuyển sản phẩm trước khi trả lời | CONFIRMED | PB B5 `resolve_product`: không nhắc tên → sản phẩm ghim lúc nói → câu trả lời về món cũ gắn nhầm món mới | 🟠 | Câu hỏi luôn có tên sản phẩm; nếu sản phẩm ghim lúc nói ≠ sản phẩm của câu hỏi đang chờ và người bán không nhắc tên → không gắn, hỏi lại có tên |
| I15 | Nhầm khi nhiều Agent cùng hỏi hoặc nhiều câu hỏi chờ | NOT_AN_ISSUE / PARTIAL | Fact gắn theo sản phẩm, không theo người hỏi: mọi Agent cùng dùng được một câu trả lời. Nhiều câu chờ cùng sản phẩm: `match_answer` lấy câu mới nhất, nhưng fact vẫn đúng theo thuộc tính | 🟢 | Giữ |
| I16 | Bắt buộc `replyToMessageId` | NOT_AN_ISSUE | Chat không còn là bằng chứng; trả lời bằng giọng nói không có reply id | — | — |
| I17 | Trả lời đến sau `reply_timeout_s` | NOT_AN_ISSUE | PB B5: mọi `SELLER_SPEECH` đều được trích fact, không phụ thuộc câu hỏi còn mở | 🟢 | Ghi rõ trong PB |
| I18 | Hai fact mâu thuẫn và người bán đính chính | CONFIRMED | `constraints.py:58` mọi khác biệt → UNKNOWN; người bán nói "à nhầm, 6 lít" → kẹt UNKNOWN mãi | 🟠 | Với `seller_speech`: câu sau thay câu trước (đánh dấu fact cũ `stale`). Chỉ mâu thuẫn giữa thuộc tính catalog và lời nói mới là UNKNOWN + hỏi lại |
| I19 | `verified` không phân biệt người bán xác nhận và kiểm chứng độc lập | CONFIRMED (tên gọi) | `models.py` `status` | 🟢 | Đổi nhãn hiển thị: "theo catalog" / "người bán nói"; không đổi logic |
| I20 | Prompt injection từ lời người bán, mô tả, tên sản phẩm | PARTIAL | Lời nói và mô tả chỉ đi vào schema thông số, không có trường hành động (Spec 8.7). Tên sản phẩm đi vào prompt soạn câu hỏi (PB B6) | 🟠 | I21 bỏ LLM khỏi soạn câu hỏi |
| I21 | Thay Question Composer bằng mẫu cố định | **Nhóm chọn giữ AI viết** (26/11) — dùng kiểm tra đầu ra + câu dự phòng theo mẫu (spec 8.7). Đề xuất gốc: CONFIRMED (nên làm) | PB B6 đã có mẫu dự phòng `ATTRIBUTE_LABEL` | 🟠 | P0 chỉ dùng mẫu; bỏ LLM soạn câu |
| I22 | Bộ lọc câu hỏi có chặn lộ ngân sách, SĐT | PARTIAL | Regex trong PB B6; với I21 câu hỏi không chứa dữ liệu người dùng | 🟢 | Hết vấn đề khi dùng mẫu |
| I23 | Đếm `max_llm_calls` và giữ sau restart | CONFIRMED | PB B4 đếm trong `LlmGateway` (bộ nhớ) | 🟢 | Đếm trong state graph |
| I24 | Timeout, retry, fallback khi LLM lỗi | PARTIAL | PB B4: lỗi → `None`; không có timeout | 🟠 | Timeout 20 giây, thử lại 1 lần; `None` → không fact, ghi trace |
| I25 | `with_structured_output` khác nhau giữa Gemini và OpenAI | RUNTIME | Chưa chạy model thật | 🟠 | Chốt một provider; chạy bộ câu thật (I26) |
| I26 | Đánh giá trích xuất tiếng Việt bằng model thật | CONFIRMED (thiếu) | Plan chỉ có FakeLlm | 🟠 | Dùng 20 câu thu âm của B-S, chạy qua STT + LLM thật, đo tỉ lệ đúng fact |

### Constraint Engine & Decision Policy

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| C1 | Tổng hợp PASS/FAIL/UNKNOWN khi nhiều điều kiện | NOT_AN_ISSUE | `constraints.py` trả từng phần; PB B3 `rank_candidates` chỉ nhận ứng viên mọi phần PASS | — | — |
| C2 | Budget luôn UNKNOWN trước khi có quote | NOT_AN_ISSUE | PB B7: chỉ quote khi category, spec, stock PASS | — | — |
| C3 | Ưu tiên sản phẩm đang ghim hay cả giỏ | PARTIAL | PB B7 đánh giá cả giỏ; Spec 8.6 không nói hỏi món nào trước → có thể hỏi món chưa được giới thiệu | 🟠 | Đánh giá cả giỏ, nhưng **chỉ hỏi về sản phẩm đang ghim** |
| C4 | Khác biệt giữa demo và logic B7 | PARTIAL | Như C3 | 🟠 | Như C3 |
| C5 | Đã có ứng viên PASS vẫn tiếp tục hỏi món khác | CONFIRMED | Spec 8.6: bước 4 (hỏi) đứng trước bước 5 (chốt) | 🟠 | Đổi thứ tự: có ứng viên đạt trong ngân sách → chốt trước, không hỏi |
| C6 | Nhiều ứng viên cùng đạt | NOT_AN_ISSUE | PB B3: tổng thấp nhất, rồi `soft_met` | — | — |
| C7 | `soft_met` vs `weight` | CONFIRMED | `models.py:18` có `weight`, không ai dùng | 🟢 | Xoá `weight` |
| C8 | Hết lượt hỏi mà vẫn UNKNOWN | PARTIAL | Spec 8.7 có "báo người dùng" nhưng không nói tiếp theo làm gì | 🟢 | Báo một lần, tiếp tục nghe (người bán có thể tự nói) |
| C9 | Live kết thúc mà không có ứng viên | PARTIAL | `LIVE_ENDED` → STOP; không có tin nhắn kết luận | 🟢 | Thông báo cuối: lý do từng ứng viên bị loại |
| C10 | Điều kiện dừng | NOT_AN_ISSUE | Spec 8.3 có đủ | — | — |
| C11 | Nhiều thẻ xác nhận cho cùng một offer | PARTIAL | Policy bước 2 chờ khi đang có thẻ, nhưng chưa ghi rõ chặn `ADD_AND_CONFIRM` | 🟢 | Ghi rõ: đang có thẻ thì không tạo thẻ mới, chỉ thay thẻ khi offer đổi |
| C12 | Đặt đơn tiếp sau khi đã ORDERED | CONFIRMED | Spec 8.3 ORDERED → kết thúc, nhưng worker vẫn nhận event; policy không có dòng "đã ORDERED thì không đặt" | 🟠 | `decide` trả STOP khi đã ORDERED; D3 khoá một đơn mỗi task ở nền tảng |
| C13 | Thiếu `ORDER_RESULT_UNKNOWN` khi đặt đơn timeout | CONFIRMED | `platform_client.py` hết retry → `NETWORK_ERROR`; PB B7 không xử lý | 🔴 | D3: thử lại với **cùng** `operationId` cho đến khi có kết quả rõ ràng; trong lúc đó trạng thái `ORDERING` |
| C14 | Đối soát trước khi đặt đơn mới | CONFIRMED | Như C13 | 🔴 | D3 |
| C15 | `auto_order`/`confirm_first` và quyền | PARTIAL | `confirm_first` mà không có quyền `place_order`: chưa định nghĩa | 🟢 | `auto_order` bắt buộc quyền đặt đơn; `confirm_first` không có quyền đặt đơn = chỉ đề xuất |

### Pricing & Voucher

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| P1 | `priceVersion` không đại diện voucher, ship | PARTIAL | PA:167 `PriceVersion` = nối version sản phẩm. Nhưng A10 kiểm thêm `Total == expectedTotal`, nên tiền vẫn được bảo vệ | 🟢 | Giữ; dựa vào so tổng tiền |
| P2 | Dùng Quote ID / Offer Snapshot | PARTIAL | Như P1 | 🟢 | Không cần |
| P3 | Version đổi do ghim/tồn mà giá không đổi | CONFIRMED | PA:124 tăng version khi đổi `IsPin` → người bán ghim món khác làm hỏng thẻ xác nhận | 🟠 | Không tăng version khi ghim; thẻ xác nhận so tổng tiền thay vì version |
| P4 | Voucher/ship đổi mà version giữ nguyên | NOT_AN_ISSUE | Như P1: tổng tiền khác → từ chối | — | — |
| P5 | Xác nhận báo giá cũ khi giá mới vẫn trong ngân sách nhưng khác | CONFIRMED | PB B7: khi confirm chỉ hủy thẻ nếu `price_version` khác **hoặc** vượt ngân sách → voucher hết làm tổng tăng mà version giữ nguyên → đặt với tổng người dùng chưa thấy | 🔴 | Confirm chỉ đặt khi tổng mới **bằng** tổng trên thẻ; khác → thẻ mới |
| P6 | Voucher hết hạn mà không có event | PARTIAL | Thẻ có `expires_at`, confirm quote lại → P5 bắt được | 🟢 | Console hiện thời hạn thẻ |
| P7 | Thêm giỏ làm đổi version | NOT_AN_ISSUE | Giỏ người dùng tách khỏi `LivestreamProduct` | — | — |
| P8 | Giới hạn 5 quote là mỗi sản phẩm hay mỗi lượt | CONFIRMED (mơ hồ) | PB:121 "mỗi lần gọi" `choose_best_offer` (mỗi item) | 🟠 | Tối đa 5 quote **mỗi lượt**, chỉ cho ứng viên đạt hết điều kiện, + cache (S12) |
| P9 | Quote API bị gọi quá nhiều | CONFIRMED | Như S12, P8 | 🟠 | Như S12 |
| P10 | Cache quote, chỉ quote lại khi cần | CONFIRMED (nên làm) | Như S12 | 🟠 | Như S12 |
| P11 | Chọn 4 voucher nào khi có nhiều hơn | CONFIRMED | PB B3 không nêu thứ tự | 🟢 | Sắp theo mức giảm lý thuyết lớn nhất |
| P12 | Nhất quán giữa chọn voucher, claim, scope, checkout | PARTIAL | PA A4/A5 không nói voucher công khai có phải claim trước khi dùng | 🟠 | Voucher công khai dùng được không cần claim; claim chỉ để lưu ví. Agent không cần claim trong luồng chính |
| P13 | Dùng voucher cá nhân của người khác hoặc của live khác | NOT_AN_ISSUE (thiết kế) | PA A5 có test `Quote_VoucherOtherAccount`, `Quote_VoucherOtherLive` | — | — |
| P14 | Voucher hết lượt giữa quote và đặt | NOT_AN_ISSUE (thiết kế) | PA A5: trừ lượt có điều kiện → `VOUCHER_EXHAUSTED` | — | Agent coi như giá đổi |
| P15 | Giới hạn dùng voucher theo tài khoản | CONFIRMED | Thiết kế không có; một tài khoản dùng một mã công khai nhiều lần | 🟢 | Mỗi tài khoản một lần mỗi voucher; với một task mỗi tài khoản (F6) rủi ro thấp |
| P16 | Tiền nguyên VND và làm tròn voucher phần trăm | CONFIRMED | PA A5 không nêu cách làm tròn | 🟢 | Làm tròn xuống đồng; ghi vào PA A5 |

### Order, Cart & Transaction

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| O1 | TOCTOU giữa AgentApi kiểm quote và OrderService tạo đơn | CONFIRMED | PA A10: AgentApi quote lại, so `expectedTotal`, rồi mới gọi checkout; checkout (A5) tính lại độc lập | 🔴 | D3: `expectedTotal` đi tới checkout; checkout từ chối nếu khác |
| O2 | OrderService tạo đơn theo giá mới vượt ngân sách | CONFIRMED | Như O1 | 🔴 | Như O1 |
| O3 | Truyền giá trị kỳ vọng tới nơi tạo đơn | CONFIRMED (nên làm) | Như O1 | 🔴 | Như O1 |
| O4 | Reserve chỉ kiểm số lượng, không kiểm giá/version | CONFIRMED | PA A3: `WHERE Stock >= @q` | 🟠 | Thêm `AND "Version" = @expectedVersion` (một điều kiện) |
| O5 | Reserve đồng thời với người bán đổi giá | CONFIRMED | Như O4 | 🟠 | Như O4 |
| O6 | Giao dịch phân tán giữa ba service | CONFIRMED | PA A5 ghi rõ đây là "giữ có điều kiện + nhả bù" | 🟠 | D3; chấp nhận không có saga |
| O7 | OrderService chết sau reserve, trước tạo đơn | CONFIRMED | Như O6 | 🟠 | D3: tạo đơn trạng thái `Pending` có `operationId` **trước**, rồi reserve, rồi apply voucher; gửi lại cùng mã thì làm tiếp phần dở. Tồn bị giữ treo nếu không ai gửi lại: chấp nhận cho demo, ghi rủi ro |
| O8 | Chết sau trừ voucher, chưa lưu đơn | CONFIRMED | Như O7 | 🟠 | Như O7 |
| O9 | Reservation ID, bù trừ tối giản | CONFIRMED (nên làm) | Như O7 | 🟠 | Như O7 — dùng `operationId`, không xây saga |
| O10 | Reserve, release, bù voucher chạy nhiều lần | CONFIRMED | PA A3 `release` cộng tồn mỗi lần gọi | 🟠 | Ghi nhận reserve theo `operationId`; release chỉ nhả một lần |
| O11 | Kiểm và tăng `maxOrdersPerDay` không atomic | CONFIRMED | PA A10: đếm `grant_orders` rồi mới checkout | 🟢 | Khoá dòng grant (`SELECT … FOR UPDATE`) khi đặt đơn; với F6 hầu như không xảy ra |
| O12 | Hai người mua chiếc cuối | NOT_AN_ISSUE (thiết kế) | PA A3 reserve có điều kiện + script đua | — | — |
| O13 | Hai người dùng lượt voucher cuối | NOT_AN_ISSUE (thiết kế) | PA A5 apply có điều kiện | — | — |
| O14 | Cùng `Idempotency-Key` gửi đồng thời | CONFIRMED | PA A10 `IdempotencyFilter`: tra rồi xử lý → hai request cùng qua | 🟠 | Chèn key trước (ràng buộc duy nhất), request thứ hai nhận 409 `IN_PROGRESS` |
| O15 | OrderService tạo đơn nhưng AgentApi chết trước khi lưu response | CONFIRMED | Như O14 | 🔴 | D3 |
| O16 | Operation ID xuyên suốt + unique tại nơi tạo đơn + xác minh sau timeout | CONFIRMED (nên làm) | — | 🔴 | D3 |
| O17 | `priceVersion` trong khoá đặt đơn gây đơn trùng | CONFIRMED | PB:175 `order:{task_id}:{live_product_id}:{price_version}`: giá đổi → khoá mới → đơn thứ hai | 🔴 | D3: `order:{task_id}` |
| O18 | Thêm giỏ bắt buộc hay tùy chọn | CONFIRMED (không nhất quán) | Spec 8.2 thêm giỏ rồi đặt; checkout không đọc giỏ (`CreateLiveCartOrderDto.CartItems` do client gửi) → giỏ chỉ để hiển thị | 🟠 | Thêm giỏ chỉ ở `confirm_first` để người dùng nhìn thấy; đặt đơn luôn từ `items` |
| O19 | Spec và B7 khác nhau về thêm giỏ | CONFIRMED | Như O18 | 🟠 | Như O18 |
| O20 | Agent xoá nhầm món người dùng tự thêm | PARTIAL | PB B6 xoá theo `item_id`; nếu món đã có trong giỏ, thêm vào sẽ gộp số lượng | 🟢 | Món đã có trong giỏ người dùng → Agent không thêm, không xoá |
| O21 | Hai task cùng tài khoản sửa một giỏ | CONFIRMED | Cho phép 2 task mỗi tài khoản | 🟢 | F6 |
| O22 | Huỷ đơn trả đúng tồn và voucher | NOT_AN_ISSUE (thiết kế) | PA A6 | — | — |
| O23 | Sự kiện huỷ trùng làm hoàn nhiều lần | NOT_AN_ISSUE (thiết kế) | PA A6 "chỉ xử lý mỗi `orderId` một lần" | — | — |
| O24 | Race giữa huỷ đơn và đổi trạng thái đơn | PARTIAL / RUNTIME | `CancelOrderCommandHandler.cs:53` kiểm trạng thái rồi mới ghi (đọc-rồi-ghi, không có điều kiện ở câu UPDATE) | 🟢 | Demo không có luồng đổi trạng thái tự động nhanh; để sau |

### Security & Authorization

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| X1 | `agent_grants` thiếu `token_hash` | CONFIRMED | Spec:185 liệt kê cột, không có hash token | 🔴 | Thêm cột `token_hash` (duy nhất) |
| X2 | Exchange code atomic, dùng một lần | PARTIAL | PA A7 có test dùng hai lần; chưa nói cách làm | 🟠 | `UPDATE connect_codes SET used_at=now() WHERE code_hash=@h AND used_at IS NULL AND expires_at>now()`; 0 dòng → 400 |
| X3 | Replay code, CSRF trong luồng kết nối | PARTIAL | `state` kiểm ở Console (PB B8 test); authorize gọi bằng JWT trong header nên không bị CSRF | 🟢 | Đủ với X2 |
| X4 | Claim `agent=true` không khớp `InternalJwt.ForAccount` | CONFIRMED | PA:106 đòi `agent=true`; PA:219 token chỉ có `id`, `role` | 🔴 | `InternalJwt` luôn có claim `agent=true` |
| X5 | Issuer, audience, hạn, quyền của JWT nội bộ | PARTIAL | Ký bằng `JwtSettings` chung → service nào cũng tin; hạn 5 phút | 🟢 | Giữ; X6 chặn đường vào |
| X6 | Endpoint nội bộ lộ ra qua Ocelot | CONFIRMED | `ocelot.json:1081` `/api/livestream-products/{everything}`, `:1173` `/api/livestream-chat/{everything}`, `:1055` `/api/livestreams/{everything}`, `:806` `/api/orders/{everything}` — mọi endpoint mới dưới các tiền tố này (reserve, release, agent-message, listen-token) gọi được từ Internet | 🔴 | Đặt endpoint nội bộ dưới tiền tố `/internal/...` (Gateway không route) **và** đòi claim `agent=true` |
| X7 | Client giả `senderType`, `AsAgent` | NOT_AN_ISSUE | Chat không còn là bằng chứng; cờ Agent chỉ đặt qua endpoint nội bộ | — | — |
| X8 | Thêm quyền task lúc chạy vượt scope grant | CONFIRMED | PB B7 `ask_user` cập nhật `task.permissions` không kiểm scope | 🟢 | Console chỉ cho bật quyền có trong scope; nền tảng vẫn chặn |
| X9 | Grant thu hồi giữa lúc kiểm và giao dịch | PARTIAL | Cửa sổ rất nhỏ | 🟢 | Để sau |
| X10 | Kiểm chủ sở hữu `addressId`, `orderId`, `taskId`… | CONFIRMED | `CreateLiveCartOrderCommandHandler.cs:58` lấy địa chỉ bằng token `"system"`, không kiểm chủ; PA A10 nhận `addressId` từ Agent | 🟠 | AgentApi bỏ `addressId` khỏi request, tự dùng địa chỉ mặc định của tài khoản grant |
| X11 | Link shop không khớp shop của live | CONFIRMED | PB B8 không đối chiếu | 🟢 | Từ chối draft khi shop khác |
| X12 | Vượt rate limit comment bằng nhiều grant | CONFIRMED | PA:238 khoá theo `(grantId, liveId)` | 🟢 | Khoá theo `(accountId, liveId)` |
| X13 | Cookie phiên Console | PARTIAL | PB B8 "cookie phiên ký", chưa nêu cờ | 🟠 | `HttpOnly; Secure; SameSite=Lax`; API chỉ nhận JSON |
| X14 | Lộ token, key, PII trong trace/log/LangSmith | PARTIAL | LangSmith tắt mặc định; trace ghi `data` tùy ý | 🟢 | Không ghi token và địa chỉ vào trace; giữ LangSmith tắt |
| X15 | Endpoint, dữ liệu do `DEMO_MODE` bật | PARTIAL | `DemoMode.cs`: bỏ xác thực email, bỏ duyệt, bỏ gói thành viên; bản public cho ai cũng tạo tài khoản | 🟠 | Rate limit đăng ký ở Gateway; bản deploy chỉ phục vụ demo |
| X16 | Người ngoài tiêu tốn LLM hoặc spam comment | PARTIAL | Có giới hạn mỗi task và 10 task toàn hệ thống, nhưng không có giới hạn theo ngày | 🟠 | Biến môi trường ngân sách LLM mỗi ngày; hết thì từ chối task mới |
| X17 | Giới hạn task đồng thời có atomic | NOT_AN_ISSUE | Một tiến trình Agent, Supervisor đếm trong bộ nhớ dưới một khoá | — | — |

### API Contract & nhất quán tài liệu

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| K1 | Endpoint spec vs client | CONFIRMED | `platform_client.py:87` còn `get_chat` (spec đã bỏ); thiếu `get_media_token`, `get_my_cart` | 🟠 | Sửa client khi làm B5 |
| K2 | snake_case Python vs camelCase .NET | NOT_AN_ISSUE | `models.py` dùng `alias_generator=to_camel`; test client parse camelCase | — | — |
| K3 | Alias, enum, nullable, envelope | RUNTIME | Chỉ test với dữ liệu giả | 🟠 | K11 |
| K4 | `get_cart` vs `get_my_cart` | CONFIRMED | Như K1 | 🟢 | Như K1 |
| K5 | POST nào cần `Idempotency-Key` | CONFIRMED | `platform_client.py:62` gửi key ngẫu nhiên cho mọi POST; PA A10 lưu mọi key 24 giờ → `/quote`, `/links/resolve` làm phình bảng vô ích | 🟢 | Chỉ bắt key ở comment, giỏ, đặt đơn, huỷ, claim |
| K6 | Bảng `facts`, `questions` trong Spec vs state LangGraph | CONFIRMED | Spec:462–463 còn hai bảng; PB B0 nói nằm trong state | 🟢 | Xoá hai dòng khỏi Spec 8.8 |
| K7 | Thiếu hạn task trong model | CONFIRMED | Spec:333 có "Hạn task"; `ShoppingTask` không có | 🟢 | Thêm `deadline_at: datetime \| None` |
| K8 | Callback OAuth vs prefix `/api` | CONFIRMED | Spec 6.2 `…/connect/callback`; PB B8 route dưới `/api` và có thêm trang Next `connect/callback` | 🟢 | Một đường: `redirect_uri = …/api/connect/callback`; bỏ trang Next |
| K9 | Số task tham chiếu sai | CONFIRMED | Spec mục 7 đặt tên việc backend là **B1–B13**, trùng tiền tố với task **B0–B10** của Plan B (vd "B6" vừa là comment Agent vừa là Tool gateway) | 🟠 | Đổi việc backend trong Spec mục 7 thành **BE1–BE13** |
| K10 | Lịch Spec vs phụ thuộc Plan | CONFIRMED | Spec 12: SSE (A9) ngày 28 nhưng PA đặt A9 cần A3, A4 (ngày 29) | 🟠 | Với D2, A9 chỉ cần A8; voucher event thêm khi A4 xong |
| K11 | OpenAPI + contract test chung | PARTIAL | Hai nhóm viết hai phía song song | 🟠 | Không cần OpenAPI đầy đủ: một file `docs/contract/agent-api-examples.json` (request/response mẫu mỗi endpoint), test Python dùng nó với respx, test .NET so response thật với nó |

---

## 2. Phạm vi triển khai

### Hạ tầng

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| H1 | Repo có chạy được không | NOT_AN_ISSUE | A0 đã chạy: đăng ký, tạo shop, tạo + bắt đầu live, người mua vào xem (commit `d7680b2`) | — | — |
| H2 | Service nào bắt buộc | NOT_AN_ISSUE | Đang chạy 6 service + Gateway | — | — |
| H3 | Bỏ Payment, Delivery, Chatbot | RUNTIME | Chưa chạy checkout COD; checkout có thể gọi Payment/Delivery | 🟠 | Chạy thử checkout COD sớm (ngày 27) |
| H4 | Sửa microservice vs viết backend tối giản | PARTIAL | A0 đã chạy nhưng tốn 6 lỗi gốc; còn nhiều sửa ở A3–A6 | 🟢 | Giữ fork; mốc dừng: nếu checkout COD không chạy được hết ngày 28 thì viết OrderService tối giản |
| H5 | AgentApiService riêng có cần cho MVP | PARTIAL | Nhóm đã chốt cổng riêng | 🟢 | Giữ, nhưng nhỏ: dùng chung PostgreSQL (schema riêng), không Redis, không RabbitMQ (D2) |
| H6 | Tận dụng nghiệp vụ có sẵn | PARTIAL | Voucher, live product, checkout có sẵn nhưng phải sửa cách tính tiền (A5) | — | — |
| H7 | Nghiệp vụ phải viết lại | PARTIAL | Pricing, reserve, wallet | — | — |
| H8 | Redis Stream + SignalR relay + RabbitMQ + poller quá phức tạp | CONFIRMED | PA A9 | 🔴 | D2 |
| H9 | Polling + SSE đơn giản | CONFIRMED (nên làm) | — | 🔴 | D2 |
| H10 | Nhiều service trên một VPS | PARTIAL | Đo trên máy lúc không tải: 11 container ≈ 1,2 GB RAM | 🟢 | VPS 4 GB RAM là đủ cho demo |
| H11 | Tài nguyên VPS | RUNTIME | Như H10, chưa đo khi có live | 🟢 | Đo lại khi chạy demo |
| H12 | LiveKit Cloud thay tự host | CONFIRMED (nên làm) | Tự host cần TLS, UDP, TURN (`Livekit.yaml` cũ đòi chứng chỉ) | 🟠 | Dùng LiveKit Cloud gói miễn phí; chỉ đổi `LIVEKIT_URL/KEY/SECRET` |
| H13 | Deploy sớm HTTPS, WebSocket, SSE, WebRTC | CONFIRMED | Spec 12 để deploy ngày 01/12 | 🔴 | Deploy bản khung ngày 28–29 |
| H14 | Mốc dừng 27/11 | NOT_AN_ISSUE | Đã qua A0 | — | — |

### Phạm vi tính năng

Nhóm đã chốt giữ: trang cấp quyền, thu hồi, giới hạn, voucher live, ví voucher, giữ tồn, huỷ đơn hoàn kho, kịch bản đánh giá, deploy. Các dòng dưới chỉ đề xuất **cách làm gọn**, không bỏ tính năng.

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa MVP |
|---|---|---|---|---|---|
| F1 | Cần cả `auto_order` và `confirm_first` | PARTIAL | Với D1 hai chế độ chỉ khác một nhánh | 🟢 | Làm `confirm_first` trước; `auto_order` = bỏ bước chờ |
| F2 | Ví voucher đầy đủ | Giữ (nhóm chốt) | — | 🟢 | P12: voucher công khai không cần claim |
| F3 | Chỉ một voucher live | Giữ A4 | — | — | — |
| F4 | Claim voucher trong demo | PARTIAL | Không cần cho luồng chính | 🟢 | Agent không claim trong P0 |
| F5 | Huỷ đơn | Giữ (nhóm chốt) | — | — | — |
| F6 | Nhiều task một tài khoản | CONFIRMED (nên bỏ) | Gây O11, O21, P15 | 🟠 | **Một task đang chạy mỗi tài khoản** |
| F7–F8 | Số category | CONFIRMED | I9 | 🟠 | Category cố định theo catalog mẫu (5–8 loại) |
| F9 | LLM soạn câu hỏi | CONFIRMED | I21 | 🟠 | Mẫu cố định |
| F10 | Tự khôi phục task sau restart | PARTIAL | Checkpoint gần như cho sẵn; chỉ còn timer (R6) | 🟢 | R6 |
| F11 | LangSmith | NOT_AN_ISSUE | Đã tắt mặc định | — | — |
| F12 | Scenario Runner 18 kịch bản trước khi có luồng chạy | CONFIRMED | PB B9 ngày 01/12, chưa có luồng | 🟠 | Viết runner sau mốc 29; 8 kịch bản trước, thêm dần |
| F13 | Acceptance test thay framework | CONFIRMED | — | 🟠 | Script API kiểu `smoke.py` cho luồng chính |
| F14 | OAuth, connected apps | Giữ (nhóm chốt) | — | 🟢 | Làm sau lát cắt dọc (V1) |
| F15 | Giám khảo phải tự tạo 2 tài khoản, shop, catalog, **địa chỉ** | CONFIRMED | Đặt đơn cần địa chỉ mặc định (PA A10 `NO_DEFAULT_ADDRESS`); nhiều bước | 🔴 | F16 |
| F16 | Quick Demo | CONFIRMED (nên làm) | — | 🔴 | Nút "Tạo bộ demo" (chỉ `DEMO_MODE`): tạo người bán + shop + catalog + người mua + địa chỉ, trả hai cặp đăng nhập |
| F17 | Console Next.js riêng | PARTIAL | Thêm một app để build và deploy | 🟢 | Console là vài trang HTML tĩnh do FastAPI phục vụ |
| F18 | STT/VLM ngoài critical path | NOT_AN_ISSUE | Nhóm đã chốt nghe là P0, VLM ngoài phạm vi | — | — |
| F19 | Bỏ perception làm mất giá trị | NOT_AN_ISSUE | Đã đưa nghe lại vào P0 | — | — |
| F20 | Tận dụng spike TikTok HLS | NOT_AN_ISSUE | Ngoài phạm vi | 🟢 | Sau 03/12 |

### Chiến lược phát triển

| # | Vấn đề | Kết luận | Mức | Cách làm |
|---|---|---|---|---|
| V1 | 13 + 11 task cho 3 người trong 7 ngày | CONFIRMED | 🔴 | Lát cắt dọc trước (V3), phần còn lại theo danh sách cắt (V6) |
| V2 | Critical path | CONFIRMED | 🔴 | Spike nghe → token nghe (A9b) → Listener (B5) → khung graph (B7 rút gọn) → comment (A2, A8) → **mốc 29** → pricing + checkout (A3, A5, A10) → Console → deploy |
| V3 | Vertical slice thay làm từng module | CONFIRMED | 🔴 | Ngày 27–29 làm mỏng mọi tầng cho luồng "nghe → hỏi → hiểu" |
| V4 | Khung LangGraph + FakePlatform từ ngày đầu | CONFIRMED | 🟠 | B7 khung ngày 27 |
| V5 | Tích hợp sớm | CONFIRMED | 🟠 | Tối nào cũng ghép và chạy smoke |
| V6 | Danh sách cắt khi trễ (theo thứ tự) | — | — | 1) LangSmith 2) Scenario 18 → 8 3) `auto_order` 4) claim voucher 5) trang "ứng dụng đã kết nối" (giữ API thu hồi) 6) giới hạn theo ngày |
| V7 | Hợp đồng API chưa đóng băng | CONFIRMED | 🔴 | K11 vào sáng 27 |
| V8 | Có bản deploy end-to-end trước 01/12 | CONFIRMED | 🔴 | H13 |
| V9 | 02/12 chỉ regression, sửa lỗi, quay video | CONFIRMED | 🟠 | Ghi vào lịch |

### Testing & Evaluation

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách làm |
|---|---|---|---|---|---|
| T1 | Coverage bất biến tiền, quyền, tồn | CONFIRMED | Test hiện có: constraints, client, demo mode; chưa có test đơn hàng (nhóm từng bỏ mục này) | 🟠 | Bốn test API: đặt trùng cùng `operationId` → 1 đơn; tổng khác `expectedTotal` → từ chối; vượt giới hạn grant → 403; hai người mua chiếc cuối → 1 đơn |
| T2 | Integration test checkout | CONFIRMED | Như T1 | 🟠 | Như T1, chạy trên stack Docker |
| T3 | Concurrency test | PARTIAL | Có `race-reserve.ps1` trong PA A3 | 🟢 | Thêm đặt trùng song song (T1) |
| T4 | Crash recovery test | PARTIAL | — | 🟢 | Chỉ test gửi lại cùng `operationId` |
| T5 | SSE reconnect, replay, resync | PARTIAL | Có `test_stream_reconnects_with_last_seq` | 🟢 | Thêm test `CURSOR_EXPIRED` → snapshot |
| T6 | Test interrupt/resume đồng thời | NOT_AN_ISSUE với D1 | — | — | — |
| T7 | Adversarial cho AI | CONFIRMED | PB B5 có injection, thiếu phủ định, so sánh, nhầm biến thể | 🟠 | Thêm 5 câu vào bộ test B5 (I1, I11) |
| T8 | S01–S18 có đủ kịch bản lỗi | CONFIRMED (không kiểm được) | S01–S18 chỉ có trong `docs/system-design-v2.md`, **không có trên repo** | 🔴 | Viết danh sách kịch bản vào Spec mục 10 |
| T9 | Tách kết quả FakeLlm và LLM thật | CONFIRMED | — | 🟢 | Báo cáo tách hai cột |
| T10 | Metric intent/fact accuracy, unsafe false positive, task success | PARTIAL | Spec 10 có task success, groundedness, vi phạm | 🟢 | Thêm độ đúng trích yêu cầu và trích fact (dùng I26) |
| T11 | Metric số lần gọi LLM, quote, câu hỏi thừa, độ trễ | PARTIAL | Spec 10 thiếu số lần quote | 🟢 | Thêm một dòng |
| T12 | Test trên bản deploy từ máy khác mạng | NOT_AN_ISSUE | PA A12, PB B10 đã có | — | — |
| T13 | Definition of Done, tiêu chí phát hành | CONFIRMED | Không có | 🟠 | Mục "Done" bên dưới |

---

## 3. Blocker phải sửa trước khi code phần liên quan

| Blocker | Ảnh hưởng task |
|---|---|
| D1 — hàng đợi một task, bỏ `interrupt()`, cursor trong state | B7, B8 |
| D2 — luồng event bằng poll + snapshot + `CURSOR_EXPIRED` | A9, B1 (thêm snapshot), B7 |
| D3 — `operationId` + `expectedTotal` tới tận checkout; khoá đặt đơn `order:{taskId}` | A5, A10, B6, B7 |
| I1 — trường `certainty` (bỏ câu phủ định, ước lượng) | B5 |
| I11 — mọi thứ khoá theo `live_product_id` | B2 (sửa code), B5, B7 |
| P5 — xác nhận chỉ đặt khi tổng không đổi | B7 |
| X1, X4, X6 — `token_hash`; claim `agent=true`; endpoint nội bộ dưới `/internal/` | A2, A3, A7, A9b |
| F16 — Quick Demo (gồm địa chỉ người mua) | thêm task A11b |
| K11 + V7 — file ví dụ hợp đồng API, đóng băng sáng 27 | tất cả |
| H13 — deploy bản khung trước 29 | A12 |
| T8 — danh sách kịch bản vào Spec | B9 |

## 4. Thay đổi đề xuất cho Spec và Plan

**Spec**
- 6.4–6.5: thêm `cursor` vào `GET /cart`; `CURSOR_EXPIRED`; một event `LIVE_PRODUCT_CHANGED` mang cả item; bỏ relay SignalR và Redis (D2). Ghi mô hình at-least-once.
- 6.1: `agent_grants.token_hash`; không cần Redis.
- 6.4 đặt đơn: bỏ `addressId`, thêm `operationId`; endpoint nội bộ dưới `/internal/` có claim `agent=true`.
- 7: đổi mã việc backend B1–B13 → BE1–BE13; BE10 không tăng version khi ghim; thêm BE14 Quick Demo.
- 8.2–8.3: hàng đợi một task; xác nhận là event; một đơn mỗi task; một task đang chạy mỗi tài khoản.
- 8.6: chốt trước hỏi; chỉ hỏi sản phẩm đang ghim; đã ORDERED thì STOP.
- 8.7: `certainty`; câu nói sau thay câu trước của cùng nguồn; câu hỏi dùng mẫu cố định.
- 8.8: bỏ bảng `facts`, `questions`, `processed_events` (nằm trong state).
- 10: danh sách 8–18 kịch bản; thêm số lần quote, độ đúng trích fact.
- 11: LiveKit Cloud; VPS 4 GB.
- 12: lịch theo lát cắt dọc, deploy khung ngày 28–29, 02/12 đóng băng.
- Thêm mục "Done".

**Plan A:** A3 (reserve có version, release theo `operationId`, không tăng version khi ghim) · A5 (`operationId`, `expectedTotal`, tạo đơn Pending trước, làm tròn xuống) · A7 (`token_hash`, exchange bằng UPDATE có điều kiện, claim `agent=true`) · A9 viết lại theo D2 · A10 (bỏ `addressId`, idempotency chèn trước, chỉ ở POST có side effect, khoá dòng grant) · thêm A11b Quick Demo · mọi endpoint nội bộ dưới `/internal/` · A12 dùng LiveKit Cloud, deploy khung sớm.

**Plan B:** B0/B2 sửa `Fact` sang `live_product_id`, thêm `>`/`<`, bỏ `weight`, thêm `deadline_at` (một commit nhỏ) · B1 thêm `get_snapshot`/`CURSOR_EXPIRED`, bỏ `get_chat`, thêm `get_media_token` · B5 thêm `certainty`, đổi đơn vị, câu sau thay câu trước, quy tắc gắn sản phẩm khi người bán đổi món · B6 chỉ mẫu cố định, khoá `order:{task_id}` · B7 viết lại theo D1 (bỏ `interrupt`, bỏ `aupdate_state`), quote có cache, policy mới · B8 Console là trang tĩnh do FastAPI phục vụ, callback `/api/connect/callback` · B9 sau mốc 29.

## 5. Done (tiêu chí nộp bài)

1. Từ máy khác mạng, trên URL công khai: Quick Demo → mở live có camera → giao task → Agent **nghe** người bán và comment hỏi → người bán trả lời bằng lời → thẻ xác nhận → đơn COD → huỷ thì hoàn kho và hoàn voucher.
2. Bốn test đơn hàng (T1) xanh trên stack Docker.
3. Báo cáo: kịch bản đánh giá + độ đúng nghe và trích fact trên câu thu âm thật.
4. Không còn blocker ở mục 3.
5. Video demo và README hướng dẫn 3 bước.

## Để sau MVP

S7, R5 (đã hết với D1), P2, P15, O11, O24, X5, X9, X14, F17 (nếu đã làm Next), F20, T3–T5 mở rộng, đọc khung hình video, TikTok.
