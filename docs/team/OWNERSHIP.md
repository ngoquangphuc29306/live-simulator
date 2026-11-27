# OWNERSHIP — ai được sửa gì

Mỗi module và mỗi file dùng chung có **đúng một primary owner** tại một thời điểm. Chỉ primary owner (hoặc Coding Agent của người đó) được sửa. Đường dẫn tính từ gốc repo.

`BE` = `live-simulator-be/StreamCartMicroservices/StreamCartMicroservices` · `FE` = `live-simulator-fe` · `AG` = `livedeal-agent`

## Thành viên

| Mã | Vai trò | Module chính |
|---|---|---|
| **P1** | Platform Engineer | Service nền tảng hiện có (Livestream, Order, Shop), FE nền tảng, Console của Agent, deploy |
| **P2** | Integration Engineer | `AgentApiService` (cổng cho Agent), hạ tầng chạy cục bộ, API Contract, Quick Demo, Scenario Runner |
| **P3** | AI Engineer | LiveDeal Agent (Python): model, client, nghe, suy luận, LangGraph runtime |
| **Lead** | Trưởng nhóm (một trong ba người hoặc chủ repo) | Spec, plans, `docs/team/**`, `AGENTS.md`, `CLAUDE.md`, merge vào `main` khi có tranh chấp |

## P1 — Platform Engineer

| Phạm vi | Đường dẫn |
|---|---|
| LivestreamService (toàn bộ, **trừ** hai file LiveKit của P2) | `BE/src/LivestreamService/**`: sản phẩm live, giỏ live, giữ/nhả tồn (`InternalStockController.cs` mới), chat Agent (`/internal/livestream-chat/agent-message`, vd `InternalChatController.cs` mới), **mọi migration**, `LivestreamService.Tests/**` (mới) |
| OrderService (toàn bộ) | `BE/src/OrderService/**` (kể cả migration, `LiveOrderPricing`, `InternalCheckoutController`, `OrderService.Tests`) |
| ShopService: shop, voucher, ví | `BE/src/ShopService/ShopService.Domain/Entities/{Shop.cs, ShopVoucher.cs, CustomerVoucher.cs}` · `BE/src/ShopService/ShopService.Api/Controllers/ShopVoucherController.cs` · handler voucher trong `BE/src/ShopService/ShopService.Application/**/Voucher/**` · **mọi migration** `BE/src/ShopService/ShopService.Infrastructure/Migrations/**` |
| Chế độ demo (đã có) | `BE/src/Shared/Shared.Common/DemoMode.cs` · `BE/src/DemoMode.Tests/**` |
| FE nền tảng | Toàn bộ `FE/src/**` **trừ** thư mục của P2 (trang kết nối Agent, `services/api/agent`, `components/demo`) — gồm trang live, trang seller, chat, đăng nhập, trang chủ, quản lý shop/voucher |
| Deploy | `BE/docker-compose.prod.yml` (mới) · `deploy/**` (mới) |
| Script kiểm nghiệp vụ | `BE/scripts/order-invariants.py`, `BE/scripts/race-reserve.ps1` (mới) |
| Console của Agent | `AG/agent/livedeal/console_api.py` · `AG/agent/livedeal/main.py` · `AG/agent/livedeal/static/**` · `AG/agent/tests/test_console_api.py` |
| Spike nghe | `AG/spikes/stt/**` |
| README gốc | `README.md` |

## P2 — Integration Engineer

| Phạm vi | Đường dẫn |
|---|---|
| AgentApiService (toàn bộ) | `BE/src/AgentApiService/**` (Api, Application, Infrastructure, Tests, migration schema `agent_api`) |
| API Gateway | `BE/src/ApiGateway/ApiGateway/ocelot.json`, `ocelot.Development.json` |
| Hạ tầng chạy cục bộ | `BE/docker-compose.yml` · `BE/docker-compose.local.yml` · `BE/livekit.local.yaml` · `BE/.env.example` · `BE/scripts/init-db.ps1` · `BE/src/.dockerignore` |
| LiveKit (token nghe, kick Agent) | `BE/src/LivestreamService/LivestreamService.Infrastructure/Services/LivekitService.cs` · controller nội bộ token nghe/kick (mới, vd `InternalLivekitController.cs`) |
| Quick Demo, catalog mẫu | `BE/src/ShopService/ShopService.Api/Controllers/DemoController.cs` (mới) · nút FE trong `FE/src/components/demo/**` (mới); gắn nút vào trang của P1 bằng PR một dòng, P1 duyệt |
| FE kết nối Agent | `FE/src/app/(root)/connect-agent/**` · `FE/src/app/customer/(hasSidebar)/connected-apps/**` · `FE/src/services/api/agent/**` |
| **API Contract** | `docs/contract/agent-api-examples.json` (đổi phải có P3 duyệt, xem bên dưới) |
| Scenario Runner | `AG/agent/livedeal/scenario/**` · `AG/scenarios/**` |

## P3 — AI Engineer

| Phạm vi | Đường dẫn |
|---|---|
| Agent core (toàn bộ trừ phần của P1, P2) | `AG/agent/livedeal/{models.py, db.py, config.py, platform_client.py, constraints.py, pricing.py, llm.py, stt.py, listener.py, perception.py, gateway.py, policy.py, graph.py, runtime.py}` |
| **Shared models phía Agent** | `AG/agent/livedeal/models.py` |
| Test Agent | `AG/agent/tests/**` trừ `test_console_api.py` (P1) · `AG/agent/tests/test_contract.py` (P3 giữ, P2 cập nhật dữ liệu mẫu qua PR) |
| Thư viện Python | `AG/agent/pyproject.toml`, `AG/agent/uv.lock` |
| Cấu hình & hạ tầng Agent | `AG/agent/.env.example` · `AG/.env.example` · `AG/docker-compose.yml` · `AG/Dockerfile` (mới) · `AG/agent/.gitignore` |

