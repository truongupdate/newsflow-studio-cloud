import json
import sys

# Load English
with open("app/locales/en.json", encoding="utf-8") as f:
    en_data = json.load(f)

# Add new keys
new_keys = {
    "channel_id": "Channel ID",
    "channel_name": "Channel Name",
    "group": "Group",
    "oauth_tokens": "OAuth Tokens File",
    "daily_limit": "Daily Upload Limit",
    "save_channel": "Save Changes",
    "clear_form": "Clear Form",
    "add_group": "Add Group",
    "browse": "Browse",
    "manage_groups": "Manage Groups",
    "select_oauth_file": "Select OAuth Tokens File",
    "add_group_title": "Add New Group",
    "add_group_prompt": "Enter group name:",
    "channel_id_required": "Please enter a Channel ID",
    "channel_added": "Channel '{name}' added successfully",
    "group_feature_coming_soon": "Group management feature is coming soon"
}

# Update youtube_manager section
if "youtube_manager" not in en_data:
    en_data["youtube_manager"] = {}

en_data["youtube_manager"].update(new_keys)

# Save
with open("app/locales/en.json", "w", encoding="utf-8") as f:
    json.dump(en_data, f, indent=2, ensure_ascii=False)

print(f"OK: Added {len(new_keys)} new keys to en.json")

# Now Vietnamese
with open("app/locales/vi.json", encoding="utf-8") as f:
    vi_data = json.load(f)

vi_keys = {
    "channel_id": "ID kênh",
    "channel_name": "Tên kênh",
    "group": "Nhóm",
    "oauth_tokens": "File OAuth Tokens",
    "daily_limit": "Giới hạn tải lên/ngày",
    "save_channel": "Lưu thay đổi",
    "clear_form": "Xóa form",
    "add_group": "Thêm nhóm",
    "browse": "Chọn file",
    "manage_groups": "Quản lý nhóm",
    "select_oauth_file": "Chọn file OAuth Tokens",
    "add_group_title": "Thêm nhóm mới",
    "add_group_prompt": "Nhập tên nhóm:",
    "channel_id_required": "Vui lòng nhập ID kênh",
    "channel_added": "Đã thêm kênh '{name}' thành công",
    "group_feature_coming_soon": "Tính năng quản lý nhóm sẽ có sớm"
}

if "youtube_manager" not in vi_data:
    vi_data["youtube_manager"] = {}

vi_data["youtube_manager"].update(vi_keys)

with open("app/locales/vi.json", "w", encoding="utf-8") as f:
    json.dump(vi_data, f, indent=2, ensure_ascii=False)

print(f"OK: Added {len(vi_keys)} new keys to vi.json")
