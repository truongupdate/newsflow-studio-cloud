import json
from pathlib import Path

from app.core.ocr_text_detector import OCRTextDetectionResult, OCRTextDetector, TextBBox, TextDetection
from app.core.text_remover import TextRemovalResult
from app.core.video_text_processing_pipeline import (
    TEXT_PROCESSING_CACHE_VERSION,
    VideoTextProcessingOptions,
    VideoTextProcessingPipeline,
    _is_safe_detection_bbox,
    _timeline_entries_without_replacement,
    should_remove_detection_for_target,
)


class _Meta:
    width = 640
    height = 360


class FakeDetector:
    def __init__(self, detections: list[TextDetection]):
        self.detections = detections
        self.ffmpeg = self
        self.calls = []

    def probe_video(self, path):
        del path
        return _Meta()

    def detect_video_text(self, video_path, **kwargs):
        self.calls.append((video_path, kwargs))
        result = OCRTextDetectionResult(
            input_video=str(video_path),
            generated_at="now",
            engine="fake",
            sample_interval=float(kwargs.get("sample_interval") or 1.0),
            frame_count=1 if self.detections else 0,
            raw_detection_count=len(self.detections),
            text_region_count=len(self.detections),
            detections=list(self.detections),
        )
        output_json = kwargs.get("output_json_path")
        if output_json:
            result.json_path = str(output_json)
            Path(output_json).parent.mkdir(parents=True, exist_ok=True)
            Path(output_json).write_text("{}", encoding="utf-8")
        return result


class FakeRemover:
    def __init__(self):
        self.calls = []

    def remove_from_timeline_json(self, input_video, timeline_json, output_video, **kwargs):
        self.calls.append((input_video, timeline_json, output_video, kwargs))
        Path(output_video).parent.mkdir(parents=True, exist_ok=True)
        Path(output_video).write_bytes(b"video")
        return TextRemovalResult(
            input_video=str(input_video),
            output_video=str(output_video),
            timeline_json=str(timeline_json),
            mode_requested="blur",
            mode_used="blur",
            skipped=False,
            region_count=1,
            processed_seconds=0.1,
            command=["ffmpeg"],
        )


def test_video_text_processing_pipeline_detects_tracks_and_removes_text(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=0.0,
        text="old subtitle",
        bbox=TextBBox(x=100, y=300, w=200, h=24),
        confidence=90.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(sample_interval=0.5, padding=16, min_duration=0.1, max_gap=1.0),
    )

    assert result.detection_count == 1
    assert result.timeline_count == 1
    assert result.removed_region_count == 1
    assert Path(result.processed_video_path).exists()
    assert Path(result.text_region_timeline_json).exists()
    assert Path(result.text_removal_report_json).exists()
    assert remover.calls
    assert detector.calls[0][1]["sample_interval"] == 0.5


def test_language_target_does_not_remove_visual_only_subtitle_boxes():
    detection = TextDetection(
        timestamp=0.0,
        text="",
        bbox=TextBBox(x=0, y=260, w=620, h=80),
        confidence=94.0,
        source="visual",
        region="bottom",
    )

    assert should_remove_detection_for_target(detection, "vi", remove_watermarks=True) is False
    assert (
        should_remove_detection_for_target(detection, "vi", remove_watermarks=True, allow_visual_fallback=True) is True
    )
    assert should_remove_detection_for_target(detection, "", remove_watermarks=True) is False


def test_pipeline_keeps_visual_fallback_boxes_when_ocr_text_is_unavailable(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=0.0,
        text="",
        bbox=TextBBox(x=100, y=300, w=220, h=28),
        confidence=88.0,
        source="visual_frame_text",
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()
    logs: list[str] = []

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5, padding=16, min_duration=0.1, max_gap=1.0, target_language="vi"
        ),
        on_log=logs.append,
    )

    assert result.detection_count == 1
    assert result.timeline_count == 1
    assert result.removed_region_count == 1
    assert remover.calls


