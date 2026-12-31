import json

# Đọc file
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    content = f.read()

# Các cặp thay thế - dùng literal string
replacements = {
    '??ng nh?p': 'Đăng nhập',
    'H?n m?c': 'Hạn mức',
    'ng?y': 'ngày',
    '??ng cu?i': 'Đăng cuối',
    'H??ng d?n': 'Hướng dẫn',
    'th?m': 'thêm',
    't?i kho?n': 'tài khoản',
    'Ch?n': 'Chọn',
    'Lo?i': 'Loại',
    'T?p': 'Tệp',
    'N?i dung': 'Nội dung',
    'Th?i l??ng': 'Thời lượng',
    'K?ch th??c': 'Kích thước',
    'Tr?ng th?i': 'Trạng thái',
    '???c g?n': 'được gán',
    'L?ch ??ng': 'Lịch đăng',
    'Thao t?c': 'Thao tác',
    'T?n': 'Tên',
    '?? ??ng': 'Đã đăng',
    'h?m nay': 'hôm nay',
    'Sao ch?p': 'Sao chép',
    'h??ng d?n': 'hướng dẫn',
    '??ng': 'Đóng',
    'Qu?n l?': 'Quản lý',
    'nh?m': 'nhóm',
    'Th?m': 'Thêm',
    'S?a': 'Sửa',
    'mu�n': 'muốn',
    'thay ��i': 'thay đổi',
}

# Thay thế
for old, new in replacements.items():
    count_before = content.count(old)
    content = content.replace(old, new)
    count_after = content.count(old)
    if count_before > 0:
        print(f"Replaced '{old}': {count_before} -> {count_after}")

# Lưu file
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8') as f:
    f.write(content)

print("Done!")