"""Publisher adapters for different platforms.

Real upload implementations:
- YouTube Data API v3 (resumable upload via google-api-python-client)
- Facebook Graph API (multipart /{page_id}/videos)
- TikTok Content Posting API v2 (init -> PUT chunk -> publish)

Each publisher reads its credentials from env vars and falls back to
``NOT_CONFIGURED`` cleanly so the pipeline keeps working in dev/CI.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import socket
import ssl
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

logger = logging.getLogger(__name__)

YOUTUBE_FORCE_SSL_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


class PublishResult:
    """Result of a publish operation."""

    def __init__(
        self,
        success: bool,
        message: str,
        url: str | None = None,
        error: str | None = None,
        post_id: str | None = None,
        raw: dict[str, Any] | None = None,
    ):
        self.success = success
        self.message = message
        self.url = url
        self.error = error
        self.post_id = post_id
        self.raw = raw or {}


class PublisherAdapter(ABC):
    """Base class for platform publishers."""

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def publish(
        self,
        video_path: Path,
        caption: str,
        hashtags: list[str],
        **kwargs: Any,
    ) -> PublishResult: ...

    def comment_on_post(
        self,
        publish_result: PublishResult,
        comment: str,
        **kwargs: Any,
    ) -> PublishResult:
        return PublishResult(
            False,
            f"{self.get_platform_name()} does not support automatic comments",
            error="UNSUPPORTED",
        )

    @abstractmethod
    def get_platform_name(self) -> str: ...


def _format_caption(caption: str, hashtags: list[str], hashtag_limit: int = 30) -> str:
    """Append hashtags to caption, deduped and capped."""
    tags: list[str] = []
    seen: set[str] = set()
    for raw in hashtags or []:
        tag = raw.strip().lstrip("#")
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append("#" + tag)
        if len(tags) >= hashtag_limit:
            break
    if not tags:
        return caption.strip()
    return (caption.strip() + "\n\n" + " ".join(tags)).strip()


def _ensure_hashtag(hashtags: list[str], tag: str) -> list[str]:
    wanted = tag.strip().lstrip("#")
    if not wanted:
        return list(hashtags or [])
    wanted_key = wanted.lower()
    out: list[str] = []
    found = False
    for raw in hashtags or []:
        value = str(raw or "").strip().lstrip("#")
        if value.lower() == wanted_key:
            if found:
                continue
            out.append(wanted_key)
            found = True
        else:
            out.append(raw)
    if not found:
        out.append(wanted)
    return out

def _ensure_title_hashtag(title: str, tag: str, *, limit: int) -> str:
    wanted = tag.strip().lstrip("#").lower()
    if not wanted:
        return str(title or "")[:limit]
    suffix = f" #{wanted}"
    text = " ".join(str(title or "").split())
    base = re.sub(rf"(?:^|\s)#{re.escape(wanted)}\b", " ", text, flags=re.IGNORECASE)
    base = " ".join(base.split())
    base_limit = max(1, limit - len(suffix))
    if len(base) > base_limit:
        base = base[:base_limit].rstrip()
    if not base:
        return f"#{wanted}"
    return f"{base}{suffix}"[:limit]
def _future_schedule_time(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    now = datetime.now(value.tzinfo) if value.tzinfo else datetime.now()
    if value <= now:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    return value

def _tiktok_browser_schedule_time(value: Any) -> datetime | None:
    schedule_time = _future_schedule_time(value)
    if schedule_time is None:
        return None
    if schedule_time.tzinfo is not None:
        return schedule_time.astimezone().replace(tzinfo=None)
    return schedule_time
def _utc_rfc3339(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _is_transient_upload_error(exc: BaseException) -> bool:
    """Return True for retryable upload transport failures."""
    resp = getattr(exc, "resp", None)
    status = getattr(resp, "status", None)
    try:
        if int(status) in {408, 429, 500, 502, 503, 504}:
            return True
    except (TypeError, ValueError):
        pass

    if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout, ssl.SSLEOFError)):
        return True

    winerror = getattr(exc, "winerror", None)
    if winerror in {10053, 10054, 10060, 10061, 10065}:
        return True

    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "timed out",
            "timeout",
            "connection reset",
            "connection aborted",
            "connection attempt failed",
            "temporarily unavailable",
            "unexpected_eof",
            "eof occurred",
        )
    )


class _YouTubeMissingCommentScopeError(RuntimeError):
    pass


def _youtube_error_detail(exc: BaseException) -> str:
    content = getattr(exc, "content", b"")
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="ignore")
        if text:
            return text
    if isinstance(content, str) and content:
        return content
    return str(exc)


def _is_youtube_insufficient_scope_text(status: Any, text: str) -> bool:
    try:
        is_forbidden = int(status) == 403
    except (TypeError, ValueError):
        is_forbidden = False
    lowered = str(text or "").lower()
    return is_forbidden and any(
        marker in lowered
        for marker in (
            "insufficientpermissions",
            "insufficient authentication scopes",
            "insufficient permission",
            "youtube.force-ssl",
        )
    )


def _is_youtube_insufficient_scope_error(exc: BaseException) -> bool:
    resp = getattr(exc, "resp", None)
    return _is_youtube_insufficient_scope_text(
        getattr(resp, "status", None),
        _youtube_error_detail(exc),
    )


def _youtube_missing_comment_scope_result() -> PublishResult:
    return PublishResult(
        False,
        "Video đã đăng lên YouTube, nhưng comment tự động bị thiếu quyền. "
        "Bấm xác thực lại YouTube để cấp thêm quyền comment "
        f"({YOUTUBE_FORCE_SSL_SCOPE}).",
        error="MISSING_COMMENT_SCOPE",
    )


def _youtube_authorized_http_for_proxy(credentials: Any, proxy_url: str) -> Any:
    """Build a google-api-python-client HTTP transport that uses an HTTP proxy."""
    parsed = urlparse(str(proxy_url or "").strip())
    scheme = (parsed.scheme or "http").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"YouTube proxy only supports http/https URLs, got: {scheme}")
    if not parsed.hostname or not parsed.port:
        raise ValueError("YouTube proxy must include host and port")

    import google_auth_httplib2
    import httplib2

    proxy_info = httplib2.ProxyInfo(
        proxy_type=getattr(httplib2.socks, "PROXY_TYPE_HTTP", 3),
        proxy_host=parsed.hostname,
        proxy_port=int(parsed.port),
        proxy_user=unquote(parsed.username) if parsed.username else None,
        proxy_pass=unquote(parsed.password) if parsed.password else None,
    )
    return google_auth_httplib2.AuthorizedHttp(
        credentials,
        http=httplib2.Http(proxy_info=proxy_info),
    )


# ---------------------------------------------------------------------------
# YouTube
# ---------------------------------------------------------------------------


class YouTubePublisher(PublisherAdapter):
    """Upload videos via the YouTube Data API v3.

    Auth model: ``YOUTUBE_CREDENTIALS_PATH`` points to a JSON file produced by
    ``google.oauth2.credentials.Credentials.to_json()`` — i.e. an *authorized*
    user token with a refresh_token. The most common way to create it is to
    run an OAuth flow once with ``google-auth-oauthlib`` and save the result.

    The publisher refreshes the token automatically when it has expired.
    """

    SCOPES = [
        "https://www.googleapis.com/auth/youtube.upload",
        YOUTUBE_FORCE_SSL_SCOPE,
    ]

    def __init__(self, account_id: str | None = None) -> None:
        # Prefer the same accounts the user manages in the YouTube/TikTok/Facebook
        # tabs (loaded from the encrypted vault + tokens/ folder), and only fall
        # back to env vars when nothing is connected.
        from app.services.auto_publish.account_loader import load_youtube_credentials
        managed = load_youtube_credentials(account_id)
        use_env_fallback = not str(account_id or "").strip()
        self.credentials_path = managed.get("credentials_path") or (
            os.getenv("YOUTUBE_CREDENTIALS_PATH") if use_env_fallback else None
        )
        self.client_secrets = managed.get("client_secrets") or (
            os.getenv("YOUTUBE_CLIENT_SECRETS") if use_env_fallback else None
        )
        self.privacy = os.getenv("YOUTUBE_PRIVACY", "public")
        self.category_id = os.getenv("YOUTUBE_CATEGORY_ID", "22")

    def is_configured(self) -> bool:
        if self.credentials_path and Path(self.credentials_path).exists():
            return True
        return bool(self.client_secrets and Path(self.client_secrets).exists())

    def _load_credentials(self) -> Any:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds: Credentials | None = None
        token_path = Path(self.credentials_path) if self.credentials_path else None

        if token_path and token_path.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(token_path), self.SCOPES)
            except Exception:
                logger.exception("Failed to load YouTube credentials from %s", token_path)
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            elif self.client_secrets and Path(self.client_secrets).exists():
                flow = InstalledAppFlow.from_client_secrets_file(self.client_secrets, self.SCOPES)
                creds = flow.run_local_server(port=0)
            else:
                raise RuntimeError(
                    "No usable YouTube credentials. Run OAuth flow once and save token JSON "
                    "to YOUTUBE_CREDENTIALS_PATH."
                )

            if token_path:
                token_path.parent.mkdir(parents=True, exist_ok=True)
                token_path.write_text(creds.to_json(), encoding="utf-8")

        return creds

    def publish(
        self,
        video_path: Path,
        caption: str,
        hashtags: list[str],
        **kwargs: Any,
    ) -> PublishResult:
        if not self.is_configured():
            return PublishResult(
                False,
                "YouTube API not configured. Set YOUTUBE_CREDENTIALS_PATH (token JSON) "
                "or YOUTUBE_CLIENT_SECRETS to bootstrap OAuth.",
                error="NOT_CONFIGURED",
            )
        if not video_path.exists():
            return PublishResult(False, f"Video not found: {video_path}", error="FILE_NOT_FOUND")

        try:
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError
            from googleapiclient.http import MediaFileUpload
        except ImportError:
            return PublishResult(
                False,
                "google-api-python-client not installed. pip install google-api-python-client "
                "google-auth google-auth-oauthlib.",
                error="MISSING_DEPENDENCY",
            )

        yt_hashtags = _ensure_hashtag(hashtags, "shorts")
        title = _ensure_title_hashtag(
            kwargs.get("title") or caption.split("\n", 1)[0] or "Untitled",
            "shorts",
            limit=100,
        )
        description = _format_caption(caption, yt_hashtags)

        try:
            creds = self._load_credentials()
            proxy_url = str(kwargs.get("proxy") or "").strip()
            schedule_time = _future_schedule_time(kwargs.get("schedule_time"))
            status = {
                "privacyStatus": self.privacy,
                "selfDeclaredMadeForKids": False,
            }
            if schedule_time is not None:
                # YouTube requires scheduled videos to be private until publishAt.
                status["privacyStatus"] = "private"
                status["publishAt"] = _utc_rfc3339(schedule_time)

            body = {
                "snippet": {
                    "title": title,
                    "description": description,
                    "categoryId": self.category_id,
                    "tags": [t.lstrip("#") for t in yt_hashtags if t.strip()][:25],
                },
                "status": status,
            }
            if proxy_url:
                response = self._upload_with_requests_proxy(
                    creds,
                    video_path,
                    body,
                    proxy_url=proxy_url,
                )
                video_id = response.get("id")
                if not video_id:
                    return PublishResult(False, "YouTube upload returned no id", error="NO_VIDEO_ID")

                url = f"https://www.youtube.com/watch?v={video_id}"
                logger.info("YouTube upload OK: %s", url)
                message = "Uploaded to YouTube (scheduled)" if schedule_time else "Uploaded to YouTube"
                return PublishResult(True, message, url=url, post_id=str(video_id), raw=response)

            service = build("youtube", "v3", credentials=creds, cache_discovery=False)
            media = MediaFileUpload(
                str(video_path),
                mimetype="video/*",
                chunksize=4 * 1024 * 1024,
                resumable=True,
            )
            request = service.videos().insert(part="snippet,status", body=body, media_body=media)

            response = self._upload_with_transient_retries(request)

            video_id = response.get("id")
            if not video_id:
                return PublishResult(False, "YouTube upload returned no id", error="NO_VIDEO_ID")

            url = f"https://www.youtube.com/watch?v={video_id}"
            logger.info("YouTube upload OK: %s", url)
            message = "Uploaded to YouTube (scheduled)" if schedule_time else "Uploaded to YouTube"
            return PublishResult(True, message, url=url, post_id=str(video_id), raw=response)

        except HttpError as e:
            try:
                detail = e.content.decode("utf-8", errors="ignore")
            except Exception:
                detail = str(e)
            logger.error("YouTube HttpError: %s", detail)
            return PublishResult(False, f"YouTube API error: {detail[:300]}", error="HTTP_ERROR")
        except Exception as e:
            logger.exception("YouTube publish failed")
            return PublishResult(False, f"YouTube publish failed: {e}", error="EXCEPTION")

    def _upload_with_requests_proxy(
        self,
        creds: Any,
        video_path: Path,
        body: dict[str, Any],
        *,
        proxy_url: str,
    ) -> dict[str, Any]:
        """Upload to YouTube with requests so HTTP proxies work reliably."""
        import requests

        token = str(getattr(creds, "token", "") or "").strip()
        if not token:
            raise RuntimeError("YouTube credentials did not provide an access token")

        size = video_path.stat().st_size
        mime_type = mimetypes.guess_type(str(video_path))[0] or "video/*"
        proxies = {"http": proxy_url, "https": proxy_url}
        session = requests.Session()
        start = session.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": mime_type,
            },
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=120,
            proxies=proxies,
        )
        if start.status_code >= 400:
            raise RuntimeError(f"YouTube resumable session failed: HTTP {start.status_code} {start.text[:300]}")
        upload_url = start.headers.get("Location")
        if not upload_url:
            raise RuntimeError("YouTube did not return a resumable upload URL")

        with open(video_path, "rb") as file_obj:
            upload = session.put(
                upload_url,
                data=file_obj,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": mime_type,
                    "Content-Length": str(size),
                },
                timeout=600,
                proxies=proxies,
            )
        if upload.status_code >= 400:
            raise RuntimeError(f"YouTube resumable upload failed: HTTP {upload.status_code} {upload.text[:300]}")
        payload = upload.json() if upload.content else {}
        return payload if isinstance(payload, dict) else {}

    def get_platform_name(self) -> str:
        return "YouTube"

    def comment_on_post(
        self,
        publish_result: PublishResult,
        comment: str,
        **kwargs: Any,
    ) -> PublishResult:
        if not self.is_configured():
            return PublishResult(False, "YouTube API not configured", error="NOT_CONFIGURED")
        video_id = str(publish_result.post_id or "").strip()
        if not video_id and publish_result.url:
            parsed = urlparse(publish_result.url)
            video_id = (parse_qs(parsed.query).get("v") or [""])[0].strip()
        if not video_id:
            return PublishResult(False, "Missing YouTube video id for comment", error="NO_VIDEO_ID")
        text = str(comment or "").strip()
        if not text:
            return PublishResult(False, "Empty YouTube comment", error="EMPTY_COMMENT")

        body = {
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {
                    "snippet": {
                        "textOriginal": text,
                    }
                },
            }
        }
        try:
            from googleapiclient.discovery import build
            from googleapiclient.errors import HttpError

            creds = self._load_credentials()
            proxy_url = str(kwargs.get("proxy") or "").strip()
            if proxy_url:
                raw = self._comment_with_requests_proxy(
                    creds,
                    body,
                    proxy_url=proxy_url,
                )
            else:
                service = build("youtube", "v3", credentials=creds, cache_discovery=False)
                raw = service.commentThreads().insert(part="snippet", body=body).execute()
            comment_id = str(raw.get("id") or "")
            return PublishResult(True, "Commented on YouTube video", post_id=comment_id, raw=raw)
        except _YouTubeMissingCommentScopeError as e:
            logger.warning("YouTube comment missing OAuth scope: %s", e)
            return _youtube_missing_comment_scope_result()
        except HttpError as e:
            detail = _youtube_error_detail(e)
            if _is_youtube_insufficient_scope_error(e):
                logger.warning("YouTube comment missing OAuth scope: %s", detail)
                return _youtube_missing_comment_scope_result()
            logger.error("YouTube comment HttpError: %s", detail)
            return PublishResult(False, f"YouTube comment error: {detail[:300]}", error="HTTP_ERROR")
        except Exception as e:
            logger.exception("YouTube comment failed")
            return PublishResult(False, f"YouTube comment failed: {e}", error="EXCEPTION")

    def _comment_with_requests_proxy(
        self,
        creds: Any,
        body: dict[str, Any],
        *,
        proxy_url: str,
    ) -> dict[str, Any]:
        import requests

        token = str(getattr(creds, "token", "") or "").strip()
        if not token:
            raise RuntimeError("YouTube credentials did not provide an access token")
        proxies = {"http": proxy_url, "https": proxy_url}
        resp = requests.post(
            "https://www.googleapis.com/youtube/v3/commentThreads",
            params={"part": "snippet"},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=120,
            proxies=proxies,
        )
        if _is_youtube_insufficient_scope_text(resp.status_code, resp.text):
            raise _YouTubeMissingCommentScopeError(resp.text[:500])
        if resp.status_code >= 400:
            raise RuntimeError(f"YouTube comment failed: HTTP {resp.status_code} {resp.text[:300]}")
        payload = resp.json() if resp.content else {}
        return payload if isinstance(payload, dict) else {}

    def _upload_with_transient_retries(self, request: Any) -> dict[str, Any]:
        max_retries = max(0, _env_int("YOUTUBE_UPLOAD_TRANSIENT_RETRIES", 5))
        base_delay = max(0.0, _env_float("YOUTUBE_UPLOAD_RETRY_DELAY_SECONDS", 5.0))
        transient_failures = 0
        response: dict[str, Any] | None = None

        while response is None:
            try:
                _status, response = request.next_chunk()
            except Exception as exc:
                if not _is_transient_upload_error(exc) or transient_failures >= max_retries:
                    raise
                transient_failures += 1
                delay = min(60.0, base_delay * (2 ** (transient_failures - 1)))
                logger.warning(
                    "YouTube upload transient error (%d/%d): %s. Retrying in %.1fs",
                    transient_failures,
                    max_retries,
                    exc,
                    delay,
                )
                if delay > 0:
                    time.sleep(delay)

        return response


# ---------------------------------------------------------------------------
# Facebook
# ---------------------------------------------------------------------------


class FacebookPublisher(PublisherAdapter):
    """Upload a video to a Facebook Page via Graph API.

    Uses the simple non-resumable ``/{page_id}/videos`` endpoint with multipart
    form upload — fine for short-form videos under ~1 GB. For Reels a separate
    endpoint exists (``/{page_id}/video_reels``) but it requires resumable
    upload and an extra ``finish`` call; not enabled by default here.
    """

    GRAPH_BASE = "https://graph.facebook.com/v25.0"

    def __init__(self, account_id: str | None = None) -> None:
        from app.services.auto_publish.account_loader import load_facebook_credentials
        managed = load_facebook_credentials(account_id)
        use_env_fallback = not str(account_id or "").strip()
        self.access_token = managed.get("access_token") or (
            os.getenv("FACEBOOK_ACCESS_TOKEN") if use_env_fallback else None
        )
        self.page_id = managed.get("page_id") or (
            os.getenv("FACEBOOK_PAGE_ID") if use_env_fallback else None
        )

    def is_configured(self) -> bool:
        return bool(self.access_token and self.page_id)

    def publish(
        self,
        video_path: Path,
        caption: str,
        hashtags: list[str],
        **kwargs: Any,
    ) -> PublishResult:
        if not self.is_configured():
            return PublishResult(
                False,
                "Facebook API not configured. Set FACEBOOK_ACCESS_TOKEN and FACEBOOK_PAGE_ID.",
                error="NOT_CONFIGURED",
            )
        if not video_path.exists():
            return PublishResult(False, f"Video not found: {video_path}", error="FILE_NOT_FOUND")

        try:
            import requests
        except ImportError:
            return PublishResult(False, "requests not installed", error="MISSING_DEPENDENCY")

        description = _format_caption(caption, hashtags)
        title = (kwargs.get("title") or caption.split("\n", 1)[0] or "")[:255]

        url = f"{self.GRAPH_BASE}/{self.page_id}/videos"
        proxy_url = str(kwargs.get("proxy") or "").strip()
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        try:
            with open(video_path, "rb") as f:
                files = {"source": (video_path.name, f, "video/mp4")}
                data = {
                    "access_token": self.access_token,
                    "description": description,
                    "title": title,
                }
                schedule_time = _future_schedule_time(kwargs.get("schedule_time"))
                if schedule_time is not None:
                    data["published"] = "false"
                    data["scheduled_publish_time"] = str(int(schedule_time.timestamp()))
                resp = requests.post(url, files=files, data=data, timeout=600, proxies=proxies)

            try:
                payload = resp.json()
            except ValueError:
                payload = {"raw": resp.text[:500]}

            if resp.status_code >= 400 or "error" in payload:
                err_msg = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
                err_msg = err_msg or payload.get("raw") or f"HTTP {resp.status_code}"
                logger.error("Facebook publish failed: %s", err_msg)
                return PublishResult(False, f"Facebook API error: {err_msg}", error="HTTP_ERROR")

            video_id = payload.get("id")
            if not video_id:
                return PublishResult(False, "Facebook returned no video id", error="NO_VIDEO_ID")

            post_url = f"https://www.facebook.com/{self.page_id}/videos/{video_id}"
            logger.info("Facebook upload OK: %s", post_url)
            message = "Uploaded to Facebook (scheduled)" if schedule_time else "Uploaded to Facebook"
            return PublishResult(True, message, url=post_url, post_id=str(video_id), raw=payload)

        except Exception as e:
            logger.exception("Facebook publish failed")
            return PublishResult(False, f"Facebook publish failed: {e}", error="EXCEPTION")

    def get_platform_name(self) -> str:
        return "Facebook"

    def comment_on_post(
        self,
        publish_result: PublishResult,
        comment: str,
        **kwargs: Any,
    ) -> PublishResult:
        if not self.is_configured():
            return PublishResult(False, "Facebook API not configured", error="NOT_CONFIGURED")
        post_id = str(publish_result.post_id or "").strip()
        if not post_id and publish_result.url:
            post_id = publish_result.url.rstrip("/").split("/")[-1].strip()
        if not post_id:
            return PublishResult(False, "Missing Facebook post/video id for comment", error="NO_POST_ID")
        text = str(comment or "").strip()
        if not text:
            return PublishResult(False, "Empty Facebook comment", error="EMPTY_COMMENT")
        try:
            import requests
        except ImportError:
            return PublishResult(False, "requests not installed", error="MISSING_DEPENDENCY")

        proxy_url = str(kwargs.get("proxy") or "").strip()
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
        try:
            data: dict[str, Any] = {"message": text, "access_token": self.access_token}
            image_path = str(kwargs.get("image_path") or "").strip()
            if image_path:
                attachment_id = self._upload_comment_image(
                    Path(image_path),
                    proxies=proxies,
                )
                if attachment_id:
                    data["attachment_id"] = attachment_id
            resp = requests.post(
                f"{self.GRAPH_BASE}/{post_id}/comments",
                data=data,
                timeout=120,
                proxies=proxies,
            )
            try:
                payload = resp.json()
            except ValueError:
                payload = {"raw": resp.text[:500]}
            if resp.status_code >= 400 or "error" in payload:
                err_msg = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
                err_msg = err_msg or payload.get("raw") or f"HTTP {resp.status_code}"
                logger.error("Facebook comment failed: %s", err_msg)
                return PublishResult(False, f"Facebook comment error: {err_msg}", error="HTTP_ERROR")
            comment_id = str(payload.get("id") or "")
            return PublishResult(True, "Commented on Facebook post", post_id=comment_id, raw=payload)
        except Exception as e:
            logger.exception("Facebook comment failed")
            return PublishResult(False, f"Facebook comment failed: {e}", error="EXCEPTION")

    def _upload_comment_image(self, image_path: Path, *, proxies: dict[str, str] | None) -> str:
        if not image_path.exists() or not image_path.is_file():
            logger.warning("Facebook comment image not found: %s", image_path)
            return ""
        try:
            import requests

            mime_type = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
            with image_path.open("rb") as handle:
                resp = requests.post(
                    f"{self.GRAPH_BASE}/{self.page_id}/photos",
                    data={"published": "false", "access_token": self.access_token},
                    files={"source": (image_path.name, handle, mime_type)},
                    timeout=120,
                    proxies=proxies,
                )
            try:
                payload = resp.json()
            except ValueError:
                payload = {"raw": resp.text[:500]}
            if resp.status_code >= 400 or "error" in payload:
                err_msg = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
                logger.warning(
                    "Facebook comment image upload failed: %s",
                    err_msg or payload.get("raw") or f"HTTP {resp.status_code}",
                )
                return ""
            return str(payload.get("id") or "")
        except Exception as exc:
            logger.warning("Facebook comment image upload skipped: %s", exc)
            return ""


# ---------------------------------------------------------------------------
# TikTok
# ---------------------------------------------------------------------------


class TikTokPublisher(PublisherAdapter):
    """Upload a video to TikTok using one of two flows.

    Flow A — **Content Posting API (OAuth)**: when the resolved credentials
    contain an ``access_token``, uses ``/post/publish/inbox/video/init/`` (or
    ``/post/publish/video/init/`` when ``TIKTOK_DIRECT_POST=1``). This is a
    headless HTTP upload, no browser involved.

    Flow B — **Browser (cookie + Playwright)**: this is what the "Quản lý
    TikTok" tab uses. When no OAuth token is found but the account has saved
    session data (``session_data`` / ``cookies_path`` / ``storage_state_path``)
    in ``data/newsflow.db``, the publisher delegates to
    :class:`TikTokUploaderClient` — the same uploader the manager tab uses —
    which launches a real Chromium window via Playwright and drives the upload
    form. This is why a browser opens up during Auto Publish: the user logged
    in via cookies, not OAuth, so we must replay that browser flow.
    """

    API_BASE = "https://open.tiktokapis.com/v2"
    CHUNK_SIZE = 10 * 1024 * 1024  # 10 MiB

    def __init__(self, account_id: str | None = None) -> None:
        from app.services.auto_publish.account_loader import load_tiktok_credentials
        managed = load_tiktok_credentials(account_id)
        self.account_id = account_id
        use_env_fallback = not str(account_id or "").strip()
        self.access_token = managed.get("access_token") or (
            os.getenv("TIKTOK_ACCESS_TOKEN") if use_env_fallback else None
        )
        self.direct_post = os.getenv("TIKTOK_DIRECT_POST", "").strip() in ("1", "true", "yes")
        # Browser-flow fields. Populated when the user logged in via cookies in
        # the "Quản lý TikTok" tab; load_tiktok_credentials reads them from
        # data/newsflow.db -> tiktok_accounts.
        self.session_data = managed.get("session_data")
        self.cookies_path = managed.get("cookies_path")
        self.storage_state_path = managed.get("storage_state_path")
        self.profile_key = managed.get("profile_key")
        self.proxy = managed.get("proxy")
        self.username = managed.get("username")

    def _has_browser_session(self) -> bool:
        return bool(
            self.session_data
            or self.storage_state_path
            or (self.cookies_path and Path(self.cookies_path).exists())
        )

    def is_configured(self) -> bool:
        return bool(self.access_token) or self._has_browser_session()

    def publish(
        self,
        video_path: Path,
        caption: str,
        hashtags: list[str],
        **kwargs: Any,
    ) -> PublishResult:
        if not self.is_configured():
            return PublishResult(
                False,
                "TikTok account chưa kết nối. Vào tab Quản lý TikTok để đăng "
                "nhập (cookie/Playwright) hoặc set TIKTOK_ACCESS_TOKEN cho "
                "Content Posting API.",
                error="NOT_CONFIGURED",
            )
        if not video_path.exists():
            return PublishResult(False, f"Video not found: {video_path}", error="FILE_NOT_FOUND")

        # Prefer the browser flow when a real cookie session exists — that's
        # what the user expects to see (a browser window pops up) and matches
        # what tab "Quản lý TikTok" already does. Fall back to Content Posting
        # API only when there is no browser session at all.
        if self._has_browser_session():
            return self._publish_via_browser(video_path, caption, hashtags, **kwargs)

        try:
            import requests
        except ImportError:
            return PublishResult(False, "requests not installed", error="MISSING_DEPENDENCY")

        size = video_path.stat().st_size
        if size <= 0:
            return PublishResult(False, "Empty video file", error="EMPTY_FILE")

        # 5 MiB minimum chunk size required by TikTok except for the final chunk.
        chunk_size = min(self.CHUNK_SIZE, size)
        total_chunks = max(1, (size + chunk_size - 1) // chunk_size)

        endpoint = "/post/publish/video/init/" if self.direct_post else "/post/publish/inbox/video/init/"
        full_caption = _format_caption(caption, hashtags)

        init_payload: dict[str, Any] = {
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": total_chunks,
            }
        }
        if self.direct_post:
            init_payload["post_info"] = {
                "title": full_caption[:2200],
                "privacy_level": os.getenv("TIKTOK_PRIVACY", "SELF_ONLY"),
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            }

        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        proxy_url = str(kwargs.get("proxy") or "").strip()
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None

        try:
            init_resp = requests.post(
                self.API_BASE + endpoint,
                headers=headers,
                data=json.dumps(init_payload),
                timeout=30,
                proxies=proxies,
            )
            init_data = init_resp.json()
            if init_resp.status_code >= 400 or init_data.get("error", {}).get("code") not in (None, "ok"):
                msg = init_data.get("error", {}).get("message") or f"HTTP {init_resp.status_code}"
                return PublishResult(False, f"TikTok init failed: {msg}", error="INIT_FAILED")

            data = init_data.get("data") or {}
            upload_url = data.get("upload_url")
            publish_id = data.get("publish_id")
            if not upload_url or not publish_id:
                return PublishResult(False, "TikTok init returned no upload_url", error="NO_UPLOAD_URL")

            # Upload chunks. TikTok expects PUT with Content-Range per chunk.
            with open(video_path, "rb") as f:
                for index in range(total_chunks):
                    start = index * chunk_size
                    is_last = index == total_chunks - 1
                    end = size - 1 if is_last else (start + chunk_size - 1)
                    f.seek(start)
                    chunk = f.read(end - start + 1)
                    put_headers = {
                        "Content-Range": f"bytes {start}-{end}/{size}",
                        "Content-Length": str(len(chunk)),
                        "Content-Type": "video/mp4",
                    }
                    put_resp = requests.put(upload_url, headers=put_headers, data=chunk, timeout=600, proxies=proxies)
                    if put_resp.status_code not in (200, 201, 206):
                        return PublishResult(
                            False,
                            f"TikTok chunk {index + 1}/{total_chunks} failed: HTTP {put_resp.status_code}",
                            error="CHUNK_FAILED",
                        )

            # Poll status until processing finishes (best effort, capped).
            status_url = self.API_BASE + "/post/publish/status/fetch/"
            final_status: dict[str, Any] = {}
            for _ in range(20):
                time.sleep(3)
                st = requests.post(
                    status_url,
                    headers=headers,
                    data=json.dumps({"publish_id": publish_id}),
                    timeout=15,
                    proxies=proxies,
                )
                final_status = st.json().get("data") or {}
                if final_status.get("status") in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"):
                    break

            status = final_status.get("status", "UNKNOWN")
            share_url = final_status.get("publicaly_available_post_id") or final_status.get("share_url")
            if status == "FAILED":
                return PublishResult(
                    False,
                    f"TikTok publish failed: {final_status.get('fail_reason', 'unknown')}",
                    error="PUBLISH_FAILED",
                )

            return PublishResult(
                True,
                f"TikTok publish_id={publish_id} status={status}",
                url=share_url,
            )

        except Exception as e:
            logger.exception("TikTok publish failed")
            return PublishResult(False, f"TikTok publish failed: {e}", error="EXCEPTION")

    def _publish_via_browser(
        self,
        video_path: Path,
        caption: str,
        hashtags: list[str],
        **kwargs: Any,
    ) -> PublishResult:
        """Drive the same Playwright uploader the TikTok manager tab uses.

        Opens a real Chromium window with the account's saved cookies, fills the
        TikTok upload form (caption, comments/duet/stitch toggles), and waits
        until the post is queued. This is what makes the browser pop up during
        Auto Publish — exactly the behaviour the user expects when they logged
        in via cookies in "Quản lý TikTok".
        """
        try:
            from app_newsflow_legacy.services.tiktok_auth import TikTokSession
            from app_newsflow_legacy.services.tiktok_service import (
                TIKTOK_BROWSER_MODE_CHROME,
                TIKTOK_BROWSER_MODE_GPM,
                TikTokUploaderClient,
                TikTokUploadOptions,
                TikTokUploadRequest,
            )
        except Exception as exc:
            logger.exception("TikTok browser uploader unavailable")
            return PublishResult(
                False,
                f"TikTok browser uploader missing: {exc}",
                error="MISSING_DEPENDENCY",
            )

        # Build the same TikTokSession the manager tab uses. Priority:
        # 1. Stored session_data JSON (cookies + sessionid + storage_state_path).
        # 2. Cookie file on disk imported via TikTokAuthService.
        # 3. Storage-state JSON file (Playwright's auth state).
        session: TikTokSession | None = None
        if self.session_data:
            try:
                session = TikTokSession.from_json(str(self.session_data))
            except Exception:
                logger.exception("TikTok session_data parse failed")
                session = None
        if session is None and self.cookies_path:
            try:
                from app_newsflow_legacy.services.tiktok_auth import (
                    TikTokAuthService,
                )
                session = TikTokAuthService().import_cookies(self.cookies_path)
            except Exception:
                logger.exception(
                    "TikTok cookie file import failed: %s", self.cookies_path
                )
                session = None
        if session is None and self.storage_state_path:
            session = TikTokSession(storage_state_path=str(self.storage_state_path))
        if session is None:
            return PublishResult(
                False,
                "TikTok browser session không đọc được — vào tab Quản lý TikTok "
                "đăng nhập lại để cookies được lưu.",
                error="NO_SESSION",
            )

        # Caption (with hashtags appended) — TikTok's caption box accepts the
        # same text the manager tab posts via TikTokUploadRequest.description.
        full_caption = _format_caption(caption, hashtags)

        # Read global browser setting to respect user choice (Chrome/CloakBrowser/GPM)
        def _get_global_browser_mode() -> str:
            try:
                import sqlite3
                from pathlib import Path
                db_path = Path("data/newsflow.db")
                if not db_path.exists():
                    db_path = Path.cwd() / "data" / "newsflow.db"
                if db_path.exists():
                    with sqlite3.connect(str(db_path)) as conn:
                        cursor = conn.cursor()
                        cursor.execute("SELECT value FROM settings WHERE key = 'browser.automation_mode'")
                        row = cursor.fetchone()
                        if row and row[0]:
                            return str(row[0])
            except Exception:
                pass
            return TIKTOK_BROWSER_MODE_CHROME

        # GPM profile takes precedence over the fallback when present.
        browser_mode = (
            TIKTOK_BROWSER_MODE_GPM
            if self.profile_key
            else _get_global_browser_mode()
        )

        request = TikTokUploadRequest(
            video_path=video_path,
            caption=full_caption,
            hashtags=[],  # already merged into caption above
            mentions=[],
            session=session,
            proxy=str(kwargs.get("proxy") or self.proxy) if (kwargs.get("proxy") or self.proxy) else None,
            options=TikTokUploadOptions(
                comments_enabled=True,
                duet_enabled=True,
                stitch_enabled=True,
                schedule_time=_tiktok_browser_schedule_time(kwargs.get("schedule_time")),
                browser_mode=browser_mode,
                gpm_profile_id=str(self.profile_key) if self.profile_key else None,
            ),
        )

        try:
            import asyncio

            client = TikTokUploaderClient()
            logger.info(
                "TikTok: launching browser uploader for account=%s mode=%s",
                self.username or self.account_id or "unknown",
                browser_mode,
            )
            result = asyncio.run(client.upload(request))
        except Exception as exc:
            logger.exception("TikTok browser publish failed")
            return PublishResult(
                False,
                f"TikTok browser upload lỗi: {exc}",
                error="BROWSER_UPLOAD_FAILED",
            )

        if not getattr(result, "success", False):
            return PublishResult(
                False,
                "TikTok browser upload không thành công (xem log để biết chi tiết).",
                error="BROWSER_UPLOAD_FAILED",
            )
        return PublishResult(
            True,
            "TikTok browser upload OK",
            url=getattr(result, "post_url", None),
        )

    def get_platform_name(self) -> str:
        return "TikTok"


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_publisher(platform: str, account_id: str | None = None) -> PublisherAdapter:
    """Get publisher adapter for platform.

    ``account_id`` flows down to the credential loader so jobs that picked a
    specific TikTok / YouTube / Facebook account in the dialog actually use
    that account's token instead of "first one in the vault".
    """
    p = platform.lower()
    if p == "tiktok":
        return TikTokPublisher(account_id=account_id)
    if p == "youtube":
        return YouTubePublisher(account_id=account_id)
    if p == "facebook":
        return FacebookPublisher(account_id=account_id)
    raise ValueError(f"Unknown platform: {platform}")
