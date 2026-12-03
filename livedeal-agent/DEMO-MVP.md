# Demo mua hàng tự động với LiveDeal

## Chạy demo trên nền tảng cục bộ

1. Khởi động stack nền tảng cục bộ, bao gồm Agent API và OrderService hỗ trợ MoMo demo. Mở một phiên live có sản phẩm và tồn kho. Cấu hình kết nối nền tảng, PostgreSQL và OpenAI trong `livedeal-agent/.env`.
2. Chạy các lệnh sau trong PowerShell từ gốc repository. Cờ thanh toán mô phỏng chỉ dùng cho demo.

   ```powershell
   $env:DIALOGUE_MODE = 'adaptive'
   $env:DELEGATED_MOMO_DEMO_PAID = 'true'
   docker compose -f livedeal-agent/docker-compose.yml up -d --build
   ```

3. Kết nối tài khoản demo với quyền đọc live, gửi comment và đặt đơn. Để dùng ví mô phỏng, grant phải cho phép phương thức `MoMo`. Trong chat, giao yêu cầu mua hàng, chọn live, kiểm tra điều kiện và giới hạn tổng tiền gồm phí giao hàng. Chọn chế độ tự đặt rồi bấm nút ủy quyền thanh toán MoMo demo. Nút hiển thị số tiền tối đa và thời hạn 60 phút. Bản nháp mới cần ủy quyền tương ứng. Có thể thu hồi qua `DELETE /api/tasks/{task_id}/payment-delegation` với thông tin xác thực của chủ task.
4. Cho seller trả lời thông số Agent đang hỏi. Với kiểm thử tự động dùng transcript có kiểm soát, truyền sự kiện `SellerSpeech` vào graph. Khi đã có đủ bằng chứng và báo giá mới, kiểm tra mã đơn, `paymentStatus`, mã giao dịch và tổng tiền trên thẻ kết quả. Để thử luồng xác nhận trước, chọn chế độ đó và xác nhận đúng thẻ đề nghị mua.

## Bằng chứng phiên ngày 03/12/2026

Yêu cầu mua ấm dung tích ít nhất 1 lít, tổng tối đa 400.000đ. Model thật đọc yêu cầu, Agent chọn sản phẩm từ nền tảng, gửi câu hỏi dung tích và nhận transcript seller xác nhận 1,7 lít. Phiên không có voucher khả dụng. Graph dùng checkpoint PostgreSQL và gửi một yêu cầu tạo đơn. Bộ chạy thử giả lập mất phản hồi ngay sau khi nền tảng đã tạo đơn. Agent tìm lại đơn bằng operation ID.

| Bản ghi | Giá trị |
|---|---|
| Task | `final-2656a52dd6` |
| Platform comment | `87954ed6-714e-4944-afa8-7dbf4e7bc127` |
| Operation | `order:final-2656a52dd6:1` |
| Đơn trên nền tảng cục bộ | `ORD-20261203-850058` · `b1b609b3-7492-40ab-a34c-25099e42d579` |
| Trạng thái đơn | `Pending` |
| Thanh toán mô phỏng | `Paid` · `MOMO-20261203-351A7A` · 310.000đ · một lần thu |

```text
ASK_SELLER_SENT → SPEECH_FACTS_EXTRACTED → AUTO_ORDER_MATCH → ORDER_PREPARED
→ MOMO_PAYMENT_PAID → PLACE_ORDER_TRANSIENT → TIMER_ORDER_RETRY → ORDER_RECONCILED_FOUND
```

Bộ chạy thử khởi tạo task từ yêu cầu đã phân tích và ủy quyền có cấu trúc, sau đó đọc thẻ thông báo từ ứng dụng. Phiên này kiểm chứng luồng text, graph, cơ sở dữ liệu và API nền tảng. Việc nhận thông báo trên trình duyệt đã đóng và đường microphone đến comment chưa được nghiệm thu.

## Chạy lại regression

```powershell
docker compose -f livedeal-agent/docker-compose.yml up -d agent-db
uv run --directory livedeal-agent/agent pytest -q -m 'not live_openai'
$env:RUN_LIVE_OPENAI = '1'
uv run --directory livedeal-agent/agent pytest -q -s tests/test_live_openai.py
```

Các ca tiếng Pháp và tiếng Tây Ban Nha dùng model thật và cùng đường graph/gateway với platform giả lập. Mỗi ca chạy ba lần. Test kiểm tra câu trích, speech ID, số comment và nội dung được phép chia sẻ. Log ghi thời gian xử lý hai lượt. Phiên nền tảng ở bảng trên là phép kiểm riêng.

## Phạm vi và kết quả kiểm tra

Working tree cuối của sprint đạt 657/657 regression cục bộ trong 71,08 giây và 22/22 ca live OpenAI trong 95,11 giây. Hai nhóm được chạy riêng theo marker pytest và phủ toàn bộ 679 ca.

| Ca giữ riêng | Số lần gửi đúng trong 4 vòng cuối khi phát triển | Vòng cuối | Độ trễ hai lượt ở vòng cuối |
|---|---|---|---|
| Đóng sách, seller hỏi hai người bằng tiếng Pháp | 10/12 | 3/3 | 8,77–9,66 giây |
| In khắc, seller hỏi hai người bằng tiếng Tây Ban Nha | 11/12 | 3/3 | 8,09–10,47 giây |

Hai lần tiếng Pháp đã ghi nhận câu hỏi nhưng thiếu comment sau kiểm tra hành động hoặc nội dung. Một lần tiếng Tây Ban Nha thiếu câu hỏi đã được xác minh. Bốn vòng dùng các bản sửa kế tiếp nhau, nên các tỷ lệ này mô tả những lần chạy đã quan sát. Khi chạy lại demo nên dành thời gian cho Agent chờ thêm lời seller.

Review độc lập dùng PostgreSQL và platform giả lập để kiểm tra ba tình huống. Hai lần bấm đồng thời rồi phát lại nút sau khi mua chỉ tạo một task, một lần thu và một đơn. Khi ủy quyền hết hạn trong lúc chờ khóa PostgreSQL, sổ thanh toán giữ trạng thái chờ và số lần thu bằng 0. Khôi phục checkpoint cũ sau khi đã thu tiền, rồi gặp lỗi 401 hoặc 503 khi tra đơn, giữ được mã giao dịch và thông báo kết quả đơn chưa xác định.

Phạm vi khám phá của một task đang chạy là phiên live đã được ủy quyền. Khi hết lượt hỏi, nhiệm vụ vẫn theo dõi điều kiện và thời hạn. Việc nhận ra hai câu diễn đạt lại cùng mục tiêu còn phụ thuộc vào model. Nếu điều kiện bắt buộc nằm ngoài bộ thuộc tính có thể kiểm chứng, Agent giữ điều kiện đó ở trạng thái chưa giải quyết.
