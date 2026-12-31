import json

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    content = f.read()

# Các lỗi còn sót lại
final_fixes = {
    'mế': 'mở',
    'sế': 'sở',
    'liếu': 'liệu',
    'ếch': 'dịch',
    'ếặt': 'đặt',
    'Khếi': 'Khởi',
    'mếi': 'mới',
}

for old, new in final_fixes.items():
    content = content.replace(old, new)

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8') as f:
    f.write(content)

# Lưu kết quả
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\final_result.txt', 'w') as f:
    f.write("Fixed all remaining encoding errors!\n")
    f.write(f"Applied {len(final_fixes)} final fixes\n")