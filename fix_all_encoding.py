# -*- coding: utf-8 -*-
import os
import codecs
import re

# List of files with encoding issues
files_to_fix = [
    'app/ui/youtube_upload_manager.py',
    'app_newsflow_legacy/services/viral_scoring_service.py',
    'app/core/renderer.py',
    'app/core/translated_segments.py',
    'app/tests/test_auto_translate_video.py',
    'app/tests/test_ai_video_factory_tabs.py',
    'app/tests/test_vietnamese_subtitle_rewriter.py',
    'app/tests/test_translated_segments_semantics.py',
    'tests/unit/test_social_native_news_engine.py',
    'tests/unit/test_settings_panel.py',
    'app/tests/test_reup_helpers.py',
    'app/tests/test_openai_compatible_translation_prompts.py',
    'app/tests/test_localization_orchestrator.py',
]

# Vietnamese character mapping
replacements = [
    ('c?n', 'cần'),
    ('ho?c', 'hoặc'),
    ('c?u', 'cấu'),
    ('h?nh', 'hình'),
    ('??', 'đã'),
    ('???c', 'được'),
    ('??c', 'được'),
    ('t?', 'từ'),
    ('h?t', 'hết'),
    ('h?n', 'hạn'),
    ('v? ', 'và '),
    ('thi?u', 'thiếu'),
    ('??', 'để'),
    ('l?m', 'làm'),
    ('m?i', 'mới'),
    ('??ng', 'đăng'),
    ('nh?p', 'nhập'),
    ('l?i', 'lại'),
    ('th?ng', 'thông'),
    ('k?nh', 'kênh'),
    ('??c', 'đọc'),
    ('c?', 'có'),
    ('tr?', 'trỏ'),
    ('t?i', 'tới'),
    ('kh?p', 'khớp'),
    ('t?i', 'tài'),
    ('kho?n', 'khoản'),
    ('l?u', 'lưu'),
    ('??t', 'đặt'),
    ('l?y', 'lấy'),
    ('r?ng', 'rằng'),
    ('t?m', 'tìm'),
    ('th?y', 'thấy'),
    ('H?', 'Hỗ'),
    ('tr?', 'trợ'),
    ('?p', 'úp'),
    ('x?c', 'xác'),
    ('C?i', 'Cài'),
    ('th?', 'thể'),
    ('gi?', 'giá'),
    ('b?', 'bộ'),
    ('qu?c', 'quốc'),
    ('t?', 'tố'),
    ('n?', 'nổ'),
    ('?n', 'ồn'),
    ('?o', 'ào'),
    ('ph?t', 'phát'),
    ('b?c', 'bóc'),
    ('c?ng', 'công'),
    ('ngh?', 'nghệ'),
    ('?ng', 'ứng'),
    ('d?ng', 'dụng'),
    ('b?ng', 'bóng'),
    ('??', 'đá'),
    ('v?', 'vô'),
    ('??ch', 'địch'),
    ('tuy?n', 'tuyển'),
    ('ch?ng', 'chứng'),
    ('lu?t', 'luật'),
    ('t?a', 'tòa'),
    ('kh?i', 'khởi'),
    ('b?t', 'bắt'),
    ('gi?', 'giữ'),
    ('ph?m', 'phạm'),
    ('t?i', 'tội'),
    ('vi', 'vi'),
    ('c?ng', 'công'),
    ('gi?o', 'giáo'),
    ('h?c', 'học'),
    ('??i', 'đại'),
    ('?i?m', 'điểm'),
    ('tai n?n', 'tai nạn'),
    ('t? vong', 'tử vong'),
    ('th??ng', 'thương'),
    ('l?t', 'lật'),
    ('ch?y', 'cháy'),
    ('h?a', 'hỏa'),
    ('ho?n', 'hoạn'),
    ('r?i', 'rụi'),
    ('x?m', 'ộm'),
    ('tranh', 'tranh'),
    ('c?i', 'cãi'),
]

fixed_count = 0
for filepath in files_to_fix:
    try:
        # Read file
        with codecs.open(filepath, 'r', encoding='utf-8') as f:
            content = f.read()
        
        original_content = content
        
        # Apply replacements
        for old, new in replacements:
            content = content.replace(old, new)
        
        # Only write if changes were made
        if content != original_content:
            with codecs.open(filepath, 'w', encoding='utf-8') as f:
                f.write(content)
            fixed_count += 1
            print(f'Fixed: {filepath}')
    except Exception as e:
        print(f'Error processing {filepath}: {e}')

print(f'\nTotal files fixed: {fixed_count}')
