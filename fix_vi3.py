import json

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    vi_data = json.load(f)

# Thêm các pattern mới
new_replacements = {
    'T?i kho?n': 'Tài khoản',
    'Nh?m': 'Nhóm',
    't?o': 'tạo',
    'c?p nh?t': 'cập nhật',
    'x?a': 'xóa',
    'ch?p': 'chép',
    'toàn b�': 'toàn bộ',
    '�ã': 'đã',
    'th�': 'thể',
    'ngu�n': 'nguồn',
    'hi�n': 'hiện',
    '�ó': 'đó',
    '�ang': 'đang',
    'b�': 'bị',
    'l�i': 'lỗi',
    '�ược': 'được',
    '�ều': 'đều',
    '�ã': 'đã',
    '��ng': 'động',
    '�': 'ế',
}

def fix_values(obj):
    if isinstance(obj, dict):
        for key in obj:
            if isinstance(obj[key], str):
                for old, new in new_replacements.items():
                    obj[key] = obj[key].replace(old, new)
            elif isinstance(obj[key], (dict, list)):
                fix_values(obj[key])
    elif isinstance(obj, list):
        for i in range(len(obj)):
            if isinstance(obj[i], str):
                for old, new in new_replacements.items():
                    obj[i] = obj[i].replace(old, new)
            elif isinstance(obj[i], (dict, list)):
                fix_values(obj[i])

fix_values(vi_data)

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8') as f:
    json.dump(vi_data, f, ensure_ascii=False, indent=4)

# Đếm lỗi
count = 0
def count_errors(obj):
    global count
    if isinstance(obj, dict):
        for value in obj.values():
            if isinstance(value, str) and ('?' in value or '�' in value):
                count += 1
            elif isinstance(value, (dict, list)):
                count_errors(value)
    elif isinstance(obj, list):
        for item in obj:
            count_errors(item)

count_errors(vi_data)

with open(r'C:\Users\truon\Downloads\CV\project14_AInews\result2.txt', 'w') as f:
    f.write(f"Done! {count} errors")