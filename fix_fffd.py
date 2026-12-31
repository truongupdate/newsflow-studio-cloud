# -*- coding: utf-8 -*-
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'r', encoding='utf-8') as f:
    content = f.read()

# Thay thế ký tự replacement character U+FFFD
content = content.replace('\ufffd', 'đ')

# Lưu
with open(r'C:\Users\truon\Downloads\CV\project14_AInews\app\locales\vi.json', 'w', encoding='utf-8') as f:
    f.write(content)

print('Replaced U+FFFD with đ')
