# Hướng Dẫn Test Auto Video Publisher

## 1. Khởi động ứng dụng

```bash
$env:PYTHONPATH="C:\Users\truon\Downloads\CV\project14_AInews"
python -m app_newsflow_legacy.launcher
```

## 2. Mở tab "Auto Video Publisher"

Tab này nằm trong menu chính của ứng dụng.

## 3. Test workflow đầy đủ

### Bước 1: Test crawl nguồn tin

1. **Chọn nguồn tin**: Chọn một trong các nguồn (VnExpress, Tuổi Trẻ, etc.)
2. **Chọn số bài**: Điều chỉnh số bài cần crawl (1-10)
3. **Nhấn nút "Test kết nối nguồn tin"**

**Kết quả mong đợi:**
- Dialog hiển thị danh sách các bài báo đã crawl được
- Mỗi bài có tiêu đề và URL
- Cuối message có dòng "Bạn có thể test tạo kịch bản từ các bài này"

### Bước 2: Test tạo kịch bản

**Chỉ sau khi đã crawl thành công ở bước 1:**

1. **Chọn phong cách kịch bản**: TikTok Style, YouTube Style, hoặc Professional
2. **Chọn độ dài**: Short (30-60s), Medium (1-2 phút), hoặc Long (3-5 phút)
3. **Nhấn nút "Test tạo kịch bản"**

**Kết quả mong đợi:**
- Dialog hiển thị bài báo được chọn (bài đầu tiên)
- Hiển thị cấu hình (phong cách, độ dài)
- Hiển thị kịch bản mẫu

**Nếu chưa crawl:**
- Dialog cảnh báo "Chưa có bài báo"
- Yêu cầu test crawl trước

### Bước 3: Test render video

1. **Chọn chất lượng**: 720p, 1080p, hoặc 4K
2. **Nhấn nút "Test render"**

**Kết quả mong đợi:**
- Dialog hiển thị thông tin về chất lượng và resolution
- Thông báo chức năng sẽ render video mẫu

## 4. Các tính năng đã implement

### Crawl Testing (crawl_tester.py)
- Hàm test_crawl_sync_simple() - crawl không cần DB
- Trả về list articles với title, url, content, category
- Xử lý lỗi gracefully

### Auto Video Publisher UI
- Lưu crawled articles vào self.crawled_articles
- Test script generation kiểm tra xem đã có articles chưa
- Hiển thị warning nếu chưa crawl
- Sử dụng bài đầu tiên để tạo kịch bản mẫu

## 5. Kiểm tra logs

Tìm các dòng như:
- Crawled X articles from <source>
- Testing script generation: <style> - <length> - <voice>
- Tested script generation from: <article title>

## 6. Known Issues & Limitations

- Script generation chỉ hiển thị kịch bản mẫu (chưa generate thực)
- Render test chỉ hiển thị thông tin (chưa render thực)
- Chỉ sử dụng bài đầu tiên để test kịch bản
- Không lưu articles giữa các lần chạy app

## 7. Next Steps

Để hoàn thiện tính năng:

1. **Implement script generation thật:**
   - Tích hợp với ScriptGenerator
   - Parse nội dung bài báo
   - Generate script theo style và length

2. **Implement video rendering:**
   - Tích hợp với video rendering engine
   - Tạo video từ script
   - Lưu output file

3. **Thêm preview:**
   - Preview script trước khi render
   - Preview video sau khi render
   - Edit script nếu cần

4. **Automation:**
   - Schedule automatic crawl
   - Batch processing
   - Upload to platforms
