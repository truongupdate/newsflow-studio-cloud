# -*- coding: utf-8 -*-
import codecs
import os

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

# Comprehensive Vietnamese character mappings
# Format: (wrong_encoding, correct_utf8)
replacements = [
    # Common Vietnamese words that got corrupted
    ('tai ná»\x95n', 'tai nạn'),
    ('từ vong', 'tử vong'),
    ('thÄ\x91ãng vong', 'thương vong'),
    ('láº\xadt xe', 'lật xe'),
    ('cháy', 'cháy'),
    ('há»\x8fa hoá»\x93n', 'hỏa hoạn'),
    ('ná»\x95', 'nổ'),
    ('thiếu rụi', 'thiêu rụi'),
    ('lá»\x91m xá»\x99m', 'lùm xùm'),
    ('tranh cãi', 'tranh cãi'),
    ('á»\x93n à o', 'ồn ào'),
    ('phát', 'phát'),
    ('bóc phát', 'bóc phốt'),
    ('công nghá»\x87', 'công nghệ'),
    ('ứng dụng', 'ứng dụng'),
    ('bóng Ä\x91á', 'bóng đá'),
    ('vô Ä\x91á»\x8bch', 'vô địch'),
    ('tuyá»\x83n', 'tuyển'),
    ('chứng khoán', 'chứng khoán'),
    ('giá và ng', 'giá vàng'),
    ('tá»· giá', 'tỷ giá'),
    ('lợi nhuáº\xadn', 'lợi nhuận'),
    ('chính phá»§', 'chính phủ'),
    ('quá»\x91c há»\x99i', 'quốc hội'),
    ('thá»§ tưá»\x9bng', 'thủ tướng'),
    ('bá»\x99 trưá»\x9fng', 'bộ trưởng'),
    ('chá»§ tá»\x8bch', 'chủ tịch'),
    ('nghá»\x8b quyết', 'nghị quyết'),
    ('chính sách', 'chính sách'),
    ('quá»\x91c tá»\x81', 'quốc tế'),
    ('thá»\x81 giá»\x9bi', 'thế giới'),
    ('Mỹ', 'Mỹ'),
    ('trung quá»\x91c', 'trung quốc'),
    ('luáº\xadt', 'luật'),
    ('tòa án', 'tòa án'),
    ('khá»\x9fi tá»\x91', 'khởi tố'),
    ('bắt giữ', 'bắt giữ'),
    ('phạm tá»\x99i', 'phạm tội'),
    ('vi phạm', 'vi phạm'),
    ('công an', 'công an'),
    ('giáo dục', 'giáo dục'),
    ('há»\x8dc sinh', 'học sinh'),
    ('sinh viên', 'sinh viên'),
    ('tuyá»\x83n sinh', 'tuyển sinh'),
    ('Ä\x91ại há»\x8dc', 'đại học'),
    ('Ä\x91iá»\x83m thi', 'điểm thi'),
    
    # Single character mappings - be careful with order
    ('Ä\x91ã', 'đã'),
    ('Ä\x91ược', 'được'),
    ('Ä\x91á»\x83', 'để'),
    ('Ä\x91Ä\x83ng', 'đăng'),
    ('Ä\x91ó', 'đó'),
    ('Ä\x91á»\x8dc', 'đọc'),
    ('Ä\x91ặt', 'đặt'),
    ('cần', 'cần'),
    ('hoặc', 'hoặc'),
    ('cấu', 'cấu'),
    ('hình', 'hình'),
    ('từ', 'từ'),
    ('hết', 'hết'),
    ('hạn', 'hạn'),
    ('và ', 'và'),
    ('thiếu', 'thiếu'),
    ('là m', 'làm'),
    ('má»\x9bi', 'mới'),
    ('nhập', 'nhập'),
    ('lại', 'lại'),
    ('thông', 'thông'),
    ('kênh', 'kênh'),
    ('có', 'có'),
    ('trá»\x8f', 'trỏ'),
    ('tá»\x9bi', 'tới'),
    ('khá»\x9bp', 'khớp'),
    ('tà i', 'tài'),
    ('khoản', 'khoản'),
    ('lưu', 'lưu'),
    ('lấy', 'lấy'),
    ('rằng', 'rằng'),
    ('tìm', 'tìm'),
    ('thấy', 'thấy'),
    ('Há»\x97', 'Hỗ'),
    ('trợ', 'trợ'),
    ('úp', 'úp'),
    ('xác', 'xác'),
    ('CÃ i', 'Cài'),
]

fixed_count = 0
for filepath in files_to_fix:
    if not os.path.exists(filepath):
        print(f'Skip (not found): {filepath}')
        continue
        
    try:
        # Read as binary first
        with open(filepath, 'rb') as f:
            raw_content = f.read()
        
        # Try to decode as latin-1 (which can read any byte sequence)
        try:
            content = raw_content.decode('utf-8')
        except:
            content = raw_content.decode('latin-1')
        
        original_content = content
        
        # Apply all replacements
        for old_bytes, new_str in replacements:
            if isinstance(old_bytes, bytes):
                # If it's bytes, decode it first
                old_str = old_bytes.decode('latin-1') if isinstance(old_bytes, bytes) else old_bytes
            else:
                old_str = old_bytes
            content = content.replace(old_str, new_str)
        
        # Only write if changes were made
        if content != original_content:
            with codecs.open(filepath, 'w', encoding='utf-8') as f:
                f.write(content)
            print(f'Fixed: {filepath}')
            fixed_count += 1
        else:
            print(f'No changes: {filepath}')
            
    except Exception as e:
        print(f'Error: {filepath}: {e}')

print(f'\nTotal files fixed: {fixed_count}/{len(files_to_fix)}')
