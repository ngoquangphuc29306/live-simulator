# Kế hoạch A — Nền tảng live-simulator + Agent API

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chạy được live-simulator, sửa các chỗ thiếu (B2–B13) và thêm service `AgentApiService` để một Agent bên ngoài đọc live, comment, thêm giỏ, đặt và huỷ đơn qua `/agent-api/v1`.

**Architecture:** Giữ nguyên các microservice .NET 8 của stream-cart (Api / Application / Infrastructure, MediatR, EF Core PostgreSQL, Mongo cho chat, RabbitMQ, Redis, SignalR, Ocelot). Thêm một service mới đứng sau Ocelot, có schema riêng, gọi service nội bộ bằng HTTP với JWT nội bộ mang danh tính người dùng.

**Tech Stack:** .NET 8, EF Core + Npgsql, MongoDB.Driver, MassTransit/RabbitMQ (theo cách service hiện có dùng), Microsoft.AspNetCore.SignalR.Client, StackExchange.Redis, xUnit; Next.js 15 / React 19 / Tailwind 4 cho FE.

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
- Theo quyết định của nhóm: không bắt buộc bộ test bất biến tiền/quyền riêng; mỗi task vẫn có kiểm tra nghiệm thu của nó.

## Review Focus

1. Hai người cùng đặt sản phẩm còn 1 chiếc → đúng một đơn thành công, đơn kia nhận `OUT_OF_STOCK` (Task A5 có test).
2. Người bán đổi giá giữa lúc Agent quote và đặt → đơn bị từ chối `PRICE_CHANGED`, không tạo đơn giá mới (Task A10 có test).
3. Token nghe của Agent dùng để publish âm thanh hoặc gửi data → LiveKit từ chối; Agent không hiện trong danh sách người xem (Task A9b có kiểm).
4. Gửi lại cùng `Idempotency-Key` sau khi mất phản hồi → trả lại đúng kết quả cũ, không có đơn thứ hai (Task A10 có test).
5. Grant bị thu hồi khi SSE đang mở → SSE phát `GRANT_REVOKED` rồi đóng, request tiếp theo 401 (Task A9 có test).

## File Structure

| Vùng | File | Trách nhiệm |
|---|---|---|
| Chạy cục bộ | `BE/docker-compose.local.yml`, `BE/.env.example`, `BE/scripts/migrate.ps1` | Postgres, Mongo, chạy migration mọi service |
| Demo mode | `BE/src/Shared/Shared.Common/DemoMode.cs` | `DemoMode.IsOn` |
| Chat | `LivestreamService.Infrastructure/Hubs/SignalRChatHub.cs`, `LivestreamService.Application/Handlers/Chat/SendLivestreamMessageHandler.cs`, `FE/src/services/signalr/chatHub.ts`, các component chat live | Lưu chat, vai người gửi, trả lời |
| Giá/tồn live | `LivestreamService.Domain/Entities/LivestreamProduct.cs`, controller `LivestreamProductController.cs` | `Version`, đặt giữ/nhả tồn có điều kiện |
| Voucher | `ShopService.Domain/Entities/ShopVoucher.cs`, `ShopService.Domain/Entities/CustomerVoucher.cs` (mới), `ShopService.Api/Controllers/ShopVoucherController.cs` | Voucher live, mã riêng, ví |
| Giá đơn | `OrderService.Application/Services/LiveOrderPricing.cs` (mới), `OrderService.Application/Handlers/CreateLiveCartOrderCommandHandler.cs` | Quote duy nhất, checkout do server quyết |
| Huỷ đơn | `OrderService.Api/Controllers/OrderController.cs`, `CancelOrderCommandHandler.cs`, consumer mới ở LivestreamService và ShopService | Quyền huỷ, trả tồn và voucher |
| Agent API | `BE/src/AgentApiService/{AgentApiService.Api, .Application, .Infrastructure, .Tests}` | Mục 6 của spec |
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

### Task A1: Chế độ demo (B13)

