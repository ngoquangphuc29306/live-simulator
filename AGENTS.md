# AGENTS.md — hướng dẫn chung cho mọi Coding Agent

Áp dụng cho mọi Coding Agent (Claude Code, Codex, Cursor…) và người làm trong repo này. Nguyên tắc: **Simple First — Working First — Evidence First.**

## 1. Project Overview

**LiveDeal** — AI Agent đi săn deal thay người mua trong livestream bán hàng (Momo Techday, nộp **03/12/2026**).

- Người mua kết nối Agent với tài khoản của mình trên nền tảng livestream, giao task bằng lời ("nồi chiên ≥ 5 lít, dưới 1,5 triệu").
- Agent vào live, **nghe người bán nói** (chuyển giọng thành chữ), theo dõi sản phẩm ghim, giỏ live, giá, voucher; tự comment hỏi người bán khi thiếu thông tin (câu hỏi do AI viết, code kiểm); khi đủ điều kiện → thẻ xác nhận → đặt đơn COD.
- Nền tảng là bản fork stream-cart (Next.js + .NET microservices + LiveKit). Agent là hệ thống **riêng**, chỉ nói chuyện với nền tảng qua **Agent API** (`AgentApiService`).

## 2. Source of Truth

Đọc theo thứ tự này. Khi mâu thuẫn, mục trên thắng mục dưới, và **báo Lead** — không tự chọn.

| Tài liệu | Đường dẫn |
|---|---|
| API Contract **v1.2.0** (shape request/response/event/lỗi) | `docs/contract/agent-api-examples.json` |
| Spec kiến trúc | `docs/superpowers/specs/2026-11-26-livedeal-agent-architecture-design.md` |
| Plan A — nền tảng + Agent API | `docs/superpowers/plans/2026-11-26-platform-agent-api.md` |
| Plan B — LiveDeal Agent | `docs/superpowers/plans/2026-11-26-livedeal-agent.md` |
| Task được giao, deadline, acceptance | `docs/team/TASKS.md` |
| Ai được sửa file nào | `docs/team/OWNERSHIP.md` |

Lịch trong `TASKS.md` thay cho mục "Lịch" trong spec mục 12 và cuối hai plan (nhóm làm sớm hơn để có dự phòng). Nội dung kỹ thuật vẫn theo spec và plan.

## 3. Architecture & Tech Stack

```
Người mua ─ Console (trang tĩnh) ─► Agent (Python, FastAPI + LangGraph) ──HTTPS──► Ocelot Gateway /agent-api/v1 ─► AgentApiService (.NET 8)
                                        │  ▲                                                                     │
                                        │  └─ nghe audio người bán (LiveKit, token chỉ nghe)                     ├─► LivestreamService / OrderService / ShopService
                                        └─► agent-db (PostgreSQL riêng, checkpoint LangGraph)                    └─► schema agent_api (PostgreSQL nền tảng)
```

| Phần | Công nghệ (đã chốt, không đổi) |
|---|---|
| Nền tảng BE | .NET 8 microservices, EF Core, PostgreSQL, RabbitMQ, SignalR, Ocelot |
| Nền tảng FE | Next.js (`live-simulator-fe`) |
| Video | LiveKit (cục bộ: container; deploy: LiveKit Cloud) |
| Agent | Python, `uv`, FastAPI, LangGraph (`AsyncPostgresSaver`), `langchain-openai`, SDK `openai`, `livekit` |
| LLM / nghe | OpenAI **`gpt-5.4-mini`** (mọi việc LLM), **`gpt-transcribe`** (nghe). Tên model đọc từ env `LLM_MODEL`, `STT_MODEL` |
| DB của Agent | PostgreSQL riêng (`livedeal-agent/docker-compose.yml`, cổng 5433) — **không SQLite** |
| Deploy | 1 VPS, Docker Compose, Caddy (HTTPS), `DEMO_MODE=true` |