def test_pipeline_keeps_paddle_box_only_subtitle_detections():
    detection = TextDetection(
        timestamp=0.0,
        text="",
        bbox=TextBBox(x=110, y=300, w=220, h=28),
        confidence=91.0,
        source="paddleocr",
        region="subtitle",
    )

    assert should_remove_detection_for_target(detection, "vi", allow_visual_fallback=True) is True


def test_title_visual_fallback_requires_watermark_removal_enabled():
    detection = TextDetection(
        timestamp=0.0,
        text="",
        bbox=TextBBox(x=220, y=310, w=180, h=40),
        confidence=88.0,
        source="visual_frame_text",
        region="title",
    )

    assert should_remove_detection_for_target(detection, "vi", allow_visual_fallback=True) is False
    assert (
        should_remove_detection_for_target(
            detection,
            "vi",
            remove_watermarks=True,
            allow_visual_fallback=True,
        )
        is True
    )

def test_video_text_processing_pipeline_prefers_paddleocr_for_blur(monkeypatch, tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    calls: list[dict] = []

    class _AvailablePaddle:
        name = "paddleocr"

        def available(self):
            return True

        def detect_text(self, image_path, *, timestamp, min_confidence):
            del image_path, timestamp, min_confidence
            return []

    monkeypatch.setattr("app.core.video_text_processing_pipeline.PaddleOCRAdapter", _AvailablePaddle)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _Meta(),
    )

    def fake_detect_video_text(self, video_path, **kwargs):
        calls.append({"adapter": getattr(self.adapter, "name", ""), "kwargs": kwargs})
        output_json = Path(kwargs["output_json_path"])
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text("{}", encoding="utf-8")
        detection = TextDetection(
            timestamp=0.0,
            text="",
            bbox=TextBBox(x=110, y=300, w=220, h=28),
            confidence=91.0,
            source="paddleocr",
            region="subtitle",
        )
        return OCRTextDetectionResult(
            input_video=str(video_path),
            generated_at="now",
            engine="paddleocr",
            sample_interval=float(kwargs.get("sample_interval") or 1.0),
            frame_count=1,
            raw_detection_count=1,
            text_region_count=1,
            detections=[detection],
        )

    monkeypatch.setattr(OCRTextDetector, "detect_video_text", fake_detect_video_text)
    detector = OCRTextDetector()
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            padding=16,
            min_duration=0.1,
            max_gap=1.0,
        ),
    )

    assert calls[0]["adapter"] == "paddleocr"
    assert calls[0]["kwargs"]["debug_output_dir"] == tmp_path / "work" / "ocr_debug"
    assert result.detection_count == 1
    assert result.timeline_count == 1
    assert remover.calls


def test_video_text_processing_pipeline_force_visual_detector_overrides_paddleocr(monkeypatch, tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    calls: list[dict] = []

    class _AvailablePaddle:
        name = "paddleocr"

        def available(self):
            return True

    monkeypatch.setattr("app.core.video_text_processing_pipeline.PaddleOCRAdapter", _AvailablePaddle)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _Meta(),
    )

    def fake_detect_video_text(self, video_path, **kwargs):
        adapter_name = getattr(self.adapter, "name", "")
        calls.append({"adapter": adapter_name, "kwargs": kwargs})
        output_json = Path(kwargs["output_json_path"])
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text("{}", encoding="utf-8")
        detection = TextDetection(
            timestamp=0.0,
            text="",
            bbox=TextBBox(x=110, y=300, w=220, h=28),
            confidence=91.0,
            source=adapter_name,
            region="subtitle",
        )
        return OCRTextDetectionResult(
            input_video=str(video_path),
            generated_at="now",
            engine=adapter_name,
            sample_interval=float(kwargs.get("sample_interval") or 1.0),
            frame_count=1,
            raw_detection_count=1,
            text_region_count=1,
            detections=[detection],
        )

    monkeypatch.setattr(OCRTextDetector, "detect_video_text", fake_detect_video_text)

    result = VideoTextProcessingPipeline(detector=OCRTextDetector(), remover=FakeRemover()).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            padding=16,
            min_duration=0.1,
            max_gap=1.0,
            force_visual_detector=True,
        ),
    )

    assert calls[0]["adapter"] == "visual_frame_text"
    assert calls[0]["kwargs"]["debug_output_dir"] is None
    assert result.detection_count == 1


