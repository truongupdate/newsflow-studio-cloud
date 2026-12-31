# Design mới cho Schedule Tab

## Layout mới:

┌─ Kích hoạt Schedule ─────────────────────┐
│ ☑ Bật lịch tự động                        │
│   Status: 🟢 Đang chạy                    │
│   Next run: 15:30 hôm nay (còn 2h 15m)   │
└───────────────────────────────────────────┘

┌─ Cấu hình Tần suất ──────────────────────┐
│ Chế độ: (*) Theo khoảng thời gian         │
│         ( ) Theo khung giờ cố định        │
│                                           │
│ [Nếu chọn "Theo khoảng thời gian":]      │
│   Mỗi: [2] [Giờ ▼]                       │
│   Bắt đầu từ: [6/13/2024 5:57 PM]       │
│                                           │
│ [Nếu chọn "Theo khung giờ cố định":]     │
│   Chọn giờ đăng:                         │
│   ☐ 08:00   ☐ 12:00   ☐ 18:00           │
│   ☐ 21:00   ☐ 23:00                     │
│                                           │
│   Chọn ngày:                             │
│   ☑ T2  ☑ T3  ☑ T4  ☑ T5               │
│   ☑ T6  ☐ T7  ☐ CN                      │
└───────────────────────────────────────────┘

┌─ Giới hạn & Điều kiện ───────────────────┐
│ Số video tối đa/ngày: [10]               │
│ Số video tối đa/lần chạy: [3]            │
│                                           │
│ ☑ Dừng khi hết video mới                 │
│ ☑ Retry khi đăng fail (tối đa 3 lần)    │
│ ☐ Chỉ đăng vào giờ cao điểm              │
└───────────────────────────────────────────┘

┌─ Lịch sắp tới (Next 5 runs) ─────────────┐
│ 1. 6/13 15:30 - Sẽ đăng 3 video         │
│ 2. 6/13 17:30 - Sẽ đăng 3 video         │
│ 3. 6/13 19:30 - Sẽ đăng 3 video         │
│ 4. 6/13 21:30 - Dừng (đạt max 10/ngày)  │
│ 5. 6/14 08:00 - Reset, sẽ đăng 3 video  │
└───────────────────────────────────────────┘

[💾 Lưu cấu hình]  [▶ Chạy ngay]  [📋 Xem lịch sử]

