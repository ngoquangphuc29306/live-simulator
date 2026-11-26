# Live Simulator

Nền tảng livestream bán hàng dùng làm môi trường giả lập cho Agent.

| Thư mục | Nội dung |
|---|---|
| `live-simulator-fe/` | Giao diện Next.js (tông hồng, màn xem live 3 cột). Lấy từ [Dacoband/stream-cart-fe](https://github.com/Dacoband/stream-cart-fe), commit `eacdd36`, giấy phép MIT |
| `live-simulator-be/` | Backend .NET microservices. Lấy từ [Dacoband/stream-cart-be](https://github.com/Dacoband/stream-cart-be), commit `8fe3c4a`, giấy phép MIT |

## Trạng thái

Giao diện đã chạy được và đã thử live camera/mic trên máy với dữ liệu giả. **Backend chưa được cấu hình hay chạy thử.**

## Giá trị bí mật đã được gỡ

Khóa, mật khẩu, token, IP và địa chỉ server của tác giả gốc đã được thay bằng chỗ trống, `${BIẾN}` hoặc `localhost`.
Trước khi chạy, mỗi người tự tạo file `.env` (không commit). Danh sách biến có trong `live-simulator-be/README.md` và `docker-compose.yml`
(thêm `POSTGRES_HOST`, `LIVEKIT_URL`, `LIVEKIT_EXTERNAL_IP`, `API_TOKEN_GHN`). `Livekit.yaml` còn các ô `CHANGE_ME`.
Pipeline deploy tự động của tác giả gốc đã được bỏ.

## Chạy giao diện

```powershell
cd live-simulator-fe
copy .env.example .env.local
npm ci
npm run dev
```

Địa chỉ mặc định của API là `http://localhost:8000` (API Gateway). Video cần máy chủ LiveKit tại `ws://localhost:7880`.

## Chạy backend trên máy

Cần Docker Desktop và .NET SDK. Trong `live-simulator-be/StreamCartMicroservices/StreamCartMicroservices`:

```powershell
copy .env.example .env   # rồi thay mọi change-me
```

```powershell
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build postgres mongo rabbitmq livekit account-service shop-service product-service livestream-service cart-service order-service api-gateway
```

```powershell
./scripts/init-db.ps1   # tạo bảng; thêm -Reset để xoá dữ liệu cũ rồi tạo lại
```

API Gateway: `http://localhost:8000`, LiveKit: `ws://localhost:7880`. Các service thanh toán, giao hàng, thông báo, chatbot không cần cho bản demo nên không chạy.

`DEMO_MODE=true` (mặc định trong `.env.example`): đăng ký xong đăng nhập được ngay, shop và live được duyệt tự động, không cần mua gói thành viên. Bỏ trống để giữ quy trình gốc.

Upload ảnh (logo shop, ảnh sản phẩm) cần một project Appwrite (`APPWRITE_*`). Để trống thì upload lỗi.

## Clone trên Windows

Backend có đường dẫn rất dài. Clone vào thư mục ngắn (ví dụ `C:\dev`) và bật long paths:

```powershell
git clone -c core.longpaths=true https://github.com/ngoquangphuc29306/live-simulator.git
```
