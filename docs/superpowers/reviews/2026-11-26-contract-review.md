# Điều tra hợp đồng Agent API (26/11/2026)

Đối chiếu `docs/contract/agent-api-examples.json` **v1.0.0** (commit `c71d7f2`) với spec bản 3 (**Spec**), Plan A (**PA**), Plan B (**PB**).
**Kết luận:** `CONFIRMED` · `PARTIAL` · `NOT_AN_ISSUE` · `RUNTIME`. **Mức:** 🔴 sai luồng chính / mất tiền / lộ dữ liệu · 🟠 nên sửa trước khi code · 🟢 để sau.

## Tóm tắt

Hợp đồng v1.0.0 **chưa nên đóng băng**. Có 5 lỗi 🔴:
1. Mã đặt đơn cố định theo task làm lần đặt lại sau khi giá đổi bị chặn.
2. Event riêng của grant (đơn hàng, thu hồi quyền) bị lẫn vào luồng chung của live: lộ đơn của người khác, và làm Agent của người khác tự dừng.
3. Sau khi AgentApi khởi động lại, `eventId` lặp lại, Agent tưởng là event cũ và bỏ.
4. Ghim không tăng `entityVersion`, nên event ghim bị Agent bỏ như event cũ.
5. Snapshot chỉ có giỏ: thiếu trạng thái live và voucher, và thay đổi xảy ra trước lần poll đầu bị mất.

Tất cả sửa được trong hợp đồng và plan, không cần thêm hạ tầng.

---