def test_video_text_processing_pipeline_falls_back_to_visual_when_paddle_finds_nothing(monkeypatch, tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    calls: list[str] = []

    class _AvailablePaddle:
        name = "paddleocr"

        def available(self):
            return True

    monkeypatch.setattr("app.core.video_text_processing_pipeline.PaddleOCRAdapter", _AvailablePaddle)
    monkeypatch.setattr(
        "app.core.services.ffmpeg_service.FfmpegService.probe_video",
        lambda self, path, require_audio=False: _Meta(),
    )

    def fake_detect_video_text(self, video_path, **kwargs):
        adapter_name = getattr(self.adapter, "name", "")
        calls.append(adapter_name)
        output_json = Path(kwargs["output_json_path"])
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text("{}", encoding="utf-8")
        detections = []
        if adapter_name == "visual_frame_text":
            detections = [
                TextDetection(
                    timestamp=0.0,
                    text="",
                    bbox=TextBBox(x=110, y=300, w=220, h=28),
                    confidence=91.0,
                    source="visual_frame_text",
                    region="subtitle",
                )
            ]
        return OCRTextDetectionResult(
            input_video=str(video_path),
            generated_at="now",
            engine=adapter_name,
            sample_interval=float(kwargs.get("sample_interval") or 1.0),
            frame_count=1,
            raw_detection_count=len(detections),
            text_region_count=len(detections),
            detections=detections,
        )

    monkeypatch.setattr(OCRTextDetector, "detect_video_text", fake_detect_video_text)

    result = VideoTextProcessingPipeline(detector=OCRTextDetector(), remover=FakeRemover()).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            padding=16,
            min_duration=0.1,
            max_gap=1.0,
            force_visual_detector=False,
            prefer_visual_detector=True,
        ),
    )

    assert calls[:2] == ["paddleocr", "visual_frame_text"]
    assert result.detection_count == 1
    assert result.timeline_count == 1


def test_video_text_processing_pipeline_blurs_all_valid_detected_text_across_regions(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detections = [
        TextDetection(
            timestamp=0.0,
            text="Xin chao",
            bbox=TextBBox(x=80, y=300, w=220, h=30),
            confidence=92.0,
            region="subtitle",
        ),
        TextDetection(
            timestamp=3.0,
            text="Movie title",
            bbox=TextBBox(x=160, y=120, w=260, h=54),
            confidence=95.0,
            region="title",
        ),
        TextDetection(
            timestamp=6.0,
            text="TikTok @movieclips",
            bbox=TextBBox(x=420, y=180, w=180, h=60),
            confidence=96.0,
            region="body",
        ),
    ]
    detector = FakeDetector(detections)
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            padding=16,
            min_duration=0.1,
            max_gap=0.2,
            target_language="vi",
            remove_watermarks=True,
        ),
    )

    assert result.detection_count == 3
    assert result.timeline_count == 3
    assert result.removed_region_count == 1
    assert remover.calls


def test_video_text_processing_pipeline_skips_without_stable_regions(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detector = FakeDetector([])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(min_duration=0.1),
    )

    assert result.skipped is True
    assert result.timeline_count == 0
    assert result.processed_video_path == ""
    assert not remover.calls


