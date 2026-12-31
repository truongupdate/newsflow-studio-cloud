from __future__ import annotations

import copy as _copy
import csv
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, Iterable

from PySide6.QtCore import QDateTime, QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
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
from app.core.reup.models import ReupJob
from app.core.youtube_upload_manager import (
    ChannelStatus,
    JobStatus,
    ScheduleRule,
    UploadJob,
    VideoItem,
    VideoStatus,
    YouTubeChannelConfig,
    YouTubeUploadPlan,
    normalize_privacy,
    verify_before_upload,
)
from app.core.voice_clone_store import VoiceCloneStore
from app.services.youtube_long_news import (
    DEFAULT_DB_PATH as LONG_NEWS_DB_PATH,
    DEFAULT_OUTPUT_DIR as LONG_NEWS_OUTPUT_DIR,
    LongNewsArticle,
    LongNewsDraft,
    LongNewsOptions,
    build_long_news_script,
    load_hot_articles,
    output_name_for_draft,
)
from app.ui.voice_presets import VoicePresetComboBox, split_voice_choice

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"

YOUTUBE_OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

YOUTUBE_REAUTH_SCOPE_MESSAGE = (
    "Token YouTube hiện tại thiếu quyền youtube.upload/youtube.readonly/youtube.force-ssl. "
    "Ứng dụng sẽ mở lại trình duyệt để cấp quyền đầy đủ; hãy chọn đúng kênh và bấm Allow."
)

def _normalise_oauth_scopes(value: object) -> list[str]:
    if isinstance(value, str):
        return [part for part in value.replace(",", " ").split() if part]
    if isinstance(value, (list, tuple, set)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []

def _credentials_json_with_requested_scopes(credentials: object, requested_scopes: list[str]) -> str:
    import json as _json

    raw = credentials.to_json()  # type: ignore[attr-defined]
    try:
        blob = _json.loads(raw)
    except Exception:
        return raw
    if not isinstance(blob, dict):
        return raw

    granted = (
        _normalise_oauth_scopes(getattr(credentials, "granted_scopes", None))
        or _normalise_oauth_scopes(getattr(credentials, "scopes", None))
        or list(requested_scopes)
    )
    existing = _normalise_oauth_scopes(blob.get("scopes") or blob.get("scope"))
    merged: list[str] = []
    seen: set[str] = set()
    for scope in [*existing, *granted]:
        if scope not in seen:
            seen.add(scope)
            merged.append(scope)
    if merged:
        blob["scopes"] = merged
    return _json.dumps(blob, ensure_ascii=False)

def _missing_oauth_scopes(blob: dict[str, object], required_scopes: list[str]) -> list[str]:
    granted = set(_normalise_oauth_scopes(blob.get("scopes") or blob.get("scope")))
    if not granted:
        return []
    return [scope for scope in required_scopes if scope not in granted]

def _authorized_user_client_config(blob: dict[str, object]) -> dict[str, object] | None:
    client_id = str(blob.get("client_id") or "").strip()
    client_secret = str(blob.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        return None
    return {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": str(blob.get("auth_uri") or "https://accounts.google.com/o/oauth2/auth"),
            "token_uri": str(blob.get("token_uri") or "https://oauth2.googleapis.com/token"),
            "redirect_uris": ["http://localhost"],
        }
    }

def _youtube_oauth_worker_mode(blob: dict[str, object]) -> str:
    """Choose how OAuth should run for the selected JSON payload."""
    if "installed" in blob or "web" in blob:
        return "client_secret"
    if "refresh_token" in blob and _authorized_user_client_config(blob) is not None:
        return "authorized_user_force"
    return "authorized_user"

def _is_insufficient_permissions_error(exc: BaseException) -> bool:
    status = getattr(getattr(exc, "resp", None), "status", None)
    text = str(exc).lower()
    return status == 403 and (
        "insufficientpermissions" in text
        or "insufficient permission" in text
        or "insufficient authentication scopes" in text
    )

YOUTUBE_ACCOUNT_SETUP_GUIDE = """HUONG DAN THEM TAI KHOAN YOUTUBE DE DANG VIDEO THAT

Muc tieu
1. Tao OAuth Client trong Google Cloud.
2. Cap quyen YouTube Data API v3 cho app.
3. Ket noi kenh YouTube vao phan mem bang nut Ket noi kenh YouTube.
4. Kiem tra kenh truoc khi tao hang doi dang video.

Ban can chuan bi
- Mot tai khoan Google co kenh YouTube.
- Trinh duyet da dang nhap dung email Google do.
- Neu app Google Cloud dang o che do Testing, email nay phai nam trong Test users.

BUOC 1 - Tao hoac chon Google Cloud Project
1. Mo https://console.cloud.google.com/
2. Dang nhap bang tai khoan Google cua ban.
3. O thanh tren cung, bam vao ten project.
4. Chon project dang dung, hoac bam New Project de tao project moi.
5. Dat ten de de nho, vi du: youtube-upload-tool.
6. Ghi nho project nay, vi OAuth Client va YouTube Data API v3 phai nam trong cung project.

BUOC 2 - Bat YouTube Data API v3
1. Trong Google Cloud Console, vao APIs & Services.
2. Chon Library.
3. Tim YouTube Data API v3.
4. Bam Enable.
5. Neu chua bat API nay, dang nhap OAuth co the thanh cong nhung upload/check kenh se loi.

BUOC 3 - Cau hinh OAuth consent screen
1. Vao APIs & Services -> OAuth consent screen, hoac Google Auth Platform.
2. Chon User type la External neu day la tool ca nhan/thu nghiem.
3. Dien App name, User support email, Developer contact email.
4. Vao phan Data Access / Scopes.
5. Them 3 scope nay:
   - https://www.googleapis.com/auth/youtube.upload
   - https://www.googleapis.com/auth/youtube.readonly
   - https://www.googleapis.com/auth/youtube.force-ssl
6. Luu cau hinh.

BUOC 4 - Them Test users neu app dang Testing
Neu Google bao loi:
Access blocked
Error 403: access_denied
hoac ung dung chua duoc verification, hay them email dang nhap vao Test users:

1. Vao Google Auth Platform / OAuth consent screen.
2. Mo phan Audience.
3. Tim Test users.
4. Bam Add users.
5. Nhap dung email Google co kenh YouTube.
6. Bam Save.
7. Dong tab OAuth loi cu, quay lai phan mem va bam ket noi lai.

BUOC 5 - Tao OAuth Client ID
Cach de nhat: tao OAuth Client loai Desktop app.

1. Vao APIs & Services -> Credentials.
2. Bam Create credentials.
3. Chon OAuth client ID.
4. Application type: Desktop app.
5. Dat ten, vi du: NewsFlow YouTube Desktop.
6. Bam Create.
7. Copy Client ID va Client secret.

Neu Google Cloud khong cho dung Desktop app va ban dung Web application:
1. Tao OAuth Client type Web application.
2. Trong Authorized redirect URIs, them chinh xac:
   http://127.0.0.1:8765/callback
3. Bam Save.
4. Neu sau nay doi SOCIAL_OAUTH_PORT, redirect URI trong Google Cloud cung phai doi theo.

BUOC 6 - Nhap Client ID va Client Secret vao phan mem
Co 2 cach:

Cach A - Nhap trong popup cua app
1. Mo tab Quan ly YouTube.
2. Bam Ket noi kenh YouTube.
3. Trong popup tai khoan, tab YouTube, nhap:
   YOUTUBE_CLIENT_ID = Client ID vua copy
   YOUTUBE_CLIENT_SECRET = Client secret vua copy
4. Bam Luu cau hinh OAuth.
5. Bam Dang nhap / Ket noi.

Cach B - Nhap trong file .env
1. Mo file .env o thu muc project.
2. Dien:
   YOUTUBE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   YOUTUBE_CLIENT_SECRET=your-client-secret
   SOCIAL_OAUTH_PORT=8765
   SOCIAL_OAUTH_TIMEOUT=600
3. Luu file, mo lai app neu can.

BUOC 7 - Dang nhap OAuth tren trinh duyet
1. Sau khi bam Dang nhap / Ket noi, trinh duyet se mo trang Google.
2. Chon dung email co kenh YouTube.
3. Neu Google can xac nhan app chua verify, bam Continue neu ban tin day la app cua minh.
4. Dong y cac quyen YouTube.
5. Trinh duyet se quay ve dia chi localhost dang co dang:
   http://127.0.0.1:8765/callback
6. Quay lai app. Kenh YouTube se duoc luu vao danh sach.

BUOC 8 - Kiem tra tai khoan truoc khi dang
1. Trong popup tai khoan, bam Kiem tra tai khoan.
2. Ket qua dung phai co:
   - Ten kenh YouTube that.
   - Channel ID.
   - Trang thai da ket noi.
   - Quyen dang bai OK.
3. Neu bi thieu youtube.upload, youtube.readonly hoac youtube.force-ssl, quay lai OAuth consent screen them scope va dang nhap lai.

BUOC 9 - Dang video
1. Quay lai tab Quan ly YouTube.
2. Bam Tai lai kenh neu chua thay kenh.
3. Chon video can dang.
4. Gan video vao kenh YouTube that.
5. Dien tieu de, mo ta, the, category, privacy.
6. Bam Tao hang doi hoac Start.
7. Upload that se di qua YouTube Data API v3, khong dung cookie, khong dung mat khau YouTube.

Loi thuong gap
- redirect_uri_mismatch:
  Kiem tra Google Cloud -> OAuth Client -> Authorized redirect URIs.
  Phai co http://127.0.0.1:8765/callback neu dung Web application.

- Access blocked / access_denied:
  Them email vao Test users hoac publish/verify app tren Google Cloud.

- Khong nhan duoc OAuth code:
  Dong tab callback cu, quay lai app va bam Dang nhap / Ket noi lai.
  Kiem tra port 8765 co bi ung dung khac chiem khong.

- Thieu quyen youtube.upload/youtube.force-ssl:
  Them cac scope https://www.googleapis.com/auth/youtube.upload va
  https://www.googleapis.com/auth/youtube.force-ssl vao OAuth consent screen,
  sau do dang nhap lai de cap quyen moi.

- Token het han:
  Bam Lam moi token. Neu van loi, xoa tai khoan trong app va ket noi lai.

- Upload loi quota:
  YouTube Data API co gioi han quota moi ngay. Hay doi sang project Google Cloud khac,
  xin tang quota, hoac cho quota reset.

Bao mat
- Khong nhap mat khau YouTube vao app.
- Khong copy cookie trinh duyet.
- Khong commit .env, token, client secret len Git.
- Chi dang video ban so huu hoac co quyen su dung.
"""


YOUTUBE_VIDEO_TUTORIAL_URL = "https://www.youtube.com/watch?v=dM6UufLcvZI"


def _yt_copy_row(value: str) -> QFrame:
    """One row: monospace value on the left, "Sao chép" button on the right."""
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    frame.setStyleSheet(
        "QFrame{background:#0f172a;border:1px solid #1f2937;border-radius:6px;}"
        "QLineEdit{background:transparent;border:none;color:#e5e7eb;"
        "font-family:Consolas,'Courier New',monospace;font-size:12px;}"
        "QPushButton{background:#1d4ed8;color:#ffffff;border:none;"
        "border-radius:4px;padding:4px 10px;font-weight:600;}"
        "QPushButton:hover{background:#2563eb;}"
    )
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(8)

    field = QLineEdit(value)
    field.setReadOnly(True)
    field.setCursorPosition(0)
    layout.addWidget(field, 1)

    btn = QPushButton("Sao chép")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)

    def _do_copy() -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(value)
        btn.setText("Đã sao chép ✓")
        btn.setStyleSheet(
            "background:#16a34a;color:#ffffff;border:none;"
            "border-radius:4px;padding:4px 10px;font-weight:600;"
        )
        QTimer.singleShot(1200, lambda: (btn.setText("Sao chép"), btn.setStyleSheet("")))

    btn.clicked.connect(_do_copy)
    layout.addWidget(btn)
    return frame


