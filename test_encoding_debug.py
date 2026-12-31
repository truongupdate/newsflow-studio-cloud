import sys
sys.path.insert(0, '.')

import json
from pathlib import Path

# Test từng bước
path = Path('app/locales/vi.json')

with path.open("r", encoding="utf-8-sig") as handle:
    data = json.load(handle)

v1 = data['facebook_manager']['acc_col_account_name']
print(f'After json.load: {repr(v1)} | bytes: {v1.encode("utf-8")}')

from app_newsflow_legacy.core.i18n import _flatten_dict
flat = _flatten_dict(data)

v2 = flat['facebook_manager.acc_col_account_name']
print(f'After _flatten_dict: {repr(v2)} | bytes: {v2.encode("utf-8")}')

test_dict = {}
test_dict['vi'] = flat

v3 = test_dict['vi']['facebook_manager.acc_col_account_name']
print(f'After dict assign: {repr(v3)} | bytes: {v3.encode("utf-8")}')

print(f'All same? {v1 is v2 and v2 is v3}')