**Files:**
- Create: `BE/src/Shared/Shared.Common/DemoMode.cs`
- Modify: `AccountService.Application/Services/AuthService.cs` (đăng ký), `ShopService.Application/Handlers/CreateShopCommandHandler.cs`, `LivestreamService.Application/Handlers/CreateLivestreamCommandHandler.cs`, `docker-compose.yml` (thêm `DEMO_MODE=${DEMO_MODE}` cho 3 service)

**Interfaces:**
- Produces: `public static class DemoMode { public static bool IsOn { get; } }` — đọc `Environment.GetEnvironmentVariable("DEMO_MODE") == "true"`.

- [ ] **Step 1:** Thêm `DemoMode`. Khi `IsOn`: tài khoản mới có `IsVerified = true`; shop mới gọi `shop.Approve("demo")`; live mới có `ApprovalStatusContent = true` (dùng method sẵn có của entity nếu có, không set field trực tiếp nếu entity có private setter).
- [ ] **Step 2:** Nghiệm thu: `DEMO_MODE=true`, đăng ký tài khoản mới → đăng nhập ngay được; tạo shop → trạng thái Approved; tạo live → xem được từ tài khoản khác. `DEMO_MODE` trống → hành vi cũ.
- [ ] **Step 3:** Commit `feat(be): demo mode skips email verification and approvals`.

### Task A0b: Upload ảnh chạy được

**Files:** `BE/.env` (không commit), `BE/.env.example`, `README.md`

**Interfaces:** `POST /api/image/upload` (AccountService `ImageController`, đang dùng Appwrite) trả `{ imageUrl }` như hiện tại; FE không đổi.

- [ ] **Step 1:** Tạo project Appwrite Cloud (gói miễn phí) và một bucket cho phép đọc công khai; điền `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_BUCKET_ID`, `APPWRITE_API_KEY` vào `.env`. Không viết code.
- [ ] **Step 2:** Nghiệm thu trên trình duyệt: tạo shop có logo và ảnh bìa, tạo sản phẩm có ảnh, ảnh hiện ở trang xem live.
- [ ] **Step 3:** Ghi vào `README.md` cách tạo project Appwrite; commit `docs: image upload setup`.

Nếu không dùng được Appwrite: lưu ảnh vào thư mục volume của AccountService và phục vụ qua Gateway (`/api/image/files/{name}`), giữ nguyên response `{ imageUrl }`.

### Task A2: Comment của Agent trong chat live (B6)

**Files:**
- Modify: LivestreamService thêm endpoint nội bộ `POST /api/livestream-chat/internal/agent-message` (chỉ nhận JWT nội bộ có claim `agent=true`)
- Modify FE: component chat của màn hình xem live và màn hình seller (grep `ReceiveLivestreamMessage`)

**Interfaces:**
- Produces: endpoint nhận `{ livestreamId, senderId, displayName, text }`, phát `ReceiveLivestreamMessage` tới group `livestream_{id}` như chat thường, thêm trường `isAgent: true`. Không lưu, không phân biệt vai người gửi khác.
- FE: tin có `isAgent` hiện huy hiệu 🤖 và màu riêng.

- [ ] **Step 1:** Cài đặt endpoint + FE.
- [ ] **Step 2:** Nghiệm thu: gọi endpoint bằng JWT nội bộ → tab người xem và tab seller thấy tin có 🤖; gọi bằng JWT người dùng thường → 403.
- [ ] **Step 3:** Commit `feat(chat): agent comments in live chat`.

### Task A3: Version cho sản phẩm của live (B10) + giữ/nhả tồn có điều kiện

**Files:**
- Modify: `LivestreamService.Domain/Entities/LivestreamProduct.cs`, migration mới trong `LivestreamService.Infrastructure/Migrations`, `LivestreamService.Api/Controllers/LivestreamProductController.cs`, repository của LivestreamProduct
- Test: `LivestreamService.Tests/LivestreamProductVersionTests.cs`

