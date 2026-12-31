import sys
import io

# Force UTF-8 output
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    content = f.read()

# Dictionary với tất cả các lỗi còn lại
fixes = {
    'ddịch vụ': 'dịch vụ',
    'Làm mởi': 'Làm mới',
    'Giao diến tếi': 'Giao diện tối',
    'hàng ếợi': 'hàng đợi',
}

count = 0
for old, new in fixes.items():
    if old in content:
        content = content.replace(old, new)
        count += 1

# Lưu lại
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8', newline='') as f:
    f.write(content)

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\fix_result.txt', 'w', encoding='utf-8') as f:
    f.write(f'Fixed {count} patterns\n')
