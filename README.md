# Mo:Live

Mo:Live là trợ lý AI mua sắm trên nền tảng livestream **LiveHunt**. Người mua giao việc bằng tiếng Việt, chẳng hạn “Tìm nồi chiên ít nhất 5 lít, tổng tiền dưới 1,5 triệu đồng”. Mo:Live theo dõi sản phẩm được ghim, giá và voucher trong phiên live. Nếu giỏ hàng thiếu thông số, trợ lý có thể hỏi người bán và nghe câu trả lời. Khi tìm được món phù hợp, Mo:Live trình thông tin sản phẩm và tổng tiền để người mua quyết định.

## Dùng thử trực tuyến

1. Mở [nền tảng LiveHunt](https://livehunt-platform.duckdns.org/) và đăng nhập bằng tài khoản khách hàng. Nếu chưa có tài khoản, chọn đăng ký trên nền tảng.
2. Mở [trợ lý Mo:Live](https://livehunt-agent.duckdns.org/), chọn **Kết nối tài khoản nền tảng**, xem các quyền và đặt hạn mức mua. Khi đang xem một phiên live trên LiveHunt, bạn cũng có thể chọn **Giao việc cho Mo:Live**.
3. Chọn **Live đang phát** để xem các phiên LiveHunt đang phát tại thời điểm truy vấn. Nếu chưa có phiên nào, trợ lý báo danh sách trống. Muốn xem lịch sắp tới, hãy hỏi riêng về lịch phát.
4. Mở một live, nhập món cần tìm, thông số và ngân sách. Chọn **Hỏi trước khi đặt** để xem lại sản phẩm và tổng tiền trước khi xác nhận. Theo dõi kết quả trong **Giỏ & Đơn**.

Để tự kiểm tra luồng nghe người bán, dùng một hồ sơ trình duyệt khác cho tài khoản seller, mở live có micro và ghim sản phẩm. Tài khoản người mua cần địa chỉ giao hàng mặc định để thử đặt đơn COD.

## Chạy trên máy

Các lệnh dưới đây dùng PowerShell trên Windows. Cần Docker Desktop với Docker Compose, .NET SDK 8, Node.js và npm, Python 3.12 trở lên và uv. Khi clone trên Windows, chọn đường dẫn ngắn và bật tùy chọn Git `core.longpaths=true` vì backend có tên tệp dài.

### 1. Tạo cấu hình

Chạy từ gốc repo trên bản sao mới.

```powershell
$be = "live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"
Copy-Item "$be/.env.example" "$be/.env"
Copy-Item live-simulator-fe/.env.example live-simulator-fe/.env.local
Copy-Item livedeal-agent/.env.example livedeal-agent/.env
uv sync --directory livedeal-agent/agent --frozen
```

Trong `livedeal-agent/.env`, đặt `OPENAI_API_KEY`, `AGENT_DB_PASSWORD`, `AGENT_CLIENT_SECRET` và `TOKEN_ENC_KEY`. Khóa cuối là khóa Fernet. Trong cấu hình backend, điền các giá trị cục bộ theo tệp mẫu. Đặt `AGENT_APP_SECRET_HASH` bằng SHA-256 dạng hex của chính `AGENT_CLIENT_SECRET`. Giữ cùng mã ứng dụng `livedeal` ở hai phía. Địa chỉ callback cục bộ là `http://localhost:8100/api/connect/callback`. Chức năng tải ảnh shop và ảnh sản phẩm cần cấu hình Appwrite.

Đăng nhập nhanh nằm trên trang đăng nhập LiveHunt. Để bật cho bản dùng thử, đặt `DEMO_MODE=true` cùng `DEMO_BOUTIQUE_USERNAME`, `DEMO_BOUTIQUE_PASSWORD` và `DEMO_LIINHNGUYEN_PASSWORD` trong môi trường máy chủ web (cục bộ dùng `live-simulator-fe/.env.local`, Docker production dùng tệp môi trường của stack nền tảng). Dùng tài khoản demo riêng: người bán sở hữu shop Nàng thơ Boutique và người mua có tên đăng nhập LiinhNguyen. Người dùng trang demo có thể truy cập hai tài khoản này bằng một lần bấm.

### 2. Khởi động nền tảng LiveHunt

Trong cùng cửa sổ PowerShell, chạy PostgreSQL trước để khởi tạo bảng, rồi khởi động các dịch vụ phục vụ luồng mua sắm.

```powershell
Push-Location $be
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d postgres
./scripts/init-db.ps1
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build mongo rabbitmq livekit account-service shop-service product-service livestream-service cart-service order-service agent-api-service api-gateway
Pop-Location
npm --prefix live-simulator-fe ci
npm --prefix live-simulator-fe run dev
```

Mở [LiveHunt cục bộ](http://localhost:3000). Gateway dùng cổng 8000 và LiveKit dùng cổng 7880.

### 3. Khởi động trợ lý Mo:Live

Mở cửa sổ PowerShell thứ hai ở gốc repo. PostgreSQL của trợ lý dùng cổng 5433. Tiến trình Python chạy trên máy để kết nối được địa chỉ LiveKit mà nền tảng cấp.

```powershell
docker compose -f livedeal-agent/docker-compose.yml up -d agent-db
$env:PLATFORM_WEB_URL = "http://localhost:3000"
$env:PLATFORM_BASE_URL = "http://localhost:8000"
uv run --directory livedeal-agent/agent python -c "import asyncio,uvicorn; asyncio.run(uvicorn.Server(uvicorn.Config('livedeal.main:app',host='127.0.0.1',port=8100,access_log=False)).serve(),loop_factory=asyncio.SelectorEventLoop)"
```

Mở [Mo:Live cục bộ](http://localhost:8100). Tài liệu [tích hợp SDK và API](http://localhost:8100/static/integration.html) có ví dụ nhúng trợ lý vào trang live và tạo hội thoại trong mini-app.

### 4. Kiểm tra

Từ gốc repo, chạy các kiểm thử hợp đồng và luồng hội thoại. Quy trình triển khai bằng Docker Compose và Caddy được ghi trong [hướng dẫn triển khai](deploy/README.md).

```powershell
uv run --directory livedeal-agent/agent pytest -q tests/test_contract.py tests/test_recommender_and_chat.py
```

## Công nghệ và thư viện mã nguồn mở

**Mo:Live.** FastAPI phục vụ giao diện và API hội thoại. LangGraph điều phối nhiệm vụ và lưu checkpoint trong PostgreSQL riêng. Pydantic kiểm tra cấu trúc dữ liệu, SQLAlchemy và asyncpg truy cập cơ sở dữ liệu, HTTPX gọi Agent API. LiveKit SDK nhận âm thanh người bán. Danh sách phụ thuộc và phiên bản được ghi trong [cấu hình Python](livedeal-agent/agent/pyproject.toml) và [tệp khóa](livedeal-agent/agent/uv.lock).

**LiveHunt.** Giao diện sử dụng Next.js, React, TypeScript và Tailwind CSS. Backend dùng .NET 8, Entity Framework Core, PostgreSQL, RabbitMQ, SignalR và Ocelot. LiveKit truyền hình ảnh và âm thanh của phiên bán hàng. Các gói giao diện được khai báo trong [package.json](live-simulator-fe/package.json).

## Tài sản có sẵn và phần nhóm phát triển

1. Giao diện LiveHunt kế thừa [Stream Cart Frontend](https://github.com/Dacoband/stream-cart-fe) tại commit `eacdd36`, theo [giấy phép MIT](live-simulator-fe/LICENSE).
2. Backend LiveHunt kế thừa [Stream Cart Backend](https://github.com/Dacoband/stream-cart-be) tại commit `8fe3c4a`, theo [giấy phép MIT](live-simulator-be/LICENSE).
3. Phần phát triển cho bài dự thi gồm trợ lý Mo:Live, giao diện giao nhiệm vụ, SDK nhúng và lớp Agent API cấp quyền cho trợ lý. Mo:Live đọc dữ liệu phiên và giỏ hàng qua [hợp đồng Agent API](docs/contract/agent-api-examples.json). Bộ kiểm thử dùng dữ liệu mô phỏng để tái lập từng trường hợp.

4. Logo LiveHunt, logo Mo:Live và chân dung gấu trúc được triển khai từ bộ nhận diện và ảnh đại diện do nhóm cung cấp.

## Công cụ AI đã sử dụng

**Trong sản phẩm.** Mo:Live dùng OpenAI qua SDK OpenAI và LangChain để hiểu yêu cầu, soạn câu hỏi cho người bán và trích thông tin từ lời nói. Cấu hình mặc định chọn `gpt-5.4-mini` cho xử lý ngôn ngữ và `gpt-transcribe` cho chuyển giọng nói thành văn bản. Có thể cấu hình qua `LLM_MODEL` và `STT_MODEL`. Mã ứng dụng kiểm tra quyền, hạn mức và điều kiện đặt hàng trước khi gửi yêu cầu sang LiveHunt.

**Trong phát triển.** Nhóm sử dụng OpenAI Codex để hỗ trợ chỉnh sửa mã nguồn, viết và chạy kiểm thử, rà soát giao diện và biên soạn tài liệu.
