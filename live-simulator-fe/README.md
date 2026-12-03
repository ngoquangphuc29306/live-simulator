# stream-cart-fe

## Studio demo cục bộ

Mở hai đường dẫn trong `scripts/demo-accounts.local.txt` của stack nền tảng bằng hai hồ sơ trình duyệt. Đăng nhập seller ở trang studio và buyer ở trang live. Studio chỉ mở thiết bị khi seller bấm **Bật mic** hoặc **Bật camera**. Chọn đầu vào, kiểm tra trạng thái phát và mức âm trước khi nói.

Buyer mở **Giao việc cho LiveHunt**, nhập yêu cầu rồi duyệt điều kiện mua, hạn mức và phương thức thanh toán. Có thể rời trang live và mở lại LiveHunt để xem nhiệm vụ hoặc đơn đã tạo. Seller ghim sản phẩm ở cột trái và dùng **Tung mã** để chọn voucher hiện có của shop.

### Khởi động lại môi trường Windows

Stack nền tảng cục bộ cần API Gateway, LivestreamService và LiveKit. Khi Agent API trả về `ws://localhost:7880`, chạy Agent trên máy host để địa chỉ này trỏ đúng LiveKit. Dùng PostgreSQL checkpoint hiện có. Chỉ chạy một tiến trình Agent cho cùng cơ sở dữ liệu.

Từ gốc repo, sau khi stack nền tảng đã chạy:

```powershell
docker compose -f livedeal-agent/docker-compose.yml up -d agent-db
$env:ALLOW_SPEECH_INJECTION = 'false'
$env:DELEGATED_MOMO_DEMO_PAID = 'true'
$env:PLATFORM_BASE_URL = 'http://localhost:8000'
uv run --directory livedeal-agent/agent python -c "import asyncio,uvicorn; asyncio.run(uvicorn.Server(uvicorn.Config('livedeal.main:app',host='127.0.0.1',port=8100,access_log=False)).serve(),loop_factory=asyncio.SelectorEventLoop)"
```

Trong cửa sổ thứ hai, chạy `npm --prefix live-simulator-fe run dev` và mở giao diện qua `http://localhost:3000`. Biến thanh toán trên chỉ áp dụng cho ví MoMo demo khi buyer đã ủy quyền trong nhiệm vụ.
