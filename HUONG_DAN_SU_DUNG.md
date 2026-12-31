# Hướng Dẫn Sử Dụng ReviewPhim Studio

## 1. Chuẩn Bị Môi Trường

1. Cài Python 3.11 trở lên.
2. Cài ffmpeg và ffprobe.
3. Mở PowerShell tại thư mục dự án.
4. Tạo môi trường ảo và cài thư viện:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

5. Chạy ứng dụng:

```powershell
python -m app.main
```

## 2. Kiểm Tra Hệ Thống

1. Mở tab `Cấu hình`.
2. Kiểm tra đường dẫn `ffmpeg`, `ffprobe`, thư mục xuất và thư mục cache.
3. Bấm `Chạy tự kiểm tra`.
4. Nếu mục nào báo `không`, hãy cài dependency còn thiếu hoặc sửa lại đường dẫn.

## 3. Tạo Và Lưu Dự Án

1. Vào tab `Dự án`.
2. Bấm `Tạo dự án mới`.
3. Sau khi nhập video hoặc sửa dữ liệu, bấm `Lưu` hoặc `Lưu thành`.
4. Ứng dụng cũng tự động lưu vào `app/storage/projects`.

## 4. Nhập Video

1. Vào tab `Nhập video`.
2. Bấm `Chọn file trong máy` hoặc kéo thả video vào cửa sổ.
3. Sau khi nhập xong, khung `Thông tin video` sẽ hiển thị đường dẫn, thời lượng, độ phân giải, FPS, luồng âm thanh và luồng phụ đề.
4. Có thể bấm `Tạo ảnh thu nhỏ timeline` để tạo ảnh xem trước cho timeline trong thư mục cache.

Lưu ý: bộ nhập URL hiện được tách riêng và chưa bật mặc định. Chỉ dùng URL cho nguồn mà bạn có quyền tải và xử lý.

## 5. Xem Trước Video

1. Dùng nút `Phát`, `Tạm dừng`, `Dừng` để điều khiển video.
2. Kéo thanh seek để di chuyển thời gian.
3. Bấm `Đặt điểm vào` và `Đặt điểm ra` để đánh dấu đoạn cần xem.
4. Bật `Lặp đoạn vào/ra` để lặp đoạn đã đánh dấu.
5. Bấm `Chụp khung hình` để lưu frame hiện tại vào thư mục cache.

## 6. Tạo Và Sửa Phụ Đề

1. Vào tab `Phụ đề / Nhận diện lời nói`.
2. Chọn model ASR. `tiny` nhanh nhất, `base` cân bằng tốc độ/độ chính xác, `small` chính xác hơn nhưng chậm hơn nhiều trên CPU.
3. Chọn `Ngôn ngữ nguồn`. Với video tiếng Trung, chọn `Tiếng Trung` để bỏ qua bước dò ngôn ngữ.
4. Bấm `Chạy nhận diện lời nói trên máy` để tạo phụ đề bằng faster-whisper.
5. Nếu cần dừng, bấm `Dừng nhận diện`. Việc dừng có thể chậm vài giây nếu model đang nạp hoặc đang xử lý một đoạn dài.
6. Hoặc bấm `Nhập SRT/ASS` để dùng phụ đề có sẵn.
7. Sửa trực tiếp trong bảng phụ đề ở giữa màn hình.
8. Bấm `Đè phụ đề đã dịch lên chữ cũ` để tạo file ASS có nền che chữ phụ đề cũ và tự bật `Gắn cứng phụ đề vào video`.
9. Dùng `Lùi thời gian -500 ms` hoặc `Tăng thời gian +500 ms` để chỉnh timing nhanh.
10. Dùng `Tách tại vị trí phát` để tách dòng đang chọn theo playhead.
11. Dùng `Gộp dòng chọn với dòng kế tiếp` để gộp hai dòng liền nhau.
12. Xuất phụ đề bằng `Xuất SRT gốc` hoặc `Xuất SRT đã dịch`.

## 7. Dịch Phụ Đề

1. Vào tab `Dịch`.
2. Chọn `Bộ dịch` là `Google miễn phí (cần mạng)` nếu muốn dịch thật.
3. Chọn `Ngôn ngữ nguồn`. Với video tiếng Trung, chọn `Tiếng Trung` để tránh nhận diện nhầm.
4. Chọn ngôn ngữ đích, ví dụ `vi`.
5. Bấm `Dịch hàng loạt phụ đề`.
6. Theo dõi tiến trình ở tab `Dịch` và thanh trạng thái dưới cùng. App sẽ hiện số dòng đã dịch, phần trăm và tốc độ dòng/giây.
7. Kết quả dịch sẽ hiện trong bảng để bạn sửa tay trước khi xuất video.

Nếu chọn `Giả lập offline`, app chỉ gắn nhãn kiểm thử và giữ nguyên nội dung gốc. Chế độ này chỉ dùng khi không có mạng hoặc muốn kiểm tra quy trình.

