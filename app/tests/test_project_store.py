import time
from pathlib import Path

import pytest

from app.core.models.media import MediaMetadata
from app.core.models.project import Project
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.storage.project_store import ProjectStore


def test_project_json_round_trip(tmp_path):
    store = ProjectStore(tmp_path)
    project = Project(name="Demo")
    project.set_media(MediaMetadata(path="movie.mp4", duration=12.5, width=1920, height=1080, fps=24))
    project.subtitles["original"] = SubtitleTrack(
        language="en",
        name="Original",
        segments=[SubtitleSegment(0, 1000, "hello")],
    )
    project.render_config.subtitle_region_blur_expr = "between(t,0.0,1.0)"
    project.render_config.subtitle_canvas_width = 1920

    path = store.save(project)
    loaded = store.load(path)

    assert loaded.name == "Demo"
    assert loaded.metadata is not None
    assert loaded.metadata.duration == 12.5
    assert loaded.subtitles["original"].segments[0].text == "hello"
    assert loaded.render_config.subtitle_canvas_width is None
    assert loaded.render_config.subtitle_region_blur_expr == ""


def test_project_store_autosave_skips_unchanged_payload(tmp_path):
    store = ProjectStore(tmp_path)
    project = Project(name="Demo")

    first = store.autosave(project)
    second = store.autosave(project)

    assert first is not None
    assert second is None
    assert first.exists()


def test_project_store_loads_newer_autosave(tmp_path):
    store = ProjectStore(tmp_path)
    project = Project(name="Demo")
    path = store.save(project)
    time.sleep(0.01)
    project.name = "Recovered"
    autosave = store.autosave(project, path=path)

    loaded = store.load_with_recovery(path)

    assert autosave is not None
    assert loaded.name == "Recovered"
    assert loaded.project_path == str(path)


def test_project_store_recovers_from_backup_if_autosave_is_corrupt(tmp_path):
    store = ProjectStore(tmp_path)
    project = Project(name="Large Demo")
    project.subtitles["original"] = SubtitleTrack(
        segments=[SubtitleSegment(index * 1000, index * 1000 + 800, f"line {index}") for index in range(200)]
    )
    path = store.save(project)
    autosave = store.autosave(project, path=path)
    assert autosave is not None
    backup = store.backup_path(autosave)
    backup.write_text(autosave.read_text(encoding="utf-8"), encoding="utf-8")
    autosave.write_text("{broken", encoding="utf-8")

    loaded = store.load_with_recovery(path)

    assert loaded.name == "Large Demo"
    assert len(loaded.subtitles["original"].segments) == 200


def test_project_store_invalid_json_raises_validation_error(tmp_path):
    store = ProjectStore(tmp_path)
    path = Path(tmp_path) / "bad.reviewphim.json"
    path.write_text("{bad", encoding="utf-8")

    with pytest.raises(Exception, match="JSON"):
        store.load(path)
