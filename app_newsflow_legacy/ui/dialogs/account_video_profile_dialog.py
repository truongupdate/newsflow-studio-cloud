"""Per-account video branding editor."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


class AccountVideoProfileDialog(QDialog):
    """Edit JSON-safe branding overrides for one publishing account."""

    def __init__(self, account_label: str, profile: dict[str, Any] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Cài đặt video - {account_label}")
        self.resize(620, 700)
        self._profile = dict(profile or {})

        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        form_host = QVBoxLayout(host)

        identity = QGroupBox("Nhận diện kênh")
        identity_form = QFormLayout(identity)
        self.enabled = QCheckBox("Bật tùy chỉnh riêng cho tài khoản này")
        self.channel_name = QLineEdit()
        self.brand_label = QLineEdit()
        self.primary_color = QLineEdit()
        self.subtitle_color = QLineEdit()
        self.banner_color = QLineEdit()
        identity_form.addRow(self.enabled)
        identity_form.addRow("Tên kênh:", self.channel_name)
        identity_form.addRow("Nhãn hiển thị:", self.brand_label)
        identity_form.addRow("Màu chủ đạo (#RRGGBB):", self.primary_color)
        identity_form.addRow("Màu phụ đề (#RRGGBB):", self.subtitle_color)
        identity_form.addRow("Màu thanh tiêu đề (#RRGGBB):", self.banner_color)
        form_host.addWidget(identity)

        typography = QGroupBox("Chữ và cảnh mở đầu")
        typography_form = QFormLayout(typography)
        self.font_family = QLineEdit()
        self.font_size = QSpinBox()
        self.font_size.setRange(10, 96)
        self.outline_enabled = QCheckBox("Viền chữ")
        self.shadow_enabled = QCheckBox("Đổ bóng")
        self.transition = QComboBox()
        self.transition.addItem("Mờ dần", "fade")
        self.transition.addItem("Trượt", "slide")
        self.transition.addItem("Không hiệu ứng", "none")
        self.opening_enabled = QCheckBox("Bật cảnh mở đầu đọc tiêu đề")
        self.opening_style = QComboBox()
        self.opening_style.addItem("Logo góc", "brand_bug")
        self.opening_style.addItem("Dải thương hiệu", "compact_brand_strip")
        self.opening_style.addItem("Gói tin tức", "news_graphic_package")
        self.source_bar_enabled = QCheckBox("Bật thanh nguồn/kênh")
        self.date_badge_enabled = QCheckBox("Bật nhãn ngày")
        typography_form.addRow("Font:", self.font_family)
        typography_form.addRow("Cỡ chữ:", self.font_size)
        typography_form.addRow(self.outline_enabled)
        typography_form.addRow(self.shadow_enabled)
        typography_form.addRow("Chuyển cảnh:", self.transition)
        typography_form.addRow(self.opening_enabled)
        typography_form.addRow("Kiểu mở đầu:", self.opening_style)
        typography_form.addRow(self.source_bar_enabled)
        typography_form.addRow(self.date_badge_enabled)
        form_host.addWidget(typography)

        media = QGroupBox("Video tùy chỉnh (không bắt buộc)")
        media_form = QFormLayout(media)
        self.intro_enabled = QCheckBox("Bật intro")
        self.intro_path = QLineEdit()
        self.outro_enabled = QCheckBox("Bật outro")
        self.outro_path = QLineEdit()
        self.broll_enabled = QCheckBox("Bật thư viện B-roll")
        self.broll_paths = QLineEdit()
        self.watermark_enabled = QCheckBox("Bật logo/watermark")
        self.watermark_path = QLineEdit()
        media_form.addRow(self.intro_enabled, self._path_row(self.intro_path, "Chọn intro"))
        media_form.addRow(self.outro_enabled, self._path_row(self.outro_path, "Chọn outro"))
        media_form.addRow(self.broll_enabled, self.broll_paths)
        self.broll_paths.setPlaceholderText("Nhiều file, phân cách bằng dấu ;")
        media_form.addRow(self.watermark_enabled, self._path_row(self.watermark_path, "Chọn logo"))
        form_host.addWidget(media)
        form_host.addStretch(1)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.set_profile(self._profile)

    def _path_row(self, edit: QLineEdit, title: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        button = QPushButton(title)
        button.clicked.connect(lambda: self._choose_file(edit))
        layout.addWidget(edit, 1)
        layout.addWidget(button)
        return row

    @staticmethod
    def _choose_file(edit: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(None, "Chọn file video/ảnh")
        if path:
            edit.setText(path)

    def set_profile(self, profile: dict[str, Any]) -> None:
        self.enabled.setChecked(bool(profile.get("enabled", False)))
        self.channel_name.setText(str(profile.get("channel_name") or ""))
        self.brand_label.setText(str(profile.get("brand_label") or ""))
        self.primary_color.setText(str(profile.get("primary_color") or ""))
        self.subtitle_color.setText(str(profile.get("subtitle_color") or ""))
        self.banner_color.setText(str(profile.get("banner_color") or ""))
        self.font_family.setText(str(profile.get("font_family") or ""))
        self.font_size.setValue(int(profile.get("font_size") or 30))
        self.outline_enabled.setChecked(bool(profile.get("outline_enabled", True)))
        self.shadow_enabled.setChecked(bool(profile.get("shadow_enabled", True)))
        self.opening_enabled.setChecked(bool(profile.get("opening_enabled", True)))
        opening_idx = self.opening_style.findData(profile.get("opening_style", "brand_bug"))
        self.opening_style.setCurrentIndex(opening_idx if opening_idx >= 0 else 0)
        self.source_bar_enabled.setChecked(bool(profile.get("source_bar_enabled", True)))
        self.date_badge_enabled.setChecked(bool(profile.get("date_badge_enabled", True)))
        idx = self.transition.findData(profile.get("transition", "fade"))
        self.transition.setCurrentIndex(idx if idx >= 0 else 0)
        self.intro_enabled.setChecked(bool(profile.get("intro_enabled", False)))
        self.intro_path.setText(str(profile.get("intro_path") or ""))
        self.outro_enabled.setChecked(bool(profile.get("outro_enabled", False)))
        self.outro_path.setText(str(profile.get("outro_path") or ""))
        self.broll_enabled.setChecked(bool(profile.get("broll_enabled", False)))
        self.broll_paths.setText(";".join(str(p) for p in profile.get("broll_paths", []) or []))
        self.watermark_enabled.setChecked(bool(profile.get("watermark_enabled", False)))
        self.watermark_path.setText(str(profile.get("watermark_path") or ""))

    def get_profile(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled.isChecked(),
            "channel_name": self.channel_name.text().strip(),
            "brand_label": self.brand_label.text().strip(),
            "primary_color": self.primary_color.text().strip(),
            "subtitle_color": self.subtitle_color.text().strip(),
            "banner_color": self.banner_color.text().strip(),
            "font_family": self.font_family.text().strip(),
            "font_size": self.font_size.value(),
            "outline_enabled": self.outline_enabled.isChecked(),
            "shadow_enabled": self.shadow_enabled.isChecked(),
            "opening_enabled": self.opening_enabled.isChecked(),
            "opening_style": self.opening_style.currentData() or "brand_bug",
            "source_bar_enabled": self.source_bar_enabled.isChecked(),
            "date_badge_enabled": self.date_badge_enabled.isChecked(),
            "transition": self.transition.currentData() or "fade",
            "intro_enabled": self.intro_enabled.isChecked(),
            "intro_path": self.intro_path.text().strip(),
            "outro_enabled": self.outro_enabled.isChecked(),
            "outro_path": self.outro_path.text().strip(),
            "broll_enabled": self.broll_enabled.isChecked(),
            "broll_paths": [p.strip() for p in self.broll_paths.text().split(";") if p.strip()],
            "watermark_enabled": self.watermark_enabled.isChecked(),
            "watermark_path": self.watermark_path.text().strip(),
        }
