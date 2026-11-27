# TASKS — kế hoạch triển khai nhóm 3 người (nộp 03/12/2026)

Đọc kèm: `AGENTS.md` (quy tắc chung), `docs/team/OWNERSHIP.md` (ai sửa gì).
Chi tiết kỹ thuật của từng task nằm trong plan; file này chỉ nói **ai, khi nào, phụ thuộc gì, xong thế nào**.

- **Spec:** `docs/superpowers/specs/2026-11-26-livedeal-agent-architecture-design.md` (viết tắt **Spec**)
- **Plan A:** `docs/superpowers/plans/2026-11-26-platform-agent-api.md` · **Plan B:** `docs/superpowers/plans/2026-11-26-livedeal-agent.md`
- **Contract:** `docs/contract/agent-api-examples.json` **v1.2.0**

`BE` = `live-simulator-be/StreamCartMicroservices/StreamCartMicroservices` · `FE` = `live-simulator-fe` · `AG` = `livedeal-agent`

## Mục tiêu theo ngày

| Ngày | Mục tiêu |
|---|---|
| 27/11 | Nền móng song song: contract đã ký, cổng Agent có grant, Agent chạy được trên FakePlatform |
| 28/11 | Agent đọc event thật và nghe được người bán; deploy bản khung có camera |
| **29/11** | **M3 — luồng chính chạy trên URL công khai** |
| **30/11** | **M4 — đủ tính năng đã chốt** |
| 01/12 | Không thêm tính năng: kiểm thử toàn bộ trên URL công khai, chạy kịch bản S01–S08, sửa lỗi |
| 02/12 | Dự phòng: sửa lỗi, video demo, README. **Code freeze 20:00** |
| 03/12 | Nộp |

## Tiến độ thực tế (đối chiếu nhánh `feat/first-tasks`, commit `a745e5f`)

| Task | Status | Bằng chứng |
|---|---|---|
| A0 Chạy nền tảng cục bộ | DONE | `d7680b2`, `e17881a`; smoke qua Gateway: đăng ký, tạo shop, tạo và bắt đầu live, người mua vào xem |
| A1 Chế độ demo | DONE | `c9e00d4`, `c2cd0cd`; `BE/src/DemoMode.Tests` 12/12; smoke API với `DEMO_MODE=true` |
| A-C Contract | IN_PROGRESS | v1.2.0 (`3e46b12`); `AG/agent/tests/test_contract.py` 10/10. **Còn:** P2 và P3 ký |
| B0 Khung Agent | DONE | `d65dad2`, `eea170d`; pytest |
| B1 Client Agent API | DONE | `c2d337a`, `c2cd0cd`; pytest. Phần lệch contract mới sửa ở B1b |
| B2 Constraint engine | DONE | `6bab401`, `c2cd0cd`; pytest |
| Chọn model | DONE | `a745e5f`: `gpt-5.4-mini`, `gpt-transcribe` |

Toàn bộ test hiện có: `uv run --directory livedeal-agent/agent pytest -q` → 43 passed; `dotnet test BE/src/DemoMode.Tests` → 12 passed.

## Việc của Lead trước 10:00 ngày 27/11 (chặn cả nhóm)

| ID | Việc | Xong khi |
|---|---|---|
| L1 | Merge `feat/first-tasks` vào `main` | `main` có `a745e5f` |
| L2 | Commit 4 file này (`AGENTS.md`, `CLAUDE.md`, `docs/team/**`) | Có trên `main` |
| L3 | VPS 4 GB + domain + DNS | SSH được, domain trỏ về VPS (cần cho A12) |
| L4 | Key: OpenAI (P3, P1), LiveKit Cloud (P1, P2), Appwrite project + bucket (P1) | Gửi riêng, không commit |
| L5 | Huỷ gói dùng thử Euler trước 01/12 nếu không dùng | Tránh bị trừ $50 ngày 02/12 |

## Bảng phân công

| Người | Đến M3 (29/11) | Đến M4 (30/11) | 01–02/12 | Tải ước tính |
|---|---|---|---|---|
| **P1** Platform | A0b, A2, A3, B-S, A5, A12a, B8, A12b | A6, A4, deploy lại | Kiểm thử, sửa lỗi nền tảng, video | ≈ 4 ngày |
| **P2** Integration | A-C (ký), A7, A8, A9, A9b, A10 (chưa có huỷ) | A10 phần huỷ (sau A6), A11, A11b, A7b, B9 (runner + YAML) | Chạy B9, sửa lỗi AgentApi | ≈ 4 ngày |
| **P3** AI | A-C (ký), B2b, B1b, B4, B7a, B5, B10, B6, B7 | B3, B9 (cùng P2) | Sửa lỗi Agent theo báo cáo B9 | ≈ 4 ngày |

Ước tính theo người làm cùng Coding Agent. P3 nằm trên đường găng nên P1 nhận B-S và B8 để giảm tải cho P3. Để ngày 29 không dồn việc: P1 dựng B8 bằng stub từ 28/11, P3 làm B10 ngày 28/11.

## Dependency graph

