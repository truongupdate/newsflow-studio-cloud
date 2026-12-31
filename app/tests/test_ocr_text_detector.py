from __future__ import annotations

import tempfile
from pathlib import Path

from app.core.frame_extractor import FrameExtractor
from app.core.ocr_text_detector import (
    NullOCRAdapter,
    OCRTextDetector,
    PaddleOCRAdapter,
    TextBBox,
    TextDetection,
    VisualTextRegionAdapter,
    _effective_sample_interval,
    _evenly_limit_timestamps,
    _map_batch_frames_to_timestamps,
    _prefer_seek_extraction_for_sparse_high_bitrate,
    _smart_scan_timestamps_from_windows,
    postprocess_paddle_subtitle_regions,
    merge_frame_text_boxes,
    parse_tesseract_tsv,
    sample_timestamps_by_interval,
    sample_timestamps_from_windows,
)


class _Meta:
    duration = 2.0
    width = 640
    height = 360


class _LongMeta:
    duration = 6.0
    width = 640
    height = 360


class _FullFrameMeta:
    duration = 2.0
    width = 640
    height = 360
    fps = 2.0


class _HighBitrateMeta:
    duration = 127.0
    width = 1080
    height = 1920
    fps = 30.0
    bitrate = 28_000_000


class _FakeAdapter:
    name = "fake"

    def available(self) -> bool:
        return True

    def detect_text(self, image_path: str, *, timestamp: float, min_confidence: float) -> list[TextDetection]:
        del image_path, min_confidence
        return [
            TextDetection(timestamp=timestamp, text="hello", bbox=TextBBox(100, 300, 42, 20), confidence=91.0),
            TextDetection(timestamp=timestamp, text="world", bbox=TextBBox(148, 302, 48, 19), confidence=89.0),
            TextDetection(timestamp=timestamp, text="logo", bbox=TextBBox(20, 20, 20, 10), confidence=80.0),
        ]


def test_sample_timestamps_by_interval_uses_regular_steps():
    assert sample_timestamps_by_interval(2.1, 0.5)[:4] == [0.0, 0.5, 1.0, 1.5]


def test_sample_timestamps_by_interval_can_avoid_video_edges():
    timestamps = sample_timestamps_by_interval(64.04, 0.5, start_offset=0.12, end_offset=0.3, include_tail=False)

    assert timestamps[0] == 0.12
    assert timestamps[-1] < 63.74
    assert 0.0 not in timestamps


def test_sample_timestamps_from_windows_limits_ocr_work():
    timestamps = sample_timestamps_from_windows(
        60.0,
        [{"start_time": 10.0, "end_time": 11.0}, {"start_time": 20.0, "end_time": 21.0}],
        interval=0.5,
    )

    assert timestamps[0] < 10.0
    assert timestamps[-1] > 21.0
    assert len(timestamps) < 12
    assert all(9.7 <= item <= 21.3 for item in timestamps)


def test_smart_scan_timestamps_from_windows_covers_long_untranslated_gaps():
    timestamps = _smart_scan_timestamps_from_windows(
        139.0,
        [
            {"start_time": 48.33, "end_time": 62.16},
            {"start_time": 75.35, "end_time": 76.10},
        ],
        interval=1.0,
        max_frames=8,
    )

    assert len(timestamps) <= 8
    assert any(69.0 <= item <= 70.5 for item in timestamps)
    assert any(48.0 <= item <= 63.0 for item in timestamps)
    assert any(74.0 <= item <= 77.0 for item in timestamps)


def test_smart_scan_timestamps_keeps_gap_edge_before_next_subtitle_when_limited():
    timestamps = _smart_scan_timestamps_from_windows(
        125.739,
        [
            {"start_time": 3.8, "end_time": 4.94},
            {"start_time": 20.53, "end_time": 31.26},
            {"start_time": 62.85, "end_time": 74.9},
            {"start_time": 101.71, "end_time": 105.67},
            {"start_time": 117.39, "end_time": 118.23},
        ],
        interval=1.0,
        max_frames=24,
    )

    assert len(timestamps) <= 24
    assert any(17.8 <= item <= 19.2 for item in timestamps)


