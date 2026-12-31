"""Quick test for AutoPublishSettingsDialog."""
import sys
from PySide6.QtWidgets import QApplication
from app_newsflow_legacy.ui.dialogs.auto_publish_settings_dialog import AutoPublishSettingsDialog

if __name__ == "__main__":
    app = QApplication(sys.argv)
    
    dialog = AutoPublishSettingsDialog()
    if dialog.exec():
        settings = dialog.get_settings()
        print("Settings saved:")
        for key, value in settings.items():
            print(f"  {key}: {value}")
    else:
        print("Dialog cancelled")
    
    sys.exit(0)
