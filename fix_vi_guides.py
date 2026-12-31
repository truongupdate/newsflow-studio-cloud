# fix_vi_guides.py - Fix Vietnamese locale guide texts
import json

# YouTube guide - already prepared above
youtube_guide = """HƯỚNG DẪN KẾT NỐI KÊNH YOUTUBE VÀO PHẦN MỀM ĐỂ ĐĂNG VIDEO

════════════════════════════════════════════════════════════════════

MỤC TIÊU: Kết nối kênh YouTube vào phần mềm để đăng video tự động.

BƯỚC 1 - Tạo/chọn Google Cloud Project:
  - Truy cập: https://console.cloud.google.com/
  - Tạo project mới hoặc chọn project hiện có
  - Đặt tên dễ nhớ, ví dụ: youtube-upload-tool

BƯỚC 2 - Bật YouTube Data API v3:
  - Vào APIs & Services → Library
  - Tìm "YouTube Data API v3"
  - Bấm Enable

BƯỚC 3 - Cấu hình OAuth Consent Screen:
  - Vào APIs & Services → OAuth consent screen
  - Chọn External (nếu không phải tổ chức)
  - Điền App name, User support email, Developer email
  - Thêm 2 scope:
    * https://www.googleapis.com/auth/youtube.upload
    * https://www.googleapis.com/auth/youtube.readonly

BƯỚC 4 - Thêm Test Users (nếu app đang Testing):
  - Nếu gặp lỗi "Access blocked" hoặc "Error 403"
  - Vào OAuth consent screen → Test users
  - Thêm email Google có kênh YouTube cần đăng video

BƯỚC 5 - Tạo OAuth Client ID:
  - Vào APIs & Services → Credentials
  - Tạo OAuth client ID
  - Chọn "Desktop app" (dễ nhất)
  - Hoặc "Web application" với redirect URI:
    http://127.0.0.1:8765/callback
  - Copy Client ID và Client Secret

BƯỚC 6 - Nhập vào phần mềm:
  Cách A: Nhập trong popup kết nối kênh
  Cách B: Thêm vào file .env:
    YOUTUBE_CLIENT_ID=your-id.apps.googleusercontent.com
    YOUTUBE_CLIENT_SECRET=your-secret
    SOCIAL_OAUTH_PORT=8765

BƯỚC 7 - Đăng nhập OAuth:
  - Bấm nút "Kết nối kênh YouTube"
  - Chọn email đã thêm vào Test users
  - Chấp nhận các quyền YouTube
  - Đợi trình duyệt quay về localhost callback

BƯỚC 8 - Kiểm tra kết nối:
  - Bấm "Kiểm tra tài khoản" trong popup
  - Nếu thành công: Hiển thị tên kênh, số subscriber
  - Nếu lỗi 403: Kiểm tra Test users ở Bước 4

════════════════════════════════════════════════════════════════════

CÂU HỎI THƯỜNG GẶP

Q: Tại sao gặp lỗi "Access blocked: This app's request is invalid"?
A: 
  - App chưa được publish, chỉ ở chế độ Testing
  - Email bạn dùng chưa nằm trong Test users
  - Giải quyết: Thêm email vào Test users (Bước 4)

Q: Lỗi "Error 403: Access forbidden" khi upload?
A:
  - Thiếu scope youtube.upload
  - Scope chưa được người dùng chấp nhận khi OAuth
  - Giải quyết: Xóa token cũ, OAuth lại và chấp nhận đầy đủ quyền

Q: Lỗi "The request cannot be completed because you have exceeded your quota"?
A:
  - YouTube API có giới hạn 10,000 quota/ngày (mức free)
  - Upload 1 video tốn khoảng 1,600 quota
  - Giải quyết: Đợi sang ngày mới hoặc xin tăng quota

Q: Lỗi "Invalid redirect URI" khi OAuth?
A:
  - Redirect URI trong Google Cloud không khớp với phần mềm
  - Giải quyết: Thêm http://127.0.0.1:8765/callback vào Authorized redirect URIs

Q: Cần phải publish app hay để ở Testing mode?
A:
  - Testing mode: Chỉ email trong Test users dùng được (tối đa 100 users)
  - Production mode: Bất kỳ ai cũng dùng được, nhưng phải qua verification
  - Nếu dùng cho cá nhân: Testing mode là đủ.

════════════════════════════════════════════════════════════════════

HỖ TRỢ

Nếu gặp vấn đề:
  1. Kiểm tra lại từng bước
  2. Xem log lỗi trong tab "Nhật ký"
  3. Đảm bảo Client ID/Secret đúng
  4. Kiểm tra email đã trong Test users
  5. Thử xóa token và OAuth lại

════════════════════════════════════════════════════════════════════"""

