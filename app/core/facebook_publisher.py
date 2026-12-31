"""Facebook Graph API publisher for post / video / reel kinds.

Self-contained helpers that turn an :class:`UploadJob` (plus its item and the
target page) into a real Graph API publish call. The manager UI calls
:func:`publish_job`; tests can inject a fake ``session`` to avoid network.

Surfaces used:
- POST   ``/{page_id}/feed``          -> text / link post
- POST   ``/{page_id}/photos``        -> single image post
- POST   ``/{page_id}/videos``        -> feed video
- POST   ``/{page_id}/video_reels``   -> Reels (start / upload / finish)
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from app.core.facebook_upload_manager import (
    IMAGE_EXTENSIONS,
    MEDIA_EXTENSIONS,
    VIDEO_EXTENSIONS,
    FacebookAccountConfig,
    PostItem,
    PostKind,
    UploadJob,
)
from app.core.facebook_graph import normalize_facebook_graph_version
from app.core.http_retry import is_retryable_http_status, response_retry_reason, run_with_retry

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[int], None]
GRAPH_BASE = "https://graph.facebook.com"


class FacebookPublishError(RuntimeError):
    """Raised when a Graph API publish call fails."""


@dataclass(slots=True)
class PublishResult:
    ok: bool
    post_id: str = ""
    post_url: str = ""
    message: str = "OK"
    raw: dict[str, Any] | None = None


class HttpResponse(Protocol):
    status_code: int

    def json(self) -> Any: ...


class HttpSession(Protocol):
    def post(self, url: str, **kwargs: Any) -> HttpResponse: ...

    def get(self, url: str, **kwargs: Any) -> HttpResponse: ...


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _compose_message(item: PostItem) -> str:
    parts = [item.message.strip()] if item.message.strip() else []
    if item.hashtags:
        parts.append(" ".join(f"#{tag}" for tag in item.hashtags))
    return "\n\n".join(part for part in parts if part)


def _scheduled_unix(job: UploadJob) -> int | None:
    if not job.schedule_time:
        return None
    when = job.schedule_time
    if when.tzinfo is None:
        when = when.astimezone()
    return int(when.timestamp())


def _require_session(session: HttpSession | None) -> HttpSession:
    if session is not None:
        return session
    import requests  # local import: keeps module importable without network stack.

    return requests.Session()


def _check(response: HttpResponse, context: str) -> dict[str, Any]:
    status = getattr(response, "status_code", 0)
    try:
        body = response.json()
    except Exception:
        body = {}
    if status >= 400 or (isinstance(body, dict) and body.get("error")):
        detail = body.get("error", {}).get("message") if isinstance(body, dict) else ""
        raise FacebookPublishError(f"{context} failed (HTTP {status}): {detail or body}")
    return body if isinstance(body, dict) else {}

def _post(
    http: HttpSession,
    url: str,
    *,
    context: str,
    log: LogCallback,
    attempts: int = 3,
    **kwargs: Any,
) -> HttpResponse:
    return run_with_retry(
        lambda: http.post(url, **kwargs),
        attempts=attempts,
        context=context,
        should_retry_result=lambda response: is_retryable_http_status(
            getattr(response, "status_code", 0)
        ),
        result_reason=response_retry_reason,
        on_retry=log,
    )

def _get(
    http: HttpSession,
    url: str,
    *,
    context: str,
    log: LogCallback,
    attempts: int = 3,
    **kwargs: Any,
) -> HttpResponse:
    return run_with_retry(
        lambda: http.get(url, **kwargs),
        attempts=attempts,
        context=context,
        should_retry_result=lambda response: is_retryable_http_status(
            getattr(response, "status_code", 0)
        ),
        result_reason=response_retry_reason,
        on_retry=log,
    )


def publish_job(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    *,
    session: HttpSession | None = None,
    on_log: LogCallback | None = None,
    on_progress: ProgressCallback | None = None,
    timeout: float = 60.0,
    upload_timeout: float = 600.0,
) -> PublishResult:
    """Publish a single job to Facebook according to its kind."""

    def log(message: str) -> None:
        if on_log:
            on_log(message)

    def progress(value: int) -> None:
        if on_progress:
            on_progress(max(0, min(100, int(value))))

    if not account.access_token:
        raise FacebookPublishError(f"Page {account.account_id} has no access token.")
    if not account.page_id:
        raise FacebookPublishError(f"Page {account.account_id} has no page_id.")

    http = _require_session(session)
    version = normalize_facebook_graph_version(account.graph_version)

    if job.kind is PostKind.POST:
        result = _publish_post(job, item, account, http, version, timeout, log)
        _publish_auto_comment(job, item, account, http, version, timeout, log, result)
        return result
    if job.kind is PostKind.VIDEO:
        return _publish_video(
            job, item, account, http, version, timeout, upload_timeout, log, progress
        )
    if job.kind is PostKind.REEL:
        return _publish_reel(job, item, account, http, version, timeout, upload_timeout, log)
    if job.kind is PostKind.STORY:
        return _publish_story(job, item, account, http, version, timeout, upload_timeout, log)
    raise FacebookPublishError(f"Unsupported post kind: {job.kind}")

def fetch_last_scheduled_post_time(
    account: FacebookAccountConfig,
    *,
    session: HttpSession | None = None,
    on_log: LogCallback | None = None,
    timeout: float = 30.0,
) -> datetime | None:
    """Return the latest scheduled/created post time for a Facebook Page."""

    def log(message: str) -> None:
        if on_log:
            on_log(message)

    if not account.access_token:
        raise FacebookPublishError(f"Page {account.account_id} has no access token.")
    if not account.page_id:
        raise FacebookPublishError(f"Page {account.account_id} has no page_id.")
    http = _require_session(session)
    version = normalize_facebook_graph_version(account.graph_version)
    response = _get(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/scheduled_posts",
        context="Facebook scheduled posts",
        log=log,
        params={
            "fields": "created_time,scheduled_publish_time",
            "limit": 1,
            "access_token": account.access_token,
        },
        timeout=timeout,
    )
    body = _check(response, "Facebook scheduled posts")
    rows = body.get("data") if isinstance(body.get("data"), list) else []
    if not rows:
        return None
    first = rows[0] if isinstance(rows[0], dict) else {}
    raw_time = str(first.get("scheduled_publish_time") or first.get("created_time") or "")
    return _parse_graph_datetime(raw_time)


def publish_auto_news_comment_if_published(
    post_id: str,
    comment: str,
    account: FacebookAccountConfig,
    *,
    session: HttpSession | None = None,
    on_log: LogCallback | None = None,
    timeout: float = 60.0,
) -> PublishResult:
    """Post a saved auto-news comment once a scheduled Facebook post is live."""

    def log(message: str) -> None:
        if on_log:
            on_log(message)

    post_id = str(post_id or "").strip()
    comment = str(comment or "").strip()
    if not post_id:
        raise FacebookPublishError("Missing Facebook post_id for auto news comment.")
    if not comment:
        raise FacebookPublishError("Missing auto news comment body.")
    if not account.access_token:
        raise FacebookPublishError(f"Page {account.account_id} has no access token.")

    http = _require_session(session)
    version = normalize_facebook_graph_version(account.graph_version)
    status_response = _get(
        http,
        f"{GRAPH_BASE}/{version}/{post_id}",
        context="Facebook post status",
        log=log,
        params={
            "fields": "id,is_published,scheduled_publish_time,permalink_url",
            "access_token": account.access_token,
        },
        timeout=timeout,
    )
    status_body = _check(status_response, "Facebook post status")
    post_url = str(status_body.get("permalink_url") or f"https://www.facebook.com/{post_id}")
    if status_body.get("is_published") is False:
        log("Facebook: scheduled post is not published yet; comment remains pending.")
        return PublishResult(
            ok=False,
            post_id=post_id,
            post_url=post_url,
            message="not_published",
            raw=status_body,
        )

    log("Facebook: posting deferred auto news comment.")
    response = _post(
        http,
        f"{GRAPH_BASE}/{version}/{post_id}/comments",
        context="Facebook deferred comment",
        log=log,
        data={"message": comment, "access_token": account.access_token},
        timeout=timeout,
    )
    body = _check(response, "Facebook deferred comment")
    return PublishResult(
        ok=True,
        post_id=str(body.get("id") or ""),
        post_url=post_url,
        raw={"status": status_body, "comment": body},
    )

def _publish_post(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    log: LogCallback,
) -> PublishResult:
    message = _compose_message(item)
    scheduled = _scheduled_unix(job)
    image_path = (
        item.file_path
        if item.file_path and Path(item.file_path).suffix.lower() in IMAGE_EXTENSIONS
        else ""
    )
    if image_path:
        log("Facebook: posting single photo to /photos.")
        data: dict[str, Any] = {"caption": message, "access_token": account.access_token}
        if scheduled:
            data["published"] = "false"
            data["scheduled_publish_time"] = scheduled
        with Path(image_path).open("rb") as handle:
            response = _post(
                http,
                f"{GRAPH_BASE}/{version}/{account.page_id}/photos",
                context="Facebook photo post",
                log=log,
                data=data,
                files={"source": handle},
                timeout=timeout,
            )
        body = _check(response, "Facebook photo post")
        post_id = str(body.get("post_id") or body.get("id") or "")
    else:
        log("Facebook: posting text/link to /feed.")
        data = {"message": message, "access_token": account.access_token}
        if item.link:
            data["link"] = item.link
        if scheduled:
            data["published"] = "false"
            data["scheduled_publish_time"] = scheduled
        response = _post(
            http,
            f"{GRAPH_BASE}/{version}/{account.page_id}/feed",
            context="Facebook feed post",
            log=log,
            data=data,
            timeout=timeout,
        )
        body = _check(response, "Facebook feed post")
        post_id = str(body.get("id") or "")
    url = f"https://www.facebook.com/{post_id}" if post_id else ""
    return PublishResult(ok=True, post_id=post_id, post_url=url, raw=body)

def _publish_auto_comment(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    log: LogCallback,
    result: PublishResult,
) -> None:
    comment = str(item.metadata.get("auto_news_comment") or "").strip()
    if not comment:
        return
    if job.schedule_time:
        log("Facebook: post da hen gio; comment tu dong se can chay sau khi bai duoc publish.")
        return
    if not result.post_id:
        log("Facebook: bo qua comment tu dong vi khong co post_id.")
        return
    log("Facebook: posting auto news comment.")
    response = _post(
        http,
        f"{GRAPH_BASE}/{version}/{result.post_id}/comments",
        context="Facebook comment",
        log=log,
        data={"message": comment, "access_token": account.access_token},
        timeout=timeout,
    )
    body = _check(response, "Facebook comment")
    if result.raw is None:
        result.raw = {}
    result.raw["comment"] = body


def _publish_video(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    upload_timeout: float,
    log: LogCallback,
    progress: ProgressCallback,
) -> PublishResult:
    path = Path(item.file_path or "")
    if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise FacebookPublishError(f"Video file does not exist: {item.file_path}")
    log("Facebook: starting resumable feed video upload to /videos.")
    scheduled = _scheduled_unix(job)
    video_url = f"{GRAPH_BASE}/{version}/{account.page_id}/videos"
    size = path.stat().st_size
    start = _post(
        http,
        video_url,
        context="Facebook video upload start",
        log=log,
        data={
            "upload_phase": "start",
            "file_size": size,
            "access_token": account.access_token,
        },
        timeout=timeout,
    )
    start_body = _check(start, "Facebook video upload start")
    upload_session_id = str(start_body.get("upload_session_id") or "")
    video_id = str(start_body.get("video_id") or "")
    try:
        start_offset = int(start_body.get("start_offset") or 0)
        end_offset = int(start_body.get("end_offset") or size)
    except (TypeError, ValueError) as exc:
        raise FacebookPublishError(
            f"Facebook video start returned invalid offsets: {start_body}"
        ) from exc
    if not upload_session_id or not video_id:
        raise FacebookPublishError(
            "Facebook video start did not return upload_session_id/video_id: "
            f"{start_body}"
        )

    with path.open("rb") as handle:
        while start_offset < size:
            handle.seek(start_offset)
            chunk_size = max(1, end_offset - start_offset)
            chunk = handle.read(chunk_size)
            transfer = _post(
                http,
                video_url,
                context="Facebook video upload transfer",
                log=log,
                data={
                    "upload_phase": "transfer",
                    "upload_session_id": upload_session_id,
                    "start_offset": start_offset,
                    "access_token": account.access_token,
                },
                files={"video_file_chunk": chunk},
                timeout=upload_timeout,
            )
            transfer_body = _check(transfer, "Facebook video upload transfer")
            try:
                next_start = int(transfer_body.get("start_offset") or start_offset)
                end_offset = int(transfer_body.get("end_offset") or size)
            except (TypeError, ValueError) as exc:
                raise FacebookPublishError(
                    f"Facebook video transfer returned invalid offsets: {transfer_body}"
                ) from exc
            if next_start <= start_offset:
                raise FacebookPublishError(
                    f"Facebook video transfer did not advance: {transfer_body}"
                )
            start_offset = next_start
            percent = int((start_offset / max(1, size)) * 90)
            progress(percent)
            log(f"Facebook video upload progress: {percent}%")

    finish_data: dict[str, Any] = {
        "upload_phase": "finish",
        "upload_session_id": upload_session_id,
        "title": _video_title(item, path),
        "description": _compose_message(item),
        "access_token": account.access_token,
    }
    if scheduled:
        finish_data["published"] = "false"
        finish_data["scheduled_publish_time"] = scheduled
    finish = _post(
        http,
        video_url,
        context="Facebook video upload finish",
        log=log,
        data=finish_data,
        timeout=timeout,
    )
    finish_body = _check(finish, "Facebook video upload finish")
    progress(95)
    status_body = _fetch_video_status(video_id, account, http, version, timeout, log)
    post_id = _video_post_id(status_body, video_id, account.page_id)
    progress(100)
    url = f"https://www.facebook.com/{post_id}" if post_id else f"https://www.facebook.com/{video_id}"
    raw = {"start": start_body, "finish": finish_body, "status": status_body}
    return PublishResult(ok=True, post_id=post_id or video_id, post_url=url, raw=raw)


def _publish_reel(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    upload_timeout: float,
    log: LogCallback,
) -> PublishResult:
    path = Path(item.file_path or "")
    if not path.is_file() or path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise FacebookPublishError(f"Reel video file does not exist: {item.file_path}")
    log("Facebook Reels: start phase on /video_reels.")
    start = _post(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/video_reels",
        context="Facebook Reels start",
        log=log,
        data={"upload_phase": "start", "access_token": account.access_token},
        timeout=timeout,
    )
    start_body = _check(start, "Facebook Reels start")
    video_id = str(start_body.get("video_id") or "")
    upload_url = str(start_body.get("upload_url") or "")
    if not video_id or not upload_url:
        raise FacebookPublishError(f"Reels start did not return video_id/upload_url: {start_body}")

    log("Facebook Reels: uploading binary to rupload.")
    size = path.stat().st_size
    with path.open("rb") as handle:
        upload = _post(
            http,
            upload_url,
            context="Facebook Reels upload",
            log=log,
            headers={
                "Authorization": f"OAuth {account.access_token}",
                "offset": "0",
                "file_size": str(size),
            },
            data=handle,
            timeout=upload_timeout,
        )
    _check(upload, "Facebook Reels upload")

    log("Facebook Reels: finish phase (publish/schedule).")
    finish_data: dict[str, Any] = {
        "upload_phase": "finish",
        "video_id": video_id,
        "description": _compose_message(item),
        "access_token": account.access_token,
    }
    scheduled = _scheduled_unix(job)
    if scheduled:
        finish_data["video_state"] = "SCHEDULED"
        finish_data["scheduled_publish_time"] = scheduled
    else:
        finish_data["video_state"] = "PUBLISHED"
    finish = _post(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/video_reels",
        context="Facebook Reels finish",
        log=log,
        data=finish_data,
        timeout=timeout,
    )
    finish_body = _check(finish, "Facebook Reels finish")
    url = f"https://www.facebook.com/reel/{video_id}"
    return PublishResult(ok=True, post_id=video_id, post_url=url, raw=finish_body)

def _publish_story(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    upload_timeout: float,
    log: LogCallback,
) -> PublishResult:
    path = Path(item.file_path or "")
    suffix = path.suffix.lower()
    if not path.is_file() or suffix not in MEDIA_EXTENSIONS:
        raise FacebookPublishError(f"Story media file does not exist: {item.file_path}")
    if suffix in IMAGE_EXTENSIONS:
        return _publish_photo_story(job, item, account, http, version, timeout, log, path)
    if suffix in VIDEO_EXTENSIONS:
        return _publish_video_story(job, item, account, http, version, timeout, upload_timeout, log, path)
    raise FacebookPublishError(f"Story needs an image or video file, got {path.name}")

def _publish_photo_story(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    log: LogCallback,
    path: Path,
) -> PublishResult:
    log("Facebook Story: uploading photo as unpublished media.")
    with path.open("rb") as handle:
        upload = _post(
            http,
            f"{GRAPH_BASE}/{version}/{account.page_id}/photos",
            context="Facebook Story photo upload",
            log=log,
            data={
                "published": "false",
                "caption": _compose_message(item),
                "access_token": account.access_token,
            },
            files={"source": handle},
            timeout=timeout,
        )
    upload_body = _check(upload, "Facebook Story photo upload")
    photo_id = str(upload_body.get("id") or "")
    if not photo_id:
        raise FacebookPublishError(f"Story photo upload returned no id: {upload_body}")

    log("Facebook Story: publishing photo story.")
    publish_data: dict[str, Any] = {
        "photo_id": photo_id,
        "access_token": account.access_token,
    }
    scheduled = _scheduled_unix(job)
    if scheduled:
        publish_data["scheduled_publish_time"] = scheduled
    publish = _post(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/photo_stories",
        context="Facebook photo story publish",
        log=log,
        data=publish_data,
        timeout=timeout,
    )
    publish_body = _check(publish, "Facebook photo story publish")
    story_id = str(publish_body.get("post_id") or publish_body.get("id") or photo_id)
    return PublishResult(
        ok=True,
        post_id=story_id,
        post_url=f"https://www.facebook.com/stories/{account.page_id}/{story_id}",
        raw={"upload": upload_body, "publish": publish_body},
    )

def _publish_video_story(
    job: UploadJob,
    item: PostItem,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    upload_timeout: float,
    log: LogCallback,
    path: Path,
) -> PublishResult:
    log("Facebook Story: start phase on /video_stories.")
    start = _post(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/video_stories",
        context="Facebook video story start",
        log=log,
        data={"upload_phase": "start", "access_token": account.access_token},
        timeout=timeout,
    )
    start_body = _check(start, "Facebook video story start")
    video_id = str(start_body.get("video_id") or "")
    upload_url = str(start_body.get("upload_url") or "")
    if not video_id or not upload_url:
        raise FacebookPublishError(f"Video story start did not return video_id/upload_url: {start_body}")

    log("Facebook Story: uploading video binary.")
    size = path.stat().st_size
    with path.open("rb") as handle:
        upload = _post(
            http,
            upload_url,
            context="Facebook video story upload",
            log=log,
            headers={
                "Authorization": f"OAuth {account.access_token}",
                "offset": "0",
                "file_size": str(size),
            },
            data=handle,
            timeout=upload_timeout,
        )
    _check(upload, "Facebook video story upload")

    finish_data: dict[str, Any] = {
        "upload_phase": "finish",
        "video_id": video_id,
        "description": _compose_message(item),
        "access_token": account.access_token,
    }
    scheduled = _scheduled_unix(job)
    if scheduled:
        finish_data["video_state"] = "SCHEDULED"
        finish_data["scheduled_publish_time"] = scheduled
    else:
        finish_data["video_state"] = "PUBLISHED"
    finish = _post(
        http,
        f"{GRAPH_BASE}/{version}/{account.page_id}/video_stories",
        context="Facebook video story finish",
        log=log,
        data=finish_data,
        timeout=timeout,
    )
    finish_body = _check(finish, "Facebook video story finish")
    return PublishResult(
        ok=True,
        post_id=video_id,
        post_url=f"https://www.facebook.com/stories/{account.page_id}/{video_id}",
        raw=finish_body,
    )

def _fetch_video_status(
    video_id: str,
    account: FacebookAccountConfig,
    http: HttpSession,
    version: str,
    timeout: float,
    log: LogCallback,
) -> dict[str, Any]:
    if not video_id:
        return {}
    try:
        response = _get(
            http,
            f"{GRAPH_BASE}/{version}/{video_id}",
            context="Facebook video status",
            log=log,
            params={"fields": "post_id,status", "access_token": account.access_token},
            timeout=timeout,
        )
        body = _check(response, "Facebook video status")
    except Exception as exc:
        log(f"Facebook video status check skipped: {exc}")
        return {}
    status = body.get("status") if isinstance(body.get("status"), dict) else {}
    video_status = str((status or {}).get("video_status") or "")
    if video_status:
        log(f"Facebook video processing status: {video_status}")
    return body

def _video_post_id(status_body: dict[str, Any], video_id: str, page_id: str) -> str:
    raw_post_id = str(status_body.get("post_id") or "")
    if not raw_post_id:
        return video_id
    if "_" in raw_post_id:
        return raw_post_id
    return f"{page_id}_{raw_post_id}" if page_id else raw_post_id

def _video_title(item: PostItem, path: Path) -> str:
    title = str(getattr(item, "title", "") or "").strip()
    if title:
        return title[:255]
    message = item.message.strip().splitlines()[0] if item.message.strip() else ""
    return (message or path.stem)[:255]

def _parse_graph_datetime(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
