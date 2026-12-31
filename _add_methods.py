import sys

with open("app/ui/youtube_upload_manager_clean.py", encoding="utf-8") as f:
    lines = f.readlines()

# Find the end of the YouTubeUploadManagerWidget class (before next class or EOF)
class_end = len(lines) - 1
for i in range(len(lines) - 1, 0, -1):
    line = lines[i].strip()
    if line.startswith("class ") and "YouTubeUploadManagerWidget" not in lines[i]:
        class_end = i - 1
        break
    elif line and not line.startswith("#") and lines[i][0] not in [" ", "\t"]:
        # Found non-indented non-comment after class
        class_end = i
        break

# Methods to add
methods = """
    def _browse_oauth_tokens(self) -> None:
        \"\"\"Open file browser for OAuth tokens JSON file.\"\"\"
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("youtube_manager.select_oauth_file"),
            "",
            "JSON files (*.json);;All files (*.*)"
        )
        if path:
            self.oauth_tokens_path_edit.setText(path)
    
    def add_channel_group(self) -> None:
        \"\"\"Add a new channel group to the dropdown.\"\"\"
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self,
            tr("youtube_manager.add_group_title"),
            tr("youtube_manager.add_group_prompt")
        )
        if ok and text.strip():
            if self.channel_group_combo.findText(text.strip()) == -1:
                self.channel_group_combo.addItem(text.strip())
                self.channel_group_combo.setCurrentText(text.strip())
    
    def _add_channel_from_form(self) -> None:
        \"\"\"Add a new channel from the input form.\"\"\"
        from PySide6.QtWidgets import QMessageBox
        channel_id = self.channel_id_edit.text().strip()
        channel_name = self.channel_name_edit.text().strip()
        
        if not channel_id:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.channel_id_required")
            )
            return
        
        # Create channel config (use existing data structure)
        from app.models.youtube_channel import YouTubeChannelConfig
        new_channel = YouTubeChannelConfig(
            channel_id=channel_id,
            channel_name=channel_name or channel_id,
            group=self.channel_group_combo.currentText().strip(),
            oauth_tokens_path=self.oauth_tokens_path_edit.text().strip() or None,
            daily_limit=self.daily_limit_spin.value()
        )
        
        # Add to plan
        self.plan.channels.append(new_channel)
        self.refresh_channels_table()
        self._clear_channel_form()
        
        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            tr("youtube_manager.channel_added", name=channel_name or channel_id)
        )
    
    def _save_channel_from_form(self) -> None:
        \"\"\"Save changes to the selected channel from the form.\"\"\"
        selected = self.channel_table.selectedItems()
        if not selected:
            return
        
        row = selected[0].row()
        if row >= len(self.plan.channels):
            return
        
        channel = self.plan.channels[row]
        channel.channel_id = self.channel_id_edit.text().strip()
        channel.channel_name = self.channel_name_edit.text().strip()
        channel.group = self.channel_group_combo.currentText().strip()
        channel.oauth_tokens_path = self.oauth_tokens_path_edit.text().strip() or None
        channel.daily_limit = self.daily_limit_spin.value()
        
        self.refresh_channels_table()
        self._clear_channel_form()
        self.save_channel_button.setEnabled(False)
    
    def _clear_channel_form(self) -> None:
        \"\"\"Clear all channel input fields.\"\"\"
        self.channel_id_edit.clear()
        self.channel_name_edit.clear()
        self.channel_group_combo.setCurrentIndex(-1)
        self.oauth_tokens_path_edit.clear()
        self.daily_limit_spin.setValue(10)
        self.save_channel_button.setEnabled(False)
    
    def _on_channel_selection_changed(self) -> None:
        \"\"\"Load selected channel into the form for editing.\"\"\"
        selected = self.channel_table.selectedItems()
        if not selected:
            self._clear_channel_form()
            return
        
        row = selected[0].row()
        if row >= len(self.plan.channels):
            return
        
        channel = self.plan.channels[row]
        self.channel_id_edit.setText(channel.channel_id)
        self.channel_name_edit.setText(channel.channel_name or "")
        self.channel_group_combo.setCurrentText(channel.group or "")
        self.oauth_tokens_path_edit.setText(getattr(channel, "oauth_tokens_path", "") or "")
        self.daily_limit_spin.setValue(getattr(channel, "daily_limit", 10))
        self.save_channel_button.setEnabled(True)
    
    def _open_group_manager(self) -> None:
        \"\"\"Open dialog to manage channel groups.\"\"\"
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(
            self,
            tr("youtube_manager.info"),
            tr("youtube_manager.group_feature_coming_soon")
        )

"""

# Find last method of the class (search backwards for proper indentation)
insert_pos = class_end
for i in range(class_end, 0, -1):
    if lines[i].strip() and lines[i].startswith("    def "):
        # Found a method, go to its end
        for j in range(i+1, len(lines)):
            next_line = lines[j].strip()
            # Next method or class
            if (next_line.startswith("def ") and lines[j].startswith("    def ")) or next_line.startswith("class "):
                insert_pos = j
                break
            if j == len(lines) - 1:
                insert_pos = j + 1
                break
        break

# Insert methods
new_lines = lines[:insert_pos] + [methods] + lines[insert_pos:]

with open("app/ui/youtube_upload_manager_clean.py", "w", encoding="utf-8") as f:
    f.writelines(new_lines)

print(f"OK: Added methods at line {insert_pos}")
print(f"  Total lines: {len(lines)} -> {len(new_lines)}")
