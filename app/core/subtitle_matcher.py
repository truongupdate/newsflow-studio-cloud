"""Tìm file phụ đề có tên gần giống video nhất.

Module thuần (không phụ thuộc Qt) để dễ test. Dùng difflib.SequenceMatcher giống
cách main_window so khớp chuỗi, nhưng gói lại thành các hàm tái sử dụng cho cả
editor một video lẫn chế độ batch nhiều video.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

SUBTITLE_EXTENSIONS: tuple[str, ...] = (".srt", ".ass", ".ssa")
DEFAULT_MATCH_THRESHOLD = 0.6

# Các đuôi ngôn ngữ hay gặp khi đặt tên phụ đề: movie.vi.srt, movie_en.ass...
_LANGUAGE_TOKENS = {
    "vi",
    "vie",
    "vietnamese",
    "viet",
    "tiengviet",
    "en",
    "eng",
    "english",
    "ja",
    "jp",
    "jpn",
    "japanese",
    "ko",
    "kor",
    "korean",
    "zh",
    "cn",
    "chs",
    "cht",
    "chi",
    "chinese",
    "fr",
    "de",
    "es",
    "ru",
    "th",
    "id",
    "sub",
    "subtitle",
    "subtitles",
    "vietsub",
    "engsub",
}


def _normalize_stem(name: str) -> str:
    """Chuẩn hóa tên file để so khớp: bỏ dấu, đưa về thường, gộp khoảng trắng."""

    value = unicodedata.normalize("NFKD", str(name or ""))
    value = value.replace("đ", "d").replace("Đ", "D")
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.casefold()
    # Quy các ký tự phân tách về khoảng trắng để so khớp ổn định hơn.
    value = re.sub(r"[._\-\[\]()+]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _strip_language_suffix(stem: str) -> str:
    """Bỏ token ngôn ngữ ở cuối stem nếu có (vd: 'movie.vi' -> 'movie')."""

    parts = re.split(r"[._\-\s]+", str(stem or "").strip())
    while len(parts) > 1 and parts[-1].casefold() in _LANGUAGE_TOKENS:
        parts = parts[:-1]
    return " ".join(parts)


def subtitle_similarity(video: str | Path, subtitle: str | Path) -> float:
    """Trả về điểm tương đồng [0..1] giữa tên video và tên file phụ đề.

    Lấy điểm cao nhất trong các cách so sánh: stem nguyên bản và stem đã bỏ đuôi
    ngôn ngữ. Nhờ vậy 'phim.mp4' vẫn khớp tốt với 'phim.vi.srt'.
    """

    video_stem = _normalize_stem(Path(video).stem)
    subtitle_raw_stem = Path(subtitle).stem
    if not video_stem:
        return 0.0

    candidates = {
        _normalize_stem(subtitle_raw_stem),
        _normalize_stem(_strip_language_suffix(subtitle_raw_stem)),
    }
    best = 0.0
    for candidate in candidates:
        if not candidate:
            continue
        ratio = SequenceMatcher(None, video_stem, candidate).ratio()
        if candidate == video_stem:
            ratio = 1.0
        elif video_stem in candidate or candidate in video_stem:
            # Phụ đề chứa trọn tên video (hoặc ngược lại) thì coi là rất gần.
            ratio = max(ratio, 0.95)
        best = max(best, ratio)
    return best


@dataclass(frozen=True)
class SubtitleMatch:
    """Kết quả khớp một video với một file phụ đề."""

    video_path: str
    subtitle_path: str
    score: float


def find_subtitle_candidates(
    directory: str | Path,
    *,
    extensions: Iterable[str] = SUBTITLE_EXTENSIONS,
) -> list[Path]:
    """Liệt kê các file phụ đề trong thư mục (không đệ quy), sắp xếp ổn định."""

    folder = Path(directory)
    if not folder.is_dir():
        return []
    allowed = {ext.lower() for ext in extensions}
    candidates = [item for item in folder.iterdir() if item.is_file() and item.suffix.lower() in allowed]
    return sorted(candidates, key=lambda path: path.name.casefold())


def _ranking_key(video: Path, match: SubtitleMatch) -> tuple:
    """Khóa sắp xếp để chọn ứng viên tốt nhất một cách tất định.

    Ưu tiên: điểm cao hơn -> trùng stem tuyệt đối -> đúng thứ tự đuôi ưu tiên
    (.srt trước .ass/.ssa) -> tên ngắn hơn -> theo bảng chữ cái.
    """

    subtitle = Path(match.subtitle_path)
    exact_stem = subtitle.stem.casefold() == video.stem.casefold()
    try:
        ext_rank = SUBTITLE_EXTENSIONS.index(subtitle.suffix.lower())
    except ValueError:
        ext_rank = len(SUBTITLE_EXTENSIONS)
    return (
        -round(match.score, 6),
        0 if exact_stem else 1,
        ext_rank,
        len(subtitle.name),
        subtitle.name.casefold(),
    )


def best_subtitle_match(
    video: str | Path,
    directory: str | Path | None = None,
    *,
    candidates: Iterable[str | Path] | None = None,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
) -> SubtitleMatch | None:
    """Chọn file phụ đề gần giống nhất cho một video.

    - `directory`: quét thư mục này (mặc định là thư mục chứa video).
    - `candidates`: nếu truyền vào thì dùng trực tiếp danh sách này thay vì quét.
    - `threshold`: chỉ trả kết quả khi điểm tương đồng >= ngưỡng.
    Trả về `None` nếu không có ứng viên nào đạt ngưỡng.
    """

    video_path = Path(video)
    if candidates is not None:
        candidate_paths = [Path(item) for item in candidates]
    else:
        scan_dir = Path(directory) if directory is not None else video_path.parent
        candidate_paths = find_subtitle_candidates(scan_dir)

    best: SubtitleMatch | None = None
    for candidate in candidate_paths:
        score = subtitle_similarity(video_path, candidate)
        if score < threshold:
            continue
        current = SubtitleMatch(str(video_path), str(candidate), score)
        if best is None or _ranking_key(video_path, current) < _ranking_key(video_path, best):
            best = current
    return best


def match_videos_to_subtitles(
    videos: Iterable[str | Path],
    directory: str | Path | None = None,
    *,
    threshold: float = DEFAULT_MATCH_THRESHOLD,
    unique: bool = True,
) -> list[SubtitleMatch]:
    """Khớp nhiều video với phụ đề gần giống nhất (dùng cho chế độ batch).

    Mỗi video chỉ giữ một phụ đề tốt nhất. Khi `unique=True`, một file phụ đề
    không bị gán cho hai video khác nhau; video có điểm cao hơn được ưu tiên giữ.
    """

    video_list = [Path(item) for item in videos]
    raw: list[SubtitleMatch] = []
    for video in video_list:
        scan_dir = Path(directory) if directory is not None else video.parent
        match = best_subtitle_match(video, scan_dir, threshold=threshold)
        if match is not None:
            raw.append(match)

    if not unique:
        return raw

    # Giải quyết tranh chấp: mỗi phụ đề chỉ thuộc về video có điểm cao nhất.
    raw.sort(key=lambda m: (-round(m.score, 6), Path(m.subtitle_path).name.casefold()))
    taken: set[str] = set()
    chosen: dict[str, SubtitleMatch] = {}
    for match in raw:
        sub_key = str(Path(match.subtitle_path).resolve(strict=False)).casefold()
        if sub_key in taken or match.video_path in chosen:
            continue
        taken.add(sub_key)
        chosen[match.video_path] = match

    # Giữ nguyên thứ tự video ban đầu cho kết quả dễ đọc.
    return [chosen[str(video)] for video in video_list if str(video) in chosen]
