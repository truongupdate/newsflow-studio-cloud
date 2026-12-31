# NewsFlow Studio Cloud — Hệ thống chạy 24/7 Miễn Phí (Tắt Máy PC Vẫn Tự Tạo & Đăng FB / YT / TikTok)

> **Lưu ý nền tảng 2026:** Hugging Face Docker Spaces (`cpu-basic`) hiện yêu cầu gói trả phí PRO ($9/tháng), còn Hugging Face **Static Spaces + Private Datasets** và **GitHub Actions (4 vCPU · 16 GB RAM)** hoàn toàn **0đ, không cần thẻ**.

## Kiến trúc đã triển khai thực tế
1. **Web Dashboard trực tuyến 24/7 (0đ, không bao giờ ngủ):**
   - Link mở trực tiếp trên điện thoại / PC: **https://tronglamytb-newsflow-studio.static.hf.space** (hoặc trang Space: **https://huggingface.co/spaces/tronglamytb/newsflow-studio**).
   - Mã nguồn giao diện không chứa bất kỳ khóa hay token nào; khóa chỉ lưu cục bộ trong `localStorage` của trình duyệt bạn dùng.
2. **Động cơ Render & Đăng bài tự động 24/7 (4 vCPU · 16 GB RAM · 0đ KHÔNG GIỚI HẠN PHÚT):**
   - Repo mã nguồn sạch (0 secret/token trong Git, 100% token & dữ liệu khóa trong GitHub Encrypted Secrets + HF Private Dataset): `truongupdate/newsflow-studio-cloud` (`.github/workflows/cloud_autopublish.yml` + `cloud_worker.py`).
   - Tự chạy định kỳ mỗi **2 giờ (`cron: 0 */2 * * *`)** ngay cả khi tắt máy PC hoàn toàn, đồng thời nhận lệnh bấm tay tức thì từ Web Dashboard.
   - Tích hợp sẵn **FFmpeg**, **NGHI-TTS Ban Mai Offline (-14 LUFS)** và **Playwright Headless Chromium** để đăng TikTok trên Linux.
3. **Kho lưu trữ riêng tư (0đ, Private):**
   - Hugging Face Private Dataset: `tronglamytb/newsflow-cloud-assets` (lưu `voice/banmai.onnx`, `state/cloud_state.tar.gz`, `state/radar.json`, `state/social_status.json`, và toàn bộ video `videos/*.mp4`).

## Cách sử dụng từ điện thoại hoặc máy bất kỳ
1. Mở **https://tronglamytb-newsflow-studio.hf.space** → bấm **⚙ Khóa Cloud** → nhập:
   - **Hugging Face Token** (`hf_...`)
   - **GitHub Token** (tạo tại https://github.com/settings/tokens với quyền `repo` + `workflow` để bấm kích hoạt từ xa)
2. Vào tab **Kết nối FB / YT / TikTok**:
   - **TikTok:** 5 tài khoản từ máy PC đã được đồng bộ sẵn sang Private Dataset.
   - **Facebook:** Dán User Access Token (để trống Page ID) → bấm **Đồng bộ Facebook lên Cloud** (tự kéo toàn bộ Page).
   - **YouTube:** Dán JSON OAuth YouTube mới (hoặc đăng nhập 1-click ở máy local rồi chạy `scripts\sync_cloud_assets.py`).
3. Vào tab **Tổng quan 24/7** hoặc **Radar & Tạo Video** → bấm **Chạy 1 đợt ngay** hoặc **Tạo Video Cloud** để tạo & đăng tự động ngay trên máy chủ 16GB RAM.

## Đồng bộ lại từ máy PC lên Cloud sau khi chỉnh sửa
```powershell
$env:HF_TOKEN="hf_..."
.venv\Scripts\python scripts\sync_cloud_assets.py
.venv\Scripts\python scripts\deploy_github_cloud.py
```
