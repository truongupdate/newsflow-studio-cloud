# -*- coding: utf-8 -*-
'''Test Facebook guide button'''
import sys
from PySide6.QtWidgets import QApplication
from app.ui.facebook_upload_manager import FacebookUploadManagerWidget

if __name__ == '__main__':
    app = QApplication(sys.argv)
    widget = FacebookUploadManagerWidget()
    widget.show()
    print('Facebook Upload Manager opened. Click "Hướng dẫn" button to test the guide.')
    sys.exit(app.exec())
