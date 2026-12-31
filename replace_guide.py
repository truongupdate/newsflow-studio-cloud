# -*- coding: utf-8 -*-
import codecs

# Read original file
with codecs.open("app/ui/youtube_upload_manager.py", "r", "utf-8") as f:
    content = f.read()

# Find start and end markers
start_marker = 'YOUTUBE_ACCOUNT_SETUP_GUIDE = """'
end_marker_line = '"""' + '\n\nVIDEO_COLUMN_KEYS'

start_idx = content.find(start_marker)
if start_idx == -1:
    print("ERROR: Could not find start marker")
    exit(1)

# Find the closing """ after the start
temp_idx = content.find('"""', start_idx + len(start_marker))
if temp_idx == -1:
    print("ERROR: Could not find end marker")
    exit(1)

end_idx = temp_idx + 3  # Include the """

print(f"Found content from {start_idx} to {end_idx}")
print(f"Will replace {end_idx - start_idx} characters")

# Prepare the replacement content
new_guide = r'''YOUTUBE_ACCOUNT_SETUP_GUIDE = """HƯỚNG DẪN KẾT NỐI KÊNH YOUTUBE VÀO PHẦN MỀM ĐỂ ĐĂNG VIDEO

════════════════════════════════════════════════════════════════════════════════

LÀM THEO CÁC BƯỚC NÀY BẠN SẼ KẾT NỐI KÊNH YOUTUBE VÀO PHẦN MỀM VÀ ĐĂNG VIDEO TỰ ĐỘNG.

Mục tiêu chính:
 1. Tạo một "OAuth Client" trong Google Cloud Console để phần mềm được đăng video.
 2. Bật YouTube Data API v3 cho project bạn vừa tạo.
 3. Kết nối kênh YouTube vào phần mềm bằng nút "Kết nối kênh YouTube".
 4. Kiểm tra kênh trước khi tạo hàng đợi đăng video.

════════════════════════════════════════════════════════════════════════════════
GIẢI THÍCH CÁC KHÁI NIỆM (dành cho người chưa biết gì)
════════════════════════════════════════════════════════════════════════════════

- Google Cloud Console: Là trang web quản lý dịch vụ Google cho lập trình viên (miễn phí).
  Link: https://console.cloud.google.com/

- Project (dự án): Là một "thư mục" trong Google Cloud để chứa OAuth Client, API, v.v.
  Một tài khoản Google có thể tạo nhiều project. Bạn sẽ tạo một project riêng cho phần mềm đăng video.

- YouTube Data API v3: Là API chính thức của YouTube cho phép đọc và đăng video.
  Nếu không bật API này, phần mềm sẽ không đăng video được.

- OAuth Client ID: Là "chìa khóa" mà Google cấp để phần mềm có quyền đăng video thay bạn.
  Bạn sẽ tạo một OAuth Client type "Desktop app" hoặc "Web application".

- Client ID và Client secret: Là hai mã Google cấp sau khi bạn tạo OAuth Client.
  Bạn sẽ copy hai mã này và dán vào phần mềm hoặc file .env.

- Scope (phạm vi quyền): Là các quyền cụ thể mà phần mềm cần.
  Phần mềm cần 2 scope:
   - https://www.googleapis.com/auth/youtube.upload
   - https://www.googleapis.com/auth/youtube.readonly
  Nếu thiếu scope upload, phần mềm sẽ không đăng video được.
  Nếu thiếu scope readonly, phần mềm sẽ không đọc được tên kênh.

- Test users (người dùng thử nghiệm): Là danh sách email được phép dùng app khi app đang ở chế độ Testing.
  Nếu bạn không thêm email vào Test users, Google sẽ chặn đăng nhập với lỗi "Access blocked".

- Token (mã xác thực): Là mã bí mật mà Google cấp sau khi bạn đăng nhập thành công.
  Phần mềm lưu token và dùng nó để đăng video thay bạn, KHÔNG CẦN MẬT KHẨU YOUTUBE.

════════════════════════════════════════════════════════════════════════════════
BẠN CẦN CHUẨN BỊ
════════════════════════════════════════════════════════════════════════════════

- Một tài khoản Google có kênh YouTube (kênh đích mà bạn muốn đăng video).
- Trình duyệt đã đăng nhập đúng email Google đó.
- Nếu app Google Cloud đang ở chế độ Testing, email này phải nằm trong Test users (xem BƯỚC 4).

════════════════════════════════════════════════════════════════════════════════
BƯỚC 1 - TẠO HOẶC CHỌN GOOGLE CLOUD PROJECT
════════════════════════════════════════════════════════════════════════════════

1. Mở trang Google Cloud Console:
   https://console.cloud.google.com/

2. Đăng nhập bằng tài khoản Google của bạn.

3. Ở thanh trên cùng, bấm vào tên project (hoặc nút "Select a project").
   (Nếu chưa có project, nút này sẽ hiện "Select a project")

4. Chọn project đang dùng, hoặc bấm "New Project" để tạo project mới.
   (Khuyến khích tạo project riêng cho phần mềm đăng video YouTube)

5. Đặt tên dễ nhớ, ví dụ: "youtube-upload-tool" hoặc "NewsFlow YouTube".

6. Ghi nhớ project này, vì OAuth Client và YouTube Data API v3 phải nằm trong cùng project.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 2 - BẬT YOUTUBE DATA API v3
════════════════════════════════════════════════════════════════════════════════

1. Trong Google Cloud Console, vào "APIs & Services" (menu bên trái).

2. Chọn "Library".

3. Tìm kiếm "YouTube Data API v3".

4. Bấm vào kết quả đầu tiên, sau đó bấm "Enable".

5. Chờ vài giây để API được bật.

LƯU Ý QUAN TRỌNG:
Nếu chưa bật API này, đăng nhập OAuth có thể thành công nhưng upload/check kênh sẽ lỗi 403.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 3 - CẤU HÌNH OAUTH CONSENT SCREEN
════════════════════════════════════════════════════════════════════════════════

1. Vào "APIs & Services" → "OAuth consent screen".
   (Hoặc vào Google Auth Platform nếu giao diện mới)

2. Chọn "User type" là "External" nếu đây là tool cá nhân/thử nghiệm.
   (Chọn External vì Internal chỉ dành cho tổ chức Google Workspace)

3. Điền các thông tin bắt buộc:
   - App name: Tên app bạn muốn, ví dụ "NewsFlow YouTube Uploader"
   - User support email: Email của bạn
   - Developer contact email: Email của bạn

4. Vào phần "Scopes" (hoặc "Data Access" → "Scopes").

5. Bấm "Add or Remove Scopes".

6. Tìm và chọn 2 scope sau:
   - https://www.googleapis.com/auth/youtube.upload
   - https://www.googleapis.com/auth/youtube.readonly

7. Bấm "Save and Continue" cho đến hết các bước.

LƯU Ý:
Nếu bạn quên thêm scope upload, phần mềm sẽ không đăng video được.
Nếu quên thêm scope readonly, phần mềm sẽ không đọc được tên kênh.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 4 - THÊM TEST USERS (nếu app đang ở chế độ Testing)
════════════════════════════════════════════════════════════════════════════════

Nếu Google báo lỗi:
  "Access blocked"
  "Error 403: access_denied"
  "This app has not been verified yet"
thì bạn cần thêm email đăng nhập vào Test users:

1. Vào "OAuth consent screen" (hoặc Google Auth Platform).

2. Mở phần "Test users" (hoặc "Audience").

3. Bấm "Add users".

4. Nhập đúng email Google có kênh YouTube mà bạn muốn đăng video.

5. Bấm "Save".

6. Đóng tab OAuth lỗi cũ, quay lại phần mềm và bấm kết nối lại.

LƯU Ý:
Nếu bạn đã publish app (app status = "In production"), bạn KHÔNG CẦN thêm Test users.
Nhưng publish app cần xác minh từ Google (mất vài ngày), nên thử nghiệm nên để Testing.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 5 - TẠO OAUTH CLIENT ID
════════════════════════════════════════════════════════════════════════════════

CÁCH DỄ NHẤT: Tạo OAuth Client loại "Desktop app".

1. Vào "APIs & Services" → "Credentials".

2. Bấm "Create credentials" → "OAuth client ID".

3. Chọn "Application type" là "Desktop app".

4. Đặt tên, ví dụ: "NewsFlow YouTube Desktop".

5. Bấm "Create".

6. Popup hiện ra, bấm "Download JSON" hoặc copy hai mã:
   - Client ID (dạng: xxx.apps.googleusercontent.com)
   - Client secret (dạng: GOCSPX-xxx)

NẾU Google Cloud không cho dùng Desktop app và bạn dùng "Web application":

1. Tạo OAuth Client type "Web application".

2. Trong "Authorized redirect URIs", thêm chính xác địa chỉ này:
   http://127.0.0.1:8765/callback

3. Bấm "Save".

4. Copy Client ID và Client secret giống như Desktop app.

LƯU Ý:
Nếu sau này bạn đổi port (biến SOCIAL_OAUTH_PORT trong .env), redirect URI trong Google Cloud cũng phải đổi theo.
Ví dụ port đổi thành 9000 thì redirect URI phải là http://127.0.0.1:9000/callback

════════════════════════════════════════════════════════════════════════════════
BƯỚC 6 - NHẬP CLIENT ID VÀ CLIENT SECRET VÀO PHẦN MỀM
════════════════════════════════════════════════════════════════════════════════

Có 2 cách:

CÁCH A - Nhập trong popup của app (dễ nhất cho người mới):

1. Mở tab "Quản lý YouTube" trong phần mềm.
2. Bấm nút "Kết nối kênh YouTube" (hoặc "Thêm kênh YouTube").
3. Trong popup tài khoản, tab YouTube, nhập:
   YOUTUBE_CLIENT_ID = <Client ID vừa copy>
   YOUTUBE_CLIENT_SECRET = <Client secret vừa copy>
4. Bấm "Lưu cấu hình OAuth".
5. Bấm "Đăng nhập" hoặc "Kết nối".

CÁCH B - Nhập trong file .env (dành cho người quen code):

1. Mở file .env ở thư mục gốc của project.
2. Thêm các dòng này (hoặc sửa nếu đã có):
   YOUTUBE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   YOUTUBE_CLIENT_SECRET=your-client-secret
   SOCIAL_OAUTH_PORT=8765
   SOCIAL_OAUTH_TIMEOUT=600
3. Lưu file, mở lại app nếu cần.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 7 - ĐĂNG NHẬP OAUTH TRÊN TRÌNH DUYỆT
════════════════════════════════════════════════════════════════════════════════

1. Sau khi bấm "Đăng nhập" hoặc "Kết nối", trình duyệt sẽ mở trang Google.

2. Chọn đúng email có kênh YouTube (email đã thêm vào Test users ở BƯỚC 4).

3. Nếu Google hiện cảnh báo "This app hasn't been verified", bấm "Continue" nếu bạn tin đây là app của mình.
   (Đây là cảnh báo bình thường vì app đang Testing, không phải virus)

4. Đồng ý các quyền YouTube (upload và readonly).

5. Trình duyệt sẽ quay về địa chỉ localhost dạng:
   http://127.0.0.1:8765/callback

6. Quay lại app. Kênh YouTube sẽ được lưu vào danh sách.

LƯU Ý:
- Đừng đóng tab callback ngay, đợi phần mềm nhận mã xác thực rồi mới đóng.
- Nếu không nhận được mã, xem phần "Lỗi thường gặp" bên dưới.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 8 - KIỂM TRA TÀI KHOẢN TRƯỚC KHI ĐĂNG
════════════════════════════════════════════════════════════════════════════════

1. Trong popup tài khoản, bấm "Kiểm tra tài khoản".

2. Kết quả đúng phải có:
   - Tên kênh YouTube thật (không phải "Unknown").
   - Channel ID (dạng UC... hoặc @...).
   - Trạng thái "Đã kết nối" hoặc "Connected".
   - Quyền đăng bài "OK" hoặc "can_post: true".

3. Nếu bị thiếu youtube.upload hoặc youtube.readonly:
   - Quay lại OAuth consent screen (BƯỚC 3).
   - Thêm scope bị thiếu.
   - Đăng nhập lại.

════════════════════════════════════════════════════════════════════════════════
BƯỚC 9 - ĐĂNG VIDEO
════════════════════════════════════════════════════════════════════════════════

1. Quay lại tab "Quản lý YouTube".

2. Bấm "Tải lại kênh" nếu chưa thấy kênh trong danh sách.

3. Chọn video cần đăng (hoặc chọn thư mục chứa video).

4. Gán video vào kênh YouTube thật (bấm nút "Set Channel" hoặc kéo thả vào cột Assigned Channel).

5. Điền tiêu đề, mô tả, thẻ, category, privacy.

6. Bấm "Tạo hàng đợi" hoặc "Start".

7. Upload thật sẽ đi qua YouTube Data API v3, KHÔNG DÙNG COOKIE, KHÔNG DÙNG MẬT KHẨU YOUTUBE.

════════════════════════════════════════════════════════════════════════════════
LỖI THƯỜNG GẶP VÀ CÁCH SỬA
════════════════════════════════════════════════════════════════════════════════

- redirect_uri_mismatch:
  Kiểm tra Google Cloud → OAuth Client → Authorized redirect URIs.
  Phải có http://127.0.0.1:8765/callback nếu dùng Web application.

- Access blocked / access_denied:
  Thêm email vào Test users (BƯỚC 4) hoặc publish/verify app trên Google Cloud.

- Không nhận được OAuth code:
  Đóng tab callback cũ, quay lại app và bấm "Đăng nhập" hoặc "Kết nối" lại.
  Kiểm tra port 8765 có bị ứng dụng khác chiếm không (có thể dùng port khác).

- Thiếu quyền youtube.upload:
  Thêm scope https://www.googleapis.com/auth/youtube.upload vào OAuth consent screen (BƯỚC 3),
  sau đó đăng nhập lại để cấp quyền mới.

- Token hết hạn:
  Bấm "Làm mới token". Nếu vẫn lỗi, xóa tài khoản trong app và kết nối lại.

- Upload lỗi quota:
  YouTube Data API có giới hạn quota mỗi ngày.
  Hãy đợi quota reset (0h UTC), đổi sang project Google Cloud khác, hoặc xin tăng quota.

════════════════════════════════════════════════════════════════════════════════
BẢO MẬT
════════════════════════════════════════════════════════════════════════════════

- KHÔNG NHẬP MẬT KHẨU YOUTUBE VÀO APP. App chỉ cần OAuth token, không cần mật khẩu.
- KHÔNG COPY COOKIE TRÌNH DUYỆT. Cookie không dùng được cho YouTube Data API.
- KHÔNG COMMIT .env, token, client secret lên Git.
- CHỈ ĐĂNG VIDEO BẠN SỞ HỮU HOẶC CÓ QUYỀN SỬ DỤNG.

════════════════════════════════════════════════════════════════════════════════
KẾT THÚC HƯỚNG DẪN
════════════════════════════════════════════════════════════════════════════════
"""'''

# Replace
new_content = content[:start_idx] + new_guide + content[end_idx:]

# Write back
with codecs.open("app/ui/youtube_upload_manager.py", "w", "utf-8") as f:
    f.write(new_content)

print("✓ Successfully replaced YouTube guide with Vietnamese version")
print(f"  Old content: {end_idx - start_idx} chars")
print(f"  New content: {len(new_guide)} chars")