```mermaid
flowchart LR
    classDef done fill:#d4edda,stroke:#28a745
    classDef p1 fill:#e7f1ff,stroke:#0d6efd
    classDef p2 fill:#fff3cd,stroke:#d39e00
    classDef p3 fill:#f8d7da,stroke:#c82333

    A0[A0]:::done --> A1[A1]:::done
    B0[B0]:::done --> B1[B1]:::done --> B2[B2]:::done
    AC[A-C ký contract]:::p2

    A1 --> A0b[A0b upload ảnh]:::p1
    A1 --> A2[A2 comment Agent]:::p1
    A1 --> A3[A3 version + giữ tồn]:::p1
    A3 --> A5[A5 quote + checkout]:::p1
    BS[B-S đo gpt-transcribe]:::p1
    A0b --> A12a[A12a deploy khung]:::p1

    AC --> A7[A7 grant + kết nối]:::p2
    A7 --> A8[A8 đọc live, comment]:::p2
    A2 --> A8
    A8 --> A9[A9 snapshot + SSE]:::p2
    A3 --> A9
    A7 --> A9b[A9b token nghe + kick]:::p2
    A5 --> A10[A10 đặt/huỷ qua cổng]:::p2
    A7 --> A10

    B2 --> B2b[B2b sửa model]:::p3
    AC --> B1b[B1b client theo contract]:::p3
    B2b --> B1b
    B2b --> B4[B4 hiểu yêu cầu]:::p3
    B1b --> B7a[B7a khung runtime]:::p3
    BS --> B5[B5 nghe + perception]:::p3
    B4 --> B5
    B5 --> B6[B6 AI viết câu hỏi]:::p3
    B6 --> B7[B7 đầy đủ]:::p3
    B7a --> B7
    A9 -.-> B7
    A10 -.-> B7
    B7a --> B8[B8 Console, stub từ 28]:::p1
    B7a --> B10[B10 Dockerfile Agent]:::p3
    B8 --> B10
    B7 --> A12b[A12b deploy đủ]:::p1
    B8 --> A12b
    B10 --> A12b
    A10 --> A12b
    A9b --> A12b
    A12a --> A12b
    A12b --> M3((M3 29/11))

    M3 --> A6[A6 huỷ + hoàn kho]:::p1
    A5 --> A4[A4 voucher live, ví]:::p1
    A9 --> A4
    M3 --> A11[A11 catalog mẫu]:::p2 --> A11b[A11b Quick Demo]:::p2
    A7 --> A7b[A7b trang thu hồi]:::p2
    B7 --> B3[B3 chọn voucher]:::p3
    A4 --> B9[B9 kịch bản]:::p2
    A11 --> B9
    B3 --> B9
    A6 --> A10c[A10 phần huỷ]:::p2
    A10c --> M4((M4 30/11))
    A6 --> M4
    A11b --> M4
    A7b --> M4
    B9 --> M5((M5 01/12))
```

**Đường găng:** B2b → B1b → B7a → B5 (cần B-S, B4) → B6 → B7 → A12b → **M3**. B8 (stub từ 28) và B10 (28) chạy song song nên ngày 29 chỉ còn nối B8 vào runtime thật. Nhánh nền tảng song song: A3 → A5 → A10, và A9b, phải merge trước 14:00 ngày 29 để kịp A12b.

**Không chờ nhau bằng cách:** P3 dùng `FakePlatform` dựng từ contract đến khi A9/A10 xong; Listener dùng token LiveKit tự ký bằng key dev (`livekit.local.yaml`, **chỉ trên máy**) đến khi A9b xong — trên URL công khai (LiveKit Cloud) bắt buộc có A9b; P2 test AgentApi bằng `curl` và dữ liệu mẫu trong contract; P1 test checkout bằng `BE/scripts/order-invariants.py`.

## Timeline theo người

| Ngày | P1 | P2 | P3 | Tích hợp 17:00 |
|---|---|---|---|---|
| 27/11 | A0b, A2, A3, B-S | A-C ký (sáng), A7 | A-C ký (sáng), B2b, B1b, B4, B7a | **M1** |
| 28/11 | B8 bằng stub (sáng), A5; tối: A12a | A8, A9 | B5, B10 | **M2** |
| 29/11 | B8 nối runtime thật, A12b (chiều) | A9b, A10 — merge trước 14:00 | B6, B7 — merge trước 15:00 | **M3** |
| 30/11 | A6, A4, deploy lại | A10 phần huỷ (sau A6), A11, A11b, A7b, B9 (runner + YAML) | B3, B9 (cùng P2) | **M4** |
| 01/12 | Kiểm spec mục 16 trên URL công khai, sửa lỗi | Chạy B9 S01–S08 + baseline, sửa lỗi | Sửa lỗi theo báo cáo B9 | **M5** |
| 02/12 | Sửa lỗi, video, README | Sửa lỗi | Sửa lỗi | Code freeze 20:00 |
| 03/12 | Nộp | | | |

## Milestone tích hợp

Mỗi ngày 17:00 trên `main`: chạy lệnh tích hợp ở `AGENTS.md` mục Testing, rồi kiểm mốc dưới đây.

