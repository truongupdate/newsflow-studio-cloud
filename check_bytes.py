# -*- coding: utf-8 -*-

# First, let's check what the actual bytes are in the file
files = [
    'app_newsflow_legacy/services/viral_scoring_service.py',
]

for filepath in files:
    print(f'\n=== {filepath} ===')
    with open(filepath, 'rb') as f:
        content = f.read()
    
    # Find lines with NewsCategory
    lines = content.split(b'\n')
    for i, line in enumerate(lines[:50]):
        if b'NewsCategory.ACCIDENT' in line or b'NewsCategory.FIRE' in line or b'NewsCategory.TECH' in line:
            print(f'Line {i}: {line}')
            print(f'  As latin-1: {line.decode("latin-1", errors="replace")}')
            try:
                print(f'  As utf-8: {line.decode("utf-8")}')
            except:
                print(f'  As utf-8: [decode error]')