def test_evenly_limit_timestamps_keeps_full_video_coverage():
    timestamps = [float(index) for index in range(10)]

    assert _evenly_limit_timestamps(timestamps, 4) == [0.0, 3.0, 6.0, 9.0]


def test_effective_sample_interval_tracks_limited_timestamps():
    assert _effective_sample_interval([0.12, 1.12, 2.12, 3.62], fallback=0.5) == 1.0


def test_map_batch_frames_to_timestamps_keeps_even_coverage():
    mapped = _map_batch_frames_to_timestamps(
        ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg", "frame_4.jpg", "frame_5.jpg"],
        [0.0, 1.0, 2.0],
    )

    assert mapped == [("frame_1.jpg", 0.0), ("frame_3.jpg", 1.0), ("frame_5.jpg", 2.0)]


def test_high_bitrate_sparse_ocr_prefers_seek_extraction():
    assert _prefer_seek_extraction_for_sparse_high_bitrate(
        sample_count=24,
        duration_seconds=127.0,
        bitrate_bps=28_000_000,
    ) is True
    assert _prefer_seek_extraction_for_sparse_high_bitrate(
        sample_count=24,
        duration_seconds=127.0,
        bitrate_bps=4_000_000,
    ) is False
    assert _prefer_seek_extraction_for_sparse_high_bitrate(
        sample_count=80,
        duration_seconds=127.0,
        bitrate_bps=28_000_000,
    ) is False


def test_ocr_detector_seeks_sparse_samples_for_high_bitrate_video(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake high bitrate video" * 8)
    output = tmp_path / "ocr.json"
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _HighBitrateMeta(),
    )
    individual_timestamps: list[float] = []

    def fail_batch(*args, **kwargs):
        raise AssertionError("high-bitrate sparse OCR should not batch-decode the whole video")

    def extract_frame(self, input_path, output_path, timestamp=0.0, **kwargs):
        del self, input_path, kwargs
        individual_timestamps.append(float(timestamp))
        return _write_frame(output_path)

    monkeypatch.setattr(FrameExtractor, "extract_frames", fail_batch)
    monkeypatch.setattr(FrameExtractor, "extract_frames_at_timestamps", fail_batch)
    monkeypatch.setattr(FrameExtractor, "extract_frame", extract_frame)

    logs: list[str] = []
    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        output_json_path=output,
        sample_interval=1.0,
        padding=12,
        max_frames=24,
        on_log=logs.append,
    )

    assert result.frame_count == 24
    assert len(individual_timestamps) == 24
    assert any("video bitrate cao" in line for line in logs)


def test_ocr_detector_output_workspace_does_not_use_tempfile(monkeypatch, tmp_path):
    def fail_temporary_directory(*args, **kwargs):
        raise AssertionError("output_json_path frame workspace must not use tempfile.TemporaryDirectory")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", fail_temporary_directory)

    output_json = tmp_path / "work" / "ocr_text_detections.json"
    with OCRTextDetector()._temporary_frame_directory(output_json) as frame_dir:
        frame_path = Path(frame_dir)
        assert frame_path.resolve().is_relative_to(output_json.parent.resolve())
        assert frame_path.exists()
        (frame_path / "probe.txt").write_text("ok", encoding="utf-8")

    assert not frame_path.exists()

def test_visual_detector_treats_low_landscape_captions_as_subtitle(tmp_path):
    from PIL import Image, ImageDraw

    frame = tmp_path / "landscape_caption.png"
    image = Image.new("RGB", (1382, 576), "black")
    draw = ImageDraw.Draw(image)
    draw.text((560, 500), "you can't do something...", fill="white")
    image.save(frame)

    detections = VisualTextRegionAdapter().detect_text(str(frame), timestamp=10.0, min_confidence=45)

    assert any(item.region == "subtitle" and item.bbox.y >= 450 for item in detections)


