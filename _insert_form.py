import sys

# Read the clean file
with open("app/ui/youtube_upload_manager_clean.py", encoding="utf-8") as f:
    lines = f.readlines()

# Find insertion point (after setContentsMargins line in _build_channels_tab)
insert_point = None
for i, line in enumerate(lines):
    if "def _build_channels_tab(" in line:
        for j in range(i, min(i+10, len(lines))):
            if "setContentsMargins(10, 10, 10, 10)" in lines[j]:
                insert_point = j + 1
                break
        break

if insert_point is None:
    print("ERROR: Could not find insertion point")
    sys.exit(1)

# Build the input form section
form_lines = [
    "\n",
    "        # ==== Channel Input Form Section ====\n",
    "        input_card = QFrame()\n",
    '        input_card.setObjectName("Card")\n',
    "        form = QFormLayout(input_card)\n",
    "        \n",
    "        # Channel ID input\n",
    "        self.channel_id_edit = QLineEdit()\n",
    '        self.channel_id_edit.setPlaceholderText("UCxxxxxxxxxxxxxxxxxx or @handle")\n',
    "        self._channel_id_label = QLabel()\n",
    "        \n",
    "        # Channel name input\n",
    "        self.channel_name_edit = QLineEdit()\n",
    '        self.channel_name_edit.setPlaceholderText("My YouTube Channel")\n',
    "        self._channel_name_label = QLabel()\n",
    "        \n",
    "        # Group selection\n",
    "        self.channel_group_combo = QComboBox()\n",
    "        self.channel_group_combo.setEditable(True)\n",
    "        group_row = QHBoxLayout()\n",
    "        group_row.addWidget(self.channel_group_combo, 1)\n",
    "        self.add_group_button = QPushButton()\n",
    "        self.add_group_button.clicked.connect(self.add_channel_group)\n",
    "        group_row.addWidget(self.add_group_button)\n",
    "        self._group_label = QLabel()\n",
    "        \n",
    "        # OAuth tokens file\n",
    "        self.oauth_tokens_path_edit = QLineEdit()\n",
    '        self.oauth_tokens_path_edit.setPlaceholderText("client_secrets.json")\n',
    "        oauth_row = QHBoxLayout()\n",
    "        oauth_row.addWidget(self.oauth_tokens_path_edit, 1)\n",
    "        self.browse_oauth_button = QPushButton()\n",
    "        self.browse_oauth_button.clicked.connect(self._browse_oauth_tokens)\n",
    "        oauth_row.addWidget(self.browse_oauth_button)\n",
    "        self._oauth_label = QLabel()\n",
    "        \n",
    "        # Daily limit\n",
    "        self.daily_limit_spin = QSpinBox()\n",
    "        self.daily_limit_spin.setRange(0, 100)\n",
    "        self.daily_limit_spin.setValue(10)\n",
    "        self._daily_limit_label = QLabel()\n",
    "        \n",
    "        # Add rows to form\n",
    "        form.addRow(self._channel_id_label, self.channel_id_edit)\n",
    "        form.addRow(self._channel_name_label, self.channel_name_edit)\n",
    "        form.addRow(self._group_label, group_row)\n",
    "        form.addRow(self._oauth_label, oauth_row)\n",
    "        form.addRow(self._daily_limit_label, self.daily_limit_spin)\n",
    "        \n",
    "        # Action buttons\n",
    "        button_row = QHBoxLayout()\n",
    "        self.add_channel_button = QPushButton()\n",
    "        self.add_channel_button.clicked.connect(self._add_channel_from_form)\n",
    "        self.save_channel_button = QPushButton()\n",
    "        self.save_channel_button.clicked.connect(self._save_channel_from_form)\n",
    "        self.save_channel_button.setEnabled(False)\n",
    "        self.clear_form_button = QPushButton()\n",
    "        self.clear_form_button.clicked.connect(self._clear_channel_form)\n",
    "        button_row.addWidget(self.add_channel_button)\n",
    "        button_row.addWidget(self.save_channel_button)\n",
    "        button_row.addWidget(self.clear_form_button)\n",
    "        button_row.addStretch(1)\n",
    '        form.addRow("", button_row)\n',
    "        \n",
    "        layout.addWidget(input_card)\n",
    "        \n",
    "        # ==== Action Bar ====\n",
]

# Insert
new_lines = lines[:insert_point] + form_lines + lines[insert_point:]

# Write
with open("app/ui/youtube_upload_manager_clean.py", "w", encoding="utf-8") as f:
    f.writelines(new_lines)

print(f"✓ Inserted {len(form_lines)} lines at position {insert_point}")
print(f"  File size: {len(lines)} → {len(new_lines)} lines")