def test_video_text_processing_pipeline_invalidates_old_text_removed_cache(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    work = tmp_path / "work"
    work.mkdir()
    (work / "text_removed.mp4").write_bytes(b"old cache")
    (work / "text_region_timeline.json").write_text(json.dumps({"timeline": []}), encoding="utf-8")
    (work / "video_text_processing_report.json").write_text(
        json.dumps({"processed_video_path": "old"}), encoding="utf-8"
    )
    detection = TextDetection(
        timestamp=0.0,
        text="old subtitle",
        bbox=TextBBox(x=100, y=300, w=200, h=24),
        confidence=90.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        work,
        options=VideoTextProcessingOptions(sample_interval=0.5, padding=16, min_duration=0.1, max_gap=1.0),
    )

    assert result.removed_region_count == 1
    assert detector.calls
    assert remover.calls


def test_video_text_processing_pipeline_does_not_reuse_cache_for_different_input(tmp_path):
    source_a = tmp_path / "source_a.mp4"
    source_b = tmp_path / "source_b.mp4"
    source_a.write_bytes(b"video-a")
    source_b.write_bytes(b"video-b")
    work = tmp_path / "work"
    work.mkdir()
    options = VideoTextProcessingOptions(sample_interval=0.5, padding=16, min_duration=0.1, max_gap=1.0)
    (work / "text_removed.mp4").write_bytes(b"old cache")
    (work / "text_region_timeline.json").write_text(json.dumps({"timeline": [{"id": "old"}]}), encoding="utf-8")
    (work / "video_text_processing_report.json").write_text(
        json.dumps(
            {
                "input_video": str(source_a),
                "cache_version": TEXT_PROCESSING_CACHE_VERSION,
                "options": options.normalized().to_dict(),
            }
        ),
        encoding="utf-8",
    )
    detection = TextDetection(
        timestamp=0.0,
        text="old subtitle",
        bbox=TextBBox(x=100, y=300, w=200, h=24),
        confidence=90.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source_b),
        work,
        options=options,
    )

    assert result.removed_region_count == 1
    assert detector.calls
    assert remover.calls


