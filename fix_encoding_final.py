import glob
import os

files = []
for pattern in ['app/**/*.py', 'tests/**/*.py', 'app_newsflow_legacy/**/*.py']:
    files.extend(glob.glob(pattern, recursive=True))

# Byte patterns to detect (hex values)
patterns_to_check = [
    bytes([0xe1, 0xbb]),  # Vietnamese diacritics
    bytes([0xc4, 0x91]),  # đ
    bytes([0xc3, 0xa1]),  # á
    bytes([0xc6, 0xb0]),  # ư
    bytes([0xe1, 0xba]),  # Vietnamese diacritics
]

fixed_count = 0
for fpath in files:
    if not os.path.exists(fpath):
        continue
    
    try:
        with open(fpath, 'rb') as f:
            data = f.read()
        
        # Check if file contains mojibake patterns
        has_pattern = False
        for pattern in patterns_to_check:
            if pattern in data:
                has_pattern = True
                break
        
        if not has_pattern:
            continue
        
        try:
            # Decode as UTF-8 first
            text = data.decode('utf-8')
            # Re-encode to latin-1 then decode as UTF-8 (fixes double encoding)
            fixed_text = text.encode('latin-1').decode('utf-8')
            
            # Write back
            with open(fpath, 'w', encoding='utf-8') as f:
                f.write(fixed_text)
                
            print(f'Fixed: {fpath}')
            fixed_count += 1
        except Exception as e:
            print(f'Error: {fpath} - {e}')
    except:
        pass

print(f'\nDone: {fixed_count} files fixed')
