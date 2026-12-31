# Auto Publish Settings Refactor - Summary

## Thay đổi

### 1. Tạo mới: AutoPublishSettingsDialog
**File:** `app_newsflow_legacy/ui/dialogs/auto_publish_settings_dialog.py`

Dialog tập trung với 4 tabs settings:

#### Tab 1: 📰 Nguồn tin & Chủ đề
- Chọn nguồn báo (VnExpress, Dân trí, Tuổi trẻ, etc.)
- Chọn chủ đề quan tâm (Thời sự, Công nghệ, Giải trí, etc.)
- Cài đặt crawl (số bài tối đa, tần suất crawl)

#### Tab 2: 📝 Tạo kịch bản
- Phong cách kịch bản (giọng điệu, độ dài)
- Nội dung (intro, conclusion, CTA)
- Mô hình AI (GPT-4, Claude, etc.)
- Hướng dẫn tùy chỉnh cho AI

#### Tab 3: 🎬 Tạo video
- Định dạng video (độ phân giải, FPS)
- Hình ảnh (sử dụng ảnh từ bài, stock, AI)
- Âm thanh (giọng đọc, tốc độ, nhạc nền)
- Template video

#### Tab 4: 📅 Lịch đăng & Tài khoản
- Chọn tài khoản đăng (YouTube, TikTok)
- Lịch đăng bài (số video/ngày, video/tài khoản)
- Khung giờ đăng bài
- Tự động lên lịch

### 2. Sửa đổi: AutoVideoPublisherPage
**File:** `app_newsflow_legacy/ui/pages/auto_video_publisher.py`

**Xóa:**
- 5 tabs settings riêng lẻ:
  - Tab "Nguồn tin"
  - Tab "Tạo kịch bản"
  - Tab "Render Video"
  - Tab "Đăng bài"
  - Tab "Lịch tự động"

**Giữ lại:**
- Tab "Tổng quan" 
- Tab "Danh sách Jobs"

**Thêm mới:**
- Nút "⚙️ Cài đặt" trong header (bên cạnh nút "Khởi động Pipeline")
- Method `_open_settings()` mở dialog settings tập trung
- Khi lưu settings, hiển thị thông báo xác nhận

### 3. UX Flow mới

```
[Tổng Video Tự Động]
┌─────────────────────────────────────────────────────┐
│ [⚙️ Cài đặt]  [Khởi động Pipeline]                 │
└─────────────────────────────────────────────────────┘

Tabs: [Tổng quan] [Danh sách Jobs]

Khi click [⚙️ Cài đặt] → Mở dialog với 4 tabs:
  📰 Nguồn tin & Chủ đề
  📝 Tạo kịch bản
  🎬 Tạo video
  📅 Lịch đăng & Tài khoản
  
  [Lưu] [Hủy]
```

## Lợi ích

1. **UI sạch hơn**: Từ 7 tabs → 2 tabs chính + 1 dialog settings
2. **Workflow rõ ràng hơn**: 
   - Main tabs = monitoring và quản lý jobs
   - Settings dialog = cấu hình pipeline
3. **Dễ maintain**: Tất cả settings logic tập trung trong 1 file dialog
4. **Consistent với app khác**: Giống pattern Settings trong Content/Video Studio

## Testing

Chạy test dialog:
```bash
python test_settings_dialog.py
```

## TODO

- [ ] Kết nối settings với actual pipeline config store
- [ ] Load settings từ DB/config khi mở dialog
- [ ] Apply settings changes to running pipeline
- [ ] Add validation cho settings (e.g., time range validation)