def test_video_text_processing_pipeline_deferred_cache_does_not_return_stale_text_removed_video(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    work = tmp_path / "work"
    work.mkdir()
    options = VideoTextProcessingOptions(
        sample_interval=0.5,
        padding=16,
        min_duration=0.1,
        max_gap=1.0,
        render_removed_video=False,
    )
    stale_video = work / "text_removed.mp4"
    stale_video.write_bytes(b"old-video-from-another-run")
    (work / "text_region_timeline.json").write_text(
        json.dumps(
            {
                "timeline": [
                    {
                        "id": "old-subtitle-1",
                        "start_time": 0.0,
                        "end_time": 1.0,
                        "bbox": {"x": 100, "y": 300, "w": 200, "h": 24},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (work / "video_text_processing_report.json").write_text(
        json.dumps(
            {
                "input_video": str(source),
                "cache_version": TEXT_PROCESSING_CACHE_VERSION,
                "options": options.normalized().to_dict(),
            }
        ),
        encoding="utf-8",
    )
    detector = FakeDetector([])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        work,
        options=options,
    )

    assert result.deferred_removal is True
    assert result.processed_video_path == ""
    assert result.removed_region_count == 1
    assert Path(result.text_region_timeline_json).exists()
    assert Path(result.text_removal_report_json).exists()
    assert detector.calls == []
    assert remover.calls == []

def test_detect_all_text_policy_keeps_valid_text_and_skips_single_glyph_false_positive():
    body_caption = TextDetection(
        timestamp=1.0,
        text="TikTok @moveclips40",
        bbox=TextBBox(x=0, y=500, w=145, h=72),
        confidence=99.0,
        source="rapidocr_onnxruntime",
        region="body",
        words=2,
    )
    false_positive = TextDetection(
        timestamp=1.0,
        text="山",
        bbox=TextBBox(x=335, y=27, w=180, h=168),
        confidence=81.0,
        source="rapidocr_onnxruntime",
        region="top",
        words=1,
    )
    vietnamese_target_text = TextDetection(
        timestamp=1.0,
        text="Xin chào",
        bbox=TextBBox(x=160, y=720, w=180, h=50),
        confidence=95.0,
        source="rapidocr_onnxruntime",
        region="subtitle",
        words=2,
    )

    assert should_remove_detection_for_target(body_caption, "vi") is True
    assert should_remove_detection_for_target(body_caption, "vi", remove_watermarks=True) is True
    assert should_remove_detection_for_target(false_positive, "vi") is False
    assert should_remove_detection_for_target(vietnamese_target_text, "vi") is True


def test_detect_all_text_policy_keeps_watermark_text_for_later_lane_filtering():
    watermark = TextDetection(
        timestamp=1.0,
        text="MovieClips40",
        bbox=TextBBox(x=180, y=820, w=220, h=40),
        confidence=95.0,
        source="rapidocr_onnxruntime",
        region="watermark_center",
        words=1,
    )

    assert should_remove_detection_for_target(watermark, "vi") is True
    assert should_remove_detection_for_target(watermark, "vi", remove_watermarks=True) is True


def test_visual_source_overlays_without_text_require_visual_fallback_opt_in():
    title = TextDetection(
        timestamp=1.0,
        text="",
        bbox=TextBBox(x=420, y=240, w=420, h=92),
        confidence=80.0,
        source="visual",
        region="title",
        words=0,
    )
    side_warning = TextDetection(
        timestamp=10.0,
        text="",
        bbox=TextBBox(x=1190, y=160, w=55, h=260),
        confidence=76.0,
        source="visual",
        region="side_overlay",
        words=0,
    )
    watermark = TextDetection(
        timestamp=1.0,
        text="",
        bbox=TextBBox(x=160, y=680, w=240, h=34),
        confidence=80.0,
        source="visual",
        region="watermark_center",
        words=0,
    )

    assert should_remove_detection_for_target(title, "vi") is False
    assert should_remove_detection_for_target(side_warning, "vi") is False
    assert should_remove_detection_for_target(watermark, "vi") is False
    assert (
        should_remove_detection_for_target(
            title, "vi", remove_watermarks=True, allow_visual_fallback=True
        )
        is True
    )
    assert (
        should_remove_detection_for_target(
            side_warning, "vi", remove_watermarks=True, allow_visual_fallback=True
        )
        is True
    )
    assert (
        should_remove_detection_for_target(
            watermark, "vi", remove_watermarks=True, allow_visual_fallback=True
        )
        is True
    )


def test_visual_fallback_safety_rejects_screen_sized_false_positive():
    huge_visual = TextDetection(
        timestamp=1.0,
        text="",
        bbox=TextBBox(x=0, y=36, w=576, h=708),
        confidence=80.0,
        source="visual",
        region="subtitle",
        words=0,
    )
    subtitle_like = TextDetection(
        timestamp=1.0,
        text="",
        bbox=TextBBox(x=80, y=820, w=400, h=58),
        confidence=80.0,
        source="visual",
        region="subtitle",
        words=0,
    )

    assert _is_safe_detection_bbox(huge_visual, canvas_width=576, canvas_height=1024) is False
    assert _is_safe_detection_bbox(subtitle_like, canvas_width=576, canvas_height=1024) is True


def test_detect_all_text_policy_keeps_title_and_side_text_only_when_enabled():
    title = TextDetection(
        timestamp=1.0,
        text="Movie title",
        bbox=TextBBox(x=420, y=240, w=420, h=92),
        confidence=92.0,
        source="rapidocr_onnxruntime",
        region="title",
        words=2,
    )
    side_overlay = TextDetection(
        timestamp=10.0,
        text="Douyin",
        bbox=TextBBox(x=1190, y=160, w=55, h=260),
        confidence=92.0,
        source="rapidocr_onnxruntime",
        region="side_overlay",
        words=1,
    )

    assert should_remove_detection_for_target(title, "vi") is False
    assert should_remove_detection_for_target(side_overlay, "vi") is False
    assert should_remove_detection_for_target(title, "vi", remove_watermarks=True) is True
    assert should_remove_detection_for_target(side_overlay, "vi", remove_watermarks=True) is True


def test_processing_options_normalize_blur_box_to_fast_precise_box():
    options = VideoTextProcessingOptions(remove_mode="blur_box", box_opacity=0.95).normalized()

    assert options.remove_mode == "box"
    assert options.box_opacity == 0.95


def test_processing_options_normalize_full_frame_and_replacement_windows():
    options = VideoTextProcessingOptions(
        scan_every_frame=True,
        ocr_parallelism=16,
        require_replacement=True,
        uncovered_action="skip",
        replacement_windows=[
            {"start_ms": 1000, "end_ms": 2400},
            {"start_time": 2.42, "end_time": 3.0},
            {"start_time": 5.0, "end_time": 4.0},
        ],
    ).normalized()

    assert options.scan_every_frame is True
    assert options.ocr_parallelism == 8
    assert options.require_replacement is True
    assert options.uncovered_action == "skip"
    assert options.replacement_windows == [{"start_time": 1.0, "end_time": 3.0}]


def test_video_text_processing_pipeline_can_defer_text_removal_to_final_render(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=0.0,
        text="old subtitle",
        bbox=TextBBox(x=100, y=300, w=200, h=24),
        confidence=90.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            padding=16,
            min_duration=0.1,
            max_gap=1.0,
            render_removed_video=False,
        ),
    )

    assert result.deferred_removal is True
    assert result.removed_region_count == 1
    assert result.processed_video_path == ""
    assert Path(result.text_region_timeline_json).exists()
    assert Path(result.text_removal_report_json).exists()
    assert not remover.calls


def test_processing_auto_remove_mode_uses_fast_blur_for_many_regions(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detections = [
        TextDetection(
            timestamp=float(index * 2),
            text="old subtitle",
            bbox=TextBBox(x=100, y=300, w=200, h=24),
            confidence=90.0,
            region="bottom",
        )
        for index in range(121)
    ]
    detector = FakeDetector(detections)
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=0.5,
            min_duration=0.1,
            max_gap=0.5,
            remove_mode="auto",
        ),
    )

    assert result.timeline_count >= 120
    assert remover.calls[0][3]["options"].mode == "blur"


def test_video_text_processing_pipeline_requires_replacement_windows(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=1.0,
        text="Chinese subtitle",
        bbox=TextBBox(x=120, y=310, w=240, h=32),
        confidence=92.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    try:
        VideoTextProcessingPipeline(detector=detector, remover=remover).process(
            str(source),
            tmp_path / "work",
            options=VideoTextProcessingOptions(
                min_duration=0.1,
                max_gap=0.5,
                require_replacement=True,
                replacement_windows=[],
            ),
        )
    except RuntimeError as exc:
        assert "kh" in str(exc).lower()
    else:  # pragma: no cover - defensive
        raise AssertionError("missing replacement windows should fail")

    assert not remover.calls
    assert (tmp_path / "work" / "uncovered_text_regions.json").exists()


def test_video_text_processing_pipeline_skips_uncovered_regions_when_requested(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=1.0,
        text="Chinese subtitle",
        bbox=TextBBox(x=120, y=310, w=240, h=32),
        confidence=92.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            min_duration=0.1,
            max_gap=0.5,
            require_replacement=True,
            uncovered_action="skip",
            replacement_windows=[],
        ),
    )

    assert result.skipped is True
    assert result.uncovered_region_count == 1
    assert result.timeline_count == 0
    assert not remover.calls


def test_video_text_processing_pipeline_keeps_regions_with_replacement_overlap(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=1.0,
        text="Chinese subtitle",
        bbox=TextBBox(x=120, y=310, w=240, h=32),
        confidence=92.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            min_duration=0.1,
            max_gap=0.5,
            require_replacement=True,
            replacement_windows=[{"start_time": 0.8, "end_time": 1.6}],
        ),
    )

    assert result.uncovered_region_count == 0
    assert result.timeline_count == 1
    assert remover.calls
    assert detector.calls[0][1]["scan_windows"] == [{"start_time": 0.8, "end_time": 1.6}]


def test_video_text_processing_pipeline_clamps_visual_subtitle_timeline_to_replacement_window(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=1.0,
        text="",
        bbox=TextBBox(x=120, y=310, w=240, h=32),
        confidence=92.0,
        source="visual_frame_text",
        region="subtitle",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=1.0,
            min_duration=0.1,
            max_gap=1.0,
            scan_replacement_windows=True,
            replacement_windows=[{"start_time": 0.8, "end_time": 1.3}],
        ),
    )

    timeline = json.loads(Path(result.text_region_timeline_json).read_text(encoding="utf-8"))
    entry = timeline["timeline"][0]

    assert entry["start_time"] == 0.72
    assert entry["end_time"] == 1.55


def test_video_text_processing_pipeline_keeps_persistent_visual_subtitle_overlay_timeline(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detections = [
        TextDetection(
            timestamp=float(index * 2.0),
            text="",
            bbox=TextBBox(x=120, y=250, w=240, h=32),
            confidence=92.0,
            source="visual_frame_text",
            region="subtitle",
        )
        for index in range(8)
    ]
    detector = FakeDetector(detections)
    remover = FakeRemover()

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            sample_interval=2.0,
            min_duration=0.1,
            max_gap=1.0,
            scan_replacement_windows=True,
            replacement_windows=[
                {"start_time": 0.8, "end_time": 1.3},
                {"start_time": 2.8, "end_time": 3.3},
                {"start_time": 4.8, "end_time": 5.3},
                {"start_time": 6.8, "end_time": 7.3},
                {"start_time": 8.8, "end_time": 9.3},
                {"start_time": 10.8, "end_time": 11.3},
                {"start_time": 12.8, "end_time": 13.3},
                {"start_time": 14.8, "end_time": 15.3},
            ],
        ),
    )

    timeline = json.loads(Path(result.text_region_timeline_json).read_text(encoding="utf-8"))

    assert timeline["timeline"][1]["start_time"] == 1.0
    assert timeline["timeline"][1]["end_time"] == 3.0


