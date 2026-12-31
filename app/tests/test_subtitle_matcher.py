from __future__ import annotations

from pathlib import Path

import pytest

from app.core.subtitle_matcher import (
    best_subtitle_match,
    find_subtitle_candidates,
    match_videos_to_subtitles,
    subtitle_similarity,
)


def _touch(path: Path) -> Path:
    path.write_text("", encoding="utf-8")
    return path


def test_exact_stem_scores_highest(tmp_path: Path):
    video = tmp_path / "My Movie 2024.mp4"
    exact = _touch(tmp_path / "My Movie 2024.srt")
    other = _touch(tmp_path / "Completely Different.srt")

    assert subtitle_similarity(video, exact) == 1.0
    assert subtitle_similarity(video, exact) > subtitle_similarity(video, other)


def test_best_match_picks_closest_name(tmp_path: Path):
    video = _touch(tmp_path / "interstellar_2014.mp4")
    _touch(tmp_path / "interstellar_2014.srt")
    _touch(tmp_path / "interstellar_trailer.srt")
    _touch(tmp_path / "random_clip.ass")

    match = best_subtitle_match(video, tmp_path)

    assert match is not None
    assert Path(match.subtitle_path).name == "interstellar_2014.srt"
    assert match.score >= 0.9


def test_language_suffix_is_ignored(tmp_path: Path):
    video = _touch(tmp_path / "phim hay.mp4")
    _touch(tmp_path / "phim hay.vi.srt")

    match = best_subtitle_match(video, tmp_path)

    assert match is not None
    assert Path(match.subtitle_path).name == "phim hay.vi.srt"
    assert match.score >= 0.9


def test_threshold_filters_weak_matches(tmp_path: Path):
    video = _touch(tmp_path / "alpha.mp4")
    _touch(tmp_path / "zzz_unrelated_name.srt")

    assert best_subtitle_match(video, tmp_path, threshold=0.6) is None
    # Hạ ngưỡng xuống 0 thì vẫn lấy ứng viên duy nhất.
    assert best_subtitle_match(video, tmp_path, threshold=0.0) is not None


def test_srt_preferred_over_ass_on_tie(tmp_path: Path):
    video = _touch(tmp_path / "clip.mp4")
    _touch(tmp_path / "clip.ass")
    _touch(tmp_path / "clip.srt")

    match = best_subtitle_match(video, tmp_path)

    assert match is not None
    assert Path(match.subtitle_path).suffix == ".srt"


def test_no_candidates_returns_none(tmp_path: Path):
    video = _touch(tmp_path / "lonely.mp4")
    assert best_subtitle_match(video, tmp_path) is None


def test_find_candidates_only_subtitle_files(tmp_path: Path):
    _touch(tmp_path / "a.srt")
    _touch(tmp_path / "b.ass")
    _touch(tmp_path / "c.ssa")
    _touch(tmp_path / "d.mp4")
    _touch(tmp_path / "notes.txt")

    names = {path.name for path in find_subtitle_candidates(tmp_path)}

    assert names == {"a.srt", "b.ass", "c.ssa"}


def test_match_videos_unique_assignment(tmp_path: Path):
    video_a = _touch(tmp_path / "episode_01.mp4")
    video_b = _touch(tmp_path / "episode_02.mp4")
    _touch(tmp_path / "episode_01.srt")
    _touch(tmp_path / "episode_02.srt")

    matches = match_videos_to_subtitles([video_a, video_b], tmp_path)
    mapping = {Path(m.video_path).name: Path(m.subtitle_path).name for m in matches}

    assert mapping == {
        "episode_01.mp4": "episode_01.srt",
        "episode_02.mp4": "episode_02.srt",
    }


def test_match_videos_does_not_reuse_same_subtitle(tmp_path: Path):
    # Chỉ có 1 phụ đề nhưng 2 video; khi unique=True không được gán trùng.
    video_a = _touch(tmp_path / "show_part1.mp4")
    video_b = _touch(tmp_path / "show_part1_extra.mp4")
    _touch(tmp_path / "show_part1.srt")

    matches = match_videos_to_subtitles([video_a, video_b], tmp_path, threshold=0.5)
    used_subtitles = [Path(m.subtitle_path).name for m in matches]

    assert len(matches) == 1
    assert used_subtitles == ["show_part1.srt"]


def test_match_videos_can_reuse_when_not_unique(tmp_path: Path):
    video_a = _touch(tmp_path / "show_part1.mp4")
    video_b = _touch(tmp_path / "show_part1_extra.mp4")
    _touch(tmp_path / "show_part1.srt")

    matches = match_videos_to_subtitles([video_a, video_b], tmp_path, threshold=0.5, unique=False)

    assert len(matches) == 2


def test_candidates_override_directory_scan(tmp_path: Path):
    video = _touch(tmp_path / "movie.mp4")
    good = _touch(tmp_path / "movie.srt")
    ignored = _touch(tmp_path / "movie.ass")

    match = best_subtitle_match(video, candidates=[good], threshold=0.0)

    assert match is not None
    assert Path(match.subtitle_path) == good
    assert Path(match.subtitle_path) != ignored
