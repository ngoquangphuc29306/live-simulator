# Kế hoạch A — Nền tảng live-simulator + Agent API

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chạy được live-simulator, sửa các chỗ thiếu (BE2–BE13) và thêm service `AgentApiService` để một Agent bên ngoài đọc live, comment, thêm giỏ, đặt và huỷ đơn qua `/agent-api/v1`.

**Architecture:** Giữ nguyên các microservice .NET 8 của stream-cart (Api / Application / Infrastructure, MediatR, EF Core PostgreSQL, Mongo cho chat, RabbitMQ, Redis, SignalR, Ocelot). Thêm một service mới (AgentApiService) đứng sau Ocelot, có schema riêng trong PostgreSQL của nền tảng, tạo event bằng poll (không Redis, không SignalR relay), gọi endpoint `/internal/...` của service khác bằng JWT nội bộ mang danh tính người dùng và claim `agent=true`.

**Tech Stack:** .NET 8, EF Core + Npgsql, MongoDB.Driver, MassTransit/RabbitMQ (chỉ nơi service hiện có đã dùng), xUnit; AgentApiService không dùng Redis, SignalR client hay RabbitMQ; Next.js 15 / React 19 / Tailwind 4 cho FE.

**Spec:** `docs/superpowers/specs/2026-11-26-livedeal-agent-architecture-design.md` (đọc kèm, mục 6 và 7).

**Kế hoạch đi cùng:** `docs/superpowers/plans/2026-11-26-livedeal-agent.md` (phía Agent). Hợp đồng chung là bảng endpoint mục 6.4 và envelope event mục 6.5 của spec.

## Global Constraints

- **Làm việc trên bản clone của GitHub `ngoquangphuc29306/live-simulator`**, không dùng thư mục `live-simulator-be/` trong workspace cục bộ (bản cục bộ còn bí mật của tác giả gốc). Clone: `git clone -c core.longpaths=true https://github.com/ngoquangphuc29306/live-simulator.git C:\ls`.
- Đường dẫn trong kế hoạch tính từ gốc repo; `BE = live-simulator-be/StreamCartMicroservices/StreamCartMicroservices`, `FE = live-simulator-fe`.
- Không commit `.env`, key, mật khẩu. Biến mới đi vào `BE/.env.example` với giá trị giả.
- Tiền là số nguyên VND (`decimal` không phần lẻ trong .NET). So ngân sách bằng `<=`.
- `DEMO_MODE=true` bật ba thứ: tự xác thực tài khoản, tự duyệt shop, tự duyệt nội dung live.
- Phí ship = `Shop.SimulatedShippingFee`, mặc định `20000`.
- Giới hạn grant mặc định: `maxOrdersPerDay = 5`, `allowedPaymentMethods = ["COD"]`, `maxCommentsPerLivePerMinute = 2`; comment cắt ở 300 ký tự.
- Mã kết nối hết hạn 5 phút, dùng một lần. Idempotency key giữ 24 giờ. Bộ đệm event giữ 1 giờ.
- Scope đúng 5 giá trị: `live.read`, `live.comment`, `cart.write`, `order`, `voucher.claim`.
- Chat không phân biệt vai người gửi. Chỉ comment của Agent có cờ Agent và huy hiệu 🤖.
- Sửa nghiệp vụ (giá, tồn, voucher, huỷ) áp cho **mọi người mua**, không chỉ Agent.
- **Endpoint nội bộ** nằm dưới `/internal/...` của service và đòi claim `agent=true`; Gateway không route tiền tố này. Không đặt endpoint nội bộ dưới `/api/...`.
- **Mã thao tác đặt đơn** `operationId` (Agent gửi `order:{taskId}:{attempt}`) đi suốt AgentApi → OrderService; khoá duy nhất ở bảng đơn.
- Hợp đồng hiện hành: `docs/contract/agent-api-examples.json` **v1.2.0**. Response thật phải khớp mục `schemas` của file này.
- Bốn test đơn hàng bắt buộc (spec mục 16): gửi lại cùng `operationId` → một đơn; tổng khác `expectedTotal` → từ chối; vượt giới hạn grant → 403; hai người mua chiếc cuối → một đơn.
- Hợp đồng: `docs/contract/agent-api-examples.json` (Task A-C). Đổi hợp đồng = sửa file đó trước.

## Review Focus

1. Hai người cùng đặt sản phẩm còn 1 chiếc → đúng một đơn thành công, đơn kia nhận `OUT_OF_STOCK` (Task A5 có test).
2. Người bán đổi giá giữa lúc Agent quote và đặt → checkout từ chối `PRICE_CHANGED` vì tổng khác `expectedTotal`, không tạo đơn giá mới (Task A5 có test).
3. Token nghe của Agent dùng để publish âm thanh hoặc gửi data → LiveKit từ chối; Agent không hiện trong danh sách người xem (Task A9b có kiểm).
4. Gửi lại cùng `operationId` sau khi mất phản hồi, kể cả khi AgentApi đã khởi động lại → trả đơn cũ, không có đơn thứ hai (Task A5 có test).
5. Grant bị thu hồi khi SSE đang mở → SSE phát `GRANT_REVOKED` rồi đóng, request tiếp theo 401 (Task A9 có test).

## File Structure

| Vùng | File | Trách nhiệm |
|---|---|---|
| Chạy cục bộ | `BE/docker-compose.local.yml`, `BE/.env.example`, `BE/scripts/init-db.ps1` | Postgres, Mongo, tạo bảng ✅ |
| Demo mode | `BE/src/Shared/Shared.Common/DemoMode.cs` | `DemoMode.IsOn` |
| Comment Agent | Endpoint `/internal/livestream-chat/agent-message` ở LivestreamService, component chat FE | Huy hiệu 🤖 |
| Giá/tồn live | `LivestreamProduct.cs`, `InternalStockController.cs` (mới), bảng `StockReservations` | `Version`, giữ/nhả tồn theo `operationId` |
| Voucher | `ShopService.Domain/Entities/ShopVoucher.cs`, `ShopService.Domain/Entities/CustomerVoucher.cs` (mới), `ShopService.Api/Controllers/ShopVoucherController.cs` | Voucher live, mã riêng, ví |
| Giá đơn | `LiveOrderPricing.cs`, `InternalCheckoutController.cs` (mới), `Orders.OperationId` | Quote duy nhất, checkout theo mã thao tác |
| Huỷ đơn | `OrderService.Api/Controllers/OrderController.cs`, `CancelOrderCommandHandler.cs`, consumer mới ở LivestreamService và ShopService | Quyền huỷ, trả tồn và voucher |
| Agent API | `BE/src/AgentApiService/{AgentApiService.Api, .Application, .Infrastructure, .Tests}` | Spec mục 6: grant, poll → SSE, đặt đơn; không Redis, không RabbitMQ |
| Hợp đồng | `docs/contract/agent-api-examples.json` | Mẫu request/response/event dùng chung |
| Quick Demo | `DemoController.cs`, nút FE trang chủ | Bộ tài khoản demo |
| FE | `FE/src/app/(root)/connect-agent/page.tsx`, `FE/src/app/customer/(hasSidebar)/connected-apps/page.tsx` | Kết nối và thu hồi Agent |

