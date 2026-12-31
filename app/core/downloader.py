from __future__ import annotations

import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger("ai_video_factory.downloader")

AUDIO_REQUIRED_FORMAT_SELECTOR = (
    "bv*[vcodec!=none]+ba[acodec!=none]/best*[vcodec!=none][acodec!=none]"
)
TIKTOK_AUDIO_SAFE_FORMAT_SELECTOR = (
    "best*[vcodec^=h264][acodec!=none]/"
    "best*[vcodec!=none][acodec!=none]/"
    "bv*[vcodec!=none]+ba[acodec!=none]"
)
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}

SUPPORTED_DOMAINS = {
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "tiktok.com": "TikTok",
    "douyin.com": "Douyin",
    "bilibili.com": "Bilibili",
    "facebook.com": "Facebook",
    "instagram.com": "Instagram",
}


@dataclass(slots=True)
class DownloadResult:
    source_url: str
    output_path: str
    platform: str
    status: str = "done"
    message: str = ""


def detect_platform(source: str) -> str:
    parsed = urlparse(source)
    host = parsed.netloc.lower().removeprefix("www.")
    for marker, name in SUPPORTED_DOMAINS.items():
        if marker in host:
            return name
    return "local" if not parsed.scheme else "unknown"


class Downloader:
    def __init__(self, ytdlp_path: str = "yt-dlp"):
        self.ytdlp_path = ytdlp_path

    def validate(self) -> None:
        if not Path(self.ytdlp_path).exists() and shutil.which(self.ytdlp_path) is None:
            raise FileNotFoundError(
                "Khong tim thay yt-dlp. Hay cau hinh duong dan trong Settings."
            )

    def download(
        self,
        url: str,
        output_dir: str,
        *,
        rights_confirmed: bool = False,
    ) -> DownloadResult:
        if not rights_confirmed:
            raise PermissionError(
                "Can xac nhan ban so huu, duoc cap phep, hoac noi dung hop le truoc khi tai link."
            )
        platform = detect_platform(url)
        if platform == "unknown":
            raise ValueError("Nen tang link chua duoc ho tro hoac URL khong hop le.")
        self.validate()

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        started_at = time.time()

        completed = self._run_ytdlp(
            url,
            output_path,
            force_overwrite=False,
            platform=platform,
        )
        video = self._latest_video_file(output_path)
        if video is not None and video.stat().st_mtime + 1 >= started_at:
            has_audio = self._has_audio_stream(video)
            if has_audio is False:
                logger.warning("Downloaded media has no audio; retrying with overwrite: %s", video)
                completed = self._run_ytdlp(
                    url,
                    output_path,
                    force_overwrite=True,
                    platform=platform,
                )
                video = self._latest_video_file(output_path)
                if video is not None and self._has_audio_stream(video) is False:
                    raise RuntimeError(
                        f"yt-dlp tai video that bai: file tai xong khong co audio: {video}"
                    )

        return DownloadResult(
            source_url=url,
            output_path=str(video or output_path),
            platform=platform,
            message=completed.stdout,
        )

    def _run_ytdlp(
        self,
        url: str,
        output_dir: Path,
        *,
        force_overwrite: bool,
        platform: str,
    ) -> subprocess.CompletedProcess[str]:
        template = str(output_dir / "%(title).120s-%(id)s.%(ext)s")
        args = [
            self.ytdlp_path,
            "--no-playlist",
            "--restrict-filenames",
            "--merge-output-format",
            "mp4",
            "-f",
            self._format_selector(platform),
            "-o",
            template,
        ]
        if force_overwrite:
            args.append("--force-overwrites")
        args.append(url)
        logger.info("Download media: %s", subprocess.list2cmdline(args))
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            message = completed.stderr.strip() or completed.stdout.strip()
            raise RuntimeError(f"yt-dlp tai video that bai: {message[:800]}")
        return completed

    def _format_selector(self, platform: str) -> str:
        if platform in {"TikTok", "Douyin"}:
            return TIKTOK_AUDIO_SAFE_FORMAT_SELECTOR
        return AUDIO_REQUIRED_FORMAT_SELECTOR

    def _latest_video_file(self, output_dir: Path) -> Path | None:
        candidates = [
            path
            for path in output_dir.glob("*")
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda path: path.stat().st_mtime)

    def _has_audio_stream(self, path: Path) -> bool | None:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            return None
        try:
            result = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "csv=p=0",
                    str(path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort validation
            logger.warning("Cannot inspect audio stream for %s: %s", path, exc)
            return None
        if result.returncode != 0:
            logger.warning("ffprobe failed for %s: %s", path, result.stderr.strip())
            return None
        return bool(result.stdout.strip())