**Interfaces:**
- Produces: `int Version` trên `LivestreamProduct`, tăng 1 trong mọi method đổi `Price`, `Stock`, `IsPin`.
- Produces endpoint nội bộ: `POST /api/livestream-products/{id}/reserve` body `{ quantity }` → 200 `{ remainingStock, version }` hoặc 409 `OUT_OF_STOCK`; `POST /api/livestream-products/{id}/release` body `{ quantity }` → 200.
- Reserve là một câu SQL có điều kiện: `UPDATE "LivestreamProducts" SET "Stock" = "Stock" - @q, "Version" = "Version" + 1 WHERE "Id" = @id AND "Stock" >= @q` (EF `ExecuteUpdateAsync`), 0 dòng → 409. Sau khi đổi, phát `LivestreamProductStockUpdated` như luồng cũ.

- [ ] **Step 1: Test** `UpdatePrice_IncrementsVersion`, `UpdateStock_IncrementsVersion`, `SetPin_IncrementsVersion` trên entity.
- [ ] **Step 2:** FAIL → **Step 3:** thêm `Version`, migration `AddLivestreamProductVersion`, endpoint reserve/release → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu đua: script `BE/scripts/race-reserve.ps1` gửi 2 request reserve `quantity=1` song song vào sản phẩm `Stock=1` → đúng một 200, một 409, `Stock=0`.
- [ ] **Step 6:** Commit `feat(livestream): product version and conditional stock reserve`.

### Task A4: Voucher của live, mã riêng, ví voucher (B2, B3)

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
- Produces hub events: `LivestreamVoucherStarted`, `LivestreamVoucherEnded` (payload như trên) tới group `livestream_{id}` và `livestream_viewers_{id}`.
- Rule: voucher có `LivestreamId` chỉ hợp lệ cho đơn có cùng `LivestreamId` (áp ở Task A5).

- [ ] **Step 1:** Entity + migration + endpoints + publisher/consumer.
- [ ] **Step 2:** Nghiệm thu: seller bấm Tung mã → tab người xem nhận event (log console), `GET /api/vouchers/livestream/{id}` trả mã; deactivate → `LivestreamVoucherEnded`; mã riêng xuất hiện trong ví người nhận và claim bởi người khác bị 403.
- [ ] **Step 3:** Commit `feat(voucher): live vouchers, targeted codes and customer wallet`.

### Task A5: Quote duy nhất, phí ship giả lập, checkout do server quyết (B4, B7)

**Files:**
- Create: `OrderService.Application/Services/LiveOrderPricing.cs`, `OrderService.Application/DTOs/LiveQuoteDto.cs`
- Modify: `ShopService.Domain/Entities/Shop.cs` (+`decimal SimulatedShippingFee = 20000`, migration), `IShopServiceClient`, `LivestreamServiceClient`, `CreateLiveCartOrderCommandHandler.cs`, `OrderController.cs` (+quote endpoint)
- Test: `BE/src/OrderService/OrderService.Tests/LiveOrderPricingTests.cs`

**Interfaces:**
- Produces: `Task<LiveQuoteResult> LiveOrderPricing.QuoteAsync(Guid livestreamId, IReadOnlyList<LiveQuoteItem> items, string? voucherCode, Guid accountId)`.
  - `LiveQuoteItem(Guid LivestreamProductId, int Quantity)`.
  - `LiveQuoteResult { decimal Subtotal, decimal Discount, decimal ShippingFee, decimal Total, string? VoucherApplied, List<string> Reasons, string PriceVersion, DateTime ExpiresAt, List<LiveQuoteLine> Lines }`; `LiveQuoteLine { LivestreamProductId, ProductId, VariantId, ShopId, UnitPrice, Quantity, Stock, Version }`.
  - `PriceVersion` = nối các `liveProductId:version` theo thứ tự id. `ExpiresAt` = sớm hơn giữa now+5 phút và `endsAt` của voucher.
  - Giá và tồn đọc từ LivestreamService (giá live), phí ship từ `Shop.SimulatedShippingFee`, voucher kiểm: đúng shop, còn hạn, còn lượt, đủ đơn tối thiểu, `LivestreamId` khớp nếu có, `TargetAccountId` khớp nếu có. `Total = max(0, Subtotal − Discount) + ShippingFee`.
  - Voucher được yêu cầu nhưng không hợp lệ → `Reasons` có `VOUCHER_INVALID:<lý do>` và `VoucherApplied = null`.