---

### Task A0: Chạy được nền tảng trên máy

**Files:**
- Create: `BE/docker-compose.local.yml`, `BE/.env.example` (bổ sung), `BE/scripts/migrate.ps1`
- Modify: `README.md` (mục "Chạy backend")

**Interfaces:**
- Produces: stack chạy bằng `docker compose -f docker-compose.yml -f docker-compose.local.yml up --build`; Gateway ở `http://localhost:8000`, LiveKit `ws://localhost:7880`.

- [ ] **Step 1:** Viết `docker-compose.local.yml` thêm `postgres:16` (db `streamcart`), `mongo:7`; đặt `POSTGRES_HOST=postgres` và chuỗi Mongo cho các service cần (LivestreamService, các service khác dùng Mongo nếu có — grep `MongoDB` trong `appsettings*.json`). Không chạy `chatbot-service`, `delivery-service`, `payment-service` nếu checkout COD không cần (kiểm bằng cách thử Step 4).
- [ ] **Step 2:** `scripts/migrate.ps1` chạy `dotnet ef database update` cho từng project Infrastructure có thư mục `Migrations` (Account, Shop, Product, Livestream, Cart, Order), với connection string lấy từ `.env`.
- [ ] **Step 3:** Chạy stack + migrate.
  Run: `docker compose -f docker-compose.yml -f docker-compose.local.yml up --build -d; ./scripts/migrate.ps1`
  Expected: mọi container `running`, không service nào restart liên tục (`docker compose ps`).
- [ ] **Step 4:** Nghiệm thu bằng FE thật (`npm run dev` trong `FE`, `.env.local` trỏ `http://localhost:8000`): đăng ký hai tài khoản (cần Task A1 nếu bị chặn xác thực email — làm A1 rồi quay lại), tạo shop, thêm sản phẩm, tạo live, bật camera; tài khoản thứ hai xem được video và chat.
- [ ] **Step 5:** Ghi các lệnh vào `README.md`, commit.

```bash
git add live-simulator-be/StreamCartMicroservices/StreamCartMicroservices/docker-compose.local.yml live-simulator-be/StreamCartMicroservices/StreamCartMicroservices/.env.example live-simulator-be/StreamCartMicroservices/StreamCartMicroservices/scripts README.md
git commit -m "chore(be): run the platform locally with compose and migrations"
```

**Mốc dừng (spec mục 12):** hết 27/11 chưa qua Step 4 thì báo nhóm quyết thu gọn service hoặc viết backend tối giản.

### Task A1: Chế độ demo (BE13)

**Files:**
- Create: `BE/src/Shared/Shared.Common/DemoMode.cs`
- Modify: `AccountService.Application/Services/AuthService.cs` (đăng ký), `ShopService.Application/Handlers/CreateShopCommandHandler.cs`, `LivestreamService.Application/Handlers/CreateLivestreamCommandHandler.cs`, `docker-compose.yml` (thêm `DEMO_MODE=${DEMO_MODE}` cho 3 service)

**Interfaces:**
- Produces: `public static class DemoMode { public static bool IsOn { get; } }` — đọc `Environment.GetEnvironmentVariable("DEMO_MODE") == "true"`.

- [ ] **Step 1:** Thêm `DemoMode`. Khi `IsOn`: tài khoản mới có `IsVerified = true`; shop mới gọi `shop.Approve("demo")`; live mới có `ApprovalStatusContent = true` (dùng method sẵn có của entity nếu có, không set field trực tiếp nếu entity có private setter).
- [ ] **Step 2:** Nghiệm thu: `DEMO_MODE=true`, đăng ký tài khoản mới → đăng nhập ngay được; tạo shop → trạng thái Approved; tạo live → xem được từ tài khoản khác. `DEMO_MODE` trống → hành vi cũ.
- [ ] **Step 3:** Commit `feat(be): demo mode skips email verification and approvals`.

### Task A-C: Đóng băng hợp đồng Agent API (sáng 27/11, cả nhóm)

**Files:** Create `docs/contract/agent-api-examples.json`

**Interfaces:** một object; mỗi khoá là một endpoint trong spec mục 6.4 (`"GET /lives/{liveId}/cart"`, …) với `request` và `response` mẫu đầy đủ (camelCase, envelope `{ success, data, error }`), cùng một khoá `"events"` chứa một mẫu cho mỗi loại event ở spec 6.5 và mẫu lỗi `CURSOR_EXPIRED`, `PRICE_CHANGED`, `GRANT_REVOKED`.

- [x] **Step 1:** Viết file từ spec 6.4–6.5 (bản 1.0.0, 26/11).
- [ ] **Step 2:** Người làm Plan B và người làm AgentApi đọc và đồng ý.
- [x] **Step 3:** Commit `docs(contract): freeze agent api examples`.

### Task A0b: Upload ảnh chạy được

**Files:** `BE/.env` (không commit), `BE/.env.example`, `README.md`

**Interfaces:** `POST /api/image/upload` (AccountService `ImageController`, đang dùng Appwrite) trả `{ imageUrl }` như hiện tại; FE không đổi.

- [ ] **Step 1:** Tạo project Appwrite Cloud (gói miễn phí) và một bucket cho phép đọc công khai; điền `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_BUCKET_ID`, `APPWRITE_API_KEY` vào `.env`. Không viết code.
- [ ] **Step 2:** Nghiệm thu trên trình duyệt: tạo shop có logo và ảnh bìa, tạo sản phẩm có ảnh, ảnh hiện ở trang xem live.
- [ ] **Step 3:** Ghi vào `README.md` cách tạo project Appwrite; commit `docs: image upload setup`.

