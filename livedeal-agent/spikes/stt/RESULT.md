# B-S — Kết quả Spike nghe tiếng Việt (`gpt-transcribe`) & trích fact (`gpt-5.4-mini`)

- **Ngày đo:** 30/11/2026
- **Model:** `STT_MODEL=gpt-transcribe` (`language="vi"`), `LLM_MODEL=gpt-5.4-mini` (`with_structured_output`)
- **Dữ liệu đo:** 20 câu bán hàng livestream tiếng Việt trong `answers.json` (gồm số thập phân *"năm phẩy năm lít"*, bảo hành *"mười hai tháng"* / *"hai năm"*, giá tiền *"một triệu ba trăm chín mươi nghìn đồng"*, công suất *"hai nghìn oát"* / *"một phẩy năm ki lô oát"*, *"size bốn mươi hai"*, đổi đơn vị `ml`/`gam`, câu phủ định thay thế S04, câu mơ hồ S03, câu so sánh, câu đính chính S10).
- **Nguồn âm thanh đợt đo này:** 2 giọng tiếng Việt (`nova`, `alloy`, PCM16 24 kHz, tổng thời lượng `87,15` giây, chạy qua `run_spike.py --synthesize`, không commit file âm thanh). Script hỗ trợ chạy lại trên file thu mic người thật bằng `--audio-dir <folder>` (để kiểm thêm tiếng ồn phòng / nhạc nền khi test trên môi trường deploy).

## 1. Kết luận & cấu hình chốt

| Hạng mục | Kết quả | Ngưỡng thiết kế (Spec 3.2) |
|---|---|---|
| Tỉ lệ đúng con số (`gpt-transcribe`) | **100,0% (20/20)** | `< 95%` mới bật xác nhận hai lần |
| Tỉ lệ đúng trích fact (`gpt-transcribe` → `gpt-5.4-mini` + code kiểm) | **100,0% (20/20)** | — |
| Độ trễ STT (`p50` / `p95` / `max`) | **593,5 ms / 766 ms / 797 ms** | — |
| Độ trễ đầu-cuối STT + trích fact (`p50` / `p95` / `max`) | **1.663,5 ms / 1.858 ms / 1.968 ms** | **≤ 3.000 ms** (đạt 20/20) |
| **`SPEECH_NEEDS_CONFIRM`** | **`false`** | Đặt `false` vì đúng con số ≥ 95% (vẫn bật được qua env nếu phòng live ồn) |
| Chi phí ước tính mỗi phút nghe | **≈ \$0,006 / phút** audio cho `gpt-transcribe` (≈ \$0,36 cho trần 60 phút nghe/task) + `gpt-5.4-mini` chỉ gọi trên câu đã cắt VAD (≈ \$0,0002–\$0,0005 / câu) | Trong hạn mức demo |

## 2. Phát hiện kỹ thuật trong lúc đo (đã sửa ngay trong `livedeal/perception.py`)

Lần đo đầu tiên (đạt 95% số / 90% fact) đã phát hiện 1 lỗi thực tế khi xử lý dấu tiếng Việt:
- Việc bỏ dấu toàn câu trước khi đối chiếu regex làm **`"tám"` (số 8)** đụng với **`"tầm"` (ước lượng)** trong `_APPROX_RE`, **`"có"`** đụng với **`"cỡ"`**, và **`"lắm"`** đụng với **`"lăm"` (số 5)** trong bộ đọc số tiếng Việt → khiến câu `U19` (*"chỉ tám trăm gam"*) bị lọc nhầm là mơ hồ.
- Đã sửa trong `livedeal/perception.py` (giữ dấu tiếng Việt cho `_APPROX_RE` và bộ nhận diện số nói tiếng Việt, có fallback không dấu cho chuỗi ASCII) → lần đo lại đạt **20/20 (100%)** cả con số lẫn trích fact.

## 3. Bảng chi tiết 20 câu đo