def test_visual_detector_finds_large_landscape_title_overlay(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    frame = tmp_path / "landscape_title.png"
    image = Image.new("RGB", (1280, 720), "black")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("arial.ttf", 72)
    draw.text((360, 250), "Campus Meal", fill="white", font=font)
    draw.text((460, 340), "Episode 1", fill="white", font=font)
    image.save(frame)

    detections = VisualTextRegionAdapter().detect_text(str(frame), timestamp=1.0, min_confidence=45)

    assert any(item.region == "title" for item in detections)


def test_visual_detector_finds_right_side_warning_overlay(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    frame = tmp_path / "right_warning.png"
    image = Image.new("RGB", (1280, 720), "black")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("arial.ttf", 32)
    for index, char in enumerate("WARNING"):
        draw.text((1210, 180 + index * 42), char, fill="white", font=font)
    image.save(frame)

    detections = VisualTextRegionAdapter().detect_text(str(frame), timestamp=10.0, min_confidence=45)

    assert any(item.region == "side_overlay" for item in detections)


def test_visual_detector_rejects_long_horizontal_scene_edges(tmp_path):
    from PIL import Image, ImageDraw

    frame = tmp_path / "scene_edge.png"
    image = Image.new("RGB", (1280, 720), (24, 24, 24))
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 455, 1180, 470), fill=(230, 230, 230))
    image.save(frame)

    detections = VisualTextRegionAdapter().detect_text(str(frame), timestamp=10.0, min_confidence=45)

    assert detections == []


def test_landscape_ocr_classifies_low_center_text_as_subtitle():
    adapter = _FakeAdapter()
    adapter.detect_text = lambda image_path, timestamp, min_confidence: [  # type: ignore[method-assign]
        TextDetection(
            timestamp=timestamp, text="you can't do something", bbox=TextBBox(560, 500, 260, 24), confidence=95.0
        )
    ]
    detections = merge_frame_text_boxes(
        adapter.detect_text("", timestamp=10.0, min_confidence=45), canvas_width=1382, canvas_height=576
    )

    # The detector's RapidOCR path uses the same landscape classifier before merge;
    # this assertion protects the downstream region behavior for low centered captions.
    from app.core.ocr_text_detector import _classify_named_region

    assert _classify_named_region(detections[0].bbox, canvas_width=1382, canvas_height=576) == "subtitle"


def test_landscape_ocr_classifies_mid_lower_douyin_text_as_subtitle():
    from app.core.ocr_text_detector import _classify_named_region

    assert _classify_named_region(TextBBox(188, 444, 883, 84), canvas_width=1280, canvas_height=720) == "subtitle"


def test_landscape_ocr_classifies_large_center_source_title():
    from app.core.ocr_text_detector import _classify_named_region

    assert _classify_named_region(TextBBox(396, 177, 884, 258), canvas_width=1280, canvas_height=720) == "title"
    assert _classify_named_region(TextBBox(238, 275, 810, 159), canvas_width=1280, canvas_height=720) == "title"


def test_parse_tesseract_tsv_returns_bbox_and_filters_confidence():
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t10\t20\t80\t24\t88\tXin\n"
        "5\t1\t1\t1\t1\t2\t100\t20\t80\t24\t10\tbad\n"
    )

    detections = parse_tesseract_tsv(tsv, timestamp=1.25, min_confidence=45)

    assert len(detections) == 1
    assert detections[0].timestamp == 1.25
    assert detections[0].text == "Xin"
    assert detections[0].bbox.to_dict() == {"x": 10, "y": 20, "w": 80, "h": 24}