Nếu không dùng được Appwrite: lưu ảnh vào thư mục volume của AccountService và phục vụ qua Gateway (`/api/image/files/{name}`), giữ nguyên response `{ imageUrl }`.

### Task A2: Comment của Agent trong chat live (BE6)

**Files:**
- Modify: LivestreamService thêm endpoint nội bộ `POST /internal/livestream-chat/agent-message` (chỉ nhận JWT nội bộ có claim `agent=true`)
- Modify FE: component chat của màn hình xem live và màn hình seller (grep `ReceiveLivestreamMessage`)

**Interfaces:**
- Produces: endpoint nhận `{ livestreamId, senderId, displayName, text }`, phát `ReceiveLivestreamMessage` tới group `livestream_{id}` như chat thường, thêm trường `isAgent: true`. Không lưu, không phân biệt vai người gửi khác.
- FE: tin có `isAgent` hiện huy hiệu 🤖 và màu riêng.

- [ ] **Step 1:** Cài đặt endpoint + FE.
- [ ] **Step 2:** Nghiệm thu: gọi endpoint bằng JWT nội bộ → tab người xem và tab seller thấy tin có 🤖; gọi bằng JWT người dùng thường → 403; gọi qua Gateway `http://localhost:8000/internal/...` → 404.
- [ ] **Step 3:** Commit `feat(chat): agent comments in live chat`.

### Task A3: Version cho sản phẩm của live (BE10) + giữ/nhả tồn theo mã thao tác

**Files:**
- Modify: `LivestreamService.Domain/Entities/LivestreamProduct.cs`, migration `AddLivestreamProductVersionAndReservations`, controller nội bộ mới `LivestreamService.Api/Controllers/InternalStockController.cs`
- Test: `LivestreamService.Tests/LivestreamProductVersionTests.cs`

**Interfaces:**
- Produces: `int Version` trên `LivestreamProduct`, tăng 1 khi đổi **bất kỳ** trường nào (`Price`, `Stock`, `IsPin`, thuộc tính).
- Produces bảng `StockReservations { OperationId, LivestreamProductId, Quantity, ReleasedAt? }` khoá chính `(OperationId, LivestreamProductId)`.
- Produces (nội bộ, claim `agent=true` hoặc gọi từ OrderService):
  - `POST /internal/livestream-products/{id}/reserve` body `{ operationId, quantity, expectedVersion }`: nếu đã có reservation của `operationId` → 200 như lần trước. Ngược lại trong một giao dịch: `UPDATE "LivestreamProducts" SET "Stock" = "Stock" - @q, "Version" = "Version" + 1 WHERE "Id" = @id AND "Stock" >= @q AND "Version" = @v`; 0 dòng → 409 `OUT_OF_STOCK` hoặc `PRICE_CHANGED` (đọc lại để biết lý do); có dòng → ghi reservation.
  - `POST /internal/livestream-products/release` body `{ operationId }`: nhả mọi reservation chưa nhả của mã đó (`UPDATE … SET ReleasedAt = now() WHERE OperationId = @op AND ReleasedAt IS NULL RETURNING …`, cộng tồn đúng các dòng vừa đổi). Gọi lần hai → không cộng thêm.
  - Sau khi đổi tồn, phát `LivestreamProductStockUpdated` như luồng cũ.

- [ ] **Step 1: Test** `UpdatePrice_IncrementsVersion`, `UpdateStock_IncrementsVersion`, `SetPin_IncrementsVersion`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu bằng script `BE/scripts/race-reserve.ps1`: 2 reserve song song `quantity=1` vào `Stock=1` (hai mã khác nhau) → một 200, một 409, `Stock=0`; reserve lặp cùng mã → 200, tồn không trừ thêm; release hai lần → tồn chỉ cộng một lần; reserve với `expectedVersion` cũ → 409 `PRICE_CHANGED`.
- [ ] **Step 6:** Commit `feat(livestream): product version and stock reservations by operation id`.

### Task A4: Voucher của live, mã riêng, ví voucher (BE2, BE3)

**Files:**
- Modify: `ShopService.Domain/Entities/ShopVoucher.cs` (+`Guid? LivestreamId`, `Guid? TargetAccountId`), `ShopService.Api/Controllers/ShopVoucherController.cs`, handler `GetAvailableVouchersForCustomerHandler.cs`
- Create: `ShopService.Domain/Entities/CustomerVoucher.cs`, migration `AddLiveVoucherAndWallet`, publisher event `LivestreamVoucherChanged`
- Create: consumer `LivestreamService.Infrastructure/Messaging/LivestreamVoucherChangedConsumer.cs` phát lên hub
- Modify FE seller live page: nút **Tung mã** (chọn voucher của shop → gọi launch)

**Interfaces:**
- Produces entity: `CustomerVoucher { Guid Id, Guid AccountId, Guid VoucherId, DateTime ClaimedAt, DateTime? UsedAt, Guid? OrderId }`.
- Produces endpoints (ShopService):
  - `GET /api/vouchers/wallet` (Customer) → voucher trong ví, còn hạn, chưa dùng.
  - `POST /api/vouchers/{id}/claim` (Customer) → 200; voucher có `TargetAccountId` khác người gọi → 403.
  - `POST /api/vouchers/{id}/launch` body `{ livestreamId }` (Seller, chủ shop) → set `LivestreamId`, `IsActive=true`, publish `LivestreamVoucherChanged { voucherId, livestreamId, started: true, code, type, value, minOrderAmount, maxValue, endsAt, targetAccountId }`; nếu `TargetAccountId` có giá trị thì tạo `CustomerVoucher` cho người đó.
  - `POST /api/vouchers/{id}/deactivate` (đã có) → thêm publish `started: false` nếu voucher có `LivestreamId`.
  - `GET /api/vouchers/livestream/{livestreamId}` → voucher đang chạy của live đó.
