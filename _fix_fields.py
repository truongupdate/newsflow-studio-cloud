import sys
import re

with open("app/ui/youtube_upload_manager.py", encoding="utf-8") as f:
    content = f.read()

# Fix imports: app.models.youtube_channel -> app.core.youtube_upload_manager (already correct)
# Fix field names:
# - channel_name -> title
# - daily_limit -> daily_post_limit

# In _add_channel_from_form
content = re.sub(
    r'channel_name = self\.channel_name_edit\.text\(\)\.strip\(\)',
    'title = self.channel_name_edit.text().strip()',
    content
)
content = re.sub(
    r'channel_name=channel_name or channel_id,',
    'title=title or channel_id,',
    content
)
content = re.sub(
    r'daily_limit=self\.daily_limit_spin\.value\(\)',
    'daily_post_limit=self.daily_limit_spin.value()',
    content
)
content = re.sub(
    r'from app\.models\.youtube_channel import YouTubeChannelConfig',
    '# Channel config already imported at top',
    content
)
content = re.sub(
    r'name=channel_name or channel_id',
    'name=title or channel_id',
    content
)

# In _save_channel_from_form
content = re.sub(
    r'channel\.channel_name = self\.channel_name_edit',
    'channel.title = self.channel_name_edit',
    content
)
content = re.sub(
    r'channel\.daily_limit = self\.daily_limit_spin',
    'channel.daily_post_limit = self.daily_limit_spin',
    content
)

# In _on_channel_selection_changed
content = re.sub(
    r'self\.channel_name_edit\.setText\(channel\.channel_name or ""\)',
    'self.channel_name_edit.setText(channel.title or "")',
    content
)
content = re.sub(
    r'getattr\(channel, "daily_limit", 10\)',
    'getattr(channel, "daily_post_limit", 10)',
    content
)

with open("app/ui/youtube_upload_manager.py", "w", encoding="utf-8") as f:
    f.write(content)

print("OK: Fixed field names in youtube_upload_manager.py")
