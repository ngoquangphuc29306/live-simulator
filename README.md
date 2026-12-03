# Mo:Live

**Mo:Live là trợ lý AI săn deal thay người mua trong livestream.** Người mua có thể giao việc ngay trong chatbot của nền tảng livestream khi đối tác tích hợp SDK/API, hoặc mở trực tiếp [nền tảng AI Agent Mo:Live](https://livehunt-agent.duckdns.org/) và kết nối tài khoản LiveHunt.

Ví dụ, bạn giao việc “Tìm nồi chiên ít nhất 5 lít, tổng tiền cả phí giao dưới 1,5 triệu đồng”. Mo:Live tìm món phù hợp trong giỏ live, kể cả món chưa ghim. Nếu thiếu thông số dung tích, trợ lý có thể bình luận hỏi shop và nghe câu trả lời. Khi có đủ bằng chứng, Mo:Live so sánh các báo giá hợp lệ và đưa ra phương án có tổng tiền thấp nhất trong số phương án đã kiểm tra.

## Từ sở thích đến quyết định mua

1. **Tìm đúng phiên, đúng món.** Người mua có thể theo dõi KOL/KOC và cửa hàng yêu thích, lưu ngành hàng, kích cỡ, màu sắc, thông số và ngân sách. Mo:Live dùng hồ sơ này để ưu tiên phiên live, lịch sắp phát và sản phẩm hợp gu. Khi đã thấy món ưng ý, chọn **Săn đích danh** để giao đúng sản phẩm cho trợ lý, kể cả khi shop đang ghim món khác.
2. **Theo dõi cả giỏ live.** Khi gợi ý, Mo:Live xét các món còn hàng trong giỏ của những phiên được khảo sát. Trạng thái ghim là một tín hiệu xếp hạng. Khi săn theo nhiệm vụ, trợ lý có thể xử lý món đang ghim, món người mua chọn đích danh hoặc món chưa ghim đã được người mua cho phép. Nếu có nhiều món chưa ghim có thể phù hợp, trợ lý có thể hỏi người mua chọn món cần theo dõi.
3. **So sánh số tiền thực trả.** Mo:Live kiểm tra điều kiện bắt buộc, đối chiếu giá, phí giao hàng và voucher bằng báo giá của nền tảng. Trong các phương án đã kiểm tra đạt đủ điều kiện, trợ lý ưu tiên tổng tiền thấp nhất. Khi tổng tiền bằng nhau, món đáp ứng nhiều sở thích hơn được ưu tiên.
4. **Chọn cách chốt đơn.** Với chế độ **Hỏi trước khi đặt**, người mua xem lại món, voucher và tổng tiền rồi chọn COD hoặc xác nhận **thanh toán MoMo một chạm trong môi trường mô phỏng**. Với chế độ tự động, Mo:Live chỉ chốt khi đủ bằng chứng và trong phạm vi quyền, phương thức thanh toán và hạn mức đã cấp. Bản demo hỗ trợ mô phỏng tự động thanh toán MoMo cho nhiệm vụ đã ủy quyền khi bật `DELEGATED_MOMO_DEMO_PAID=true`. Các giao dịch ví trong bản trình diễn dùng tiền mô phỏng.

## Dùng thử trực tuyến

1. Đăng nhập bằng tài khoản khách hàng trên [LiveHunt](https://livehunt-platform.duckdns.org/). Nếu chưa có tài khoản, chọn đăng ký.
2. Từ phòng live, chọn **Giao việc cho Mo:Live** để mở trợ lý ngay trong ngữ cảnh phiên đang xem. Bạn cũng có thể mở [Mo:Live](https://livehunt-agent.duckdns.org/) ở trang riêng. Chọn **Kết nối tài khoản nền tảng**, xem quyền truy cập và đặt hạn mức mua.
3. Chọn kênh yêu thích ở tab **KOL/KOC**, rồi lưu gu mua sắm ở tab **Cá nhân hóa**. Chọn **Live đang phát** để xem các phiên đang phát tại thời điểm truy vấn. Nếu danh sách trống, bạn có thể hỏi riêng về lịch sắp tới.
4. Nhập nhu cầu bằng tiếng Việt hoặc chọn một món trong giỏ live. Khi trợ lý đề xuất deal, xem lại tổng tiền và chọn cách thanh toán. Theo dõi kết quả trong **Giỏ & Đơn**.

Để thử luồng hỏi đáp, mở studio của người bán bằng một hồ sơ trình duyệt khác, bật micro và thêm sản phẩm vào giỏ live. Từ tài khoản người mua, chọn đích danh món chưa ghim và hỏi một thông số còn thiếu. Để thử đặt đơn COD, tài khoản người mua cần có địa chỉ giao hàng mặc định.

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

**Nền tảng kế thừa.** Nhóm dùng Stream Cart làm nền tảng livestream ban đầu. Giao diện kế thừa [Stream Cart Frontend](https://github.com/Dacoband/stream-cart-fe) tại commit `eacdd36` theo [giấy phép MIT](live-simulator-fe/LICENSE). Backend kế thừa [Stream Cart Backend](https://github.com/Dacoband/stream-cart-be) tại commit `8fe3c4a` theo [giấy phép MIT](live-simulator-be/LICENSE).

**Phần nhóm chỉnh sửa trên LiveHunt.** Nhóm sửa luồng khởi tạo cơ sở dữ liệu để chạy được từ một máy mới, cải thiện điều khiển camera và micro trong studio, đồng bộ sản phẩm ghim với giỏ live và bổ sung bảng theo dõi đơn cho người bán. Ở luồng đặt hàng, nhóm bổ sung kiểm tra tổng tiền trước khi tạo đơn, xử lý yêu cầu gửi lại để tránh tạo đơn trùng và kiểm tra quyền chủ đơn khi hủy.

**Phần nhóm phát triển cho Mo:Live.** Nhóm xây dựng trợ lý hội thoại, luồng nghe và hỏi người bán, bộ chọn deal theo điều kiện mua, hồ sơ cá nhân hóa và thanh toán MoMo mô phỏng. SDK cho phép đối tác nhúng widget hoặc dùng client để nối chatbot và mini-app sẵn có. Lớp Agent API cho phép người mua cấp và thu hồi quyền truy cập tài khoản trên LiveHunt. [Hướng dẫn tích hợp](livedeal-agent/agent/livedeal/static/integration.html) và [hợp đồng Agent API](docs/contract/agent-api-examples.json).

Logo LiveHunt, logo Mo:Live và chân dung gấu trúc sử dụng bộ nhận diện và ảnh đại diện do nhóm cung cấp.

## Công cụ AI đã sử dụng

Mo:Live dùng OpenAI qua SDK OpenAI và LangChain để hiểu yêu cầu, soạn câu hỏi cho người bán và trích thông tin từ lời nói. Cấu hình mặc định chọn `gpt-5.4-mini` cho xử lý ngôn ngữ và `gpt-transcribe` cho chuyển giọng nói thành văn bản. Có thể cấu hình qua `LLM_MODEL` và `STT_MODEL`. Mã ứng dụng kiểm tra quyền, hạn mức và điều kiện đặt hàng trước khi gửi yêu cầu sang LiveHunt.