## Lead

`docs/superpowers/specs/**` · `docs/superpowers/plans/**` · `docs/team/**` · `AGENTS.md` · `CLAUDE.md` · `.gitignore` gốc.

## Owner của tài sản dùng chung

| Tài sản | Primary owner | Ghi chú |
|---|---|---|
| API Contract | P2 | Thay đổi: PR riêng chỉ sửa contract, P3 duyệt, tăng `meta.version`, ghi `meta.changes`, báo P1 |
| Migration LivestreamService, OrderService, ShopService | P1 | Không ai khác tạo migration cho ba service này |
| Migration AccountService, ProductService | P1 (nếu cần) | Hiện không task nào cần |
| Migration `agent_api` | P2 | |
| Docker Compose cục bộ (`docker-compose.yml`, `.local.yml`) | P2 | P1 cần thêm biến môi trường → nhờ P2 |
| Compose/cấu hình deploy (`docker-compose.prod.yml`, `deploy/**`) | P1 | |
| `.env.example` của BE | P2 · của Agent | P3 |
| Thư viện Python (`pyproject.toml`, `uv.lock`) | P3 | P1, P2 cần thư viện → nhắn P3 (P3 thêm sẵn trong B2b sáng 27: fastapi, uvicorn, langgraph, langgraph-checkpoint-postgres, langchain-openai, openai, livekit, pyyaml) |
| Shared models Agent (`models.py`) | P3 | |
| `Shared.Common` (.NET) | P1 | Policy `Internal` (claim `agent=true`) do P1 thêm trong A2 ngày 27/11; AgentApi (A7) dùng lại, cần sửa → PR cho P1 duyệt |
| Spec, plans, tài liệu nhóm | Lead | |

## Sửa file của người khác

1. **Không sửa trực tiếp.** Nhắn owner: file, lý do, thay đổi cần có.
2. Thay đổi nhỏ và owner đồng ý → người yêu cầu mở PR riêng chỉ chứa thay đổi đó, **owner review và merge**.
3. Thay đổi interface dùng chung (contract, `models.py`, `Shared.Common`, compose) → luôn qua owner, không gộp vào PR của task khác.
4. Không refactor, đổi tên hay format lại module ngoài phạm vi task.

## Cross-module và dependency bị chặn

- Task cần thứ người khác chưa làm xong → **dùng mock đúng contract**: Agent dùng `FakePlatform` dựng từ `docs/contract/agent-api-examples.json`; AgentApi gọi service nền tảng thật hoặc stub trả đúng shape; Listener dùng token LiveKit tự ký bằng key dev.
- Không mock được → đổi status task thành `BLOCKED` trong `docs/team/TASKS.md` (qua PR nhỏ cho Lead), ghi task chặn và người chặn, nhắn ngay trong nhóm.
- Phát hiện source code và tài liệu mâu thuẫn → báo Lead, **không tự đổi kiến trúc hay contract**.

## Git

**Branch:** `<owner>/<task-id>-<mô-tả-ngắn>`, chữ thường, ví dụ `p1/a5-checkout`, `p2/a9-events`, `p3/b5-listener`. Mỗi task một branch, sống tối đa 1 ngày.

**Commit:** `<type>(<phạm vi>): <mô tả>` theo kiểu repo đang dùng (`feat(agent-api): …`, `fix(order): …`). Commit khi xong từng bước có test.

**Pull request**
1. `git fetch origin && git rebase origin/main` trước khi mở PR.
2. Chạy test của module mình (lệnh ở `AGENTS.md`), dán kết quả vào mô tả PR.
3. Mô tả PR: Task ID, file đã sửa, test, acceptance criteria đã kiểm, lưu ý tích hợp.
4. **Squash merge** vào `main`. Owner module tự merge sau khi test xanh; PR đụng contract hoặc file dùng chung cần owner tương ứng duyệt.
5. Không push thẳng vào `main`, không force push lên `main`.

**Đồng bộ:** đầu ngày và trước mỗi PR rebase lên `origin/main`.

**Khi nào merge:** **ngay khi test xanh** và PR đủ điều kiện, không chờ giờ cố định — nhất là task đang chặn người khác (A2, A3, A5, A7, A9, A9b, A10, B2b, B1b, B7a, B8 stub, B7). Merge xong báo nhóm. **16:00** là hạn chót merge để kịp tích hợp 17:00.

**Khi nhiều PR cùng sẵn sàng và đụng nhau** (migration, compose, gateway, contract): ưu tiên P1 → P2 → P3; người merge sau rebase lên `main` mới rồi mới merge.

**Thứ tự tích hợp theo dependency:** service nền tảng (A2, A3, A5) → AgentApi (A7 → A8 → A9 → A9b → A10) → Agent (B1b → B7a → B5 → B6 → B7) với Console (B8 stub → nối thật) và image (B10) → deploy (A12a → A12b).

**Tích hợp 17:00 hằng ngày trên `main`:** lệnh ở `AGENTS.md` mục Testing. Hỏng thì sửa trước khi làm task mới.