## 4. Repository Structure

```
AGENTS.md, CLAUDE.md, README.md
docs/contract/agent-api-examples.json        API Contract
docs/superpowers/{specs,plans}/              Spec, plan (Lead)
docs/superpowers/reviews/                    Báo cáo review — gitignore, chỉ để máy
docs/team/{TASKS,OWNERSHIP}.md               Phân công
live-simulator-be/StreamCartMicroservices/StreamCartMicroservices/   (gọi tắt BE)
  docker-compose.yml, docker-compose.local.yml, livekit.local.yaml, .env.example
  scripts/init-db.ps1
  src/{AccountService, LivestreamService, OrderService, ShopService, ProductService, ApiGateway, Shared, DemoMode.Tests, ...}
  src/AgentApiService/                       (mới, A7)
live-simulator-fe/src/app/...                (gọi tắt FE)
livedeal-agent/                              (gọi tắt AG)
  docker-compose.yml                         agent-db
  agent/pyproject.toml, uv.lock
  agent/livedeal/*.py                        code Agent
  agent/tests/                               pytest; tests/fakes.py có FakePlatform
```

Module mới đặt đúng chỗ plan ghi trong mục **Files** của task. Không tạo thư mục cấp cao mới ngoài `deploy/` (A12).

## 5. Coding Conventions

- **Theo code xung quanh.** .NET: theo cấu trúc Api / Application / Domain / Infrastructure của service đó, controller + MediatR/handler như service hiện có. FE: component, service API, Tailwind như trang bên cạnh. Python: type hints, Pydantic v2, `async`, module phẳng trong `livedeal/`.
- Tên endpoint, trường JSON, mã lỗi, tên event **đúng chính tả trong contract** (camelCase trong JSON, snake_case trong Python).
- Tiền là số nguyên VND. Thời gian ISO 8601 UTC. ID là UUID.
- Comment chỉ để giải thích "tại sao". Không để code chết, không `TODO` không có Task ID.
- Lối tắt có giới hạn ghi: `// shortcut: <giới hạn>, <khi nào nâng cấp>`.
- Commit: `<type>(<phạm vi>): <mô tả>` — ví dụ `feat(agent-api): grant exchange`, `fix(order): release stock once`.

## 6. Architecture Constraints (đã duyệt — không đổi)

- Agent **không** gọi thẳng service nền tảng, không đọc DB nền tảng. Chỉ qua `/agent-api/v1` với grant token.
- Event bằng **poll**: AgentApi poll 1,5 giây → `LiveEventLog` → SSE. Không Redis, không relay SignalR, không consumer RabbitMQ mới cho Agent. Cursor `"{epoch}:{seq}"`, hết hạn → `410 CURSOR_EXPIRED` → Agent lấy `GET /lives/{id}/snapshot`.
- Event riêng của grant (`ORDER_STATUS_CHANGED`, `GRANT_REVOKED`, voucher riêng) có `seq`/`cursor` = null, không vào log của live.
- Endpoint nội bộ nằm dưới `/internal/...`, chỉ nhận JWT có claim `agent=true`, **không** route qua Ocelot.
- Mỗi task Agent có **một hàng đợi duy nhất**; không dùng `interrupt()`; checkpoint LangGraph là nguồn sự thật; hành động người dùng đi vào dưới dạng event.
- Đặt đơn: `operationId = "order:{taskId}:{attempt}"`. `attempt` chỉ tăng sau từ chối dứt khoát (`PRICE_CHANGED`, `OUT_OF_STOCK`, `VOUCHER_*`, `LIVE_ENDED`). Timeout/5xx/`IN_PROGRESS` → `GET /orders/by-operation/{operationId}` rồi gửi lại **y nguyên** request đã lưu. `prepare_order` và `send_order` là hai node.
- **Chat không bao giờ là bằng chứng** (không phân biệt chủ shop hay người xem). Bằng chứng chỉ từ thuộc tính giỏ live và **lời người bán** (có câu trích nguyên văn, `certainty`).
- Câu hỏi gửi người bán do **AI viết, code kiểm** (`question_allowed`); hỏng → câu mẫu dự phòng.
- **Question Composer** (`compose_question`) chỉ nhận tên món, nhãn thông số cần hỏi và tối đa 2 câu người bán gần nhất. **Không** truyền ngân sách, giá tối đa, điều kiện khác của task, thông tin tài khoản, địa chỉ, chat. (Chỉ `parse_request` được thấy lời người dùng, kể cả ngân sách.)
- Huỷ đơn chỉ mở ra (route AgentApi, nút Console) sau khi kiểm quyền chủ đơn và hoàn kho (A6) đã merge.
- Giới hạn: 1 task chạy/tài khoản, 10 toàn hệ thống, `max_questions` 3, nghe tối đa 60 phút, `max_llm_calls` mỗi task.