- Produces hub events: `LivestreamVoucherStarted`, `LivestreamVoucherEnded` (payload như trên) tới group `livestream_{id}` và `livestream_viewers_{id}` **chỉ khi `TargetAccountId` là null**. Voucher có `TargetAccountId` không phát ra group chung (chỉ gửi riêng tới kết nối của `TargetAccountId`, hoặc người nhận đọc từ ví) để không lộ mã riêng cho người xem khác.
- Rule: voucher có `LivestreamId` chỉ hợp lệ cho đơn có cùng `LivestreamId`; voucher có `TargetAccountId` chỉ hợp lệ cho đúng tài khoản. Task này thêm hai kiểm đó vào `LiveOrderPricing` (Task A5) cùng test `Quote_VoucherOtherLive` (Reasons chứa `VOUCHER_INVALID:WRONG_LIVESTREAM`), `Quote_VoucherOtherAccount` (`VOUCHER_INVALID:NOT_TARGETED`).
- Voucher có `TargetAccountId` không vào log chung của live (Task A9): `LivestreamVoucherChanged` của mã riêng chỉ chuyển thành event riêng cho grant của người nhận.

- [ ] **Step 1:** Entity + migration + endpoints + publisher/consumer.
- [ ] **Step 2:** Nghiệm thu: seller bấm Tung mã → tab người xem nhận event (log console), `GET /api/vouchers/livestream/{id}` trả mã; deactivate → `LivestreamVoucherEnded`; mã riêng xuất hiện trong ví người nhận và claim bởi người khác bị 403.
- [ ] **Step 3:** Commit `feat(voucher): live vouchers, targeted codes and customer wallet`.

### Task A5: Quote duy nhất, phí ship giả lập, checkout theo mã thao tác (BE4, BE7)

**Files:**
- Create: `OrderService.Application/Services/LiveOrderPricing.cs`, `OrderService.Application/DTOs/LiveQuoteDto.cs`, `OrderService.Api/Controllers/InternalCheckoutController.cs`
- Modify: `ShopService.Domain/Entities/Shop.cs` (+`decimal SimulatedShippingFee = 20000`, migration), `Orders` (+`OperationId string?` có chỉ mục duy nhất, migration), `IShopServiceClient`, `LivestreamServiceClient`, `CreateLiveCartOrderCommandHandler.cs`, `OrderController.cs` (+quote endpoint), handler `vouchers/{code}/apply` ở ShopService
- Test: `BE/src/OrderService/OrderService.Tests/LiveOrderPricingTests.cs`, `BE/scripts/order-invariants.py`

**Interfaces:**
- Produces: `Task<LiveQuoteResult> LiveOrderPricing.QuoteAsync(Guid livestreamId, IReadOnlyList<LiveQuoteItem> items, string? voucherCode, Guid accountId)`.
  - `LiveQuoteItem(Guid LivestreamProductId, int Quantity)`.
  - `LiveQuoteResult { decimal Subtotal, decimal Discount, decimal ShippingFee, decimal Total, string? VoucherApplied, List<string> Reasons, DateTime ExpiresAt, List<LiveQuoteLine> Lines }`; `LiveQuoteLine { LivestreamProductId, ProductId, VariantId, ShopId, UnitPrice, Quantity, Stock, Version }`.
  - Giá và tồn từ LivestreamService, phí ship từ `Shop.SimulatedShippingFee`. Voucher kiểm: đúng shop, còn hạn, còn lượt, đủ đơn tối thiểu, `LivestreamId` khớp nếu có, `TargetAccountId` khớp nếu có. Voucher công khai dùng được không cần lưu ví. Giảm theo % làm tròn **xuống** đồng, không quá `MaxValue`. `Total = max(0, Subtotal − Discount) + ShippingFee`. `ExpiresAt` = sớm hơn giữa now+5 phút và hạn voucher.
  - Voucher không hợp lệ → `Reasons` có `VOUCHER_INVALID:<lý do>`, `VoucherApplied = null`.
- Produces: `POST /api/orders/livestream/{livestreamId}/quote` (Customer) body `{ items: [{ livestreamProductId, quantity }], voucherCode? }` → `LiveQuoteResult`.
- Produces (nội bộ, claim `agent=true`): `GET /internal/orders/by-operation/{operationId}` → đơn (đã thành công) hoặc 404.
- Produces (nội bộ, claim `agent=true`): `POST /internal/orders/livestream/{livestreamId}/checkout` body `{ operationId, accountId, items[], voucherCode?, paymentMethod, expectedTotal }` → `{ orderId, status, total }`. Địa chỉ = địa chỉ mặc định của `accountId` (không có → 409 `NO_DEFAULT_ADDRESS`). Các bước:
  0. Kiểm đơn có `OperationId` này đã tồn tại **trước**: `Pending` trở đi (đã thành công) → trả nguyên đơn (kể cả khi live đã kết thúc), **không** quote, giữ tồn hay trừ voucher lần nữa; `Failed` → trả lại đúng lỗi lần trước; `Draft` (đang dở) → nếu live đã kết thúc thì release (nếu đã giữ), đánh dấu `Failed`, trả 409 `LIVE_ENDED`, ngược lại làm tiếp từ bước 3.
  1. Live không ở trạng thái `live` → 409 `LIVE_ENDED`, không tạo gì.
  2. Tạo đơn `Draft` có `OperationId` (thêm hai giá trị `Draft`, `Failed` vào enum `OrderStatus`, chỉ dùng trong checkout; Agent và màn hình seller không thấy hai trạng thái này) (chỉ mục duy nhất: hai request cùng mã thì một cái lỗi trùng → đọc lại đơn và đi tiếp như bước 0).
  3. `QuoteAsync` (voucher kiểm theo các trường đã có của `ShopVoucher`; kiểm `LivestreamId`/`TargetAccountId` thêm ở Task A4); voucher được yêu cầu mà không hợp lệ → đơn `Failed`, 400 `VOUCHER_INVALID`; `Total != expectedTotal` → đơn `Failed`, 409 `PRICE_CHANGED` kèm quote mới.
  4. Reserve từng dòng (Task A3) với `operationId` và `Version` trong quote; lỗi → release theo mã, đơn `Failed`, 409 `OUT_OF_STOCK`/`PRICE_CHANGED`.
  5. Áp voucher: sửa handler apply thành `UPDATE … SET UsedQuantity = UsedQuantity + 1 WHERE Id = @id AND UsedQuantity < AvailableQuantity`, ghi `(operationId, voucherId)` để gọi lặp không trừ thêm; lỗi → release, đơn `Failed`, 409 `VOUCHER_EXHAUSTED`.
  6. Đơn chuyển `Draft` → `Pending` (trạng thái chờ xác nhận như luồng cũ); trả kết quả.
