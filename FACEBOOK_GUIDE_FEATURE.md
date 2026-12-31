# Hướng dẫn sử dụng tính năng "Hướng dẫn thêm trang Facebook"

## Tổng quan

Phần mềm **đã có sẵn** tính năng hướng dẫn kết nối trang Facebook! Bạn không cần thêm gì cả.

## Vị trí của nút Hướng dẫn

Khi bạn mở tab **Quản lý Facebook**, bạn sẽ thấy:

### Tab "Trang" (Pages)
Ở phần trên cùng có các nút:
- 🔄 Tải lại trang
- ➕ Kết nối trang Facebook  
- 🔑 Thêm token
- 👥 Nhóm
- 🔄 Đồng bộ lịch
- **📖 Hướng dẫn thêm trang** ← Nút này!

## Chức năng của Dialog Hướng dẫn

Khi bạn **nhấn vào nút "Hướng dẫn thêm trang"**, một cửa sổ popup sẽ hiện ra với:

### 1. Tiêu đề
"Hướng dẫn kết nối trang Facebook"

### 2. Nội dung hướng dẫn chi tiết
Bao gồm toàn bộ các bước:

#### 📌 TỔNG QUAN
- Ưu điểm của phần mềm
- Thời gian cần thiết
- Yêu cầu

#### 🚀 CÁCH 1: KẾT NỐI NHANH (KHUYẾN NGHỊ)
- **BƯỚC 1**: Tạo Facebook App
- **BƯỚC 2**: Cấu hình Facebook Login  
- **BƯỚC 3**: Yêu cầu quyền truy cập
- **BƯỚC 4**: Kết nối với phần mềm

#### 🔧 CÁCH 2: SỬ DỤNG TOKEN THỦ CÔNG

#### ❓ KHẮC PHỤC SỰ CỐ THƯỜNG GẶP

#### 💡 MẸO VÀ LƯU Ý

### 3. Các nút chức năng

#### Nút "Sao chép hướng dẫn" 📋
- Nhấn vào → **Toàn bộ nội dung hướng dẫn** được copy vào clipboard
- Bạn có thể dán (Ctrl+V) vào:
  - Notepad
  - Word
  - Email
  - Bất kỳ đâu để lưu lại hoặc chia sẻ

#### Nút "Đóng" ✖️
- Đóng cửa sổ hướng dẫn

## Các tính năng đặc biệt trong hướng dẫn

### ✅ Có thể Copy toàn bộ
Nhấn nút "Sao chép hướng dẫn" → Dán ra ngoài

### ✅ Có thể Select và Copy từng đoạn
Bạn có thể:
- Dùng chuột kéo chọn văn bản
- Nhấn Ctrl+C để copy phần đã chọn
- Chỉ copy những phần cần thiết

### ✅ Có link có thể nhấn
Trong hướng dẫn có các link như:
- `https://developers.facebook.com/apps`
- `https://developers.facebook.com/tools/explorer`

Bạn có thể:
1. Copy link → Dán vào trình duyệt
2. Hoặc click trực tiếp (nếu UI hỗ trợ hyperlink)

### ✅ Định dạng rõ ràng
- Có box vẽ khung cho từng bước
- Có emoji và icons dễ nhìn
- Có cấu trúc rõ ràng theo từng phần

## Cách sử dụng chi tiết

### Bước 1: Mở dialog
```
Quản lý Facebook → Tab "Trang" → Nhấn "Hướng dẫn thêm trang"
```

### Bước 2: Đọc hướng dẫn
- Scroll xuống để đọc toàn bộ
- Các bước được trình bày theo thứ tự logic

### Bước 3: Copy (nếu cần)
- **Copy toàn bộ**: Nhấn nút "Sao chép hướng dẫn"
- **Copy một phần**: Kéo chuột chọn text → Ctrl+C

### Bước 4: Thực hiện theo hướng dẫn
- Mở browser
- Làm theo từng bước trong hướng dẫn
- Quay lại phần mềm để kết nối

## Tóm tắt

✅ **Tính năng đã có sẵn** - Không cần code thêm  
✅ **Nút "Hướng dẫn thêm trang"** đã có trong UI  
✅ **Dialog hiện đầy đủ** nội dung hướng dẫn tiếng Việt  
✅ **Có thể copy** toàn bộ hoặc từng phần  
✅ **Có link** có thể truy cập  
✅ **Được dịch sang tiếng Việt** chính xác  

## Lưu ý kỹ thuật

### File liên quan:
- **Python UI**: `app/ui/facebook_upload_manager.py`
- **Nội dung guide**: Biến `FACEBOOK_ACCOUNT_SETUP_GUIDE` 
- **Translation**: `app/locales/vi.json` (facebook_manager section)

### Đã update:
- ✅ `show_guide`: "Hướng dẫn thêm trang"
- ✅ `account_guide_title`: "Hướng dẫn kết nối trang Facebook"  
- ✅ `copy_guide`: "Sao chép hướng dẫn"
- ✅ `close_guide`: "Đóng"

Tất cả đã hoạt động chính xác! 🎉