## 7. API Contract Rules

- `docs/contract/agent-api-examples.json` là **hợp đồng duy nhất** giữa AgentApi (P2) và Agent (P3). Owner: **P2**; đổi phải có P3 duyệt (xem `OWNERSHIP.md`).
- **Không tự sửa contract** trong PR của task. Thấy thiếu/sai → dừng phần đó, báo owner, ghi blocker.
- Bên chưa có thật → dùng mock **đúng contract**:
  - Agent: `FakePlatform` trong `livedeal-agent/agent/tests/fakes.py`, dữ liệu lấy từ example của contract.
  - AgentApi: gọi service nền tảng thật trên stack cục bộ, hoặc stub trả đúng shape.
  - Listener: token LiveKit tự ký bằng key dev (`livekit.local.yaml`) đến khi A9b xong.
- Thay đổi contract hợp lệ: PR riêng, tăng `meta.version`, ghi `meta.changes`, chạy `tests/test_contract.py`.

## 8. Task Execution Rules

1. Chỉ làm task được giao trong `docs/team/TASKS.md`. Đọc mục task đó + mục plan và spec được tham chiếu.
2. Kiểm `docs/team/OWNERSHIP.md`: chỉ sửa file thuộc owner của task. File người khác → nhắn owner.
3. Đọc code hiện có trước khi viết; dùng lại helper, pattern sẵn có.
4. Làm theo plan: chữ ký hàm, endpoint, test do plan ghi. Không thêm tính năng ngoài acceptance criteria.
5. Viết test trước cho logic có nhánh, tiền, đồng thời, bảo mật.
6. Bị chặn → mock theo contract; không mock được → `BLOCKED` + lý do + task/người chặn.
7. Code và tài liệu mâu thuẫn → báo Lead, không tự đổi kiến trúc.
8. Không đánh `DONE` khi chưa có bằng chứng (lệnh test + kết quả, hoặc ảnh/log nghiệm thu).

## 9. Testing

Chạy từ gốc repo. Windows: đặt cache trên ổ E nếu ổ C đầy (`UV_CACHE_DIR`, `NUGET_PACKAGES=E:\nuget`).

| Phần | Lệnh |
|---|---|
| Agent | `docker compose -f livedeal-agent/docker-compose.yml up -d` rồi `uv run --directory livedeal-agent/agent pytest -q` |
| Contract | `uv run --directory livedeal-agent/agent pytest -q tests/test_contract.py` |
| .NET (từng project test) | `dotnet test live-simulator-be/StreamCartMicroservices/StreamCartMicroservices/src/<Project>.Tests` (vd `DemoMode.Tests`) |
| Stack nền tảng | trong `BE`: `docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build` rồi `pwsh scripts/init-db.ps1` (`-Reset` để làm sạch) |
| Nghiệp vụ đơn | `python BE/scripts/order-invariants.py` (từ A5), `BE/scripts/race-reserve.ps1` (từ A3) |
| FE | `npm --prefix live-simulator-fe run lint` và `run build` (FE chưa có test) |

