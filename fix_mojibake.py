import glob
import os

files = []
for pattern in ['app/**/*.py', 'tests/**/*.py', 'app_newsflow_legacy/**/*.py']:
    files.extend(glob.glob(pattern, recursive=True))

fixed_count = 0
for fpath in files:
    if not os.path.exists(fpath):
        continue
    
    try:
        with open(fpath, 'rb') as f:
            data = f.read()
        
        try:
            text = data.decode('utf-8')
        except:
            continue
        
        # Check for double-encoded Vietnamese
        # Look for byte sequences that look like UTF-8 bytes rendered as latin-1
        if any(x in data for x in [b'\xe1\xbb', b'\xc4\x91', b'\xc3\xa', b'\xc6\xb0', b'\xe1\xba']):
            try:
                # Fix double encoding: encode to latin-1, decode as utf-8
                fixed_text = text.encode('latin-1').decode('utf-8')
                with open(fpath, 'w', encoding='utf-8') as f:
                    f.write(fixed_text)
                print(f'Fixed: {fpath}')
                fixed_count += 1
            except Exception as e:
                print(f'Error fixing {fpath}: {e}')
    except:
        pass

print(f'\nTotal: {fixed_count} files fixed')