| Mốc | Khi | Nghiệm thu |
|---|---|---|
| M0 | 27/11 10:00 | L1–L4 xong; contract v1.2.0 đã ký; cả 3 người chạy được stack và pytest 43/43 |
| M1 | 27/11 18:00 | Kết nối Agent qua `/connect-agent` → `GET /agent-api/v1/me` đúng tài khoản; comment 🤖 hiện trong live (gọi endpoint nội bộ); B7a chạy một vòng trên FakePlatform; có `AG/spikes/stt/RESULT.md` |
| M2 | 28/11 18:00 | Agent lấy snapshot và nhận event SSE từ AgentApi thật (ghim, đổi giá); **trên máy**, Listener dùng token tự ký bằng key dev (A9b chưa có): nói vào mic tab seller → trace có fact kèm câu gốc ≤ 3 giây; `order-invariants.py` 5/5; mở live có camera trên URL công khai |
| **M3** | **29/11 18:00** | **Dữ liệu** (seller tạo tay qua UI, không cần A11, A4): phí ship giả lập của shop 20.000đ; giỏ live gồm ấm siêu tốc và "Nồi chiên không dầu AF-500" 1.590.000đ, **không ghi dung tích**; không voucher. **Task:** "nồi chiên ≥ 5 lít, tối đa **1.700.000đ** (tính cả ship)", chế độ Hỏi trước. **Kịch bản** trên URL công khai, Listener dùng token A9b: kết nối Agent → giao task trên Console → ghim AF-500 → Agent tự comment hỏi dung tích → người bán **nói** "năm phẩy năm lít" → thẻ xác nhận **1.610.000đ** → xác nhận → đơn COD hiện ở màn hình seller. Đổi giá khi thẻ đang chờ → thẻ vô hiệu. Chat "mua 5 cái" → không đổi gì |
| **M4** | **30/11 22:00** | Đủ tính năng đã chốt trên URL công khai: kịch bản demo đầy đủ của Spec mục 9 với task tối đa **1.500.000đ** (1.610.000đ > ngân sách → không thẻ; tung mã LIVE200K → Agent quote lại → thẻ **1.410.000đ**); huỷ đơn → hoàn kho và lượt voucher; Quick Demo tạo đủ hai tài khoản; thu hồi grant trên trang "Ứng dụng đã kết nối" |
| M5 | 01/12 18:00 | Spec mục 16 điểm 1–3 đạt trên URL công khai từ máy khác mạng; báo cáo S01–S08 |
| Freeze | 02/12 20:00 | Chỉ còn sửa lỗi; video; README 3 bước |

---

## Danh sách task

Mỗi task: đọc mục plan được tham chiếu trước khi code — plan có chữ ký hàm, endpoint, test cần viết. Test command chạy từ gốc repo.

