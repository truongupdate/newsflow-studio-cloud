# -*- coding: utf-8 -*-
import re

files_to_fix = [
    'app/ui/youtube_upload_manager.py',
    'app_newsflow_legacy/services/viral_scoring_service.py',
    'app/core/renderer.py',
    'app/core/translated_segments.py',
    'app/tests/test_auto_translate_video.py',
    'app/tests/test_ai_video_factory_tabs.py',
    'app/tests/test_vietnamese_subtitle_rewriter.py',
    'app/tests/test_vietnamese_subtitle_rewriter.py',
    'app/tests/test_translated_segments_semantics.py',
    'tests/unit/test_social_native_news_engine.py',
    'tests/unit/test_settings_panel.py',
    'app/tests/test_reup_helpers.py',
    'app/tests/test_openai_compatible_translation_prompts.py',
    'app/tests/test_localization_orchestrator.py',
]

# Byte-level replacements - corrupted UTF-8 to correct UTF-8
byte_replacements = [
    (b'tai n\xe1\xbb\x95n', 'tai nạn'.encode('utf-8')),
    (b't\xe1\xbb\xab vong', 'tử vong'.encode('utf-8')),
    (b'th\xc4\x91\xc3\xa3ng vong', 'thương vong'.encode('utf-8')),
    (b'l\xe1\xba\xadt xe', 'lật xe'.encode('utf-8')),
    (b'ch\xc3\xa1y', 'cháy'.encode('utf-8')),
    (b'h\xe1\xbb\x8fa ho\xe1\xbb\x93n', 'hỏa hoạn'.encode('utf-8')),
    (b'n\xe1\xbb\x95', 'nổ'.encode('utf-8')),
    (b'thi\xe1\xba\xafu r\xe1\xbb¥i', 'thiêu rụi'.encode('utf-8')),
    (b'l\xe1\xbb\x91m x\xe1\xbb\xa9m', 'lùm xùm'.encode('utf-8')),
    (b'tranh c\xc3\xa3i', 'tranh cãi'.encode('utf-8')),
    (b'\xe1\xbb\x93n \xc3\xa0o', 'ồn ào'.encode('utf-8')),
    (b'ph\xc3\xa1t', 'phát'.encode('utf-8')),
    (b'b\xc3\xb3c ph\xc3\xa1t', 'bóc phốt'.encode('utf-8')),
    (b'c\xc3\xb4ng ngh\xe1\xbb\x87', 'công nghệ'.encode('utf-8')),
    (b'\xe1\xbb\xa9ng d\xe1\xbb¥ng', 'ứng dụng'.encode('utf-8')),
    (b'b\xc3\xb3ng \xc4\x91\xc3\xa1', 'bóng đá'.encode('utf-8')),
    (b'v\xc3\xb4 \xc4\x91\xe1\xbb\x8bch', 'vô địch'.encode('utf-8')),
    (b'tuy\xe1\xbb\x83n', 'tuyển'.encode('utf-8')),
    (b'ch\xe1\xbb\xa9ng kho\xc3\xa1n', 'chứng khoán'.encode('utf-8')),
    (b'gi\xc3\xa1 v\xc3\xa0ng', 'giá vàng'.encode('utf-8')),
    (b't\xe1\xbb· gi\xc3\xa1', 'tỷ giá'.encode('utf-8')),
    (b'l\xe1\xbb£i nhu\xe1\xba\xadn', 'lợi nhuận'.encode('utf-8')),
    (b'ch\xc3\xadnh ph\xe1\xbb§', 'chính phủ'.encode('utf-8')),
    (b'qu\xe1\xbb\x91c h\xe1\xbb\x99i', 'quốc hội'.encode('utf-8')),
    (b'th\xe1\xbb§ t\xc6\xb0\xe1\xbb\x9bng', 'thủ tướng'.encode('utf-8')),
    (b'b\xe1\xbb\x99 tr\xc6\xb0\xe1\xbb\x9fng', 'bộ trưởng'.encode('utf-8')),
    (b'ch\xe1\xbb§ t\xe1\xbb\x8bch', 'chủ tịch'.encode('utf-8')),
    (b'ngh\xe1\xbb\x8b quy\xe1\xba¿t', 'nghị quyết'.encode('utf-8')),
    (b'ch\xc3\xadnh s\xc3\xa1ch', 'chính sách'.encode('utf-8')),
    (b'qu\xe1\xbb\x91c t\xe1\xbb\x81', 'quốc tế'.encode('utf-8')),
    (b'th\xe1\xbb\x81 gi\xe1\xbb\x9bi', 'thế giới'.encode('utf-8')),
    (b'M\xe1\xbb¹', 'Mỹ'.encode('utf-8')),
    (b'trung qu\xe1\xbb\x91c', 'trung quốc'.encode('utf-8')),
    (b'lu\xe1\xba\xadt', 'luật'.encode('utf-8')),
    (b't\xc3\xb2a \xc3\xa1n', 'tòa án'.encode('utf-8')),
    (b'kh\xe1\xbb\x9fi t\xe1\xbb\x91', 'khởi tố'.encode('utf-8')),
    (b'b\xe1\xba¯t gi\xe1\xbb¯', 'bắt giữ'.encode('utf-8')),
    (b'ph\xe1\xba¡m t\xe1\xbb\x99i', 'phạm tội'.encode('utf-8')),
    (b'vi ph\xe1\xba¡m', 'vi phạm'.encode('utf-8')),
    (b'c\xc3\xb4ng an', 'công an'.encode('utf-8')),
    (b'gi\xc3\xa1o d\xe1\xbb¥c', 'giáo dục'.encode('utf-8')),
    (b'h\xe1\xbb\x8dc sinh', 'học sinh'.encode('utf-8')),
    (b'sinh vi\xc3\xaan', 'sinh viên'.encode('utf-8')),
    (b'tuy\xe1\xbb\x83n sinh', 'tuyển sinh'.encode('utf-8')),
    (b'\xc4\x91\xe1\xba¡i h\xe1\xbb\x8dc', 'đại học'.encode('utf-8')),
    (b'\xc4\x91i\xe1\xbb\x83m thi', 'điểm thi'.encode('utf-8')),
    (b'\xc4\x91\xc3\xa3', 'đã'.encode('utf-8')),
    (b'\xc4\x91\xc6\xb0\xe1\xbb£c', 'được'.encode('utf-8')),
    (b'\xc4\x91\xe1\xbb\x83', 'để'.encode('utf-8')),
    (b'\xc4\x91\xc4\x83ng', 'đăng'.encode('utf-8')),
    (b'\xc4\x91\xc3\xb3', 'đó'.encode('utf-8')),
    (b'\xc4\x91\xe1\xbb\x8dc', 'đọc'.encode('utf-8')),
    (b'\xc4\x91\xe1\xba·t', 'đặt'.encode('utf-8')),
    (b'c\xe1\xba§n', 'cần'.encode('utf-8')),
    (b'ho\xe1\xba·c', 'hoặc'.encode('utf-8')),
    (b'c\xe1\xba¥u', 'cấu'.encode('utf-8')),
    (b'h\xc3\xacnh', 'hình'.encode('utf-8')),
    (b't\xe1\xbb«', 'từ'.encode('utf-8')),
    (b'h\xe1\xba¿t', 'hết'.encode('utf-8')),
    (b'h\xe1\xba¡n', 'hạn'.encode('utf-8')),
    (b'v\xc3\xa0', 'và'.encode('utf-8')),
    (b'thi\xe1\xba¿u', 'thiếu'.encode('utf-8')),
    (b'l\xc3\xa0m', 'làm'.encode('utf-8')),
    (b'm\xe1\xbb\x9bi', 'mới'.encode('utf-8')),
    (b'nh\xe1\xba\xadp', 'nhập'.encode('utf-8')),
    (b'l\xe1\xba¡i', 'lại'.encode('utf-8')),
    (b'th\xc3\xb4ng', 'thông'.encode('utf-8')),
    (b'k\xc3\xaanh', 'kênh'.encode('utf-8')),
    (b'c\xc3\xb3', 'có'.encode('utf-8')),
    (b'tr\xe1\xbb\x8f', 'trỏ'.encode('utf-8')),
    (b't\xe1\xbb\x9bi', 'tới'.encode('utf-8')),
    (b'kh\xe1\xbb\x9bp', 'khớp'.encode('utf-8')),
    (b't\xc3\xa0i', 'tài'.encode('utf-8')),
    (b'kho\xe1\xba£n', 'khoản'.encode('utf-8')),
    (b'l\xc6\xb0u', 'lưu'.encode('utf-8')),
    (b'l\xe1\xba¥y', 'lấy'.encode('utf-8')),
    (b'r\xe1\xba±ng', 'rằng'.encode('utf-8')),
    (b't\xc3\xacm', 'tìm'.encode('utf-8')),
    (b'th\xe1\xba¥y', 'thấy'.encode('utf-8')),
    (b'H\xe1\xbb\x97', 'Hỗ'.encode('utf-8')),
    (b'tr\xe1\xbb£', 'trợ'.encode('utf-8')),
    (b'\xc3\xbap', 'úp'.encode('utf-8')),
    (b'x\xc3\xa1c', 'xác'.encode('utf-8')),
    (b'C\xc3\xa0i', 'Cài'.encode('utf-8')),
    (b'th\xe1\xbb\x83', 'thể'.encode('utf-8')),
]

fixed_count = 0
for filepath in files_to_fix:
    try:
        # Read as binary
        with open(filepath, 'rb') as f:
            content = f.read()
        
        original_content = content
        
        # Apply byte replacements
        for old_bytes, new_bytes in byte_replacements:
            content = content.replace(old_bytes, new_bytes)
        
        # Only write if changes were made
        if content != original_content:
            with open(filepath, 'wb') as f:
                f.write(content)
            print(f'Fixed: {filepath}')
            fixed_count += 1
        else:
            print(f'No changes: {filepath}')
            
    except Exception as e:
        print(f'Error {filepath}: {e}')

print(f'\nTotal files fixed: {fixed_count}/{len(files_to_fix)}')
