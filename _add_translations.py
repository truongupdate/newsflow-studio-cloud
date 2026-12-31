import sys

with open("app/ui/youtube_upload_manager_clean.py", encoding="utf-8") as f:
    lines = f.readlines()

# Find the line after tab titles (around line 322: "if index < self.tabs.count():")
insert_pos = None
for i, line in enumerate(lines):
    if "if index < self.tabs.count():" in line:
        # Find the end of this block (next blank line or new comment)
        for j in range(i+1, min(i+10, len(lines))):
            if lines[j].strip() == "" or lines[j].strip().startswith("#"):
                insert_pos = j + 1
                break
        break

if insert_pos is None:
    print("ERROR: Could not find insertion point in retranslate_ui")
    sys.exit(1)

translation_code = """        # Channel form labels
        if hasattr(self, "_channel_id_label"):
            self._channel_id_label.setText(tr("youtube_manager.channel_id"))
            self._channel_name_label.setText(tr("youtube_manager.channel_name"))
            self._group_label.setText(tr("youtube_manager.group"))
            self._oauth_label.setText(tr("youtube_manager.oauth_tokens"))
            self._daily_limit_label.setText(tr("youtube_manager.daily_limit"))
        if hasattr(self, "add_channel_button"):
            self.add_channel_button.setText(tr("youtube_manager.add_channel"))
            self.save_channel_button.setText(tr("youtube_manager.save_channel"))
            self.clear_form_button.setText(tr("youtube_manager.clear_form"))
            self.add_group_button.setText(tr("youtube_manager.add_group"))
            self.browse_oauth_button.setText(tr("youtube_manager.browse"))

"""

new_lines = lines[:insert_pos] + [translation_code] + lines[insert_pos:]

with open("app/ui/youtube_upload_manager_clean.py", "w", encoding="utf-8") as f:
    f.writelines(new_lines)

print(f"OK: Added translations at line {insert_pos}")