- Checkout web hiện có (`POST /api/orders/livestream/{id}/checkout`) dùng cùng hàm, tự sinh `operationId`, bỏ qua `UnitPrice`, `ShippingFee` từ client.
- Tồn và voucher nằm ở hai database khác nhau: không có một giao dịch chung. Đơn `Draft` treo khi service chết giữa chừng được làm tiếp khi gửi lại cùng mã; nếu không ai gửi lại thì tồn bị giữ — chấp nhận cho demo.

- [ ] **Step 1: Test** (fake client):

```csharp
[Fact] Quote_Basic: giá 1_590_000 × 1, ship 20_000, không voucher → Total == 1_610_000
[Fact] Quote_Voucher200k: FixedAmount 200_000, minOrder 1_000_000 → Discount 200_000, Total 1_410_000
[Fact] Quote_PercentCapped: 10% max 100_000 trên 1_590_000 → Discount 100_000
[Fact] Quote_PercentRoundsDown: 7% trên 1_234_567 → Discount 86_419
[Fact] Quote_BelowMinOrder → Reasons chứa "VOUCHER_INVALID:MIN_ORDER"
[Fact] Quote_DiscountAboveSubtotal → Total == ShippingFee
```

- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** `BE/scripts/order-invariants.py` chạy trên stack Docker, in PASS/FAIL cho: (a) gửi cùng `operationId` 3 lần, có 2 lần song song → đúng một đơn, tồn chỉ trừ một lần, voucher chỉ trừ một lượt; (b) đổi giá rồi checkout với `expectedTotal` cũ → 409, không có đơn; (c) hai checkout song song vào món còn 1 → một đơn, một 409; (d) voucher sai → 400, không có đơn; (e) đặt mới khi live đã kết thúc → 409 `LIVE_ENDED`, nhưng gửi lại `operationId` của đơn đã tạo trước đó sau khi live kết thúc vẫn trả đơn cũ.
- [ ] **Step 6:** Commit `feat(order): server-side quote and checkout by operation id`.

### Task A6: Quyền huỷ đơn và trả tài nguyên (BE5, BE12)

**Files:**
- Modify: `OrderService.Api/Controllers/OrderController.cs` (`CancelOrder`), `CancelOrderCommandHandler.cs`
- Create: `LivestreamService.Infrastructure/Messaging/OrderCancelledReleaseConsumer.cs`, `ShopService.Infrastructure/Messaging/OrderCancelledVoucherConsumer.cs`

**Interfaces:**
- `CancelOrder` có `[Authorize]`; cho phép khi người gọi là chủ đơn (claim `id` == `order.AccountId`), Seller có `ShopId` == shop của đơn, hoặc Admin; còn lại 403.
- Khi huỷ, `OrderChange` (đã phát) phải mang `operationId` của đơn và `LivestreamId` (thêm trường nếu chưa có). Consumer LivestreamService gọi `release` theo `operationId` (Task A3, gọi lặp không cộng thừa); consumer ShopService trả lượt voucher đã ghi theo `operationId` và xoá `UsedAt/OrderId` của `CustomerVoucher`.

- [ ] **Step 1:** Sửa controller + handler + 2 consumer.
- [ ] **Step 2:** Nghiệm thu: tài khoản khác huỷ đơn → 403; chủ đơn huỷ → tồn của live tăng lại đúng số lượng, `UsedQuantity` của voucher giảm 1; gửi lại sự kiện huỷ lần hai → không tăng thêm.
- [ ] **Step 3:** Commit `fix(order): authorize cancel and release stock and voucher on cancel`.

### Task A7: AgentApiService — khung, dữ liệu, grant, luồng kết nối (BE1 phần 1, BE9)

**Files:**
- Create: `BE/src/AgentApiService/AgentApiService.Api` (Program, controllers), `.Application`, `.Infrastructure` (AgentApiContext + migration `Init`), `.Tests`; Dockerfile; mục trong `docker-compose.yml` (cổng 7090); route Ocelot `/agent-api/{everything}` trong `ApiGateway/ApiGateway/ocelot.json` và `ocelot.Development.json`
- Create FE: `FE/src/app/(root)/connect-agent/page.tsx`, `FE/src/app/customer/(hasSidebar)/connected-apps/page.tsx`, `FE/src/services/api/agent/agentGrant.ts`

**Interfaces:**
- Bảng (schema `agent_api` trong PostgreSQL của nền tảng): đúng 5 bảng và cột như spec mục 6.1 (có `agent_grants.token_hash` duy nhất, `idempotency_keys.status`).
- Produces: `string Hash(string)` dùng SHA-256 cho client secret, mã kết nối, grant token (token lưu dạng hash, trả nguyên một lần).
- Produces endpoints:
  - `POST /agent-api/v1/connect/authorize` (JWT người dùng nền tảng, role Customer) body `{ appId, scopes[], limits{ maxOrderTotalVnd, maxOrdersPerDay, allowedPaymentMethods[], maxCommentsPerLivePerMinute }, state }` → `{ redirectUrl }` = `agent_apps.redirect_uri + "?code=...&state=..."`. Không Customer → 403.
  - `POST /agent-api/v1/grants/exchange` header `X-Agent-Client` + body `{ code, clientSecret }` → `{ grantToken, accountId, scopes, limits, expiresAt }`; mã đã dùng/hết hạn/khác app → 400 `INVALID_CODE`. Đổi mã bằng một câu `UPDATE connect_codes SET used_at = now() WHERE code_hash = @h AND app_id = @app AND used_at IS NULL AND expires_at > now()`; 0 dòng → 400.
  - `GET /agent-api/v1/me` → `{ accountId, displayName, scopes, limits, ordersToday }`.
  - `GET /agent-api/v1/connect/grants` (JWT người dùng) → grant của tôi; `DELETE /agent-api/v1/connect/grants/{id}` → thu hồi: `revoked_at = now`, gửi `GRANT_REVOKED` cho kết nối SSE của grant (Task A9), gọi `/internal/livestreams/kick-agent` của LivestreamService với `identity = agent-{grantId}` để `RemoveParticipant` khỏi mọi phòng đang mở.