# Facebook guide  
facebook_guide = """HƯỚNG DẪN KẾT NỐI TRANG FACEBOOK VÀO PHẦN MỀM ĐỂ ĐĂNG BÀI

════════════════════════════════════════════════════════════════════

MỤC TIÊU: Kết nối trang Facebook (Page) vào phần mềm để đăng bài tự động.

PHƯƠNG PHÁP 1: DÙNG FACEBOOK APP + ACCESS TOKEN (Khuyến nghị)

BƯỚC 1 - Tạo Facebook App:
  - Truy cập: https://developers.facebook.com/apps/
  - Bấm "Create App" (Tạo ứng dụng)
  - Chọn Use case: "Other" → "Business"
  - Đặt tên App, email liên hệ

BƯỚC 2 - Cấu hình App:
  - Vào App Dashboard
  - Thêm sản phẩm: "Facebook Login"
  - Settings → Basic:
    * Thêm App Domain: localhost
    * Lưu Privacy Policy URL (bắt buộc nếu muốn public)
  
BƯỚC 3 - Cấu hình Facebook Login:
  - Vào Facebook Login → Settings
  - Thêm Valid OAuth Redirect URIs:
    http://127.0.0.1:8765/callback
    http://localhost:8765/callback

BƯỚC 4 - Lấy App ID và App Secret:
  - Vào Settings → Basic
  - Copy App ID
  - Bấm "Show" để xem App Secret và copy

BƯỚC 5 - Thêm quyền (Permissions):
  App cần các quyền sau:
    * pages_show_list (Xem danh sách trang)
    * pages_read_engagement (Đọc thông tin trang)
    * pages_manage_posts (Đăng bài lên trang)
    * pages_manage_engagement (Quản lý bình luận, tương tác)

BƯỚC 6 - Lấy Page Access Token:
  Cách A: Dùng Graph API Explorer
    - Truy cập: https://developers.facebook.com/tools/explorer/
    - Chọn app vừa tạo
    - Chọn User Token → Get Token
    - Chọn các quyền pages ở trên
    - Đăng nhập và cho phép
    - Bấm "Get Page Access Token" → Chọn trang
    - Copy token (bắt đầu bằng EAA...)

  Cách B: Dùng phần mềm (nếu đã tích hợp OAuth)
    - Bấm "Kết nối trang Facebook"
    - Nhập App ID, App Secret
    - Đăng nhập Facebook và cho phép
    - Chọn trang từ danh sách

BƯỚC 7 - Nhập Token vào phần mềm:
  - Bấm "Thêm trang thủ công"
  - Dán Page Access Token
  - Phần mềm sẽ tự động lấy tên trang, Page ID

BƯỚC 8 - Kiểm tra kết nối:
  - Bấm "Kiểm tra" trong danh sách trang
  - Nếu thành công: Hiển thị trạng thái token hợp lệ
  - Nếu lỗi: Kiểm tra token, quyền, và xem log lỗi

════════════════════════════════════════════════════════════════════

PHƯƠNG PHÁP 2: DÙNG TOKEN VĨNH VIỄN (Long-lived Token)

Token thông thường chỉ tồn tại 1-2 giờ. Để có token dài hạn (60 ngày):

BƯỚC 1 - Lấy Short-lived Token (theo Phương pháp 1, Bước 6)

BƯỚC 2 - Đổi sang Long-lived User Token:
  - Gọi API:
    GET https://graph.facebook.com/v18.0/oauth/access_token?
      grant_type=fb_exchange_token&
      client_id={app-id}&
      client_secret={app-secret}&
      fb_exchange_token={short-lived-token}
  
  - Hoặc dùng Graph API Explorer → Access Token Tool → "Extend Access Token"

BƯỚC 3 - Lấy Long-lived Page Token:
  - Dùng Long-lived User Token vừa có
  - Gọi API:
    GET https://graph.facebook.com/v18.0/me/accounts?access_token={long-lived-user-token}
  
  - Chọn trang từ kết quả trả về
  - Copy access_token của trang (đây là Long-lived Page Token, tồn tại 60 ngày)

BƯỚC 4 - Nhập vào phần mềm:
  - Bấm "Thêm trang thủ công"
  - Dán Long-lived Page Token
  - Token này cần làm mới mỗi 60 ngày

════════════════════════════════════════════════════════════════════

PHƯƠNG PHÁP 3: DÙNG BROWSER AUTOMATION (Dự phòng)

Khi API không khả dụng hoặc bị hạn chế:
  - Phần mềm sẽ dùng trình duyệt ảo (Playwright)
  - Đăng nhập Facebook trực tiếp qua cookie
  - Mô phỏng hành vi người dùng để đăng bài

Cách thực hiện:
  - Đăng nhập Facebook trên Chrome
  - Lấy cookie (F12 → Application → Cookies)
  - Nhập cookie vào phần mềm
  - Chọn phương pháp "Browser Automation"

Ưu điểm:
  - Không cần Facebook App
  - Không bị hạn chế API rate limit

Nhược điểm:
  - Chậm hơn API
  - Có thể gặp checkpoint/captcha
  - Cookie cần làm mới thường xuyên

════════════════════════════════════════════════════════════════════

CÂU HỎI THƯỜNG GẶP

Q: Token bị hết hạn liên tục, phải làm sao?
A:
  - Token thông thường chỉ tồn tại 1-2 giờ
  - Dùng Long-lived Token (60 ngày) theo Phương pháp 2
  - Hoặc tự động làm mới token trong phần mềm (nếu được tích hợp)

Q: Lỗi "This authorization code has been used" khi OAuth?
A:
  - Code OAuth chỉ dùng được 1 lần
  - Thử lại OAuth flow từ đầu
  - Kiểm tra Redirect URI khớp với cấu hình App

Q: Lỗi "Invalid OAuth access token" khi đăng bài?
A:
  - Token đã hết hạn
  - Lấy token mới hoặc làm mới token
  - Kiểm tra quyền pages_manage_posts

Q: Lỗi "User request limit reached" khi đăng nhiều bài?
A:
  - Facebook giới hạn số lượng post/giờ
  - Dùng nhiều tài khoản/trang để phân tán
  - Đặt giãn cách giữa các bài đăng

Q: Có thể đăng lên nhiều trang cùng lúc?
A:
  - Có, thêm từng trang vào phần mềm
  - Mỗi trang cần token riêng
  - Gán bài cho trang tương ứng

Q: Phải dùng Business Manager không?
A:
  - Không bắt buộc cho cá nhân
  - Nếu dùng cho doanh nghiệp: Nên dùng Business Manager
  - Business Manager cho phép quản lý nhiều trang, ad accounts

════════════════════════════════════════════════════════════════════

HỖ TRỢ

Nếu gặp vấn đề:
  1. Kiểm tra lại từng bước
  2. Xem log lỗi trong tab "Nhật ký"
  3. Kiểm tra token còn hạn và có đủ quyền
  4. Thử phương pháp khác nếu hiện tại không hoạt động
  5. Liên hệ hỗ trợ với thông tin chi tiết

════════════════════════════════════════════════════════════════════"""

# Load vi.json
with open('app/locales/vi.json', 'r', encoding='utf-8') as f:
    data = json.load(f)

# Update guides
data['youtube_manager']['account_guide_detail'] = youtube_guide
data['facebook_manager']['account_guide_detail'] = facebook_guide

# Save
with open('app/locales/vi.json', 'w', encoding='utf-8', newline='\n') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print("Updated YouTube and Facebook guide texts")
