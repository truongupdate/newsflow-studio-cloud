# -*- coding: utf-8 -*-
import codecs

# Read the file
with codecs.open('app/core/accounts/youtube_account.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find and replace the problematic section
new_lines = []
i = 0
while i < len(lines):
    line = lines[i]
    
    # Replace the ValueError section
    if 'raise ValueError(' in line and i + 2 < len(lines):
        new_lines.append('            raise ValueError(\n')
        new_lines.append('                "YouTube cần YOUTUBE_CLIENT_ID/YOUTUBE_CLIENT_SECRET hoặc cấu hình OAuth trong popup.\\n"\n')
        new_lines.append('                "Vui lòng thiết lập thông tin xác thực trong phần Cài đặt."\n')
        new_lines.append('            )\n')
        # Skip the old lines
        while i < len(lines) and ')' not in lines[i]:
            i += 1
        i += 1
        continue
    
    # Replace other problematic messages
    if 'Không nhận được OAuth code' in line:
        line = line.replace('Không nhận được OAuth code từ YouTube.', 'Không nhận được mã xác thực OAuth từ YouTube.')
    
    if 'YouTube token hết hạn' in line:
        line = line.replace(
            'YouTube token hết hạn và thiếu refresh_token/client OAuth để làm mới.',
            'YouTube token hết hạn và thiếu refresh_token/client OAuth để làm mới.\\nVui lòng đăng nhập lại.'
        )
    
    if 'Không đọc được channel YouTube' in line:
        line = line.replace(
            'Không đọc được channel YouTube. Hãy kiểm tra scope youtube.readonly hoặc đăng nhập lại.',
            'Không thể lấy thông tin kênh YouTube. Vui lòng kiểm tra quyền truy cập.'
        )
    
    new_lines.append(line)
    i += 1

# Write back
with codecs.open('app/core/accounts/youtube_account.py', 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

with open('fix_result.txt', 'w', encoding='utf-8') as f:
    f.write('Đã sửa thành công các thông báo lỗi trong youtube_account.py\n')

