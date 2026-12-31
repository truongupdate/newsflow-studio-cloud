from __future__ import annotations

import json
import logging
import math
import mimetypes
import os
import re
import subprocess
import time
import urllib.parse
import uuid
import webbrowser
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import requests

from app.config.secrets import get_env_secret
from app.core.facebook_graph import normalize_facebook_graph_version
from app.core.http_retry import (
    is_retryable_http_status,
    redact_secrets,
    response_retry_reason,
    run_with_retry,
)
from app.core.reup.models import ReupJob, caption_with_tags, normalize_platform, schedule_time_to_rfc3339
from app.core.reup.token_store import TokenVault

logger = logging.getLogger(__name__)
ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]

# Per-request-type timeouts (seconds). Short JSON/metadata/OAuth calls must not hang
# for minutes, while large file uploads need a longer — but still finite — ceiling so a
# stalled socket can never block the queue forever.
DEFAULT_METADATA_TIMEOUT = 30
DEFAULT_UPLOAD_TIMEOUT = 600
YOUTUBE_SHORTS_SUFFIX = "#shorts"
YOUTUBE_TITLE_LIMIT = 100


def _ensure_youtube_shorts_title(title: str, *, limit: int = YOUTUBE_TITLE_LIMIT) -> str:
    base = str(title or "").strip()
    base = re.sub(r"(?:^|\s)#shorts\b", " ", base, flags=re.IGNORECASE)
    base = re.sub(r"\s+", " ", base).strip()
    suffix = f" {YOUTUBE_SHORTS_SUFFIX}"
    max_base = max(0, limit - len(suffix))
    if len(base) > max_base:
        base = base[:max_base].rstrip()
    return f"{base}{suffix}".strip()


class ReupAuthError(RuntimeError):
    pass


class ReupUploadError(RuntimeError):
    pass


class ReupPermanentUploadError(ReupUploadError):
    pass


