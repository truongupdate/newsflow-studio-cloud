# -*- coding: utf-8 -*-
import codecs

# Read one of the problematic files to see the actual encoding
with open('app_newsflow_legacy/services/viral_scoring_service.py', 'rb') as f:
    raw = f.read()

# Try different decodings
print('=== UTF-8 ===')
try:
    text = raw.decode('utf-8')
    lines = text.split('\n')
    for i, line in enumerate(lines):
        if 'NewsCategory.ACCIDENT' in line or 'NewsCategory.FIRE' in line:
            print(f'{i}: {line[:200]}')
except Exception as e:
    print(f'Error: {e}')

print('\n=== LATIN-1 ===')
try:
    text = raw.decode('latin-1')
    lines = text.split('\n')
    for i, line in enumerate(lines):
        if 'NewsCategory.ACCIDENT' in line or 'NewsCategory.FIRE' in line:
            print(f'{i}: {repr(line[:200])}')
except Exception as e:
    print(f'Error: {e}')