def test_paddle_adapter_scans_bottom_45_percent_and_offsets_boxes(tmp_path):
    from PIL import Image

    frame = tmp_path / "frame.png"
    Image.new("RGB", (640, 360), "black").save(frame)
    seen_crop_sizes: list[tuple[int, int]] = []

    class _FakePaddle:
        def ocr(self, image_path, **kwargs):
            del kwargs
            with Image.open(image_path) as crop:
                seen_crop_sizes.append(crop.size)
            return [
                [
                    [[10, 20], [210, 20], [210, 52], [10, 52]],
                    ("ignored text", 0.96),
                ]
            ]

    adapter = PaddleOCRAdapter(engine_factory=lambda: _FakePaddle())

    detections = adapter.detect_text(str(frame), timestamp=1.25, min_confidence=45.0)

    assert seen_crop_sizes == [(640, 162)]
    assert len(detections) == 1
    assert detections[0].source == "paddleocr"
    assert detections[0].region == "subtitle"
    assert detections[0].text == ""
    assert detections[0].confidence == 96.0
    assert detections[0].bbox.to_dict() == {"x": 10, "y": 218, "w": 200, "h": 32}
    assert detections[0].to_dict()["bbox_xyxy"] == {"x1": 10, "y1": 218, "x2": 210, "y2": 250}

def test_postprocess_paddle_subtitle_regions_groups_smooths_and_falls_back():
    raw = [
        TextDetection(0.0, "", TextBBox(120, 740, 140, 32), 92.0, source="paddleocr", region="subtitle"),
        TextDetection(0.0, "", TextBBox(275, 742, 170, 30), 90.0, source="paddleocr", region="subtitle"),
        TextDetection(0.0, "", TextBBox(220, 300, 240, 42), 95.0, source="paddleocr", region="body"),
        TextDetection(1.0, "", TextBBox(160, 760, 320, 34), 94.0, source="paddleocr", region="subtitle"),
    ]

    regions = postprocess_paddle_subtitle_regions(
        raw,
        frame_timestamps=[0.0, 0.5, 1.0],
        canvas_width=720,
        canvas_height=1280,
        padding=12,
        min_confidence=45.0,
        max_fallback_frames=2,
    )

    assert [item.timestamp for item in regions] == [0.0, 0.5, 1.0]
    assert all(item.region == "subtitle" for item in regions)
    assert regions[0].bbox.x <= 112
    assert regions[0].bbox.x + regions[0].bbox.w >= 453
    assert regions[0].bbox.y >= int(1280 * 0.55)
    assert regions[1].source == "paddleocr_fallback"
    assert regions[1].bbox == regions[0].bbox
    assert regions[2].bbox.x > regions[0].bbox.x
    assert regions[2].bbox.x < 148  # smoothed between previous padded x and raw padded x=148
    assert regions[2].to_dict()["bbox_xyxy"]["x2"] == regions[2].bbox.x + regions[2].bbox.w