def test_video_text_processing_pipeline_prefers_replacement_windows_over_full_frame(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    detection = TextDetection(
        timestamp=1.0,
        text="Chinese subtitle",
        bbox=TextBBox(x=120, y=310, w=240, h=32),
        confidence=92.0,
        region="bottom",
    )
    detector = FakeDetector([detection])
    remover = FakeRemover()
    replacement_windows = [{"start_time": 0.8, "end_time": 1.6}]

    result = VideoTextProcessingPipeline(detector=detector, remover=remover).process(
        str(source),
        tmp_path / "work",
        options=VideoTextProcessingOptions(
            min_duration=0.1,
            max_gap=0.5,
            scan_every_frame=True,
            require_replacement=True,
            replacement_windows=replacement_windows,
        ),
    )

    assert result.options["scan_every_frame"] is False
    assert detector.calls[0][1]["scan_every_frame"] is False
    assert detector.calls[0][1]["scan_windows"] == replacement_windows


def test_timeline_replacement_guard_ignores_watermarks():
    class Entry:
        def __init__(self, region):
            self.region = region
            self.start_time = 1.0
            self.end_time = 2.0

    missing = _timeline_entries_without_replacement(
        [Entry("watermark_right"), Entry("title")],
        [],
    )

    assert [item.region for item in missing] == ["title"]
