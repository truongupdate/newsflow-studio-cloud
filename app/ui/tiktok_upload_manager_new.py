from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.i18n import tr
from app.core.tiktok_upload_manager import (
    AccountStatus,
    TikTokAccountConfig,
    TikTokUploadPlan,
    VideoStatus,
    JobStatus,
    VideoItem,
    ScheduleRule,
    TikTokPreflight,
    PreflightIssue,
    PreflightResult,
    UploadJob,
    VerifyBeforeUploadResult,
)
from app.ui.login_dialog import LoginDialog