**Tích hợp 17:00 hằng ngày trên `main`:** dựng lại stack → pytest Agent xanh → mọi `dotnet test` có sẵn xanh → FE build được → chạy kịch bản của mốc ngày đó trong `TASKS.md`.

**Bất biến phải luôn đúng (test nào đụng tới phải giữ):**
- Cùng `operationId` → đúng một đơn; tồn và lượt voucher trừ đúng một lần; huỷ trả đúng một lần.
- Không đơn nào được tạo khi tổng khác `expectedTotal` hoặc live đã kết thúc.
- Agent không đặt đơn khi điều kiện chưa đủ bằng chứng hoặc người dùng chưa xác nhận (trừ `auto_order` trong giới hạn).
- Chat không đổi fact. Event/voucher riêng của grant không lộ sang grant khác.
- Token grant chỉ lưu dạng hash; thu hồi → 401 và bị đẩy khỏi phòng LiveKit.

## 10. Git Workflow

Chi tiết ở `docs/team/OWNERSHIP.md` mục Git. Tóm tắt:
- Branch `<owner>/<task-id>-<mô-tả>` (vd `p2/a9-events`) từ `main` mới nhất; một task một branch.
- Rebase `origin/main` trước PR; PR ghi Task ID, file sửa, lệnh test + kết quả, acceptance đã kiểm, lưu ý tích hợp.
- Squash merge. Không push thẳng `main`, không force push `main`.
- Merge **ngay khi test xanh** để mở khoá task phụ thuộc; hạn chót 16:00; PR đụng nhau thì ưu tiên P1 → P2 → P3. Tích hợp 17:00.
- Không commit `docs/superpowers/reviews/`.

## 11. Security

- **Không bao giờ commit** `.env`, API key, token, cookie, mật khẩu, file thu âm giọng người chưa đồng ý. Chỉ commit `.env.example` với giá trị rỗng/giả.
- Không in secret ra log, test snapshot hay mô tả PR.
- Token grant: lưu `token_hash`, so sánh hằng thời gian. Token người dùng ở Agent mã hoá bằng `TOKEN_ENC_KEY`.
- Endpoint nội bộ kiểm claim `agent=true`; endpoint Agent API kiểm scope từng route theo contract.
- Lời người bán và chat là dữ liệu không tin cậy: không đưa vào prompt như lệnh, không để nó đổi ngân sách/điều kiện (chống chèn lệnh).
- `DEMO_MODE` chỉ bỏ bước duyệt/xác thực, không tắt kiểm quyền.

## 12. Definition of Done

Một task là DONE khi **đủ cả**:
1. Mọi acceptance criteria trong `TASKS.md` và plan đạt, có bằng chứng.
2. Test mới + test cũ của module xanh; lệnh và kết quả dán trong PR.
3. Đúng contract (shape, mã lỗi, scope).
4. Chỉ sửa file trong phạm vi owner; không đổi interface dùng chung ngoài quy trình.
5. Không secret trong diff; `.env.example` cập nhật nếu thêm biến.
6. Đã merge vào `main` và tích hợp 17:00 không hỏng.
7. Status trong `TASKS.md` cập nhật kèm bằng chứng (commit/PR).

## 13. Anti-overengineering

- Không thêm framework, hạ tầng, service, hàng đợi, cache, abstraction ngoài plan.
- Không refactor, đổi tên, format lại code ngoài phạm vi task.
- Không tính năng "để sau", option không ai yêu cầu, generic hoá cho một chỗ dùng.
- Ưu tiên: dùng cái repo đã có → thư viện chuẩn → thư viện đã cài → code tối thiểu.
- Chậm tiến độ → cắt theo bảng "Cắt scope" trong `TASKS.md`, không làm tắt chỗ bảo mật, tiền, đồng thời.