- Produces endpoint: `POST /api/orders/livestream/{livestreamId}/quote` (Customer) body `{ items: [{ livestreamProductId, quantity }], voucherCode? }` → `LiveQuoteResult`.
- Checkout (`POST /api/orders/livestream/{id}/checkout`): bỏ qua `UnitPrice` và `ShippingFee` từ client; gọi `QuoteAsync`; voucher không hợp lệ → 400 `VOUCHER_INVALID`, không tạo đơn; với từng dòng gọi `reserve` (Task A3), lỗi → nhả các dòng đã giữ, 409 `OUT_OF_STOCK`; áp voucher qua `vouchers/{code}/apply` (sửa handler apply thành `UPDATE ... SET UsedQuantity = UsedQuantity + 1 WHERE Id=@id AND UsedQuantity < AvailableQuantity`), lỗi → nhả tồn, 409 `VOUCHER_EXHAUSTED`; đánh dấu `CustomerVoucher.UsedAt/OrderId` nếu có.
- **Lệch so với spec 7/B7:** tồn (LivestreamService) và voucher (ShopService) nằm ở hai database khác nhau nên không thể một giao dịch; dùng giữ có điều kiện + nhả bù khi lỗi.

- [ ] **Step 1: Test** (giả LivestreamService/ShopService client bằng fake):

```csharp
[Fact] Quote_Basic: giá 1_590_000 × 1, ship 20_000, không voucher → Total == 1_610_000
[Fact] Quote_Voucher200k: voucher FixedAmount 200_000, minOrder 1_000_000 → Discount 200_000, Total 1_410_000
[Fact] Quote_PercentCapped: 10% max 100_000 trên 1_590_000 → Discount 100_000
[Fact] Quote_VoucherOtherLive → VoucherApplied null, Reasons chứa "VOUCHER_INVALID:WRONG_LIVESTREAM"
[Fact] Quote_VoucherOtherAccount → Reasons chứa "VOUCHER_INVALID:NOT_TARGETED"
[Fact] Quote_BelowMinOrder → Reasons chứa "VOUCHER_INVALID:MIN_ORDER"
[Fact] Quote_DiscountAboveSubtotal → Total == ShippingFee
```

- [ ] **Step 2:** FAIL → **Step 3:** viết `LiveOrderPricing` + sửa checkout → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu: checkout với `UnitPrice=1` từ client → đơn vẫn có giá live; voucher sai → 400 và không có đơn; hai checkout song song vào sản phẩm còn 1 → một đơn, một 409.
- [ ] **Step 6:** Commit `feat(order): server-side live quote, simulated shipping, safe checkout`.

### Task A6: Quyền huỷ đơn và trả tài nguyên (B5, B12)

**Files:**
- Modify: `OrderService.Api/Controllers/OrderController.cs` (`CancelOrder`), `CancelOrderCommandHandler.cs`
- Create: `LivestreamService.Infrastructure/Messaging/OrderCancelledReleaseConsumer.cs`, `ShopService.Infrastructure/Messaging/OrderCancelledVoucherConsumer.cs`

**Interfaces:**
- `CancelOrder` có `[Authorize]`; cho phép khi người gọi là chủ đơn (claim `id` == `order.AccountId`), Seller có `ShopId` == shop của đơn, hoặc Admin; còn lại 403.
- Khi huỷ, `OrderChange` (đã phát) phải mang `LivestreamId`, danh sách `{ livestreamProductId, quantity }` và `voucherCode` (thêm trường nếu chưa có). Consumer LivestreamService gọi `release`; consumer ShopService giảm `UsedQuantity` (không dưới 0) và xoá `UsedAt/OrderId` của `CustomerVoucher`. Chỉ xử lý mỗi `orderId` một lần (bảng hoặc cờ đã xử lý).

- [ ] **Step 1:** Sửa controller + handler + 2 consumer.
- [ ] **Step 2:** Nghiệm thu: tài khoản khác huỷ đơn → 403; chủ đơn huỷ → tồn của live tăng lại đúng số lượng, `UsedQuantity` của voucher giảm 1; gửi lại sự kiện huỷ lần hai → không tăng thêm.
- [ ] **Step 3:** Commit `fix(order): authorize cancel and release stock and voucher on cancel`.

