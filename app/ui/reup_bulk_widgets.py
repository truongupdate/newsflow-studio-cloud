from __future__ import annotations

import csv
import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.accounts.models import SocialAccount, platform_label, status_label
from app.core.reup.campaigns import (
    MetadataTemplate,
    ReupCampaign,
    ReupCampaignTarget,
    ReupVideoAsset,
    apply_metadata_template,
    video_asset_id,
    video_content_hash,
)
from app.core.reup.models import ReupJob, ReupStatus, normalize_platform, normalize_tags
from app.core.reup.preflight import ReupPreflightService
from app.core.services.ffmpeg_service import FfmpegService

VIDEO_FILTER = "Video (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;All files (*.*)"


class ReupOverviewPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._stats: dict[str, QLabel] = {}
        self._build()

    def _build(self) -> None:
        header = QLabel("Tổng quan Reup")
        header.setObjectName("sectionTitle")
        self.root.addWidget(header)
        grid = QGridLayout()
        grid.setSpacing(10)
        stats = [
            ("accounts", "Tài khoản đã kết nối"),
            ("youtube", "Kênh YouTube"),
            ("facebook", "Page Facebook"),
            ("tiktok", "Tài khoản TikTok"),
            ("videos", "Video trong kho"),
            ("pending", "Job đang chờ"),
            ("running", "Job đang chạy"),
            ("published", "Job thành công"),
            ("failed", "Job lỗi"),
        ]
        for index, (key, title) in enumerate(stats):
            card, value = _stat_card(title)
            self._stats[key] = value
            grid.addWidget(card, index // 4, index % 4)
        self.root.addLayout(grid)

        actions = _panel("Thao tác nhanh")
        row = QHBoxLayout()
        actions.layout().addLayout(row)
        buttons = [
            ("Thêm tài khoản", lambda: self.owner.open_account_manager()),
            ("Import video", lambda: self.owner.select_page("videos")),
            ("Tạo chiến dịch", lambda: self.owner.select_page("campaign")),
            ("Chạy hàng đợi", lambda: self.owner.run_jobs(None)),
            ("Xem log lỗi", lambda: self.owner.select_page("history")),
        ]
        for label, callback in buttons:
            button = QPushButton(label)
            button.setMinimumHeight(36)
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        self.root.addWidget(actions)

        self.warning_label = QLabel("")
        self.warning_label.setObjectName("emptyState")
        self.warning_label.setWordWrap(True)
        self.root.addWidget(self.warning_label)
        self.root.addStretch(1)

    def refresh(self) -> None:
        accounts = self.owner.cached_social_accounts()
        vault_ids_by_platform = {
            platform: self.owner.cached_vault_accounts(platform)
            for platform in ("youtube", "facebook-reels", "tiktok")
        }
        legacy_count = 0
        for platform in ("youtube", "facebook-reels", "tiktok"):
            social_ids = {account.id for account in accounts if normalize_platform(account.platform) == platform}
            legacy_count += len(
                [account_id for account_id in vault_ids_by_platform[platform] if account_id not in social_ids]
            )
        jobs = self.owner.cached_reup_jobs()
        videos = self.owner.cached_reup_videos()
        today = datetime.now().date()
        published_today = 0
        for job in jobs:
            if job.get("status") == ReupStatus.PUBLISHED.value:
                updated = datetime.fromtimestamp(float(job.get("updated_at") or 0)).date()
                if updated == today:
                    published_today += 1
        counts = {
            "accounts": len(accounts) + legacy_count,
            "youtube": _count_accounts(accounts, "youtube", vault_ids_by_platform["youtube"]),
            "facebook": _count_accounts(accounts, "facebook-reels", vault_ids_by_platform["facebook-reels"]),
            "tiktok": _count_accounts(accounts, "tiktok", vault_ids_by_platform["tiktok"]),
            "videos": len(videos),
            "pending": sum(1 for job in jobs if job.get("status") in {"pending", "ready", "retrying"}),
            "running": sum(1 for job in jobs if job.get("status") in {"processing", "uploading", "publishing"}),
            "published": sum(1 for job in jobs if job.get("status") == "published"),
            "failed": sum(1 for job in jobs if job.get("status") == "failed"),
        }
        for key, value in counts.items():
            self._stats[key].setText(str(value))
        broken = [account for account in accounts if account.status not in {"connected"}]
        if broken:
            self.warning_label.setText(
                "Cảnh báo: có tài khoản cần kiểm tra lại token/quyền đăng: "
                + ", ".join((item.display_name or item.public_id) for item in broken[:8])
            )
            self.warning_label.show()
        else:
            bad_videos = [video for video in videos if str(video.get("status") or "").lower().startswith("lỗi")]
            if bad_videos:
                self.warning_label.setText(f"Cảnh báo: {len(bad_videos)} video trong kho đang lỗi định dạng/probe.")
            else:
                self.warning_label.setText(
                    f"Không có cảnh báo nghiêm trọng. Hôm nay đã đăng thành công {published_today} job."
                )


class ReupCampaignPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.ffmpeg = FfmpegService(owner.config.ffmpeg_path, owner.config.ffprobe_path)
        self.preflight = ReupPreflightService(owner.database, ffmpeg=self.ffmpeg, account_manager=owner.account_manager)
        self.campaign_id = f"campaign_{int(time.time())}"
        self.videos: list[dict[str, Any]] = []
        self.targets: list[dict[str, Any]] = []
        self.preflight_results: dict[str, Any] = {}
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._build()
        self.refresh()

    def _build(self) -> None:
        header = _panel("Chiến dịch đăng hàng loạt")
        form = QFormLayout()
        self.campaign_name = QLineEdit(f"Chiến dịch {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        self.campaign_description = QPlainTextEdit()
        self.campaign_description.setMinimumHeight(60)
        self.campaign_status = QLabel("draft")
        self.campaign_created_at = QLabel(datetime.now().strftime("%Y-%m-%d %H:%M"))
        form.addRow("Tên chiến dịch", self.campaign_name)
        form.addRow("Mô tả", self.campaign_description)
        form.addRow("Trạng thái", self.campaign_status)
        form.addRow("Ngày tạo", self.campaign_created_at)
        header.layout().addLayout(form)
        row = QHBoxLayout()
        for label, callback, primary in [
            ("Lưu", self.save_campaign, False),
            ("Chạy chiến dịch", self.run_campaign, True),
            ("Tạm dừng", self.owner.pause_queue, False),
            ("Tiếp tục", self.owner.resume_queue, False),
            ("Dừng", self.owner.cancel_selected, False),
            ("Xuất báo cáo", self.export_report, False),
        ]:
            button = QPushButton(label)
            if primary:
                button.setObjectName("primaryButton")
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        header.layout().addLayout(row)
        self.root.addWidget(header)

        import_panel = _panel("Chọn video")
        video_row = QHBoxLayout()
        buttons = [
            ("Chọn từ kho video", self.import_from_library),
            ("Chọn 1 file", self.choose_one_video),
            ("Chọn nhiều video", self.choose_many_videos),
            ("Chọn thư mục", self.choose_video_folder),
            ("Chọn output Review", self.import_review_output),
            ("Lấy output render", self.import_render_outputs),
            ("Import CSV", self.import_csv),
            ("Xóa danh sách", self.clear_videos),
        ]
        for label, callback in buttons:
            button = QPushButton(label)
            button.clicked.connect(callback)
            video_row.addWidget(button)
        video_row.addStretch(1)
        import_panel.layout().addLayout(video_row)
        self.root.addWidget(import_panel)

        self.video_table = QTableWidget(0, 14)
        self.video_table.setHorizontalHeaderLabels(
            [
                "Chọn",
                "STT",
                "Preview",
                "Tên file",
                "Thời lượng",
                "Dung lượng",
                "Tỷ lệ",
                "Kiểm tra",
                "Title",
                "Description",
                "Tags",
                "Nền tảng",
                "Số kênh",
                "Trạng thái job",
            ]
        )
        self.video_table.setAlternatingRowColors(True)
        self.video_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.video_table.horizontalHeader().setSectionResizeMode(9, QHeaderView.ResizeMode.Stretch)
        self.video_table.setMinimumHeight(220)
        self.root.addWidget(self.video_table)

        account_panel = _panel("Tài khoản/kênh đăng")
        account_actions = QHBoxLayout()
        refresh_accounts = QPushButton("Tải lại tài khoản")
        manage_accounts = QPushButton("Quản lý tài khoản")
        refresh_accounts.clicked.connect(self.refresh_accounts)
        manage_accounts.clicked.connect(lambda: self.owner.open_account_manager())
        account_actions.addWidget(refresh_accounts)
        account_actions.addWidget(manage_accounts)
        account_actions.addStretch(1)
        account_panel.layout().addLayout(account_actions)
        account_filters = QHBoxLayout()
        self.account_filter_platform = QComboBox()
        for label, value in [
            ("Tất cả nền tảng", ""),
            ("YouTube", "youtube"),
            ("Facebook", "facebook-reels"),
            ("TikTok", "tiktok"),
        ]:
            self.account_filter_platform.addItem(label, value)
        self.account_filter_group = QLineEdit()
        self.account_filter_group.setPlaceholderText("Lọc nhóm tài khoản")
        self.account_filter_status = QComboBox()
        for label, value in [
            ("Tất cả trạng thái", ""),
            ("Chỉ OK", "ok"),
            ("Token/quyền lỗi", "error"),
            ("Mặc định", "default"),
        ]:
            self.account_filter_status.addItem(label, value)
        self.account_filter_platform.currentIndexChanged.connect(self.refresh_accounts)
        self.account_filter_group.textChanged.connect(self.refresh_accounts)
        self.account_filter_status.currentIndexChanged.connect(self.refresh_accounts)
        account_filters.addWidget(self.account_filter_platform)
        account_filters.addWidget(self.account_filter_group, 1)
        account_filters.addWidget(self.account_filter_status)
        account_panel.layout().addLayout(account_filters)
        self.account_table = QTableWidget(0, 7)
        self.account_table.setHorizontalHeaderLabels(
            ["Chọn", "Nền tảng", "Tên", "ID", "Trạng thái", "Quyền đăng", "Nguồn"]
        )
        self.account_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.account_table.setMinimumHeight(170)
        account_panel.layout().addWidget(self.account_table)
        self.root.addWidget(account_panel)

        matrix_panel = _panel("Ma trận đăng bài")
        self.matrix_table = QTableWidget(0, 0)
        self.matrix_table.setMinimumHeight(170)
        matrix_panel.layout().addWidget(self.matrix_table)
        self.root.addWidget(matrix_panel)

        bulk_panel = _panel("Hành động hàng loạt")
        bulk_form = QFormLayout()
        self.template_combo = QComboBox()
        self.schedule_start = QLineEdit()
        self.schedule_start.setPlaceholderText("YYYY-MM-DDTHH:MM:SS+07:00 hoặc để trống")
        self.schedule_mode = QComboBox()
        for label, value in [
            ("Đăng ngay", "now"),
            ("Theo giờ chỉ định", "fixed"),
            ("Giãn cách mỗi X phút", "spacing"),
            ("Theo khung giờ trong ngày", "window"),
        ]:
            self.schedule_mode.addItem(label, value)
        self.spacing_minutes = QSpinBox()
        self.spacing_minutes.setRange(0, 1440)
        self.spacing_minutes.setValue(0)
        self.spacing_minutes.setSuffix(" phút")
        self.allowed_windows = QLineEdit("08:00-11:00,13:00-17:00,19:00-23:00")
        self.jitter_minutes = QSpinBox()
        self.jitter_minutes.setRange(0, 120)
        self.jitter_minutes.setValue(0)
        self.jitter_minutes.setSuffix(" phút")
        self.daily_limit = QSpinBox()
        self.daily_limit.setRange(0, 100)
        self.daily_limit.setValue(0)
        self.daily_limit.setSuffix(" video/kênh/ngày")
        self.rights_confirmed = QCheckBox(
            "Tôi xác nhận tất cả video trong chiến dịch thuộc quyền sở hữu hoặc có quyền sử dụng/đăng lại"
        )
        bulk_form.addRow("Mẫu metadata", self.template_combo)
        bulk_form.addRow("Chế độ lịch", self.schedule_mode)
        bulk_form.addRow("Bắt đầu lịch đăng", self.schedule_start)
        bulk_form.addRow("Giãn cách mỗi video", self.spacing_minutes)
        bulk_form.addRow("Khung giờ", self.allowed_windows)
        bulk_form.addRow("Random nhẹ", self.jitter_minutes)
        bulk_form.addRow("Giới hạn/ngày", self.daily_limit)
        bulk_form.addRow("", self.rights_confirmed)
        bulk_panel.layout().addLayout(bulk_form)
        bulk_row = QHBoxLayout()
        actions = [
            ("Áp dụng template", self.apply_template),
            ("Gán tất cả video vào tất cả kênh", self.assign_all),
            ("Gán theo vòng lặp kênh", self.assign_round_robin),
            ("Random kênh", self.assign_random),
            ("Xóa gán", self.clear_targets),
            ("Kiểm tra trước khi đăng", self.run_preflight),
            ("Tạo job queue", self.create_queue),
        ]
        for label, callback in actions:
            button = QPushButton(label)
            if label == "Tạo job queue":
                button.setObjectName("primaryButton")
            button.clicked.connect(callback)
            bulk_row.addWidget(button)
        bulk_row.addStretch(1)
        bulk_panel.layout().addLayout(bulk_row)
        self.root.addWidget(bulk_panel)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(120)
        self.root.addWidget(self.log_view)

    def refresh(self) -> None:
        self.refresh_templates()
        self.refresh_accounts()
        self.refresh_video_table()
        self.refresh_matrix()

    def refresh_templates(self) -> None:
        current = self.template_combo.currentData() if hasattr(self, "template_combo") else ""
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("Không dùng template", "")
        for row in self.owner.database.list_metadata_templates():
            self.template_combo.addItem(str(row.get("name") or row.get("id")), str(row.get("id")))
        if current:
            index = self.template_combo.findData(current)
            if index >= 0:
                self.template_combo.setCurrentIndex(index)
        self.template_combo.blockSignals(False)

    def choose_one_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn video", "", VIDEO_FILTER)
        if path:
            self.add_video_paths([path])

    def import_from_library(self) -> None:
        rows = self.owner.database.list_reup_videos(limit=5000)
        existing = {video["id"] for video in self.videos}
        imported = 0
        for row in rows:
            video_id = str(row.get("id") or "")
            path = str(row.get("path") or row.get("file_path") or "")
            if not video_id or not path or video_id in existing:
                continue
            self.videos.append(
                {
                    "id": video_id,
                    "path": path,
                    "title": str(row.get("title") or Path(path).stem),
                    "description": str(row.get("description") or ""),
                    "tags": normalize_tags(row.get("tags") or []),
                    "duration": float(row.get("duration") or 0),
                    "size_bytes": int(row.get("size_bytes") or row.get("size") or 0),
                    "width": int(row.get("width") or 0),
                    "height": int(row.get("height") or 0),
                    "status": str(row.get("status") or "Chưa kiểm tra"),
                    "job_status": "",
                }
            )
            existing.add(video_id)
            imported += 1
        self._log(f"Đã lấy {imported} video từ kho.")
        self.refresh_video_table()
        self.refresh_matrix()

    def choose_many_videos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Chọn nhiều video", "", VIDEO_FILTER)
        self.add_video_paths(paths)

    def choose_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục video")
        if not folder:
            return
        paths = [
            str(path)
            for path in Path(folder).iterdir()
            if path.suffix.lower() in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
        ]
        self.add_video_paths(paths)

    def import_review_output(self) -> None:
        outputs: list[str] = []
        for job in self.owner.database.list_jobs(300):
            output = str(job.get("output_path") or (job.get("payload") or {}).get("output_path") or "")
            if job.get("job_type") in {"recap_result", "render"} and output and Path(output).is_file():
                outputs.append(output)
                break
        self.add_video_paths(outputs)

    def import_render_outputs(self) -> None:
        outputs: list[str] = []
        for job in self.owner.database.list_jobs(300):
            output = str(job.get("output_path") or (job.get("payload") or {}).get("output_path") or "")
            if output and Path(output).is_file():
                outputs.append(output)
        self.add_video_paths(outputs)

    def import_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import CSV video", "", "CSV (*.csv);;All files (*.*)")
        if not path:
            return
        rows = []
        with open(path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                video_path = row.get("path") or row.get("video_path") or row.get("file") or ""
                if video_path:
                    rows.append(
                        {
                            "path": video_path,
                            "title": row.get("title") or Path(video_path).stem,
                            "description": row.get("description") or "",
                            "tags": normalize_tags(row.get("tags") or row.get("hashtags") or ""),
                        }
                    )
        self.add_video_rows(rows)

    def clear_videos(self) -> None:
        self.videos.clear()
        self.targets.clear()
        self.preflight_results.clear()
        self.refresh()

    def add_video_paths(self, paths: list[str]) -> None:
        self.add_video_rows([{"path": path} for path in paths])

    def add_video_rows(self, rows: list[dict[str, Any]]) -> None:
        existing = {str(item["path"]) for item in self.videos}
        added = 0
        for row in rows:
            path = str(row.get("path") or "").strip()
            if not path or path in existing:
                continue
            video = self._probe_video_row(path)
            video.update({key: value for key, value in row.items() if value})
            self.videos.append(video)
            existing.add(path)
            added += 1
        self._log(f"Đã import {added} video.")
        self.refresh_video_table()
        self.refresh_matrix()

    def _probe_video_row(self, path: str) -> dict[str, Any]:
        source = Path(path)
        payload = {
            "id": video_asset_id(path),
            "path": path,
            "title": source.stem,
            "description": "",
            "tags": [],
            "duration": 0.0,
            "size_bytes": source.stat().st_size if source.exists() else 0,
            "width": 0,
            "height": 0,
            "status": "Chưa kiểm tra",
            "job_status": "",
        }
        try:
            meta = self.ffmpeg.probe(str(source))
            payload.update({"duration": meta.duration, "width": meta.width, "height": meta.height})
        except Exception as exc:
            payload["status"] = f"Lỗi probe: {exc}"
        return payload

    def refresh_video_table(self) -> None:
        self._sync_videos_from_table()
        self.video_table.setRowCount(len(self.videos))
        for row, video in enumerate(self.videos):
            self._set_check_item(self.video_table, row, 0, str(video["id"]))
            values = [
                str(row + 1),
                "thumbnail",
                Path(str(video["path"])).name,
                _format_duration(float(video.get("duration") or 0)),
                _format_size(int(video.get("size_bytes") or 0)),
                _ratio_text(video),
                str(video.get("status") or ""),
                str(video.get("title") or ""),
                str(video.get("description") or ""),
                ", ".join(normalize_tags(video.get("tags") or [])),
                self._platform_summary(video["id"]),
                str(self._target_count(video["id"])),
                str(video.get("job_status") or ""),
            ]
            for col, value in zip(range(1, 14), values, strict=True):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col in {8, 9, 10}:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.video_table.setItem(row, col, item)

    def refresh_accounts(self) -> None:
        rows = self._account_rows()
        self.account_table.setRowCount(len(rows))
        for row, account in enumerate(rows):
            self._set_check_item(self.account_table, row, 0, account["key"])
            values = [
                _platform_label(account["platform"]),
                account["name"],
                account["id"],
                account["status"],
                account["permission"],
                account["source"],
            ]
            for col, value in zip(range(1, 7), values, strict=True):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, account)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.account_table.setItem(row, col, item)

    def refresh_matrix(self) -> None:
        checked_accounts = self._checked_accounts()
        headers = [f"{_platform_label(item['platform'])}\n{item['name']}" for item in checked_accounts]
        self.matrix_table.setColumnCount(len(headers))
        self.matrix_table.setRowCount(len(self.videos))
        self.matrix_table.setHorizontalHeaderLabels(headers)
        self.matrix_table.setVerticalHeaderLabels([Path(str(video["path"])).name for video in self.videos])
        for row, video in enumerate(self.videos):
            for col, account in enumerate(checked_accounts):
                status = self._target_status(video["id"], account)
                item = QTableWidgetItem(status or "Bỏ qua")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.matrix_table.setItem(row, col, item)

    def apply_template(self) -> None:
        self._sync_videos_from_table()
        template = self._selected_template()
        if not template:
            self._log("Chưa chọn template metadata.")
            return
        rows = self._selected_video_rows()
        for row in rows:
            video = self.videos[row]
            rendered = apply_metadata_template(
                template,
                video=video,
                platform="bulk",
                channel="",
                index=row + 1,
            )
            video["title"] = rendered["title"]
            video["description"] = rendered["description"]
            video["tags"] = rendered["tags"]
        self.refresh_video_table()
        self._log(f"Đã áp dụng template cho {len(rows)} video.")

    def assign_all(self) -> None:
        self._sync_videos_from_table()
        accounts = self._eligible_accounts(self._checked_accounts())
        if not accounts:
            self._log("Chưa chọn tài khoản/kênh.")
            return
        self.targets.clear()
        for video in self.videos:
            for account in accounts:
                self.targets.append(self._make_target(video, account))
        self.refresh_video_table()
        self.refresh_matrix()

    def assign_round_robin(self) -> None:
        self._sync_videos_from_table()
        accounts = self._eligible_accounts(self._checked_accounts())
        if not accounts:
            self._log("Chưa chọn tài khoản/kênh.")
            return
        self.targets.clear()
        for index, video in enumerate(self.videos):
            self.targets.append(self._make_target(video, accounts[index % len(accounts)]))
        self.refresh_video_table()
        self.refresh_matrix()

    def assign_random(self) -> None:
        self._sync_videos_from_table()
        accounts = self._eligible_accounts(self._checked_accounts())
        if not accounts:
            self._log("Chưa chọn tài khoản/kênh.")
            return
        self.targets.clear()
        for video in self.videos:
            self.targets.append(self._make_target(video, random.choice(accounts)))
        self.refresh_video_table()
        self.refresh_matrix()

    def clear_targets(self) -> None:
        self.targets.clear()
        self.preflight_results.clear()
        self.refresh_video_table()
        self.refresh_matrix()

    def run_preflight(self) -> None:
        self._sync_videos_from_table()
        if not self.targets:
            self.assign_all()
        self.preflight_results.clear()
        ok = 0
        fail = 0
        for target in self.targets:
            video = self._video_by_id(target["video_id"])
            if not video:
                continue
            job = self._job_for_target(video, target, status=ReupStatus.DRAFT.value)
            result = self.preflight.check_job(job)
            self.preflight_results[self._target_key(target)] = result
            target["status"] = result.status_label
            if result.ok:
                ok += 1
            else:
                fail += 1
            video["status"] = result.status_label
            if not result.ok:
                video["job_status"] = result.summary
        self.refresh_video_table()
        self.refresh_matrix()
        self._log(f"Preflight xong: OK={ok}, lỗi={fail}.")

    def create_queue(self) -> None:
        job_ids = self._create_queue_jobs()
        if job_ids:
            self._log(f"Đã tạo {len(job_ids)} job queue.")

    def run_campaign(self) -> None:
        job_ids = self._create_queue_jobs()
        if job_ids:
            self.owner.run_jobs(job_ids)

    def _create_queue_jobs(self) -> list[str]:
        self._sync_videos_from_table()
        if not self.rights_confirmed.isChecked():
            QMessageBox.warning(
                self, "Thiếu xác nhận quyền", "Cần xác nhận quyền sở hữu/quyền đăng lại trước khi tạo queue."
            )
            return []
        if not self.targets:
            self.assign_all()
        if not self.preflight_results:
            self.run_preflight()
        self.save_campaign()
        job_ids: list[str] = []
        for target in self.targets:
            result = self.preflight_results.get(self._target_key(target))
            if result is not None and not result.ok:
                continue
            video = self._video_by_id(target["video_id"])
            if not video:
                continue
            job = self._job_for_target(video, target, status=ReupStatus.PENDING.value)
            try:
                job_id = self.owner.queue.add_job(job)
            except Exception as exc:
                target["status"] = f"Lỗi: {exc}"
                continue
            self.owner.database.update_reup_job(
                job_id,
                campaign_id=self.campaign_id,
                video_id=video["id"],
                channel_id=target["account_id"],
                retry_count=0,
            )
            target["job_id"] = job_id
            target["status"] = ReupStatus.PENDING.value
            self.owner.database.upsert_reup_campaign_target(
                ReupCampaignTarget(
                    id=target["id"],
                    campaign_id=self.campaign_id,
                    video_id=target["video_id"],
                    platform=target["platform"],
                    account_id=target["account_id"],
                    status=target["status"],
                    schedule_time=target.get("schedule_time", ""),
                    job_id=job_id,
                    metadata=target.get("metadata") or {},
                )
            )
            job_ids.append(job_id)
        self.owner.refresh_all()
        self.refresh_video_table()
        self.refresh_matrix()
        return job_ids

    def save_campaign(self) -> None:
        self._sync_videos_from_table()
        campaign = ReupCampaign(
            id=self.campaign_id,
            name=self.campaign_name.text().strip() or "Chiến dịch Reup",
            status=self.campaign_status.text() or "draft",
            payload={
                "description": self.campaign_description.toPlainText(),
                "schedule_mode": str(self.schedule_mode.currentData() or "now"),
                "video_count": len(self.videos),
                "target_count": len(self.targets),
            },
        )
        self.owner.database.upsert_reup_campaign(campaign)
        for video in self.videos:
            self.owner.database.upsert_reup_video(
                ReupVideoAsset(
                    id=video["id"],
                    campaign_id=self.campaign_id,
                    path=video["path"],
                    title=video.get("title", ""),
                    description=video.get("description", ""),
                    tags=normalize_tags(video.get("tags") or []),
                    duration=float(video.get("duration") or 0),
                    size_bytes=int(video.get("size_bytes") or 0),
                    width=int(video.get("width") or 0),
                    height=int(video.get("height") or 0),
                    status=str(video.get("status") or "new"),
                    metadata={},
                )
            )
        for target in self.targets:
            self.owner.database.upsert_reup_campaign_target(
                ReupCampaignTarget(
                    id=target["id"],
                    campaign_id=self.campaign_id,
                    video_id=target["video_id"],
                    platform=target["platform"],
                    account_id=target["account_id"],
                    status=target.get("status", "draft"),
                    schedule_time=target.get("schedule_time", ""),
                    job_id=target.get("job_id", ""),
                    metadata=target.get("metadata") or {},
                )
            )
        self._log("Đã lưu chiến dịch.")

    def export_report(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Xuất báo cáo Reup", "reup_report.csv", "CSV (*.csv)")
        if not path:
            return
        jobs = self.owner.database.list_reup_jobs(limit=5000)
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "job_id",
                    "campaign_id",
                    "platform",
                    "account_id",
                    "video_path",
                    "status",
                    "progress",
                    "remote_id",
                    "url",
                    "error",
                ]
            )
            for job in jobs:
                options = json.loads(job.get("options_json") or "{}")
                if options.get("campaign_id") != self.campaign_id:
                    continue
                writer.writerow(
                    [
                        job.get("id", ""),
                        self.campaign_id,
                        job.get("platform", ""),
                        job.get("account_id", ""),
                        job.get("video_path", ""),
                        job.get("status", ""),
                        job.get("progress", ""),
                        job.get("remote_id", ""),
                        job.get("publish_url", ""),
                        job.get("error_message", ""),
                    ]
                )
        self._log(f"Đã xuất báo cáo: {path}")

    def _job_for_target(self, video: dict[str, Any], target: dict[str, Any], *, status: str) -> ReupJob:
        schedule = target.get("schedule_time") or self._schedule_for_video(video)
        metadata = target.get("metadata") or {}
        platform = normalize_platform(target["platform"])
        privacy = str(metadata.get("privacy") or _default_privacy(platform))
        options = {
            "rights_confirmed": self.rights_confirmed.isChecked(),
            "campaign_id": self.campaign_id,
            "video_id": video["id"],
            "target_id": target["id"],
            "bulk_campaign": True,
        }
        if platform == "youtube":
            options["category_id"] = str(metadata.get("category") or "22")
        elif platform == "tiktok":
            options["tiktok_privacy"] = privacy
        elif platform == "facebook-reels":
            options["facebook_publish_mode"] = privacy
        return ReupJob(
            platform=platform,
            account_id=target["account_id"],
            video_path=video["path"],
            title=str(metadata.get("title") or video.get("title") or Path(video["path"]).stem),
            description=str(metadata.get("description") or video.get("description") or ""),
            tags=normalize_tags(metadata.get("tags") or video.get("tags") or []),
            privacy=privacy,
            schedule_time=schedule,
            status=status,
            options=options,
            max_retries=3,
            delay_seconds=5,
        )

    def _make_target(self, video: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
        template = self._selected_template()
        metadata = {}
        if template:
            metadata = apply_metadata_template(
                template,
                video=video,
                platform=account["platform"],
                channel=account["name"],
                index=len(self.targets) + 1,
            )
        return {
            "id": f"target_{video['id']}_{account['platform']}_{account['id']}".replace(":", "_"),
            "campaign_id": self.campaign_id,
            "video_id": video["id"],
            "platform": account["platform"],
            "account_id": account["id"],
            "status": "Chờ đăng",
            "schedule_time": "",
            "job_id": "",
            "metadata": metadata,
        }

    def _schedule_for_video(self, video: dict[str, Any]) -> str:
        mode = str(self.schedule_mode.currentData() or "now")
        if mode == "now":
            return ""
        raw = self.schedule_start.text().strip()
        if not raw:
            return ""
        if mode == "fixed":
            return raw
        try:
            start = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw
        index = next((idx for idx, item in enumerate(self.videos) if item["id"] == video["id"]), 0)
        spacing = self.spacing_minutes.value() if mode in {"spacing", "window"} else 0
        scheduled = start.timestamp() + index * spacing * 60
        if self.jitter_minutes.value() > 0:
            scheduled += random.randint(-self.jitter_minutes.value(), self.jitter_minutes.value()) * 60
        candidate = datetime.fromtimestamp(scheduled, start.tzinfo)
        if mode == "window":
            candidate = _move_into_allowed_window(candidate, self.allowed_windows.text())
        return candidate.isoformat()

    def _sync_videos_from_table(self) -> None:
        if not hasattr(self, "video_table"):
            return
        for row, video in enumerate(self.videos[: self.video_table.rowCount()]):
            video["title"] = self._table_text(self.video_table, row, 8) or video.get("title", "")
            video["description"] = self._table_text(self.video_table, row, 9)
            video["tags"] = normalize_tags(self._table_text(self.video_table, row, 10))

    def _account_rows(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for account in self.owner.cached_social_accounts():
            rows.append(_social_account_row(account))
        social_keys = {(row["platform"], row["id"]) for row in rows}
        for platform in ("youtube", "facebook-reels", "tiktok"):
            for account_id in self.owner.cached_vault_accounts(platform):
                if (platform, account_id) in social_keys:
                    continue
                payload = self.owner.vault.load_account(platform, account_id)
                rows.append(
                    {
                        "key": f"{platform}:{account_id}",
                        "platform": platform,
                        "id": account_id,
                        "name": str(
                            payload.get("display_name")
                            or payload.get("channel_id")
                            or payload.get("page_id")
                            or account_id
                        ),
                        "status": "manual/legacy",
                        "permission": "Uploader sẽ kiểm tra",
                        "source": "Manual",
                        "group": str(payload.get("group") or payload.get("group_name") or ""),
                        "is_default": "0",
                    }
                )
        platform_filter = (
            str(self.account_filter_platform.currentData() or "") if hasattr(self, "account_filter_platform") else ""
        )
        group_filter = (
            self.account_filter_group.text().strip().casefold() if hasattr(self, "account_filter_group") else ""
        )
        status_filter = (
            str(self.account_filter_status.currentData() or "") if hasattr(self, "account_filter_status") else ""
        )
        if platform_filter:
            rows = [row for row in rows if row["platform"] == platform_filter]
        if group_filter:
            rows = [row for row in rows if group_filter in str(row.get("group") or "").casefold()]
        if status_filter == "ok":
            rows = [
                row
                for row in rows
                if "OK" in row.get("permission", "") or row.get("status") in {"Đã kết nối", "manual/legacy"}
            ]
        elif status_filter == "error":
            rows = [
                row
                for row in rows
                if row.get("status") not in {"Đã kết nối", "manual/legacy"} or "Thiếu" in row.get("permission", "")
            ]
        elif status_filter == "default":
            rows = [row for row in rows if row.get("is_default") == "1"]
        return rows

    def _checked_accounts(self) -> list[dict[str, str]]:
        rows = self._account_rows()
        checked: list[dict[str, str]] = []
        for row in range(self.account_table.rowCount()):
            item = self.account_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked and row < len(rows):
                checked.append(rows[row])
        return checked

    def _eligible_accounts(self, accounts: list[dict[str, str]]) -> list[dict[str, str]]:
        eligible = []
        skipped = 0
        for account in accounts:
            status = str(account.get("status") or "")
            permission = str(account.get("permission") or "")
            if "Thiếu" in permission or "hết hạn" in status.lower() or "lỗi" in status.lower():
                skipped += 1
                continue
            eligible.append(account)
        if skipped:
            self._log(f"Đã bỏ qua {skipped} kênh/tài khoản token lỗi hoặc thiếu quyền.")
        return eligible

    def _selected_video_rows(self) -> list[int]:
        rows = []
        for row in range(self.video_table.rowCount()):
            item = self.video_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows or list(range(len(self.videos)))

    def _selected_template(self) -> MetadataTemplate | None:
        template_id = str(self.template_combo.currentData() or "")
        if not template_id:
            return None
        row = next(
            (item for item in self.owner.database.list_metadata_templates() if item.get("id") == template_id), None
        )
        return MetadataTemplate.from_row(row) if row else None

    def _set_check_item(self, table: QTableWidget, row: int, col: int, value: str) -> None:
        item = QTableWidgetItem("")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        item.setCheckState(Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, value)
        table.setItem(row, col, item)

    def _video_by_id(self, video_id: str) -> dict[str, Any] | None:
        return next((video for video in self.videos if video["id"] == video_id), None)

    def _target_key(self, target: dict[str, Any]) -> str:
        return f"{target['video_id']}|{target['platform']}|{target['account_id']}"

    def _target_status(self, video_id: str, account: dict[str, str]) -> str:
        for target in self.targets:
            if (
                target["video_id"] == video_id
                and target["platform"] == account["platform"]
                and target["account_id"] == account["id"]
            ):
                return str(target.get("status") or "Chờ đăng")
        return ""

    def _target_count(self, video_id: str) -> int:
        return sum(1 for target in self.targets if target["video_id"] == video_id)

    def _platform_summary(self, video_id: str) -> str:
        platforms = sorted(
            {_platform_label(target["platform"]) for target in self.targets if target["video_id"] == video_id}
        )
        return ", ".join(platforms)

    def _table_text(self, table: QTableWidget, row: int, col: int) -> str:
        item = table.item(row, col)
        return item.text().strip() if item else ""

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"{stamp} | {message}")
        self.owner.log_requested.emit(message)


class ReupAccountsPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._build()

    def _build(self) -> None:
        panel = _panel("Tài khoản / Kênh")
        row = QHBoxLayout()
        for label, callback in [
            ("Thêm tài khoản", lambda: self.owner.open_account_manager()),
            ("Sửa tài khoản", lambda: self.owner.open_account_manager()),
            ("Xóa tài khoản", self.delete_selected),
            ("Kiểm tra đã chọn", self.check_selected),
            ("Kiểm tra tất cả", self.check_all),
            ("Import CSV", self.import_accounts),
            ("Export CSV", self.export_accounts),
            ("Tạo nhóm", self.assign_group),
            ("Đặt mặc định", self.set_default),
            ("Tải lại", self.refresh),
        ]:
            button = QPushButton(label)
            if label == "Xóa tài khoản":
                button.setObjectName("dangerButton")
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        panel.layout().addLayout(row)
        filter_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Lọc theo tên, ID, nhóm...")
        self.search.textChanged.connect(self.refresh)
        filter_row.addWidget(QLabel("Tìm kiếm"))
        filter_row.addWidget(self.search, 1)
        panel.layout().addLayout(filter_row)
        self.root.addWidget(panel)
        self.table = QTableWidget(0, 15)
        self.table.setHorizontalHeaderLabels(
            [
                "Chọn",
                "STT",
                "Nền tảng",
                "Avatar",
                "Tên kênh/Page/Tài khoản",
                "Account/Channel/Page/Open ID",
                "Nhóm",
                "Kết nối",
                "Quyền đăng",
                "Token",
                "Quota",
                "Đã đăng hôm nay",
                "Giới hạn/ngày",
                "Lần kiểm tra cuối",
                "Ghi chú",
            ]
        )
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.root.addWidget(self.table)

    def refresh(self) -> None:
        accounts = self.owner.cached_social_accounts()
        # Preserve the user's checkbox selection across refreshes (queue events
        # refresh the whole tab mid-upload; resetting would wipe ticked rows).
        checked_keys = {(platform, account_id) for platform, account_id in self.selected_accounts()}
        term = self.search.text().strip().casefold() if hasattr(self, "search") else ""
        if term:
            accounts = [
                account
                for account in accounts
                if term
                in " ".join(
                    [
                        account.platform,
                        account.display_name,
                        account.public_id,
                        str(account.metadata.get("group") or ""),
                    ]
                ).casefold()
            ]
        self.table.setRowCount(len(accounts))
        for row, account in enumerate(accounts):
            check = QTableWidgetItem("")
            check.setFlags(check.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            is_checked = (account.platform, account.id) in checked_keys
            check.setCheckState(Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, account.id)
            check.setData(Qt.ItemDataRole.UserRole + 1, account.platform)
            self.table.setItem(row, 0, check)
            values = [
                str(row + 1),
                platform_label(account.platform),
                "Có" if account.avatar_url else "",
                account.display_name,
                account.public_id,
                str(account.metadata.get("group") or ""),
                status_label(account.status),
                account.posting_permission_label,
                account.token_status_label,
                str(account.metadata.get("quota_status") or ""),
                str(account.metadata.get("posted_today") or 0),
                str(account.metadata.get("daily_limit") or 0),
                _format_time(account.last_checked_at),
                str(account.metadata.get("note") or ("Mặc định" if account.is_default else "")),
            ]
            for col, value in zip(range(1, 15), values, strict=True):
                self.table.setItem(row, col, QTableWidgetItem(value))

    def selected_accounts(self) -> list[tuple[str, str]]:
        selected = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                selected.append(
                    (str(item.data(Qt.ItemDataRole.UserRole + 1) or ""), str(item.data(Qt.ItemDataRole.UserRole) or ""))
                )
        return selected

    def check_selected(self) -> None:
        checked = 0
        for platform, account_id in self.selected_accounts():
            try:
                self.owner.account_manager.check_account(platform, account_id)
                checked += 1
            except Exception as exc:
                self.owner.log_requested.emit(f"Kiểm tra {account_id} lỗi: {exc}")
        self.refresh()
        self.owner.log_requested.emit(f"Đã kiểm tra {checked} tài khoản đã chọn.")

    def check_all(self) -> None:
        checked = 0
        for account in self.owner.account_manager.list_accounts():
            try:
                self.owner.account_manager.check_account(account.platform, account.id)
                checked += 1
            except Exception as exc:
                self.owner.log_requested.emit(f"Kiểm tra {account.display_name or account.id} lỗi: {exc}")
        self.refresh()
        self.owner.log_requested.emit(f"Đã kiểm tra {checked} tài khoản.")

    def delete_selected(self) -> None:
        selected = self.selected_accounts()
        if not selected:
            return
        answer = QMessageBox.question(self, "Xóa tài khoản", f"Xóa {len(selected)} tài khoản đã chọn?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        for platform, account_id in selected:
            self.owner.account_manager.delete_account(platform, account_id)
        self.refresh()
        self.owner.refresh_all()

    def set_default(self) -> None:
        selected = self.selected_accounts()
        if len(selected) != 1:
            QMessageBox.information(self, "Đặt mặc định", "Hãy chọn đúng 1 tài khoản.")
            return
        platform, account_id = selected[0]
        self.owner.account_manager.set_default_account(platform, account_id)
        self.refresh()
        self.owner.refresh_all()

    def assign_group(self) -> None:
        selected = self.selected_accounts()
        if not selected:
            return
        group, ok = QInputDialog.getText(self, "Tạo nhóm tài khoản", "Tên nhóm")
        if not ok:
            return
        group = group.strip()
        for _platform, account_id in selected:
            row = self.owner.database.get_social_account(account_id)
            if not row:
                continue
            metadata = dict(row.get("metadata") or {})
            metadata["group"] = group
            row["metadata"] = metadata
            row["group_name"] = group
            self.owner.database.upsert_social_account(row)
        self.refresh()
        self.owner.refresh_all()

    def export_accounts(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export tài khoản", "reup_accounts.csv", "CSV (*.csv)")
        if not path:
            return
        accounts = self.owner.account_manager.list_accounts()
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "platform",
                    "id",
                    "display_name",
                    "public_id",
                    "group",
                    "status",
                    "permission",
                    "is_default",
                    "last_checked_at",
                ]
            )
            for account in accounts:
                writer.writerow(
                    [
                        account.platform,
                        account.id,
                        account.display_name,
                        account.public_id,
                        account.metadata.get("group") or "",
                        account.status,
                        account.posting_permission_label,
                        int(account.is_default),
                        account.last_checked_at,
                    ]
                )

    def import_accounts(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import danh sách tài khoản", "", "CSV (*.csv);;All files (*.*)")
        if not path:
            return
        imported = 0
        with open(path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                platform = normalize_platform(row.get("platform") or "")
                account_id = row.get("id") or row.get("account_id") or ""
                if not platform or not account_id or self.owner.database.get_social_account(account_id):
                    continue
                self.owner.database.upsert_social_account(
                    {
                        "id": account_id,
                        "platform": platform,
                        "display_name": row.get("display_name") or account_id,
                        "account_id": row.get("public_id") or account_id,
                        "status": "disconnected",
                        "metadata": {
                            "group": row.get("group") or "",
                            "note": "Imported metadata only; cần OAuth/token trước khi đăng.",
                        },
                    }
                )
                imported += 1
        self.refresh()
        self.owner.refresh_all()
        self.owner.log_requested.emit(
            f"Đã import metadata cho {imported} tài khoản. Token vẫn cần kết nối OAuth/API chính thức."
        )


class ReupVideoLibraryPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.ffmpeg = FfmpegService(owner.config.ffmpeg_path, owner.config.ffprobe_path)
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._build()

    def _build(self) -> None:
        panel = _panel("Kho video")
        toolbar = QHBoxLayout()
        actions = [
            ("Thêm video", self.add_one_video),
            ("Thêm nhiều video", self.add_many_videos),
            ("Thêm thư mục", self.add_folder),
            ("Lấy output Review", self.import_review_output),
            ("Lấy output Render", self.import_render_outputs),
            ("Import CSV/Excel", self.import_sheet),
            ("Xóa video", self.delete_selected),
            ("Kiểm tra video", self.check_selected),
            ("Tạo thumbnail từ frame", self.generate_thumbnail),
            ("Áp dụng mẫu metadata", self.apply_template_to_selected),
        ]
        for label, callback in actions:
            button = QPushButton(label)
            if label == "Kiểm tra video":
                button.setObjectName("primaryButton")
            button.clicked.connect(callback)
            toolbar.addWidget(button)
        toolbar.addStretch(1)
        panel.layout().addLayout(toolbar)
        filter_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Lọc theo tên file, title, tag...")
        self.search.textChanged.connect(self.refresh)
        filter_row.addWidget(QLabel("Tìm kiếm"))
        filter_row.addWidget(self.search, 1)
        panel.layout().addLayout(filter_row)
        self.root.addWidget(panel)

        self.table = QTableWidget(0, 18)
        self.table.setHorizontalHeaderLabels(
            [
                "Chọn",
                "STT",
                "Thumbnail",
                "Tên file",
                "Đường dẫn",
                "Thời lượng",
                "Dung lượng",
                "Tỷ lệ",
                "Resolution",
                "Codec",
                "Kiểm tra",
                "Tiêu đề",
                "Mô tả",
                "Hashtag/tags",
                "Thumbnail riêng",
                "Nền tảng dự kiến",
                "Số kênh",
                "Đã từng đăng",
            ]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(11, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(12, QHeaderView.ResizeMode.Stretch)
        self.root.addWidget(self.table)

    def refresh(self) -> None:
        rows = self.owner.cached_reup_videos()
        # Preserve checkbox selection across refreshes (refresh_all fires on
        # queue events; resetting would wipe the user's ticked rows).
        checked_ids = set(self._selected_video_ids())
        term = self.search.text().strip().casefold() if hasattr(self, "search") else ""
        if term:
            rows = [
                row
                for row in rows
                if term
                in " ".join(
                    [
                        str(row.get("file_name") or ""),
                        str(row.get("path") or ""),
                        str(row.get("title") or ""),
                        str(row.get("description") or ""),
                        ", ".join(normalize_tags(row.get("tags") or [])),
                    ]
                ).casefold()
            ]
        self.table.setRowCount(len(rows))
        for row_index, video in enumerate(rows):
            video_id = str(video.get("id") or "")
            self._set_check_item(row_index, video_id, checked=video_id in checked_ids)
            metadata = video.get("metadata") if isinstance(video.get("metadata"), dict) else {}
            values = [
                str(row_index + 1),
                "Có" if metadata.get("thumbnail_path") else "",
                str(video.get("file_name") or Path(str(video.get("path") or "")).name),
                str(video.get("file_path") or video.get("path") or ""),
                _format_duration(float(video.get("duration") or 0)),
                _format_size(int(video.get("size") or video.get("size_bytes") or 0)),
                str(video.get("ratio") or metadata.get("ratio") or ""),
                str(video.get("resolution") or metadata.get("resolution") or ""),
                str(video.get("codec") or metadata.get("codec") or ""),
                str(video.get("status") or ""),
                str(video.get("title") or ""),
                str(video.get("description") or ""),
                ", ".join(normalize_tags(video.get("tags") or [])),
                str(metadata.get("thumbnail_path") or ""),
                str(metadata.get("platforms") or ""),
                str(metadata.get("target_count") or 0),
                self._duplicate_label(video),
            ]
            for col, value in zip(range(1, 18), values, strict=True):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col in {11, 12, 13, 14, 15}:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row_index, col, item)

    def add_one_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Thêm video vào kho", "", VIDEO_FILTER)
        if path:
            self.add_video_paths([path])

    def add_many_videos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Thêm nhiều video vào kho", "", VIDEO_FILTER)
        self.add_video_paths(paths)

    def add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Thêm thư mục video vào kho")
        if not folder:
            return
        paths = [
            str(path)
            for path in Path(folder).iterdir()
            if path.suffix.lower() in {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}
        ]
        self.add_video_paths(paths)

    def import_review_output(self) -> None:
        outputs = []
        for job in self.owner.database.list_jobs(300):
            output = str(job.get("output_path") or (job.get("payload") or {}).get("output_path") or "")
            if job.get("job_type") in {"recap_result", "render"} and output and Path(output).is_file():
                outputs.append(output)
                break
        self.add_video_paths(outputs)

    def import_render_outputs(self) -> None:
        outputs = []
        for job in self.owner.database.list_jobs(500):
            output = str(job.get("output_path") or (job.get("payload") or {}).get("output_path") or "")
            if output and Path(output).is_file():
                outputs.append(output)
        self.add_video_paths(outputs)

    def import_sheet(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import danh sách video", "", "CSV/Excel (*.csv *.xlsx);;All files (*.*)"
        )
        if not path:
            return
        rows = _read_video_sheet(path)
        for item in rows:
            video = self._video_asset_from_path(str(item.get("path") or ""))
            if not video:
                continue
            video.title = str(item.get("title") or video.title)
            video.description = str(item.get("description") or "")
            video.tags = normalize_tags(item.get("tags") or "")
            self.owner.database.upsert_reup_video(video)
        self.refresh()
        self.owner.refresh_all()

    def add_video_paths(self, paths: list[str]) -> None:
        added = 0
        existing = {str(row.get("path") or "") for row in self.owner.database.list_reup_videos(limit=10000)}
        for path in paths:
            if not path or path in existing:
                continue
            video = self._video_asset_from_path(path)
            if video is None:
                continue
            self.owner.database.upsert_reup_video(video)
            existing.add(path)
            added += 1
        self.owner.log_requested.emit(f"Kho video: đã thêm {added} video.")
        self.refresh()
        self.owner.refresh_all()

    def delete_selected(self) -> None:
        ids = self._selected_video_ids()
        if not ids:
            return
        with self.owner.database.connect() as db:
            placeholders = ",".join("?" for _ in ids)
            db.execute(f"DELETE FROM reup_videos WHERE id IN ({placeholders})", ids)
        self.refresh()
        self.owner.refresh_all()

    def check_selected(self) -> None:
        self._sync_table_edits()
        ids = self._selected_video_ids()
        if not ids:
            ids = [str(row.get("id")) for row in self.owner.database.list_reup_videos(limit=5000)]
        checked = 0
        rows = {str(row.get("id")): row for row in self.owner.database.list_reup_videos(limit=5000)}
        for video_id in ids:
            row = rows.get(video_id)
            if not row:
                continue
            asset = self._video_asset_from_path(str(row.get("path") or row.get("file_path") or ""))
            if asset is None:
                continue
            asset.title = str(row.get("title") or asset.title)
            asset.description = str(row.get("description") or "")
            asset.tags = normalize_tags(row.get("tags") or [])
            self.owner.database.upsert_reup_video(asset)
            checked += 1
        self.owner.log_requested.emit(f"Kho video: đã kiểm tra {checked} video.")
        self.refresh()
        self.owner.refresh_all()

    def generate_thumbnail(self) -> None:
        ids = self._selected_video_ids()
        if not ids:
            return
        rows = {str(row.get("id")): row for row in self.owner.database.list_reup_videos(limit=5000)}
        generated = 0
        for video_id in ids:
            row = rows.get(video_id)
            if not row:
                continue
            path = Path(str(row.get("path") or ""))
            if not path.is_file():
                continue
            out_dir = Path(self.owner.config.output_dir or path.parent) / "reup_thumbnails"
            out_dir.mkdir(parents=True, exist_ok=True)
            thumb = out_dir / f"{path.stem}_{video_id[-8:]}.jpg"
            command = [
                self.owner.config.ffmpeg_path or "ffmpeg",
                "-y",
                "-hide_banner",
                "-ss",
                "00:00:01",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(thumb),
            ]
            try:
                self.ffmpeg.run_command(command)
            except Exception as exc:
                self.owner.log_requested.emit(f"Tạo thumbnail lỗi {path.name}: {exc}")
                continue
            metadata = dict(row.get("metadata") or {})
            metadata["thumbnail_path"] = str(thumb)
            asset = ReupVideoAsset(
                id=video_id,
                campaign_id=str(row.get("campaign_id") or ""),
                path=str(path),
                title=str(row.get("title") or path.stem),
                description=str(row.get("description") or ""),
                tags=normalize_tags(row.get("tags") or []),
                duration=float(row.get("duration") or 0),
                size_bytes=int(row.get("size_bytes") or row.get("size") or 0),
                width=int(row.get("width") or 0),
                height=int(row.get("height") or 0),
                status=str(row.get("status") or "OK"),
                metadata=metadata,
            )
            self.owner.database.upsert_reup_video(asset)
            generated += 1
        self.owner.log_requested.emit(f"Kho video: đã tạo {generated} thumbnail.")
        self.refresh()

    def apply_template_to_selected(self) -> None:
        templates = self.owner.database.list_metadata_templates()
        if not templates:
            QMessageBox.information(self, "Chưa có template", "Hãy tạo mẫu metadata trước.")
            return
        names = [str(item.get("name") or item.get("id")) for item in templates]
        name, ok = QInputDialog.getItem(self, "Chọn mẫu metadata", "Mẫu", names, 0, False)
        if not ok:
            return
        template = MetadataTemplate.from_row(templates[names.index(name)])
        rows = {str(row.get("id")): row for row in self.owner.database.list_reup_videos(limit=5000)}
        ids = self._selected_video_ids() or list(rows.keys())
        for index, video_id in enumerate(ids, start=1):
            row = rows.get(video_id)
            if not row:
                continue
            rendered = apply_metadata_template(
                template,
                video=row,
                platform=str(template.platform or "all"),
                channel="",
                index=index,
            )
            metadata = dict(row.get("metadata") or {})
            metadata["platforms"] = template.platform
            asset = ReupVideoAsset(
                id=video_id,
                campaign_id=str(row.get("campaign_id") or ""),
                path=str(row.get("path") or ""),
                title=rendered["title"],
                description=rendered["description"],
                tags=rendered["tags"],
                duration=float(row.get("duration") or 0),
                size_bytes=int(row.get("size_bytes") or row.get("size") or 0),
                width=int(row.get("width") or 0),
                height=int(row.get("height") or 0),
                status=str(row.get("status") or "OK"),
                metadata=metadata,
            )
            self.owner.database.upsert_reup_video(asset)
        self.refresh()
        self.owner.refresh_all()

    def _video_asset_from_path(self, path: str) -> ReupVideoAsset | None:
        source = Path(path)
        video_id = video_asset_id(path)
        if not source.is_file():
            return ReupVideoAsset(
                id=video_id,
                campaign_id="",
                path=path,
                title=source.stem,
                status="Lỗi: file không tồn tại",
            )
        size = source.stat().st_size
        metadata: dict[str, Any] = {}
        status = "OK"
        duration = 0.0
        width = 0
        height = 0
        try:
            meta = self.ffmpeg.probe_video(str(source), require_audio=False)
            duration = float(meta.duration or 0)
            width = int(meta.width or 0)
            height = int(meta.height or 0)
            codec = meta.video_streams[0].codec if meta.video_streams else ""
            metadata.update(
                {
                    "ratio": f"{width}:{height}" if width and height else "",
                    "resolution": f"{width}x{height}" if width and height else "",
                    "codec": codec,
                    "video_hash": video_content_hash(str(source)),
                }
            )
            if not meta.video_streams:
                status = "Lỗi: thiếu video stream"
            elif duration <= 0:
                status = "Lỗi: duration không hợp lệ"
            elif not meta.audio_streams:
                status = "Cảnh báo: không có audio"
        except Exception as exc:
            status = f"Lỗi probe: {exc}"
        return ReupVideoAsset(
            id=video_id,
            campaign_id="",
            path=str(source),
            title=source.stem,
            duration=duration,
            size_bytes=size,
            width=width,
            height=height,
            status=status,
            metadata=metadata,
        )

    def _duplicate_label(self, video: dict[str, Any]) -> str:
        metadata = video.get("metadata") if isinstance(video.get("metadata"), dict) else {}
        digest = str(video.get("video_hash") or metadata.get("video_hash") or "")
        if not digest:
            return "Chưa kiểm tra"
        rows = self.owner.database.find_uploaded_video_history(video_hash=digest, limit=1)
        return "Có" if rows else "Chưa"

    def _selected_video_ids(self) -> list[str]:
        ids = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                ids.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
        return [item for item in ids if item]

    def _sync_table_edits(self) -> None:
        rows = {str(row.get("id")): row for row in self.owner.database.list_reup_videos(limit=5000)}
        for row_index in range(self.table.rowCount()):
            item = self.table.item(row_index, 0)
            video_id = str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""
            row = rows.get(video_id)
            if not row:
                continue
            metadata = dict(row.get("metadata") or {})
            metadata["thumbnail_path"] = _table_text(self.table, row_index, 14)
            metadata["platforms"] = _table_text(self.table, row_index, 15)
            asset = ReupVideoAsset(
                id=video_id,
                campaign_id=str(row.get("campaign_id") or ""),
                path=str(row.get("path") or ""),
                title=_table_text(self.table, row_index, 11),
                description=_table_text(self.table, row_index, 12),
                tags=normalize_tags(_table_text(self.table, row_index, 13)),
                duration=float(row.get("duration") or 0),
                size_bytes=int(row.get("size_bytes") or row.get("size") or 0),
                width=int(row.get("width") or 0),
                height=int(row.get("height") or 0),
                status=str(row.get("status") or ""),
                metadata={**(row.get("metadata") or {}), **metadata},
            )
            self.owner.database.upsert_reup_video(asset)

    def _set_check_item(self, row: int, video_id: str, *, checked: bool = False) -> None:
        item = QTableWidgetItem("")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, video_id)
        self.table.setItem(row, 0, item)


class ReupTemplatesPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.current_template_id = ""
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._build()

    def _build(self) -> None:
        editor = _panel("Mẫu metadata")
        form = QFormLayout()
        self.name = QLineEdit()
        self.platform = QComboBox()
        for label, value in [
            ("Tất cả", "all"),
            ("YouTube", "youtube"),
            ("Facebook Reels", "facebook-reels"),
            ("TikTok", "tiktok"),
        ]:
            self.platform.addItem(label, value)
        self.title_template = QLineEdit("{title}")
        self.description_template = QPlainTextEdit()
        self.description_template.setMinimumHeight(84)
        self.hashtag_template = QLineEdit("#{date} #{platform}")
        self.tag_template = QLineEdit("review, recap")
        self.category = QLineEdit()
        self.privacy = QComboBox()
        for label, value in [
            ("Private", "private"),
            ("Public", "public"),
            ("Unlisted", "unlisted"),
            ("SELF_ONLY", "SELF_ONLY"),
        ]:
            self.privacy.addItem(label, value)
        self.default = QCheckBox("Đặt làm mặc định cho nền tảng")
        form.addRow("Tên mẫu", self.name)
        form.addRow("Nền tảng", self.platform)
        form.addRow("Title template", self.title_template)
        form.addRow("Description template", self.description_template)
        form.addRow("Hashtag template", self.hashtag_template)
        form.addRow("Tag template", self.tag_template)
        form.addRow("Category", self.category)
        form.addRow("Privacy", self.privacy)
        form.addRow("", self.default)
        editor.layout().addLayout(form)
        row = QHBoxLayout()
        save = QPushButton("Lưu template")
        new = QPushButton("Tạo mới")
        delete = QPushButton("Xóa")
        save.setObjectName("primaryButton")
        delete.setObjectName("dangerButton")
        save.clicked.connect(self.save_template)
        new.clicked.connect(self.new_template)
        delete.clicked.connect(self.delete_template)
        row.addWidget(save)
        row.addWidget(new)
        row.addWidget(delete)
        row.addStretch(1)
        editor.layout().addLayout(row)
        self.root.addWidget(editor)

        hint = QLabel(
            "Biến hỗ trợ: {filename}, {title}, {date}, {time}, {platform}, {channel}, {account}, "
            "{index}, {random_number}, {random_keyword}, {duration}, {resolution}, {video_duration}"
        )
        hint.setObjectName("fieldHint")
        hint.setWordWrap(True)
        self.root.addWidget(hint)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Tên", "Nền tảng", "Title", "Tags", "Privacy", "Mặc định"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.load_selected)
        self.root.addWidget(self.table)

    def refresh(self) -> None:
        rows = self.owner.database.list_metadata_templates()
        self.table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            values = [
                str(item.get("name") or ""),
                _platform_label(str(item.get("platform") or "")),
                str(item.get("title_template") or ""),
                str(item.get("tag_template") or item.get("hashtag_template") or ""),
                str(item.get("privacy") or ""),
                "Có" if item.get("is_default") else "",
            ]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item.get("id"))
                self.table.setItem(row, col, cell)

    def save_template(self) -> None:
        template = MetadataTemplate(
            id=self.current_template_id or f"template_{int(time.time() * 1000)}",
            name=self.name.text().strip() or "Mẫu metadata",
            platform=str(self.platform.currentData() or "all"),
            title_template=self.title_template.text().strip() or "{title}",
            description_template=self.description_template.toPlainText(),
            hashtag_template=self.hashtag_template.text(),
            tag_template=self.tag_template.text(),
            category=self.category.text(),
            privacy=str(self.privacy.currentData() or "private"),
            is_default=self.default.isChecked(),
        )
        self.current_template_id = self.owner.database.save_metadata_template(template)
        self.refresh()
        self.owner.refresh_all()

    def new_template(self) -> None:
        self.current_template_id = ""
        self.name.clear()
        self.title_template.setText("{title}")
        self.description_template.clear()
        self.hashtag_template.setText("#{date} #{platform}")
        self.tag_template.setText("review, recap")
        self.category.clear()
        self.default.setChecked(False)

    def delete_template(self) -> None:
        if not self.current_template_id:
            return
        self.owner.database.delete_metadata_template(self.current_template_id)
        self.new_template()
        self.refresh()
        self.owner.refresh_all()

    def load_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        template_id = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        item = next(
            (row for row in self.owner.database.list_metadata_templates() if row.get("id") == template_id), None
        )
        if not item:
            return
        self.current_template_id = str(item.get("id") or "")
        self.name.setText(str(item.get("name") or ""))
        _set_combo_data(self.platform, item.get("platform") or "all")
        self.title_template.setText(str(item.get("title_template") or "{title}"))
        self.description_template.setPlainText(str(item.get("description_template") or ""))
        self.hashtag_template.setText(str(item.get("hashtag_template") or ""))
        self.tag_template.setText(str(item.get("tag_template") or ""))
        self.category.setText(str(item.get("category") or ""))
        _set_combo_data(self.privacy, item.get("privacy") or "private")
        self.default.setChecked(bool(item.get("is_default")))


class ReupHistoryLogPage(QWidget):
    def __init__(self, owner: Any):
        super().__init__()
        self.owner = owner
        self.root = QVBoxLayout(self)
        self.root.setSpacing(12)
        self._build()

    def _build(self) -> None:
        panel = _panel("Lịch sử / Log Reup")
        row = QHBoxLayout()
        for label, callback in [
            ("Tải lại", self.refresh),
            ("Chạy pending", lambda: self.owner.run_jobs(self._jobs_by_status({"pending", "ready", "retrying"}))),
            ("Retry toàn bộ lỗi", self.retry_failed),
            ("Export CSV", self.export_csv),
        ]:
            button = QPushButton(label)
            button.clicked.connect(callback)
            row.addWidget(button)
        row.addStretch(1)
        panel.layout().addLayout(row)
        self.root.addWidget(panel)
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["Job", "Nền tảng", "Tài khoản", "Video", "Trạng thái", "Progress", "Remote", "URL", "Lỗi", "Cập nhật"]
        )
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.show_log)
        self.root.addWidget(self.table)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(150)
        self.root.addWidget(self.log)

    def refresh(self) -> None:
        jobs = self.owner.cached_reup_jobs()
        self.table.setRowCount(len(jobs))
        for row, job in enumerate(jobs):
            values = [
                job.get("id", ""),
                _platform_label(str(job.get("platform") or "")),
                job.get("account_id", ""),
                Path(str(job.get("video_path") or "")).name,
                job.get("status", ""),
                str(job.get("progress", "")),
                job.get("remote_id", ""),
                job.get("publish_url", ""),
                job.get("error_message", ""),
                _format_time(float(job.get("updated_at") or 0)),
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, job.get("id"))
                self.table.setItem(row, col, item)

    def show_log(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        job_id = str(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) or "")
        logs = self.owner.database.list_reup_logs(job_id, limit=800)
        self.log.setPlainText(
            "\n".join(f"{_format_time(float(item.get('created_at') or 0))} | {item.get('message')}" for item in logs)
        )

    def retry_failed(self) -> None:
        for job_id in self._jobs_by_status({"failed"}):
            self.owner.queue.retry_job(job_id)
        self.refresh()

    def export_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export lịch sử Reup", "reup_history.csv", "CSV (*.csv)")
        if not path:
            return
        jobs = self.owner.database.list_reup_jobs(limit=5000)
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(jobs[0].keys()) if jobs else ["id"])
            writer.writeheader()
            writer.writerows(jobs)

    def _jobs_by_status(self, statuses: set[str]) -> list[str]:
        return [
            str(job["id"])
            for job in self.owner.database.list_reup_jobs(limit=5000)
            if str(job.get("status") or "") in statuses
        ]


def _panel(title: str) -> QWidget:
    panel = QWidget()
    panel.setObjectName("panel")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(10)
    label = QLabel(title)
    label.setObjectName("panelTitle")
    layout.addWidget(label)
    return panel


def _stat_card(title: str) -> tuple[QWidget, QLabel]:
    card = QWidget()
    card.setObjectName("statCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(12, 10, 12, 10)
    label = QLabel(title)
    label.setObjectName("statTitle")
    value = QLabel("0")
    value.setObjectName("statBigValue")
    layout.addWidget(label)
    layout.addWidget(value)
    return card, value


def _social_account_row(account: SocialAccount) -> dict[str, str]:
    return {
        "key": f"{account.platform}:{account.id}",
        "platform": normalize_platform(account.platform),
        "id": account.id,
        "name": account.display_name or account.public_id or account.id,
        "status": status_label(account.status),
        "permission": account.posting_permission_label,
        "source": "OAuth",
        "group": str(account.metadata.get("group") or ""),
        "is_default": "1" if account.is_default else "0",
    }


def _count_accounts(accounts: list[SocialAccount], platform: str, vault_account_ids: list[str]) -> int:
    social_ids = {account.id for account in accounts if normalize_platform(account.platform) == platform}
    legacy = [account_id for account_id in vault_account_ids if account_id not in social_ids]
    return len(social_ids) + len(legacy)


def _platform_label(platform: str) -> str:
    value = normalize_platform(platform)
    if value == "youtube":
        return "YouTube"
    if value == "facebook-reels":
        return "Facebook Reels"
    if value == "tiktok":
        return "TikTok"
    if value == "all":
        return "Tất cả"
    return platform


def _format_time(value: float) -> str:
    if not value:
        return ""
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")


def _move_into_allowed_window(value: datetime, windows_text: str) -> datetime:
    windows = []
    for chunk in (windows_text or "").split(","):
        if "-" not in chunk:
            continue
        start_raw, end_raw = [part.strip() for part in chunk.split("-", 1)]
        try:
            start_hour, start_minute = [int(part) for part in start_raw.split(":", 1)]
            end_hour, end_minute = [int(part) for part in end_raw.split(":", 1)]
        except Exception:
            continue
        windows.append((start_hour * 60 + start_minute, end_hour * 60 + end_minute))
    if not windows:
        return value
    minute = value.hour * 60 + value.minute
    for start, end in windows:
        if start <= minute <= end:
            return value
    next_start = min((start for start, _end in windows if start > minute), default=windows[0][0])
    day_offset = 1 if next_start <= minute else 0
    adjusted = value.replace(hour=next_start // 60, minute=next_start % 60, second=0, microsecond=0)
    if day_offset:
        adjusted = datetime.fromtimestamp(adjusted.timestamp() + 86400, adjusted.tzinfo)
    return adjusted


def _format_duration(value: float) -> str:
    seconds = max(0, int(value))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"


def _format_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def _ratio_text(video: dict[str, Any]) -> str:
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if not width or not height:
        return ""
    return f"{width}:{height}"


def _table_text(table: QTableWidget, row: int, col: int) -> str:
    item = table.item(row, col)
    return item.text().strip() if item else ""


def _read_video_sheet(path: str) -> list[dict[str, str]]:
    source = Path(path)
    if source.suffix.lower() == ".xlsx":
        try:
            import openpyxl
        except Exception:
            return []
        workbook = openpyxl.load_workbook(source, read_only=True, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []
        headers = [str(value or "").strip() for value in rows[0]]
        output: list[dict[str, str]] = []
        for raw in rows[1:]:
            item = {headers[index]: str(value or "").strip() for index, value in enumerate(raw) if index < len(headers)}
            path_value = item.get("path") or item.get("video_path") or item.get("file") or item.get("Đường dẫn") or ""
            if path_value:
                output.append(
                    {
                        "path": path_value,
                        "title": item.get("title") or item.get("Tiêu đề") or "",
                        "description": item.get("description") or item.get("Mô tả") or "",
                        "tags": item.get("tags") or item.get("hashtags") or "",
                    }
                )
        return output
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        output = []
        for row in csv.DictReader(handle):
            path_value = row.get("path") or row.get("video_path") or row.get("file") or row.get("Đường dẫn") or ""
            if path_value:
                output.append(
                    {
                        "path": path_value,
                        "title": row.get("title") or row.get("Tiêu đề") or "",
                        "description": row.get("description") or row.get("Mô tả") or "",
                        "tags": row.get("tags") or row.get("hashtags") or "",
                    }
                )
        return output


def _default_privacy(platform: str) -> str:
    value = normalize_platform(platform)
    if value == "tiktok":
        return "SELF_ONLY"
    if value == "youtube":
        return "private"
    return "public"


def _set_combo_data(combo: QComboBox, value: Any) -> None:
    index = combo.findData(value)
    if index >= 0:
        combo.setCurrentIndex(index)
