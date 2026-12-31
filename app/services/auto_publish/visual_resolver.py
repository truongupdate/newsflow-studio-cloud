"""Resolve Auto Publish visuals, preferring article clips and richer media."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Any

from app.core.config import OUTPUT_DIR

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
DEFAULT_TARGET_VISUAL_COUNT = 6
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "anh",
    "bao",
    "bai",
    "cac",
    "cho",
    "cua",
    "gio",
    "khi",
    "mot",
    "nguon",
    "nguoi",
    "nhung",
    "source",
    "the",
    "tin",
    "title",
    "trong",
    "voi",
}


def resolve_visuals(
    *,
    images: list[Path],
    article: dict[str, Any] | None,
    video_settings: dict[str, Any] | None,
) -> list[Path]:
    """Return ordered visuals for render.

    Article videos/images are always included when they are already local files;
    optional b-roll folders still require ``use_broll_video``. Remote URLs are
    intentionally skipped here because the renderer expects decodable local media
    paths; collectors download article media before storing it in the job config.
    """
    settings = video_settings if isinstance(video_settings, dict) else {}
    image_paths = [Path(path) for path in images]
    clips: list[Path] = []
    if bool(settings.get("use_broll_video")):
        clips.extend(_local_broll(settings.get("broll_folder")))
    clips.extend(_configured_broll(settings.get("broll_paths")))
    article_data = article or {}
    clips.extend(_article_videos(article_data))
    article_images = _article_images(article_data)
    return _dedupe_paths([*clips, *image_paths, *article_images])


def _configured_broll(values: object) -> list[Path]:
    """Include valid per-account B-roll files in their configured order."""
    if not isinstance(values, list):
        return []
    return [
        path
        for raw in values
        if (path := Path(str(raw or "")).expanduser()).is_file()
        and path.suffix.lower() in VIDEO_EXTENSIONS
    ]


def _local_broll(folder_value: object) -> list[Path]:
    folder = Path(str(folder_value or "").strip())
    if not str(folder) or not folder.exists() or not folder.is_dir():
        return []
    clips = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
    ]
    return sorted(clips, key=lambda path: path.name.lower())


def _related_stock_images(
    *,
    article: dict[str, Any],
    settings: dict[str, Any],
    current_visuals: list[Path],
) -> list[Path]:
    if not bool(settings.get("use_stock_images")):
        return []
    needed = _target_visual_count(settings) - len(current_visuals)
    if needed <= 0:
        return []

    candidates = _local_stock_images(settings)
    if not candidates:
        return []

    existing = {_path_key(path) for path in current_visuals}
    article_tokens = _article_tokens(article)
    scored: list[tuple[int, str, Path]] = []
    for path in candidates:
        if _path_key(path) in existing:
            continue
        score = _relevance_score(path, article_tokens)
        # Zero-score files are still useful filler for sparse articles, but any
        # filename/folder match from the article wins first.
        scored.append((score, path.name.lower(), path))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [path for _score, _name, path in scored[:needed]]


def _target_visual_count(settings: dict[str, Any]) -> int:
    for key in ("target_visual_count", "min_visual_count", "target_visuals"):
        raw = settings.get(key)
        if raw is None:
            continue
        try:
            return max(1, int(float(raw)))
        except (TypeError, ValueError):
            continue
    return DEFAULT_TARGET_VISUAL_COUNT


def _local_stock_images(settings: dict[str, Any]) -> list[Path]:
    images: list[Path] = []
    seen: set[str] = set()
    for folder in _stock_folders(settings):
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            key = _path_key(path)
            if key in seen:
                continue
            seen.add(key)
            images.append(path)
    return sorted(images, key=lambda path: str(path).lower())


def _stock_folders(settings: dict[str, Any]) -> list[Path]:
    values: list[object] = []
    for key in (
        "stock_folder",
        "stock_dir",
        "stock_images_folder",
        "stock_images_dir",
        "broll_folder",
    ):
        values.append(settings.get(key))
    values.extend((Path(OUTPUT_DIR) / "stock", Path("output") / "stock"))

    folders: list[Path] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        path = Path(text)
        key = _path_key(path)
        if key in seen:
            continue
        seen.add(key)
        folders.append(path)
    return folders


def _article_tokens(article: dict[str, Any]) -> set[str]:
    parts: list[str] = []
    for key in (
        "title",
        "category",
        "source",
        "source_name",
        "summary",
        "description",
        "body",
        "content",
    ):
        raw = article.get(key)
        if isinstance(raw, str):
            parts.append(raw)
    for key in ("keywords", "tags"):
        raw = article.get(key)
        if isinstance(raw, list):
            parts.extend(str(item) for item in raw)
        elif isinstance(raw, str):
            parts.append(raw)
    return _tokens(" ".join(parts))


def _relevance_score(path: Path, article_tokens: set[str]) -> int:
    if not article_tokens:
        return 0
    file_tokens = _tokens(" ".join((path.stem, path.parent.name)))
    overlap = article_tokens & file_tokens
    if not overlap:
        return 0
    folded_name = _fold(path.stem)
    return len(overlap) * 10 + sum(1 for token in overlap if token in folded_name)


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in _TOKEN_RE.findall(_fold(value))
        if len(token) >= 3 and token not in _STOPWORDS
    }


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return text.casefold().replace("đ", "d")


def _article_videos(article: dict[str, Any]) -> list[Path]:
    values: list[object] = []
    for key in ("videos", "video_paths", "clips", "broll"):
        raw = article.get(key)
        if isinstance(raw, list):
            values.extend(raw)
        elif raw:
            values.append(raw)
    return _local_existing_media(values, VIDEO_EXTENSIONS)


def _article_images(article: dict[str, Any]) -> list[Path]:
    values: list[object] = []
    for key in ("images", "image_paths", "visuals"):
        raw = article.get(key)
        if isinstance(raw, list):
            values.extend(raw)
        elif raw:
            values.append(raw)
    return _local_existing_media(values, IMAGE_EXTENSIONS)


def _local_existing_media(values: list[object], extensions: set[str]) -> list[Path]:
    paths: list[Path] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text.lower().startswith(("http://", "https://")):
            continue
        path = Path(text)
        if path.suffix.lower() in extensions and path.exists():
            paths.append(path)
    return paths


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        key = _path_key(path)
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


def _path_key(path: Path) -> str:
    return str(path).casefold()