### Task A7: AgentApiService — khung, dữ liệu, grant, luồng kết nối (B1 phần 1, B9)

**Files:**
- Create: `BE/src/AgentApiService/AgentApiService.Api` (Program, controllers), `.Application`, `.Infrastructure` (AgentApiContext + migration `Init`), `.Tests`; Dockerfile; mục trong `docker-compose.yml` (cổng 7090); route Ocelot `/agent-api/{everything}` trong `ApiGateway/ApiGateway/ocelot.json` và `ocelot.Development.json`
- Create FE: `FE/src/app/(root)/connect-agent/page.tsx`, `FE/src/app/customer/(hasSidebar)/connected-apps/page.tsx`, `FE/src/services/api/agent/agentGrant.ts`

**Interfaces:**
- Bảng (schema `agent_api`): đúng 5 bảng và cột như spec mục 6.1.
- Produces: `string Hash(string)` dùng SHA-256 cho client secret, mã kết nối, grant token (token lưu dạng hash, trả nguyên một lần).
- Produces endpoints:
  - `POST /agent-api/v1/connect/authorize` (JWT người dùng nền tảng, role Customer) body `{ appId, scopes[], limits{ maxOrderTotalVnd, maxOrdersPerDay, allowedPaymentMethods[], maxCommentsPerLivePerMinute }, state }` → `{ redirectUrl }` = `agent_apps.redirect_uri + "?code=...&state=..."`. Không Customer → 403.
  - `POST /agent-api/v1/grants/exchange` header `X-Agent-Client` + body `{ code, clientSecret }` → `{ grantToken, accountId, scopes, limits, expiresAt }`; mã đã dùng/hết hạn/khác app → 400 `INVALID_CODE`.
  - `GET /agent-api/v1/me` → `{ accountId, displayName, scopes, limits, ordersToday }`.
  - `GET /agent-api/v1/connect/grants` (JWT người dùng) → grant của tôi; `DELETE /agent-api/v1/connect/grants/{id}` → thu hồi (`revoked_at = now`).
- Produces middleware `GrantAuth`: đọc `X-Agent-Client` + `Bearer`, gắn `GrantContext { GrantId, AccountId, Scopes, Limits }` vào `HttpContext.Items`; attribute `[RequireScope("live.read")]`. Lỗi: 401 `GRANT_INVALID` / `GRANT_REVOKED` / `GRANT_EXPIRED`, 403 `SCOPE_MISSING`.
- Produces: `string InternalJwt.ForAccount(Guid accountId)` — JWT 5 phút, claim `id`, `ClaimTypes.Role=Customer`, ký bằng `JwtSettings` chung.
- Seed `agent_apps` từ env: `AGENT_APP_ID`, `AGENT_APP_SECRET_HASH`, `AGENT_APP_REDIRECT_URI`.
- FE `/connect-agent?app=…&state=…`: hiện 5 scope (live.read bắt buộc), ô giới hạn, nút Cho phép → gọi authorize → `window.location = redirectUrl`.

- [ ] **Step 1: Test** (`AgentApiService.Tests`, WebApplicationFactory + Postgres test hoặc SQLite in-memory):
  `Exchange_CodeUsedTwice_SecondIs400`, `Exchange_ExpiredAfter5Minutes_Is400`, `Exchange_WrongApp_Is400`, `Authorize_RedirectsOnlyToRegisteredUri` (body không có trường redirect; URL trả về bắt đầu bằng `redirect_uri` đã seed), `Revoked_Grant_Is401_GRANT_REVOKED`, `MissingScope_Is403`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu qua Gateway: luồng kết nối từ FE đến khi `GET /agent-api/v1/me` trả đúng tài khoản.
- [ ] **Step 6:** Commit `feat(agent-api): service skeleton, grants and connect flow`.

### Task A8: Agent API — đọc live, link, chat, comment (B8)