| ID | Giọng | Thời lượng (s) | Bản chép lời `gpt-transcribe` | Đúng số | Đúng fact | STT (ms) | LLM (ms) | E2E (ms) |
|---|---|---:|---|---|---|---:|---:|---:|
| U01 | nova | 4.85 | Con nồi chiên AF500 này dung tích 5,5 lít nha cả nhà. | ✅ | ✅ (`capacity_liter=5.5`) | 639 | 1141 | 1780 |
| U02 | alloy | 4.70 | Mẫu này bảo hành 12 tháng chính hãng tại shop ạ. | ✅ | ✅ (`warranty_months=12.0`) | 687 | 1031 | 1718 |
| U03 | nova | 5.40 | Giá hôm nay giảm còn 1 triệu 390 nghìn đồng. | ✅ | ✅ (`[]` — không trích giá) | 625 | 812 | 1437 |
| U04 | alloy | 3.45 | Công suất con này mạnh lắm, 2000 watt luôn nha. | ✅ | ✅ (`power_w=2000.0`) | 547 | 1311 | 1858 |
| U05 | nova | 3.35 | Giày này, shop còn đủ size 42 nha bạn ơi. | ✅ | ✅ (`size=42.0`) | 547 | 1014 | 1561 |
| U06 | alloy | 3.55 | Dung tích thực tế là 4,5 lít đó em. | ✅ | ✅ (`capacity_liter=4.5`) | 577 | 1094 | 1671 |
| U07 | nova | 6.25 | Nồi AF700, bản lớn dung tích 7 lít, bảo hành 24 tháng. | ✅ | ✅ (`capacity_liter=7.0`, `warranty_months=24.0`) | 797 | 1171 | 1968 |
| U08 | alloy | 4.95 | Ấm, siêu tốc K1, dung tích 1,7 lít, nha cả nhà. | ✅ | ✅ (`capacity_liter=1.7`) | 610 | 1014 | 1624 |
| U09 | nova | 4.45 | Công suất ấm này là 1800W, đun cực nhanh. | ✅ | ✅ (`power_w=1800.0`) | 656 | 1016 | 1672 |
| U10 | alloy | 3.55 | Trọng lượng máy chỉ nặng 2,5 kg thôi. | ✅ | ✅ (`weight_kg=2.5`) | 766 | 983 | 1749 |
| U11 | nova | 3.95 | Phiên bản này bộ nhớ 256GB nha. | ✅ | ✅ (`storage_gb=256.0`) | 562 | 1141 | 1703 |
| U12 | alloy | 3.85 | Con này dung tích 5500 ml nha. | ✅ | ✅ (`capacity_liter=5.5`) | 531 | 983 | 1514 |
| U13 | nova | 3.30 | Bảo hành hai năm, đổi mới trong 30 ngày đầu. | ✅ | ✅ (`warranty_months=24.0`) | 563 | 921 | 1484 |
| U14 | alloy | 3.80 | Không phải năm lít đâu em ơi, bản này bốn lít thôi. | ✅ | ✅ (`capacity_liter=4.0`, bỏ `5`) | 656 | 983 | 1639 |
| U15 | nova | 4.05 | Nồi này dung tích tầm 5 lít gì đó em ạ. | ✅ | ✅ (`[]` — từ chối mơ hồ) | 562 | 985 | 1547 |
| U16 | alloy | 4.15 | Con này to hơn bản 4 lít một chút thôi. | ✅ | ✅ (`[]` — từ chối so sánh) | 546 | 1110 | 1656 |
| U17 | nova | 4.20 | À, nhầm, dung tích 6 lít nha cả nhà ơi. | ✅ | ✅ (`capacity_liter=6.0`) | 561 | 1047 | 1608 |
| U18 | alloy | 4.50 | Công suất 1,5 kW, tiết kiệm điện lắm. | ✅ | ✅ (`power_w=1500.0`) | 672 | 1046 | 1718 |
| U19 | nova | 3.50 | Trọng lượng nhẹ lắm, chỉ 800 gram thôi nha. | ✅ | ✅ (`weight_kg=0.8`) | 562 | 906 | 1468 |
| U20 | alloy | 4.95 | Màu đen, dung tích 3,8 lít, cho gia đình nhỏ. | ✅ | ✅ (`color=đen`, `capacity_liter=3.8`) | 764 | 1062 | 1826 |