class PlatformUploader(ABC):
    platform = ""

    def __init__(
        self,
        vault: TokenVault | None = None,
        *,
        account_id: str = "default",
        timeout: int = DEFAULT_METADATA_TIMEOUT,
        upload_timeout: int | None = None,
    ):
        self.vault = vault or TokenVault()
        self.account_id = account_id or "default"
        # Short metadata/OAuth/JSON requests use ``timeout``; large file uploads use the
        # longer ``upload_timeout`` so a big PUT is not killed prematurely while a stuck
        # metadata call still fails fast instead of hanging the queue.
        self.timeout = timeout
        self.upload_timeout = upload_timeout if upload_timeout is not None else max(timeout, DEFAULT_UPLOAD_TIMEOUT)

    @abstractmethod
    def login(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def checkAuth(self) -> bool:
        raise NotImplementedError

    def getAccountInfo(self) -> dict[str, Any]:
        ok = self.checkAuth()
        return {"ok": ok, "account_id": self.account_id, "platform": self.platform}

    @abstractmethod
    def uploadVideo(
        self, job: ReupJob, *, on_progress: ProgressCallback | None = None, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def uploadThumbnail(
        self, remote_id: str, thumbnail_path: str, *, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def schedulePost(self, job: ReupJob, remote_id: str, *, on_log: LogCallback | None = None) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def getUploadStatus(self, remote_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def retryJob(
        self, job: ReupJob, *, on_progress: ProgressCallback | None = None, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        return self.uploadVideo(job, on_progress=on_progress, on_log=on_log)

    def _account(self) -> dict[str, Any]:
        account = self.vault.load_account(self.platform, self.account_id)
        if not account:
            raise ReupAuthError(
                f"Chưa cấu hình token cho {self.platform}/{self.account_id}. "
                f"Tạo account trong {self.vault.path} hoặc dùng helper OAuth theo tài liệu."
            )
        return account

    def _log(self, on_log: LogCallback | None, message: str) -> None:
        if on_log:
            on_log(message)


class YouTubeUploader(PlatformUploader):
    platform = "youtube"
    scope = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"

    def login(self) -> dict[str, Any]:
        account = self.vault.load_account(self.platform, self.account_id)
        client_id = account.get("client_id") or get_env_secret(
            "YOUTUBE_CLIENT_ID", os.environ.get("YOUTUBE_CLIENT_ID", "")
        )
        client_secret = account.get("client_secret") or get_env_secret(
            "YOUTUBE_CLIENT_SECRET", os.environ.get("YOUTUBE_CLIENT_SECRET", "")
        )
        if not client_id or not client_secret:
            raise ReupAuthError("YouTube OAuth cần client_id và client_secret trong token vault hoặc env.")

        state = uuid.uuid4().hex
        server = _OAuthCallbackServer(("127.0.0.1", 0), _OAuthCallbackHandler, state=state)
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/callback"
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": self.scope,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
        webbrowser.open(auth_url)
        server.handle_request()
        if server.error:
            raise ReupAuthError(server.error)
        if not server.code:
            raise ReupAuthError("Không nhận được OAuth code từ YouTube.")

        token = _request_with_retry(
            "POST",
            "https://oauth2.googleapis.com/token",
            data={
                "code": server.code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            timeout=self.timeout,
            context="YouTube OAuth token",
            account=self.account_id,
            error_cls=ReupAuthError,
        )
        data = _json_or_error(token, "YouTube OAuth token exchange failed")
        expires_in = int(data.get("expires_in") or 3600)
        account.update(
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "access_token": data.get("access_token", ""),
                "refresh_token": data.get("refresh_token") or account.get("refresh_token", ""),
                "expires_at": time.time() + expires_in,
            }
        )
        self.vault.save_account(self.platform, self.account_id, account)
        return {"ok": True, "account_id": self.account_id}

    def checkAuth(self) -> bool:
        self.getAccountInfo()
        return True

    def getAccountInfo(self) -> dict[str, Any]:
        token = self._access_token()
        response = _request_with_retry(
            "GET",
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "id,snippet,status", "mine": "true"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=self.timeout,
            context="YouTube channels.list",
            account=self.account_id,
            error_cls=ReupAuthError,
        )
        if response.status_code == 403 and "quota" in response.text.lower():
            raise ReupPermanentUploadError(f"YouTube quota/API error: {response.text[:500]}")
        if response.status_code >= 400:
            raise ReupAuthError(f"YouTube OAuth không hợp lệ: {response.status_code} {response.text[:500]}")
        data = response.json() if response.content else {}
        item = (data.get("items") or [{}])[0]
        snippet = item.get("snippet") or {}
        return {
            "ok": True,
            "platform": self.platform,
            "account_id": self.account_id,
            "channel_id": item.get("id") or "",
            "display_name": snippet.get("title") or item.get("id") or self.account_id,
            "custom_url": snippet.get("customUrl") or "",
            "country": snippet.get("country") or "",
            "raw": item,
        }

    def uploadVideo(
        self, job: ReupJob, *, on_progress: ProgressCallback | None = None, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        token = self._access_token()
        path = Path(job.video_path)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy video: {job.video_path}")
        size = path.stat().st_size
        privacy = job.privacy or "private"
        publish_at = schedule_time_to_rfc3339(job.schedule_time)
        if publish_at:
            privacy = "private"
        category_id = str(job.options.get("category_id") or "22")
        body: dict[str, Any] = {
            "snippet": {
                "title": _ensure_youtube_shorts_title(job.title),
                "description": job.description,
                "tags": job.tags,
                "categoryId": category_id,
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": bool(job.options.get("made_for_kids", False)),
            },
        }
        if publish_at:
            body["status"]["publishAt"] = publish_at
        mime_type = mimetypes.guess_type(str(path))[0] or "video/*"
        self._log(on_log, "YouTube: tạo resumable upload session qua videos.insert.")
        start = _request_with_retry(
            "POST",
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": mime_type,
            },
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout,
            context="YouTube videos.insert",
            account=self.account_id,
            on_log=on_log,
        )
        if start.status_code >= 400:
            _raise_response_error("YouTube videos.insert", start)
        upload_url = start.headers.get("Location")
        if not upload_url:
            raise ReupUploadError("YouTube không trả về resumable upload URL.")
        result = self._put_resumable_file(
            upload_url,
            path,
            token=token,
            mime_type=mime_type,
            on_progress=on_progress,
            on_log=on_log,
        )
        remote_id = str(result.get("id") or "")
        thumbnail_result: dict[str, Any] = {}
        if job.thumbnail_path and remote_id:
            thumbnail_result = self.uploadThumbnail(remote_id, job.thumbnail_path, on_log=on_log)
        url = f"https://www.youtube.com/watch?v={remote_id}" if remote_id else ""
        return {
            "remote_id": remote_id,
            "publish_url": url,
            "raw": result,
            "thumbnail": thumbnail_result,
        }

    def uploadThumbnail(
        self, remote_id: str, thumbnail_path: str, *, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        path = Path(thumbnail_path)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy thumbnail: {thumbnail_path}")
        token = self._access_token()
        mime_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
        self._log(on_log, "YouTube: upload thumbnail bằng thumbnails.set.")
        response = _request_with_retry(
            "POST",
            "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
            params={"videoId": remote_id},
            headers={"Authorization": f"Bearer {token}", "Content-Type": mime_type},
            data=path.read_bytes(),
            timeout=self.upload_timeout,
            context="YouTube thumbnails.set",
            account=self.account_id,
            on_log=on_log,
        )
        if response.status_code >= 400:
            if _is_youtube_thumbnail_permission_error(response):
                warning = (
                    "YouTube: không thể đặt custom thumbnail cho kênh hiện tại; "
                    "video vẫn đã đăng thành công. Thường cần xác minh kênh hoặc bật Advanced features."
                )
                self._log(on_log, warning)
                self._log(on_log, _api_error_message("YouTube thumbnails.set", response))
                return {
                    "remote_id": remote_id,
                    "warning": warning,
                    "skipped": True,
                }
            _raise_response_error("YouTube thumbnails.set", response)
        return response.json() if response.content else {"ok": True}

    def schedulePost(self, job: ReupJob, remote_id: str, *, on_log: LogCallback | None = None) -> dict[str, Any]:
        self._log(on_log, "YouTube: schedule được gắn trong videos.insert bằng publishAt.")
        return {"remote_id": remote_id, "publishAt": schedule_time_to_rfc3339(job.schedule_time)}

    def getUploadStatus(self, remote_id: str) -> dict[str, Any]:
        token = self._access_token()
        response = _request_with_retry(
            "GET",
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "status,processingDetails", "id": remote_id},
            headers={"Authorization": f"Bearer {token}"},
            timeout=self.timeout,
            context="YouTube videos.list",
            account=self.account_id,
        )
        if response.status_code >= 400:
            _raise_response_error("YouTube videos.list", response)
        return response.json()

    def _access_token(self) -> str:
        account = self._account()
        token = str(account.get("access_token") or "")
        expires_at = float(account.get("expires_at") or 0)
        if token and expires_at > time.time() + 60:
            return token
        refresh_token = account.get("refresh_token")
        client_id = account.get("client_id") or get_env_secret(
            "YOUTUBE_CLIENT_ID", os.environ.get("YOUTUBE_CLIENT_ID", "")
        )
        client_secret = account.get("client_secret") or get_env_secret(
            "YOUTUBE_CLIENT_SECRET", os.environ.get("YOUTUBE_CLIENT_SECRET", "")
        )
        if not refresh_token or not client_id or not client_secret:
            raise ReupAuthError("YouTube token hết hạn hoặc chưa có refresh_token/client OAuth.")
        response = _request_with_retry(
            "POST",
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=self.timeout,
            context="YouTube refresh token",
            account=self.account_id,
            error_cls=ReupAuthError,
        )
        data = _json_or_error(response, "YouTube refresh token failed")
        account["access_token"] = data.get("access_token", "")
        account["expires_at"] = time.time() + int(data.get("expires_in") or 3600)
        self.vault.save_account(self.platform, self.account_id, account)
        return str(account["access_token"])

    def _put_resumable_file(
        self,
        upload_url: str,
        path: Path,
        *,
        token: str,
        mime_type: str,
        on_progress: ProgressCallback | None,
        on_log: LogCallback | None,
    ) -> dict[str, Any]:
        chunk_size = 8 * 1024 * 1024
        total = path.stat().st_size
        uploaded = 0
        transient_failures = 0
        with path.open("rb") as handle:
            while uploaded < total:
                handle.seek(uploaded)
                data = handle.read(min(chunk_size, total - uploaded))
                start = uploaded
                end = uploaded + len(data) - 1
                response = _request_with_retry(
                    "PUT",
                    upload_url,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": mime_type,
                        "Content-Length": str(len(data)),
                        "Content-Range": f"bytes {start}-{end}/{total}",
                    },
                    data=data,
                    timeout=self.upload_timeout,
                    context="YouTube resumable upload chunk",
                    account=self.account_id,
                    on_log=on_log,
                )
                if response.status_code in {200, 201}:
                    if on_progress:
                        on_progress(100, "YouTube upload hoàn tất")
                    return response.json() if response.content else {}
                if response.status_code == 308:
                    uploaded = _uploaded_from_range(response.headers.get("Range")) or (end + 1)
                    percent = int(uploaded / max(total, 1) * 100)
                    if on_progress:
                        on_progress(percent, f"YouTube uploading {percent}%")
                    continue
                if is_retryable_http_status(response.status_code):
                    transient_failures += 1
                    if transient_failures > 8:
                        raise ReupUploadError(
                            f"YouTube resumable upload lỗi tạm thời quá nhiều lần: {response_retry_reason(response)}"
                        )
                    self._log(on_log, f"YouTube: {response_retry_reason(response)}, kiểm tra offset để resume.")
                    resumed_offset = self._query_resumable_offset(upload_url, token, total)
                    if resumed_offset >= total:
                        if on_progress:
                            on_progress(100, "YouTube upload hoàn tất")
                        return {}
                    if resumed_offset > uploaded:
                        uploaded = resumed_offset
                        percent = int(uploaded / max(total, 1) * 100)
                        self._log(on_log, f"YouTube: resume từ offset {uploaded}/{total}.")
                        if on_progress:
                            on_progress(percent, f"YouTube resume {percent}%")
                    time.sleep(min(8, 2 ** min(transient_failures, 3)))
                    continue
                _raise_response_error("YouTube resumable upload", response)
        raise ReupUploadError("YouTube upload kết thúc không có response hoàn tất.")

    def _query_resumable_offset(self, upload_url: str, token: str, total: int) -> int:
        response = _request_with_retry(
            "PUT",
            upload_url,
            headers={"Authorization": f"Bearer {token}", "Content-Length": "0", "Content-Range": f"bytes */{total}"},
            timeout=self.timeout,
            context="YouTube resumable offset",
            account=self.account_id,
        )
        if response.status_code == 308:
            return _uploaded_from_range(response.headers.get("Range"))
        if response.status_code in {200, 201}:
            return total
        if response.status_code >= 400:
            _raise_response_error("YouTube resumable offset", response)
        return 0


class TikTokUploader(PlatformUploader):
    platform = "tiktok"

    def login(self) -> dict[str, Any]:
        raise ReupAuthError("TikTok OAuth cần cấu hình app riêng. Lưu user_access_token vào token vault theo tài liệu.")

    def checkAuth(self) -> bool:
        self.getAccountInfo()
        return True

    def getAccountInfo(self) -> dict[str, Any]:
        token = self._access_token()
        response = _request_with_retry(
            "POST",
            "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
            json={},
            timeout=self.timeout,
            context="TikTok creator_info/query",
            account=self.account_id,
            error_cls=ReupAuthError,
        )
        if response.status_code >= 400:
            _raise_response_error("TikTok creator_info/query", response, error_cls=ReupAuthError)
        data = response.json() if response.content else {}
        _raise_tiktok_error(data, "TikTok creator_info/query")
        creator = data.get("data") or {}
        return {
            "ok": True,
            "platform": self.platform,
            "account_id": self.account_id,
            "display_name": creator.get("creator_nickname") or creator.get("creator_username") or self.account_id,
            "username": creator.get("creator_username") or "",
            "privacy_options": creator.get("privacy_level_options") or [],
            "max_video_duration": creator.get("max_video_post_duration_sec") or "",
            "raw": creator,
        }

    def uploadVideo(
        self, job: ReupJob, *, on_progress: ProgressCallback | None = None, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        account = self._account()
        mode = str(account.get("mode") or job.options.get("tiktok_mode") or "content_posting_api")
        if mode == "local_automation":
            return self._upload_with_local_automation(job, account, on_progress=on_progress, on_log=on_log)
        return self._upload_with_content_posting_api(job, on_progress=on_progress, on_log=on_log)

    def uploadThumbnail(
        self, remote_id: str, thumbnail_path: str, *, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        self._log(on_log, "TikTok Content Posting API không nhận thumbnail local trong direct post; bỏ qua thumbnail.")
        return {"remote_id": remote_id, "skipped": True}

    def schedulePost(self, job: ReupJob, remote_id: str, *, on_log: LogCallback | None = None) -> dict[str, Any]:
        self._log(on_log, "TikTok Content Posting API không hỗ trợ schedule local trong adapter này.")
        return {"remote_id": remote_id, "schedule_supported": False}

    def getUploadStatus(self, remote_id: str) -> dict[str, Any]:
        token = self._access_token()
        response = _request_with_retry(
            "POST",
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
            json={"publish_id": remote_id},
            timeout=self.timeout,
            context="TikTok status/fetch",
            account=self.account_id,
        )
        if response.status_code >= 400:
            _raise_response_error("TikTok status/fetch", response)
        return response.json()

    def _upload_with_content_posting_api(
        self, job: ReupJob, *, on_progress: ProgressCallback | None, on_log: LogCallback | None
    ) -> dict[str, Any]:
        token = self._access_token()
        path = Path(job.video_path)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy video: {job.video_path}")
        size = path.stat().st_size
        chunk_size = int(job.options.get("tiktok_chunk_size") or 8 * 1024 * 1024)
        chunk_size = max(5 * 1024 * 1024, min(64 * 1024 * 1024, chunk_size))
        total_chunks = max(1, math.ceil(size / chunk_size))
        caption = caption_with_tags(job.title, job.description, job.tags)[:2200]
        privacy = str(job.options.get("tiktok_privacy") or job.privacy or "SELF_ONLY")
        body = {
            "post_info": {
                "title": caption,
                "privacy_level": privacy,
                "disable_comment": bool(job.options.get("disable_comment", False)),
                "disable_duet": bool(job.options.get("disable_duet", False)),
                "disable_stitch": bool(job.options.get("disable_stitch", False)),
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
            },
        }
        self._log(on_log, "TikTok: khởi tạo Direct Post qua Content Posting API.")
        init = _request_with_retry(
            "POST",
            "https://open.tiktokapis.com/v2/post/publish/video/init/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
            json=body,
            timeout=self.timeout,
            context="TikTok video/init",
            account=self.account_id,
            on_log=on_log,
        )
        data = _json_or_error(init, "TikTok video/init failed")
        _raise_tiktok_error(data, "TikTok video/init")
        upload_url = data.get("data", {}).get("upload_url")
        publish_id = data.get("data", {}).get("publish_id")
        if not upload_url or not publish_id:
            raise ReupUploadError(f"TikTok không trả upload_url/publish_id: {data}")
        self._put_chunked_file_to_upload_url(
            upload_url, path, chunk_size=chunk_size, on_progress=on_progress, on_log=on_log
        )
        status = self.getUploadStatus(str(publish_id))
        return {"remote_id": publish_id, "publish_url": "", "raw": status}

    def _upload_with_local_automation(
        self, job: ReupJob, account: dict[str, Any], *, on_progress: ProgressCallback | None, on_log: LogCallback | None
    ) -> dict[str, Any]:
        if not bool(account.get("allow_local_automation")):
            raise ReupAuthError(
                "TikTok local automation đang tắt. Chỉ bật nếu hiểu rủi ro checkpoint/tài khoản và chỉ chạy local."
            )
        command = account.get("local_command") or []
        if not isinstance(command, list) or not command:
            raise ReupAuthError("TikTok local automation cần local_command trong token vault.")
        self._log(
            on_log, "CẢNH BÁO TikTok: local automation/cookie có rủi ro checkpoint, chỉ chạy local và không spam."
        )
        replacements = {
            "{video_path}": job.video_path,
            "{caption}": caption_with_tags(job.title, job.description, job.tags),
            "{cookie_path}": str(account.get("cookie_path") or ""),
        }
        resolved = [str(part) for part in command]
        for index, part in enumerate(resolved):
            for key, value in replacements.items():
                part = part.replace(key, value)
            resolved[index] = part
        if on_progress:
            on_progress(10, "TikTok local automation starting")
        completed = subprocess.run(
            resolved, capture_output=True, text=True, timeout=int(account.get("timeout") or 3600)
        )
        if completed.stdout:
            self._log(on_log, completed.stdout.strip())
        if completed.stderr:
            self._log(on_log, completed.stderr.strip())
        if completed.returncode != 0:
            raise ReupUploadError(
                f"TikTok local automation lỗi exit={completed.returncode}: {completed.stderr[-1000:]}"
            )
        if on_progress:
            on_progress(100, "TikTok local automation done")
        return {
            "remote_id": f"local_{int(time.time())}",
            "publish_url": "",
            "raw": {"stdout": completed.stdout[-2000:]},
        }

    def _put_chunked_file_to_upload_url(
        self,
        upload_url: str,
        path: Path,
        *,
        chunk_size: int,
        on_progress: ProgressCallback | None,
        on_log: LogCallback | None,
    ) -> None:
        total = path.stat().st_size
        uploaded = 0
        # Chunked + resumable: each chunk is PUT with its own Content-Range and is retried
        # in isolation by _request_with_retry. A transient failure mid-upload re-sends only
        # the current chunk (same byte range), never the whole file from offset 0.
        with path.open("rb") as handle:
            while uploaded < total:
                data = handle.read(min(chunk_size, total - uploaded))
                start = uploaded
                end = uploaded + len(data) - 1
                response = _request_with_retry(
                    "PUT",
                    upload_url,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(data)),
                        "Content-Range": f"bytes {start}-{end}/{total}",
                    },
                    data=data,
                    timeout=self.upload_timeout,
                    context="TikTok file upload",
                    account=self.account_id,
                    on_log=on_log,
                )
                if response.status_code >= 400:
                    _raise_response_error("TikTok file upload", response)
                uploaded = end + 1
                percent = int(uploaded / max(total, 1) * 100)
                if on_progress:
                    on_progress(percent, f"TikTok uploading {percent}%")
        self._log(on_log, "TikTok: upload binary hoàn tất.")

    def _access_token(self) -> str:
        account = self._account()
        token = str(account.get("access_token") or account.get("user_access_token") or "")
        expires_at = float(account.get("expires_at") or 0)
        if token and (not expires_at or expires_at > time.time() + 60):
            return token
        refresh_token = str(account.get("refresh_token") or "")
        client_key = str(
            account.get("client_key")
            or get_env_secret("TIKTOK_CLIENT_KEY", os.environ.get("TIKTOK_CLIENT_KEY", ""))
            or ""
        )
        client_secret = str(
            account.get("client_secret")
            or get_env_secret("TIKTOK_CLIENT_SECRET", os.environ.get("TIKTOK_CLIENT_SECRET", ""))
            or ""
        )
        if refresh_token and client_key and client_secret:
            response = _request_with_retry(
                "POST",
                "https://open.tiktokapis.com/v2/oauth/token/",
                data={
                    "client_key": client_key,
                    "client_secret": client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
                timeout=self.timeout,
                context="TikTok refresh token",
                account=self.account_id,
                error_cls=ReupAuthError,
            )
            data = _json_or_error(response, "TikTok refresh token failed")
            account["access_token"] = data.get("access_token", "")
            account["user_access_token"] = data.get("access_token", "")
            account["refresh_token"] = data.get("refresh_token") or refresh_token
            account["expires_at"] = time.time() + int(data.get("expires_in") or 86400)
            self.vault.save_account(self.platform, self.account_id, account)
            return str(account["access_token"])
        if not token:
            raise ReupAuthError("TikTok Content Posting API cần user access_token có scope video.publish.")
        if expires_at and expires_at <= time.time() + 60:
            raise ReupAuthError("TikTok token hết hạn, hãy bấm Làm mới token hoặc đăng nhập lại.")
        return token


class FacebookReelsUploader(PlatformUploader):
    platform = "facebook-reels"

    def login(self) -> dict[str, Any]:
        raise ReupAuthError("Facebook Reels cần Page access token từ Meta Login/App Review; không dùng cookie cá nhân.")

    def checkAuth(self) -> bool:
        self.getAccountInfo()
        return True

    def getAccountInfo(self) -> dict[str, Any]:
        account = self._account()
        token = self._page_token(account)
        page_id = self._page_id(account)
        response = _request_with_retry(
            "GET",
            f"https://graph.facebook.com/{normalize_facebook_graph_version(account.get('graph_version'))}/{page_id}",
            params={"fields": "id,name,username,link", "access_token": token},
            timeout=self.timeout,
            context="Meta Page auth check",
            account=self.account_id,
            error_cls=ReupAuthError,
        )
        if response.status_code >= 400:
            _raise_response_error("Meta Page auth check", response, error_cls=ReupAuthError)
        data = response.json() if response.content else {}
        return {
            "ok": True,
            "platform": self.platform,
            "account_id": self.account_id,
            "page_id": data.get("id") or page_id,
            "display_name": data.get("name") or data.get("username") or page_id,
            "username": data.get("username") or "",
            "link": data.get("link") or "",
            "raw": data,
        }

    def uploadVideo(
        self, job: ReupJob, *, on_progress: ProgressCallback | None = None, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        account = self._account()
        token = self._page_token(account)
        page_id = self._page_id(account)
        version = normalize_facebook_graph_version(account.get("graph_version"))
        path = Path(job.video_path)
        if not path.exists() or not path.is_file():
            raise FileNotFoundError(f"Không tìm thấy video: {job.video_path}")
        self._log(
            on_log, "Meta: kiểm tra quyền Page token cần pages_show_list, pages_read_engagement, pages_manage_posts."
        )
        start = _request_with_retry(
            "POST",
            f"https://graph.facebook.com/{version}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": token},
            timeout=self.timeout,
            context="Meta video_reels start",
            account=self.account_id,
            on_log=on_log,
        )
        data = _json_or_error(start, "Meta video_reels start failed")
        video_id = data.get("video_id")
        upload_url = data.get("upload_url")
        if not video_id or not upload_url:
            raise ReupUploadError(f"Meta không trả video_id/upload_url: {data}")
        self._upload_to_meta_rupload(upload_url, path, token=token, on_progress=on_progress, on_log=on_log)
        publish_payload = {
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "SCHEDULED" if job.schedule_time else "PUBLISHED",
            "description": job.description or caption_with_tags(job.title, "", job.tags),
            "title": job.title,
            "access_token": token,
        }
        parsed_schedule = schedule_time_to_rfc3339(job.schedule_time)
        if parsed_schedule:
            # Meta accepts UNIX seconds for many scheduled publish surfaces.
            publish_payload["scheduled_publish_time"] = int(
                datetime.fromisoformat(parsed_schedule.replace("Z", "+00:00")).timestamp()
            )
        finish = _request_with_retry(
            "POST",
            f"https://graph.facebook.com/{version}/{page_id}/video_reels",
            data=publish_payload,
            timeout=self.timeout,
            context="Meta video_reels finish",
            account=self.account_id,
            on_log=on_log,
        )
        finish_data = _json_or_error(finish, "Meta video_reels finish failed")
        url = f"https://www.facebook.com/reel/{video_id}"
        return {"remote_id": video_id, "publish_url": url, "raw": finish_data}

    def uploadThumbnail(
        self, remote_id: str, thumbnail_path: str, *, on_log: LogCallback | None = None
    ) -> dict[str, Any]:
        self._log(on_log, "Meta Facebook Reels adapter chưa gửi thumbnail riêng; thumbnail thường lấy từ video.")
        return {"remote_id": remote_id, "skipped": True}

    def schedulePost(self, job: ReupJob, remote_id: str, *, on_log: LogCallback | None = None) -> dict[str, Any]:
        self._log(on_log, "Meta: schedule nếu Page/API cho phép đã được gửi ở bước finish.")
        return {"remote_id": remote_id, "schedule_time": job.schedule_time}

    def getUploadStatus(self, remote_id: str) -> dict[str, Any]:
        account = self._account()
        token = self._page_token(account)
        version = normalize_facebook_graph_version(account.get("graph_version"))
        response = _request_with_retry(
            "GET",
            f"https://graph.facebook.com/{version}/{remote_id}",
            params={"fields": "id,status,permalink_url", "access_token": token},
            timeout=self.timeout,
            context="Meta video status",
            account=self.account_id,
        )
        if response.status_code >= 400:
            _raise_response_error("Meta video status", response)
        return response.json()

    def _upload_to_meta_rupload(
        self,
        upload_url: str,
        path: Path,
        *,
        token: str,
        on_progress: ProgressCallback | None,
        on_log: LogCallback | None,
    ) -> None:
        size = path.stat().st_size
        self._log(on_log, "Meta: upload video binary qua rupload.facebook.com.")

        # Meta's rupload is a single-shot binary POST. On a transient failure we cannot
        # query a byte offset (no documented offset endpoint for this surface), so we
        # re-open the file and resend from the start on each retry attempt.
        def send_upload() -> requests.Response:
            with path.open("rb") as handle:
                return requests.post(
                    upload_url,
                    headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(size),
                        "Content-Type": "application/octet-stream",
                    },
                    data=_ProgressReader(handle, size, on_progress, "Meta uploading"),
                    timeout=self.upload_timeout,
                )

        try:
            response = run_with_retry(
                send_upload,
                attempts=3,
                context=f"Meta rupload account={self.account_id}",
                should_retry_result=lambda item: is_retryable_http_status(getattr(item, "status_code", 0)),
                result_reason=response_retry_reason,
                on_retry=on_log or (lambda message: logger.info(message)),
            )
        except requests.RequestException as exc:
            raise ReupUploadError(f"Meta rupload lỗi mạng sau khi retry: {redact_secrets(str(exc))}") from exc
        if response.status_code >= 400:
            _raise_response_error("Meta rupload", response)
        if on_progress:
            on_progress(100, "Meta upload hoàn tất")

    def _page_token(self, account: dict[str, Any]) -> str:
        token = str(account.get("page_access_token") or account.get("access_token") or "")
        if not token:
            raise ReupAuthError("Facebook Reels cần Page access token, không dùng cookie/password.")
        return token

    def _page_id(self, account: dict[str, Any]) -> str:
        page_id = str(account.get("page_id") or "")
        if not page_id:
            raise ReupAuthError("Facebook Reels cần page_id trong token vault.")
        return page_id


def uploader_for_platform(
    platform: str, vault: TokenVault | None = None, *, account_id: str = "default"
) -> PlatformUploader:
    normalized = normalize_platform(platform)
    if normalized == "youtube":
        return YouTubeUploader(vault, account_id=account_id)
    if normalized == "tiktok":
        return TikTokUploader(vault, account_id=account_id)
    if normalized == "facebook-reels":
        return FacebookReelsUploader(vault, account_id=account_id)
    raise ValueError(f"Platform không hỗ trợ: {platform}")


class _ProgressReader:
    def __init__(self, handle, total: int, callback: ProgressCallback | None, label: str):
        self.handle = handle
        self.total = max(total, 1)
        self.callback = callback
        self.label = label
        self.sent = 0

    def read(self, size: int = -1) -> bytes:
        data = self.handle.read(size)
        if data:
            self.sent += len(data)
            if self.callback:
                percent = int(self.sent / self.total * 100)
                self.callback(max(0, min(100, percent)), f"{self.label} {percent}%")
        return data


class _OAuthCallbackServer(HTTPServer):
    def __init__(self, server_address, RequestHandlerClass, *, state: str):
        super().__init__(server_address, RequestHandlerClass)
        self.expected_state = state
        self.code = ""
        self.error = ""


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - stdlib API
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        state = params.get("state", [""])[0]
        if state != self.server.expected_state:
            self.server.error = "OAuth state không khớp."
        else:
            self.server.code = params.get("code", [""])[0]
            self.server.error = params.get("error", [""])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OAuth complete. You can close this tab.")

    def log_message(self, format, *args):  # noqa: A002,N802 - stdlib API
        return


def _uploaded_from_range(value: str | None) -> int:
    if not value:
        return 0
    try:
        end = str(value).split("-", 1)[1]
        return int(end) + 1
    except Exception:
        return 0


def _request_with_retry(
    method: str,
    url: str,
    *,
    timeout: int,
    context: str,
    account: str = "default",
    on_log: LogCallback | None = None,
    attempts: int = 3,
    error_cls: type[RuntimeError] = ReupUploadError,
    **kwargs: Any,
) -> requests.Response:
    retry_log = on_log or (lambda message: logger.info(message))
    # Enrich the retry context with the account so every retry line carries
    # platform + account + attempt + reason. Never include tokens here.
    retry_context = f"{context} account={account}"
    try:
        return run_with_retry(
            lambda: requests.request(method, url, timeout=timeout, **kwargs),
            attempts=attempts,
            context=retry_context,
            should_retry_result=lambda item: is_retryable_http_status(getattr(item, "status_code", 0)),
            result_reason=response_retry_reason,
            on_retry=retry_log,
        )
    except requests.RequestException as exc:
        raise error_cls(f"{context} (account={account}) lỗi mạng sau khi retry: {redact_secrets(str(exc))}") from exc


def _json_or_error(response: requests.Response, context: str) -> dict[str, Any]:
    if response.status_code >= 400:
        _raise_response_error(context, response)
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise ReupUploadError(f"{context}: response không phải JSON: {response.text[:500]}") from exc


def _api_error_message(context: str, response: requests.Response) -> str:
    text = response.text[:1200]
    quota_hint = ""
    lowered = text.lower()
    if "quota" in lowered or "dailylimitexceeded" in lowered or "quotaexceeded" in lowered:
        quota_hint = " (quota/API limit)"
    return f"{context} lỗi HTTP {response.status_code}{quota_hint}: {text}"


def _is_youtube_thumbnail_permission_error(response: requests.Response) -> bool:
    if int(getattr(response, "status_code", 0) or 0) != 403:
        return False
    lowered = str(getattr(response, "text", "") or "").lower()
    markers = (
        "youtube.thumbnail",
        "thumbnails.set",
        "custom video thumbnails",
        "set custom video thumbnails",
        "upload and set custom video thumbnails",
        '"reason": "forbidden"',
    )
    return any(marker in lowered for marker in markers)


def _is_permanent_response_error(response: requests.Response) -> bool:
    status = int(getattr(response, "status_code", 0) or 0)
    if status in {400, 401, 403, 404}:
        return True
    lowered = str(getattr(response, "text", "") or "").lower()
    markers = (
        "quota",
        "dailylimitexceeded",
        "quotaexceeded",
        "insufficient",
        "permission",
        "forbidden",
        "unauthorized",
        "invalid credentials",
        "invalid token",
        "access token",
        "oauth",
        "not authorized",
    )
    return any(marker in lowered for marker in markers)


def _raise_response_error(
    context: str,
    response: requests.Response,
    *,
    error_cls: type[RuntimeError] = ReupUploadError,
) -> None:
    message = _api_error_message(context, response)
    if _is_permanent_response_error(response):
        if error_cls is ReupAuthError:
            raise ReupAuthError(message)
        raise ReupPermanentUploadError(message)
    raise error_cls(message)


def is_permanent_upload_error(exc: BaseException) -> bool:
    if isinstance(exc, (ReupAuthError, ReupPermanentUploadError)):
        return True
    message = str(exc).lower()
    markers = (
        "quota",
        "permission",
        "token",
        "oauth",
        "unauthorized",
        "forbidden",
        "thiếu quyền",
        "hết hạn",
        "không hợp lệ",
        "not authorized",
        "invalid credentials",
    )
    return any(marker in message for marker in markers)


def _raise_tiktok_error(data: dict[str, Any], context: str) -> None:
    error = data.get("error") or {}
    code = str(error.get("code") or "")
    if code and code != "ok":
        message = f"{context} lỗi {code}: {error.get('message') or data}"
        lowered = message.lower()
        if any(marker in lowered for marker in ("scope", "permission", "access", "quota", "unauthorized", "forbidden")):
            raise ReupPermanentUploadError(message)
        raise ReupUploadError(message)