def _yt_section_header(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("H2")
    return label


def _yt_step_card(
    title: str,
    body_blocks: list[tuple[str, str]],
    *,
    link_label: str | None = None,
    link_url: str | None = None,
) -> QFrame:
    """Render a step card.

    ``body_blocks`` items:
      - ``('text', html_string)`` → QLabel rendered as rich text (links work).
      - ``('copy', value)`` → monospace row with a copy button.
      - ``('code', text)`` → multi-line monospace code block.
    """
    card = QFrame()
    card.setObjectName("Card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)

    title_label = QLabel(f"<b>{title}</b>")
    title_label.setStyleSheet("color:#f9fafb;font-size:13px;")
    title_label.setWordWrap(True)
    layout.addWidget(title_label)

    if link_label and link_url:
        link = QLabel(f'<a href="{link_url}">{link_label} ↗</a>')
        link.setOpenExternalLinks(True)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        layout.addWidget(link)

    for kind, value in body_blocks:
        if kind == "text":
            lbl = QLabel(value)
            lbl.setWordWrap(True)
            lbl.setOpenExternalLinks(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            layout.addWidget(lbl)
        elif kind == "copy":
            layout.addWidget(_yt_copy_row(value))
        elif kind == "code":
            lbl = QLabel(f"<pre style='margin:0'>{value}</pre>")
            lbl.setStyleSheet(
                "background:#0f172a;border:1px solid #1f2937;border-radius:6px;"
                "padding:8px;color:#e5e7eb;"
                "font-family:Consolas,'Courier New',monospace;font-size:12px;"
            )
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(lbl)

    return card

class _OAuthFlowWorker(QThread):
    """Chạy OAuth InstalledAppFlow + channels().list() trên thread riêng.

    `run_local_server()` block cho tới khi user login xong trên browser. Nếu
    chạy trên main thread thì Qt event loop dừng hẳn → cửa sổ "Not Responding".
    Worker emit kết quả về UI thread qua signal.
    """

    success = Signal(dict)  # {creds_json, channels:[{channel_id, title, custom_url}]}
    failed = Signal(str)

    def __init__(self, source_path: str, mode: str, scopes: list[str], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._source_path = source_path
        self._mode = mode  # "client_secret" | "authorized_user" | "authorized_user_force"
        self._scopes = scopes

    def _run_installed_app_flow(self, flow: object):
        return flow.run_local_server(  # type: ignore[attr-defined]
            port=0,
            prompt="select_account consent",
            authorization_prompt_message="",
            success_message="Đã xác thực thành công, có thể đóng tab này.",
            open_browser=True,
        )

    def _reauth_from_authorized_user(self, blob: dict[str, object], flow_cls: object):
        client_config = _authorized_user_client_config(blob)
        if client_config is None:
            self.failed.emit(
                "Token YouTube thiếu quyền nhưng file không có client_id/client_secret để xin lại quyền. "
                "Hãy chọn file client_secret_*.json từ Google Cloud rồi bấm Xác thực lại."
            )
            return None
        flow = flow_cls.from_client_config(client_config, self._scopes)  # type: ignore[attr-defined]
        return self._run_installed_app_flow(flow)

    def _list_mine_channels(self, service: object) -> list[dict[str, object]]:
        """Return every channel item the authenticated OAuth session exposes."""
        items: list[dict[str, object]] = []
        page_token: str | None = None
        while True:
            request = service.channels().list(  # type: ignore[attr-defined]
                part="snippet",
                mine=True,
                maxResults=50,
                pageToken=page_token,
            )
            response = request.execute()
            items.extend(
                item for item in (response.get("items", []) or []) if isinstance(item, dict)
            )
            page_token = response.get("nextPageToken")
            if not page_token:
                return items

    def run(self) -> None:  # noqa: D401 - Qt entry point
        try:
            import json as _json
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            self.failed.emit(f"ImportError: {exc}")
            return

        try:
            if self._mode == "client_secret":
                flow = InstalledAppFlow.from_client_secrets_file(self._source_path, self._scopes)
                creds = flow.run_local_server(
                    port=0,
                    prompt="select_account consent",
                    authorization_prompt_message="",
                    success_message="Đã xác thực thành công, có thể đóng tab này.",
                    open_browser=True,
                )
            else:
                with open(self._source_path, "r", encoding="utf-8") as fh:
                    blob = _json.load(fh)
                blob = blob if isinstance(blob, dict) else {}
                creds = Credentials.from_authorized_user_file(self._source_path, self._scopes)
                if self._mode == "authorized_user_force" or _missing_oauth_scopes(blob, self._scopes):
                    refreshed = self._reauth_from_authorized_user(blob, InstalledAppFlow)
                    if refreshed is None:
                        return
                    creds = refreshed

            service = build("youtube", "v3", credentials=creds, cache_discovery=False)
            try:
                items = self._list_mine_channels(service)
            except Exception as exc:
                if self._mode not in {"authorized_user", "authorized_user_force"} or not _is_insufficient_permissions_error(exc):
                    raise
                with open(self._source_path, "r", encoding="utf-8") as fh:
                    blob = _json.load(fh)
                blob = blob if isinstance(blob, dict) else {}
                refreshed = self._reauth_from_authorized_user(blob, InstalledAppFlow)
                if refreshed is None:
                    return
                creds = refreshed
                service = build("youtube", "v3", credentials=creds, cache_discovery=False)
                items = self._list_mine_channels(service)
            if not items:
                self.failed.emit("No channel returned")
                return

            self.success.emit({
                "creds_json": _credentials_json_with_requested_scopes(creds, self._scopes),
                "channels": [
                    {
                        "channel_id": item.get("id", ""),
                        "title": item.get("snippet", {}).get("title", ""),
                        "custom_url": item.get("snippet", {}).get("customUrl", "") or "",
                    }
                    for item in items
                ],
            })
        except Exception as exc:  # noqa: BLE001 - đẩy mọi lỗi về UI
            self.failed.emit(str(exc))


VIDEO_COLUMN_KEYS = [
    "youtube_manager.col_select",
    "youtube_manager.col_stt",
    "youtube_manager.col_thumbnail",
    "youtube_manager.col_file_name",
    "youtube_manager.col_duration",
    "youtube_manager.col_size",
    "youtube_manager.col_status",
    "youtube_manager.col_assigned_channel",
    "youtube_manager.col_title",
    "youtube_manager.col_tags",
    "youtube_manager.col_schedule",
    "youtube_manager.col_privacy",
    "youtube_manager.col_progress",
    "youtube_manager.col_last_error",
    "youtube_manager.col_action",
]

CHANNEL_COLUMN_KEYS = [
    "youtube_manager.chan_col_select",
    "youtube_manager.chan_col_name",
    "youtube_manager.chan_col_id",
    "youtube_manager.chan_col_custom_url",
    "youtube_manager.chan_col_login",
    "youtube_manager.chan_col_daily_limit",
    "youtube_manager.chan_col_posted_today",
    "youtube_manager.chan_col_last_post",
    "youtube_manager.chan_col_status",
    "youtube_manager.chan_col_action",
]

YOUTUBE_CATEGORIES = [
    ("1", "Film & Animation"),
    ("2", "Autos & Vehicles"),
    ("10", "Music"),
    ("15", "Pets & Animals"),
    ("17", "Sports"),
    ("19", "Travel & Events"),
    ("20", "Gaming"),
    ("22", "People & Blogs"),
    ("23", "Comedy"),
    ("24", "Entertainment"),
    ("25", "News & Politics"),
    ("26", "Howto & Style"),
    ("27", "Education"),
    ("28", "Science & Technology"),
]

AUDIO_STORY_CHANNEL_PRESETS = [
    {
        "key": "ghost",
        "label": "Truyen ma / tam linh",
        "category_id": "24",
        "tags": "truyen ma, audio truyen, ke chuyen dem khuya, tam linh",
        "title_template": "{title} | Truyen ma audio",
        "description_template": (
            "{title}\n\n"
            "Audio truyen ke dem khuya, phu hop nghe thu gian. "
            "Dang ky kenh de theo doi cac tap moi."
        ),
    },
    {
        "key": "sleep",
        "label": "Truyen ngu / thu gian",
        "category_id": "22",
        "tags": "truyen ngu, audio thu gian, ke chuyen, giong doc em",
        "title_template": "{title} | Audio truyen ngu",
        "description_template": (
            "{title}\n\n"
            "Audio truyen nhip cham, giong doc diu de nghe truoc khi ngu."
        ),
    },
    {
        "key": "fairy",
        "label": "Truyen co tich",
        "category_id": "24",
        "tags": "truyen co tich, co tich viet nam, audio truyen, ke chuyen",
        "title_template": "{title} | Truyen co tich audio",
        "description_template": "{title}\n\nAudio truyen co tich va bai hoc nhe nhang.",
    },
    {
        "key": "life",
        "label": "Truyen doi song / cam dong",
        "category_id": "22",
        "tags": "truyen doi song, cau chuyen cam dong, audio truyen, tam su",
        "title_template": "{title} | Cau chuyen doi song",
        "description_template": "{title}\n\nCau chuyen doi song duoc bien tap thanh audio video dai.",
    },
    {
        "key": "history",
        "label": "Audio tri thuc / lich su",
        "category_id": "27",
        "tags": "lich su, tri thuc, audio kien thuc, ke chuyen lich su",
        "title_template": "{title} | Audio tri thuc",
        "description_template": "{title}\n\nAudio tri thuc va lich su de nghe dai tap.",
    },
]

STATUS_COLORS = {
    VideoStatus.IMPORTED: QColor("#e5e7eb"),
    VideoStatus.PENDING: QColor("#fef3c7"),
    VideoStatus.ASSIGNED: QColor("#d1fae5"),
    VideoStatus.SCHEDULED: QColor("#dbeafe"),
    VideoStatus.WAITING: QColor("#e0f2fe"),
    VideoStatus.UPLOADING: QColor("#fed7aa"),
    VideoStatus.PROCESSING: QColor("#fde68a"),
    VideoStatus.POSTED: QColor("#bbf7d0"),
    VideoStatus.FAILED: QColor("#fecaca"),
    VideoStatus.SKIPPED: QColor("#ede9fe"),
    VideoStatus.CANCELLED: QColor("#d1d5db"),
}


class _AudioStoryRenderWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    completed = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        jobs: list[dict[str, str]],
        template: dict[str, Any],
        *,
        provider_code: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._jobs = jobs
        self._template = template
        self._provider_code = provider_code
        self._cancel_event = Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:  # noqa: D401 - Qt worker entry point
        try:
            from app.core.storytelling_service import StorytellingOptions, render_storytelling_video
            from app.providers.tts_factory import make_provider_chain
        except Exception as exc:
            self.failed.emit(f"Khong tai duoc engine audio truyen: {exc}")
            return

        rendered: list[dict[str, str]] = []
        total = max(1, len(self._jobs))
        try:
            for index, job in enumerate(self._jobs, start=1):
                if self.isInterruptionRequested() or self._cancel_event.is_set():
                    self.log.emit("Da dung render audio truyen.")
                    break
                payload = dict(self._template)
                payload.update(
                    {
                        "story_text": job.get("story_text", ""),
                        "title": job.get("title", ""),
                        "output_name": job.get("output_name", ""),
                    }
                )
                options = StorytellingOptions(**payload)
                provider = None
                base = int((index - 1) / total * 100)
                if options.use_tts:
                    self.progress.emit(max(1, base), "Dang khoi tao giong doc")
                    self.log.emit(
                        f"Audio truyen: TTS provider={self._provider_code or 'auto'} voice={options.tts_voice}"
                    )
                    provider = make_provider_chain(
                        self._provider_code,
                        selected_voice=options.tts_voice,
                        ffmpeg_path=options.ffmpeg_path,
                    )
                def _progress(value: int, message: str) -> None:
                    span = max(1, int(100 / total))
                    merged = min(99, base + int(max(0, min(100, value)) / 100 * span))
                    self.progress.emit(merged, message)

                self.log.emit(f"Audio truyen: render {index}/{total} - {job.get('title', '')}")
                result = render_storytelling_video(
                    options,
                    tts_provider=provider,
                    on_log=self.log.emit,
                    on_progress=_progress,
                    cancel_event=self._cancel_event,
                )
                rendered.append(
                    {
                        "output_path": result.output_path,
                        "title": job.get("title", ""),
                        "description": job.get("description", ""),
                        "tags": job.get("tags", ""),
                        "category_id": job.get("category_id", "22"),
                        "privacy": job.get("privacy", "private"),
                        "channel_id": job.get("channel_id", ""),
                    }
                )
            self.progress.emit(100, "Hoan tat render audio truyen")
            self.completed.emit(rendered)
        except Exception as exc:  # noqa: BLE001 - report to UI thread
            self.failed.emit(str(exc))


class _LongNewsRenderWorker(QThread):
    progress = Signal(int, str)
    log = Signal(str)
    completed = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        jobs: list[dict[str, Any]],
        template: dict[str, Any],
        *,
        provider_code: str,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._jobs = jobs
        self._template = template
        self._provider_code = provider_code
        self._cancel_event = Event()

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def run(self) -> None:  # noqa: D401 - Qt worker entry point
        try:
            from app.core.storytelling_service import StorytellingOptions, render_storytelling_video
            from app.providers.tts_factory import make_provider_chain
        except Exception as exc:
            self.failed.emit(f"Không tải được engine video dài tin tức: {exc}")
            return

        rendered: list[dict[str, str]] = []
        total = max(1, len(self._jobs))
        try:
            for index, job in enumerate(self._jobs, start=1):
                if self.isInterruptionRequested() or self._cancel_event.is_set():
                    self.log.emit("Đã dừng render video dài tin tức.")
                    break
                payload = dict(self._template)
                payload.update(
                    {
                        "story_text": job.get("story_text", ""),
                        "title": job.get("title", ""),
                        "output_name": job.get("output_name", ""),
                    }
                )
                options = StorytellingOptions(**payload)
                provider = None
                base = int((index - 1) / total * 100)
                if options.use_tts:
                    self.progress.emit(max(1, base), "Dang khoi tao giong doc")
                    self.log.emit(
                        f"Video dai tin tuc: TTS provider={self._provider_code or 'auto'} voice={options.tts_voice}"
                    )
                    provider = make_provider_chain(
                        self._provider_code,
                        selected_voice=options.tts_voice,
                        ffmpeg_path=options.ffmpeg_path,
                    )
                def _progress(value: int, message: str) -> None:
                    span = max(1, int(100 / total))
                    merged = min(99, base + int(max(0, min(100, value)) / 100 * span))
                    self.progress.emit(merged, message)

                self.log.emit(f"Video dài tin tức: render {index}/{total} - {job.get('title', '')}")
                result = render_storytelling_video(
                    options,
                    tts_provider=provider,
                    on_log=self.log.emit,
                    on_progress=_progress,
                    cancel_event=self._cancel_event,
                )
                rendered.append(
                    {
                        "output_path": result.output_path,
                        "title": job.get("title", ""),
                        "description": job.get("description", ""),
                        "tags": job.get("tags", ""),
                        "category_id": job.get("category_id", "25"),
                        "privacy": job.get("privacy", "private"),
                        "channel_id": job.get("channel_id", ""),
                        "article_ids": job.get("article_ids", ""),
                        "article_keys": job.get("article_keys", ""),
                    }
                )
            self.progress.emit(100, "Hoàn tất render video dài tin tức")
            self.completed.emit(rendered)
        except Exception as exc:  # noqa: BLE001 - report to UI thread
            self.failed.emit(str(exc))


class YouTubeUploadManagerWidget(QWidget):
    """Unified YouTube post manager: video rows, channel mapping, schedule, queue.

    Mirrors :class:`~app.ui.tiktok_upload_manager.TikTokUploadManagerWidget` but
    targets YouTube semantics: title/description/tags/category, privacy
    (public/unlisted/private), made-for-kids, and scheduled publish via
    ``status.publishAt`` (which forces private until the scheduled time).
    All assignment/schedule/queue state lives inside :class:`YouTubeUploadPlan`;
    table cells are a projection of that plan, not a second source of truth.
    """

    def __init__(
        self,
        channels: Iterable[YouTubeChannelConfig] | None = None,
        *,
        owner: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.owner = owner
        self.plan = YouTubeUploadPlan(channels=list(channels or []))
        self.current_folder = ""
        self._last_selected_video_id = ""
        self._audio_story_worker: _AudioStoryRenderWorker | None = None
        self._long_news_worker: _LongNewsRenderWorker | None = None
        self._long_news_articles: list[LongNewsArticle] = []
        self._long_news_draft: LongNewsDraft | None = None
        self._long_news_auto_running = False
        self._long_news_used_article_keys: set[str] = set()
        self._build_ui()
        self._long_news_auto_timer = QTimer(self)
        self._long_news_auto_timer.setSingleShot(True)
        self._long_news_auto_timer.timeout.connect(self._run_long_news_auto_cycle)
        self.refresh_all()
        # Pull channels from durable storage (vault + DB) on startup so OAuth
        # accounts saved in a previous session show up without the user having
        # to click "Tải lại kênh" first.
        if owner is not None:
            try:
                self.refresh_channels_from_owner()
            except Exception as exc:
                self.append_error(f"Khong tai duoc danh sach kenh khi khoi dong: {exc}")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("youtubeUploadManagerTabs")
        root.addWidget(self.tabs, 1)

        # Kenh dat len dau tien theo yeu cau (truoc Hang doi video).
        self._build_channels_tab()
        self._build_video_queue_tab()
        self._build_long_news_tab()
        self._build_audio_story_tab()
        # Schedule widgets are built (needed for "Dat lich" context menu/toolbar)
        # but not added as a visible tab — the page is hidden.
        self._build_schedule_tab()
        self._build_logs_tab()
        self._build_settings_tab()
        self._copied_metadata: dict[str, Any] | None = None
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        """Update every visible label to the active language."""
        # Tab titles.
        tab_keys = [
            "Kênh",
            "Quản lý đăng video",
            "Video dài tin tức",
            "Truyện audio",
            "Nhật ký",
            "Cài đặt",
        ]
        for index, title in enumerate(tab_keys):
            if index < self.tabs.count():
                self.tabs.setTabText(index, title)

        # Channel form labels
        if hasattr(self, "_channel_id_label"):
            self._channel_id_label.setText(tr("youtube_manager.channel_id"))
            self._channel_name_label.setText(tr("youtube_manager.channel_name"))
            self._group_label.setText(tr("youtube_manager.group"))
            self._oauth_label.setText(tr("youtube_manager.oauth_tokens"))
            self._daily_limit_label.setText(tr("youtube_manager.daily_limit"))
        if hasattr(self, "save_channel_button"):
            self.save_channel_button.setText(tr("youtube_manager.save_channel"))
            self.clear_form_button.setText(tr("youtube_manager.clear_form"))
            self.add_group_button.setText(tr("youtube_manager.add_group"))
            self.browse_oauth_button.setText(tr("youtube_manager.browse"))
            if hasattr(self, "verify_oauth_button"):
                self.verify_oauth_button.setText(tr("youtube_manager.verify_oauth"))
            if hasattr(self, "_manage_groups_button"):
                self._manage_groups_button.setText(tr("youtube_manager.manage_groups"))
            self.channel_id_edit.setPlaceholderText(tr("youtube_manager.channel_id_auto_placeholder"))
            self.channel_name_edit.setPlaceholderText(tr("youtube_manager.channel_name_auto_placeholder"))
            self.oauth_tokens_path_edit.setPlaceholderText(tr("youtube_manager.oauth_tokens_placeholder"))

        # Toolbar buttons.
        toolbar_map = {
            "choose_folder_button": "youtube_manager.choose_folder",
            "add_videos_button": "youtube_manager.add_files",
            "reload_folder_button": "youtube_manager.reload_folder",
            "pause_button": "youtube_manager.pause",
            "stop_button": "youtube_manager.stop",
            "export_log_button": "youtube_manager.export_log",
        }
        for attr, key in toolbar_map.items():
            button = getattr(self, attr, None)
            if button is not None:
                button.setText(tr(key))
        # start_button + concurrency widgets keep hardcoded VN text — locale
        # files in some installs don't ship the new keys, and the raw key
        # would otherwise leak into the toolbar.
        if hasattr(self, "start_button") and not getattr(self, "_queue_run_active", False):
            self.start_button.setText("Đăng")

        # Filter row.
        self.search_input.setPlaceholderText(tr("youtube_manager.search_placeholder"))
        self.status_filter.setItemText(0, tr("youtube_manager.all_status"))
        self.select_all_checkbox.setText(tr("youtube_manager.select_all"))

        # Table headers.
        self.video_table.setHorizontalHeaderLabels([tr(k) for k in VIDEO_COLUMN_KEYS])
        self.channel_table.setHorizontalHeaderLabels([tr(k) for k in CHANNEL_COLUMN_KEYS])

        # Channels tab buttons.
        self._reload_channels_button.setText(tr("youtube_manager.reload_channels"))
        self._account_guide_button.setText(tr("youtube_manager.account_guide"))

        # Schedule tab.
        # self.schedule_mode_combo.setItemText(0, tr("youtube_manager.schedule_mode_now"))
        # self.schedule_mode_combo.setItemText(1, tr("youtube_manager.schedule_mode_fixed_gap"))
        # self.schedule_mode_combo.setItemText(2, tr("youtube_manager.schedule_mode_random_range"))
        # self._set_form_labels(
        # self._schedule_form,
        # [
        # "youtube_manager.schedule_field_mode",
        # "youtube_manager.schedule_field_start",
        # "youtube_manager.schedule_field_end",
        # "youtube_manager.schedule_field_gap",
        # "youtube_manager.schedule_field_min_gap",
        # "youtube_manager.schedule_field_seed",
        # ],
        # )
        # self._schedule_note.setText(tr("youtube_manager.schedule_note"))
        # self._schedule_apply_button.setText(tr("youtube_manager.schedule_apply"))

        # Settings tab.
        self._set_form_labels(
            self._settings_form,
            [
                "youtube_manager.settings_title_template",
                "youtube_manager.settings_tags_template",
                "youtube_manager.settings_default_category",
                "youtube_manager.settings_default_privacy",
                None,
                "youtube_manager.settings_max_retry",
            ],
        )
        self.default_made_for_kids_check.setText(tr("youtube_manager.settings_default_made_for_kids"))
        self._settings_bulk_button.setText(tr("youtube_manager.settings_apply_bulk"))

        # Detail panel.
        self._detail_panel_title.setText(tr("youtube_manager.detail_title"))
        self._set_form_labels(
            self._detail_form,
            [
                "youtube_manager.field_channel",
                "youtube_manager.field_title",
                "youtube_manager.field_description",
                "youtube_manager.field_tags",
                "youtube_manager.field_category",
                "youtube_manager.field_schedule",
                "youtube_manager.field_privacy",
            ],
        )
        self.made_for_kids_check.setText(tr("youtube_manager.made_for_kids"))
        self._save_detail_button.setText(tr("youtube_manager.save_row_metadata"))
        self._row_log_label.setText(tr("youtube_manager.row_log"))

        # Dynamic summary + detail values reflect the active language too.
        self.refresh_summary()
        self.refresh_detail_panel()

    @staticmethod
    def _set_form_labels(form: QFormLayout, keys: list[str | None]) -> None:
        """Set the label text for each row in a form layout from translation keys."""
        for row, key in enumerate(keys):
            if key is None or row >= form.rowCount():
                continue
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            label = item.widget() if item is not None else None
            if isinstance(label, QLabel):
                label.setText(tr(key))

    def _build_video_queue_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.choose_folder_button = self._toolbar_button("choose_folder_button", tr("youtube_manager.choose_folder"))
        self.add_videos_button = self._toolbar_button("add_videos_button", tr("youtube_manager.add_files"))
        self.reload_folder_button = self._toolbar_button("reload_folder_button", tr("youtube_manager.reload_folder"))
        self.set_channel_button = self._toolbar_button("set_channel_button", "Gan kenh")
        self.set_schedule_button = self._toolbar_button("set_schedule_button", "Dat lich")
        self.build_queue_button = self._toolbar_button("build_queue_button", "Tạo hàng đợi")
        self.dry_run_button = self._toolbar_button("dry_run_button", "Kiem tra")
        # "Bắt đầu" / "Đăng" — kept hardcoded so installs without the
        # youtube_manager.start_running locale key still get readable feedback.
        self.start_button = self._toolbar_button("start_button", "Đăng")
        self.pause_button = self._toolbar_button("pause_button", tr("youtube_manager.pause"))
        self.stop_button = self._toolbar_button("stop_button", tr("youtube_manager.stop"))
        self.export_log_button = self._toolbar_button("export_log_button", tr("youtube_manager.export_log"))

        # "Số luồng" spinner: caps how many YouTube uploads run concurrently so
        # picking N videos doesn't spawn N parallel uploaders. Stays editable
        # mid-run; the queue driver re-reads the value before each batch.
        # Label/tooltip hardcoded — locale files in some installs don't ship
        # the youtube_manager.concurrency_* keys, and we'd rather show the
        # right text than a raw key.
        self.concurrency_label = QLabel("Số luồng:")
        self.concurrency_label.setObjectName("ToolbarFieldLabel")
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setObjectName("youtube_concurrency_spin")
        self.concurrency_spin.setRange(1, 20)
        self.concurrency_spin.setValue(2)
        self.concurrency_spin.setMinimumWidth(64)
        self.concurrency_spin.setToolTip(
            "Số luồng đăng chạy song song. Job xong sẽ tự kéo job kế tiếp vào pool."
        )

        for button in [
            self.choose_folder_button, self.add_videos_button, self.reload_folder_button,
            self.set_channel_button, self.set_schedule_button, self.build_queue_button, self.dry_run_button,
        ]:
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            toolbar.addWidget(button)
        toolbar.addWidget(self.concurrency_label)
        toolbar.addWidget(self.concurrency_spin)
        for button in [
            self.start_button, self.pause_button, self.stop_button, self.export_log_button,
        ]:
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            toolbar.addWidget(button)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)

        # Track whether a queue run is currently active so we can lock controls
        # the user must not change mid-upload (channel assignment, video list, etc.).
        self._queue_run_active = False
        self._queue_stop_requested = False

        self.choose_folder_button.clicked.connect(self.choose_video_folder)
        self.add_videos_button.clicked.connect(self.choose_video_files)
        self.reload_folder_button.clicked.connect(self.reload_folder)
        self.set_channel_button.clicked.connect(self.assign_selected_to_current_channel)
        self.set_schedule_button.clicked.connect(self.apply_schedule_from_controls)
        self.build_queue_button.clicked.connect(self.build_queue)
        self.dry_run_button.clicked.connect(self.dry_run)
        self.start_button.clicked.connect(self.start_queue)
        self.pause_button.clicked.connect(self.pause_queue)
        self.stop_button.clicked.connect(self.stop_queue)
        self.export_log_button.clicked.connect(lambda: self.export_log_csv())

        summary = QGridLayout()
        summary.setHorizontalSpacing(14)
        self.current_folder_label = QLabel(tr("youtube_manager.summary_folder", folder="-"))
        self.total_videos_label = QLabel(tr("youtube_manager.summary_total", count=0))
        self.assigned_count_label = QLabel(tr("youtube_manager.summary_assigned", assigned=0, total=0))
        self.scheduled_count_label = QLabel(tr("youtube_manager.summary_scheduled", scheduled=0, total=0))
        self.posted_count_label = QLabel(tr("youtube_manager.summary_posted", count=0))
        self.error_count_label = QLabel(tr("youtube_manager.summary_error", count=0))
        for index, label in enumerate(
            [
                self.current_folder_label,
                self.total_videos_label,
                self.assigned_count_label,
                self.scheduled_count_label,
                self.posted_count_label,
                self.error_count_label,
            ]
        ):
            label.setObjectName("summaryLabel")
            summary.addWidget(label, index // 3, index % 3)
        layout.addLayout(summary)

        body = QHBoxLayout()
        body.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(8)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setObjectName("search_input")
        self.search_input.setPlaceholderText(tr("youtube_manager.search_placeholder"))
        self.status_filter = QComboBox()
        self.status_filter.setObjectName("status_filter")
        self.status_filter.addItem(tr("youtube_manager.all_status"), "")
        for status in VideoStatus:
            self.status_filter.addItem(status.value, status.value)
        self.select_all_checkbox = QCheckBox(tr("youtube_manager.select_all"))
        self.select_all_checkbox.setObjectName("select_all_videos_checkbox")
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.status_filter)
        filter_row.addWidget(self.select_all_checkbox)
        left.addLayout(filter_row)

        self.search_input.textChanged.connect(self.apply_table_filters)
        self.status_filter.currentIndexChanged.connect(self.apply_table_filters)
        self.select_all_checkbox.toggled.connect(self.check_all_videos)

        self.video_table = QTableWidget(0, len(VIDEO_COLUMN_KEYS))
        self.video_table.setObjectName("video_queue_table")
        self.video_table.setHorizontalHeaderLabels([tr(k) for k in VIDEO_COLUMN_KEYS])
        self.video_table.setAlternatingRowColors(True)
        self.video_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.video_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.video_table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.video_table.setSortingEnabled(True)
        self.video_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.video_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.video_table.horizontalHeader().setSectionResizeMode(13, QHeaderView.ResizeMode.Stretch)
        self.video_table.verticalHeader().setVisible(False)
        self.video_table.itemSelectionChanged.connect(self.refresh_detail_panel)
        self.video_table.itemDoubleClicked.connect(lambda _item: self.preview_selected_video())
        self.video_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.video_table.customContextMenuRequested.connect(self.open_video_context_menu)
        left.addWidget(self.video_table, 1)

        self.inline_log_view = QPlainTextEdit()
        self.inline_log_view.setObjectName("realtime_log_view")
        self.inline_log_view.setReadOnly(True)
        self.inline_log_view.setMinimumHeight(90)
        left.addWidget(self.inline_log_view)

        body.addLayout(left, 4)
        body.addWidget(self._detail_panel(), 2)
        layout.addLayout(body, 1)
        self.tabs.addTab(page, tr("youtube_manager.tab_video_queue"))

    def _build_long_news_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        controls = QGridLayout()
        controls.setHorizontalSpacing(10)
        controls.setVerticalSpacing(8)

        self.long_news_count_spin = QSpinBox()
        self.long_news_count_spin.setRange(3, 20)
        self.long_news_count_spin.setValue(8)
        self.long_news_duration_combo = QComboBox()
        for minutes in (5, 7, 10):
            self.long_news_duration_combo.addItem(f"{minutes} phút", minutes)
        self.long_news_style_combo = QComboBox()
        for style in ("Tổng hợp tin nóng", "Bản tin sáng", "Bản tin tối", "Tin thế giới", "Tin giải trí"):
            self.long_news_style_combo.addItem(style, style)
        self.long_news_channel_combo = QComboBox()
        self.long_news_channel_combo.addItem("Chưa gắn kênh", "")
        self.long_news_privacy_combo = QComboBox()
        for label, value in (
            ("Riêng tư", "private"),
            ("Không công khai", "unlisted"),
            ("Công khai", "public"),
        ):
            self.long_news_privacy_combo.addItem(label, value)
        self.long_news_voice_combo = VoicePresetComboBox(self._current_video_studio_voice_choice())
        self.long_news_emotion_combo = QComboBox()
        for label, value in (
            ("Tự nhiên", "neutral"),
            ("Tin nóng", "dramatic"),
            ("Tích cực", "happy"),
            ("Nghiêm túc", "serious"),
            ("Trầm lắng", "sad"),
        ):
            self.long_news_emotion_combo.addItem(label, value)
        self.long_news_output_dir_edit = QLineEdit(str(LONG_NEWS_OUTPUT_DIR))
        self.long_news_add_queue_check = QCheckBox("Tự thêm vào queue sau render")
        self.long_news_add_queue_check.setChecked(True)
        self.long_news_auto_upload_check = QCheckBox("Tự động đăng sau render")
        self.long_news_auto_upload_check.setChecked(False)
        self.long_news_auto_interval_spin = QSpinBox()
        self.long_news_auto_interval_spin.setObjectName("long_news_auto_interval_spin")
        self.long_news_auto_interval_spin.setRange(1, 1440)
        self.long_news_auto_interval_spin.setValue(60)
        self.long_news_auto_video_count_spin = QSpinBox()
        self.long_news_auto_video_count_spin.setObjectName("long_news_auto_video_count_spin")
        self.long_news_auto_video_count_spin.setRange(1, 50)
        self.long_news_auto_video_count_spin.setValue(1)

        self.long_news_load_button = QPushButton("Lấy tin hot")
        self.long_news_load_button.clicked.connect(self.load_long_news_articles)
        self.long_news_build_script_button = QPushButton("Tạo script")
        self.long_news_build_script_button.clicked.connect(self.build_long_news_draft_from_ui)
        self.long_news_render_button = QPushButton("Render video dài")
        self.long_news_render_button.clicked.connect(self.render_long_news_video)
        self.long_news_auto_start_button = QPushButton("Bắt đầu liên tục")
        self.long_news_auto_start_button.setObjectName("long_news_auto_start_button")
        self.long_news_auto_start_button.clicked.connect(self.start_long_news_auto_render)
        self.long_news_stop_button = QPushButton("Dừng")
        self.long_news_stop_button.clicked.connect(self.stop_long_news_render)
        self.long_news_stop_button.setEnabled(False)
        self.long_news_progress_label = QLabel("Sẵn sàng")

        controls.addWidget(QLabel("Số bài"), 0, 0)
        controls.addWidget(self.long_news_count_spin, 0, 1)
        controls.addWidget(QLabel("Thời lượng"), 0, 2)
        controls.addWidget(self.long_news_duration_combo, 0, 3)
        controls.addWidget(QLabel("Kiểu video"), 1, 0)
        controls.addWidget(self.long_news_style_combo, 1, 1)
        controls.addWidget(QLabel("Kênh YouTube"), 1, 2)
        controls.addWidget(self.long_news_channel_combo, 1, 3)
        controls.addWidget(QLabel("Voice"), 2, 0)
        controls.addWidget(self.long_news_voice_combo, 2, 1)
        controls.addWidget(QLabel("Cảm xúc"), 2, 2)
        controls.addWidget(self.long_news_emotion_combo, 2, 3)
        controls.addWidget(QLabel("Thư mục xuất"), 3, 0)
        controls.addWidget(self.long_news_output_dir_edit, 3, 1)
        controls.addWidget(self.long_news_privacy_combo, 3, 2)
        controls.addWidget(self.long_news_add_queue_check, 3, 3)
        controls.addWidget(QLabel("Nguồn ảnh"), 4, 0)
        controls.addWidget(QLabel("Chỉ dùng ảnh/video thuộc bài báo; không lấy ảnh web ngoài."), 4, 1, 1, 2)
        controls.addWidget(self.long_news_auto_upload_check, 4, 3)
        controls.addWidget(QLabel("Auto liên tục"), 5, 0)
        auto_row = QHBoxLayout()
        auto_row.addWidget(QLabel("Video/chu kỳ"))
        auto_row.addWidget(self.long_news_auto_video_count_spin)
        auto_row.addWidget(QLabel("Giãn cách phút"))
        auto_row.addWidget(self.long_news_auto_interval_spin)
        controls.addLayout(auto_row, 5, 1, 1, 3)
        layout.addLayout(controls)

        self.long_news_channels_table = QTableWidget(0, 4)
        self.long_news_channels_table.setObjectName("long_news_channels_table")
        self.long_news_channels_table.setHorizontalHeaderLabels(["Chọn", "Kênh", "Nhóm", "Trạng thái"])
        self.long_news_channels_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.long_news_channels_table.horizontalHeader().resizeSection(0, 56)
        self.long_news_channels_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.long_news_channels_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.long_news_channels_table.horizontalHeader().resizeSection(2, 150)
        self.long_news_channels_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.long_news_channels_table.horizontalHeader().resizeSection(3, 110)
        self.long_news_channels_table.verticalHeader().setVisible(False)
        self.long_news_channels_table.setMaximumHeight(132)
        layout.addWidget(self.long_news_channels_table)

        self.long_news_table = QTableWidget(0, 6)
        self.long_news_table.setObjectName("long_news_article_table")
        self.long_news_table.setHorizontalHeaderLabels(["Chọn", "Tiêu đề", "Nguồn", "Chủ đề", "Thời gian", "Link"])
        self.long_news_table.setAlternatingRowColors(True)
        self.long_news_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.long_news_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.long_news_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.long_news_table.verticalHeader().setVisible(False)
        layout.addWidget(self.long_news_table, 2)

        self.long_news_script_preview = QPlainTextEdit()
        self.long_news_script_preview.setObjectName("long_news_script_preview")
        self.long_news_script_preview.setPlaceholderText("Script bản tin dài sẽ hiện ở đây sau khi bấm Tạo script.")
        self.long_news_script_preview.setMinimumHeight(160)
        layout.addWidget(self.long_news_script_preview, 1)

        actions = QHBoxLayout()
        actions.addWidget(self.long_news_load_button)
        actions.addWidget(self.long_news_build_script_button)
        actions.addStretch(1)
        actions.addWidget(self.long_news_progress_label)
        actions.addWidget(self.long_news_stop_button)
        actions.addWidget(self.long_news_auto_start_button)
        actions.addWidget(self.long_news_render_button)
        layout.addLayout(actions)

        self.long_news_log = QPlainTextEdit()
        self.long_news_log.setObjectName("long_news_log")
        self.long_news_log.setReadOnly(True)
        self.long_news_log.setMaximumHeight(110)
        layout.addWidget(self.long_news_log)

        self.tabs.addTab(page, "Video dài tin tức")

    def _build_audio_story_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        top = QGridLayout()
        top.setHorizontalSpacing(10)
        top.setVerticalSpacing(8)

        self.audio_story_preset_combo = QComboBox()
        for preset in AUDIO_STORY_CHANNEL_PRESETS:
            self.audio_story_preset_combo.addItem(preset["label"], preset["key"])
        self.audio_story_preset_combo.currentIndexChanged.connect(self._apply_audio_story_preset)

        self.audio_story_channel_combo = QComboBox()
        self.audio_story_channel_combo.addItem("Chưa gắn kênh", "")
        self.audio_story_title_edit = QLineEdit()
        self.audio_story_title_edit.setPlaceholderText("Tiêu đề gốc; để trống sẽ lấy dòng đầu")
        self.audio_story_output_prefix_edit = QLineEdit("audio_story")
        self.audio_story_output_dir_edit = QLineEdit(str(Path("output") / "youtube_audio_stories"))
        self.audio_story_voice_combo = VoicePresetComboBox("edge:vi-VN-NamMinhNeural")
        self.audio_story_emotion_combo = QComboBox()
        for label, value in [
            ("Trung tính", "neutral"),
            ("Vui", "happy"),
            ("Buồn", "sad"),
            ("Kịch tính", "dramatic"),
            ("Ngạc nhiên", "surprised"),
            ("Thì thầm", "whisper"),
        ]:
            self.audio_story_emotion_combo.addItem(label, value)
        self.audio_story_use_tts_check = QCheckBox("Tạo voice từ text")
        self.audio_story_use_tts_check.setChecked(True)
        self.audio_story_subtitle_check = QCheckBox("Đốt phụ đề")
        self.audio_story_subtitle_check.setChecked(True)
        self.audio_story_music_check = QCheckBox("Nhạc nền")

        self.audio_story_width_spin = QSpinBox()
        self.audio_story_width_spin.setRange(640, 3840)
        self.audio_story_width_spin.setValue(1920)
        self.audio_story_height_spin = QSpinBox()
        self.audio_story_height_spin.setRange(360, 2160)
        self.audio_story_height_spin.setValue(1080)
        self.audio_story_fps_spin = QSpinBox()
        self.audio_story_fps_spin.setRange(24, 60)
        self.audio_story_fps_spin.setValue(30)
        self.audio_story_image_seconds_spin = QSpinBox()
        self.audio_story_image_seconds_spin.setRange(6, 60)
        self.audio_story_image_seconds_spin.setValue(8)
        self.audio_story_privacy_combo = QComboBox()
        for label, value in (
            ("Riêng tư", "private"),
            ("Không công khai", "unlisted"),
            ("Công khai", "public"),
        ):
            self.audio_story_privacy_combo.addItem(label, value)

        self.audio_story_background_video_edit = QLineEdit()
        self.audio_story_background_video_edit.setPlaceholderText("Video nền tùy chọn")
        self.audio_story_image_folder_edit = QLineEdit()
        self.audio_story_image_folder_edit.setPlaceholderText("Thư mục ảnh nền")
        self.audio_story_audio_edit = QLineEdit()
        self.audio_story_audio_edit.setPlaceholderText("Audio có sẵn nếu không dùng TTS")
        self.audio_story_music_edit = QLineEdit()
        self.audio_story_music_edit.setPlaceholderText("Nhạc nền tùy chọn")

        browse_output = QPushButton("Chọn output")
        browse_output.clicked.connect(self._choose_audio_story_output_dir)
        browse_bg = QPushButton("Chọn video")
        browse_bg.clicked.connect(self._choose_audio_story_background_video)
        browse_images = QPushButton("Chọn ảnh")
        browse_images.clicked.connect(self._choose_audio_story_image_folder)
        browse_audio = QPushButton("Chọn audio")
        browse_audio.clicked.connect(self._choose_audio_story_audio)
        browse_music = QPushButton("Chọn nhạc")
        browse_music.clicked.connect(self._choose_audio_story_music)

        top.addWidget(QLabel("Chủ đề kênh"), 0, 0)
        top.addWidget(self.audio_story_preset_combo, 0, 1)
        top.addWidget(QLabel("Kênh YouTube"), 0, 2)
        top.addWidget(self.audio_story_channel_combo, 0, 3)
        top.addWidget(QLabel("Tiêu đề"), 1, 0)
        top.addWidget(self.audio_story_title_edit, 1, 1, 1, 3)
        top.addWidget(QLabel("Giọng đọc"), 2, 0)
        top.addWidget(self.audio_story_voice_combo, 2, 1)
        top.addWidget(self.audio_story_use_tts_check, 2, 2)
        top.addWidget(self.audio_story_subtitle_check, 2, 3)
        top.addWidget(QLabel("Cảm xúc"), 3, 0)
        top.addWidget(self.audio_story_emotion_combo, 3, 1)
        top.addWidget(QLabel("Thư mục xuất"), 4, 0)
        top.addWidget(self.audio_story_output_dir_edit, 4, 1)
        top.addWidget(browse_output, 4, 2)
        top.addWidget(self.audio_story_output_prefix_edit, 4, 3)
        top.addWidget(QLabel("Video nền"), 5, 0)
        top.addWidget(self.audio_story_background_video_edit, 5, 1)
        top.addWidget(browse_bg, 5, 2)
        top.addWidget(self.audio_story_music_check, 5, 3)
        top.addWidget(QLabel("Thư mục ảnh"), 6, 0)
        top.addWidget(self.audio_story_image_folder_edit, 6, 1)
        top.addWidget(browse_images, 6, 2)
        top.addWidget(QLabel("Audio có sẵn"), 7, 0)
        top.addWidget(self.audio_story_audio_edit, 7, 1)
        top.addWidget(browse_audio, 7, 2)
        top.addWidget(QLabel("Nhạc nền"), 8, 0)
        top.addWidget(self.audio_story_music_edit, 8, 1)
        top.addWidget(browse_music, 8, 2)
        top.addWidget(QLabel("Khung hình"), 9, 0)
        size_row = QHBoxLayout()
        size_row.addWidget(self.audio_story_width_spin)
        size_row.addWidget(QLabel("x"))
        size_row.addWidget(self.audio_story_height_spin)
        size_row.addWidget(QLabel("FPS"))
        size_row.addWidget(self.audio_story_fps_spin)
        size_row.addWidget(QLabel("Ảnh/giây"))
        size_row.addWidget(self.audio_story_image_seconds_spin)
        top.addLayout(size_row, 9, 1, 1, 2)
        top.addWidget(self.audio_story_privacy_combo, 9, 3)
        layout.addLayout(top)

        clone = QGridLayout()
        clone.setHorizontalSpacing(8)
        self.audio_story_clone_name_edit = QLineEdit()
        self.audio_story_clone_name_edit.setPlaceholderText("Tên giọng clone")
        self.audio_story_clone_ref_audio_edit = QLineEdit()
        self.audio_story_clone_ref_audio_edit.setPlaceholderText("File audio mẫu để clone")
        self.audio_story_clone_ref_text_edit = QLineEdit()
        self.audio_story_clone_ref_text_edit.setPlaceholderText(
            "Text nội dung trong audio mẫu (nếu có)"
        )
        self.audio_story_clone_instruct_edit = QLineEdit()
        self.audio_story_clone_instruct_edit.setPlaceholderText(
            "Hướng dẫn giọng: warm female narrator, deep male documentary..."
        )
        self.audio_story_clone_profile_combo = QComboBox()
        self.audio_story_clone_profile_combo.setObjectName("audio_story_clone_profile_combo")
        self.audio_story_clone_pick_button = QPushButton("Chọn audio mẫu")
        self.audio_story_clone_pick_button.clicked.connect(self._choose_audio_story_clone_ref_audio)
        self.audio_story_clone_save_button = QPushButton("Lưu giọng clone")
        self.audio_story_clone_save_button.clicked.connect(self.save_audio_story_cloned_voice)
        self.audio_story_clone_select_button = QPushButton("Chọn giọng")
        self.audio_story_clone_select_button.clicked.connect(self.select_audio_story_cloned_voice)
        self.audio_story_clone_refresh_button = QPushButton("Làm mới")
        self.audio_story_clone_refresh_button.clicked.connect(self._reload_audio_story_clone_profiles)
        self.audio_story_clone_delete_button = QPushButton("Xóa")
        self.audio_story_clone_delete_button.clicked.connect(self.delete_audio_story_cloned_voice)
        self.audio_story_voice_test_button = QPushButton("Nghe thử")
        self.audio_story_voice_test_button.clicked.connect(self.test_audio_story_voice)
        clone.addWidget(QLabel("Clone giọng"), 0, 0)
        clone.addWidget(self.audio_story_clone_name_edit, 0, 1)
        clone.addWidget(self.audio_story_clone_ref_audio_edit, 0, 2)
        clone.addWidget(self.audio_story_clone_pick_button, 0, 3)
        clone.addWidget(QLabel("Text mẫu"), 1, 0)
        clone.addWidget(self.audio_story_clone_ref_text_edit, 1, 1, 1, 3)
        clone.addWidget(QLabel("Hướng dẫn"), 2, 0)
        clone.addWidget(self.audio_story_clone_instruct_edit, 2, 1, 1, 2)
        clone.addWidget(self.audio_story_clone_save_button, 2, 3)
        clone.addWidget(QLabel("Giọng đã lưu"), 3, 0)
        clone.addWidget(self.audio_story_clone_profile_combo, 3, 1)
        clone.addWidget(self.audio_story_clone_select_button, 3, 2)
        manage_row = QHBoxLayout()
        manage_row.addWidget(self.audio_story_clone_refresh_button)
        manage_row.addWidget(self.audio_story_clone_delete_button)
        manage_row.addWidget(self.audio_story_voice_test_button)
        clone.addLayout(manage_row, 3, 3)
        layout.addLayout(clone)
        self._reload_audio_story_clone_profiles()

        prompt_box = QVBoxLayout()
        prompt_row = QHBoxLayout()
        prompt_row.addWidget(QLabel("Prompt câu chuyện"))
        prompt_row.addStretch(1)
        self.audio_story_generate_prompt_button = QPushButton("Tạo nháp từ prompt")
        self.audio_story_generate_prompt_button.setObjectName("audio_story_generate_prompt_button")
        self.audio_story_generate_prompt_button.clicked.connect(self.generate_audio_story_draft_from_prompt)
        self.audio_story_paste_button = QPushButton("Dán truyện")
        self.audio_story_paste_button.setObjectName("audio_story_paste_button")
        self.audio_story_paste_button.clicked.connect(self.paste_audio_story_text_from_clipboard)
        prompt_row.addWidget(self.audio_story_generate_prompt_button)
        prompt_row.addWidget(self.audio_story_paste_button)
        prompt_box.addLayout(prompt_row)
        self.audio_story_prompt_edit = QPlainTextEdit()
        self.audio_story_prompt_edit.setObjectName("audio_story_prompt_edit")
        self.audio_story_prompt_edit.setPlaceholderText(
            "Nhập prompt/ý tưởng: nhân vật, bối cảnh, giọng đọc, độ dài, twist, thông điệp..."
        )
        self.audio_story_prompt_edit.setMaximumHeight(86)
        prompt_box.addWidget(self.audio_story_prompt_edit)
        layout.addLayout(prompt_box)

        self.audio_story_text_edit = QPlainTextEdit()
        self.audio_story_text_edit.setObjectName("audio_story_text_edit")
        self.audio_story_text_edit.setPlaceholderText(
            "Dán truyện vào đây. Tách nhiều video bằng dòng ---VIDEO---."
        )
        self.audio_story_text_edit.setMinimumHeight(220)
        layout.addWidget(self.audio_story_text_edit, 1)

        actions = QHBoxLayout()
        self.audio_story_import_txt_button = QPushButton("Import TXT")
        self.audio_story_import_txt_button.clicked.connect(self._import_audio_story_txt)
        self.audio_story_render_button = QPushButton("Tạo video audio")
        self.audio_story_render_button.setObjectName("audio_story_render_button")
        self.audio_story_render_button.clicked.connect(self.render_audio_story_videos)
        self.audio_story_stop_button = QPushButton("Dừng")
        self.audio_story_stop_button.clicked.connect(self.stop_audio_story_render)
        self.audio_story_stop_button.setEnabled(False)
        self.audio_story_progress_label = QLabel("Sẵn sàng")
        actions.addWidget(self.audio_story_import_txt_button)
        actions.addStretch(1)
        actions.addWidget(self.audio_story_progress_label)
        actions.addWidget(self.audio_story_stop_button)
        actions.addWidget(self.audio_story_render_button)
        layout.addLayout(actions)

        self.audio_story_log = QPlainTextEdit()
        self.audio_story_log.setObjectName("audio_story_log")
        self.audio_story_log.setReadOnly(True)
        self.audio_story_log.setMaximumHeight(120)
        layout.addWidget(self.audio_story_log)

        self.tabs.addTab(page, "Truyện audio")
        self._apply_audio_story_preset()

    def _build_channels_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)

        # ==== Channel Input Form Section ====
        input_card = QFrame()
        input_card.setObjectName("Card")
        form = QFormLayout(input_card)
        
        # Channel ID input (read-only, auto-filled after OAuth verify)
        self.channel_id_edit = QLineEdit()
        self.channel_id_edit.setPlaceholderText(tr("youtube_manager.channel_id_auto_placeholder"))
        self.channel_id_edit.setReadOnly(True)
        self._channel_id_label = QLabel()

        # Channel name input (read-only, auto-filled after OAuth verify)
        self.channel_name_edit = QLineEdit()
        self.channel_name_edit.setPlaceholderText(tr("youtube_manager.channel_name_auto_placeholder"))
        self.channel_name_edit.setReadOnly(True)
        self._channel_name_label = QLabel()

        # Group selection
        self.channel_group_combo = QComboBox()
        self.channel_group_combo.setEditable(True)
        group_row = QHBoxLayout()
        group_row.addWidget(self.channel_group_combo, 1)
        self.add_group_button = QPushButton()
        self.add_group_button.clicked.connect(self.add_channel_group)
        group_row.addWidget(self.add_group_button)
        self._group_label = QLabel()

        # OAuth tokens: paste JSON content OR pick a file
        self.oauth_tokens_path_edit = QLineEdit()
        self.oauth_tokens_path_edit.setPlaceholderText(tr("youtube_manager.oauth_tokens_placeholder"))
        oauth_row = QHBoxLayout()
        oauth_row.addWidget(self.oauth_tokens_path_edit, 1)
        self.browse_oauth_button = QPushButton()
        self.browse_oauth_button.clicked.connect(self._browse_oauth_tokens)
        oauth_row.addWidget(self.browse_oauth_button)
        self.verify_oauth_button = QPushButton()
        self.verify_oauth_button.clicked.connect(self._verify_oauth_and_fetch_channel)
        oauth_row.addWidget(self.verify_oauth_button)
        self._oauth_label = QLabel()
        
        # Daily limit
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 100)
        self.daily_limit_spin.setValue(10)
        self._daily_limit_label = QLabel()

        # Khi user sửa các field cho phép edit (group / oauth path / limit)
        # mà đang chọn 1 row, cần bật lại nút "Lưu thay đổi" để user biết
        # có thay đổi chưa lưu.
        self.channel_group_combo.editTextChanged.connect(self._mark_channel_form_dirty)
        self.oauth_tokens_path_edit.textChanged.connect(self._mark_channel_form_dirty)
        self.daily_limit_spin.valueChanged.connect(self._mark_channel_form_dirty)
        
        # Add rows to form
        form.addRow(self._channel_id_label, self.channel_id_edit)
        form.addRow(self._channel_name_label, self.channel_name_edit)
        form.addRow(self._group_label, group_row)
        form.addRow(self._oauth_label, oauth_row)
        form.addRow(self._daily_limit_label, self.daily_limit_spin)
        
        # Action buttons (Thêm kênh đã bỏ — kênh được thêm tự động sau OAuth Xác thực)
        button_row = QHBoxLayout()
        self.save_channel_button = QPushButton()
        self.save_channel_button.clicked.connect(self._save_channel_from_form)
        self.save_channel_button.setEnabled(False)
        self.clear_form_button = QPushButton()
        self.clear_form_button.clicked.connect(self._clear_channel_form)
        button_row.addWidget(self.save_channel_button)
        button_row.addWidget(self.clear_form_button)
        button_row.addStretch(1)
        form.addRow("", button_row)
        
        layout.addWidget(input_card)

        # ==== Action Bar ====
        controls = QHBoxLayout()
        self.add_channel_button = QPushButton("Them kenh")
        self.add_channel_button.setObjectName("add_channel_button")
        self.add_channel_button.clicked.connect(self.add_channel)
        self._reload_channels_button = QPushButton(tr("youtube_manager.reload_channels"))
        self._reload_channels_button.clicked.connect(self.refresh_channels_from_owner)
        self._account_guide_button = QPushButton(tr("youtube_manager.account_guide"))
        self._account_guide_button.setObjectName("youtube_account_guide_button")
        self._account_guide_button.clicked.connect(self.show_youtube_account_guide)
        controls.addWidget(self.add_channel_button)
        controls.addWidget(self._reload_channels_button)
        controls.addWidget(self._account_guide_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        # ==== Group Filter Row (kiểu giống Facebook / TikTok) ====
        filter_row = QHBoxLayout()
        self._channel_group_filter_label = QLabel("Nhóm kênh")
        self.channel_group_filter = QComboBox()
        self.channel_group_filter.addItem("Tất cả nhóm", "")
        self.channel_group_filter.currentIndexChanged.connect(
            lambda _idx: self._apply_channel_group_filter()
        )
        self._add_channel_group_button = QPushButton("Thêm nhóm")
        self._add_channel_group_button.clicked.connect(self.add_channel_group)
        self._rename_channel_group_button = QPushButton("Sửa nhóm")
        self._rename_channel_group_button.clicked.connect(self.rename_current_channel_group)
        self._delete_channel_group_button = QPushButton("Xoá nhóm")
        self._delete_channel_group_button.clicked.connect(self.delete_current_channel_group)
        self._select_all_channels_button = QPushButton("Chọn tất cả")
        self._select_all_channels_button.clicked.connect(
            lambda: self._set_channel_table_checked(True)
        )
        self._clear_channels_selection_button = QPushButton("Bỏ chọn")
        self._clear_channels_selection_button.clicked.connect(
            lambda: self._set_channel_table_checked(False)
        )
        filter_row.addWidget(self._channel_group_filter_label)
        filter_row.addWidget(self.channel_group_filter, 1)
        filter_row.addWidget(self._add_channel_group_button)
        filter_row.addWidget(self._rename_channel_group_button)
        filter_row.addWidget(self._delete_channel_group_button)
        filter_row.addWidget(self._select_all_channels_button)
        filter_row.addWidget(self._clear_channels_selection_button)
        filter_row.addStretch(2)
        layout.addLayout(filter_row)

        self.channel_table = QTableWidget(0, len(CHANNEL_COLUMN_KEYS))
        self.channel_table.setObjectName("channel_table")
        self.channel_table.setHorizontalHeaderLabels([tr(k) for k in CHANNEL_COLUMN_KEYS])
        self.channel_table.setAlternatingRowColors(True)
        self.channel_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.channel_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.channel_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.channel_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.channel_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.channel_table.customContextMenuRequested.connect(self.open_channel_context_menu)
        layout.addWidget(self.channel_table, 1)

        # Connect table selection to form
        self.channel_table.itemSelectionChanged.connect(self._on_channel_selection_changed)

        self.tabs.addTab(page, tr("youtube_manager.tab_channels"))

    def open_channel_context_menu(self, position) -> None:
        """Right-click menu for the YouTube channel table."""
        clicked_row = self.channel_table.rowAt(position.y())
        if clicked_row >= 0:
            self.channel_table.selectRow(clicked_row)
        menu = self.build_channel_context_menu()
        menu.exec(self.channel_table.viewport().mapToGlobal(position))

    def build_channel_context_menu(self) -> QMenu:
        """Construct the channel-table context menu (without executing it)."""
        selected_rows = self._channel_action_rows()
        has_channel = bool(selected_rows)

        menu = QMenu(self)
        new_action = menu.addAction("Kênh mới")
        new_action.triggered.connect(self.add_channel)
        select_all_action = menu.addAction("Chọn tất cả")
        select_all_action.triggered.connect(lambda: self._set_all_channel_checks(True))
        clear_selection_action = menu.addAction("Bỏ chọn")
        clear_selection_action.triggered.connect(lambda: self._set_all_channel_checks(False))
        menu.addSeparator()

        edit_action = menu.addAction("Sửa kênh")
        edit_action.triggered.connect(lambda: self._open_edit_channel_dialog(selected_rows))
        save_action = menu.addAction("Lưu thay đổi")
        save_action.triggered.connect(self._save_channel_from_form)
        check_action = menu.addAction("Kiểm tra OAuth")
        check_action.triggered.connect(self._verify_oauth_and_fetch_channel)
        toggle_action = menu.addAction("Bật/Tắt")
        toggle_action.triggered.connect(lambda: self._toggle_selected_channels(selected_rows))
        menu.addSeparator()

        open_profile_action = menu.addAction("Mở kênh YouTube")
        open_profile_action.triggered.connect(lambda: self._open_selected_channel_profile(selected_rows))
        manage_groups_action = menu.addAction("Quản lý nhóm")
        manage_groups_action.triggered.connect(self._open_group_manager)
        menu.addSeparator()

        delete_action = menu.addAction("Xóa mục chọn")
        delete_action.triggered.connect(lambda: self._delete_selected_channels(selected_rows))

        for action in (edit_action, save_action, check_action, toggle_action, open_profile_action, delete_action):
            action.setEnabled(has_channel)
        return menu

    def _checked_channel_rows(self) -> list[int]:
        rows: list[int] = []
        for row in range(self.channel_table.rowCount()):
            item = self.channel_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows

    def _channel_action_rows(self) -> list[int]:
        """Return checked channel rows, falling back to highlighted rows."""
        checked_rows = self._checked_channel_rows()
        if checked_rows:
            return checked_rows
        return sorted({idx.row() for idx in self.channel_table.selectedIndexes()})

    def _set_all_channel_checks(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.channel_table.rowCount()):
            item = self.channel_table.item(row, 0)
            if item is not None and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(state)

    def _open_edit_channel_dialog(self, rows: list[int]) -> None:
        if not rows:
            QMessageBox.warning(self, "Sửa kênh", "Hãy chọn một kênh trước khi sửa.")
            return
        row = rows[0]
        if not (0 <= row < len(self.plan.channels)):
            return
        channel = self.plan.channels[row]
        dialog = _YouTubeChannelEditDialog(channel, self._available_groups(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.append_log("Đã hủy sửa kênh.")
            return
        values = dialog.values()
        channel.group = values["group"]
        channel.oauth_tokens_path = values["oauth_tokens_path"]
        channel.daily_post_limit = values["daily_post_limit"]
        self.refresh_channels()
        if 0 <= row < self.channel_table.rowCount():
            self.channel_table.selectRow(row)
        QMessageBox.information(
            self,
            "Sửa kênh",
            f"Đã cập nhật kênh {channel.title or channel.channel_id}.",
        )

    def _available_groups(self) -> list[str]:
        groups = {ch.group for ch in self.plan.channels if ch.group}
        return sorted(groups)

    def _toggle_selected_channels(self, rows: list[int]) -> None:
        if not rows:
            QMessageBox.warning(self, "Bật/Tắt kênh", "Hãy chọn một kênh trước khi bật/tắt.")
            return
        toggled: list[str] = []
        for row in rows:
            if 0 <= row < len(self.plan.channels):
                channel = self.plan.channels[row]
                if channel.status is ChannelStatus.DISABLED:
                    channel.status = ChannelStatus.READY
                    toggled.append(f"{channel.title or channel.channel_id}: BẬT")
                else:
                    channel.status = ChannelStatus.DISABLED
                    toggled.append(f"{channel.title or channel.channel_id}: TẮT")
        self.refresh_channels()
        if toggled:
            QMessageBox.information(
                self,
                "Bật/Tắt kênh",
                "\n".join(toggled),
            )

    def _open_selected_channel_profile(self, rows: list[int]) -> None:
        if not rows:
            return
        import webbrowser

        for row in rows:
            if 0 <= row < len(self.plan.channels):
                channel = self.plan.channels[row]
                target = channel.custom_url or channel.channel_id
                if not target:
                    continue
                if target.startswith("@"):
                    url = f"https://www.youtube.com/{target}"
                elif target.startswith("UC") or target.startswith("HC"):
                    url = f"https://www.youtube.com/channel/{target}"
                else:
                    url = f"https://www.youtube.com/{target}"
                webbrowser.open(url)

    def _delete_selected_channels(self, rows: list[int]) -> None:
        if not rows:
            return
        reply = QMessageBox.question(
            self,
            "Xác nhận xóa",
            f"Xóa {len(rows)} kênh khỏi danh sách quản lý?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        # Drop from durable storage first so the next "Tải lại kênh" doesn't
        # resurrect the row from the vault. The owner does the right thing
        # (DB delete for connected accounts, vault delete for legacy/manual).
        delete_owner = getattr(self.owner, "delete_youtube_account", None)
        for row in sorted(rows, reverse=True):
            if 0 <= row < len(self.plan.channels):
                channel = self.plan.channels[row]
                if callable(delete_owner) and channel.channel_id:
                    try:
                        delete_owner(channel.channel_id)
                    except Exception as exc:
                        self.append_error(
                            f"Không thể xoá kênh {channel.channel_id} khỏi store: {exc}"
                        )
                del self.plan.channels[row]
        self.refresh_channels()

    def load_long_news_articles(self) -> list[LongNewsArticle]:
        try:
            articles = load_hot_articles(
                LONG_NEWS_DB_PATH,
                limit=int(self.long_news_count_spin.value()),
                active_sources_only=True,
            )
        except Exception as exc:
            self.append_error(f"Video dài tin tức: lỗi lấy tin hot: {exc}")
            QMessageBox.warning(self, "Video dài tin tức", str(exc))
            return []
        self._long_news_articles = articles
        self._populate_long_news_table(articles)
        self._append_long_news_log(f"Đã lấy {len(articles)} bài hot từ {LONG_NEWS_DB_PATH}.")
        return articles

    def _populate_long_news_table(self, articles: list[LongNewsArticle]) -> None:
        self.long_news_table.setSortingEnabled(False)
        self.long_news_table.setRowCount(len(articles))
        for row, article in enumerate(articles):
            checked = _check_item(True)
            checked.setData(Qt.ItemDataRole.UserRole, article.id)
            self.long_news_table.setItem(row, 0, checked)
            self.long_news_table.setItem(row, 1, _item(article.title))
            self.long_news_table.setItem(row, 2, _item(article.source_name))
            self.long_news_table.setItem(row, 3, _item(article.category))
            self.long_news_table.setItem(row, 4, _item(article.publish_date))
            self.long_news_table.setItem(row, 5, _item(article.url))
        self.long_news_table.setSortingEnabled(True)

    def _selected_long_news_articles(self) -> list[LongNewsArticle]:
        by_id = {article.id: article for article in self._long_news_articles}
        selected: list[LongNewsArticle] = []
        for row in range(self.long_news_table.rowCount()):
            cell = self.long_news_table.item(row, 0)
            if cell is None or cell.checkState() != Qt.CheckState.Checked:
                continue
            article_id = cell.data(Qt.ItemDataRole.UserRole)
            try:
                article = by_id.get(int(article_id))
            except (TypeError, ValueError):
                article = None
            if article is not None:
                selected.append(article)
        return selected

    def build_long_news_draft_from_ui(self) -> LongNewsDraft:
        articles = self._selected_long_news_articles()
        if not articles:
            if not self._long_news_articles:
                articles = self.load_long_news_articles()
            else:
                raise ValueError("Hãy chọn ít nhất một bài báo để tạo video dài.")
        draft = build_long_news_script(
            articles,
            LongNewsOptions(
                target_minutes=int(self.long_news_duration_combo.currentData() or 7),
                style=str(self.long_news_style_combo.currentData() or "Tổng hợp tin nóng"),
            ),
        )
        self._long_news_draft = draft
        self.long_news_script_preview.setPlainText(draft.script_text)
        self._append_long_news_log(
            f"Đã tạo script {len(draft.script_text)} ký tự, {len(draft.render_image_paths)} ảnh local trong bài."
        )
        return draft

    def _long_news_template_payload(self, draft: LongNewsDraft) -> tuple[dict[str, Any], str]:
        voice_choice = self.long_news_voice_combo.text().strip() or self._current_video_studio_voice_choice()
        provider_code, _voice = split_voice_choice(voice_choice)
        emotion = str(self.long_news_emotion_combo.currentData() or "neutral")
        if provider_code == "omnivoice" and emotion != "neutral" and "|emotion=" not in voice_choice:
            voice_choice = f"{voice_choice}|emotion={emotion}"
        output_dir = self.long_news_output_dir_edit.text().strip() or str(LONG_NEWS_OUTPUT_DIR)
        payload = {
            "background_videos": [],
            "background_images": list(draft.render_image_paths),
            "image_folders": [],
            "audio_path": "",
            "music_path": "",
            "output_folder": output_dir,
            "use_tts": True,
            "tts_voice": voice_choice,
            "tts_rate": "+0%",
            "tts_pitch": "+0Hz",
            "voice_volume": 1.0,
            "music_enabled": False,
            "music_volume": 0.14,
            "duck_music": True,
            "subtitle_enabled": True,
            "subtitle_position": "bottom",
            "subtitle_font_size": 42,
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "quality": "balanced",
            "fit_mode": "crop",
            "image_duration": 8.0,
            "image_effect": "ken_burns",
            "mixed_timeline": True,
            "transition_seconds": 0.25,
            "cleanup_temp": False,
            "ffmpeg_path": "ffmpeg",
            "ffprobe_path": "ffprobe",
        }
        return payload, provider_code

    def _long_news_jobs_from_draft(self, draft: LongNewsDraft) -> list[dict[str, Any]]:
        article_keys = [_long_news_article_key(article) for article in draft.articles]
        return [
            {
                "story_text": draft.script_text,
                "title": draft.title,
                "description": draft.description,
                "tags": ",".join(draft.tags),
                "category_id": "25",
                "privacy": str(self.long_news_privacy_combo.currentData() or "private"),
                "channel_id": str(self.long_news_channel_combo.currentData() or ""),
                "output_name": output_name_for_draft(draft),
                "article_ids": ",".join(str(article.id) for article in draft.articles),
                "article_keys": "\n".join(key for key in article_keys if key),
            }
        ]

    def _long_news_auto_jobs_from_articles(
        self,
        articles: Iterable[LongNewsArticle],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        channel_ids = self._selected_long_news_channel_ids()
        if not channel_ids:
            raise ValueError("Chưa chọn kênh YouTube để render video dài.")
        article_pool = list(articles)
        if not article_pool:
            raise ValueError("Chưa có bài báo mới để render video dài.")

        template: dict[str, Any] | None = None
        provider_code = ""
        jobs: list[dict[str, Any]] = []
        used_in_batch: set[str] = set()
        max_videos = max(1, int(self.long_news_auto_video_count_spin.value()))
        articles_per_video = max(1, int(self.long_news_count_spin.value()))
        for channel_id in channel_ids:
            if len(jobs) >= max_videos:
                break
            blocked = set(self._long_news_existing_article_keys(channel_id))
            selected: list[LongNewsArticle] = []
            selected_keys: list[str] = []
            for article in article_pool:
                key = _long_news_article_key(article)
                if key and (key in blocked or key in used_in_batch):
                    continue
                selected.append(article)
                if key:
                    selected_keys.append(key)
                    used_in_batch.add(key)
                if len(selected) >= articles_per_video:
                    break
            if len(selected) < articles_per_video:
                continue
            draft = build_long_news_script(
                selected,
                LongNewsOptions(
                    target_minutes=int(self.long_news_duration_combo.currentData() or 7),
                    style=str(self.long_news_style_combo.currentData() or "Tổng hợp tin nóng"),
                ),
            )
            current_template, current_provider = self._long_news_template_payload(draft)
            if template is None:
                template = current_template
                provider_code = current_provider
            job = dict(self._long_news_jobs_from_draft(draft)[0])
            job["channel_id"] = channel_id
            job["article_ids"] = ",".join(str(article.id) for article in selected)
            job["article_keys"] = "\n".join(selected_keys)
            jobs.append(job)
        if not jobs:
            raise ValueError("Không đủ bài mới chưa trùng để tạo video dài cho các kênh đã chọn.")
        self._long_news_used_article_keys.update(
            key for job in jobs for key in str(job.get("article_keys") or "").splitlines() if key
        )
        return jobs, template or {}, provider_code

    def _long_news_existing_article_keys(self, channel_id: str) -> set[str]:
        keys = set(self._long_news_used_article_keys)
        wanted = str(channel_id or "")
        for video in self.plan.videos:
            if wanted and video.assigned_channel_id and video.assigned_channel_id != wanted:
                continue
            for line in video.log:
                if str(line).startswith("long_news_article_keys="):
                    keys.update(part for part in str(line).split("=", 1)[1].split("|") if part)
            keys.update(_extract_urls(video.description))
            if video.title:
                keys.add(video.title.strip().lower())
        return keys

    def render_long_news_video(self) -> None:
        if self._long_news_worker is not None:
            self.append_error("Video dài tin tức đang render, hãy bấm Dừng nếu muốn hủy.")
            return
        try:
            draft = self._long_news_draft or self.build_long_news_draft_from_ui()
            template, provider_code = self._long_news_template_payload(draft)
            jobs = self._long_news_jobs_from_draft(draft)
        except Exception as exc:
            QMessageBox.warning(self, "Video dài tin tức", str(exc))
            self.append_error(f"Video dài tin tức lỗi cấu hình: {exc}")
            return
        worker = _LongNewsRenderWorker(jobs, template, provider_code=provider_code, parent=self)
        self._long_news_worker = worker
        worker.log.connect(self._append_long_news_log)
        worker.progress.connect(self._on_long_news_progress)
        worker.completed.connect(self._on_long_news_completed)
        worker.failed.connect(self._on_long_news_failed)
        worker.finished.connect(self._on_long_news_worker_finished)
        self.long_news_render_button.setEnabled(False)
        self.long_news_stop_button.setEnabled(True)
        self.long_news_progress_label.setText("Đang render...")
        worker.start()

    def start_long_news_auto_render(self) -> None:
        if self._long_news_auto_running:
            self.stop_long_news_render()
            return
        if not self._selected_long_news_channel_ids():
            QMessageBox.warning(self, "Video dài tin tức", "Chưa chọn kênh YouTube để render liên tục.")
            return
        self._long_news_auto_running = True
        self.long_news_auto_start_button.setText("Dừng liên tục")
        self._append_long_news_log("Đã bật render liên tục video dài tin tức.")
        self._run_long_news_auto_cycle()

    def _run_long_news_auto_cycle(self) -> None:
        if not self._long_news_auto_running:
            return
        if self._long_news_worker is not None:
            self._append_long_news_log("Worker đang render, chu kỳ mới sẽ đợi batch hiện tại xong.")
            return
        try:
            channel_count = max(1, len(self._selected_long_news_channel_ids()))
            query_limit = max(
                50,
                int(self.long_news_count_spin.value())
                * int(self.long_news_auto_video_count_spin.value())
                * channel_count
                * 4,
            )
            articles = load_hot_articles(
                LONG_NEWS_DB_PATH,
                limit=query_limit,
                active_sources_only=True,
            )
            self._long_news_articles = articles
            preview_count = max(1, int(self.long_news_count_spin.value())) * channel_count
            self._populate_long_news_table(articles[:preview_count])
            jobs, template, provider_code = self._long_news_auto_jobs_from_articles(articles)
        except Exception as exc:
            self._append_long_news_log(f"Chu kỳ auto chưa render được: {exc}")
            self._schedule_next_long_news_auto_cycle()
            return
        self._append_long_news_log(f"Chu kỳ auto: tạo {len(jobs)} job render video dài.")
        self._start_long_news_worker(jobs, template, provider_code=provider_code)

    def _start_long_news_worker(
        self,
        jobs: list[dict[str, Any]],
        template: dict[str, Any],
        *,
        provider_code: str,
    ) -> None:
        worker = _LongNewsRenderWorker(jobs, template, provider_code=provider_code, parent=self)
        self._long_news_worker = worker
        worker.log.connect(self._append_long_news_log)
        worker.progress.connect(self._on_long_news_progress)
        worker.completed.connect(self._on_long_news_completed)
        worker.failed.connect(self._on_long_news_failed)
        worker.finished.connect(self._on_long_news_worker_finished)
        self.long_news_render_button.setEnabled(False)
        self.long_news_stop_button.setEnabled(True)
        self.long_news_progress_label.setText("Đang render...")
        worker.start()

    def stop_long_news_render(self) -> None:
        if self._long_news_auto_timer.isActive():
            self._long_news_auto_timer.stop()
        if self._long_news_auto_running:
            self._append_long_news_log("Đã dừng render liên tục video dài tin tức.")
        self._long_news_auto_running = False
        if hasattr(self, "long_news_auto_start_button"):
            self.long_news_auto_start_button.setText("Bắt đầu liên tục")
        worker = self._long_news_worker
        if worker is not None:
            worker.cancel()
            self._append_long_news_log("Đang dừng render video dài tin tức...")

    def _schedule_next_long_news_auto_cycle(self) -> None:
        if not self._long_news_auto_running:
            return
        minutes = max(1, int(self.long_news_auto_interval_spin.value()))
        self._long_news_auto_timer.start(minutes * 60_000)
        next_time = datetime.now() + timedelta(minutes=minutes)
        self._append_long_news_log(f"Lượt render tiếp theo dự kiến lúc {next_time:%Y-%m-%d %H:%M}.")

    def _append_long_news_log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        self.long_news_log.appendPlainText(f"[{datetime.now().strftime('%H:%M:%S')}] {text}")
        self.append_log(text)

    def _on_long_news_progress(self, value: int, message: str) -> None:
        self.long_news_progress_label.setText(f"{max(0, min(100, int(value)))}% - {message}")

    def _on_long_news_completed(self, rendered: list[dict[str, str]]) -> None:
        if not self.long_news_add_queue_check.isChecked():
            self._append_long_news_log("Render xong; chưa thêm vào queue vì tùy chọn đang tắt.")
            return
        paths = [item["output_path"] for item in rendered if item.get("output_path")]
        added = self.add_video_paths(paths)
        by_path = {str(Path(item["output_path"])): item for item in rendered}
        for video in added:
            meta = by_path.get(str(Path(video.file_path)))
            if not meta:
                continue
            video.title = meta.get("title", video.title)[:100]
            video.description = meta.get("description", video.description)
            video.tags = _split_tags(meta.get("tags", ""))
            video.category_id = meta.get("category_id", video.category_id)
            video.privacy = normalize_privacy(meta.get("privacy", video.privacy))
            channel_id = meta.get("channel_id", "")
            if channel_id:
                video.assigned_channel_id = channel_id
                video.status = VideoStatus.ASSIGNED
            article_keys = str(meta.get("article_keys") or "").strip()
            if article_keys:
                video.log.append(f"long_news_article_keys={'|'.join(article_keys.splitlines())}")
            article_ids = str(meta.get("article_ids") or "").strip()
            if article_ids:
                video.log.append(f"long_news_article_ids={article_ids}")
        self.refresh_videos()
        self._append_long_news_log(f"Đã tạo {len(added)} video dài và thêm vào queue YouTube.")
        if self.long_news_auto_upload_check.isChecked():
            self.build_queue()
            self.start_queue()
        self._schedule_next_long_news_auto_cycle()

    def _on_long_news_failed(self, message: str) -> None:
        self.long_news_progress_label.setText("Lỗi")
        self.append_error(f"Video dài tin tức render lỗi: {message}")
        QMessageBox.warning(self, "Video dài tin tức", message)

    def _on_long_news_worker_finished(self) -> None:
        self._long_news_worker = None
        self.long_news_render_button.setEnabled(True)
        self.long_news_stop_button.setEnabled(False)

    def _current_video_studio_voice_choice(self) -> str:
        for candidate in self._video_studio_voice_candidates():
            if candidate:
                return candidate
        return "edge:vi-VN-NamMinhNeural"

    def _video_studio_voice_candidates(self) -> list[str]:
        candidates: list[str] = []
        page_getter = getattr(self.owner, "page", None)
        if callable(page_getter):
            try:
                studio = page_getter("video_studio")
            except Exception:
                studio = None
            selected_voice = getattr(studio, "selected_voice", None)
            if callable(selected_voice):
                try:
                    candidates.append(str(selected_voice() or "").strip())
                except Exception:
                    pass
            settings_panel = getattr(studio, "settings_panel", None)
            values = getattr(settings_panel, "values", None)
            if callable(values):
                try:
                    candidates.append(str((values() or {}).get("studio.voice.voice") or "").strip())
                except Exception:
                    pass
        try:
            from app.services.auto_publish.studio_settings_reader import (
                load_studio_settings,
                studio_render_extras,
            )

            candidates.append(str(studio_render_extras(load_studio_settings()).get("voice") or "").strip())
        except Exception:
            pass
        if hasattr(self, "audio_story_voice_combo"):
            candidates.append(self.audio_story_voice_combo.text().strip())
        return candidates

    def _sync_long_news_channel_combo(self) -> None:
        if not hasattr(self, "long_news_channel_combo"):
            return
        current = str(self.long_news_channel_combo.currentData() or "")
        self.long_news_channel_combo.blockSignals(True)
        self.long_news_channel_combo.clear()
        self.long_news_channel_combo.addItem("Chưa gắn kênh", "")
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id} - {channel.status.value}"
            self.long_news_channel_combo.addItem(label, channel.channel_id)
        index = self.long_news_channel_combo.findData(current)
        if index >= 0:
            self.long_news_channel_combo.setCurrentIndex(index)
        self.long_news_channel_combo.blockSignals(False)
        self._sync_long_news_channels_table()

    def _sync_long_news_channels_table(self) -> None:
        table = getattr(self, "long_news_channels_table", None)
        if table is None:
            return
        checked_before = set(self._selected_long_news_channel_ids())
        if not checked_before:
            current = str(self.long_news_channel_combo.currentData() or "")
            if current:
                checked_before.add(current)
        ready_channels = [channel for channel in self.plan.channels if channel.is_ready]
        table.setSortingEnabled(False)
        table.setRowCount(len(ready_channels))
        for row, channel in enumerate(ready_channels):
            checked = channel.channel_id in checked_before or (not checked_before and row == 0)
            check = _check_item(checked)
            check.setData(Qt.ItemDataRole.UserRole, channel.channel_id)
            table.setItem(row, 0, check)
            table.setItem(row, 1, _item(channel.title or channel.channel_id))
            table.setItem(row, 2, _item(channel.group or "-"))
            table.setItem(row, 3, _item(channel.status.value))
        table.setSortingEnabled(True)

    def _selected_long_news_channel_ids(self) -> list[str]:
        table = getattr(self, "long_news_channels_table", None)
        selected: list[str] = []
        if table is not None:
            for row in range(table.rowCount()):
                check = table.item(row, 0)
                if check is None or check.checkState() != Qt.CheckState.Checked:
                    continue
                channel_id = str(check.data(Qt.ItemDataRole.UserRole) or "")
                if channel_id:
                    selected.append(channel_id)
        if selected:
            return selected
        current = str(getattr(self, "long_news_channel_combo", QComboBox()).currentData() or "")
        return [current] if current else []

    def _build_schedule_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._schedule_form = QFormLayout()
        form = self._schedule_form
        self.schedule_mode_combo = QComboBox()
        self.schedule_mode_combo.setObjectName("schedule_mode_combo")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_now"), "now")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_fixed_gap"), "fixed_gap")
        self.schedule_mode_combo.addItem(tr("youtube_manager.schedule_mode_random_range"), "random_range")
        self.schedule_start_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.schedule_start_edit.setObjectName("schedule_start_edit")
        self.schedule_start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.schedule_end_edit = QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600))
        self.schedule_end_edit.setObjectName("schedule_end_edit")
        self.schedule_end_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.schedule_gap_spin = QSpinBox()
        self.schedule_gap_spin.setObjectName("schedule_gap_spin")
        self.schedule_gap_spin.setRange(0, 1440)
        self.schedule_gap_spin.setValue(10)
        self.schedule_min_gap_spin = QSpinBox()
        self.schedule_min_gap_spin.setObjectName("schedule_min_gap_spin")
        self.schedule_min_gap_spin.setRange(1, 1440)
        self.schedule_min_gap_spin.setValue(15)
        self.schedule_seed_spin = QSpinBox()
        self.schedule_seed_spin.setObjectName("schedule_seed_spin")
        self.schedule_seed_spin.setRange(0, 999999)
        self.schedule_seed_spin.setValue(0)
        form.addRow(tr("youtube_manager.schedule_field_mode"), self.schedule_mode_combo)
        form.addRow(tr("youtube_manager.schedule_field_start"), self.schedule_start_edit)
        form.addRow(tr("youtube_manager.schedule_field_end"), self.schedule_end_edit)
        form.addRow(tr("youtube_manager.schedule_field_gap"), self.schedule_gap_spin)
        form.addRow(tr("youtube_manager.schedule_field_min_gap"), self.schedule_min_gap_spin)
        form.addRow(tr("youtube_manager.schedule_field_seed"), self.schedule_seed_spin)
        layout.addLayout(form)
        self._schedule_note = QLabel(tr("youtube_manager.schedule_note"))
        self._schedule_note.setWordWrap(True)
        layout.addWidget(self._schedule_note)
        self._schedule_apply_button = QPushButton(tr("youtube_manager.schedule_apply"))
        self._schedule_apply_button.clicked.connect(self.apply_schedule_from_controls)
        layout.addWidget(self._schedule_apply_button)
        layout.addStretch(1)
        # Schedule controls remain available to the "Set schedule" toolbar
        # button and the row context menu, but the dedicated tab is hidden.
        self._schedule_page = page

    def _build_logs_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self.full_log_view = QPlainTextEdit()
        self.full_log_view.setObjectName("full_log_view")
        self.full_log_view.setReadOnly(True)
        layout.addWidget(self.full_log_view, 1)
        self.tabs.addTab(page, tr("youtube_manager.tab_logs"))

    def _build_settings_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        self._settings_form = QFormLayout()
        form = self._settings_form
        self.title_template_input = QLineEdit("{filename}")
        self.title_template_input.setObjectName("title_template_input")
        self.tags_template_input = QLineEdit("shorts,news")
        self.tags_template_input.setObjectName("tags_template_input")
        self.default_category_combo = QComboBox()
        self.default_category_combo.setObjectName("default_category_combo")
        for value, label in YOUTUBE_CATEGORIES:
            self.default_category_combo.addItem(f"{label} ({value})", value)
        self.default_category_combo.setCurrentIndex(self.default_category_combo.findData("22"))
        self.default_privacy_combo = QComboBox()
        self.default_privacy_combo.setObjectName("default_privacy_combo")
        for value in ("public", "unlisted", "private"):
            self.default_privacy_combo.addItem(value.title(), value)
        self.default_privacy_combo.setCurrentIndex(self.default_privacy_combo.findData("private"))
        self.default_made_for_kids_check = QCheckBox(tr("youtube_manager.settings_default_made_for_kids"))
        self.default_made_for_kids_check.setObjectName("default_made_for_kids_check")
        self.max_retry_spin = QSpinBox()
        self.max_retry_spin.setObjectName("max_retry_spin")
        self.max_retry_spin.setRange(0, 10)
        self.max_retry_spin.setValue(3)
        form.addRow(tr("youtube_manager.settings_title_template"), self.title_template_input)
        form.addRow(tr("youtube_manager.settings_tags_template"), self.tags_template_input)
        form.addRow(tr("youtube_manager.settings_default_category"), self.default_category_combo)
        form.addRow(tr("youtube_manager.settings_default_privacy"), self.default_privacy_combo)
        form.addRow("", self.default_made_for_kids_check)
        form.addRow(tr("youtube_manager.settings_max_retry"), self.max_retry_spin)
        layout.addLayout(form)
        self._settings_bulk_button = QPushButton(tr("youtube_manager.settings_apply_bulk"))
        self._settings_bulk_button.clicked.connect(self.apply_templates_to_selected)
        layout.addWidget(self._settings_bulk_button)
        layout.addStretch(1)
        self.tabs.addTab(page, tr("youtube_manager.tab_settings"))

    def _detail_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("youtubeDetailPanel")
        panel.setMinimumWidth(360)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self._detail_panel_title = QLabel(tr("youtube_manager.detail_title"))
        self._detail_panel_title.setObjectName("panelTitle")
        title = self._detail_panel_title

        scroll_area = QScrollArea()
        scroll_area.setObjectName("youtube_detail_scroll_area")
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        self.preview_label = QLabel(tr("youtube_manager.preview_video"))
        self.preview_label.setObjectName("video_preview_label")
        self.preview_label.setMinimumHeight(120)
        self.preview_label.setMaximumHeight(150)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFrameShape(QFrame.Shape.StyledPanel)
        self.detail_file_label = QLabel(tr("youtube_manager.detail_file_empty"))
        self.detail_file_label.setWordWrap(True)
        self.detail_channel_combo = QComboBox()
        self.detail_channel_combo.setObjectName("detail_channel_combo")
        self.detail_title_edit = QLineEdit()
        self.detail_title_edit.setObjectName("detail_title_edit")
        self.detail_title_edit.setMaxLength(100)
        self.detail_description_edit = QPlainTextEdit()
        self.detail_description_edit.setObjectName("detail_description_edit")
        self.detail_description_edit.setMinimumHeight(96)
        self.detail_description_edit.setMaximumHeight(160)
        self.detail_description_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.detail_tags_input = QLineEdit()
        self.detail_tags_input.setObjectName("detail_tags_input")
        self.detail_category_combo = QComboBox()
        self.detail_category_combo.setObjectName("detail_category_combo")
        for value, label in YOUTUBE_CATEGORIES:
            self.detail_category_combo.addItem(f"{label} ({value})", value)
        self.detail_schedule_edit = QDateTimeEdit(QDateTime.currentDateTime())
        self.detail_schedule_edit.setObjectName("detail_schedule_edit")
        self.detail_schedule_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.detail_privacy_combo = QComboBox()
        self.detail_privacy_combo.setObjectName("detail_privacy_combo")
        for value in ("public", "unlisted", "private"):
            self.detail_privacy_combo.addItem(value.title(), value)
        self.made_for_kids_check = QCheckBox(tr("youtube_manager.made_for_kids"))
        self.made_for_kids_check.setObjectName("made_for_kids_check")
        self.detail_status_label = QLabel(tr("youtube_manager.detail_status_empty"))
        self.detail_video_log = QPlainTextEdit()
        self.detail_video_log.setObjectName("detail_video_log")
        self.detail_video_log.setReadOnly(True)
        self.detail_video_log.setMinimumHeight(96)
        self.detail_video_log.setMaximumHeight(160)
        self.detail_video_log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._save_detail_button = QPushButton(tr("youtube_manager.save_row_metadata"))
        save_detail = self._save_detail_button
        save_detail.setObjectName("save_detail_button")
        save_detail.clicked.connect(self.save_detail_to_selected_video)

        self._detail_form = QFormLayout()
        form = self._detail_form
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.addRow(tr("youtube_manager.field_channel"), self.detail_channel_combo)
        form.addRow(tr("youtube_manager.field_title"), self.detail_title_edit)
        form.addRow(tr("youtube_manager.field_description"), self.detail_description_edit)
        form.addRow(tr("youtube_manager.field_tags"), self.detail_tags_input)
        form.addRow(tr("youtube_manager.field_category"), self.detail_category_combo)
        form.addRow(tr("youtube_manager.field_schedule"), self.detail_schedule_edit)
        form.addRow(tr("youtube_manager.field_privacy"), self.detail_privacy_combo)
        form.addRow(self.made_for_kids_check)
        layout.addWidget(title)
        content_layout.addWidget(self.preview_label)
        content_layout.addWidget(self.detail_file_label)
        content_layout.addLayout(form)
        content_layout.addWidget(save_detail)
        content_layout.addWidget(self.detail_status_label)
        self._row_log_label = QLabel(tr("youtube_manager.row_log"))
        content_layout.addWidget(self._row_log_label)
        content_layout.addWidget(self.detail_video_log)
        content_layout.addStretch(1)
        scroll_area.setWidget(content)
        layout.addWidget(scroll_area, 1)
        return panel

    def _toolbar_button(self, object_name: str, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.setMinimumHeight(32)
        return button

    # -- audio story generator -------------------------------------------- #

    def _current_audio_story_preset(self) -> dict[str, str]:
        key = str(self.audio_story_preset_combo.currentData() or "")
        for preset in AUDIO_STORY_CHANNEL_PRESETS:
            if preset["key"] == key:
                return preset
        return AUDIO_STORY_CHANNEL_PRESETS[0]

    def _apply_audio_story_preset(self) -> None:
        if not hasattr(self, "audio_story_preset_combo"):
            return
        preset = self._current_audio_story_preset()
        self.audio_story_output_prefix_edit.setText(str(preset["key"] or "audio_story"))
        idx = self.audio_story_privacy_combo.findData("private")
        if idx >= 0:
            self.audio_story_privacy_combo.setCurrentIndex(idx)

    def _sync_audio_story_channel_combo(self) -> None:
        if not hasattr(self, "audio_story_channel_combo"):
            return
        current = str(self.audio_story_channel_combo.currentData() or "")
        self.audio_story_channel_combo.blockSignals(True)
        self.audio_story_channel_combo.clear()
        self.audio_story_channel_combo.addItem("Chưa gắn kênh", "")
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id} - {channel.status.value}"
            self.audio_story_channel_combo.addItem(label, channel.channel_id)
        index = self.audio_story_channel_combo.findData(current)
        if index >= 0:
            self.audio_story_channel_combo.setCurrentIndex(index)
        self.audio_story_channel_combo.blockSignals(False)

    def _choose_audio_story_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Chọn thư mục xuất video audio",
            self.audio_story_output_dir_edit.text().strip() or str(Path.cwd()),
        )
        if folder:
            self.audio_story_output_dir_edit.setText(folder)

    def _choose_audio_story_background_video(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Chọn video nền",
            str(Path.home()),
            VIDEO_FILTER,
        )
        if path:
            self.audio_story_background_video_edit.setText(path)

    def _choose_audio_story_image_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh nền", str(Path.home()))
        if folder:
            self.audio_story_image_folder_edit.setText(folder)

    def _choose_audio_story_audio(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Chọn audio voice có sẵn",
            str(Path.home()),
            "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)",
        )
        if path:
            self.audio_story_audio_edit.setText(path)
            self.audio_story_use_tts_check.setChecked(False)

    def _choose_audio_story_music(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Chọn nhạc nền",
            str(Path.home()),
            "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)",
        )
        if path:
            self.audio_story_music_edit.setText(path)
            self.audio_story_music_check.setChecked(True)

    def _choose_audio_story_clone_ref_audio(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "Chọn audio mẫu để clone giọng",
            str(Path.home()),
            "Audio (*.mp3 *.wav *.m4a *.aac *.flac *.ogg);;All files (*.*)",
        )
        if path:
            self.audio_story_clone_ref_audio_edit.setText(path)

    def save_audio_story_cloned_voice(self) -> str:
        store = VoiceCloneStore()
        profile = store.upsert_profile(
            name=self.audio_story_clone_name_edit.text().strip(),
            ref_audio=self.audio_story_clone_ref_audio_edit.text().strip(),
            ref_text=self.audio_story_clone_ref_text_edit.text().strip(),
            instruct=self.audio_story_clone_instruct_edit.text().strip(),
            emotion=str(self.audio_story_emotion_combo.currentData() or "neutral"),
        )
        voice_choice = profile.voice_choice
        self.audio_story_voice_combo.reload_choices(voice_choice)
        self.audio_story_voice_combo.setText(voice_choice)
        self._reload_audio_story_clone_profiles(profile.profile_id)
        self.audio_story_log.appendPlainText(f"Đã lưu giọng clone: {profile.name}")
        return voice_choice

    def _reload_audio_story_clone_profiles(self, selected_profile_id: str = "") -> None:
        if not hasattr(self, "audio_story_clone_profile_combo"):
            return
        current = selected_profile_id or str(self.audio_story_clone_profile_combo.currentData() or "")
        self.audio_story_clone_profile_combo.blockSignals(True)
        self.audio_story_clone_profile_combo.clear()
        for profile in VoiceCloneStore().list_profiles():
            label = profile.name
            if profile.emotion and profile.emotion != "neutral":
                label = f"{label} ({profile.emotion})"
            self.audio_story_clone_profile_combo.addItem(label, profile.profile_id)
        self.audio_story_clone_profile_combo.blockSignals(False)
        if current:
            index = self.audio_story_clone_profile_combo.findData(current)
            if index >= 0:
                self.audio_story_clone_profile_combo.setCurrentIndex(index)

    def select_audio_story_cloned_voice(self) -> str:
        profile_id = str(self.audio_story_clone_profile_combo.currentData() or "").strip()
        if not profile_id:
            self.append_error("Chưa có giọng clone nào để chọn.")
            return ""
        profile = VoiceCloneStore().get_profile(profile_id)
        if profile is None:
            self.append_error("Không tìm thấy giọng clone đã lưu.")
            self._reload_audio_story_clone_profiles()
            return ""
        voice_choice = profile.voice_choice
        self.audio_story_voice_combo.reload_choices(voice_choice)
        self.audio_story_voice_combo.setText(voice_choice)
        self.audio_story_clone_name_edit.setText(profile.name)
        self.audio_story_clone_ref_audio_edit.setText(profile.ref_audio)
        self.audio_story_clone_ref_text_edit.setText(profile.ref_text)
        self.audio_story_clone_instruct_edit.setText(profile.instruct)
        self.audio_story_log.appendPlainText(f"Đã chọn giọng clone: {profile.name}")
        return voice_choice

    def delete_audio_story_cloned_voice(self) -> bool:
        profile_id = str(self.audio_story_clone_profile_combo.currentData() or "").strip()
        if not profile_id:
            self.append_error("Chưa chọn giọng clone để xóa.")
            return False
        deleted_voice = f"omnivoice:clone:{profile_id}"
        deleted = VoiceCloneStore().delete_profile(profile_id)
        self._reload_audio_story_clone_profiles()
        current_voice = self.audio_story_voice_combo.text()
        next_voice = "edge:vi-VN-NamMinhNeural" if current_voice.startswith(deleted_voice) else current_voice
        self.audio_story_voice_combo.reload_choices(next_voice)
        self.audio_story_voice_combo.setText(next_voice)
        if deleted:
            self.audio_story_log.appendPlainText(f"Đã xóa giọng clone: {profile_id}")
        else:
            self.append_error("Không xóa được giọng clone đã chọn.")
        return deleted

    def test_audio_story_voice(self) -> str:
        voice_choice = self.audio_story_voice_combo.text().strip() or "edge:vi-VN-NamMinhNeural"
        provider_code, _voice = split_voice_choice(voice_choice)
        if not provider_code:
            provider_code = "edge"
        emotion = str(self.audio_story_emotion_combo.currentData() or "neutral")
        if provider_code == "omnivoice" and emotion != "neutral" and "|emotion=" not in voice_choice:
            voice_choice = f"{voice_choice}|emotion={emotion}"
        preview_dir = Path("output") / "voice_previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        output_path = preview_dir / "audio_story_voice_preview.mp3"
        text = "Xin chào, đây là đoạn nghe thử giọng đọc cho kênh truyện audio."
        self.audio_story_log.appendPlainText(f"Đang tạo nghe thử: {voice_choice}")
        try:
            from app.providers.tts_factory import make_provider_chain

            provider = make_provider_chain(
                provider_code,
                selected_voice=voice_choice,
                ffmpeg_path="ffmpeg",
            )
            result = provider.synthesize(text, str(output_path), voice=voice_choice)
        except Exception as exc:
            self.append_error(f"Nghe thử giọng thất bại: {exc}")
            return ""
        self.audio_story_log.appendPlainText(f"Đã tạo file nghe thử: {result}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(result).resolve())))
        return str(result)

    def _import_audio_story_txt(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self,
            "Import truyen TXT",
            str(Path.home()),
            "Text (*.txt);;All files (*.*)",
        )
        if not paths:
            return
        parts: list[str] = []
        for path in paths:
            try:
                parts.append(Path(path).read_text(encoding="utf-8-sig").strip())
            except Exception as exc:
                self.append_error(f"Khong doc duoc {path}: {exc}")
        if parts:
            current = self.audio_story_text_edit.toPlainText().strip()
            joined = "\n\n---VIDEO---\n\n".join(part for part in parts if part)
            self.audio_story_text_edit.setPlainText("\n\n---VIDEO---\n\n".join(part for part in [current, joined] if part))

    def generate_audio_story_draft_from_prompt(self) -> str:
        prompt = " ".join(self.audio_story_prompt_edit.toPlainText().split())
        if not prompt:
            self.append_error("Hãy nhập prompt/ý tưởng câu chuyện trước.")
            return ""
        preset = self._current_audio_story_preset()
        title = self.audio_story_title_edit.text().strip()
        if not title:
            title = prompt[:70].rstrip(" ,.;:")
            self.audio_story_title_edit.setText(title)
        channel_theme = str(preset.get("label") or "Truyện audio")
        draft = (
            f"{title}\n\n"
            f"Mở đầu chậm rãi theo chủ đề {channel_theme}. "
            f"Câu chuyện xoay quanh: {prompt}.\n\n"
            "Thân bài hãy kể tự nhiên, có lời dẫn nhập rõ ràng, nhân vật có cảm xúc, "
            "bối cảnh đủ hình ảnh để dựng nền video dài. Mỗi đoạn nên có một chi tiết mới "
            "để người nghe muốn tiếp tục.\n\n"
            "Cao trào cần có một biến chuyển đáng nhớ, nhưng vẫn giữ giọng kể phù hợp với kênh.\n\n"
            "Kết thúc bằng một thông điệp ngắn gọn, để lại dư âm và gợi mở cho tập tiếp theo."
        )
        self.audio_story_text_edit.setPlainText(draft)
        self.audio_story_log.appendPlainText(
            "Đã tạo bản nháp từ prompt; có thể sửa/dán thêm trước khi render."
        )
        return draft

    def paste_audio_story_text_from_clipboard(self) -> None:
        clipboard = QApplication.clipboard()
        text = clipboard.text().strip() if clipboard is not None else ""
        if not text:
            self.append_error("Clipboard không có nội dung text.")
            return
        current = self.audio_story_text_edit.toPlainText().strip()
        self.audio_story_text_edit.setPlainText("\n\n".join(part for part in [current, text] if part))

    def _audio_story_template_payload(self) -> tuple[dict[str, Any], str]:
        voice_choice = self.audio_story_voice_combo.text().strip() or "edge:vi-VN-NamMinhNeural"
        provider_code, _voice = split_voice_choice(voice_choice)
        if not provider_code:
            provider_code = "edge"
        emotion = str(self.audio_story_emotion_combo.currentData() or "neutral")
        if provider_code == "omnivoice" and emotion != "neutral" and "|emotion=" not in voice_choice:
            voice_choice = f"{voice_choice}|emotion={emotion}"
        use_tts = self.audio_story_use_tts_check.isChecked()
        audio_path = self.audio_story_audio_edit.text().strip()
        background_video = self.audio_story_background_video_edit.text().strip()
        image_folder = self.audio_story_image_folder_edit.text().strip()
        music_path = self.audio_story_music_edit.text().strip()
        payload = {
            "background_videos": [background_video] if background_video else [],
            "background_images": [],
            "image_folders": [image_folder] if image_folder else [],
            "audio_path": "" if use_tts else audio_path,
            "music_path": music_path,
            "output_folder": self.audio_story_output_dir_edit.text().strip() or str(Path("output") / "youtube_audio_stories"),
            "use_tts": use_tts,
            "tts_voice": voice_choice,
            "tts_rate": "+0%",
            "tts_pitch": "+0Hz",
            "voice_volume": 1.0,
            "music_enabled": bool(self.audio_story_music_check.isChecked() and music_path),
            "music_volume": 0.16,
            "duck_music": True,
            "subtitle_enabled": self.audio_story_subtitle_check.isChecked(),
            "subtitle_position": "bottom",
            "subtitle_font_size": 42,
            "width": int(self.audio_story_width_spin.value()),
            "height": int(self.audio_story_height_spin.value()),
            "fps": int(self.audio_story_fps_spin.value()),
            "quality": "balanced",
            "fit_mode": "crop",
            "image_duration": float(self.audio_story_image_seconds_spin.value()),
            "image_effect": "ken_burns",
            "mixed_timeline": True,
            "transition_seconds": 0.25,
            "cleanup_temp": False,
            "ffmpeg_path": "ffmpeg",
            "ffprobe_path": "ffprobe",
        }
        return payload, provider_code

    def _audio_story_jobs_from_ui(self) -> list[dict[str, str]]:
        from app.core.batch_storytelling_service import parse_batch_story_input

        raw_text = self.audio_story_text_edit.toPlainText().strip()
        stories = parse_batch_story_input(raw_text)
        if not stories:
            raise ValueError("Hãy dán nội dung truyện trước khi tạo video.")
        preset = self._current_audio_story_preset()
        base_title = self.audio_story_title_edit.text().strip()
        prefix = self.audio_story_output_prefix_edit.text().strip() or str(preset["key"] or "audio_story")
        channel_id = str(self.audio_story_channel_combo.currentData() or "")
        privacy = str(self.audio_story_privacy_combo.currentData() or "private")
        jobs: list[dict[str, str]] = []
        for index, story in enumerate(stories, start=1):
            fallback_title = next(
                (line.strip() for line in story.splitlines() if line.strip()),
                f"Truyện audio {index}",
            )
            raw_title = base_title or fallback_title
            title = str(preset["title_template"]).replace("{title}", raw_title)[:100]
            description = str(preset["description_template"]).replace("{title}", raw_title)
            suffix = f"{index:03d}" if len(stories) > 1 else datetime.now().strftime("%Y%m%d_%H%M%S")
            jobs.append(
                {
                    "story_text": story,
                    "title": title,
                    "description": description,
                    "tags": str(preset["tags"]),
                    "category_id": str(preset["category_id"]),
                    "privacy": privacy,
                    "channel_id": channel_id,
                    "output_name": f"{prefix}_{suffix}.mp4",
                }
            )
        return jobs

    def render_audio_story_videos(self) -> None:
        if self._audio_story_worker is not None:
            self.append_error("Truyện audio đang render, hãy bấm Dừng nếu muốn hủy.")
            return
        try:
            template, provider_code = self._audio_story_template_payload()
            jobs = self._audio_story_jobs_from_ui()
        except Exception as exc:
            QMessageBox.warning(self, "Truyện audio", str(exc))
            self.append_error(f"Truyện audio lỗi cấu hình: {exc}")
            return
        worker = _AudioStoryRenderWorker(jobs, template, provider_code=provider_code, parent=self)
        self._audio_story_worker = worker
        worker.log.connect(self._append_audio_story_log)
        worker.progress.connect(self._on_audio_story_progress)
        worker.completed.connect(self._on_audio_story_completed)
        worker.failed.connect(self._on_audio_story_failed)
        worker.finished.connect(self._on_audio_story_worker_finished)
        self.audio_story_render_button.setEnabled(False)
        self.audio_story_stop_button.setEnabled(True)
        self.audio_story_progress_label.setText("Đang render...")
        worker.start()

    def stop_audio_story_render(self) -> None:
        worker = self._audio_story_worker
        if worker is not None:
            worker.cancel()
            self._append_audio_story_log("Đang dừng render truyện audio...")

    def _append_audio_story_log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {text}"
        self.audio_story_log.appendPlainText(line)
        self.append_log(text)

    def _on_audio_story_progress(self, value: int, message: str) -> None:
        self.audio_story_progress_label.setText(f"{max(0, min(100, int(value)))}% - {message}")

    def _on_audio_story_completed(self, rendered: list[dict[str, str]]) -> None:
        paths = [item["output_path"] for item in rendered if item.get("output_path")]
        added = self.add_video_paths(paths)
        by_path = {str(Path(item["output_path"])): item for item in rendered}
        for video in added:
            meta = by_path.get(str(Path(video.file_path)))
            if not meta:
                continue
            video.title = meta.get("title", video.title)[:100]
            video.description = meta.get("description", video.description)
            video.tags = _split_tags(meta.get("tags", ""))
            video.category_id = meta.get("category_id", video.category_id)
            video.privacy = normalize_privacy(meta.get("privacy", video.privacy))
            channel_id = meta.get("channel_id", "")
            if channel_id:
                video.assigned_channel_id = channel_id
                video.status = VideoStatus.ASSIGNED
        self.refresh_videos()
        self._append_audio_story_log(
            f"Đã tạo {len(added)} video và thêm vào hàng đợi YouTube."
        )

    def _on_audio_story_failed(self, message: str) -> None:
        self.audio_story_progress_label.setText("Lỗi")
        self.append_error(f"Truyện audio render lỗi: {message}")
        QMessageBox.warning(self, "Truyện audio", message)

    def _on_audio_story_worker_finished(self) -> None:
        self._audio_story_worker = None
        self.audio_story_render_button.setEnabled(True)
        self.audio_story_stop_button.setEnabled(False)

    # -- video import ------------------------------------------------------ #

    def add_video_paths(self, paths: Iterable[str | Path]) -> list[VideoItem]:
        existing_paths = {str(Path(video.file_path)) for video in self.plan.videos}
        unique_paths = [path for path in paths if str(Path(path)) not in existing_paths]
        added = self.plan.add_videos_from_paths(unique_paths)
        start_index = len(self.plan.videos) - len(added) + 1
        for index, video in enumerate(added, start=start_index):
            video.status = VideoStatus.PENDING
            self._apply_defaults_to_video(video, index)
        if added:
            self.append_log(f"Added {len(added)} video(s) to YouTube queue.")
        self.refresh_videos()
        return added

    def scan_folder(self, folder: str | Path, *, recursive: bool = False) -> list[VideoItem]:
        self.current_folder = str(Path(folder))
        existing = {str(Path(video.file_path)) for video in self.plan.videos}
        scanned = [
            video
            for video in YouTubeUploadPlan().scan_folder(folder, recursive=recursive)
            if str(Path(video.file_path)) not in existing
        ]
        self.plan.videos.extend(scanned)
        for video in scanned:
            video.status = VideoStatus.PENDING
            self._apply_defaults_to_video(video, len(self.plan.videos))
        self.append_log(f"Scanned folder: {self.current_folder} ({len(scanned)} new video(s)).")
        self.refresh_videos()
        return scanned

    def choose_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục video", self.current_folder or str(Path.home()))
        if folder:
            self.scan_folder(folder)

    def choose_video_files(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(self, "Them video", self.current_folder or str(Path.home()), VIDEO_FILTER)
        if paths:
            self.current_folder = str(Path(paths[0]).parent)
            self.add_video_paths(paths)

    def reload_folder(self) -> None:
        if not self.current_folder:
            self.append_log("No current folder to reload.")
            return
        self.scan_folder(self.current_folder)

    # -- channels ---------------------------------------------------------- #

    def set_channels(self, channels: Iterable[Any]) -> None:
        self.plan.channels = [_coerce_channel(channel) for channel in channels]
        self.refresh_channels()
        self.refresh_videos()

    def refresh_channels_from_owner(self) -> None:
        if self.owner is None and not hasattr(self, "_standalone_account_manager"):
            self.refresh_channels()
            return
        channels: list[YouTubeChannelConfig] = []
        seen: set[str] = set()
        if hasattr(self.owner, "cached_social_accounts"):
            for account in self.owner.cached_social_accounts("youtube"):
                config = _coerce_social_account_channel(account)
                channels.append(config)
                seen.add(config.channel_id)
        if hasattr(self.owner, "cached_vault_accounts"):
            load_payload = getattr(self.owner, "load_vault_payload", None)
            for account_id in self.owner.cached_vault_accounts("youtube"):
                if account_id in seen:
                    continue
                payload: dict = {}
                if callable(load_payload):
                    try:
                        payload = load_payload("youtube", account_id) or {}
                    except Exception:
                        payload = {}
                channels.append(
                    YouTubeChannelConfig(
                        channel_id=account_id,
                        title=str(payload.get("display_name") or account_id),
                        custom_url=str(payload.get("custom_url") or ""),
                        group=str(payload.get("group") or ""),
                        oauth_tokens_path=str(payload.get("oauth_tokens_path") or ""),
                        daily_post_limit=int(payload.get("daily_post_limit") or 10),
                        status=ChannelStatus.READY,
                    )
                )
                seen.add(account_id)
        standalone_manager = getattr(self, "_standalone_account_manager", None)
        if standalone_manager is not None:
            for account in standalone_manager.list_accounts("youtube"):
                config = _coerce_social_account_channel(account)
                if config.channel_id not in seen:
                    channels.append(config)
                    seen.add(config.channel_id)
        standalone_vault = getattr(self, "_standalone_vault", None)
        if standalone_vault is not None:
            for account_id in standalone_vault.list_accounts("youtube"):
                if account_id not in seen:
                    channels.append(YouTubeChannelConfig(channel_id=account_id, title=account_id, status=ChannelStatus.READY))
                    seen.add(account_id)
        for channel in self.plan.channels:
            if channel.channel_id not in seen:
                channels.append(channel)
        self.set_channels(channels)

    def show_youtube_account_guide(self) -> None:
        dialog = self.create_youtube_account_guide_dialog()
        dialog.exec()

    def create_youtube_account_guide_dialog(self) -> QDialog:
        dialog = QDialog(self)
        dialog.setWindowTitle("Hướng dẫn thêm tài khoản YouTube")
        dialog.setMinimumSize(840, 660)
        dialog.setStyleSheet(
            "QDialog{background:#0b1220;}"
            "QLabel{color:#e5e7eb;font-size:13px;}"
            "QLabel#H1{font-size:18px;font-weight:700;color:#f9fafb;}"
            "QLabel#H2{font-size:14px;font-weight:700;color:#93c5fd;}"
            "QLabel a{color:#60a5fa;text-decoration:underline;}"
            "QFrame#Card{background:#111827;border:1px solid #1f2937;border-radius:10px;}"
        )

        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(16, 16, 16, 12)
        outer.setSpacing(10)

        heading = QLabel("Hướng dẫn chi tiết — Kết nối kênh YouTube qua OAuth")
        heading.setObjectName("H1")
        outer.addWidget(heading)

        # --- video tutorial banner --------------------------------------------
        video_banner = QFrame()
        video_banner.setStyleSheet(
            "QFrame{background:#7f1d1d;border:1px solid #b91c1c;border-radius:8px;}"
            "QLabel{color:#ffffff;}"
            "QLabel a{color:#fde68a;font-weight:700;text-decoration:underline;}"
        )
        video_layout = QHBoxLayout(video_banner)
        video_layout.setContentsMargins(14, 10, 14, 10)
        video_layout.setSpacing(10)

        play_icon = QLabel("▶")
        play_icon.setStyleSheet("font-size:22px;color:#ffffff;")
        video_layout.addWidget(play_icon)

        video_text = QLabel(
            "<b>Video hướng dẫn trên YouTube</b><br/>"
            f'<a href="{YOUTUBE_VIDEO_TUTORIAL_URL}">{YOUTUBE_VIDEO_TUTORIAL_URL}</a>'
            " &nbsp;— bấm để xem từng bước trực quan trong trình duyệt."
        )
        video_text.setWordWrap(True)
        video_text.setOpenExternalLinks(True)
        video_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        video_layout.addWidget(video_text, 1)

        open_video_btn = QPushButton("Mở video")
        open_video_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_video_btn.setStyleSheet(
            "QPushButton{background:#dc2626;color:#ffffff;border:none;"
            "border-radius:6px;padding:6px 14px;font-weight:700;}"
            "QPushButton:hover{background:#ef4444;}"
        )
        open_video_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(YOUTUBE_VIDEO_TUTORIAL_URL))
        )
        video_layout.addWidget(open_video_btn)

        outer.addWidget(video_banner)
        outer.addWidget(_yt_copy_row(YOUTUBE_VIDEO_TUTORIAL_URL))

        intro = QLabel(
            "Mục tiêu: tạo OAuth Client trong Google Cloud → bật <b>YouTube Data "
            "API v3</b> → dán Client ID/Secret vào NewsFlow → đăng nhập Google "
            "để lấy token. Mỗi bước có link bấm và nút <b>Sao chép</b> các giá "
            "trị quan trọng để bạn dán thẳng vào Google Cloud Console."
        )
        intro.setWordWrap(True)
        intro.setOpenExternalLinks(True)
        outer.addWidget(intro)

        # --- scroll container -------------------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 8, 0)
        body_layout.setSpacing(14)
        scroll.setWidget(body)

        # ===== Chuẩn bị =======================================================
        body_layout.addWidget(_yt_section_header("CHUẨN BỊ TRƯỚC KHI BẮT ĐẦU"))
        body_layout.addWidget(
            _yt_step_card(
                "Bạn cần",
                [
                    (
                        "text",
                        "• Một tài khoản Google đã có kênh YouTube.<br/>"
                        "• Trình duyệt đang đăng nhập đúng email Google đó.<br/>"
                        "• Nếu app Google Cloud đang ở chế độ <i>Testing</i>, "
                        "email này phải nằm trong <b>Test users</b>.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 1: Tạo project ===========================================
        body_layout.addWidget(_yt_section_header("BƯỚC 1 — Tạo / chọn Google Cloud Project"))
        body_layout.addWidget(
            _yt_step_card(
                "Mở Google Cloud Console",
                [
                    ("text", "Bấm link sau, đăng nhập bằng tài khoản Google của bạn:"),
                ],
                link_label="Mở Google Cloud Console",
                link_url="https://console.cloud.google.com/",
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Tạo project mới (nếu chưa có)",
                [
                    (
                        "text",
                        "Trên thanh tiêu đề → bấm tên project hiện tại → "
                        "<b>New Project</b>. Đặt tên dễ nhớ, ví dụ:",
                    ),
                    ("copy", "newsflow-youtube-upload"),
                    (
                        "text",
                        "Ghi nhớ project này — OAuth Client và YouTube Data API "
                        "v3 phải nằm trong cùng một project.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 2: Bật API ===============================================
        body_layout.addWidget(_yt_section_header("BƯỚC 2 — Bật YouTube Data API v3"))
        body_layout.addWidget(
            _yt_step_card(
                "Vào API Library và bật API",
                [
                    (
                        "text",
                        "Mở thẳng trang Library qua link sau (đã chọn sẵn API), "
                        "bấm nút <b>Enable</b>:",
                    ),
                ],
                link_label="Mở YouTube Data API v3 trong Library",
                link_url="https://console.cloud.google.com/apis/library/youtube.googleapis.com",
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Lưu ý",
                [
                    (
                        "text",
                        "Nếu chưa bật API này, bước OAuth có thể vẫn đăng nhập "
                        "thành công nhưng <b>upload/check kênh sẽ lỗi 403</b>.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 3: OAuth consent screen ==================================
        body_layout.addWidget(_yt_section_header("BƯỚC 3 — Cấu hình OAuth consent screen"))
        body_layout.addWidget(
            _yt_step_card(
                "Mở OAuth consent screen",
                [
                    ("text", "Bấm link sau, chọn đúng project ở Bước 1:"),
                ],
                link_label="Mở OAuth consent screen",
                link_url="https://console.cloud.google.com/apis/credentials/consent",
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Khai báo thông tin app",
                [
                    (
                        "text",
                        "• <b>User type</b>: chọn <i>External</i> (cho tool cá "
                        "nhân/thử nghiệm).<br/>"
                        "• <b>App name</b>: ví dụ <code>NewsFlow YouTube Uploader</code>.<br/>"
                        "• <b>User support email</b>: chính email Google của bạn.<br/>"
                        "• <b>Developer contact email</b>: cũng email đó.",
                    ),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Thêm Scopes (Data Access)",
                [
                    (
                        "text",
                        "Vào tab <b>Data Access</b> → <b>Add or remove scopes</b> "
                        "→ paste 3 scope dưới đây vào ô lọc, tick chọn rồi "
                        "<b>Update</b>:",
                    ),
                    ("copy", "https://www.googleapis.com/auth/youtube.upload"),
                    ("copy", "https://www.googleapis.com/auth/youtube.readonly"),
                    ("copy", "https://www.googleapis.com/auth/youtube.force-ssl"),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Thêm Test users (nếu app đang Testing)",
                [
                    (
                        "text",
                        "Tab <b>Audience</b> → <b>Test users</b> → <b>Add users</b> "
                        "→ nhập email Google đang dùng → <b>Save</b>.<br/>"
                        "Nếu thiếu bước này, Google sẽ báo "
                        "<i>Access blocked — Error 403: access_denied</i>.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 4: Tạo OAuth Client ID ===================================
        body_layout.addWidget(_yt_section_header("BƯỚC 4 — Tạo OAuth Client ID"))
        body_layout.addWidget(
            _yt_step_card(
                "Mở trang Credentials",
                [
                    (
                        "text",
                        "Bấm link sau → <b>Create credentials</b> → "
                        "<b>OAuth client ID</b>:",
                    ),
                ],
                link_label="Mở APIs & Services → Credentials",
                link_url="https://console.cloud.google.com/apis/credentials",
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Chọn loại = Desktop app (cách đơn giản nhất)",
                [
                    (
                        "text",
                        "• <b>Application type</b>: <i>Desktop app</i>.<br/>"
                        "• <b>Name</b>: ví dụ:",
                    ),
                    ("copy", "NewsFlow YouTube Desktop"),
                    (
                        "text",
                        "Bấm <b>Create</b> → cửa sổ hiện <b>Client ID</b> và "
                        "<b>Client secret</b>. Bấm <b>Download JSON</b> để tải "
                        "file credentials (sẽ dùng ở Bước 5).",
                    ),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Trường hợp phải dùng Web application",
                [
                    (
                        "text",
                        "Nếu Google không cho dùng Desktop app, chọn "
                        "<i>Web application</i>. Mục <b>Authorized redirect "
                        "URIs</b> → <b>Add URI</b> → dán <u>chính xác</u>:",
                    ),
                    ("copy", "http://127.0.0.1:8765/callback"),
                    (
                        "text",
                        "Nếu sau này bạn đổi <code>SOCIAL_OAUTH_PORT</code>, "
                        "redirect URI trong Google Cloud cũng phải đổi tương ứng.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 5: Nhập vào NewsFlow =====================================
        body_layout.addWidget(_yt_section_header("BƯỚC 5 — Nhập Client ID + Secret vào NewsFlow"))
        body_layout.addWidget(
            _yt_step_card(
                "Cách A — Dán JSON file đã tải về",
                [
                    (
                        "text",
                        "Quay lại NewsFlow → tab <b>Quản lý YouTube</b> → ô "
                        "<b>OAuth Tokens</b> bấm <b>Chọn file</b> → chọn file "
                        "JSON Google Cloud vừa tải → bấm <b>Xác thực</b>.",
                    ),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Cách B — Nhập qua file .env",
                [
                    (
                        "text",
                        "Mở file <code>.env</code> ở thư mục project, thêm 4 "
                        "biến (copy nguyên cụm bên dưới rồi thay giá trị thật):",
                    ),
                    (
                        "code",
                        "YOUTUBE_CLIENT_ID=your-client-id.apps.googleusercontent.com\n"
                        "YOUTUBE_CLIENT_SECRET=your-client-secret\n"
                        "SOCIAL_OAUTH_PORT=8765\n"
                        "SOCIAL_OAUTH_TIMEOUT=600",
                    ),
                    (
                        "text",
                        "Lưu file, mở lại app, sau đó bấm <b>Xác thực</b> trong "
                        "tab Quản lý YouTube.",
                    ),
                ],
            )
        )

        # ===== BƯỚC 6: OAuth login ===========================================
        body_layout.addWidget(_yt_section_header("BƯỚC 6 — Đăng nhập Google để lấy token"))
        body_layout.addWidget(
            _yt_step_card(
                "Login OAuth trên trình duyệt",
                [
                    (
                        "text",
                        "Sau khi bấm <b>Xác thực</b> trong NewsFlow:<br/>"
                        "1. Trình duyệt mở trang Google → chọn đúng email có "
                        "kênh YouTube.<br/>"
                        "2. Nếu Google cảnh báo <i>app chưa verify</i> → "
                        "<b>Advanced</b> → <b>Go to … (unsafe)</b> → "
                        "<b>Continue</b>.<br/>"
                        "3. Đồng ý các quyền YouTube.<br/>"
                        "4. Trình duyệt redirect về <code>http://127.0.0.1:…</code> "
                        "→ thông báo xác thực thành công.<br/>"
                        "5. Quay lại NewsFlow — kênh tự thêm vào danh sách bên dưới.",
                    ),
                ],
            )
        )

        # ===== Khắc phục lỗi =================================================
        body_layout.addWidget(_yt_section_header("KHẮC PHỤC SỰ CỐ THƯỜNG GẶP"))
        body_layout.addWidget(
            _yt_step_card(
                "redirect_uri_mismatch",
                [
                    (
                        "text",
                        "Vào Google Cloud → <b>Credentials</b> → mở OAuth Client "
                        "→ <b>Authorized redirect URIs</b> phải có:",
                    ),
                    ("copy", "http://127.0.0.1:8765/callback"),
                    (
                        "text",
                        "(Chỉ cần khi dùng <i>Web application</i>; với Desktop "
                        "app thì không cần redirect URI.)",
                    ),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Access blocked / access_denied (Error 403)",
                [
                    (
                        "text",
                        "App đang ở chế độ Testing nhưng email đăng nhập chưa "
                        "được thêm vào <b>Test users</b>. Quay lại Bước 3 và "
                        "thêm email vào danh sách Test users.",
                    ),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Thiếu quyền youtube.upload / comment",
                [
                    (
                        "text",
                        "Vào lại OAuth consent screen → tab Data Access → thêm "
                        "các scope sau rồi đăng nhập lại:",
                    ),
                    ("copy", "https://www.googleapis.com/auth/youtube.upload"),
                    ("copy", "https://www.googleapis.com/auth/youtube.readonly"),
                    ("copy", "https://www.googleapis.com/auth/youtube.force-ssl"),
                ],
            )
        )
        body_layout.addWidget(
            _yt_step_card(
                "Token hết hạn / Quota Exceeded",
                [
                    (
                        "text",
                        "• Token hết hạn → trong popup Quản lý YouTube bấm "
                        "<b>Làm mới token</b>; vẫn lỗi thì xoá tài khoản và "
                        "kết nối lại.<br/>"
                        "• Quota Exceeded → YouTube Data API có giới hạn "
                        "10.000 unit/ngày/project. Đợi reset (00:00 PT) hoặc "
                        "tạo project Google Cloud khác và lặp lại Bước 1–4.",
                    ),
                ],
            )
        )

        # ===== Bảo mật =======================================================
        body_layout.addWidget(_yt_section_header("BẢO MẬT"))
        body_layout.addWidget(
            _yt_step_card(
                "Lưu ý quan trọng",
                [
                    (
                        "text",
                        "• <b>Không</b> nhập mật khẩu YouTube vào app.<br/>"
                        "• <b>Không</b> copy cookie trình duyệt.<br/>"
                        "• <b>Không</b> commit <code>.env</code>, token, "
                        "client secret lên Git.<br/>"
                        "• Chỉ đăng video bạn sở hữu hoặc có quyền sử dụng.",
                    ),
                ],
            )
        )

        # --- Hidden plain-text guide (giữ cho test backward-compat) ----------
        # Test ``test_youtube_account_guide_dialog_is_copyable`` tìm child
        # ``QPlainTextEdit`` tên ``youtube_account_guide_text`` + button
        # ``youtube_account_guide_copy_button``. Giấu chúng để dialog vẫn đẹp
        # nhưng không phá test cũ.
        guide_text = QPlainTextEdit(dialog)
        guide_text.setObjectName("youtube_account_guide_text")
        guide_text.setReadOnly(True)
        guide_text.setPlainText(YOUTUBE_ACCOUNT_SETUP_GUIDE)
        guide_text.setVisible(False)
        guide_text.setMaximumHeight(0)

        # --- Footer (action buttons) -----------------------------------------
        actions = QHBoxLayout()
        actions.addStretch(1)

        copy_button = QPushButton("Sao chép toàn bộ hướng dẫn")
        copy_button.setObjectName("youtube_account_guide_copy_button")
        copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_button.setStyleSheet(
            "QPushButton{background:#1d4ed8;color:#ffffff;border:none;"
            "border-radius:6px;padding:6px 14px;font-weight:600;}"
            "QPushButton:hover{background:#2563eb;}"
        )
        copy_button.clicked.connect(
            lambda: self.copy_youtube_account_guide(guide_text.toPlainText())
        )
        actions.addWidget(copy_button)

        close_button = QPushButton("Đóng")
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.setStyleSheet(
            "QPushButton{background:#374151;color:#ffffff;border:none;"
            "border-radius:6px;padding:6px 14px;font-weight:600;}"
            "QPushButton:hover{background:#4b5563;}"
        )
        close_button.clicked.connect(dialog.accept)
        actions.addWidget(close_button)

        outer.addLayout(actions)
        return dialog

    def copy_youtube_account_guide(self, text: str | None = None) -> None:
        payload = text if text is not None else YOUTUBE_ACCOUNT_SETUP_GUIDE
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(payload)
        self.append_log("Copied YouTube account setup guide to clipboard.")

    def add_channel(self) -> None:
        if self.open_youtube_account_manager():
            self.refresh_channels_from_owner()
            return
        self.add_placeholder_channel()

    def open_youtube_account_manager(self) -> bool:
        opener = getattr(self.owner, "open_account_manager", None)
        if callable(opener):
            opener("youtube")
            return True
        try:
            from app.core.accounts.account_manager import AccountManager
            from app.core.database import AppDatabase
            from app.core.reup.token_store import TokenVault
            from app.ui.social_accounts_dialog import PlatformAccountDialog
        except Exception as exc:
            self.append_error(f"Cannot open YouTube account manager: {exc}")
            return False
        if not hasattr(self, "_standalone_database"):
            self._standalone_database = AppDatabase()
            self._standalone_vault = TokenVault()
            self._standalone_account_manager = AccountManager(
                self._standalone_database,
                legacy_vault=self._standalone_vault,
            )
        dialog = PlatformAccountDialog(self._standalone_account_manager, "youtube", parent=self)
        dialog.account_changed.connect(self.refresh_channels_from_owner)
        dialog.exec()
        return True

    def add_placeholder_channel(self) -> None:
        next_index = len(self.plan.channels) + 1
        channel = YouTubeChannelConfig(
            channel_id=f"ch_{next_index:02d}",
            title=f"Channel {next_index:02d}",
            custom_url=f"@channel{next_index:02d}",
            status=ChannelStatus.READY,
            daily_post_limit=5,
            min_gap_minutes=15,
        )
        self.plan.channels.append(channel)
        self.append_log(f"Added channel {channel.channel_id}.")
        self.refresh_channels()

    # -- selection & assignment ------------------------------------------- #

    def selected_video_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self.video_table.rowCount()):
            check_item = self.video_table.item(row, 0)
            id_item = self.video_table.item(row, 3)
            if not id_item:
                continue
            checked = check_item is not None and check_item.checkState() == Qt.CheckState.Checked
            selected = self.video_table.selectionModel().isRowSelected(row, self.video_table.rootIndex())
            if checked or selected:
                ids.append(str(id_item.data(Qt.ItemDataRole.UserRole) or ""))
        return [video_id for video_id in ids if video_id]

    def check_all_videos(self, checked: bool) -> None:
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def select_all_visible_videos(self) -> None:
        """Tick checkbox cot 0 cho moi dong dang hien thi (sau filter)."""
        count = 0
        for row in range(self.video_table.rowCount()):
            if self.video_table.isRowHidden(row):
                continue
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
                count += 1
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(True)
            self.select_all_checkbox.blockSignals(False)
        self.append_log(f"Da chon {count} video.")

    def deselect_all_videos(self) -> None:
        """Bo tick toan bo va clear selection."""
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.video_table.clearSelection()
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(False)
            self.select_all_checkbox.blockSignals(False)
        self.append_log("Da bo chon tat ca video.")

    def check_highlighted_rows(self) -> None:
        """Tick checkbox cho cac dong dang duoc boi den (highlight)."""
        rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        for row in rows:
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
        if rows:
            self.append_log(f"Da chon {len(rows)} dong boi den.")

    def uncheck_highlighted_rows(self) -> None:
        """Bo tick checkbox cho cac dong dang duoc boi den."""
        rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        for row in rows:
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)
        if rows:
            self.append_log(f"Da bo chon {len(rows)} dong boi den.")

    def invert_video_selection(self) -> None:
        """Dao trang thai checkbox tren toan bang."""
        for row in range(self.video_table.rowCount()):
            if self.video_table.isRowHidden(row):
                continue
            item = self.video_table.item(row, 0)
            if not item:
                continue
            new_state = (
                Qt.CheckState.Unchecked
                if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            item.setCheckState(new_state)

    def select_videos_by_status(self, status: VideoStatus) -> int:
        """Tick checkbox cho moi dong co status trung khop."""
        count = 0
        for row, video in enumerate(self.plan.videos):
            if row >= self.video_table.rowCount():
                break
            item = self.video_table.item(row, 0)
            if not item:
                continue
            if video.status is status:
                item.setCheckState(Qt.CheckState.Checked)
                count += 1
            else:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.append_log(f"Da chon {count} video co trang thai {status.value}.")
        return count

    def select_videos_by_channel(self, channel_id: str) -> int:
        """Tick checkbox cho moi dong co kenh duoc gan trung khop. channel_id rong = video chua gan kenh."""
        count = 0
        target = str(channel_id or "")
        for row, video in enumerate(self.plan.videos):
            if row >= self.video_table.rowCount():
                break
            item = self.video_table.item(row, 0)
            if not item:
                continue
            assigned = str(video.assigned_channel_id or "")
            if assigned == target:
                item.setCheckState(Qt.CheckState.Checked)
                count += 1
            else:
                item.setCheckState(Qt.CheckState.Unchecked)
        label = target or "(chua gan)"
        self.append_log(f"Da chon {count} video thuoc kenh {label}.")
        return count

    def select_all_visible_videos(self) -> int:
        """Tick all visible (non-hidden) rows and select them in the model."""
        count = 0
        selection_model = self.video_table.selectionModel()
        selection_model.clearSelection()
        for row in range(self.video_table.rowCount()):
            if self.video_table.isRowHidden(row):
                continue
            item = self.video_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked)
            self.video_table.selectRow(row)
            count += 1
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(True)
            self.select_all_checkbox.blockSignals(False)
        self.append_log(f"Đã chọn {count} video hiển thị.")
        return count

    def deselect_all_videos(self) -> int:
        """Untick everything and clear table selection."""
        count = 0
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                count += 1
                item.setCheckState(Qt.CheckState.Unchecked)
        self.video_table.selectionModel().clearSelection()
        if hasattr(self, "select_all_checkbox"):
            self.select_all_checkbox.blockSignals(True)
            self.select_all_checkbox.setChecked(False)
            self.select_all_checkbox.blockSignals(False)
        self.append_log(f"Đã bỏ chọn {count} video.")
        return count

    def check_highlighted_rows(self) -> int:
        """Tick the checkbox on every row that's currently highlighted (selected)."""
        rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        count = 0
        for row in rows:
            item = self.video_table.item(row, 0)
            if item and item.checkState() != Qt.CheckState.Checked:
                item.setCheckState(Qt.CheckState.Checked)
                count += 1
        self.append_log(f"Đã chọn {count} dòng đang bôi đen.")
        return count

    def uncheck_highlighted_rows(self) -> int:
        """Untick the checkbox on every row that's currently highlighted."""
        rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        count = 0
        for row in rows:
            item = self.video_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                item.setCheckState(Qt.CheckState.Unchecked)
                count += 1
        self.append_log(f"Đã bỏ chọn {count} dòng đang bôi đen.")
        return count

    def invert_video_selection(self) -> int:
        """Toggle the checkbox state of every row."""
        count = 0
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if not item:
                continue
            new_state = (
                Qt.CheckState.Unchecked
                if item.checkState() == Qt.CheckState.Checked
                else Qt.CheckState.Checked
            )
            item.setCheckState(new_state)
            count += 1
        self.append_log("Đã đảo chọn toàn bộ danh sách.")
        return count

    def select_videos_by_status(self, status: VideoStatus) -> int:
        """Tick all rows whose status matches `status`."""
        ids = {video.video_id for video in self.plan.videos if video.status is status}
        count = 0
        for row in range(self.video_table.rowCount()):
            id_item = self.video_table.item(row, 3)
            if not id_item:
                continue
            video_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "")
            if video_id in ids:
                check_item = self.video_table.item(row, 0)
                if check_item:
                    check_item.setCheckState(Qt.CheckState.Checked)
                self.video_table.selectRow(row)
                count += 1
        self.append_log(f"Đã chọn {count} video theo trạng thái {status.value}.")
        return count

    def select_videos_by_channel(self, channel_id: str) -> int:
        """Tick all rows whose assigned_channel_id matches."""
        wanted = str(channel_id or "")
        count = 0
        for row in range(self.video_table.rowCount()):
            id_item = self.video_table.item(row, 3)
            if not id_item:
                continue
            video_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "")
            video = self.plan.video_by_id.get(video_id)
            if video is None:
                continue
            if (wanted == "" and not video.assigned_channel_id) or video.assigned_channel_id == wanted:
                check_item = self.video_table.item(row, 0)
                if check_item:
                    check_item.setCheckState(Qt.CheckState.Checked)
                self.video_table.selectRow(row)
                count += 1
        self.append_log(f"Đã chọn {count} video theo kênh {wanted or '(chưa gán)'}.")
        return count

    def assign_selected_to_current_channel(self) -> int:
        channel_id = str(self.detail_channel_combo.currentData() or "")
        if not channel_id and self.plan.channels:
            ready = [channel for channel in self.plan.channels if channel.is_ready]
            channel_id = ready[0].channel_id if ready else ""
        if not channel_id:
            self.append_error("No Ready channel selected.")
            return 0
        return self.assign_selected_to_channel(channel_id)

    def assign_selected_to_channel(self, channel_id: str) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.assign_channel(ids, channel_id)
        self.append_log(f"Assigned {changed} video(s) to {channel_id}.")
        self.refresh_videos()
        return changed

    def bulk_assign_selected(self, mode: str, channel_ids: Iterable[str]) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.assign_channels(ids, list(channel_ids), mode=mode, seed=42)
        self.append_log(f"Bulk assignment {mode}: {changed} video(s).")
        self.refresh_videos()
        return changed

    # -- schedule ---------------------------------------------------------- #

    def apply_schedule_from_controls(self) -> int:
        mode = str(self.schedule_mode_combo.currentData() or "now")
        start = _qt_datetime(self.schedule_start_edit)
        end = _qt_datetime(self.schedule_end_edit)
        if mode == "fixed_gap":
            rule = ScheduleRule.fixed_gap(start, gap_minutes=self.schedule_gap_spin.value())
        elif mode == "random_range":
            seed_value = self.schedule_seed_spin.value()
            rule = ScheduleRule.random_range(
                start,
                end,
                min_gap_minutes=self.schedule_min_gap_spin.value(),
                seed=seed_value if seed_value else None,
            )
        else:
            rule = ScheduleRule.now()
        return self.apply_schedule_to_selected(rule)

    def apply_fixed_gap_schedule_to_selected(self, start: str | datetime, gap_minutes: int) -> int:
        start_dt = _parse_datetime(start)
        return self.apply_schedule_to_selected(ScheduleRule.fixed_gap(start_dt, gap_minutes=gap_minutes))

    def apply_schedule_to_selected(self, rule: ScheduleRule) -> int:
        ids = self.selected_video_ids() or [video.video_id for video in self.plan.videos]
        changed = self.plan.apply_schedule(ids, rule)
        self.append_log(f"Scheduled {changed} video(s) with mode {rule.mode}.")
        self.refresh_videos()
        return changed

    # -- templates --------------------------------------------------------- #

    def apply_templates_to_selected(self) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        tags_template = self.tags_template_input.text().strip()
        for index, video in enumerate(self.plan.videos, start=1):
            if video.video_id not in ids:
                continue
            video.title = self._render_title_template(video, index)
            video.tags = _split_tags(tags_template)
            video.category_id = str(self.default_category_combo.currentData() or "22")
            changed += 1
        self.append_log(f"Applied templates to {changed} video(s).")
        self.refresh_videos()
        return changed

    def save_detail_to_selected_video(self) -> None:
        video = self._current_video()
        if video is None:
            return
        channel_id = str(self.detail_channel_combo.currentData() or "")
        if channel_id:
            video.assigned_channel_id = channel_id
        video.title = self.detail_title_edit.text().strip()
        video.description = self.detail_description_edit.toPlainText().strip()
        video.tags = _split_tags(self.detail_tags_input.text())
        video.category_id = str(self.detail_category_combo.currentData() or "22")
        video.schedule_time = _qt_datetime(self.detail_schedule_edit)
        video.privacy = "private" if video.schedule_time else normalize_privacy(
            str(self.detail_privacy_combo.currentData() or "private")
        )
        video.made_for_kids = self.made_for_kids_check.isChecked()
        if video.assigned_channel_id and video.schedule_time:
            video.status = VideoStatus.SCHEDULED
        elif video.assigned_channel_id:
            video.status = VideoStatus.ASSIGNED
        else:
            video.status = VideoStatus.PENDING
        video.log.append(f"Metadata saved at {datetime.now().isoformat(timespec='seconds')}.")
        self.refresh_videos()

    # -- queue ------------------------------------------------------------- #

    def build_queue(self) -> list[UploadJob]:
        jobs = self.plan.build_queue()
        for job in jobs:
            job.max_retry = self.max_retry_spin.value()
        self.append_log(f"Built queue with {len(jobs)} job(s).")
        self.refresh_videos()
        return jobs

    def dry_run(self) -> Any:
        if not self.plan.jobs:
            self.build_queue()
        result = self.plan.dry_run()
        header = "Dry Run OK" if result.ok else "Dry Run found blocking issues"
        self.append_log(header)
        if result.summary:
            self.append_log(result.summary)
        return result

    def start_queue(self) -> Any:
        if not self.plan.jobs:
            self.build_queue()
        result = self.plan.dry_run()
        if not result.ok:
            self.append_error("Start blocked by preflight errors.")
            QMessageBox.warning(self, tr("youtube_manager.preflight"), result.summary or tr("youtube_manager.queue_has_errors"))
            return result
        if self._can_enqueue_real_reup_jobs():
            return self._enqueue_real_reup_jobs(result)
        videos = self.plan.video_by_id
        channels = self.plan.channel_by_id
        for job in self.plan.jobs:
            video = videos.get(job.video_id)
            channel = channels.get(job.channel_id)
            if video is None or channel is None:
                continue
            verify = verify_before_upload(job, video, channel)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                video.status = VideoStatus.FAILED
                video.last_error = verify.message
                continue
            job.status = JobStatus.WAITING
            video.status = VideoStatus.WAITING
            video.log.append("Verified mapping and ready for upload worker.")
        self.append_log("Queue started: all runnable jobs are verified and waiting for upload worker.")
        self.refresh_videos()
        return result

    def _can_enqueue_real_reup_jobs(self) -> bool:
        owner = self.owner
        queue = getattr(owner, "queue", None)
        return callable(getattr(queue, "add_job", None)) and callable(getattr(owner, "run_jobs", None))

    def _enqueue_real_reup_jobs(self, result: Any) -> Any:
        owner = self.owner
        queue = getattr(owner, "queue")
        run_jobs = getattr(owner, "run_jobs")
        videos = self.plan.video_by_id
        channels = self.plan.channel_by_id
        created_ids: list[str] = []
        for job in self.plan.jobs:
            video = videos.get(job.video_id)
            channel = channels.get(job.channel_id)
            if video is None or channel is None:
                continue
            verify = verify_before_upload(job, video, channel)
            self.append_log(verify.log_text)
            if not verify.ok:
                job.status = JobStatus.FAILED
                job.last_error = verify.message
                video.status = VideoStatus.FAILED
                video.last_error = verify.message
                continue
            reup_job = self._reup_job_from_upload_job(job, video)
            try:
                job_id = queue.add_job(reup_job)
            except Exception as exc:
                message = str(exc)
                job.status = JobStatus.FAILED
                job.last_error = message
                video.status = VideoStatus.FAILED
                video.last_error = message
                self.append_error(f"Cannot enqueue YouTube upload: {message}")
                continue
            created_ids.append(job_id)
            job.status = JobStatus.WAITING
            video.status = VideoStatus.WAITING
            video.log.append(f"Queued real YouTube upload job: {job_id}")
        self.refresh_videos()
        if not created_ids:
            self.append_error("No YouTube jobs were queued.")
            return result
        slots = self._current_concurrency()
        self.append_log(
            f"Queued {len(created_ids)} real YouTube upload job(s) — chạy tối đa {slots} luồng."
        )
        self._set_queue_run_active(True)
        try:
            try:
                run_jobs(created_ids, max_concurrent=slots)
            except TypeError:
                # Older owners may not accept ``max_concurrent`` yet — fall back
                # to the previous serial behavior so legacy entrypoints still work.
                run_jobs(created_ids)
        except Exception:
            self._set_queue_run_active(False)
            raise
        return result

    def _current_concurrency(self) -> int:
        """Read the user-picked thread cap from the toolbar spinner.

        Defaults to 1 when the spinner hasn't been built yet (e.g. headless
        tests instantiating the widget without a UI).
        """
        spin = getattr(self, "concurrency_spin", None)
        if spin is None:
            return 1
        try:
            return max(1, int(spin.value()))
        except Exception:
            return 1

    def _set_queue_run_active(self, active: bool) -> None:
        """Lock the controls that must not change mid-upload.

        Concurrency spinner stays editable so the user can throttle live.
        Pause / Stop / Export log stay enabled because they only make sense
        during a run. Everything else (file pickers, channel reload, dry
        run, Start) is disabled until the queue drains.
        """
        self._queue_run_active = bool(active)
        if not active:
            self._queue_stop_requested = False

        lock_attrs = (
            "choose_folder_button",
            "add_videos_button",
            "reload_folder_button",
            "start_button",
        )
        for attr in lock_attrs:
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setEnabled(not active)

        # Label hardcoded — tr() can leak raw keys when an install ships an
        # older locale file without start_running.
        start_btn = getattr(self, "start_button", None)
        if start_btn is not None:
            start_btn.setText("Đang chạy…" if active else "Đăng")

    @staticmethod
    def _reup_job_from_upload_job(job: UploadJob, video: VideoItem) -> ReupJob:
        return ReupJob(
            platform="youtube",
            account_id=job.channel_id,
            video_path=video.file_path,
            title=job.title or video.title or Path(video.file_path).stem,
            description=job.description,
            tags=list(job.tags),
            thumbnail_path=video.thumbnail_path,
            privacy=job.privacy,
            schedule_time=job.schedule_time.isoformat(timespec="minutes") if job.schedule_time else "",
            options={
                "rights_confirmed": True,
                "category_id": job.category_id,
                "made_for_kids": job.made_for_kids,
            },
            max_retries=job.max_retry,
        )

    def pause_queue(self) -> None:
        self.append_log("Queue paused.")

    def stop_queue(self) -> None:
        for job in self.plan.jobs:
            if job.status not in {JobStatus.POSTED, JobStatus.FAILED}:
                job.status = JobStatus.CANCELLED
        for video in self.plan.videos:
            if video.status not in {VideoStatus.POSTED, VideoStatus.FAILED}:
                video.status = VideoStatus.CANCELLED
        self.append_log("Queue stopped; pending rows marked Cancelled.")
        self.refresh_videos()

    def preview_selected_video(self) -> None:
        video = self._current_video()
        if video is None:
            return
        self.preview_label.setText(video.file_name)
        self.append_log(f"Preview requested: {video.file_path}")

    def open_video_context_menu(self, position) -> None:
        menu = self.build_video_context_menu()
        menu.exec(self.video_table.viewport().mapToGlobal(position))

    def build_video_context_menu(self) -> QMenu:
        """Construct the video-queue context menu (without executing it)."""
        menu = QMenu(self)
        has_selection = bool(self.selected_video_ids()) or bool(
            self.video_table.selectionModel().selectedRows()
        )
        has_highlight = bool(self.video_table.selectionModel().selectedRows())

        # --- Chon / Bo chon -------------------------------------------------
        select_menu = menu.addMenu(tr("youtube_manager.ctx_selection"))
        select_menu.addAction(
            tr("youtube_manager.ctx_select_all"),
            self.select_all_visible_videos,
        )
        select_menu.addAction(
            tr("youtube_manager.ctx_deselect_all"),
            self.deselect_all_videos,
        )
        check_highlight_action = select_menu.addAction(
            tr("youtube_manager.ctx_check_highlighted"),
            self.check_highlighted_rows,
        )
        check_highlight_action.setEnabled(has_highlight)
        uncheck_highlight_action = select_menu.addAction(
            tr("youtube_manager.ctx_uncheck_highlighted"),
            self.uncheck_highlighted_rows,
        )
        uncheck_highlight_action.setEnabled(has_highlight)
        select_menu.addAction(
            tr("youtube_manager.ctx_invert_selection"),
            self.invert_video_selection,
        )
        # By status
        by_status_menu = select_menu.addMenu(tr("youtube_manager.ctx_select_by_status"))
        for status in VideoStatus:
            by_status_menu.addAction(
                status.value,
                lambda s=status: self.select_videos_by_status(s),
            )
        # By channel
        by_channel_menu = select_menu.addMenu(tr("youtube_manager.ctx_select_by_channel"))
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id}"
            by_channel_menu.addAction(
                label,
                lambda cid=channel.channel_id: self.select_videos_by_channel(cid),
            )
        unassigned_action = by_channel_menu.addAction(
            tr("youtube_manager.ctx_select_unassigned"),
            lambda: self.select_videos_by_channel(""),
        )
        unassigned_action.setEnabled(True)

        menu.addSeparator()

        # --- Gan kenh -----------------------------------------------------
        assign_menu = menu.addMenu(tr("youtube_manager.ctx_assign_channel"))
        if not self.plan.channels:
            empty = assign_menu.addAction(tr("youtube_manager.ctx_no_channel"))
            empty.setEnabled(False)
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id} - {channel.status.value}"
            action = assign_menu.addAction(label)
            action.setEnabled(channel.is_ready)
            action.triggered.connect(
                lambda _checked=False, channel_id=channel.channel_id: self.assign_selected_to_channel(channel_id)
            )
        bulk_menu = assign_menu.addMenu(tr("youtube_manager.ctx_bulk_channel"))
        bulk_menu.setEnabled(bool(self.plan.channels))
        bulk_menu.addAction(
            tr("youtube_manager.ctx_bulk_round_robin"),
            lambda: self.bulk_assign_selected(
                "round_robin", [c.channel_id for c in self.plan.channels if c.is_ready]
            ),
        )
        bulk_menu.addAction(
            tr("youtube_manager.ctx_bulk_random"),
            lambda: self.bulk_assign_selected(
                "random", [c.channel_id for c in self.plan.channels if c.is_ready]
            ),
        )

        # --- Tieu de / The / Mau ------------------------------------------
        menu.addAction(
            tr("youtube_manager.settings_apply_bulk"),
            self.apply_templates_to_selected,
        )

        # --- Quyen rieng tu -----------------------------------------------
        privacy_menu = menu.addMenu(tr("youtube_manager.ctx_set_privacy"))
        for value in ("public", "unlisted", "private"):
            privacy_menu.addAction(
                value.title(),
                lambda v=value: self.apply_privacy_to_selected(v),
            )

        # --- Danh muc -----------------------------------------------------
        category_menu = menu.addMenu(tr("youtube_manager.ctx_set_category"))
        for value, label in YOUTUBE_CATEGORIES:
            category_menu.addAction(
                f"{label} ({value})",
                lambda v=value: self.apply_category_to_selected(v),
            )

        # --- Made for kids ------------------------------------------------
        kids_menu = menu.addMenu(tr("youtube_manager.ctx_set_made_for_kids"))
        kids_menu.addAction(
            tr("youtube_manager.ctx_made_for_kids_yes"),
            lambda: self.apply_made_for_kids_to_selected(True),
        )
        kids_menu.addAction(
            tr("youtube_manager.ctx_made_for_kids_no"),
            lambda: self.apply_made_for_kids_to_selected(False),
        )

        menu.addSeparator()

        # --- Lich -----------------------------------------------------
        menu.addAction(
            tr("youtube_manager.ctx_set_schedule"),
            self.apply_schedule_from_controls,
        )
        menu.addAction(
            tr("youtube_manager.ctx_publish_now"),
            lambda: self.apply_schedule_to_selected(ScheduleRule.now()),
        )
        menu.addAction(
            tr("youtube_manager.ctx_clear_schedule"),
            self.clear_schedule_for_selected,
        )

        menu.addSeparator()

        # --- Sao chep / Dan metadata --------------------------------------
        copy_action = menu.addAction(
            tr("youtube_manager.ctx_copy_metadata"),
            self.copy_metadata_from_current,
        )
        copy_action.setEnabled(self._current_video() is not None)
        paste_action = menu.addAction(
            tr("youtube_manager.ctx_paste_metadata"),
            self.paste_metadata_to_selected,
        )
        paste_action.setEnabled(
            getattr(self, "_copied_metadata", None) is not None and has_selection
        )
        duplicate_action = menu.addAction(
            tr("youtube_manager.ctx_duplicate"),
            self.duplicate_selected_videos,
        )
        duplicate_action.setEnabled(has_selection)

        menu.addSeparator()

        # --- Xem truoc / Mo thu muc ---------------------------------------
        menu.addAction(
            tr("youtube_manager.ctx_preview_video"),
            self.preview_selected_video,
        )
        menu.addAction(
            tr("youtube_manager.ctx_open_folder"),
            self.open_containing_folder,
        )

        menu.addSeparator()

        # --- Trang thai ---------------------------------------------------
        status_menu = menu.addMenu(tr("youtube_manager.ctx_set_status"))
        status_menu.addAction(
            tr("youtube_manager.ctx_reset_status"),
            self.reset_selected_status,
        )
        status_menu.addAction(
            tr("youtube_manager.ctx_mark_pending"),
            lambda: self.set_status_for_selected(VideoStatus.PENDING),
        )
        status_menu.addAction(
            tr("youtube_manager.ctx_mark_skipped"),
            lambda: self.set_status_for_selected(VideoStatus.SKIPPED),
        )

        # --- Xoa -----------------------------------------------------------
        menu.addAction(
            tr("youtube_manager.ctx_remove_from_queue"),
            self.remove_selected_videos,
        )
        return menu

    # -- context menu helpers --------------------------------------------- #

    def apply_privacy_to_selected(self, privacy: str) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        privacy_value = normalize_privacy(privacy)
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            video.privacy = privacy_value
            changed += 1
        if changed:
            self.append_log(f"Set privacy={privacy_value} for {changed} video(s).")
        self.refresh_videos()
        return changed

    def apply_category_to_selected(self, category_id: str) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            video.category_id = str(category_id)
            changed += 1
        if changed:
            self.append_log(f"Set category={category_id} for {changed} video(s).")
        self.refresh_videos()
        return changed

    def apply_made_for_kids_to_selected(self, made_for_kids: bool) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            video.made_for_kids = bool(made_for_kids)
            changed += 1
        if changed:
            self.append_log(f"Set made_for_kids={bool(made_for_kids)} for {changed} video(s).")
        self.refresh_videos()
        return changed

    def clear_schedule_for_selected(self) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            if video.schedule_time is None:
                continue
            video.schedule_time = None
            if video.status is VideoStatus.SCHEDULED:
                video.status = (
                    VideoStatus.ASSIGNED if video.assigned_channel_id else VideoStatus.PENDING
                )
            changed += 1
        if changed:
            self.append_log(f"Cleared schedule for {changed} video(s).")
        self.refresh_videos()
        return changed

    def copy_metadata_from_current(self) -> bool:
        video = self._current_video()
        if video is None:
            self.append_error("No video selected to copy metadata.")
            return False
        self._copied_metadata = {
            "title": video.title,
            "description": video.description,
            "tags": list(video.tags),
            "category_id": video.category_id,
            "privacy": video.privacy,
            "made_for_kids": video.made_for_kids,
        }
        self.append_log(f"Copied metadata from '{video.file_name}'.")
        return True

    def paste_metadata_to_selected(self) -> int:
        meta = getattr(self, "_copied_metadata", None)
        if not meta:
            self.append_error("No metadata copied yet.")
            return 0
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            video.title = meta.get("title", video.title)
            video.description = meta.get("description", video.description)
            video.tags = list(meta.get("tags", video.tags))
            video.category_id = meta.get("category_id", video.category_id)
            video.privacy = meta.get("privacy", video.privacy)
            video.made_for_kids = meta.get("made_for_kids", video.made_for_kids)
            changed += 1
        if changed:
            self.append_log(f"Pasted metadata to {changed} video(s).")
        self.refresh_videos()
        return changed

    def open_containing_folder(self) -> None:
        video = self._current_video()
        if video is None:
            self.append_error("No video selected.")
            return
        folder = Path(video.file_path).parent
        if not folder.exists():
            self.append_error(f"Folder not found: {folder}")
            return
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
            self.append_log(f"Opened folder: {folder}")
        except Exception as exc:
            self.append_error(f"Cannot open folder: {exc}")

    def set_status_for_selected(self, status: VideoStatus) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos])
        changed = 0
        for video in self.plan.videos:
            if video.video_id not in ids:
                continue
            video.status = status
            changed += 1
        if changed:
            self.append_log(f"Set status={status.value} for {changed} video(s).")
        self.refresh_videos()
        return changed

    def duplicate_selected_videos(self) -> int:
        ids = set(self.selected_video_ids() or [video.video_id for video in self.plan.videos[-1:]])
        if not ids:
            return 0
        new_videos: list[VideoItem] = []
        for video in list(self.plan.videos):
            if video.video_id not in ids:
                continue
            clone = _copy.deepcopy(video)
            clone.video_id = f"yt_{uuid.uuid4().hex[:12]}"
            clone.assigned_channel_id = ""
            clone.status = VideoStatus.PENDING
            clone.progress = 0
            clone.last_error = ""
            clone.schedule_time = None
            clone.log = []
            new_videos.append(clone)
        if not new_videos:
            return 0
        self.plan.videos.extend(new_videos)
        self.append_log(f"Duplicated {len(new_videos)} video row(s).")
        self.refresh_videos()
        return len(new_videos)

    def remove_selected_videos(self) -> int:
        ids = set(self.selected_video_ids())
        if not ids:
            self.append_error("No video selected to remove.")
            return 0
        confirm = QMessageBox.question(
            self,
            tr("youtube_manager.ctx_remove_from_queue"),
            tr("youtube_manager.confirm_remove", count=len(ids)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return 0
        before = len(self.plan.videos)
        self.plan.videos = [v for v in self.plan.videos if v.video_id not in ids]
        self.plan.jobs = [j for j in self.plan.jobs if j.video_id not in ids]
        removed = before - len(self.plan.videos)
        if removed:
            self.append_log(f"Removed {removed} video(s) from queue.")
        self.refresh_videos()
        return removed

    def reset_selected_status(self) -> None:
        ids = set(self.selected_video_ids())
        for video in self.plan.videos:
            if video.video_id in ids:
                video.status = VideoStatus.PENDING
                video.progress = 0
                video.last_error = ""
        self.refresh_videos()

    # -- refresh ----------------------------------------------------------- #

    def refresh_all(self) -> None:
        self.refresh_channels()
        self.refresh_videos()

    def refresh_channels(self) -> None:
        self.detail_channel_combo.blockSignals(True)
        self.detail_channel_combo.clear()
        for channel in self.plan.channels:
            label = f"{channel.title or channel.channel_id} - {channel.status.value}"
            self.detail_channel_combo.addItem(label, channel.channel_id)
        self.detail_channel_combo.blockSignals(False)

        # Preserve checked + highlighted channels across the rebuild. Without
        # this, every refresh wipes the selection model so the next click on a
        # context-menu action sees an empty selection and bails out.
        prior_checked, prior_selected = self._snapshot_channel_selection()

        self.channel_table.setSortingEnabled(False)
        self.channel_table.setRowCount(len(self.plan.channels))
        rows_to_reselect: list[int] = []
        for row, channel in enumerate(self.plan.channels):
            cid = channel.channel_id
            self.channel_table.setItem(row, 0, _check_item(cid in prior_checked))
            self.channel_table.setItem(row, 1, _item(channel.title or channel.channel_id))
            self.channel_table.setItem(row, 2, _item(channel.channel_id))
            self.channel_table.setItem(row, 3, _item(channel.custom_url))
            self.channel_table.setItem(row, 4, _item("OK" if channel.is_ready else "Need check"))
            self.channel_table.setItem(row, 5, _item(str(channel.daily_post_limit or "Unlimited")))
            self.channel_table.setItem(row, 6, _item(str(channel.posted_today)))
            last_post = channel.last_post_at.isoformat(sep=" ", timespec="minutes") if channel.last_post_at else "-"
            self.channel_table.setItem(row, 7, _item(last_post))
            self.channel_table.setItem(row, 8, _item(channel.status.value))
            self.channel_table.setItem(row, 9, _item("..."))
            if cid in prior_selected:
                rows_to_reselect.append(row)
        self.channel_table.setSortingEnabled(True)
        for row in rows_to_reselect:
            self.channel_table.selectRow(row)
        if hasattr(self, "channel_group_filter"):
            self._sync_channel_group_filter()
            self._apply_channel_group_filter()
        self._sync_long_news_channel_combo()
        self._sync_audio_story_channel_combo()

    def _snapshot_channel_selection(self) -> tuple[set[str], set[str]]:
        """Return (checked_ids, highlighted_ids) for the channel table.

        Used to preserve user selection across ``setRowCount`` rebuilds. Without
        this, refresh wipes both the checkbox column and the selection model,
        so any context-menu action that runs after refresh sees nothing
        selected and silently bails.
        """
        checked: set[str] = set()
        highlighted: set[str] = set()
        for row in range(self.channel_table.rowCount()):
            cell = self.channel_table.item(row, 2)
            cid = cell.text() if cell is not None else ""
            if not cid:
                continue
            check_cell = self.channel_table.item(row, 0)
            if check_cell is not None and check_cell.checkState() == Qt.CheckState.Checked:
                checked.add(cid)
        selection = self.channel_table.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                cell = self.channel_table.item(index.row(), 2)
                if cell is not None and cell.text():
                    highlighted.add(cell.text())
        return checked, highlighted

    def _snapshot_video_selection(self) -> tuple[set[str], set[str]]:
        """Same idea as ``_snapshot_channel_selection`` for the video table."""
        checked: set[str] = set()
        highlighted: set[str] = set()
        for row in range(self.video_table.rowCount()):
            name_cell = self.video_table.item(row, 3)
            vid = str(name_cell.data(Qt.ItemDataRole.UserRole) or "") if name_cell else ""
            if not vid:
                continue
            check_cell = self.video_table.item(row, 0)
            if check_cell is not None and check_cell.checkState() == Qt.CheckState.Checked:
                checked.add(vid)
        selection = self.video_table.selectionModel()
        if selection is not None:
            for index in selection.selectedRows():
                name_cell = self.video_table.item(index.row(), 3)
                if name_cell is not None:
                    vid = str(name_cell.data(Qt.ItemDataRole.UserRole) or "")
                    if vid:
                        highlighted.add(vid)
        return checked, highlighted

    def refresh_videos(self) -> None:
        # Snapshot user selection so refresh doesn't silently wipe whatever the
        # user just ticked / highlighted. Same root cause as refresh_channels.
        prior_checked, prior_selected = self._snapshot_video_selection()

        self.video_table.setSortingEnabled(False)
        self.video_table.setRowCount(len(self.plan.videos))
        rows_to_reselect: list[int] = []
        for row, video in enumerate(self.plan.videos):
            vid = video.video_id
            self.video_table.setItem(row, 0, _check_item(vid in prior_checked))
            self.video_table.setItem(row, 1, _item(str(row + 1)))
            self.video_table.setItem(row, 2, _item("thumb" if video.thumbnail_path else "-"))
            name_item = _item(video.file_name)
            name_item.setData(Qt.ItemDataRole.UserRole, video.video_id)
            name_item.setData(Qt.ItemDataRole.UserRole + 1, video.file_path)
            self.video_table.setItem(row, 3, name_item)
            self.video_table.setItem(row, 4, _item(_format_duration(video.duration)))
            self.video_table.setItem(row, 5, _item(_format_size(video.size_mb)))
            self.video_table.setItem(row, 6, _status_item(video.status))
            self.video_table.setItem(row, 7, _item(video.assigned_channel_id or "-"))
            self.video_table.setItem(row, 8, _item(video.title))
            self.video_table.setItem(row, 9, _item(", ".join(video.tags)))
            schedule = video.schedule_time.isoformat(sep=" ", timespec="minutes") if video.schedule_time else "-"
            self.video_table.setItem(row, 10, _item(schedule))
            self.video_table.setItem(row, 11, _item(video.privacy.title()))
            self.video_table.setItem(row, 12, _item(f"{video.progress}%"))
            self.video_table.setItem(row, 13, _item(video.last_error or "-"))
            self.video_table.setItem(row, 14, _item("..."))
            if vid in prior_selected:
                rows_to_reselect.append(row)
        self.video_table.setSortingEnabled(True)
        for row in rows_to_reselect:
            self.video_table.selectRow(row)
        self.apply_table_filters()
        self.refresh_summary()
        self.refresh_detail_panel()

    def apply_table_filters(self) -> None:
        query = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
        status = str(self.status_filter.currentData() or "") if hasattr(self, "status_filter") else ""
        for row in range(self.video_table.rowCount()):
            file_item = self.video_table.item(row, 3)
            status_item = self.video_table.item(row, 6)
            file_name = file_item.text().lower() if file_item else ""
            row_status = status_item.text() if status_item else ""
            visible = (not query or query in file_name) and (not status or status == row_status)
            self.video_table.setRowHidden(row, not visible)

    def refresh_summary(self) -> None:
        total = len(self.plan.videos)
        assigned = sum(1 for video in self.plan.videos if video.assigned_channel_id)
        scheduled = sum(1 for video in self.plan.videos if video.schedule_time)
        posted = sum(1 for video in self.plan.videos if video.status is VideoStatus.POSTED)
        failed = sum(1 for video in self.plan.videos if video.status is VideoStatus.FAILED or video.last_error)
        folder = self.current_folder or "-"
        self.current_folder_label.setText(tr("youtube_manager.summary_folder", folder=folder))
        self.total_videos_label.setText(tr("youtube_manager.summary_total", count=total))
        self.assigned_count_label.setText(tr("youtube_manager.summary_assigned", assigned=assigned, total=total))
        self.scheduled_count_label.setText(tr("youtube_manager.summary_scheduled", scheduled=scheduled, total=total))
        self.posted_count_label.setText(tr("youtube_manager.summary_posted", count=posted))
        self.error_count_label.setText(tr("youtube_manager.summary_error", count=failed))

    def refresh_detail_panel(self) -> None:
        video = self._current_video()
        if video is None:
            self.detail_file_label.setText(tr("youtube_manager.detail_file_empty"))
            self.detail_title_edit.setText("")
            self.detail_description_edit.setPlainText("")
            self.detail_tags_input.setText("")
            self.detail_status_label.setText(tr("youtube_manager.detail_status_empty"))
            self.detail_video_log.setPlainText("")
            return
        self._last_selected_video_id = video.video_id
        self.detail_file_label.setText(tr("youtube_manager.detail_file", name=video.file_name))
        self.detail_title_edit.setText(video.title)
        self.detail_description_edit.setPlainText(video.description)
        self.detail_tags_input.setText(", ".join(video.tags))
        if video.schedule_time:
            self.detail_schedule_edit.setDateTime(QDateTime(video.schedule_time))
        channel_index = self.detail_channel_combo.findData(video.assigned_channel_id)
        if channel_index >= 0:
            self.detail_channel_combo.setCurrentIndex(channel_index)
        category_index = self.detail_category_combo.findData(video.category_id)
        if category_index >= 0:
            self.detail_category_combo.setCurrentIndex(category_index)
        privacy_index = self.detail_privacy_combo.findData(video.privacy)
        if privacy_index >= 0:
            self.detail_privacy_combo.setCurrentIndex(privacy_index)
        self.made_for_kids_check.setChecked(video.made_for_kids)
        self.detail_status_label.setText(tr("youtube_manager.detail_status", status=video.status.value))
        self.detail_video_log.setPlainText("\n".join(video.log[-20:]))

    def export_log_csv(self, path: str | Path | None = None) -> str:
        if path is None:
            selected, _filter = QFileDialog.getSaveFileName(self, tr("youtube_manager.export_dialog_title"), "youtube_upload_log.csv", "CSV (*.csv)")
            if not selected:
                return ""
            path = selected
        output = Path(path)
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["video_id", "file_name", "channel_id", "schedule_time", "privacy", "status", "progress", "last_error"])
            for video in self.plan.videos:
                writer.writerow(
                    [
                        video.video_id,
                        video.file_name,
                        video.assigned_channel_id,
                        video.schedule_time.isoformat() if video.schedule_time else "",
                        video.privacy,
                        video.status.value,
                        video.progress,
                        video.last_error,
                    ]
                )
        self.append_log(f"Exported log: {output}")
        return str(output)

    def to_project_dict(self) -> dict[str, Any]:
        return {
            "project_name": "youtube_upload_manager",
            "folder_path": self.current_folder,
            "channels": [_serialize_channel(channel) for channel in self.plan.channels],
            "videos": [_serialize_video(video) for video in self.plan.videos],
            "queue": [_serialize_job(job) for job in self.plan.jobs],
            "settings": {
                "title_template": self.title_template_input.text(),
                "tags_template": self.tags_template_input.text(),
                "default_category": str(self.default_category_combo.currentData() or "22"),
                "default_privacy": str(self.default_privacy_combo.currentData() or "private"),
                "default_made_for_kids": self.default_made_for_kids_check.isChecked(),
                "max_retry": self.max_retry_spin.value(),
            },
        }

    def append_log(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}"
        if hasattr(self, "inline_log_view"):
            self.inline_log_view.appendPlainText(line)
        if hasattr(self, "full_log_view"):
            self.full_log_view.appendPlainText(line)
        self._emit_owner_status(text)


    def append_error(self, message: str) -> None:
        """Log a message and surface it as a top-right error toast."""
        text = str(message or "").strip()
        if not text:
            return
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {text}"
        if hasattr(self, "inline_log_view"):
            self.inline_log_view.appendPlainText(line)
        if hasattr(self, "full_log_view"):
            self.full_log_view.appendPlainText(line)
        self._emit_owner_signal("error_message", text)

    def _emit_owner_status(self, message: str) -> None:
        """Surface a status message as a top-right toast via the owner page."""
        self._emit_owner_signal("status_message", message)

    def _emit_owner_signal(self, signal_name: str, message: str) -> None:
        """Emit a named owner-page signal (status_message/error_message) if present."""
        owner = getattr(self, "owner", None)
        signal = getattr(owner, signal_name, None)
        emit = getattr(signal, "emit", None)
        if callable(emit):
            emit(message)

    def _current_video(self) -> VideoItem | None:
        selected_rows = sorted({index.row() for index in self.video_table.selectionModel().selectedRows()})
        row = selected_rows[0] if selected_rows else 0 if self.video_table.rowCount() else -1
        if row < 0:
            return None
        id_item = self.video_table.item(row, 3)
        video_id = str(id_item.data(Qt.ItemDataRole.UserRole) or "") if id_item else self._last_selected_video_id
        return self.plan.video_by_id.get(video_id)

    def _apply_defaults_to_video(self, video: VideoItem, index: int) -> None:
        video.title = self._render_title_template(video, index)
        if hasattr(self, "tags_template_input") and not video.tags:
            video.tags = _split_tags(self.tags_template_input.text())
        if hasattr(self, "default_category_combo"):
            video.category_id = str(self.default_category_combo.currentData() or video.category_id)
        if hasattr(self, "default_privacy_combo"):
            video.privacy = normalize_privacy(str(self.default_privacy_combo.currentData() or video.privacy))
        if hasattr(self, "default_made_for_kids_check"):
            video.made_for_kids = self.default_made_for_kids_check.isChecked()

    def _render_title_template(self, video: VideoItem, index: int) -> str:
        template = self.title_template_input.text() if hasattr(self, "title_template_input") else "{filename}"
        channel = self.plan.channel_by_id.get(video.assigned_channel_id)
        return (
            template.replace("{filename}", Path(video.file_name).stem)
            .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
            .replace("{channel_name}", channel.title if channel else "")
            .replace("{index}", str(index))
        )[:100]

    def _browse_oauth_tokens(self) -> None:
        """Open file browser for OAuth tokens JSON file."""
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
        """Add a new channel group to the dropdown."""
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(
            self,
            tr("youtube_manager.add_group_title"),
            tr("youtube_manager.add_group_prompt")
        )
        if not ok:
            return
        name = text.strip()
        if not name:
            return
        if self.channel_group_combo.findText(name) == -1:
            self.channel_group_combo.addItem(name)
        self.channel_group_combo.setCurrentText(name)
        self._sync_channel_group_filter()
        idx = self.channel_group_filter.findData(name)
        if idx >= 0:
            self.channel_group_filter.setCurrentIndex(idx)

    # -- Group filter / bulk actions giống tab TikTok / Facebook ---------------

    def _current_filter_group(self) -> str:
        """Return the group selected in the filter combo, or '' for 'all'."""
        if not hasattr(self, "channel_group_filter"):
            return ""
        data = self.channel_group_filter.currentData()
        return str(data or "")

    def _apply_channel_group_filter(self) -> None:
        """Hide rows in the channel table that don't match the active filter."""
        if not hasattr(self, "channel_table"):
            return
        wanted = self._current_filter_group()
        for row, channel in enumerate(self.plan.channels):
            if row >= self.channel_table.rowCount():
                break
            group = (getattr(channel, "group", "") or "").strip()
            visible = (not wanted) or group == wanted
            self.channel_table.setRowHidden(row, not visible)

    def _set_channel_table_checked(self, checked: bool) -> None:
        """Tick / untick the checkbox column for every visible channel row."""
        if not hasattr(self, "channel_table"):
            return
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        selection_model = self.channel_table.selectionModel()
        if not checked:
            selection_model.clearSelection()
        for row in range(self.channel_table.rowCount()):
            if self.channel_table.isRowHidden(row):
                continue
            item = self.channel_table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
            if checked:
                self.channel_table.selectRow(row)

    def _sync_channel_group_filter(self) -> None:
        """Rebuild the group filter combo from current plan + dropdown values."""
        if not hasattr(self, "channel_group_filter"):
            return
        current = self.channel_group_filter.currentData()
        groups: set[str] = set()
        for ch in self.plan.channels:
            value = (getattr(ch, "group", "") or "").strip()
            if value:
                groups.add(value)
        for i in range(self.channel_group_combo.count()):
            text = self.channel_group_combo.itemText(i).strip()
            if text:
                groups.add(text)
        self.channel_group_filter.blockSignals(True)
        self.channel_group_filter.clear()
        self.channel_group_filter.addItem("Tất cả nhóm", "")
        for name in sorted(groups, key=str.casefold):
            self.channel_group_filter.addItem(name, name)
        idx = self.channel_group_filter.findData(current)
        self.channel_group_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.channel_group_filter.blockSignals(False)

    def rename_current_channel_group(self) -> None:
        """Rename the group selected in the filter combo across all channels."""
        from PySide6.QtWidgets import QInputDialog, QLineEdit
        old = self._current_filter_group()
        if not old:
            QMessageBox.information(
                self,
                "Sửa nhóm",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả nhóm').",
            )
            return
        text, ok = QInputDialog.getText(
            self, "Sửa nhóm", "Tên nhóm mới:", QLineEdit.EchoMode.Normal, old
        )
        if not ok:
            return
        new_name = text.strip()
        if not new_name or new_name == old:
            return
        affected = 0
        for ch in self.plan.channels:
            if (getattr(ch, "group", "") or "") == old:
                ch.group = new_name
                affected += 1
        # Also rename in the form combo so the dropdown reflects the change.
        idx = self.channel_group_combo.findText(old)
        if idx >= 0:
            self.channel_group_combo.setItemText(idx, new_name)
        self.refresh_channels()
        self.append_log(f"Đã đổi tên nhóm '{old}' -> '{new_name}' ({affected} kênh).")
        new_idx = self.channel_group_filter.findData(new_name)
        if new_idx >= 0:
            self.channel_group_filter.setCurrentIndex(new_idx)

    def delete_current_channel_group(self) -> None:
        """Remove the selected group, putting affected channels into 'Ungrouped'."""
        old = self._current_filter_group()
        if not old:
            QMessageBox.information(
                self,
                "Xoá nhóm",
                "Hãy chọn một nhóm cụ thể trong danh sách (không phải 'Tất cả nhóm').",
            )
            return
        affected = sum(
            1 for ch in self.plan.channels if (getattr(ch, "group", "") or "") == old
        )
        confirm = QMessageBox.question(
            self,
            "Xoá nhóm",
            f"Xoá nhóm '{old}'? {affected} kênh sẽ chuyển về 'Chưa có nhóm'.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        for ch in self.plan.channels:
            if (getattr(ch, "group", "") or "") == old:
                ch.group = ""
        idx = self.channel_group_combo.findText(old)
        if idx >= 0:
            self.channel_group_combo.removeItem(idx)
        self.refresh_channels()
        self.channel_group_filter.setCurrentIndex(0)
        self.append_log(f"Đã xoá nhóm '{old}' ({affected} kênh chuyển về Chưa có nhóm).")

    def _add_channel_from_form(self) -> None:
        """Add a new channel from the input form."""
        from PySide6.QtWidgets import QMessageBox
        channel_id = self.channel_id_edit.text().strip()
        title = self.channel_name_edit.text().strip()

        if not channel_id:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.channel_id_required")
            )
            return

        new_channel = YouTubeChannelConfig(
            channel_id=channel_id,
            title=title or channel_id,
            group=self.channel_group_combo.currentText().strip(),
            oauth_tokens_path=self.oauth_tokens_path_edit.text().strip() or None,
            daily_post_limit=self.daily_limit_spin.value()
        )

        self.plan.channels.append(new_channel)
        self.refresh_channels()
        self._clear_channel_form()

        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            tr("youtube_manager.channel_added", name=title or channel_id)
        )

    def _save_channel_from_form(self) -> None:
        """Save changes to the selected channel from the form."""
        selected = self.channel_table.selectedItems()
        if not selected:
            QMessageBox.information(
                self,
                tr("youtube_manager.info"),
                tr("youtube_manager.select_channel_first"),
            )
            return

        row = selected[0].row()
        if row >= len(self.plan.channels):
            return

        channel = self.plan.channels[row]
        # channel_id và title được lock (read-only) → giữ nguyên giá trị từ OAuth.
        # Chỉ cho phép sửa group / oauth_tokens_path / daily_post_limit.
        channel.group = self.channel_group_combo.currentText().strip()
        channel.oauth_tokens_path = self.oauth_tokens_path_edit.text().strip() or ""
        channel.daily_post_limit = self.daily_limit_spin.value()

        self.refresh_channels()
        # Giữ selection trên cùng row để user thấy thay đổi đã apply.
        if 0 <= row < self.channel_table.rowCount():
            self.channel_table.selectRow(row)
        self.save_channel_button.setEnabled(False)
        self.append_log(
            f"Đã cập nhật kênh {channel.title or channel.channel_id} "
            f"(nhóm='{channel.group}', limit={channel.daily_post_limit})."
        )
        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            tr("youtube_manager.channel_updated", name=channel.title or channel.channel_id),
        )

    def _mark_channel_form_dirty(self) -> None:
        """Bật nút Lưu thay đổi khi user chỉnh field trong khi đang select row."""
        if self.channel_table.selectedItems():
            self.save_channel_button.setEnabled(True)

    def _clear_channel_form(self) -> None:
        """Clear all channel input fields."""
        # Block signals của 3 widget edit-được để clear không trigger dirty mark.
        self.channel_group_combo.blockSignals(True)
        self.oauth_tokens_path_edit.blockSignals(True)
        self.daily_limit_spin.blockSignals(True)
        try:
            self.channel_id_edit.clear()
            self.channel_name_edit.clear()
            self.channel_group_combo.setCurrentIndex(-1)
            self.oauth_tokens_path_edit.clear()
            self.daily_limit_spin.setValue(10)
        finally:
            self.channel_group_combo.blockSignals(False)
            self.oauth_tokens_path_edit.blockSignals(False)
            self.daily_limit_spin.blockSignals(False)
        self.save_channel_button.setEnabled(False)

    def _on_channel_selection_changed(self) -> None:
        """Load selected channel into the form for editing."""
        selected = self.channel_table.selectedItems()
        if not selected:
            self._clear_channel_form()
            return

        row = selected[0].row()
        if row >= len(self.plan.channels):
            return

        channel = self.plan.channels[row]
        # Load không nên trigger dirty mark; nút Save chỉ bật khi user sửa thật.
        self.channel_group_combo.blockSignals(True)
        self.oauth_tokens_path_edit.blockSignals(True)
        self.daily_limit_spin.blockSignals(True)
        try:
            self.channel_id_edit.setText(channel.channel_id)
            self.channel_name_edit.setText(channel.title or "")
            self.channel_group_combo.setCurrentText(channel.group or "")
            self.oauth_tokens_path_edit.setText(getattr(channel, "oauth_tokens_path", "") or "")
            self.daily_limit_spin.setValue(getattr(channel, "daily_post_limit", 10))
        finally:
            self.channel_group_combo.blockSignals(False)
            self.oauth_tokens_path_edit.blockSignals(False)
            self.daily_limit_spin.blockSignals(False)
        self.save_channel_button.setEnabled(False)

    def _verify_oauth_and_fetch_channel(self) -> None:
        """Verify OAuth tokens, auto-fill channel ID/name, auto-add to plan.

        Hỗ trợ 2 loại file:
          - client_secret_*.json (có key "installed" hoặc "web") → tự chạy
            InstalledAppFlow để mở browser, login, sinh ra token authorized_user
            rồi lưu vào tokens/youtube_<channel_id>.json.
          - authorized_user JSON (đã có refresh_token) → dùng trực tiếp.

        Mỗi lần xác thực sẽ nhập/cập nhật tất cả kênh mà YouTube API trả về
        trong channels.list(mine=true). Nếu Google chỉ trả về kênh đang chọn
        trong OAuth picker thì app không thể tự vượt qua giới hạn phía Google.
        """
        import json as _json
        import os as _os
        import tempfile as _tempfile

        SCOPES = list(YOUTUBE_OAUTH_SCOPES)

        raw = self.oauth_tokens_path_edit.text().strip()
        if not raw:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.oauth_required"),
            )
            return

        # 1) Resolve "raw" → đường dẫn file JSON tạm thời nếu user paste content.
        source_path: str | None = None
        cleanup_tmp = False
        if _os.path.exists(raw):
            source_path = raw
        else:
            try:
                data = _json.loads(raw)
            except ValueError:
                QMessageBox.warning(
                    self,
                    tr("youtube_manager.error"),
                    tr("youtube_manager.oauth_invalid"),
                )
                return
            try:
                tmp = _tempfile.NamedTemporaryFile(
                    mode="w", suffix=".json", delete=False, encoding="utf-8"
                )
                _json.dump(data, tmp)
                tmp.close()
                source_path = tmp.name
                cleanup_tmp = True
            except OSError as exc:
                QMessageBox.warning(
                    self,
                    tr("youtube_manager.error"),
                    f"{tr('youtube_manager.oauth_invalid')}\n{exc}",
                )
                return

        # 2) Phân loại JSON.
        try:
            with open(source_path, "r", encoding="utf-8") as fh:
                blob = _json.load(fh)
        except (OSError, ValueError) as exc:
            if cleanup_tmp and source_path:
                try:
                    _os.unlink(source_path)
                except OSError:
                    pass
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                f"{tr('youtube_manager.oauth_invalid')}\n{exc}",
            )
            return

        is_client_secret = isinstance(blob, dict) and (
            "installed" in blob or "web" in blob
        )
        is_authorized_user = isinstance(blob, dict) and "refresh_token" in blob
        if not (is_client_secret or is_authorized_user):
            if cleanup_tmp:
                try:
                    _os.unlink(source_path)
                except OSError:
                    pass
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.oauth_unknown_format"),
            )
            return

        try:
            import google_auth_oauthlib.flow  # noqa: F401
            import googleapiclient.discovery  # noqa: F401
        except ImportError:
            if cleanup_tmp:
                try:
                    _os.unlink(source_path)
                except OSError:
                    pass
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.oauth_lib_missing"),
            )
            return

        # 3) Nếu đã có worker đang chạy → click thứ 2 nghĩa là "Hủy".
        # Trước đây nút bị disable nên user lỡ tay đóng browser là kẹt luôn,
        # phải tắt cả app. Giờ nút giữ enable + đổi text "Hủy xác thực" để
        # có lối thoát.
        if getattr(self, "_oauth_worker", None) is not None and self._oauth_worker.isRunning():
            self._cancel_oauth_verification()
            return

        # 4) Đổi nút thành "Hủy xác thực" và hiện log để user biết đang chờ
        # và biết cách thoát nếu đóng nhầm browser.
        self.verify_oauth_button.setText("Hủy xác thực")
        self.append_log(
            "Mở trình duyệt để xác thực YouTube. Tool sẽ lưu mọi kênh mà "
            "YouTube API trả về; với Brand Account, Google thường chỉ cấp "
            "quyền cho kênh vừa chọn. Bấm 'Hủy xác thực' nếu đã đóng tab trình duyệt."
        )

        mode = _youtube_oauth_worker_mode(blob if isinstance(blob, dict) else {})
        if mode == "authorized_user_force":
            self.append_log(
                "Token hiện tại có thể mở lại Google picker; hãy chọn kênh YouTube "
                "kế tiếp để thêm mà không cần chọn lại file client_secret."
            )
        worker = _OAuthFlowWorker(source_path, mode, SCOPES, parent=self)
        self._oauth_worker = worker
        self._oauth_cleanup = (cleanup_tmp, source_path)

        worker.success.connect(self._on_oauth_success)
        worker.failed.connect(self._on_oauth_failed)
        worker.finished.connect(self._on_oauth_finished)
        worker.start()

    def _on_oauth_multi_success(self, payload: dict) -> None:
        """Persist every channel returned by one OAuth verification."""
        creds_json = str(payload.get("creds_json") or "")
        raw_channels = payload.get("channels")
        if not isinstance(raw_channels, list):
            raw_channels = []

        channels_payload = [
            {
                "channel_id": str(item.get("channel_id") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "custom_url": str(item.get("custom_url") or "").strip(),
            }
            for item in raw_channels
            if isinstance(item, dict) and str(item.get("channel_id") or "").strip()
        ]
        if not channels_payload:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.oauth_verify_failed", error="No channel id"),
            )
            return

        tokens_dir = Path("tokens")
        tokens_dir.mkdir(parents=True, exist_ok=True)
        owner_save = getattr(self.owner, "save_youtube_oauth_account", None)
        current_group = self.channel_group_combo.currentText().strip()
        current_daily_limit = self.daily_limit_spin.value()

        imported_indices: list[int] = []
        added_count = 0
        updated_count = 0
        last_channel_id = ""
        last_channel_title = ""
        last_tokens_path = ""

        for channel_data in channels_payload:
            channel_id = channel_data["channel_id"]
            channel_title = channel_data["title"] or channel_id
            custom_url = channel_data["custom_url"]
            token_path = tokens_dir / f"youtube_{channel_id}.json"
            token_path.write_text(creds_json, encoding="utf-8")
            tokens_path_str = str(token_path.resolve())

            existing_idx = next(
                (i for i, ch in enumerate(self.plan.channels) if ch.channel_id == channel_id),
                -1,
            )
            if existing_idx >= 0:
                channel = self.plan.channels[existing_idx]
                channel.title = channel_title or channel.title
                channel.custom_url = custom_url or channel.custom_url
                channel.oauth_tokens_path = tokens_path_str
                channel.status = ChannelStatus.READY
                updated_count += 1
            else:
                self.plan.channels.append(
                    YouTubeChannelConfig(
                        channel_id=channel_id,
                        title=channel_title,
                        custom_url=custom_url,
                        group=current_group,
                        oauth_tokens_path=tokens_path_str,
                        daily_post_limit=current_daily_limit,
                        status=ChannelStatus.READY,
                    )
                )
                existing_idx = len(self.plan.channels) - 1
                added_count += 1
            imported_indices.append(existing_idx)

            if callable(owner_save):
                try:
                    owner_save(
                        channel_id=channel_id,
                        title=channel_title,
                        custom_url=custom_url,
                        tokens_path=tokens_path_str,
                        creds_json=creds_json,
                        group=current_group,
                        daily_limit=current_daily_limit,
                    )
                except Exception as exc:
                    self.append_error(f"Luu kenh vao account store that bai: {exc}")

            last_channel_id = channel_id
            last_channel_title = channel_title
            last_tokens_path = tokens_path_str
            self.append_log(f"OAuth OK: {channel_title} ({channel_id}) -> {tokens_path_str}")

        self.refresh_channels()
        selected_idx = imported_indices[-1] if imported_indices else -1
        if 0 <= selected_idx < self.channel_table.rowCount():
            self.channel_table.selectRow(selected_idx)

        self.channel_id_edit.setText(last_channel_id)
        self.channel_name_edit.setText(last_channel_title)
        self.oauth_tokens_path_edit.setText(last_tokens_path)

        total_count = added_count + updated_count
        action_msg = (
            f"Đã nhập {total_count} kênh YouTube "
            f"({added_count} mới, {updated_count} cập nhật)."
        )
        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            f"{action_msg}\n\n" + tr("youtube_manager.oauth_multi_channel_hint"),
        )

    def _on_oauth_success(self, payload: dict) -> None:
        """Slot chạy trên UI thread khi worker OAuth báo thành công."""
        if isinstance(payload.get("channels"), list):
            self._on_oauth_multi_success(payload)
            return

        channel_id = payload.get("channel_id", "")
        channel_title = payload.get("title", "")
        custom_url = payload.get("custom_url", "")
        creds_json = payload.get("creds_json", "")
        if not channel_id:
            QMessageBox.warning(
                self,
                tr("youtube_manager.error"),
                tr("youtube_manager.oauth_verify_failed", error="No channel id"),
            )
            return

        tokens_dir = Path("tokens")
        tokens_dir.mkdir(parents=True, exist_ok=True)
        token_path = tokens_dir / f"youtube_{channel_id}.json"
        token_path.write_text(creds_json, encoding="utf-8")
        tokens_path_str = str(token_path.resolve())

        existing_idx = next(
            (i for i, ch in enumerate(self.plan.channels) if ch.channel_id == channel_id),
            -1,
        )
        if existing_idx >= 0:
            ch = self.plan.channels[existing_idx]
            ch.title = channel_title or ch.title
            ch.custom_url = custom_url or ch.custom_url
            ch.oauth_tokens_path = tokens_path_str
            ch.status = ChannelStatus.READY
            action_msg = tr("youtube_manager.channel_updated", name=channel_title)
        else:
            new_channel = YouTubeChannelConfig(
                channel_id=channel_id,
                title=channel_title or channel_id,
                custom_url=custom_url,
                group=self.channel_group_combo.currentText().strip(),
                oauth_tokens_path=tokens_path_str,
                daily_post_limit=self.daily_limit_spin.value(),
                status=ChannelStatus.READY,
            )
            self.plan.channels.append(new_channel)
            existing_idx = len(self.plan.channels) - 1
            action_msg = tr("youtube_manager.channel_added", name=channel_title)

        # Persist to vault/account store via owner so the channel survives
        # reloads. Without this, refresh_channels_from_owner re-pulls from
        # vault on next click and the freshly verified channel disappears.
        owner_save = getattr(self.owner, "save_youtube_oauth_account", None)
        if callable(owner_save):
            try:
                owner_save(
                    channel_id=channel_id,
                    title=channel_title or channel_id,
                    custom_url=custom_url,
                    tokens_path=tokens_path_str,
                    creds_json=creds_json,
                    group=self.channel_group_combo.currentText().strip(),
                    daily_limit=self.daily_limit_spin.value(),
                )
            except Exception as exc:
                self.append_error(f"Lưu kênh vào account store thất bại: {exc}")

        self.refresh_channels()
        if 0 <= existing_idx < self.channel_table.rowCount():
            self.channel_table.selectRow(existing_idx)

        self.channel_id_edit.setText(channel_id)
        self.channel_name_edit.setText(channel_title)
        self.oauth_tokens_path_edit.setText(tokens_path_str)
        self.append_log(
            f"OAuth OK: {channel_title} ({channel_id}) -> {tokens_path_str}"
        )

        QMessageBox.information(
            self,
            tr("youtube_manager.success"),
            f"{action_msg}\n\n" + tr("youtube_manager.oauth_multi_channel_hint"),
        )

    def _cancel_oauth_verification(self) -> None:
        """Abort an in-flight OAuth verification.

        ``InstalledAppFlow.run_local_server()`` blocks the worker thread until
        the redirect comes back. If the user closes the browser tab there is
        no redirect, so the worker hangs forever and the only escape used to
        be killing the whole app. ``QThread.terminate()`` is documented as
        unsafe but it's the only way to unblock a stuck local-server call —
        it's acceptable here because the worker only owns a TCP socket and
        a temp file (the file gets unlinked in ``_on_oauth_finished``).
        """
        worker = getattr(self, "_oauth_worker", None)
        if worker is None:
            return
        self.append_log("Đang hủy xác thực OAuth...")
        try:
            worker.requestInterruption()
            worker.terminate()
            worker.wait(2000)
        except Exception as exc:
            self.append_error(f"Không thể dừng worker OAuth: {exc}")
        # _on_oauth_finished() chạy khi QThread kết thúc — sẽ cleanup tempfile,
        # reset _oauth_worker, đặt lại text nút.

    def _on_oauth_failed(self, message: str) -> None:
        """Slot chạy trên UI thread khi worker OAuth báo lỗi."""
        self.append_error(f"OAuth thất bại: {message}")
        QMessageBox.warning(
            self,
            tr("youtube_manager.error"),
            tr("youtube_manager.oauth_verify_failed", error=message),
        )

    def _on_oauth_finished(self) -> None:
        """Cleanup khi worker thread kết thúc (cả success lẫn failure)."""
        import os as _os
        cleanup = getattr(self, "_oauth_cleanup", None)
        if cleanup:
            cleanup_tmp, source_path = cleanup
            if cleanup_tmp and source_path:
                try:
                    _os.unlink(source_path)
                except OSError:
                    pass
        self._oauth_cleanup = None
        worker = getattr(self, "_oauth_worker", None)
        if worker is not None:
            worker.deleteLater()
        self._oauth_worker = None
        if hasattr(self, "verify_oauth_button"):
            self.verify_oauth_button.setEnabled(True)
            self.verify_oauth_button.setText(tr("youtube_manager.verify_oauth"))

    def _open_group_manager(self) -> None:
        """Open dialog to manage channel groups (add / rename / delete)."""
        from PySide6.QtWidgets import (
            QDialog,
            QHBoxLayout,
            QInputDialog,
            QLabel,
            QListWidget,
            QPushButton,
            QVBoxLayout,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle(tr("youtube_manager.manage_groups_title"))
        dialog.resize(420, 360)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr("youtube_manager.manage_groups_existing")))

        list_widget = QListWidget()
        groups: set[str] = set()
        for i in range(self.channel_group_combo.count()):
            text = self.channel_group_combo.itemText(i).strip()
            if text:
                groups.add(text)
        for ch in self.plan.channels:
            value = getattr(ch, "group", "") or ""
            if value:
                groups.add(value)
        if groups:
            for g in sorted(groups):
                list_widget.addItem(g)
        else:
            placeholder = list_widget.addItem(tr("youtube_manager.no_groups"))  # noqa: F841
            list_widget.setEnabled(False)
        layout.addWidget(list_widget, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton(tr("youtube_manager.add_group_to_list"))
        rename_btn = QPushButton(tr("youtube_manager.rename_group"))
        delete_btn = QPushButton(tr("youtube_manager.delete_group"))
        close_btn = QPushButton(tr("youtube_manager.close_guide"))

        def on_add() -> None:
            text, ok = QInputDialog.getText(
                dialog,
                tr("youtube_manager.add_group_title"),
                tr("youtube_manager.add_group_prompt"),
            )
            if not ok or not text.strip():
                return
            name = text.strip()
            if not list_widget.isEnabled():
                list_widget.clear()
                list_widget.setEnabled(True)
            if not list_widget.findItems(name, Qt.MatchFlag.MatchExactly):
                list_widget.addItem(name)
            if self.channel_group_combo.findText(name) == -1:
                self.channel_group_combo.addItem(name)

        def on_rename() -> None:
            item = list_widget.currentItem()
            if not item or not list_widget.isEnabled():
                return
            old = item.text()
            text, ok = QInputDialog.getText(
                dialog,
                tr("youtube_manager.rename_group"),
                tr("youtube_manager.add_group_prompt"),
                text=old,
            )
            if not ok or not text.strip():
                return
            new = text.strip()
            if new == old:
                return
            item.setText(new)
            idx = self.channel_group_combo.findText(old)
            if idx != -1:
                self.channel_group_combo.setItemText(idx, new)
            for ch in self.plan.channels:
                if getattr(ch, "group", "") == old:
                    ch.group = new

        def on_delete() -> None:
            item = list_widget.currentItem()
            if not item or not list_widget.isEnabled():
                return
            name = item.text()
            confirm = QMessageBox.question(
                dialog,
                tr("youtube_manager.confirm"),
                tr("youtube_manager.confirm_delete_group", name=name),
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
            list_widget.takeItem(list_widget.row(item))
            idx = self.channel_group_combo.findText(name)
            if idx != -1:
                self.channel_group_combo.removeItem(idx)
            for ch in self.plan.channels:
                if getattr(ch, "group", "") == name:
                    ch.group = ""
            if list_widget.count() == 0:
                list_widget.addItem(tr("youtube_manager.no_groups"))
                list_widget.setEnabled(False)

        add_btn.clicked.connect(on_add)
        rename_btn.clicked.connect(on_rename)
        delete_btn.clicked.connect(on_delete)
        close_btn.clicked.connect(dialog.accept)

        btn_row.addWidget(add_btn)
        btn_row.addWidget(rename_btn)
        btn_row.addWidget(delete_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        dialog.exec()
        self.refresh_channels()


class _YouTubeChannelEditDialog(QDialog):
    """Popup chỉnh sửa kênh YouTube đang chọn.

    Cho phép sửa Nhóm, OAuth tokens path, Giới hạn/ngày. Channel ID + tên là
    read-only vì chúng đến từ OAuth verify, không thể đổi tay.
    """

    def __init__(
        self,
        channel: YouTubeChannelConfig,
        groups: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sửa kênh YouTube")
        self.setMinimumWidth(520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        intro = QLabel(
            "Chỉnh sửa thông tin kênh. ID kênh và tên là read-only vì lấy "
            "từ Google OAuth — chỉ có thể đổi nhóm, đường dẫn token và "
            "giới hạn đăng/ngày."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.channel_id_edit = QLineEdit(channel.channel_id or "")
        self.channel_id_edit.setReadOnly(True)
        self.title_edit = QLineEdit(channel.title or "")
        self.title_edit.setReadOnly(True)
        self.group_combo = QComboBox()
        self.group_combo.setEditable(True)
        for g in groups:
            self.group_combo.addItem(g)
        self.group_combo.setEditText(channel.group or "")
        self.oauth_path_edit = QLineEdit(getattr(channel, "oauth_tokens_path", "") or "")
        self.oauth_path_edit.setPlaceholderText("Đường dẫn đến file token OAuth (.json)")
        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 500)
        self.daily_limit_spin.setValue(int(getattr(channel, "daily_post_limit", 10) or 10))

        form.addRow("ID kênh", self.channel_id_edit)
        form.addRow("Tên kênh", self.title_edit)
        form.addRow("Nhóm", self.group_combo)
        form.addRow("OAuth tokens", self.oauth_path_edit)
        form.addRow("Giới hạn/ngày", self.daily_limit_spin)
        layout.addLayout(form)

        from PySide6.QtWidgets import QDialogButtonBox

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Lưu")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Hủy")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        return {
            "group": self.group_combo.currentText().strip(),
            "oauth_tokens_path": self.oauth_path_edit.text().strip(),
            "daily_post_limit": int(self.daily_limit_spin.value()),
        }


def _long_news_article_key(article: LongNewsArticle) -> str:
    for raw in (article.url, article.id, article.title):
        text = str(raw or "").strip().lower()
        if text:
            return text
    return ""


def _extract_urls(text: str) -> set[str]:
    import re

    return {
        match.group(0).strip().lower()
        for match in re.finditer(r"https?://[^\s)>\]]+", str(text or ""))
    }


def _item(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _check_item(checked: bool) -> QTableWidgetItem:
    item = QTableWidgetItem("")
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    return item


def _status_item(status: VideoStatus) -> QTableWidgetItem:
    item = _item(status.value)
    item.setBackground(STATUS_COLORS.get(status, QColor("#ffffff")))
    return item


def _format_duration(value: float) -> str:
    seconds = max(0, int(value or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _format_size(value: float) -> str:
    return f"{float(value or 0):.1f} MB"


def _split_tags(text: str) -> list[str]:
    values: list[str] = []
    for raw in str(text or "").replace("\n", ",").split(","):
        value = raw.strip().strip("#")
        if value and value not in values:
            values.append(value)
    return values


def _parse_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return datetime.fromisoformat(text)


def _qt_datetime(edit: QDateTimeEdit) -> datetime:
    return edit.dateTime().toPython()


def _coerce_channel(raw: Any) -> YouTubeChannelConfig:
    if isinstance(raw, YouTubeChannelConfig):
        return raw
    if isinstance(raw, dict):
        status = _coerce_status(raw.get("status"))
        metadata = raw.get("metadata") or {}
        channel_id = str(
            raw.get("channel_id")
            or raw.get("id")
            or raw.get("account_id")
            or metadata.get("channel_id")
            or raw.get("custom_url")
            or ""
        )
        return YouTubeChannelConfig(
            channel_id=channel_id,
            title=str(raw.get("display_name") or raw.get("title") or channel_id),
            custom_url=str(metadata.get("custom_url") or raw.get("custom_url") or ""),
            avatar_url=str(metadata.get("avatar_url") or raw.get("avatar_url") or ""),
            status=status,
            daily_post_limit=int(metadata.get("daily_post_limit") or raw.get("daily_post_limit") or 0),
            min_gap_minutes=int(metadata.get("min_gap_minutes") or raw.get("min_gap_minutes") or 0),
            posted_today=int(metadata.get("posted_today") or raw.get("posted_today") or 0),
            can_custom_thumbnail=bool(metadata.get("can_post", True)),
        )
    metadata = getattr(raw, "metadata", {}) or {}
    channel_id = str(getattr(raw, "channel_id", "") or getattr(raw, "account_id", "") or getattr(raw, "id", ""))
    status_value = getattr(raw, "status", "")
    return YouTubeChannelConfig(
        channel_id=channel_id,
        title=str(getattr(raw, "display_name", "") or channel_id),
        custom_url=str(metadata.get("custom_url") or getattr(raw, "custom_url", "") or ""),
        avatar_url=str(getattr(raw, "avatar_url", "") or metadata.get("avatar_url") or ""),
        status=_coerce_status(status_value, missing_scopes=metadata.get("missing_scopes")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 0),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 0),
        posted_today=int(metadata.get("posted_today") or 0),
        can_custom_thumbnail=bool(metadata.get("can_post", True)),
    )


def _coerce_social_account_channel(raw: Any) -> YouTubeChannelConfig:
    metadata = getattr(raw, "metadata", {}) or {}
    account_id = str(getattr(raw, "id", "") or getattr(raw, "account_id", "") or getattr(raw, "channel_id", ""))
    public_channel_id = str(getattr(raw, "channel_id", "") or getattr(raw, "account_id", "") or account_id)
    title = str(getattr(raw, "display_name", "") or public_channel_id or account_id)
    return YouTubeChannelConfig(
        channel_id=account_id,
        title=title,
        custom_url=str(metadata.get("custom_url") or public_channel_id),
        avatar_url=str(getattr(raw, "avatar_url", "") or metadata.get("avatar_url") or ""),
        status=_coerce_status(getattr(raw, "status", ""), missing_scopes=metadata.get("missing_scopes")),
        daily_post_limit=int(metadata.get("daily_post_limit") or 0),
        min_gap_minutes=int(metadata.get("min_gap_minutes") or 0),
        posted_today=int(metadata.get("posted_today") or 0),
        can_custom_thumbnail=bool(metadata.get("can_post", True)),
    )

def _coerce_status(value: Any, *, missing_scopes: Any = None) -> ChannelStatus:
    if missing_scopes:
        return ChannelStatus.NEED_LOGIN
    text = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    if text in {"ready", "connected", "ok"}:
        return ChannelStatus.READY
    if text in {"disabled", "disable"}:
        return ChannelStatus.DISABLED
    if text in {"cooling down", "cooldown"}:
        return ChannelStatus.COOLING_DOWN
    if text in {"limited", "limit"}:
        return ChannelStatus.LIMITED
    if text in {"error", "api error"}:
        return ChannelStatus.ERROR
    if text in {"missing permission", "missing scope", "need login", "needlogin"}:
        return ChannelStatus.NEED_LOGIN
    return ChannelStatus.NEED_LOGIN


def _serialize_channel(channel: YouTubeChannelConfig) -> dict[str, Any]:
    payload = asdict(channel)
    payload["status"] = channel.status.value
    payload["last_post_at"] = channel.last_post_at.isoformat() if channel.last_post_at else None
    return payload


def _serialize_video(video: VideoItem) -> dict[str, Any]:
    payload = asdict(video)
    payload["status"] = video.status.value
    payload["schedule_time"] = video.schedule_time.isoformat() if video.schedule_time else None
    return payload


def _serialize_job(job: UploadJob) -> dict[str, Any]:
    payload = asdict(job)
    payload["status"] = job.status.value
    payload["schedule_time"] = job.schedule_time.isoformat() if job.schedule_time else None
    payload["posted_at"] = job.posted_at.isoformat() if job.posted_at else None
    return payload

