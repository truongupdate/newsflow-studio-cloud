import json

# Đọc file JSON và parse
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    vi_data = json.load(f)

# Các cặp thay thế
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
    'X?a': 'Xóa',
    'G?n': 'Gán',
    'v?o': 'vào',
    'B?': 'Bỏ',
    'kh?i': 'khỏi',
    'T?t c?': 'Tất cả',
    'Ch?a c?': 'Chưa có',
    'Nh?p': 'Nhập',
    't?n': 'tên',
    '??': 'để',
    'v?o': 'vào',
    'mu�n': 'muốn',
    'thay ��i': 'thay đổi',
}

# Đệ quy thay thế
def fix_values(obj):
    if isinstance(obj, dict):
        for key in obj:
            if isinstance(obj[key], str):
                for old, new in replacements.items():
                    obj[key] = obj[key].replace(old, new)
            elif isinstance(obj[key], (dict, list)):
                fix_values(obj[key])
    elif isinstance(obj, list):
        for i in range(len(obj)):
            if isinstance(obj[i], str):
                for old, new in replacements.items():
                    obj[i] = obj[i].replace(old, new)
            elif isinstance(obj[i], (dict, list)):
                fix_values(obj[i])

fix_values(vi_data)

# Lưu file
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8') as f:
    json.dump(vi_data, f, ensure_ascii=False, indent=4)

# Đếm lỗi còn lại
count = 0
def count_errors(obj):
    global count
    if isinstance(obj, dict):
        for value in obj.values():
            if isinstance(value, str) and '?' in value:
                count += 1
            elif isinstance(value, (dict, list)):
                count_errors(value)
    elif isinstance(obj, list):
        for item in obj:
            count_errors(item)

count_errors(vi_data)

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\result.txt', 'w') as f:
    f.write(f"Done! {count} errors remaining")