**Files:**
- Create: `AgentApiService.Api/Controllers/LivesController.cs`, `LinksController.cs`; client nội bộ tới Livestream, Product, Shop trong `.Infrastructure/Clients`
- Consumes: endpoint nội bộ `POST /api/livestream-chat/internal/agent-message` của Task A2

**Interfaces:** đúng các dòng `/links/resolve`, `GET /lives/{liveId}`, `/cart`, `/products/{liveProductId}`, `POST /comments`, `GET /lives/{liveId}/vouchers` của spec mục 6.4. Bổ sung:
- `/links/resolve` body `{ url }`; nhận `…/live/{guid}`, `…/store/{guid}` hoặc guid trần → `{ type: "live"|"shop", liveId?, shopId, status? }`; khác → 400 `UNSUPPORTED_LINK`.
- `/cart` trả `items[]` với `attributes` = thuộc tính có cấu trúc của sản phẩm/biến thể từ ProductService (key/value), `version` từ Task A3.
- `POST /comments`: cắt 300 ký tự; rate limit `maxCommentsPerLivePerMinute` theo `(grantId, liveId)` trong Redis → 429 `RATE_LIMITED`; tên hiển thị `"🤖 {displayName} (Agent)"`.

- [ ] **Step 1: Test** `Resolve_LiveUrl`, `Resolve_StoreUrl`, `Resolve_Garbage_Is400`, `Comment_Truncatedto300`, `Comment_ThirdInAMinute_Is429` (với giới hạn 2).
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu: gọi `POST /comments` bằng grant thật → tab người xem thấy tin có huy hiệu 🤖.
- [ ] **Step 6:** Commit `feat(agent-api): read live, resolve links, agent comments`.

### Task A9: Agent API — luồng event SSE

**Files:**
- Create: `AgentApiService.Infrastructure/Events/LiveHubRelay.cs`, `EventBuffer.cs`, `OrderEventsConsumer.cs`, `CartPoller.cs`; `AgentApiService.Api/Controllers/EventsController.cs`

**Interfaces:**
- `GET /agent-api/v1/lives/{liveId}/events?cursor={seq}` (`text/event-stream`), envelope đúng spec mục 6.5 (`schemaVersion "1"`, `eventId`, `seq`, `liveId`, `type`, `occurredAt`, `entityVersion`, `payload`). Gửi `: ping` mỗi 15 giây.
- `LiveHubRelay`: một `HubConnection` cho mỗi `(grantId, liveId)`, xác thực bằng `InternalJwt.ForAccount(grant.AccountId)`, gọi `StartViewingLivestream` + `JoinLivestreamChatRoom`; ánh xạ hub event → type theo bảng mục 6.5; đóng khi không còn SSE nào trong 60 giây, khi grant thu hồi, khi `LIVE_ENDED`.
- `EventBuffer`: Redis Stream key `agentapi:events:{grantId}:{liveId}`, `seq` = INCR riêng, TTL 1 giờ; SSE với `cursor` phát lại các event `seq > cursor` trước khi phát trực tiếp.
- `OrderEventsConsumer`: RabbitMQ `OrderChange` → `ORDER_STATUS_CHANGED` chỉ cho grant có `orderId` trong `grant_orders`.
- `CartPoller`: mỗi 3 giây cho mỗi live đang mở, đọc giỏ live, so `version` với lần trước, phát `LIVE_PRODUCT_PRICE_CHANGED` / `LIVE_PRODUCT_STOCK_CHANGED` nếu hub chưa phát cùng `entityVersion` (chống trùng theo `(liveProductId, version)`).
- Kiểm grant mỗi 10 giây trong lúc SSE mở; bị thu hồi → phát `GRANT_REVOKED` rồi đóng.

- [ ] **Step 1: Test** `Replay_FromCursor_SendsOnlyNewer`, `Revoke_DuringStream_EmitsGrantRevokedAndCloses`, `Poller_DoesNotDuplicateHubEventWithSameVersion`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu: `curl -N` SSE, seller đổi giá, ghim, tung mã, đặt đơn → thấy đủ 4 loại event trong ≤ 3 giây.
- [ ] **Step 6:** Commit `feat(agent-api): live event stream over SSE`.

