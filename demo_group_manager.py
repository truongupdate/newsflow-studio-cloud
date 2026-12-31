"""
Demo script to test group management UI components.
Run this to see how the group manager looks and works.
"""
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton, QVBoxLayout, QWidget

from app.ui.group_manager_components import show_group_manager


# Sample data for testing
SAMPLE_YOUTUBE_CHANNELS = {
    "UC123": "Kênh Game Thủ",
    "UC456": "Kênh Review Phim",
    "UC789": "Kênh Nấu Ăn",
    "UC012": "Kênh Du Lịch",
    "UC345": "Kênh Công Nghệ",
}

SAMPLE_FACEBOOK_PAGES = {
    "page_1": "Trang Tin Tức",
    "page_2": "Trang Giải Trí",
    "page_3": "Trang Thể Thao",
    "page_4": "Trang Kinh Doanh",
    "page_5": "Trang Ẩm Thực",
}

# Sample groups
youtube_groups = {
    "Giải Trí": ["UC123", "UC456"],
    "Lifestyle": ["UC789", "UC012"],
}

facebook_groups = {
    "Tin Tức": ["page_1", "page_4"],
    "Giải Trí": ["page_2", "page_5"],
}


class GroupManagerDemo(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Demo Quản Lý Nhóm")
        self.setMinimumWidth(400)
        self.setMinimumHeight(300)

        # Initialize data
        self.youtube_groups = youtube_groups.copy()
        self.facebook_groups = facebook_groups.copy()

        self.init_ui()

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)

        # YouTube Manager Button
        yt_btn = QPushButton("Mở Quản Lý Nhóm YouTube")
        yt_btn.clicked.connect(self.show_youtube_groups)
        yt_btn.setMinimumHeight(60)
        yt_btn.setStyleSheet("font-size: 14px; font-weight: bold;")
        layout.addWidget(yt_btn)

        # Facebook Manager Button
        fb_btn = QPushButton("Mở Quản Lý Nhóm Facebook")
        fb_btn.clicked.connect(self.show_facebook_groups)
        fb_btn.setMinimumHeight(60)
        fb_btn.setStyleSheet("font-size: 14px; font-weight: bold;")
        layout.addWidget(fb_btn)

        layout.addStretch()

    def show_youtube_groups(self):
        dialog = show_group_manager(
            parent=self,
            namespace="youtube_manager",
            get_groups_callback=lambda: self.youtube_groups,
            get_items_callback=lambda: SAMPLE_YOUTUBE_CHANNELS,
            save_groups_callback=self.save_youtube_groups,
        )
        dialog.exec()
        print(f"\n=== YouTube Groups ===")
        for name, items in self.youtube_groups.items():
            print(f"{name}: {items}")

    def show_facebook_groups(self):
        dialog = show_group_manager(
            parent=self,
            namespace="facebook_manager",
            get_groups_callback=lambda: self.facebook_groups,
            get_items_callback=lambda: SAMPLE_FACEBOOK_PAGES,
            save_groups_callback=self.save_facebook_groups,
        )
        dialog.exec()
        print(f"\n=== Facebook Groups ===")
        for name, items in self.facebook_groups.items():
            print(f"{name}: {items}")

    def save_youtube_groups(self, groups):
        self.youtube_groups = groups
        print(f"✅ YouTube groups saved!")

    def save_facebook_groups(self, groups):
        self.facebook_groups = groups
        print(f"✅ Facebook groups saved!")


def main():
    app = QApplication(sys.argv)
    
    print("=" * 60)
    print("🎯 DEMO GIAO DIỆN QUẢN LÝ NHÓM")
    print("=" * 60)
    print("\nClick vào các nút để mở dialog quản lý nhóm:")
    print("  1. Quản Lý Nhóm YouTube - Quản lý nhóm cho các kênh YouTube")
    print("  2. Quản Lý Nhóm Facebook - Quản lý nhóm cho các trang Facebook")
    print("\nTính năng:")
    print("  ✅ Thêm nhóm mới")
    print("  ✅ Sửa nhóm (thêm/bớt kênh/trang)")
    print("  ✅ Xóa nhóm")
    print("  ✅ Hiển thị số lượng items trong nhóm")
    print("=" * 60)
    
    window = GroupManagerDemo()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