- Produces middleware `GrantAuth`: đọc `X-Agent-Client` + `Bearer`, gắn `GrantContext { GrantId, AccountId, Scopes, Limits }` vào `HttpContext.Items`; attribute `[RequireScope("live.read")]`. Lỗi: 401 `GRANT_INVALID` / `GRANT_REVOKED` / `GRANT_EXPIRED`, 403 `SCOPE_MISSING`.
- Produces: `string InternalJwt.ForAccount(Guid accountId)` — JWT 5 phút, claim `id`, `ClaimTypes.Role=Customer`, **`agent=true`**, ký bằng `JwtSettings` chung. Policy dùng chung `[Authorize(Policy = "Internal")]` = có claim `agent=true`, đặt trong `Shared.Common`.
- Seed `agent_apps` từ env: `AGENT_APP_ID`, `AGENT_APP_SECRET_HASH`, `AGENT_APP_REDIRECT_URI`.
- FE `/connect-agent?app=…&state=…`: hiện 5 scope (live.read bắt buộc), ô giới hạn, nút Cho phép → gọi authorize → `window.location = redirectUrl`.

- [ ] **Step 1: Test** (`AgentApiService.Tests`, WebApplicationFactory + Postgres test hoặc SQLite in-memory):
  `Exchange_CodeUsedTwice_SecondIs400`, `Exchange_SameCodeInParallel_OnlyOneSucceeds`, `Exchange_ExpiredAfter5Minutes_Is400`, `Exchange_WrongApp_Is400`, `Authorize_RedirectsOnlyToRegisteredUri` (body không có trường redirect; URL trả về bắt đầu bằng `redirect_uri` đã seed), `Revoked_Grant_Is401_GRANT_REVOKED`, `MissingScope_Is403`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu qua Gateway: luồng kết nối từ FE đến khi `GET /agent-api/v1/me` trả đúng tài khoản.
- [ ] **Step 6:** Commit `feat(agent-api): service skeleton, grants and connect flow`.

### Task A8: Agent API — đọc live, link, chat, comment (BE8)

**Files:**
- Create: `AgentApiService.Api/Controllers/LivesController.cs`, `LinksController.cs`; client nội bộ tới Livestream, Product, Shop trong `.Infrastructure/Clients`
- Consumes: endpoint nội bộ `POST /internal/livestream-chat/agent-message` của Task A2

**Interfaces:** đúng các dòng `/links/resolve`, `GET /lives/{liveId}`, `/cart`, `/products/{liveProductId}`, `POST /comments`, `GET /lives/{liveId}/vouchers` của spec mục 6.4. Bổ sung:
- `/links/resolve` body `{ url }`; nhận `…/live/{guid}`, `…/store/{guid}` hoặc guid trần → `{ type: "live"|"shop", liveId?, shopId, status? }`; khác → 400 `UNSUPPORTED_LINK`.
- `/cart` trả `{ items[] }`: `items` có `category` và `attributes` = thuộc tính có cấu trúc của sản phẩm/biến thể từ ProductService (key/value), `version` từ Task A3. Response comment có `commentId`, `sentAt`, `displayName`.
- Test `ContractShape_MatchesExamples` (AgentApiService.Tests): gọi từng endpoint của task này trên stack thật, so tên trường và kiểu với `schemas` trong `docs/contract/agent-api-examples.json` (không so giá trị).
- `POST /comments`: cắt 300 ký tự; rate limit `maxCommentsPerLivePerMinute` theo `(accountId, liveId)` trong bộ nhớ → 429 `RATE_LIMITED`; tên hiển thị `"🤖 {displayName} (Agent)"`.

- [ ] **Step 1: Test** `Resolve_LiveUrl`, `Resolve_StoreUrl`, `Resolve_Garbage_Is400`, `Comment_Truncatedto300`, `Comment_ThirdInAMinute_Is429` (với giới hạn 2).
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu: gọi `POST /comments` bằng grant thật → tab người xem thấy tin có huy hiệu 🤖.
- [ ] **Step 6:** Commit `feat(agent-api): read live, resolve links, agent comments`.

### Task A9: Agent API — snapshot và luồng event bằng poll (spec 6.5)

**Files:**
- Create: `AgentApiService.Infrastructure/Events/LivePoller.cs`, `LiveEventLog.cs`, `GrantChannels.cs`; `AgentApiService.Api/Controllers/{EventsController, SnapshotController}.cs`

**Interfaces:**
- `LiveEventLog`: theo từng live, trong bộ nhớ: `Epoch` (chuỗi ngẫu nhiên 6 ký tự sinh lúc khởi động), `seq` tăng dần, 500 event gần nhất; `Append(type, payload, entityVersion) -> Event` với `eventId = "{liveId}:{epoch}:{seq}"`, `cursor = "{epoch}:{seq}"`; `Since(cursor) -> list | Expired` (khác epoch hoặc quá cũ → Expired). Chỉ chứa event của live: `LIVE_*`.
- `LivePoller` (`BackgroundService`): mỗi 1,5 giây, với mỗi live đang có SSE mở, trong khoá của live đó: đọc trạng thái live, giỏ live, voucher **công khai** của live (`TargetAccountId` null; voucher trong event có `inWallet = null`); voucher riêng của người dùng đang nghe được so riêng và gửi qua `GrantChannels`; so với mốc; mỗi khác biệt → `Append`; mốc = dữ liệu vừa đọc. Món đổi bất kỳ trường nào → một `LIVE_PRODUCT_CHANGED` mang toàn bộ item và `changed: [...]`; ghim chuyển từ A sang B → hai event.
- `GET /agent-api/v1/lives/{liveId}/snapshot`: trong khoá của live, chạy một lần poll (phát event nếu mốc cũ khác), rồi trả `{ cursor, live, items, vouchers }` đúng dữ liệu vừa dùng làm mốc, cộng thêm mã riêng và trạng thái ví của chính người gọi (không đưa vào mốc chung). Live chưa từng được theo dõi → snapshot tạo mốc đầu tiên.
- `GrantChannels`: kết nối SSE theo grant. `ORDER_STATUS_CHANGED` (poller so trạng thái các đơn trong `grant_orders` của grant đang nghe) và `GRANT_REVOKED` gửi thẳng vào kênh của đúng grant, `seq = null`, `cursor = null`, `eventId = "grant:{uuid}"`, không ghi vào `LiveEventLog`, không phát lại.
- `GET /agent-api/v1/lives/{liveId}/events?cursor={epoch:seq}` (`text/event-stream`), envelope đúng contract v1.2.0. `cursor` hợp lệ → phát lại các event sau nó rồi phát trực tiếp; `Expired` → HTTP 410 `CURSOR_EXPIRED`. `: ping` mỗi 15 giây. Kiểm grant mỗi 10 giây; thu hồi → `GRANT_REVOKED` rồi đóng.