def test_ocr_detector_postprocesses_paddle_regions_and_writes_debug(monkeypatch, tmp_path):
    from PIL import Image

    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video payload" * 8)
    output = tmp_path / "ocr.json"
    debug_root = tmp_path / "debug"

    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _Meta(),
    )

    def extract_frame(self, input_path, output_path, timestamp=0.0, **kwargs):
        del self, input_path, timestamp, kwargs
        frame = Path(output_path)
        frame.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 360), "black").save(frame)
        return str(frame)

    monkeypatch.setattr(FrameExtractor, "extract_frame", extract_frame)

    class _FakePaddle:
        def __init__(self):
            self.calls = 0

        def ocr(self, image_path, **kwargs):
            del kwargs
            with Image.open(image_path) as crop:
                assert crop.size == (640, 162)
            self.calls += 1
            if self.calls == 1:
                return [
                    [[[80, 20], [210, 20], [210, 52], [80, 52]], ("a", 0.96)],
                    [[[222, 22], [360, 22], [360, 52], [222, 52]], ("b", 0.94)],
                ]
            if self.calls == 2:
                return []
            return [
                [[[112, 24], [390, 24], [390, 56], [112, 56]], ("c", 0.95)],
            ]

    def fake_render_debug_video(self, image_dir, *, image_count, fps):
        del self, image_count, fps
        video_path = Path(image_dir) / "ocr_debug_bbox.mp4"
        video_path.write_bytes(b"mp4")
        return str(video_path)

    monkeypatch.setattr(OCRTextDetector, "_render_debug_video", fake_render_debug_video)
    adapter = PaddleOCRAdapter(engine_factory=lambda: _FakePaddle())

    result = OCRTextDetector(adapter=adapter).detect_video_text(
        str(video),
        output_json_path=output,
        sample_interval=0.5,
        min_confidence=45.0,
        padding=12,
        max_frames=3,
        debug_output_dir=debug_root,
    )

    assert result.frame_count == 3
    assert result.raw_detection_count == 3
    assert result.text_region_count == 3
    assert [item.source for item in result.detections] == ["paddleocr", "paddleocr_fallback", "paddleocr"]
    assert all(item.text == "" and item.region == "subtitle" for item in result.detections)
    assert result.detections[0].bbox.x < 80
    assert result.detections[0].bbox.x + result.detections[0].bbox.w > 360
    assert result.detections[1].bbox == result.detections[0].bbox
    assert result.detections[0].to_dict()["bbox_xyxy"]
    assert Path(result.debug_image_dir).is_dir()
    assert len(list(Path(result.debug_image_dir).glob("frame_*.png"))) == 3
    assert Path(result.debug_video_path).exists()
    saved = output.read_text(encoding="utf-8")
    assert "bbox_xyxy" in saved
    assert "debug_image_dir" in saved


def test_merge_frame_text_boxes_expands_and_merges_nearby_words():
    boxes = [
        TextDetection(timestamp=0.0, text="Xin", bbox=TextBBox(100, 300, 40, 18), confidence=88),
        TextDetection(timestamp=0.0, text="chào", bbox=TextBBox(146, 301, 50, 18), confidence=90),
    ]

    merged = merge_frame_text_boxes(boxes, canvas_width=640, canvas_height=360, padding=12)

    assert len(merged) == 1
    assert merged[0].text == "Xin chào"
    assert merged[0].bbox.x <= 88
    assert merged[0].bbox.w >= 120


def test_merge_frame_text_boxes_keeps_visual_mid_screen_subtitle_tight():
    boxes = [
        TextDetection(
            timestamp=0.9,
            text="",
            bbox=TextBBox(214, 629, 293, 20),
            confidence=94.0,
            source="visual",
            region="subtitle",
        )
    ]

    merged = merge_frame_text_boxes(boxes, canvas_width=720, canvas_height=1280, padding=22)

    assert len(merged) == 1
    assert merged[0].bbox.x >= 208
    assert merged[0].bbox.y >= 623
    assert merged[0].bbox.w <= 305
    assert merged[0].bbox.h <= 32


def test_ocr_text_detector_saves_warning_json_when_adapter_missing(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    output = tmp_path / "ocr.json"
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video", lambda self, path, require_audio=False: _Meta()
    )

    result = OCRTextDetector(adapter=NullOCRAdapter()).detect_video_text(str(video), output_json_path=output)

    assert output.exists()
    assert result.frame_count == 0
    assert result.text_region_count == 0
    assert result.warnings


def test_ocr_text_detector_extracts_frames_merges_and_prioritizes_bottom(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    output = tmp_path / "ocr.json"
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video", lambda self, path, require_audio=False: _Meta()
    )
    monkeypatch.setattr(
        FrameExtractor,
        "extract_frame",
        lambda self, input_path, output_path, timestamp=0.0, **kwargs: _write_frame(output_path),
    )

    logs: list[str] = []
    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        output_json_path=output,
        sample_interval=1.0,
        padding=12,
        max_frames=1,
        on_log=logs.append,
    )

    assert output.exists()
    assert result.frame_count == 1
    assert result.raw_detection_count == 3
    assert result.text_region_count == 2
    assert result.detections[0].region == "bottom"
    assert result.detections[0].text == "hello world"
    assert any("đã quét 1 frame" in line for line in logs)