### Task A9b: Token nghe live cho Agent (B6b)

**Files:**
- Modify: `LivestreamService.Infrastructure/Services/LivekitService.cs` (thêm hàm tạo token chỉ-subscribe), `LivestreamService.Api` thêm endpoint nội bộ
- Create: `AgentApiService.Api/Controllers/MediaController.cs`

**Interfaces:**
- Produces (LivestreamService, nội bộ): `GET /api/livestreams/{id}/internal/listen-token?identity=agent-{grantId}` → `{ url, token, hostIdentity }`. Token: `canSubscribe=true`, `canPublish=false`, `canPublishData=false`, `hidden=true`, hết hạn 2 giờ. `hostIdentity` = danh tính LiveKit của `LivestreamHostId`. Live chưa bắt đầu → 409 `LIVE_NOT_STARTED`.
- Produces (AgentApi): `GET /agent-api/v1/lives/{liveId}/media-token` (scope `live.read`) gọi endpoint trên với `identity = agent-{grantId}`; `url` là địa chỉ LiveKit công khai (`LIVEKIT_PUBLIC_URL`).

- [ ] **Step 1:** Cài đặt hai endpoint.
- [ ] **Step 2:** Nghiệm thu bằng script Python (`livekit` SDK) dùng token: subscribe được track âm thanh của host và nhận được khung âm thanh; thử publish một track → bị từ chối; tab người xem không thấy Agent trong danh sách người xem.
- [ ] **Step 3:** Commit `feat(agent-api): listen-only LiveKit token for the agent`.

### Task A10: Agent API — giỏ, quote, đặt và huỷ đơn, voucher, địa chỉ

**Files:**
- Create: `AgentApiService.Api/Controllers/{MyCartController, OrdersController, MeController}.cs`, `AgentApiService.Application/Idempotency/IdempotencyFilter.cs`, `AgentApiService.Application/Orders/PlaceOrderHandler.cs`
- Modify: LivestreamService thêm endpoint REST bọc logic hub `AddToLivestreamCart`, `GetLivestreamCart`, `DeleteLivestreamCartItem` (Customer), nếu chưa có

**Interfaces:** đúng các dòng `/me/vouchers`, `/me/vouchers/{id}/claim`, `/me/addresses/default`, `/my-cart`, `/my-cart/items`, `/quote`, `/orders`, `/orders/{id}`, `/orders/{id}/cancel` của spec mục 6.4. Bổ sung:
- `IdempotencyFilter` áp cho mọi POST/DELETE: thiếu header → 400 `IDEMPOTENCY_KEY_REQUIRED`; cùng key + cùng `request_hash` → trả `response` đã lưu; cùng key khác hash → 422 `IDEMPOTENCY_KEY_REUSED`.
- `POST /my-cart/items` body `{ liveProductId, quantity, expectedPrice, expectedVersion }`: đọc giỏ live, khác giá hoặc version → 409 `PRICE_CHANGED` kèm giá/version hiện tại.
- `POST /quote` gọi `POST /api/orders/livestream/{id}/quote` (Task A5) bằng JWT nội bộ.
- `PlaceOrderHandler.Handle(GrantContext g, Guid liveId, PlaceOrderRequest r)`, `PlaceOrderRequest { items[], voucherCode?, paymentMethod, addressId, expectedTotal, priceVersion }`, thứ tự kiểm: scope `order` → `paymentMethod ∈ allowedPaymentMethods` (403 `PAYMENT_NOT_ALLOWED`) → `ordersToday < maxOrdersPerDay` (403 `LIMIT_EXCEEDED`) → quote lại → `quote.PriceVersion == priceVersion && quote.Total == expectedTotal` (409 `PRICE_CHANGED` kèm quote mới) → `quote.Total <= maxOrderTotalVnd` (403 `LIMIT_EXCEEDED`) → checkout → ghi `grant_orders`.
- `GET /orders/{id}`, `POST /orders/{id}/cancel`: không có `(orderId, grantId)` trong `grant_orders` → 404.
- `/me/addresses/default`: trả `{ addressId, province, district }`; không có địa chỉ → 404 `NO_DEFAULT_ADDRESS`.