- [ ] **Step 1: Test** `Replay_FromCursor_SendsOnlyNewer`, `CursorFromOtherEpoch_Is410`, `Snapshot_IsPollerBaseline_NoChangeLostBeforeFirstPoll`, `PinMovesFromAToB_IsTwoEvents`, `GrantEvent_NotSentToOtherGrant`, `TargetedVoucher_NotInLiveLog`, `GrantEvent_NotReplayed`, `Revoke_DuringStream_EmitsGrantRevokedAndCloses`, `ContractShape_MatchesExamples` (snapshot + một event mỗi loại).
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu: lấy snapshot, đổi giá ngay sau đó, mở SSE từ cursor → thấy event đổi giá; seller ghim, tung mã (khi có A4), đặt đơn → event trong ≤ 3 giây; khởi động lại AgentApi → SSE cũ nối lại nhận 410, snapshot mới có cursor epoch mới.
- [ ] **Step 6:** Commit `feat(agent-api): snapshot and live event stream by polling`.

### Task A9b: Token nghe live cho Agent (BE6b)

**Files:**
- Modify: `LivestreamService.Infrastructure/Services/LivekitService.cs` (thêm hàm tạo token chỉ-subscribe), `LivestreamService.Api` thêm endpoint nội bộ
- Create: `AgentApiService.Api/Controllers/MediaController.cs`

**Interfaces:**
- Produces (LivestreamService, nội bộ): `GET /internal/livestreams/{id}/listen-token?identity=agent-{grantId}` → `{ url, token, identity, hostIdentity, expiresAt }`; `POST /internal/livestreams/kick-agent` body `{ identity }` → `RemoveParticipant` ở mọi phòng LiveKit đang có identity đó (dùng cho thu hồi, Task A7). Token: `canSubscribe=true`, `canPublish=false`, `canPublishData=false`, `hidden=true`, hết hạn 10 phút. `hostIdentity` = danh tính LiveKit của `LivestreamHostId`. Live chưa bắt đầu → 409 `LIVE_NOT_STARTED`.
- Produces (AgentApi): `GET /agent-api/v1/lives/{liveId}/media-token` (scope `live.read`) gọi endpoint trên với `identity = agent-{grantId}`; `url` là địa chỉ LiveKit công khai (`LIVEKIT_PUBLIC_URL`).

- [ ] **Step 1:** Cài đặt hai endpoint.
- [ ] **Step 2:** Nghiệm thu bằng script Python (`livekit` SDK) dùng token: subscribe được track âm thanh của host và nhận được khung âm thanh; thử publish một track → bị từ chối; tab người xem không thấy Agent trong danh sách người xem.
- [ ] **Step 3:** Commit `feat(agent-api): listen-only LiveKit token for the agent`.

### Task A10: Agent API — giỏ, quote, đặt và huỷ đơn, voucher

**Files:**
- Create: `AgentApiService.Api/Controllers/{MyCartController, OrdersController, MeController}.cs`, `AgentApiService.Application/Idempotency/IdempotencyFilter.cs`, `AgentApiService.Application/Orders/PlaceOrderHandler.cs`
- Modify: LivestreamService thêm endpoint `/internal/...` bọc logic hub `AddToLivestreamCart`, `GetLivestreamCart`, `DeleteLivestreamCartItem`, nếu chưa có

**Interfaces:** đúng các dòng `/me/vouchers`, `/me/vouchers/{id}/claim`, `/me/addresses/default`, `/my-cart`, `/my-cart/items`, `/quote`, `/orders`, `/orders/{id}`, `/orders/{id}/cancel` của spec mục 6.4. Bổ sung:
- `IdempotencyFilter` chỉ gắn vào comment, giỏ, đặt đơn, huỷ, claim: thiếu header → 400 `IDEMPOTENCY_KEY_REQUIRED`; **chèn** `(grant_id, key, request_hash, status=in_progress, created_at)` trước khi xử lý; trùng khoá đang `in_progress` dưới 60 giây → 409 `IN_PROGRESS`; quá 60 giây → xử lý lại (an toàn vì OrderService chống trùng theo `operationId`); chỉ lưu **kết quả cuối** (2xx, 400, 403, 404, 409 trừ `IN_PROGRESS`, 410, 422); 429 và 5xx → **xoá** dòng khoá để lần gửi lại chạy thật; đã `done` cùng hash → trả `response` đã lưu; khác hash → 422 `IDEMPOTENCY_KEY_REUSED`.
- `POST /my-cart/items` body `{ liveProductId, quantity }` → `{ added, cartItemId, quantity }`; món đã có trong giỏ người dùng → 200, không thêm, không đổi số lượng, `added: false` kèm số lượng hiện có.
- `GET /orders/by-operation/{operationId}` → chỉ khi `operation_id` có trong `grant_orders` của grant này (không thì 404); gọi `/internal/orders/by-operation/...` của OrderService; có đơn mà dòng còn `placing` → điền `order_id`, `status=placed` (phục hồi khi mất response).
- `POST /quote` gọi `POST /api/orders/livestream/{id}/quote` (Task A5) bằng JWT nội bộ.
- `PlaceOrderHandler.Handle(GrantContext g, Guid liveId, PlaceOrderRequest r)`, `PlaceOrderRequest { operationId, items[], voucherCode?, paymentMethod, expectedTotal }` (không có `addressId`). Trong một giao dịch có `SELECT … FROM agent_grants WHERE id = @g FOR UPDATE`: scope `order` → `paymentMethod ∈ allowedPaymentMethods` (403 `PAYMENT_NOT_ALLOWED`) → `ordersToday < maxOrdersPerDay` (403 `LIMIT_EXCEEDED`; `operationId` đã có trong `grant_orders` thì bỏ qua kiểm này) → `expectedTotal <= maxOrderTotalVnd` (403 `LIMIT_EXCEEDED`) → **ghi `grant_orders(operation_id, grant_id, live_id, status=placing)`** (đã có thì dùng lại) → commit, nhả khoá → gọi checkout nội bộ (Task A5) với `operationId`, `accountId`, `expectedTotal` → thành công: `order_id`, `status=placed`; lỗi xác định: `status=rejected`. `ordersToday` đếm dòng `placing` + `placed` trong ngày, nên hạn mức được giữ chỗ trước khi gọi. Lỗi 409 của checkout trả nguyên cho Agent.
- `GET /orders/{id}`, `POST /orders/{id}/cancel`: không có `(orderId, grantId)` trong `grant_orders` → 404.
- `/me/addresses/default`: `{ hasDefault, province, district }`.