| # | Vấn đề | Kết luận | Bằng chứng | Mức | Cách sửa gọn |
|---|---|---|---|---|---|
| 1 | `operationId` cố định theo task gây `IDEMPOTENCY_KEY_REUSED` khi đặt lại với báo giá mới | CONFIRMED | Contract: `Idempotency-Key` của đặt đơn = `operationId` = `order:{taskId}`; quy tắc "cùng key khác nội dung → 422". Sau `PRICE_CHANGED`, Agent quote lại → `expectedTotal` mới → cùng key, khác body → 422. Ở OrderService, PA A5 bước 1 trả lại đơn đã có `operationId` đó, kể cả đơn nháp `Failed` → không bao giờ đặt được | 🔴 | `operationId = order:{taskId}:{attempt}`. `attempt` (lưu trong state) chỉ tăng sau khi bị **từ chối rõ ràng** (`PRICE_CHANGED`, `OUT_OF_STOCK`, `VOUCHER_*`, `LIVE_ENDED`). Timeout, lỗi 5xx, `IN_PROGRESS` → gửi lại **cùng** attempt. "Một đơn mỗi task" do state Agent giữ (`ORDERED` thì dừng) cộng giới hạn `maxOrdersPerDay` |
| 2 | Đối soát khi timeout hoặc nhận `IN_PROGRESS` | CONFIRMED | `IN_PROGRESS` không có thời hạn: nếu AgentApi chết khi đang xử lý, khoá kẹt `in_progress` mãi → mọi lần thử lại đều 409. Không có cách tra đơn theo mã thao tác | 🔴 | (a) Khoá `in_progress` quá 60 giây được xử lý lại; an toàn vì OrderService chống trùng theo `operationId`. (b) Thêm `GET /orders/by-operation/{operationId}` → đơn hoặc 404. Agent nhận timeout/`IN_PROGRESS` thì tra endpoint này trước khi gửi lại |
| 3 | Snapshot + cursor có bỏ lỡ event giữa bootstrap và subscribe | CONFIRMED | PA A9: "Lần poll đầu của một live chỉ ghi nhớ, không phát". Live chưa ai nghe → poller chưa chạy → thay đổi xảy ra giữa lúc snapshot và lần poll đầu trở thành "mốc", không có event. Thứ tự đọc cursor và đọc giỏ cũng chưa quy định | 🔴 | Snapshot do **chính poller** tạo trong cùng khoá: chạy một lần poll (phát event nếu có khác biệt), rồi trả trạng thái vừa đọc + `cursor` hiện tại. Mốc của poller chính là dữ liệu trong snapshot |
| 4 | Resync khôi phục cả trạng thái live và voucher | CONFIRMED | Contract: chỉ `GET /cart` có `cursor`. Spec 8.3 lấy `GET /lives/{id}` + `GET /cart`, không lấy voucher; `GET /lives/{id}` và `/vouchers` không có cursor | 🔴 | Một endpoint `GET /lives/{liveId}/snapshot` → `{ cursor, live, items, vouchers }`, cùng khoá với poller. `GET /cart` bỏ `cursor`. Bootstrap và `CURSOR_EXPIRED` đều dùng snapshot |
| 5a | `eventId`, `seq` sau khi AgentApi khởi động lại | CONFIRMED | Spec 6.5 và PA A9: seq trong bộ nhớ, `eventId = "{liveId}:{seq}"`. Khởi động lại → seq về 1 → `eventId` trùng với event cũ còn trong `seen_event_ids` (PB B7, 500 gần nhất) → Agent bỏ event mới | 🔴 | Thêm **epoch** (ngẫu nhiên, sinh lúc AgentApi khởi động): `eventId = "{liveId}:{epoch}:{seq}"`, `cursor = "{epoch}:{seq}"` (chuỗi). Cursor khác epoch → 410 `CURSOR_EXPIRED` |
| 5b | Lộ event riêng giữa các grant | CONFIRMED | PA A9: log theo **live**, nhưng `ORDER_STATUS_CHANGED` (đơn của một grant) và `GRANT_REVOKED` cũng ghi vào log đó → grant B thấy đơn của A; nhận `GRANT_REVOKED` của A rồi tự dừng (Spec 8.6 bước 1) | 🔴 | Log chung chỉ chứa event của live (giỏ, voucher, trạng thái live). `ORDER_STATUS_CHANGED` và `GRANT_REVOKED` gửi **thẳng vào kết nối SSE của đúng grant**, không ghi vào log, không phát lại. Khi nối lại, Agent tra `GET /orders/{id}`; grant bị thu hồi thì request trả 401 |
| 5c | Redis buffer | NOT_AN_ISSUE | Spec 6.1, 6.5 bản 3 đã bỏ Redis; contract không nhắc Redis | — | — |
| 6 | Bỏ `expectedVersion`, `priceVersion`, `quoteId` khỏi request đặt đơn | NOT_AN_ISSUE / PARTIAL | Bất biến mới: OrderService tính lại và so `expectedTotal` (PA A5 bước 3), reserve kiểm `Version` lấy từ chính lần quote trong checkout (A5 bước 4). Tiền được bảo vệ. Còn khe nhỏ: tổng bằng nhau nhưng thành phần khác (giá tăng đúng bằng mức voucher tăng) | 🟢 | Giữ như vậy; ghi chú trong spec rằng bất biến là "đúng món, đúng số lượng, đúng tổng" |
| 7 | `expectedTotal` kiểm ở OrderService hay chỉ ở AgentApi | NOT_AN_ISSUE | Spec 6.4 dòng đặt đơn, PA A5 bước 3: OrderService so tổng; PA A10: AgentApi chỉ so `expectedTotal ≤ maxOrderTotalVnd` | — | Thêm câu này vào `note` của endpoint đặt đơn trong contract cho rõ |
| 8 | Khoá idempotency giỏ khi thêm → xoá → thêm lại | CONFIRMED | Contract: `cart:{taskId}:{liveProductId}`. Thêm lần hai cùng key, cùng body → AgentApi trả response cũ (`added: true`, `cartItemId` đã bị xoá) mà không thêm → Agent tưởng món đang trong giỏ | 🟠 | `cart:{taskId}:{liveProductId}:{n}`, `n` = số lần Agent đã thêm món này trong task (lưu trong state) |
| 9 | `added=false` khi món đã có trong giỏ nhưng khác số lượng | PARTIAL | Contract trả `{ added: false, cartItemId }`, không có số lượng. Đơn đặt từ `items` nên tiền không sai; chỉ là Console có thể hiện sai | 🟢 | Thêm `quantity` hiện có vào response; Agent không sửa dòng của người dùng, Console ghi "giỏ đã có x món" |
| 10 | `SELLER_SPEECH` gắn sản phẩm theo lúc nói hay lúc STT xong | PARTIAL | Contract và PB B5 gắn theo `startedAt` (lúc nói) — đúng. Nhưng lịch sử ghim lấy từ event poll: `occurredAt` là lúc **poll phát hiện**, trễ tới 1,5 giây, và là đồng hồ máy khác với đồng hồ âm thanh | 🟠 | Agent dùng **giờ nhận** của mình cho cả event ghim và câu nói (cùng một đồng hồ). Câu nói bắt đầu trong vòng 3 giây quanh một lần đổi ghim mà không nhắc tên → không gắn |
| 11 | Dùng transcript làm fact cứng: đúng sản phẩm, đúng người nói, đúng nghĩa | PARTIAL | Người nói: chỉ track của `hostIdentity`, và nền tảng đã kiểm host thuộc shop (`CreateLivestreamCommandHandler`) → ổn. Sản phẩm: quy tắc #10 + `resolve_product`. Nghĩa: `certainty` + câu trích nguyên văn. **Còn hở:** STT nghe sai số ("năm lít" → "mười lăm lít") thì câu trích vẫn khớp bản chép lời sai → fact sai thành "đã xác minh" | 🟠 | Quyết sau spike B-S: nếu độ đúng con số < 95%, với điều kiện cứng lấy từ lời nói, Agent đọc lại con số trong comment để người bán xác nhận. Ghi ngưỡng vào spec 3.2 |
| 12 | Hết hạn, gia hạn, nối lại token nghe; dừng khi thu hồi | CONFIRMED | Contract: token 2 giờ, không có cách gia hạn ngoài gọi lại `media-token` (đủ dùng). Spec 6.6: "thu hồi grant thì Agent bị đẩy khỏi phòng", nhưng **không task nào làm**. Kết nối LiveKit đang mở vẫn sống sau khi token hết hạn | 🟠 | PA A7: khi thu hồi, gọi LiveKit `RemoveParticipant(identity = agent-{grantId})` ở mọi phòng đang mở (qua `/internal/` của LivestreamService). PB B5: Listener tự dừng khi task dừng hoặc gặp 401; nối lại thì gọi `media-token` mới |
| 13 | UUID không hợp lệ trong fixture | CONFIRMED | 5 id có chữ không phải hex: `p1000000-…-000000000001..4`, `v1000000-…-000000000031` | 🟠 | Đổi sang tiền tố hex (`b…`, `c…`), kiểm bằng regex UUID |
| 14 | Quy tắc tăng `entityVersion` | CONFIRMED | Spec BE10 và PA A3: chỉ tăng khi đổi **giá hoặc tồn**, không tăng khi ghim. Fixture seq 43 (`changed: ["isPinned"]`) có `entityVersion: 3` bằng bản snapshot → Agent bỏ vì "không mới hơn" (PB B5 `apply_event`). Thuộc tính đổi cũng không tăng | 🔴 | `Version` tăng khi đổi **bất kỳ** trường nào của món live (giá, tồn, ghim, thuộc tính). Thẻ xác nhận đã so tổng tiền nên ghim không còn làm hỏng thẻ. PA A3: `SetPin_IncrementsVersion` |
| 15 | Thứ tự, thời gian, ý nghĩa của fixture | CONFIRMED | `occurredAt` không tăng theo `seq` (seq 48 lúc 10:00, seq 49 lúc 09:30). Ghim AF-500 (seq 43) mà không có event bỏ ghim ấm siêu tốc. Voucher `LIVE200K` có `startsAt` 09:10 ở `GET /vouchers` nhưng 09:15:10 ở event. Báo giá lúc 09:16 dùng giá 1.590.000 dù seq 44 đã hạ giá còn 1.390.000 | 🟠 | Viết lại fixture thành một dòng thời gian duy nhất, khớp kịch bản demo spec mục 9 |
| 16 | Scope, trường bắt buộc, kiểu dữ liệu cho từng endpoint | CONFIRMED | Contract không ghi scope từng endpoint, không ghi trường bắt buộc/tuỳ chọn hay kiểu | 🟠 | Mỗi endpoint thêm `scope`; thêm mục `schemas` (mỗi object: tên trường → kiểu, `required`). Không cần OpenAPI đầy đủ |
| 17 | Đặt đơn khi live đã kết thúc | CONFIRMED | Contract, Spec 6.4, PA A5/A10 không kiểm trạng thái live; giá live chỉ có nghĩa khi đang live | 🟠 | Checkout từ chối khi live không ở trạng thái `live` → 409 `LIVE_ENDED`; thêm mã lỗi |
| 18 | Dùng cùng file JSON cho contract test Python và .NET | PARTIAL | PB B1b có `test_contract_examples_parse`. Spec 6.4 nói test .NET dùng file này, nhưng **không task nào trong PA** làm việc đó | 🟠 | PA A8 và A10 thêm test `ContractShape_MatchesExamples`: gọi endpoint thật, so tên trường và kiểu với `schemas` (#16), không so giá trị |
| 19 | Đối chiếu contract với spec và plan | CONFIRMED (một số lệch) | Spec 8.3 bootstrap thiếu voucher (#4). PA A9 trộn event riêng vào log chung (#5b) và poll đầu không phát (#3). PB B6/B7 dùng `order:{task_id}` (#1). Spec 6.6 hứa đẩy khỏi phòng mà không có task (#12). Voucher trong contract có `startsAt`, `remaining`, `inWallet` mà PA A4 chưa liệt kê. Comment trả `commentId`, `displayName` mà PA A2/A8 chưa nêu. `ORDER_NOT_CANCELLABLE` chưa có trong PA A6 | 🟠 | Sửa cùng lúc với contract v1.1.0 (danh sách dưới) |

---

## Thay đổi đề xuất → contract v1.1.0

**Contract**
- Thêm `GET /lives/{liveId}/snapshot` → `{ cursor, live, items, vouchers }`; `GET /cart` bỏ `cursor`.
- `cursor` thành chuỗi `"{epoch}:{seq}"`; `eventId = "{liveId}:{epoch}:{seq}"`.
- `ORDER_STATUS_CHANGED`, `GRANT_REVOKED` ghi chú: chỉ gửi cho đúng grant, không phát lại.
- `operationId = "order:{taskId}:{attempt}"`; thêm `GET /orders/by-operation/{operationId}`; ghi rõ OrderService so `expectedTotal`.
- Khoá giỏ `cart:{taskId}:{liveProductId}:{n}`; response thêm `quantity`.
- Mã lỗi mới `LIVE_ENDED` (409).
- Mỗi endpoint có `scope`; thêm mục `schemas` (kiểu và trường bắt buộc).
- Sửa 5 UUID; viết lại dòng thời gian fixture; event ghim có version mới và có cả event bỏ ghim món cũ.

**Spec:** 6.4 (snapshot, by-operation, `LIVE_ENDED`), 6.5 (epoch, event riêng theo grant, snapshot cùng khoá poller), 6.6 (đẩy Agent khỏi phòng khi thu hồi), BE10 (version tăng khi đổi bất kỳ trường nào), 8.2 (`attempt`), 8.3 (bootstrap bằng snapshot), 3.2 (ngưỡng 95% đúng con số).

**Plan A:** A3 (`SetPin_IncrementsVersion`), A5 (bước 1 chỉ trả đơn đã thành công; kiểm live đang phát; `LIVE_ENDED`), A7 (thu hồi → `RemoveParticipant`), A8 (snapshot, contract shape test), A9 (epoch, event riêng theo grant, snapshot cùng khoá), A10 (khoá `in_progress` hết hạn sau 60 giây, `by-operation`, contract shape test), A2/A4/A6 (trường theo contract).

**Plan B:** B1b (snapshot, cursor chuỗi, `by-operation`), B5 (đồng hồ nhận cho ghim và câu nói, vùng mờ 3 giây; Listener dừng khi 401 hoặc task dừng), B6/B7 (`attempt`, khoá giỏ có `n`, tra `by-operation` khi timeout).
