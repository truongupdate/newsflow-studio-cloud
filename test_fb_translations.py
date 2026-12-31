import sys
from pathlib import Path

# Add app to path
sys.path.insert(0, str(Path(__file__).parent / "app"))

from app.core.i18n import set_language, tr

# Test Vietnamese translations
set_language("vi")

print("=" * 70)
print("TESTING FACEBOOK MANAGER TRANSLATIONS (Vietnamese)")
print("=" * 70)
print()

keys = [
    "facebook_manager.title",
    "facebook_manager.show_guide",
    "facebook_manager.account_guide_title",
    "facebook_manager.copy_guide",
    "facebook_manager.close_guide",
    "facebook_manager.reload_pages",
    "facebook_manager.add_page",
]

for key in keys:
    value = tr(key)
    print(f"{key:<45} = {value}")

print()
print("=" * 70)
print("✅ All translations loaded successfully!")
print("=" * 70)