## 8. Tạo Giọng Đọc / Lồng Tiếng

1. Vào tab `Giọng đọc`.
2. Chọn bộ TTS. `edge-tts` thường nhanh hơn và có giọng Việt tự nhiên hơn nhưng cần mạng; `pyttsx3` chạy offline nhưng chậm hơn trên Windows.
3. Chọn giọng, tốc độ và cao độ nếu bộ TTS hỗ trợ.
4. Với `edge-tts`, để tạo nhanh hơn nên đặt `Luồng TTS` khoảng `12` và `Số dòng mỗi lô` khoảng `4`. Tăng `Số dòng mỗi lô` lên `6` hoặc `8` sẽ nhanh hơn nữa nhưng giọng đọc bám thời gian từng dòng kém hơn.
5. Bật `Dùng lại cache giọng đọc` để lần sau bỏ qua các lô âm thanh đã tạo đúng nội dung và đúng giọng.
6. Bấm `Tạo âm thanh từng đoạn`.
7. Theo dõi tiến trình ở tab `Giọng đọc` và thanh trạng thái dưới cùng. App sẽ hiện số lô đã tạo, phần trăm và tốc độ lô/giây.
8. Ứng dụng tạo audio và ghép thành file lồng tiếng theo timeline phụ đề. Với phụ đề có rất nhiều dòng, app sẽ ghép theo nhiều lô nhỏ để tránh giới hạn độ dài lệnh trên Windows.
9. File lồng tiếng đã ghép sẽ được đưa vào phần `File lồng tiếng` ở tab `Âm thanh`.

## 9. Cân Chỉnh Âm Thanh

1. Vào tab `Âm thanh`.
2. Chỉnh `Âm lượng gốc`, `Âm lượng lồng tiếng`, `Âm lượng nhạc nền`.
3. Chọn file lồng tiếng hoặc nhạc nền nếu cần.
4. Nếu đã tạo giọng đọc trong tab `Giọng đọc`, bấm `Dùng file lồng tiếng đã tạo` để tự điền file lồng tiếng gần nhất và lưu làm mặc định.
5. Nếu muốn dùng một file khác làm mặc định, chọn file rồi bấm `Lưu file lồng tiếng hiện tại làm mặc định`.
6. Bấm `Chỉ dùng giọng Việt khi xuất` nếu muốn tắt tiếng Trung gốc và chỉ giữ giọng lồng tiếng Việt.
7. Chỉnh `Lệch lồng tiếng` nếu audio dub cần vào sớm hoặc muộn hơn video.
8. Bật `Chuẩn hóa âm lượng` nếu muốn ffmpeg chạy loudness normalization.

## 10. Hiệu Ứng Video

1. Vào tab `Hiệu ứng`.
2. Chọn tỷ lệ `Gốc`, `16:9`, `9:16` hoặc `1:1`.
3. Nhập crop theo dạng `w:h:x:y` nếu cần cắt khung.
4. Nhập chiều rộng/chiều cao scale nếu muốn đổi kích thước.
5. Bật `Lật ngang` nếu cần.
6. Bật `Làm mờ nền khi đổi tỷ lệ khung hình` cho video ngang/dọc.
7. Chọn file logo/watermark nếu muốn chèn vào góc dưới bên phải.
8. Bấm `Xem trước lệnh ffmpeg` để kiểm tra lệnh sẽ chạy.

## 11. Xuất Video

1. Vào tab `Xuất video`.
2. Chọn file xuất.
3. Chọn encoder.
4. Bật GPU nếu máy đã cấu hình encoder GPU.
5. Bật `Gắn cứng phụ đề vào video` nếu muốn gắn cứng phụ đề.
6. Bấm `Xuất bản xem thử` để xuất nhanh chất lượng thấp.
7. Bấm `Xuất bản cuối` để xuất chất lượng cao.
8. Theo dõi log và trạng thái ở thanh dưới cùng.
9. Có thể bấm `Hủy hàng đợi` để hủy các job chưa chạy.

## 12. Log Và File Sinh Ra

- Log theo ngày: `app/storage/logs`.
- JSON dự án: `app/storage/projects`.
- Cache ASR/TTS/frame/thumbnail: `app/storage/cache`.
- Video xuất mặc định: `outputs`.

## 13. Lưu Ý Quan Trọng

- Chỉ xử lý video mà bạn sở hữu hoặc có quyền sử dụng.
- Không dùng công cụ để né bản quyền, né kiểm duyệt hoặc reupload trái phép.
- Nhận diện lời nói, TTS và xuất video là tác vụ nặng, nên thời gian chạy phụ thuộc CPU/GPU và độ dài video.
- Nếu app báo thiếu ffmpeg, ffprobe hoặc thư viện Python, hãy vào `Cấu hình` để kiểm tra lại.