- [ ] **Step 1: Test** `Order_PriceChangedBetweenQuoteAndOrder_Is409_NoOrder`, `Order_SameIdempotencyKey_ReturnsSameOrder_OnlyOneCreated`, `Order_OverGrantMax_Is403`, `Order_SixthOfDay_Is403`, `Order_NotCOD_Is403`, `Cancel_OrderOfAnotherGrant_Is404`.
- [ ] **Step 2:** FAIL → **Step 3:** cài đặt → **Step 4:** PASS.
- [ ] **Step 5:** Nghiệm thu bằng grant thật: thêm giỏ → quote → đặt → thấy đơn ở màn hình seller → huỷ → tồn và voucher trả lại.
- [ ] **Step 6:** Commit `feat(agent-api): cart, quote, orders, vouchers, address`.

### Task A11: Catalog mẫu cho shop mới (B11)

**Files:**
- Create: `ShopService.Api/Controllers/DemoController.cs` (hoặc ProductService, nơi tạo sản phẩm) `POST /api/demo/sample-catalog` (Seller, chỉ khi `DemoMode.IsOn`)
- Modify FE: trang quản lý shop hiện nút **Tạo catalog mẫu** khi shop chưa có sản phẩm

**Interfaces:**
- Tạo đúng 5 sản phẩm: "Nồi chiên không dầu AF-500" 1.590.000đ, tồn 5, **không có thuộc tính dung tích**; "Nồi chiên AF-700" 1.890.000đ, thuộc tính `capacity_liter=7`, `warranty_months=24`; "Ấm siêu tốc K1" 290.000đ, `capacity_liter=1.7`; "Tai nghe ANC H2" 749.000đ, biến thể Đen/Trắng, không ghi bảo hành; "Máy xay sinh tố B3" 890.000đ, `warranty_months=12`. Tạo 2 voucher: `LIVE200K` giảm 200.000đ, đơn tối thiểu 1.000.000đ, 20 lượt (chưa kích hoạt, để tung trong live); `SHOP5` giảm 5% tối đa 50.000đ, đang kích hoạt.
- Gọi lần hai → 409 `ALREADY_SEEDED`.

- [ ] **Step 1:** Cài đặt + nút FE.
- [ ] **Step 2:** Nghiệm thu: tài khoản mới → tạo shop → bấm nút → mở live và thêm được các sản phẩm vào giỏ live.
- [ ] **Step 3:** Commit `feat(demo): one-click sample catalog for new shops`.

### Task A12: Deploy

**Files:**
- Create: `BE/docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/livekit.yaml` (từ `Livekit.yaml`, điền domain), `deploy/README.md`

**Interfaces:**
- Một VPS, domain `<platform-domain>`: Caddy TLS cho FE (`/`), Gateway (`/api`, `/agent-api`, `/signalrchat`), LiveKit (`wss://livekit.<platform-domain>`, mở UDP 50000–60000 theo cấu hình LiveKit). `DEMO_MODE=true`. Agent (Kế hoạch B) gọi `https://<platform-domain>/agent-api/v1`.

- [ ] **Step 1:** Viết file deploy, dựng VPS, chạy migrate.
- [ ] **Step 2:** Nghiệm thu từ một máy khác mạng: đăng ký → tạo shop → catalog mẫu → mở live có camera → tài khoản thứ hai xem và chat; kết nối Agent hoạt động.
- [ ] **Step 3:** Commit `chore(deploy): production compose, TLS and LiveKit`.

---

## Thứ tự và phụ thuộc

A0 → A1 → A0b → (A2, A3, A4 song song được) → A5 (cần A3, A4) → A6 (cần A5) → A7 → A8 (cần A2) → A9 (cần A3, A4, A8) → A9b (cần A7) → A10 (cần A5, A6, A7) → A11 → A12.
Lịch theo spec mục 12: A0b, A2, A7 ngày 27/11; A8, A9, A9b ngày 28/11; A3, A4, A5 ngày 29/11; A6, A10, A11 ngày 30/11; A12 ngày 01/12.