- [ ] **Step 1: Test** `Order_SameOperationIdTwice_OneOrder`, `Order_StaleInProgressKey_IsReprocessed`, `RateLimitedComment_IsNotStored_RetrySends`, `ByOperation_RecoversMissingOrderId`, `Order_PlacingCountsTowardDailyLimit`, `ByOperation_OtherGrant_Is404`, `Order_LiveEnded_Is409`, `ContractShape_MatchesExamples`, `Order_SameIdempotencyKeyInParallel_SecondIs409InProgress`, `Order_OverGrantMax_Is403`, `Order_SixthOfDay_Is403`, `Order_NotCOD_Is403`, `Order_RequestWithAddressId_IsIgnored`, `Cancel_OrderOfAnotherGrant_Is404`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu bằng grant thật: quote → đặt → thấy đơn ở màn hình seller → huỷ → tồn và voucher trả lại; tắt AgentApi ngay sau khi gửi đặt đơn, bật lại, gửi lại cùng `operationId` → vẫn một đơn.
- [ ] **Step 6:** Commit `feat(agent-api): quote, orders by operation id, cart, vouchers`.

### Task A11b: Quick Demo (BE14)

**Files:** Create `ShopService.Api/Controllers/DemoController.cs` (hoặc service nào gọi được Account/Shop/Product), FE nút trên trang chủ

**Interfaces:** `POST /api/demo/kit` (ẩn danh, chỉ khi `DEMO_MODE`, rate limit theo IP ở Gateway 3 lần/giờ) → `{ seller: { username, password, shopId }, buyer: { username, password } }`. Tạo người bán (đã xác thực) + shop (đã duyệt) + catalog mẫu (Task A11) + người mua (đã xác thực) + địa chỉ mặc định cho người mua. Mật khẩu ngẫu nhiên.

- [ ] **Step 1:** Cài đặt + nút "Tạo bộ demo" hiện hai cặp đăng nhập.
- [ ] **Step 2:** Nghiệm thu: bấm nút → đăng nhập được cả hai, người bán mở live ngay, người mua đặt được đơn (có địa chỉ).
- [ ] **Step 3:** Commit `feat(demo): one-click demo kit`.

### Task A11: Catalog mẫu cho shop mới (BE11)

**Files:**
- Create: `ShopService.Api/Controllers/DemoController.cs` (hoặc ProductService, nơi tạo sản phẩm) `POST /api/demo/sample-catalog` (Seller, chỉ khi `DemoMode.IsOn`)
- Modify FE: trang quản lý shop hiện nút **Tạo catalog mẫu** khi shop chưa có sản phẩm

**Interfaces:**
- Tạo đúng 5 sản phẩm: "Nồi chiên không dầu AF-500" 1.590.000đ, tồn 5, **không có thuộc tính dung tích**; "Nồi chiên AF-700" 1.890.000đ, thuộc tính `capacity_liter=7`, `warranty_months=24`; "Ấm siêu tốc K1" 290.000đ, `capacity_liter=1.7`; "Tai nghe ANC H2" 749.000đ, biến thể Đen/Trắng, không ghi bảo hành; "Máy xay sinh tố BE3" 890.000đ, `warranty_months=12`. Tạo 2 voucher: `LIVE200K` giảm 200.000đ, đơn tối thiểu 1.000.000đ, 20 lượt (chưa kích hoạt, để tung trong live); `SHOP5` giảm 5% tối đa 50.000đ, đang kích hoạt.
- Gọi lần hai → 409 `ALREADY_SEEDED`.

- [ ] **Step 1:** Cài đặt + nút FE.
- [ ] **Step 2:** Nghiệm thu: tài khoản mới → tạo shop → bấm nút → mở live và thêm được các sản phẩm vào giỏ live.
- [ ] **Step 3:** Commit `feat(demo): one-click sample catalog for new shops`.

### Task A12: Deploy (bản khung 28/11, bản đủ 01/12)

**Files:**
- Create: `BE/docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/README.md`

**Interfaces:**
- VPS 4 GB RAM, domain `<platform-domain>`: Caddy TLS cho FE (`/`), Gateway (`/api`, `/agent-api`, `/signalrchat`). **LiveKit Cloud** (gói miễn phí): chỉ điền `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_PUBLIC_URL`. `DEMO_MODE=true`. Gateway rate limit `POST /api/auth/register` và `POST /api/demo/kit`. Agent (Kế hoạch B) gọi `https://<platform-domain>/agent-api/v1`.

- [ ] **Step 1 (28/11):** Deploy bản khung: FE + service hiện có + LiveKit Cloud + HTTPS. Nghiệm thu từ máy khác mạng: đăng ký, mở live có camera, tài khoản thứ hai xem được.
- [ ] **Step 2 (01/12):** Deploy bản đủ (AgentApi, Agent). Nghiệm thu: spec mục 16 điểm 1.
- [ ] **Step 3:** Commit `chore(deploy): production compose, TLS, LiveKit Cloud`.

---

## Thứ tự và phụ thuộc

A-C ✅ → A0 ✅ → A1 ✅ → A0b → A2 → A7 → A8 → A9 → A9b → A3 → A5 (voucher theo trường hiện có) → A10 (cần A5, A7) → A6 → A11 → A11b (cần A11) → A4 (thêm kiểm voucher live/mã riêng vào A5) → A12. A9 chỉ cần A8; voucher event có khi A4 xong.
Lịch theo spec mục 12: A0b, A2, A7 (bản đủ dùng), A8 ngày 27/11; A9, A9b, A12 bước 1 ngày 28/11; A3, A5 ngày 29/11; A10, A6, A11, A11b ngày 30/11; A4, A7 (trang thu hồi), A12 bước 2 ngày 01/12.
