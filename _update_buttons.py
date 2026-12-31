import sys
import re

with open("app/ui/youtube_upload_manager_clean.py", encoding="utf-8") as f:
    lines = f.readlines()

# Find and replace the controls section
modified = False
for i, line in enumerate(lines):
    # Find the _add_sample_channel_button line and remove it + its connect + its addWidget
    if "_add_sample_channel_button = QPushButton" in line:
        # Mark for deletion
        lines[i] = "# REMOVED: " + lines[i]
        # Check next few lines
        for j in range(i+1, min(i+5, len(lines))):
            if "_add_sample_channel_button.clicked.connect" in lines[j]:
                lines[j] = "# REMOVED: " + lines[j]
            elif "addWidget(self._add_sample_channel_button)" in lines[j]:
                lines[j] = "# REMOVED: " + lines[j]
        modified = True
    
    # Add manage_groups button after account_guide
    if "_account_guide_button.clicked.connect(self.show_youtube_account_guide)" in line:
        # Insert after this line
        insert_lines = [
            "        self._manage_groups_button = QPushButton(tr(\"youtube_manager.manage_groups\"))\n",
            "        self._manage_groups_button.clicked.connect(self._open_group_manager)\n"
        ]
        lines[i+1:i+1] = insert_lines
        modified = True
    
    # Add manage_groups widget after account_guide widget
    if "addWidget(self._account_guide_button)" in line and "_manage_groups" not in line:
        # Check if not already added
        if i+1 < len(lines) and "_manage_groups" not in lines[i+1]:
            lines[i+1:i+1] = ["        controls.addWidget(self._manage_groups_button)\n"]
            modified = True

# Add table selection connection
for i, line in enumerate(lines):
    if "layout.addWidget(self.channel_table, 1)" in line:
        # Add connection after this
        if i+1 < len(lines) and "itemSelectionChanged" not in lines[i+1]:
            lines[i+1:i+1] = [
                "        \n",
                "        # Connect table selection to form\n",
                "        self.channel_table.itemSelectionChanged.connect(self._on_channel_selection_changed)\n",
                "        \n"
            ]
            modified = True
        break

if not modified:
    print("WARNING: Could not find lines to modify")

with open("app/ui/youtube_upload_manager_clean.py", "w", encoding="utf-8") as f:
    f.writelines(lines)

print("OK: Updated button bar and table connections")