def test_ocr_text_detector_updates_interval_after_frame_limit(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _LongMeta(),
    )
    monkeypatch.setattr(
        FrameExtractor,
        "extract_frame",
        lambda self, input_path, output_path, timestamp=0.0, **kwargs: _write_frame(output_path),
    )

    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        sample_interval=0.5,
        padding=12,
        max_frames=6,
    )

    assert result.frame_count == 6
    assert result.sample_interval >= 1.0


def test_ocr_text_detector_batches_frame_extraction(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video", lambda self, path, require_audio=False: _Meta()
    )
    calls: list[dict] = []

    def _extract_frames(self, input_path, output_dir, **kwargs):
        del self, input_path
        calls.append(kwargs)
        paths: list[str] = []
        for index in range(12):
            output = Path(output_dir) / f"frame_{index:05d}.jpg"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"frame")
            paths.append(str(output))
        return paths

    monkeypatch.setattr(FrameExtractor, "extract_frames", _extract_frames)
    monkeypatch.setattr(
        FrameExtractor,
        "extract_frame",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("per-frame extraction should not run")),
    )

    logs: list[str] = []
    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        sample_interval=0.1,
        padding=12,
        max_frames=12,
        on_log=logs.append,
    )

    assert calls
    assert result.frame_count == 12
    assert result.raw_detection_count == 36
    assert calls[0]["start_time"] >= 0.0
    assert any("batch extracted" in line for line in logs)


def test_ocr_text_detector_can_scan_every_frame(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _FullFrameMeta(),
    )
    calls: list[dict] = []

    def _extract_all_frames(self, input_path, output_dir, **kwargs):
        del self, input_path
        calls.append(kwargs)
        paths: list[str] = []
        for index in range(4):
            output = Path(output_dir) / f"frame_{index + 1:06d}.jpg"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"frame")
            paths.append(str(output))
        return paths

    monkeypatch.setattr(FrameExtractor, "extract_all_frames", _extract_all_frames)
    monkeypatch.setattr(
        FrameExtractor,
        "extract_frame",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("per-frame extraction should not run")),
    )

    logs: list[str] = []
    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        sample_interval=1.0,
        padding=12,
        scan_every_frame=True,
        ocr_parallelism=2,
        on_log=logs.append,
    )

    assert calls
    assert result.frame_count == 4
    assert result.raw_detection_count == 12
    assert result.sample_interval == 0.5
    assert any("song song 2" in line for line in logs)
    assert any("to" in line.lower() or "full-frame" in line.lower() for line in logs)


def test_ocr_text_detector_prefers_scan_windows_over_full_frame(monkeypatch, tmp_path):
    video = tmp_path / "input.mp4"
    video.write_bytes(b"fake video" * 8)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _FullFrameMeta(),
    )
    extracted_timestamps: list[float] = []

    monkeypatch.setattr(
        FrameExtractor,
        "extract_all_frames",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("full-frame extraction should not run")),
    )

    def _extract_frame(self, input_path, output_path, timestamp=0.0, **kwargs):
        del self, input_path, kwargs
        extracted_timestamps.append(float(timestamp))
        return _write_frame(output_path)

    monkeypatch.setattr(FrameExtractor, "extract_frame", _extract_frame)

    logs: list[str] = []
    result = OCRTextDetector(adapter=_FakeAdapter()).detect_video_text(
        str(video),
        sample_interval=0.2,
        padding=12,
        max_frames=2,
        scan_every_frame=True,
        scan_windows=[{"start_time": 0.2, "end_time": 1.8}],
        on_log=logs.append,
    )

    assert result.frame_count == 2
    assert len(extracted_timestamps) == 2
    assert all(0.0 <= item < 2.0 for item in extracted_timestamps)
    assert any("smart scan" in line for line in logs)


def _write_frame(path: str) -> str:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"frame")
    return str(output)