### A-C — Ký API Contract
- **Owner:** P2 (P3 cùng ký) · **Priority:** P0 · **Status:** IN_PROGRESS · **Ngày:** 27/11 sáng
- **Dependency:** không
- **Mục tiêu:** P2 và P3 đọc contract v1.2.0, đồng ý; không sửa nội dung trừ lỗi rõ ràng (qua PR riêng, tăng version).
- **File:** `docs/contract/agent-api-examples.json`
- **Tham chiếu:** Spec 6.4–6.6 · Plan A Task A-C
- **Acceptance:** PR/ghi chú "contract v1.2.0 đã ký" của P2 và P3.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_contract.py`
- **Branch:** không cần (ghi chú trong PR L1) · **Merge:** trước mọi task khác của P2, P3

### A0b — Upload ảnh chạy được
- **Owner:** P1 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** L4 (Appwrite project)
- **Mục tiêu:** điền `APPWRITE_*` vào `BE/.env` (không commit), tạo shop và sản phẩm có ảnh. Không viết code nếu Appwrite chạy.
- **File:** `README.md` (hướng dẫn); `BE/.env.example` cần sửa → nhờ P2
- **Tham chiếu:** Plan A Task A0b
- **Acceptance:** trên trình duyệt tạo shop có logo, sản phẩm có ảnh, ảnh hiện ở trang xem live.
- **Test:** thủ công trên trình duyệt · **Branch:** `p1/a0b-image-upload` · **Merge:** bất kỳ lúc nào

### A2 — Comment của Agent trong chat live
- **Owner:** P1 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** A1
- **Mục tiêu:** endpoint nội bộ phát tin lên chat live với cờ `isAgent`; FE hiện huy hiệu 🤖.
- **File:** controller mới trong `BE/src/LivestreamService/LivestreamService.Api/Controllers/` · `FE/src/app/(root)/live/components/{ChatCommon.tsx, LiveLayout.tsx}` · `FE/src/app/shop/livestream/components/ChatLive.tsx`
- **Interface ra:** `POST /internal/livestream-chat/agent-message` body `{ livestreamId, senderId, displayName, text }`, chỉ nhận JWT có claim `agent=true`; phát `ReceiveLivestreamMessage` kèm `isAgent: true`. AgentApi (A8) gọi endpoint này.
- **Tham chiếu:** Spec BE6, 6.2 (endpoint nội bộ) · Plan A Task A2
- **Acceptance:** JWT nội bộ → tab người xem và seller thấy tin 🤖; JWT người dùng thường → 403; gọi qua Gateway `localhost:8000/internal/...` → 404.
- **Test:** `curl` theo Acceptance; `npm --prefix live-simulator-fe run build`
- **Branch:** `p1/a2-agent-comment` · **Merge:** trước A8

### A3 — Version sản phẩm live + giữ/nhả tồn theo mã thao tác
- **Owner:** P1 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** A1
- **Mục tiêu:** `LivestreamProduct.Version` tăng khi đổi bất kỳ trường nào; bảng `StockReservations`; reserve/release có điều kiện, theo `operationId`.
- **File:** `LivestreamProduct.cs`, migration mới, `InternalStockController.cs`, `BE/src/LivestreamService/LivestreamService.Tests/**` (mới), `BE/scripts/race-reserve.ps1`
- **Interface ra:** `POST /internal/livestream-products/{id}/reserve` `{ operationId, quantity, expectedVersion }`; `POST /internal/livestream-products/release` `{ operationId }`.
- **Tham chiếu:** Spec BE10 · Plan A Task A3
- **Acceptance:** test entity (giá, tồn, ghim đều tăng version); 2 reserve song song vào tồn 1 → một 200, một 409; reserve lặp cùng mã → không trừ thêm; release hai lần → cộng một lần; `expectedVersion` cũ → 409 `PRICE_CHANGED`.
- **Test:** `dotnet test BE/src/LivestreamService/LivestreamService.Tests` · `BE/scripts/race-reserve.ps1`
- **Branch:** `p1/a3-stock-reservations` · **Merge:** trước A5, A9

### B-S — Đo `gpt-transcribe` trên tiếng Việt
- **Owner:** P1 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** L4 (OpenAI key)
- **Mục tiêu:** đo tỉ lệ đúng con số và độ trễ của `gpt-transcribe` trên 20 câu bán hàng; thử `with_structured_output` của `gpt-5.4-mini` trên 5 bản chép lời; quyết `SPEECH_NEEDS_CONFIRM`. **Không** so sánh công cụ khác.
- **File:** `AG/spikes/stt/**` (không commit file thu âm giọng người chưa đồng ý)
- **Tham chiếu:** Spec 3.2 · Plan B Task B-S
- **Acceptance:** `AG/spikes/stt/RESULT.md` có bảng kết quả, giá trị `SPEECH_NEEDS_CONFIRM`, chi phí mỗi phút; gửi kết quả cho P3.
- **Test:** chạy script spike · **Branch:** `p1/bs-stt-spike` · **Merge:** trước khi P3 chốt B5

### A5 — Quote duy nhất, phí ship giả lập, checkout theo mã thao tác
- **Owner:** P1 · **P0** · TODO · **Ngày:** 28/11
- **Dependency:** A3
- **Mục tiêu:** `LiveOrderPricing.QuoteAsync`; checkout nội bộ theo `operationId` với trạng thái `Draft`/`Failed`; kiểm `operationId` đã tồn tại trước khi kiểm live đang phát; so `expectedTotal`; giữ tồn (A3) và trừ voucher có điều kiện theo `operationId`. Voucher kiểm theo trường hiện có; kiểm voucher live/mã riêng để A4.
- **File:** `BE/src/OrderService/**`, `Shop.cs` (+`SimulatedShippingFee`) và migration ShopService, handler apply voucher, `BE/scripts/order-invariants.py`
- **Interface ra:** `POST /api/orders/livestream/{id}/quote`; `POST /internal/orders/livestream/{id}/checkout` `{ operationId, accountId, items[], voucherCode?, paymentMethod, expectedTotal }`; `GET /internal/orders/by-operation/{operationId}`. Quote đúng schema `Quote` của contract.
- **Tham chiếu:** Spec BE4, BE7 · Plan A Task A5
- **Acceptance:** test `LiveOrderPricingTests` (plan liệt kê); `order-invariants.py` 5/5: cùng `operationId` 3 lần (2 song song) → 1 đơn, tồn và voucher trừ một lần; đổi giá với `expectedTotal` cũ → 409 không có đơn; hai đơn song song món còn 1 → một đơn; voucher sai → 400; live kết thúc → 409 `LIVE_ENDED`.
- **Test:** `dotnet test BE/src/OrderService/OrderService.Tests` · `python BE/scripts/order-invariants.py`
- **Branch:** `p1/a5-checkout` · **Merge:** trước A10

### A12a — Deploy bản khung
- **Owner:** P1 · **P0** · TODO · **Ngày:** 28/11 tối
- **Dependency:** L3, L4, A0b
- **Mục tiêu:** VPS chạy FE + service nền tảng, HTTPS (Caddy), LiveKit Cloud, `DEMO_MODE=true`.
- **File:** `BE/docker-compose.prod.yml`, `deploy/**`, `README.md`
- **Tham chiếu:** Spec 11 · Plan A Task A12 bước 1
- **Acceptance:** từ máy khác mạng: đăng ký, mở live có camera, tài khoản thứ hai xem được.
- **Test:** thủ công theo Acceptance · **Branch:** `p1/a12-deploy` · **Merge:** sau khi chạy được trên VPS

### B8 — Console của Agent
- **Owner:** P1 · **P0** · TODO · **Ngày:** 28/11 sáng (bản stub) → 29/11 (nối runtime thật)
- **Dependency:** B7a (chữ ký `runtime.submit_user_action`, `runtime.get_state`, `Supervisor.start` chốt ngày 27/11) để làm bằng stub; B7 để nối thật
- **Mục tiêu:** Console API (FastAPI, `livedeal.main:app`) + trang tĩnh: kết nối, tạo task, xem điều kiện và timeline, Xác nhận/Từ chối/Dừng. Merge bản stub sáng 28/11 để P3 làm B10. **Nút Huỷ đơn ẩn** cho đến khi A6 và A10 phần huỷ merge (30/11).
- **File:** `AG/agent/livedeal/{console_api.py, main.py, static/**}`, `AG/agent/tests/test_console_api.py`
- **Interface:** route trong Plan B Task B8; callback `https://<agent>/api/connect/callback`; cookie `HttpOnly; Secure; SameSite=Lax`.
- **Tham chiếu:** Spec 8.1, 8.2, 8.9 · Plan B Task B8
- **Acceptance:** test trong Plan B B8 xanh; trên trình duyệt chạy được kịch bản M3 (đủ Spec mục 9 bước 2–7 khi A4 xong).
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_console_api.py`
- **Branch:** `p1/b8-console-stub` (merge sáng 28/11 cho B10), rồi `p1/b8-console` (merge chiều 29/11 sau B7)

### A12b — Deploy bản đủ
- **Owner:** P1 · **P0** · TODO · **Ngày:** 29/11 chiều
- **Dependency:** A12a, A10, B8
- **Mục tiêu:** thêm AgentApiService và Agent (Console + runtime + `agent-db`) vào VPS.
- **File:** `BE/docker-compose.prod.yml`, `deploy/**` (Dockerfile Agent do P3 cung cấp)
- **Tham chiếu:** Plan A Task A12 bước 2 · Plan B Task B10
- **Acceptance:** mốc M3 đạt trên URL công khai.
- **Test:** kịch bản M3 · **Branch:** `p1/a12-deploy` · **Merge:** khi M3 đạt

### A6 — Quyền huỷ đơn, hoàn kho và voucher
- **Owner:** P1 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** A5
- **Mục tiêu:** `[Authorize]` + kiểm chủ đơn ở cancel; huỷ → release theo `operationId`, trả lượt voucher, mỗi đơn một lần.
- **File:** `BE/src/OrderService/**`, consumer mới ở LivestreamService và ShopService
- **Tham chiếu:** Spec BE5, BE12 · Plan A Task A6
- **Acceptance:** người khác huỷ → 403; chủ đơn huỷ → tồn và `UsedQuantity` trả đúng; event huỷ gửi lại → không cộng thêm.
- **Test:** `python BE/scripts/order-invariants.py` (thêm ca huỷ) · **Branch:** `p1/a6-cancel` · **Merge:** sáng 30/11 — sau đó P2 mới mở route huỷ của AgentApi, P1 mới hiện nút Huỷ ở Console

### A4 — Voucher của live, mã riêng, ví voucher
- **Owner:** P1 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** A5, A9 (voucher riêng gửi qua kênh grant)
- **Mục tiêu:** `ShopVoucher.LivestreamId`, `TargetAccountId`; `CustomerVoucher`; nút "Tung mã"; kiểm voucher live/mã riêng trong `LiveOrderPricing`; publish `LivestreamVoucherChanged` (mã riêng không broadcast ra group SignalR chung).
- **File:** ShopService voucher + migration, `LiveOrderPricing.cs`, FE seller live page; consumer trong LivestreamService
- **Interface ra:** schema `Voucher` của contract; event `LIVE_VOUCHER_STARTED/ENDED` (mã riêng chỉ cho grant người nhận — P2 nối vào A9).
- **Tham chiếu:** Spec BE2, BE3 · Plan A Task A4
- **Acceptance:** test `Quote_VoucherOtherLive`, `Quote_VoucherOtherAccount`; Tung mã → Agent nhận event ≤ 3 giây; mã riêng không lộ trong event của live.
- **Test:** `dotnet test BE/src/OrderService/OrderService.Tests` · **Branch:** `p1/a4-live-voucher` · **Merge:** trước M4

### A7 — AgentApiService: khung, grant, luồng kết nối
- **Owner:** P2 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** A-C
- **Mục tiêu:** project mới, schema `agent_api` (5 bảng, có `token_hash`, `grant_orders.operation_id`), `connect/authorize`, `grants/exchange` (UPDATE có điều kiện), `GrantAuth`, `InternalJwt` (`agent=true`), trang `/connect-agent`, route Ocelot `/agent-api`, thêm service vào compose. **Trang "Ứng dụng đã kết nối" để A7b.**
- **File:** `BE/src/AgentApiService/**`, `ocelot*.json`, `BE/docker-compose*.yml`, `BE/.env.example`, `FE/src/app/(root)/connect-agent/**`, `FE/src/services/api/agent/**`
- **Interface ra:** `connect` và `POST /grants/exchange`, `GET /me` đúng contract.
- **Tham chiếu:** Spec 6.1–6.3 · Plan A Task A7
- **Acceptance:** test trong Plan A A7 xanh; luồng FE → `/me` trả đúng tài khoản.
- **Test:** `dotnet test BE/src/AgentApiService/AgentApiService.Tests`
- **Branch:** `p2/a7-grants` · **Merge:** trước A8

### A8 — AgentApi: đọc live, link, sản phẩm, comment
- **Owner:** P2 · **P0** · TODO · **Ngày:** 28/11
- **Dependency:** A7, A2
- **Mục tiêu:** `/links/resolve`, `GET /lives/{id}`, `/cart`, `/products/{id}`, `POST /comments` (gọi endpoint A2, rate limit theo `(accountId, liveId)`).
- **File:** `BE/src/AgentApiService/**`
- **Interface ra:** đúng contract; test `ContractShape_MatchesExamples`.
- **Tham chiếu:** Spec 6.4 · Plan A Task A8
- **Acceptance:** test Plan A A8 xanh; comment bằng grant thật hiện 🤖 trong live.
- **Test:** `dotnet test BE/src/AgentApiService/AgentApiService.Tests` · **Branch:** `p2/a8-read-live` · **Merge:** trước A9

### A9 — AgentApi: snapshot + luồng event bằng poll
- **Owner:** P2 · **P0** · TODO · **Ngày:** 28/11
- **Dependency:** A8, A3
- **Mục tiêu:** `LiveEventLog` (epoch, seq, 500 event), `LivePoller` 1,5 giây, `GET /snapshot` cùng khoá poller, `GET /events` SSE, `GrantChannels` cho event riêng của grant (đơn, thu hồi, voucher riêng).
- **File:** `BE/src/AgentApiService/**`
- **Interface ra:** contract mục `events`, `GET /lives/{liveId}/snapshot`, lỗi `CURSOR_EXPIRED`.
- **Tham chiếu:** Spec 6.5 · Plan A Task A9
- **Acceptance:** test Plan A A9 xanh (cursor khác epoch → 410; snapshot là mốc; ghim A→B ra hai event; event grant không lộ sang grant khác); `curl -N` thấy event ≤ 3 giây.
- **Test:** `dotnet test BE/src/AgentApiService/AgentApiService.Tests` · **Branch:** `p2/a9-events` · **Merge:** trước tích hợp M2

### A9b — Token nghe + đẩy Agent khỏi phòng
- **Owner:** P2 · **P0** · TODO · **Ngày:** 29/11 sáng
- **Dependency:** A7
- **Mục tiêu:** token LiveKit chỉ subscribe, ẩn, 10 phút; endpoint kick (`RemoveParticipant`) dùng khi thu hồi grant.
- **File:** `LivekitService.cs`, controller nội bộ LiveKit (LivestreamService), `BE/src/AgentApiService/**`
- **Interface ra:** `GET /lives/{liveId}/media-token` → `{ url, token, identity, hostIdentity, expiresAt }`.
- **Tham chiếu:** Spec 6.6, BE6b · Plan A Task A9b
- **Acceptance:** script `livekit` Python dùng token: nghe được track host; publish bị từ chối; không hiện trong danh sách người xem; kick → bị đẩy ra.
- **Test:** script nghiệm thu trong plan · **Branch:** `p2/a9b-listen-token` · **Merge:** 29/11 trước 14:00 — A12b cần A9b vì trên LiveKit Cloud không dùng được token tự ký

### A10 — AgentApi: giỏ, quote, đặt đơn (huỷ đơn sau A6)
- **Owner:** P2 · **P0** · TODO · **Ngày:** 29/11
- **Dependency:** A5, A7
- **Mục tiêu:** `IdempotencyFilter` (chèn trước, chỉ lưu kết quả cuối), `/my-cart`, `/quote`, `PlaceOrderHandler` (khoá grant, giữ chỗ `grant_orders`), `by-operation`, `GET /orders/{id}`. **Không đăng ký route huỷ đơn** ngày 29: route `POST /orders/{id}/cancel` chỉ thêm sau khi A6 (kiểm quyền chủ đơn + hoàn kho) merge, ngày 30/11, cùng branch mới `p2/a10-cancel`.
- **File:** `BE/src/AgentApiService/**`; endpoint bọc logic giỏ live trong LivestreamService → nhờ P1 nếu cần sửa file của P1
- **Interface ra:** đúng contract các endpoint đơn, giỏ, voucher, địa chỉ.
- **Tham chiếu:** Spec 6.4, 6.6 · Plan A Task A10
- **Acceptance:** test Plan A A10 xanh; tắt AgentApi ngay sau khi đặt, bật lại, gửi cùng mã → vẫn một đơn.
- **Test:** `dotnet test BE/src/AgentApiService/AgentApiService.Tests` · **Branch:** `p2/a10-orders` · **Merge:** 29/11 trước 14:00

### A11 — Catalog mẫu
- **Owner:** P2 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** M3
- **Mục tiêu:** `POST /api/demo/sample-catalog` (chỉ `DEMO_MODE`): 5 sản phẩm, 2 voucher đúng Plan A; nút FE.
- **File:** `BE/src/ShopService/ShopService.Api/Controllers/DemoController.cs`, nút FE trong `FE/src/components/demo/**` (mới); gắn nút vào trang quản lý shop (của P1) bằng PR một dòng, P1 duyệt
- **Tham chiếu:** Spec BE11 · Plan A Task A11
- **Acceptance:** shop mới bấm nút → mở live và thêm được sản phẩm vào giỏ live; gọi lần hai → 409.
- **Test:** thủ công · **Branch:** `p2/a11-sample-catalog` · **Merge:** trước A11b

### A11b — Quick Demo
- **Owner:** P2 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** A11
- **Mục tiêu:** `POST /api/demo/kit` tạo người bán (shop đã duyệt + catalog) và người mua (có địa chỉ); rate limit 3 lần/giờ/IP ở Gateway.
- **File:** `DemoController.cs`, `ocelot*.json`, nút FE trong `FE/src/components/demo/**`; gắn vào trang chủ (của P1) bằng PR một dòng, P1 duyệt
- **Tham chiếu:** Spec BE14 · Plan A Task A11b
- **Acceptance:** bấm nút → đăng nhập được cả hai; người bán mở live ngay; người mua đặt được đơn.
- **Test:** thủ công · **Branch:** `p2/a11b-demo-kit` · **Merge:** trước M4

### A7b — Trang "Ứng dụng đã kết nối" (thu hồi)
- **Owner:** P2 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** A7, A9 (gửi `GRANT_REVOKED`), A9b (kick)
- **Mục tiêu:** liệt kê grant, nút thu hồi.
- **File:** `FE/src/app/customer/(hasSidebar)/connected-apps/**`, `BE/src/AgentApiService/**`
- **Tham chiếu:** Spec 6.2 · Plan A Task A7
- **Acceptance:** thu hồi → SSE nhận `GRANT_REVOKED`, request sau trả 401, Agent bị đẩy khỏi phòng LiveKit.
- **Test:** thủ công + `dotnet test …AgentApiService.Tests` · **Branch:** `p2/a7b-revoke-page` · **Merge:** trước M4

### B9 — Scenario Runner + báo cáo
- **Owner:** P2 (runner, YAML) + P3 (sửa Agent theo kết quả) · **P1** · TODO · **Ngày:** 30/11–01/12
- **Dependency:** A4, A11, B3, M3
- **Mục tiêu:** runner đóng vai người bán bằng API seller, đưa `SELLER_SPEECH` thẳng vào Agent; S01–S08 trước; baseline không nghe, không hỏi.
- **File:** `AG/agent/livedeal/scenario/**`, `AG/scenarios/**`
- **Tham chiếu:** Spec 10 (bảng S01–S18) · Plan B Task B9
- **Acceptance:** `out/report.md` có S01–S08 + baseline; tách kết quả FakeLlm và LLM thật.
- **Test:** `uv run --directory livedeal-agent/agent python -m livedeal.scenario.runner ../scenarios --report out/report.md`
- **Branch:** `p2/b9-scenarios` · **Merge:** 01/12

### B2b — Sửa model theo review
- **Owner:** P3 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** không
- **Mục tiêu:** `Fact.live_product_id`; toán tử `>`/`<`; bỏ `weight`; `deadline_at`; `Limits.max_listen_minutes`; `Event.seq/cursor` nullable; model `Live`, `Voucher`, `Snapshot`, `QuoteLine`; `Quote` bỏ `price_version`, thêm `lines`; `Order` thêm trường; bỏ bảng `actions`, `processed_events`; `CartItem.category`.
- **File:** `AG/agent/livedeal/{models.py, constraints.py, db.py}`, `AG/agent/tests/**`; thêm sẵn thư viện cả nhóm cần vào `pyproject.toml`/`uv.lock`
- **Interface ra:** đúng mục `schemas` của contract v1.2.0.
- **Tham chiếu:** Plan B Task B2b
- **Acceptance:** test Plan B B2b xanh; mọi example trong contract parse được bằng model (mở rộng `test_contract.py`).
- **Test:** `uv run --directory livedeal-agent/agent pytest -q`
- **Branch:** `p3/b2b-models` · **Merge:** sáng 27/11, trước B1b

### B1b — Client theo contract
- **Owner:** P3 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** B2b, A-C
- **Mục tiêu:** `get_snapshot`, cursor chuỗi, `CURSOR_EXPIRED`, `get_order_by_operation`, `get_media_token`, idempotency chỉ ở POST có tác dụng phụ, `place_order` theo `operation_id`; bỏ `get_chat`. Dựng `FakePlatform` trong `tests/fakes.py` từ contract.
- **File:** `AG/agent/livedeal/platform_client.py`, `AG/agent/tests/{fakes.py, test_platform_client.py}`
- **Tham chiếu:** Plan B Task B1b
- **Acceptance:** test Plan B B1b xanh.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q`
- **Branch:** `p3/b1b-client-contract` · **Merge:** 27/11

### B4 — LLM gateway + hiểu yêu cầu
- **Owner:** P3 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** B2b
- **Mục tiêu:** `LlmGateway` trên `ChatOpenAI` (`gpt-5.4-mini`, temperature 0, timeout 20 giây, thử lại 1 lần); `parse_request` với `CATEGORIES` cố định và clarifications.
- **File:** `AG/agent/livedeal/llm.py`, `AG/agent/tests/test_llm_parse.py`
- **Tham chiếu:** Spec 8.1 · Plan B Task B4
- **Acceptance:** test Plan B B4 xanh (FakeLlm).
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_llm_parse.py`
- **Branch:** `p3/b4-llm-parse` · **Merge:** 27/11

### B7a — Khung runtime (hàng đợi + LangGraph)
- **Owner:** P3 · **P0** · TODO · **Ngày:** 27/11
- **Dependency:** B1b
- **Mục tiêu:** `TaskInbox`, `TaskWorker`, `AgentState`, graph `perceive → evaluate → decide → act` với node rỗng; snapshot → SSE trên `FakePlatform`; checkpoint `MemorySaver`.
- **File:** `AG/agent/livedeal/{graph.py, runtime.py}`, `AG/agent/tests/test_runtime.py`
- **Interface ra (cho P1):** `runtime.submit_user_action(task_id, payload)`, `runtime.get_state(task_id)`, `Supervisor.start(task)` — chữ ký chốt và gửi P1 trong ngày 27/11 để P1 làm B8 bằng stub; bản chạy thật có ở B7.
- **Tham chiếu:** Spec 8.3 · Plan B Task B7
- **Acceptance:** một task chạy hết một vòng trên FakePlatform: snapshot → event → state lưu cursor.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_runtime.py`
- **Branch:** `p3/b7a-runtime-skeleton` · **Merge:** 27/11

### B5 — Listener + Perception
- **Owner:** P3 · **P0** · TODO · **Ngày:** 28/11
- **Dependency:** B-S (giá trị `SPEECH_NEEDS_CONFIRM`), B4. Trên máy dùng token tự ký bằng key dev; trên URL công khai cần A9b (nghiệm thu ở A12b/M3)
- **Mục tiêu:** `OpenAiSpeechToText` (`gpt-transcribe`, `language="vi"`); Listener chỉ nghe track `hostIdentity`, VAD, giới hạn 60 phút, dừng khi 401; `apply_snapshot`, `apply_event`, `resolve_product` (cửa sổ đổi ghim), `match_answer`, `extract_seller_facts` (`certainty`, đổi đơn vị, câu trích nguyên văn), `merge_fact` (đính chính, chế độ xác nhận hai lần).
- **File:** `AG/agent/livedeal/{stt.py, listener.py, perception.py}`, test tương ứng
- **Tham chiếu:** Spec 8.3, 8.7, 8.10 · Plan B Task B5
- **Acceptance:** test Plan B B5 xanh; nghiệm thu thật: nói vào mic "nồi AF-500 dung tích năm phẩy năm lít" → fact `capacity_liter=5.5` kèm câu gốc ≤ 3 giây.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_perception.py tests/test_listener.py`
- **Branch:** `p3/b5-listener` · **Merge:** 28/11

### B6 — Tool gateway + AI viết câu hỏi
- **Owner:** P3 · **P0** · TODO · **Ngày:** 29/11
- **Dependency:** B5
- **Mục tiêu:** `compose_question` + `question_allowed` + `fallback_question`; `ToolGateway` (quyền, giới hạn, chống trùng, kiểm `stopped`); `prepare_order`/`send_order`; khoá giỏ có số lần thêm.
- **Quy tắc Question Composer (Spec 8.7):** input của `compose_question` **chỉ** gồm `item.name`, nhãn thông số cần hỏi và tối đa 2 câu người bán gần nhất. **Không** truyền ngân sách, giá tối đa, điều kiện khác của task, thông tin tài khoản, địa chỉ hay chat. `question_allowed` chặn câu có số kèm đơn vị tiền.
- **File:** `AG/agent/livedeal/gateway.py`, `AG/agent/tests/test_gateway.py`
- **Tham chiếu:** Spec 8.5, 8.7 · Plan B Task B6
- **Acceptance:** test Plan B B6 xanh (test chụp prompt gửi FakeLlm: không chứa ngân sách, giá tối đa hay điều kiện của task; câu có tiền/thiếu tên món → câu dự phòng; gửi lại y nguyên request đặt đơn).
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_gateway.py`
- **Branch:** `p3/b6-gateway` · **Merge:** 29/11 trưa

### B7 — Policy + LangGraph đầy đủ
- **Owner:** P3 · **P0** · TODO · **Ngày:** 29/11
- **Dependency:** B7a, B6; tích hợp thật cần A9, A10
- **Mục tiêu:** `decide` theo Spec 8.6; node đầy đủ (hỏi, thẻ xác nhận kiểm lại đủ điều kiện, `prepare_order` → `send_order`, đối soát `by-operation`, chỉ đối soát sau khi dừng); timer `QUESTION_TIMEOUT`, `CONFIRM_TIMEOUT`, `TASK_DEADLINE`, `ORDER_RETRY`; `Supervisor` (1 task/tài khoản, 10 toàn hệ thống); `AsyncPostgresSaver`. Plan B đặt B3 trước B7; để giữ đường găng, B7 gọi `choose_best_offers` bản tạm **cùng chữ ký** (quote không voucher và với voucher đầu tiên áp được), B3 thay ruột ngày 30.
- **File:** `AG/agent/livedeal/{policy.py, graph.py, runtime.py}`, test tương ứng
- **Tham chiếu:** Spec 8.2, 8.3, 8.6 · Plan B Task B7
- **Acceptance:** test Plan B B7 xanh (gồm `test_demo_flow_reaches_ordered`, `test_restart_in_ordering_resends_saved_request`, `test_state_roundtrip_postgres`); kịch bản M3 chạy với AgentApi thật trên máy.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q`
- **Branch:** `p3/b7-runtime` · **Merge:** 29/11 trước 15:00 (để P1 kịp B8, A12b)

### B3 — Chọn voucher tốt nhất
- **Owner:** P3 · **P1** · TODO · **Ngày:** 30/11
- **Dependency:** B7
- **Mục tiêu:** `choose_best_offers` (tối đa 5 quote mỗi lượt, cache có hạn, bỏ cache khi voucher đổi); thay cách báo giá tạm trong B7.
- **File:** `AG/agent/livedeal/pricing.py`, `AG/agent/tests/test_pricing.py`, chỗ gọi trong `graph.py`
- **Tham chiếu:** Spec 8.5 · Plan B Task B3
- **Acceptance:** test Plan B B3 xanh; tung mã LIVE200K → thẻ mới với tổng 1.410.000đ.
- **Test:** `uv run --directory livedeal-agent/agent pytest -q tests/test_pricing.py`
- **Branch:** `p3/b3-pricing` · **Merge:** trước M4

### B10 — Đóng gói Agent để deploy
- **Owner:** P3 · **P0** · TODO · **Ngày:** 28/11
- **Dependency:** B7a; B8 bản stub (có `livedeal.main:app`)
- **Mục tiêu:** `AG/Dockerfile` chạy `uvicorn livedeal.main:app`, thêm service `agent` vào `AG/docker-compose.yml`; P1 dùng trong A12b. Phần VPS/Caddy của Plan B B10 do P1 làm trong A12b.
- **File:** `AG/Dockerfile`, `AG/docker-compose.yml`, `AG/.env.example`
- **Tham chiếu:** Plan B Task B10
- **Acceptance:** `docker compose -f livedeal-agent/docker-compose.yml up -d --build` → `GET /api/me` trả 401 (chưa kết nối) thay vì lỗi.
- **Test:** lệnh trên · **Branch:** `p3/b10-agent-image` · **Merge:** 28/11 tối

---

## Cắt scope khi chậm

Kiểm ở mỗi mốc; cắt theo thứ tự, chỉ cắt bước sau khi bước trước chưa đủ.

| Mức | Khi | Dấu hiệu | Cắt / lùi |
|---|---|---|---|
| 1 | Tối 27 | A7 chưa xong | Tạo grant bằng tay trong DB để P3 tích hợp; trang `/connect-agent` xong trước M3 |
| 2 | Tối 28 | A9 SSE chưa ổn | Agent tạm gọi `GET /snapshot` mỗi 2 giây (cùng contract) |
| 3 | Tối 28 | Nghe sai con số nhiều | Bật `SPEECH_NEEDS_CONFIRM=true` (đã có trong thiết kế) |
| 4 | Tối 28 | A5 chưa xong | **Không** đặt đơn qua checkout cũ (thiếu kiểm `expectedTotal` và chống trùng theo `operationId`). P1 dồn sức A5 sáng 29 (B8 đã có bản stub); M3 nghiệm thu phần đến thẻ xác nhận đúng hạn, phần đặt đơn khi A5 + A10 merge |
| 5 | Trưa 29 | B6 AI viết câu chưa ổn | Chỉ gửi câu dự phòng theo mẫu |
| 6 | Trưa 29 | B8 chưa xong | Tạo task bằng script gọi Console API; giao diện xong trước M4 |
| 7 | Tối 29 | M3 chỉ chạy trên máy | Deploy đủ sáng 30 |
| 8 | Tối 30 | M4 chưa đạt | Dùng sáng 01/12; vẫn chưa xong thì lùi theo thứ tự: `auto_order` → B9 chỉ S01–S05 → ví voucher và claim → trang thu hồi (giữ API) → giới hạn đơn theo ngày |

**Không cắt:** nghe người bán, AI viết câu hỏi có kiểm, thẻ xác nhận, đặt đơn COD theo mã thao tác (kiểm `expectedTotal`), kiểm quyền trước khi mở huỷ đơn, huỷ đơn hoàn kho, chống chèn lệnh, deploy công khai.
