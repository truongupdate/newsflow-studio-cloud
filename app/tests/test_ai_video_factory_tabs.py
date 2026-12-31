from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

import app.ui.main_window as main_window_module
from app.core.batch_queue import BatchJob, BatchQueue, JobStatus
from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.media_probe import MediaProbe
from app.core.old_subtitle_cleaner import SubtitleCleanOptions
from app.core.recap_cutter import RecapCutter, TranscriptChunk, recommended_recap_minutes, recommended_segment_count
from app.core.stt_presets import DEFAULT_STT_PRESET, STT_PRESET_CHOICES
from app.core.subtitle import SubtitleDocument, SubtitleLine, SubtitleStyle
from app.core.translator import RewriteMode, SubtitleTranslator
from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.ui.add_subtitle_tab import AddSubtitleTab, OverlaySubtitleTab, _wrap_status_path
from app.ui.editor_tools_tab import EditorToolsTab
from app.ui.import_tab import ImportTab
from app.ui.main_window import (
    MainWindow,
    _auto_retry_sparse_stt_without_vad,
    _auto_should_prefer_ocr_source_document,
    _auto_workflow_stt_device,
    _auto_workflow_stt_service,
    _auto_stt_detected_language_rerun_target,
    _auto_text_blur_max_frames,
    _auto_transcript_cache_meta,
    _auto_translation_fallback_engine_order,
    _auto_translation_issue_indices,
    _build_atempo_filter_chain,
    _build_ocr_fallback_source_document,
    _coerce_local_translation_provider,
    _clip_clean_regions_to_replacement_windows,
    _document_for_output_language,
    _ensure_auto_translation_is_usable,
    _ensure_auto_workflow_has_dialogue,
    _ensure_tts_document_matches_target,
    _filter_subtitle_regions_for_final_render,
    _has_light_opus_to_vi_pair,
    _is_translation_quota_error,
    _latinize_short_cjk_names_for_vietnamese,
    _load_auto_transcript_cache,
    _load_auto_translation_cache,
    _repair_auto_translation,
    _segment_tts_translation_timing_config,
    _should_retry_translation_after_error,
    _should_use_shorts_output_for_auto_source,
    _stt_model_for_language_quality,
    _subtitle_document_from_timed_tts_segments,
    _subtitle_document_from_translated_segments_result,
    _subtitle_replacement_anchor_from_clean_regions,
    _subtitle_replacement_anchor_from_timeline,
    _subtitle_replacement_margin_from_timeline,
    _timed_tts_segments_from_document,
    _translate_document_with_quota_fallback,
    _translation_chunk_attempts,
    _tts_cache_key,
    _tts_chunks_from_document,
    _write_auto_transcript_cache,
    _write_auto_translation_cache,
    _write_transcript_segments_document_json,
)
from app.ui.merger_tab import MergerTab
from app.ui.nghitts_tab import NghiTtsTab
from app.ui.recap_tab import RecapTab
from app.ui.render_tab import RenderTab
from app.ui.settings_tab import SettingsTab
from app.ui.subtitle_style_tab import SubtitleStyleTab
from app.ui.subtitle_tab import SubtitleTab
from app.ui.translate_tab import TranslateTab
from app.ui.trend_tab import TrendTab
from app.ui.tts_tab import TtsTab
from app.ui.video_selector import VideoSelectorWidget
from app.ui.voice_presets import VoicePresetComboBox, split_voice_choice


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _combo_data(combo):
    return [combo.itemData(index) for index in range(combo.count())]


def _combo_texts(combo):
    return [combo.itemText(index) for index in range(combo.count())]


def test_main_window_skips_startup_service_bootstrap_in_offscreen(qapp):
    window = MainWindow()
    try:
        assert window._should_skip_startup_service_bootstrap() is True
        assert window._startup_service_bootstrap_scheduled is False
    finally:
        window.close()
        qapp.processEvents()


def test_run_startup_local_service_bootstrap_starts_nghitts_service(qapp, monkeypatch):
    window = MainWindow()
    try:
        window.config.nghitts_enabled = True
        window.config.nghitts_mode = "service"

        calls = {"nghitts_start": 0}

        class _NghiTtsStub:
            def check_connection(self):
                return {"ok": False, "message": "nghitts down", "ready_for_synthesis": False}

            def start_server(self):
                calls["nghitts_start"] += 1
                return {"message": "NGHI-TTS da chay san."}

            def runtime_hint(self):
                return "missing model"

        monkeypatch.setattr(window, "_build_nghitts_adapter", lambda on_log=None: _NghiTtsStub())

        messages = window._run_startup_local_service_bootstrap()

        assert calls["nghitts_start"] == 1
        assert any("NGHI-TTS" in message for message in messages)
    finally:
        window.close()
        qapp.processEvents()


def test_auto_transcript_cache_roundtrip(tmp_path):
    video = tmp_path / "source.mp4"
    video.write_bytes(b"video-v1")
    cache_path = tmp_path / "transcript_cache.json"
    document = SubtitleDocument([SubtitleLine(1, 0, 1000, "hello")], language="en")
    meta = _auto_transcript_cache_meta(video, model_name="base", language=None, postprocess="balanced")

    _write_auto_transcript_cache(cache_path, meta, document)
    cached = _load_auto_transcript_cache(cache_path, meta)

    assert cached is not None
    assert cached.lines[0].text == "hello"
    assert _load_auto_transcript_cache(cache_path, {**meta, "model": "small"}) is None


def test_auto_transcript_cache_meta_invalidates_legacy_timing_cache(tmp_path):
    video = tmp_path / "source.mp4"
    video.write_bytes(b"video-v1")

    meta = _auto_transcript_cache_meta(video, model_name="small", language=None, postprocess="balanced")

    assert meta["version"] == 2


def test_auto_workflow_rejects_empty_stt_before_translation_or_tts():
    empty = SubtitleDocument([], language="en")

    with pytest.raises(RuntimeError) as excinfo:
        _ensure_auto_workflow_has_dialogue(
            empty,
            require_translation=True,
            require_tts=True,
            duration_seconds=31.4,
        )

    message = str(excinfo.value)
    assert "Không có thoại/phụ đề hợp lệ" in message
    assert "không chạy dịch/TTS" in message


def test_auto_retry_sparse_stt_without_vad_accepts_denser_transcript(tmp_path):
    sparse = SubtitleDocument([], language="en")
    calls: list[dict] = []
    logs: list[str] = []
    checkpoints: list[bool] = []

    class FakeSttService:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def transcribe(self, audio_path: str, **kwargs):
            calls.append({"model": self.model_name, "audio_path": audio_path, **kwargs})
            return SubtitleDocument(
                [SubtitleLine(1, 500, 5200, "Dude, where is my car?")],
                language="en",
            )

    document, used = _auto_retry_sparse_stt_without_vad(
        sparse,
        audio_path=tmp_path / "audio.wav",
        model_name="large-v3-turbo",
        language="en",
        duration_seconds=37.9,
        transcript_segments_json=tmp_path / "segments.json",
        postprocess="balanced",
        on_log=logs.append,
        checkpoint=lambda: checkpoints.append(True),
        cancel_event=None,
        pause_event=None,
        on_progress=None,
        service_factory=FakeSttService,
    )

    assert used is True
    assert document.lines[0].text == "Dude, where is my car?"
    assert calls[0]["vad_filter"] is False
    assert calls[0]["language"] == "en"
    assert checkpoints == [True]
    assert any("khong dung VAD" in line for line in logs)


def test_auto_workflow_stt_defaults_to_cpu_for_full_workflow(monkeypatch):
    monkeypatch.delenv("AI_VIDEO_FACTORY_AUTO_STT_DEVICE", raising=False)
    config = SimpleNamespace(stt_device="")

    assert _auto_workflow_stt_device(config) == "cpu"

    service = _auto_workflow_stt_service("small", config)

    assert service.device == "cpu"

def test_auto_workflow_stt_device_can_be_overridden(monkeypatch):
    monkeypatch.delenv("AI_VIDEO_FACTORY_AUTO_STT_DEVICE", raising=False)

    assert _auto_workflow_stt_device(SimpleNamespace(stt_device="auto")) == "auto"

    monkeypatch.setenv("AI_VIDEO_FACTORY_AUTO_STT_DEVICE", "cuda")

    assert _auto_workflow_stt_device(SimpleNamespace(stt_device="cpu")) == "cuda"

def test_auto_retry_sparse_stt_without_vad_defaults_to_cpu_service(monkeypatch, tmp_path):
    calls: list[tuple[str, str]] = []

    class FakeSttService:
        def __init__(self, model_name: str, device: str = "auto"):
            calls.append((model_name, device))

        def transcribe(self, audio_path: str, **kwargs):
            del audio_path, kwargs
            return SubtitleDocument(
                [SubtitleLine(1, 0, 4200, "This line is now dense enough")],
                language="en",
            )

    monkeypatch.setattr(main_window_module, "SpeechToTextService", FakeSttService)

    document, used = _auto_retry_sparse_stt_without_vad(
        SubtitleDocument([], language="en"),
        audio_path=tmp_path / "audio.wav",
        model_name="small",
        language="en",
        duration_seconds=30.0,
        transcript_segments_json=tmp_path / "segments.json",
        postprocess="balanced",
        on_log=None,
        checkpoint=None,
        cancel_event=None,
        pause_event=None,
        on_progress=None,
    )

    assert used is True
    assert document.lines[0].text == "This line is now dense enough"
    assert calls == [("small", "cpu")]

def test_build_ocr_fallback_source_document_dedupes_and_clamps_segments():
    detections = [
        SimpleNamespace(text="图", timestamp=0.4, region="subtitle"),
        SimpleNamespace(text="第一句", timestamp=1.0, region="subtitle"),
        SimpleNamespace(text="第一句", timestamp=1.2, region="bottom"),
        SimpleNamespace(text="第二句", timestamp=2.6, region="subtitle"),
        SimpleNamespace(text="", timestamp=2.9, region="subtitle"),
        SimpleNamespace(text="ignored", timestamp=3.1, region="watermark_right"),
    ]

    document = _build_ocr_fallback_source_document(detections, duration_seconds=3.0, language="zh")

    assert document.language == "zh"
    assert [line.text for line in document.lines] == ["第一句", "第二句"]
    assert document.lines[0].start_ms == 650
    assert document.lines[0].end_ms == 2600
    assert document.lines[1].end_ms == 3000


def test_auto_should_prefer_ocr_source_when_stt_is_sparse_and_visual_text_is_dense():
    stt_document = SubtitleDocument(
        [
            SubtitleLine(1, 23250, 24070, "Just fight with the"),
            SubtitleLine(2, 25970, 26590, "past grinded"),
            SubtitleLine(3, 33960, 36140, "latter half while singing on a backyard fan."),
            SubtitleLine(4, 46300, 47720, "Team role are coming up, but"),
            SubtitleLine(5, 70410, 71570, "some people won't."),
            SubtitleLine(6, 73840, 74720, "Just a minute."),
        ],
        language="en",
    )
    ocr_document = SubtitleDocument(
        [
            SubtitleLine(1, 17620, 20270, "We will never be apart."),
            SubtitleLine(2, 21620, 24270, "I promise."),
            SubtitleLine(3, 24620, 27270, "You are my friend."),
            SubtitleLine(4, 27620, 30270, "Do not cry."),
            SubtitleLine(5, 30620, 33270, "I am still here."),
            SubtitleLine(6, 33620, 36270, "Keep going."),
            SubtitleLine(7, 37620, 40270, "Remember me."),
            SubtitleLine(8, 43620, 46270, "Goodbye."),
            SubtitleLine(9, 46620, 49270, "Thank you."),
            SubtitleLine(10, 69620, 72270, "See you again."),
        ],
        language="en",
    )

    assert _auto_should_prefer_ocr_source_document(
        stt_document,
        ocr_document,
        duration_seconds=75.0,
        hard_text_detection={"likely_hardcoded_text": True, "bottom_detection_count": 14},
    )


def test_auto_should_prefer_ocr_source_when_stt_is_dense_but_text_quality_is_much_worse():
    stt_document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 900, "Your daddy was a cop"),
            SubtitleLine(2, 950, 1450, "Not a cop"),
            SubtitleLine(3, 1600, 3650, "My daddy say five crackheads from a burning building by himself"),
            SubtitleLine(4, 3800, 5700, "My daddy caught a bullet with his bare hands"),
            SubtitleLine(5, 5850, 7600, "Wherever they hear you from and all up that great wall too"),
            SubtitleLine(6, 7750, 9300, "Do not talk about my daddy"),
        ],
        language="en",
    )
    ocr_document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1500, "Your daddy was a cop?"),
            SubtitleLine(2, 1600, 2600, "Not a cop."),
            SubtitleLine(3, 2700, 5200, "My daddy saved five crackheads from a burning building by himself."),
            SubtitleLine(4, 5300, 7100, "My daddy caught a bullet with his bare hands."),
            SubtitleLine(5, 7200, 9300, "Wherever they hear you from and all up that great wall too."),
            SubtitleLine(6, 9400, 10800, "Don't talk about my daddy."),
            SubtitleLine(7, 10900, 12400, "Don't talk about my daddy."),
        ],
        language="en",
    )

    assert _auto_should_prefer_ocr_source_document(
        stt_document,
        ocr_document,
        duration_seconds=31.4,
        hard_text_detection={"likely_hardcoded_text": True, "bottom_detection_count": 10},
    )


def test_write_transcript_segments_document_json_exports_source_lines(tmp_path):
    output = tmp_path / "transcript_segments.json"
    document = SubtitleDocument(
        [
            SubtitleLine(1, 650, 2600, "第一句"),
            SubtitleLine(2, 2250, 3000, "第二句"),
        ],
        language="zh",
    )

    _write_transcript_segments_document_json(document, output, source="ocr_fallback")
    payload = json.loads(output.read_text(encoding="utf-8"))

    assert payload["language"] == "zh"
    assert payload["source"] == "ocr_fallback"
    assert [item["original_text"] for item in payload["segments"]] == ["第一句", "第二句"]
    assert payload["segments"][0]["start_time"] == 0.65
    assert payload["segments"][1]["end_time"] == 3.0


def test_segment_tts_translation_timing_config_relaxes_budget_for_natural_voice():
    config = _segment_tts_translation_timing_config(
        target_language="Tiếng Việt",
        rate="+12%",
        max_speed=1.35,
    )

    assert config.target_language == "Tiếng Việt"
    assert config.chars_per_second > 14.0
    assert config.words_per_second > 2.7
    assert config.max_speech_duration_ratio > 1.05
    assert config.manual_review_ratio > 1.25


def test_auto_workflow_empty_dialogue_error_uses_actionable_hint():
    logs: list[str] = []
    busy_messages: list[str] = []
    error_logs: list[tuple] = []

    window = SimpleNamespace(
        _release_worker=lambda _worker: None,
        _subtitle_render_running=True,
        overlay_subtitle_tab=SimpleNamespace(set_busy=lambda _busy, message="": busy_messages.append(message)),
        auto_workflow_tab=SimpleNamespace(set_busy=lambda _busy, message="": busy_messages.append(message)),
        log_panel=SimpleNamespace(set_progress=lambda *_args, **_kwargs: None),
        logger=SimpleNamespace(
            error=lambda *args, **kwargs: error_logs.append((args, kwargs)), info=lambda *_args, **_kwargs: None
        ),
        log=lambda message: logs.append(message),
    )

    MainWindow._on_subtitle_render_error(
        window,
        "Không có thoại/phụ đề hợp lệ sau STT/OCR; không chạy dịch/TTS để tránh tạo video rỗng.",
        "trace",
        object(),
    )

    assert any("import SRT" in message for message in logs)
    assert not any("NVENC" in message or "kiểm tra video" in message or "kiem tra video" in message for message in logs)
    assert error_logs == []


def test_auto_workflow_localization_gate_error_uses_quality_hint():
    logs: list[str] = []
    busy_messages: list[str] = []
    error_logs: list[tuple] = []

    window = SimpleNamespace(
        _release_worker=lambda _worker: None,
        _subtitle_render_running=True,
        overlay_subtitle_tab=SimpleNamespace(set_busy=lambda _busy, message="": busy_messages.append(message)),
        auto_workflow_tab=SimpleNamespace(set_busy=lambda _busy, message="": busy_messages.append(message)),
        log_panel=SimpleNamespace(set_progress=lambda *_args, **_kwargs: None),
        logger=SimpleNamespace(
            error=lambda *args, **kwargs: error_logs.append((args, kwargs)), info=lambda *_args, **_kwargs: None
        ),
        log=lambda message: logs.append(message),
    )

    MainWindow._on_subtitle_render_error(
        window,
        "Pre-render localization gate REJECT: translation: Segments failed translation: seg_0003.",
        "trace",
        object(),
    )

    assert any("localization" in message.casefold() for message in logs)
    assert any("trước render" in message or "truoc render" in message for message in logs)
    assert not any("NVENC" in message or "kiểm tra video" in message or "kiem tra video" in message for message in logs)
    assert any("bản dịch" in message or "ban dich" in message for message in busy_messages)
    assert error_logs == []


def test_subtitle_replacement_margin_places_new_subtitle_above_old_text(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "bbox_union": {"x": 1212, "y": 478, "w": 170, "h": 98}},
            {"region": "subtitle", "bbox_union": {"x": 518, "y": 518, "w": 358, "h": 58}}
          ]
        }
        """,
        encoding="utf-8",
    )

    assert _subtitle_replacement_margin_from_timeline(str(timeline), 1382, 576) == 81


def test_subtitle_replacement_anchor_uses_old_text_position(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "start_time": 0.0, "end_time": 2.0, "bbox_union": {"x": 64, "y": 318, "w": 352, "h": 58}},
            {"region": "watermark_right", "start_time": 0.0, "end_time": 8.0, "bbox_union": {"x": 360, "y": 710, "w": 90, "h": 90}}
          ]
        }
        """,
        encoding="utf-8",
    )

    assert _subtitle_replacement_anchor_from_timeline(str(timeline), 480, 852) == {"x": 240, "y": 347}


def test_auto_replacement_style_overlays_centered_quote_text_lane(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "start_time": 5.12, "end_time": 8.12, "bbox_union": {"x": 261, "y": 609, "w": 199, "h": 74}}
          ]
        }
        """,
        encoding="utf-8",
    )

    style = MainWindow._subtitle_style_for_replacement_region(
        object(),
        SubtitleStyle(position="bottom", margin_vertical=86),
        str(timeline),
        720,
        1280,
    )

    assert style.position == "custom"
    assert style.custom_x == 360
    assert style.custom_y == 646
    assert style.custom_y < int(1280 * 0.62)


def test_auto_replacement_style_overlays_low_hardsub_lane_after_blur(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "start_time": 1.97, "end_time": 4.27, "bbox": {"x": 69, "y": 924, "w": 575, "h": 72}},
            {"region": "subtitle", "start_time": 30.97, "end_time": 33.27, "bbox": {"x": 97, "y": 925, "w": 498, "h": 110}},
            {"region": "subtitle", "start_time": 57.97, "end_time": 60.27, "bbox": {"x": 92, "y": 925, "w": 525, "h": 110}}
          ]
        }
        """,
        encoding="utf-8",
    )

    style = MainWindow._subtitle_style_for_replacement_region(
        object(),
        SubtitleStyle(position="bottom", margin_vertical=86),
        str(timeline),
        720,
        1280,
    )

    assert style.position == "custom"
    assert abs(style.custom_x - 360) <= 10
    assert 950 <= style.custom_y <= 990

def test_auto_replacement_style_overlays_detected_576p_subtitle_lane(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "start_time": 0.10, "end_time": 1.59, "bbox": {"x": 151, "y": 786, "w": 276, "h": 40}},
            {"region": "subtitle", "start_time": 2.38, "end_time": 3.73, "bbox": {"x": 210, "y": 786, "w": 158, "h": 40}},
            {"region": "subtitle", "start_time": 4.17, "end_time": 6.30, "bbox": {"x": 173, "y": 767, "w": 223, "h": 51}},
            {"region": "watermark_center", "start_time": 4.00, "end_time": 6.30, "bbox": {"x": 122, "y": 802, "w": 331, "h": 80}},
            {"region": "watermark_right", "start_time": 4.00, "end_time": 6.30, "bbox": {"x": 314, "y": 802, "w": 139, "h": 80}}
          ]
        }
        """,
        encoding="utf-8",
    )

    style = MainWindow._subtitle_style_for_replacement_region(
        object(),
        SubtitleStyle(position="bottom", margin_vertical=86),
        str(timeline),
        576,
        1024,
    )

    assert style.position == "custom"
    assert abs(style.custom_x - 288) <= 2
    assert 785 <= style.custom_y <= 815

    window = MainWindow.__new__(MainWindow)
    window._source_video_canvas_size = lambda _path: (576, 1024)
    regions = MainWindow._timeline_clean_regions_for_final_render(
        window,
        str(timeline),
        Path("source.mp4"),
        padding=22,
        blur_strength=30,
        mode="auto",
        box_opacity=98.0,
    )

    assert regions
    assert min(region.width for region in regions) >= int(576 * 0.70)
    matching = [region for region in regions if region.start_time <= 4.25 and region.end_time >= 6.0]
    assert matching
    assert max(region.y + region.height for region in matching) >= 900


def test_auto_replacement_style_recenters_left_subtitle_lane_for_ass_safe_area(tmp_path):
    timeline = tmp_path / "timeline.json"
    timeline.write_text(
        """
        {
          "timeline": [
            {"region": "subtitle", "start_time": 0.12, "end_time": 4.12, "bbox": {"x": 36, "y": 751, "w": 309, "h": 94}},
            {"region": "subtitle", "start_time": 3.12, "end_time": 7.12, "bbox": {"x": 36, "y": 731, "w": 314, "h": 98}},
            {"region": "subtitle", "start_time": 6.12, "end_time": 10.12, "bbox": {"x": 36, "y": 738, "w": 304, "h": 109}}
          ]
        }
        """,
        encoding="utf-8",
    )

    style = MainWindow._subtitle_style_for_replacement_region(
        object(),
        SubtitleStyle(position="bottom", margin_vertical=86),
        str(timeline),
        720,
        1280,
    )

    assert style.position == "custom"
    assert style.custom_x >= 320
    assert style.custom_x <= 400
    assert 760 <= style.custom_y <= 820


def test_subtitle_replacement_anchor_from_clean_regions_prefers_old_subtitle_lane():
    regions = [
        SubtitleCleanOptions(x=28, y=662, width=521, height=89, start_time=1.91, end_time=3.53),
        SubtitleCleanOptions(x=59, y=662, width=467, height=64, start_time=3.89, end_time=5.83),
        SubtitleCleanOptions(x=113, y=866, width=261, height=94, start_time=15.39, end_time=16.55),
    ]

    anchor = _subtitle_replacement_anchor_from_clean_regions(regions, 576, 1024)

    assert anchor is not None
    assert abs(anchor["x"] - 288) <= 8
    assert 690 <= anchor["y"] <= 710


def test_subtitle_replacement_anchor_clusters_lane_before_choosing_position():
    noise_regions = [
        SubtitleCleanOptions(x=125 + index * 3, y=575 + index * 2, width=320, height=86, start_time=index * 2.0, end_time=index * 2.0 + 5.0)
        for index in range(6)
    ]
    subtitle_regions = [
        SubtitleCleanOptions(x=28, y=662, width=521, height=89, start_time=1.91, end_time=3.53),
        SubtitleCleanOptions(x=59, y=662, width=467, height=64, start_time=3.89, end_time=5.83),
        SubtitleCleanOptions(x=46, y=661, width=481, height=69, start_time=14.14, end_time=17.37),
    ]

    anchor = _subtitle_replacement_anchor_from_clean_regions(noise_regions + subtitle_regions, 576, 1024)

    assert anchor is not None
    assert abs(anchor["x"] - 288) <= 10
    assert 690 <= anchor["y"] <= 710


def test_output_ocr_verification_treats_expected_vietnamese_ascii_as_target(monkeypatch, tmp_path):
    ass_path = tmp_path / "target.ass"
    ass_path.write_text(
        "\n".join(
            [
                "[Script Info]",
                "ScriptType: v4.00+",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
                "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,Doi khi toi thay nhu ai lam cung toi cung",
            ]
        ),
        encoding="utf-8",
    )

    class FakeDetector:
        def __init__(self, *args, **kwargs):
            pass

        def detect_video_text(self, *args, **kwargs):
            return SimpleNamespace(
                engine="fake",
                detections=[
                    SimpleNamespace(
                        timestamp=0.5,
                        region="subtitle",
                        text="Doi khi toi thay nhu ai lam cung toi cung",
                    )
                ],
            )

    monkeypatch.setattr(main_window_module, "OCRTextDetector", FakeDetector)
    window = MainWindow.__new__(MainWindow)
    window.config = SimpleNamespace(ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    window.media_probe = SimpleNamespace(probe=lambda _path: SimpleNamespace(duration=10.0, width=720, height=1280))

    result = MainWindow._verify_output_video_subtitle_quality(
        window,
        output_video="rendered.mp4",
        target_language="vi",
        subtitle_ass_path=str(ass_path),
    )

    assert result["target_subtitle_visible"] is True
    assert result["english_subtitle_remaining"] is False
    assert result["samples"][0]["target_visible"] is True
    assert result["samples"][0]["english_remaining"] is False


def test_auto_eval_report_preserves_nonzero_score_for_threshold_failure(monkeypatch, tmp_path):
    """A threshold failure should keep the real score, not collapse it to zero."""
    ass_path = tmp_path / "target.ass"
    ass_path.write_text(
        "\n".join(
            [
                "[Script Info]",
                "ScriptType: v4.00+",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
                "Dialogue: 0,0:00:06.68,0:00:09.44,Default,,0,0,0,,Co chu anh ay dang noi chuyen voi toi ma.",
            ]
        ),
        encoding="utf-8",
    )
    output_video = tmp_path / "render.mp4"
    output_video.write_bytes(b"mp4")

    monkeypatch.setattr(main_window_module, "_score_original_text_removed", lambda *args: 91.0)
    monkeypatch.setattr(main_window_module, "_score_translation_quality", lambda *args: 92.0)
    monkeypatch.setattr(main_window_module, "_score_subtitle_readability", lambda *args: 51.0)
    monkeypatch.setattr(main_window_module, "_score_subtitle_overlap", lambda *args: 65.0)
    monkeypatch.setattr(main_window_module, "_score_audio_sync", lambda *args: 98.0)
    monkeypatch.setattr(
        main_window_module,
        "_write_auto_localization_decision",
        lambda **kwargs: {"final_decision": "final", "path": str(tmp_path / "decision.json")},
    )
    monkeypatch.setattr(
        MainWindow,
        "_verify_output_video_subtitle_quality",
        lambda self, **kwargs: {
            "target_subtitle_visible": False,
            "english_subtitle_remaining": False,
            "subtitle_overlap_detected": False,
            "bad_blur_alignment": False,
            "detected_video_text_language": "unknown",
            "samples": [],
        },
    )
    window = MainWindow.__new__(MainWindow)
    window.media_probe = SimpleNamespace(
        probe=lambda _path: SimpleNamespace(duration=24.774, resolution="1080x1920")
    )

    report = MainWindow._write_auto_eval_report(
        window,
        source_video=str(tmp_path / "source.mp4"),
        output_video=str(output_video),
        translated_document=SubtitleDocument([SubtitleLine(1, 6680, 9440, "source")], language="zh"),
        output_document=SubtitleDocument(
            [SubtitleLine(1, 6680, 9440, "Co chu anh ay dang noi chuyen voi toi ma.")],
            language="vi",
        ),
        subtitle_style=SubtitleStyle(),
        text_result={"timeline_count": 1},
        mask_plan=SimpleNamespace(found_regions=True),
        ass_path=str(ass_path),
        require_tts=False,
    )

    evaluation = json.loads(output_video.with_name("render_evaluation.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAILED"
    assert report["total_score"] == 80.3
    assert report["quality_score"] == 80.3
    assert evaluation["quality_score"] == 80.3
    assert evaluation["heuristic_quality_score"] == 80.3
    assert evaluation["target_subtitle_burned"] is True


def test_timeline_clean_regions_for_final_render_keeps_all_safe_detected_text_regions(tmp_path):
    timeline = tmp_path / "timeline.json"
    entries = []
    index = 1
    for row in range(5):
        for col in range(4):
            x = 40 + col * 250
            y = 180 + row * 260
            entries.append(
                {
                    "id": f"region_{index}",
                    "start_time": float(index),
                    "end_time": float(index) + 1.2,
                    "bbox": {"x": x, "y": y, "w": 120, "h": 34},
                    "confidence": 92,
                }
            )
            index += 1
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")

    window = MainWindow.__new__(MainWindow)
    window._source_video_canvas_size = lambda _path: (1080, 1920)

    regions = MainWindow._timeline_clean_regions_for_final_render(
        window,
        str(timeline),
        Path("source.mp4"),
        padding=22,
        blur_strength=34,
    )

    assert len(regions) == 20
    assert all(region.blur_enabled for region in regions)
    assert not any(region.box_enabled for region in regions)
    assert all(region.blur_strength == 34 for region in regions)
    assert min(region.width for region in regions) >= 150
    assert min(region.height for region in regions) >= 68


def test_timeline_clean_regions_for_final_render_keeps_dense_subtitle_lane_without_early_compaction(tmp_path):
    timeline = tmp_path / "dense_timeline.json"
    entries = []
    for index in range(50):
        entries.append(
            {
                "id": f"region_{index + 1:04d}",
                "region": "subtitle",
                "start_time": float(index) * 0.55,
                "end_time": float(index) * 0.55 + 0.42,
                "bbox": {"x": 210 + (index % 3) * 18, "y": 1236 + (index % 2) * 14, "w": 468, "h": 88},
                "confidence": 95,
                "text": "",
            }
        )
    timeline.write_text(json.dumps({"timeline": entries}), encoding="utf-8")

    window = MainWindow.__new__(MainWindow)
    window._source_video_canvas_size = lambda _path: (1080, 1920)

    regions = MainWindow._timeline_clean_regions_for_final_render(
        window,
        str(timeline),
        Path("source.mp4"),
        padding=22,
        blur_strength=34,
    )

    assert len(regions) == 50
    assert all(region.blur_enabled for region in regions)
    assert all(region.width >= 468 for region in regions)


def test_clip_clean_regions_to_replacement_windows_assigns_timing_to_fallback_regions():
    regions = [
        SubtitleCleanOptions(x=220, y=1240, width=520, height=110, blur_enabled=True, blur_strength=28)
    ]
    windows = [
        {"start_time": 1.0, "end_time": 2.0},
        {"start_time": 5.5, "end_time": 6.0},
    ]

    clipped = _clip_clean_regions_to_replacement_windows(regions, windows)

    assert [(region.start_time, region.end_time) for region in clipped] == [(1.0, 2.0), (5.5, 6.0)]
    assert all(region.x == 220 and region.y == 1240 for region in clipped)
    assert all(region.width == 520 and region.height == 110 for region in clipped)


def test_clip_clean_regions_to_replacement_windows_drops_untimed_regions_without_subtitle_windows():
    clipped = _clip_clean_regions_to_replacement_windows(
        [SubtitleCleanOptions(x=220, y=1240, width=520, height=110, blur_enabled=True)],
        [],
    )

    assert clipped == []


def test_clip_clean_regions_to_replacement_windows_intersects_timed_regions():
    clipped = _clip_clean_regions_to_replacement_windows(
        [
            SubtitleCleanOptions(
                x=220,
                y=1240,
                width=520,
                height=110,
                blur_enabled=True,
                start_time=0.0,
                end_time=10.0,
            )
        ],
        [
            {"start_time": 1.0, "end_time": 2.0},
            {"start_time": 5.0, "end_time": 6.0},
        ],
    )

    assert [(region.start_time, region.end_time) for region in clipped] == [(1.0, 2.0), (5.0, 6.0)]


def test_auto_text_blur_max_frames_uses_smaller_fast_visual_budget():
    assert _auto_text_blur_max_frames(6, preview=False, scan_every_frame=False) == 24
    assert _auto_text_blur_max_frames(6, preview=True, scan_every_frame=False) == 6
    assert _auto_text_blur_max_frames(6, preview=False, scan_every_frame=True) == 0


def test_auto_stt_avoids_light_models_for_chinese():
    assert _stt_model_for_language_quality("base", "zh") == "medium"
    assert _stt_model_for_language_quality("small", "zh") == "medium"
    assert _stt_model_for_language_quality("small", "zh", workflow_profile="fast") == "small"
    assert _stt_model_for_language_quality("small", "zh", workflow_profile="stable") == "small"
    assert _stt_model_for_language_quality("auto_optimized", "zh", workflow_profile="balanced") == "large-v3"
    assert _stt_model_for_language_quality("auto_optimized", "zh", workflow_profile="fast") == "large-v3-turbo"
    assert _stt_model_for_language_quality("large-v3", "zh", workflow_profile="fast") == "large-v3"
    assert _stt_model_for_language_quality("tiny", "ja") == "tiny"
    assert _stt_model_for_language_quality("base", "en") == "base"
    assert _stt_model_for_language_quality("medium", "zh") == "medium"
    assert _stt_model_for_language_quality(DEFAULT_STT_PRESET, "zh", workflow_profile="fast") == DEFAULT_STT_PRESET


def test_auto_stt_respects_explicit_model_selection_for_non_chinese():
    assert _stt_model_for_language_quality("large-v3-turbo", "en", workflow_profile="fast") == "large-v3-turbo"
    assert _stt_model_for_language_quality("large-v3", "en", workflow_profile="fast") == "large-v3"
    assert _stt_model_for_language_quality("medium", "en", workflow_profile="balanced") == "medium"


def test_auto_stt_respects_selected_model_when_source_language_is_unknown():
    assert (
        _stt_model_for_language_quality(DEFAULT_STT_PRESET, None, workflow_profile="balanced", duration_seconds=20)
        == DEFAULT_STT_PRESET
    )
    assert (
        _stt_model_for_language_quality(DEFAULT_STT_PRESET, "", workflow_profile="balanced", duration_seconds=240)
        == DEFAULT_STT_PRESET
    )
    assert _stt_model_for_language_quality("large-v3", "auto", workflow_profile="fast", duration_seconds=20) == "large-v3"


def test_final_render_filter_rejects_empty_visual_false_positive_regions():
    def region(x: int, y: int, w: int, h: int, start: float = 1.0, end: float = 2.0):
        return SimpleNamespace(
            start_time=start,
            end_time=end,
            bbox=SimpleNamespace(x=x, y=y, w=w, h=h),
            text="",
            region="body",
        )

    wall_text = region(0, 730, 469, 171)
    shoe_like = region(582, 1705, 366, 182)
    low_floor_like = region(398, 1479, 239, 143)
    old_subtitle = region(184, 1254, 626, 110)

    filtered = _filter_subtitle_regions_for_final_render(
        [wall_text, shoe_like, low_floor_like, old_subtitle],
        canvas_width=1080,
        canvas_height=1920,
        max_regions=24,
    )

    assert old_subtitle in filtered
    assert wall_text not in filtered
    assert shoe_like not in filtered
    assert low_floor_like not in filtered


def test_auto_stt_skips_redundant_second_pass_when_large_model_detects_chinese():
    document = SubtitleDocument([SubtitleLine(1, 0, 1000, "你好")], language="zh")

    assert (
        _auto_stt_detected_language_rerun_target(
            "large-v3-turbo",
            document,
            requested_language=None,
            workflow_profile="fast",
            duration_seconds=180.0,
        )
        is None
    )
    assert _auto_stt_detected_language_rerun_target(
        "base",
        document,
        requested_language=None,
        workflow_profile="balanced",
        duration_seconds=180.0,
    ) == ("medium", "zh")
    assert (
        _auto_stt_detected_language_rerun_target(
            "large-v3-turbo",
            document,
            requested_language="zh",
            workflow_profile="fast",
            duration_seconds=180.0,
        )
        is None
    )


def test_auto_stt_fast_profile_skips_second_pass_when_small_model_detects_chinese():
    document = SubtitleDocument([SubtitleLine(1, 0, 1000, "zh text")], language="zh")

    assert _auto_stt_detected_language_rerun_target(
        "small",
        document,
        requested_language=None,
        workflow_profile="fast",
        duration_seconds=53.0,
    ) is None


def test_main_window_preserves_selected_batch_parallel_count(monkeypatch, tmp_path: Path):
    captured: dict[str, object] = {}

    class FakeSignal:
        def connect(self, _callback):
            return None

        def emit(self, *_args, **_kwargs):
            return None

    class FakeWorker:
        def __init__(self, fn):
            self.fn = fn
            self.signals = SimpleNamespace(
                status=FakeSignal(),
                log=FakeSignal(),
                finished=FakeSignal(),
                error=FakeSignal(),
            )

    class FakeRunner:
        def __init__(self, _config):
            return None

        def run(self, options, *, on_event=None, on_log=None):
            captured["max_parallel_videos"] = options.max_parallel_videos
            return {"ok": True}

    class FakeThreadPool:
        def start(self, worker):
            worker.fn()

    video = tmp_path / "input.mp4"
    video.write_bytes(b"video")

    monkeypatch.setattr(main_window_module, "BatchAutoRunner", FakeRunner)
    monkeypatch.setattr(main_window_module, "FunctionWorker", FakeWorker)

    window = MainWindow.__new__(MainWindow)
    window._batch_auto_running = False
    window._active_workers = []
    window._subtitle_render_running = False
    window._stt_running = False
    window._translation_running = False
    window._tts_running = False
    window.config = SimpleNamespace(output_dir=str(tmp_path / "out"))
    window.auto_workflow_tab = SimpleNamespace(options_payload=lambda: {}, batch_auto_panel=None)
    window.save_tab_configuration = lambda *_args, **_kwargs: None
    window._register_worker = lambda _worker: None
    window.log = lambda _message: None
    window.thread_pool = FakeThreadPool()
    window._on_batch_auto_finished = lambda *_args, **_kwargs: None

    window.run_batch_auto_workflow(
        {
            "input_videos": [str(video)],
            "input_folder": str(tmp_path),
            "output_folder": str(tmp_path / "batch_out"),
            "max_parallel_videos": 3,
        }
    )

    assert captured["max_parallel_videos"] == 3


def test_main_window_allows_multithread_nghitts_tts():
    class FakeProvider:
        preferred_provider = "nghitts"
        provider_parallelism_limit = 6

        def resolve_first_available(self, _voice):
            return {"provider_id": "nghitts", "voice": "calmwoman3688"}

    window = MainWindow.__new__(MainWindow)
    logs: list[str] = []

    workers = MainWindow._effective_tts_parallel_workers(
        window,
        FakeProvider(),
        "nghitts:calmwoman3688",
        10,
        31,
        on_log=logs.append,
    )

    assert workers == 6
    assert any("NGHI-TTS" in line for line in logs)


def test_main_window_caps_edge_fallback_parallelism():
    class FakeProvider:
        preferred_provider = "nghitts"
        provider_parallelism_limit = 6

        def resolve_first_available(self, _voice):
            return {"provider_id": "edge", "voice": "vi-VN-NamMinhNeural"}

    window = MainWindow.__new__(MainWindow)
    logs: list[str] = []

    workers = MainWindow._effective_tts_parallel_workers(
        window,
        FakeProvider(),
        "nghitts:calmwoman3688",
        10,
        31,
        on_log=logs.append,
    )

    assert workers == 3
    assert any("Edge online" in line for line in logs)


def test_main_window_reduces_edge_parallelism_for_long_batches():
    class FakeProvider:
        preferred_provider = "nghitts"
        provider_parallelism_limit = 6

        def resolve_first_available(self, _voice):
            return {"provider_id": "edge", "voice": "vi-VN-NamMinhNeural"}

    window = MainWindow.__new__(MainWindow)
    logs: list[str] = []

    workers = MainWindow._effective_tts_parallel_workers(
        window,
        FakeProvider(),
        "nghitts:calmwoman3688",
        10,
        106,
        on_log=logs.append,
    )

    assert workers == 1
    assert any("1 luong" in line for line in logs)


def test_auto_shorts_output_for_douyin_source_when_aspect_kept():
    source = Path(r"C:\videos\douyin\SnapVideoTools-1777871761501.mp4")

    assert _should_use_shorts_output_for_auto_source(
        source,
        {"aspect_ratio": "keep", "target_width": 0, "target_height": 0, "auto_shorts_output": True},
    )
    assert not _should_use_shorts_output_for_auto_source(
        source, {"aspect_ratio": "keep", "target_width": 0, "target_height": 0}
    )
    assert not _should_use_shorts_output_for_auto_source(
        source,
        {"aspect_ratio": "16:9", "target_width": 1920, "target_height": 1080, "auto_shorts_output": True},
    )
    assert not _should_use_shorts_output_for_auto_source(Path(r"C:\videos\movie.mp4"), {"aspect_ratio": "keep"})


def test_import_tab_emits_current_source(qapp):
    tab = ImportTab(MediaProbe(), "outputs")
    selected: list[str] = []
    source = r"C:\videos\movie.mp4"

    tab.source_selected.connect(selected.append)
    tab.add_source(source)
    qapp.processEvents()

    assert tab.current_source() == source
    assert selected[-1] == source


def test_import_tab_skips_duplicate_sources(qapp):
    tab = ImportTab(MediaProbe(), "outputs")
    source = r"C:\videos\movie.mp4"

    assert tab.add_source(source) is True
    # Adding the same source again is ignored (no duplicate row / batch job).
    assert tab.add_source(source) is False
    assert tab.add_source("  " + source + "  ") is False  # whitespace-normalised
    qapp.processEvents()

    assert tab.table.rowCount() == 1
    assert len(tab.build_workflow_jobs()) == 1


def test_import_tab_url_list_counts_unique_only(qapp):
    tab = ImportTab(MediaProbe(), "outputs")
    tab.urls_input.setPlainText(
        "\n".join(
            [
                "https://example.com/a",
                "https://example.com/a",  # duplicate
                "https://example.com/b",
                "",  # blank line ignored
            ]
        )
    )

    tab.add_url_list()
    qapp.processEvents()

    assert tab.table.rowCount() == 2
    assert {job.input_path for job in tab.build_workflow_jobs()} == {
        "https://example.com/a",
        "https://example.com/b",
    }


def test_import_tab_builds_jobs_from_import_list(qapp):
    tab = ImportTab(MediaProbe(), "outputs")
    local_source = r"C:\videos\movie.mp4"
    url_source = "https://www.youtube.com/watch?v=abc123"

    tab.add_source(local_source)
    tab.add_source(url_source)
    tab.set_workflow_mode("srt_translate_tts")
    qapp.processEvents()

    jobs = tab.build_workflow_jobs()

    assert [job.input_path for job in jobs] == [local_source, url_source]
    assert all(job.workflow_type == "srt_translate_tts" for job in jobs)
    assert [job.input_type for job in jobs] == ["video", "url"]
    assert all(job.settings["output_dir"] == "outputs" for job in jobs)
    assert all(job.job_id.startswith("import_") for job in jobs)
    # mỗi job phải có job_id riêng để không đè nhau trong queue
    assert len({job.job_id for job in jobs}) == len(jobs)


def test_import_tab_workflow_button_pushes_jobs_into_batch_queue(qapp, tmp_path):
    database = AppDatabase(tmp_path / "import_queue.sqlite")
    queue = BatchQueue(database)
    tab = ImportTab(MediaProbe(), str(tmp_path / "outputs"), batch_queue=queue)
    emitted: list[list[BatchJob]] = []
    tab.workflow_requested.connect(emitted.append)

    tab.add_source(r"C:\videos\a.mp4")
    tab.add_source(r"C:\videos\b.mp4")
    tab.set_workflow_mode("vietsub_voice_render")
    qapp.processEvents()

    tab.start_workflow()
    qapp.processEvents()

    queued = [job for job in database.list_jobs(100) if str(job.get("job_type") or "").startswith("batch")]
    assert len(queued) == 2
    assert {str(job.get("workflow_type")) for job in queued} == {"vietsub_voice_render"}
    assert {str(job.get("status")) for job in queued} == {JobStatus.PENDING.value}
    # signal vẫn phát danh sách job để host window có thể phản ứng thêm
    assert len(emitted) == 1
    assert len(emitted[0]) == 2
    # các dòng đã import được đánh dấu trạng thái đưa vào hàng đợi
    assert tab.table.item(0, 7).text() == "đã đưa vào hàng đợi"


def test_import_tab_workflow_button_without_sources_logs_and_skips(qapp):
    tab = ImportTab(MediaProbe(), "outputs")
    emitted: list[list[BatchJob]] = []
    logs: list[str] = []
    tab.workflow_requested.connect(emitted.append)
    tab.log_requested.connect(logs.append)

    tab.start_workflow()
    qapp.processEvents()

    assert emitted == []
    assert any("Chưa có video" in line for line in logs)


def test_subtitle_tab_loads_document_and_video(qapp):
    tab = SubtitleTab()
    source = r"C:\videos\movie.mp4"
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello")], language="en")

    tab.set_current_video(source)
    tab.load_document(document, "outputs/movie.srt")
    qapp.processEvents()

    assert tab.current_video_path == source
    assert tab.table.rowCount() == 1
    assert "hello" in tab.raw_preview.toPlainText()
    assert tab.stt_options()["model_name"] == DEFAULT_STT_PRESET
    assert tab.stt_options()["language"] is None


def test_translate_tab_tracks_source_and_result(qapp):
    tab = TranslateTab()
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello", "xin chao")], language="vi")

    tab.set_source_document(document, "outputs/movie.srt")
    tab.set_result_document(document, provider="local")
    qapp.processEvents()

    assert tab.source_document.lines[0].text == "hello"
    assert tab.table.rowCount() == 1
    assert tab.table.item(0, 3).text() == "hello"
    assert tab.table.item(0, 4).text() == "xin chao"
    assert "xin chao" in tab.output.toPlainText()


def test_translate_tab_allows_editing_translation_cell(qapp):
    tab = TranslateTab()
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello", "xin chao")], language="vi")

    tab.set_result_document(document, provider="local")
    tab.table.item(0, 4).setText("chao ban")
    qapp.processEvents()

    assert tab.current_document().lines[0].translation == "chao ban"
    assert "chao ban" in tab.output.toPlainText()


def test_translate_tab_exposes_quality_options(qapp):
    tab = TranslateTab()

    options = tab.translation_options()
    assert options["chunk_size"] == 35
    assert options["quality"] == "balanced"
    assert options["engine"] == "auto"
    assert tab.translation_engine.findData("auto") >= 0
    assert tab.translation_engine.findData("google_web") >= 0
    assert tab.translation_engine.findData("commercial_local") >= 0
    assert tab.translation_engine.findData("madlad400") >= 0
    assert tab.translation_engine.findData("opus_to_vi") >= 0
    assert tab.translation_engine.findData("opus_en_vi") >= 0
    assert tab.translation_engine.findData("nllb_ct2") >= 0
    assert tab.translation_engine.findData("argos") >= 0
    assert tab.translation_engine.findData("libretranslate") >= 0
    assert tab.translation_engine.findData("high_quality_api") >= 0
    assert tab.translation_engine.findData("ninerouter") >= 0
    assert tab.translation_engine.findData("ninerouter") < tab.translation_engine.findData("groq")

    tab.translation_quality.setCurrentIndex(tab.translation_quality.findData("strict"))
    qapp.processEvents()

    assert tab.translation_options()["chunk_size"] == 20

    tab.translation_engine.setCurrentIndex(tab.translation_engine.findData("high_quality_api"))
    qapp.processEvents()

    assert tab.translation_options()["engine"] == "high_quality_api"


def test_translate_tab_locks_engine_when_system_ai_translation_is_enabled(qapp):
    tab = TranslateTab()

    tab.set_system_ai_translation_state(True, "Settings AI: openai")
    qapp.processEvents()

    assert tab.translation_engine.isEnabled() is False
    assert tab.translation_engine_card.isHidden() is True
    assert tab.translation_options()["engine"] == "system_ai"
    assert "Settings AI: openai" in tab.translation_engine.toolTip()

    tab.set_system_ai_translation_state(False, "")
    qapp.processEvents()

    assert tab.translation_engine.isEnabled() is True
    assert tab.translation_engine_card.isHidden() is False
    assert tab.translation_options()["engine"] == "auto"

def test_local_translator_returns_indexed_translations():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello")], language="en")

    translated = SubtitleTranslator().translate(document, target_language="Vietnamese")

    assert translated.lines[0].index == 1
    assert translated.lines[0].translation.startswith("[local mock]")


class _QuotaProvider(AiProviderBase):
    name = "gemini"

    def generate(self, request: AiRequest) -> AiResponse:
        raise RuntimeError("Gemini HTTP 429 quota exceeded")


class _FallbackSegmentProvider(AiProviderBase):
    name = "nllb_ct2"

    def generate(self, request: AiRequest) -> AiResponse:
        raise AssertionError("segment translator path should be used")

    def translate_segments(self, segments, *, target_language, source_language="auto", mode=None, length_policy=""):
        return {int(item["index"]): f"fallback:{item['text']}" for item in segments}


class _LocalProvider(AiProviderBase):
    name = "local"

    def generate(self, request: AiRequest) -> AiResponse:
        return AiResponse(text=f"[local]{request.prompt}", provider=self.name)


class _UnchangedDocumentProvider(AiProviderBase):
    name = "gemini"
    force_full_document_translation = True

    def generate(self, request: AiRequest) -> AiResponse:
        raise AssertionError("full-document path should be used")

    def translate_document(self, document, **kwargs):
        target = str(kwargs.get("target_language") or "vi")
        return SubtitleDocument(
            [SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, line.text) for line in document.lines],
            language=target,
        )


class _SemanticFallbackProvider(AiProviderBase):
    name = "ninerouter"
    force_full_document_translation = True

    def generate(self, request: AiRequest) -> AiResponse:
        raise AssertionError("full-document path should be used")

    def translate_document(self, document, **kwargs):
        target = str(kwargs.get("target_language") or "vi")
        return SubtitleDocument(
            [
                SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, "Bo cau la com?")
                for line in document.lines
            ],
            language=target,
        )


class _GarbledDocumentProvider(AiProviderBase):
    name = "ninerouter"
    force_full_document_translation = True

    def generate(self, request: AiRequest) -> AiResponse:
        raise AssertionError("full-document path should be used")

    def translate_document(self, document, **kwargs):
        target = str(kwargs.get("target_language") or "vi")
        return SubtitleDocument(
            [
                SubtitleLine(
                    line.index,
                    line.start_ms,
                    line.end_ms,
                    line.text,
                    "nhung to \u05e4\u05e9\u05d5\u05d8 khong lam noi.",
                )
                for line in document.lines
            ],
            language=target,
        )


class _GoogleWebDocumentProvider(AiProviderBase):
    name = "google_web"
    force_full_document_translation = True

    def generate(self, request: AiRequest) -> AiResponse:
        raise AssertionError("full-document path should be used")

    def translate_document(self, document, **kwargs):
        target = str(kwargs.get("target_language") or "vi")
        return SubtitleDocument(
            [
                SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, "Toi khong lam noi.")
                for line in document.lines
            ],
            language=target,
        )


def test_translation_quota_error_falls_back_to_offline_provider():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello")], language="en")
    logs: list[str] = []

    translated, provider, mode = _translate_document_with_quota_fallback(
        document,
        provider=_QuotaProvider(),
        chunk_size=35,
        target_language="Vietnamese",
        source_language="English",
        mode=RewriteMode.NATURAL,
        length_policy="Giữ nguyên độ dài",
        context_label="Auto",
        on_log=logs.append,
        fallback_factories=(_FallbackSegmentProvider,),
    )

    assert provider.name == "nllb_ct2"
    assert mode == RewriteMode.LITERAL
    assert translated.lines[0].translation == "fallback:hello"
    assert any("quota/rate-limit" in line for line in logs)


def test_translation_unusable_output_falls_back_to_semantic_provider():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "Your daddy was a cop?")], language="en")
    logs: list[str] = []

    translated, provider, mode = _translate_document_with_quota_fallback(
        document,
        provider=_UnchangedDocumentProvider(),
        chunk_size=20,
        target_language="Tiếng Việt",
        source_language="English",
        mode=RewriteMode.NATURAL,
        length_policy="Giữ nguyên độ dài",
        context_label="Auto",
        on_log=logs.append,
        fallback_factories=(_SemanticFallbackProvider,),
        validate_result=lambda translated_document, active_provider_name: _ensure_auto_translation_is_usable(
            translated_document,
            target_language="Tiếng Việt",
            provider_name=active_provider_name,
        ),
    )

    assert provider.name == "ninerouter"
    assert mode == RewriteMode.NATURAL
    assert translated.lines[0].translation == "Bo cau la com?"
    assert any("fallback ninerouter" in line for line in logs)


def test_translation_validator_rejection_falls_back_after_mixed_script_output():
    document = SubtitleDocument([SubtitleLine(12, 0, 1600, "But I just can't do it.")], language="en")
    logs: list[str] = []

    translated, provider, mode = _translate_document_with_quota_fallback(
        document,
        provider=_GarbledDocumentProvider(),
        chunk_size=12,
        target_language="vi",
        source_language="English",
        mode=RewriteMode.NATURAL,
        length_policy="giu nguyen do dai",
        context_label="Auto",
        on_log=logs.append,
        fallback_factories=(_GoogleWebDocumentProvider,),
        validate_result=lambda translated_document, active_provider_name: _ensure_auto_translation_is_usable(
            translated_document,
            target_language="vi",
            provider_name=active_provider_name,
        ),
    )

    assert provider.name == "google_web"
    assert mode == RewriteMode.LITERAL
    assert translated.lines[0].translation == "Toi khong lam noi."
    assert any("fallback google_web" in line for line in logs)


def test_unusable_translation_mojibake_error_is_retryable_for_gemini():
    provider = SimpleNamespace(name="gemini")
    error = RuntimeError(
        "Bản dịch sang Tiồng Vi?t có quá nhiều dňng gi\u1ed1ng nguyęn văn nguồn "
        "(13/14). Workflow dừng để tránh đốt nhầm phụ đề."
    )

    assert _should_retry_translation_after_error(provider, error) is True


def test_unusable_translation_validator_error_is_retryable_for_ninerouter():
    provider = SimpleNamespace(name="ninerouter")
    error = RuntimeError(
        "Ban dich sang vi bi loi/rong o dong 12. Vi du: nhung to \u05e4\u05e9\u05d5\u05d8 khong lam noi."
    )

    assert _should_retry_translation_after_error(provider, error) is True


def test_auto_translation_fallback_prefers_ninerouter_before_google_for_groq():
    assert _auto_translation_fallback_engine_order("groq")[:2] == ("ninerouter", "google_web")


def test_ninerouter_translation_chunk_attempts_do_not_retry_line_sized_chunks():
    document = SubtitleDocument(
        [SubtitleLine(index, index * 1000, index * 1000 + 800, f"line {index}") for index in range(1, 181)],
        language="zh",
    )

    assert _translation_chunk_attempts(90, provider_name="ninerouter", document=document) == (90,)


def test_gemini_translation_chunk_attempts_retry_small_chunks_for_unusable_output():
    document = SubtitleDocument(
        [SubtitleLine(index, index * 1000, index * 1000 + 800, f"line {index}") for index in range(1, 15)],
        language="en",
    )

    assert _translation_chunk_attempts(14, provider_name="gemini", document=document) == (14, 12, 8, 6)


def test_local_translation_provider_is_coerced_to_non_api_fallback():
    logs: list[str] = []

    provider = _coerce_local_translation_provider(
        _LocalProvider(),
        fallback_factories=(_FallbackSegmentProvider,),
        on_log=logs.append,
    )

    assert provider.name == "nllb_ct2"
    assert any("fallback nllb_ct2" in line for line in logs)


def test_non_local_translation_provider_is_kept():
    provider = _coerce_local_translation_provider(
        _FallbackSegmentProvider(),
        fallback_factories=(_LocalProvider,),
    )

    assert provider.name == "nllb_ct2"


def test_translation_quota_detector_matches_gemini_429_text():
    assert _is_translation_quota_error(RuntimeError("RESOURCE_EXHAUSTED HTTP 429 quota exceeded"))


def test_light_opus_pair_available_for_chinese_to_vietnamese():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "你好")], language="zh")

    assert _has_light_opus_to_vi_pair(
        source_language="Chinese",
        target_language="Vietnamese",
        document=document,
    )


def test_auto_workflow_exposes_commercial_local_models(qapp):
    tab = AddSubtitleTab()

    assert tab.translation_engine.findData("commercial_local") >= 0
    assert tab.translation_engine.findData("madlad400") >= 0
    assert tab.translation_engine.findData("opus_to_vi") >= 0
    assert tab.translation_engine.findData("opus_en_vi") >= 0
    assert tab.translation_engine.findData("nllb_ct2") >= 0


def test_auto_workflow_locks_translation_engine_when_system_ai_enabled(qapp):
    tab = AddSubtitleTab(AppConfig(ai_provider="openai", translation_use_system_ai=True))
    qapp.processEvents()

    assert tab.translation_engine.isEnabled() is False
    assert tab.translation_engine_card.isHidden() is True
    assert tab.options_payload()["translation_engine"] == "system_ai"
    assert "Settings AI" in tab.translation_engine.toolTip()

    tab.set_system_ai_translation_state(False, "")
    qapp.processEvents()

    assert tab.translation_engine.isEnabled() is True
    assert tab.translation_engine_card.isHidden() is False
    assert tab.options_payload()["translation_engine"] == "auto"

def test_auto_workflow_translation_system_toggle_and_api_fields_sync_config(qapp):
    from app.core.config import ApiSecrets, AppConfig

    config = AppConfig(
        ai_provider="gemini",
        translation_use_system_ai=False,
        openai_compatible_base_url="https://old.example/v1",
        openai_compatible_model="old-model",
        secrets=ApiSecrets(gemini_api_key="old-gemini"),
    )
    tab = AddSubtitleTab(config)
    qapp.processEvents()

    assert tab.translation_use_system_ai.isChecked() is False
    assert tab.translation_engine_card.isHidden() is False
    assert tab.translation_api_group.isHidden() is False

    tab.translation_use_system_ai.setChecked(True)
    qapp.processEvents()

    assert tab.translation_engine_card.isHidden() is True
    assert tab.translation_api_group.isHidden() is True
    assert tab.options_payload()["translation_engine"] == "system_ai"
    assert config.translation_use_system_ai is True

    tab.translation_use_system_ai.setChecked(False)
    tab.gemini_api_key.setText("new-gemini")
    tab.groq_api_key.setText("gsk-new")
    tab.openai_compatible_api_key.setText("router-new")
    tab.openai_compatible_base_url.setText("https://api.example.com/v1")
    tab.openai_compatible_model.setText("model-new")
    tab.custom_translation_endpoint.setText("https://translate.example.com")
    tab.custom_translation_api_key.setText("custom-key")
    tab.libretranslate_url.setText("http://127.0.0.1:5999")

    payload = tab.options_payload()

    assert payload["translation_engine"] == "auto"
    assert config.translation_use_system_ai is False
    assert config.secrets.gemini_api_key == "new-gemini"
    assert config.secrets.groq_api_key == "gsk-new"
    assert config.secrets.openai_compatible_api_key == "router-new"
    assert config.openai_compatible_base_url == "https://api.example.com/v1"
    assert config.openai_compatible_model == "model-new"
    assert config.custom_translation_endpoint == "https://translate.example.com"
    assert config.secrets.custom_translation_api_key == "custom-key"
    assert config.libretranslate_url == "http://127.0.0.1:5999"

def test_trend_tab_starts_with_local_analyzer_even_if_config_has_api(monkeypatch, qapp):
    from app.core.config import ApiSecrets, AppConfig

    monkeypatch.setattr(
        "app.ui.trend_tab.AppConfig.load",
        lambda: AppConfig(ai_provider="openai", secrets=ApiSecrets(openai_api_key="test-key")),
    )

    tab = TrendTab()
    qapp.processEvents()

    assert tab.analyzer.provider.name == "local"


def test_subtitle_translator_reports_chunk_progress():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "one"),
            SubtitleLine(2, 1000, 2000, "two"),
            SubtitleLine(3, 2000, 3000, "three"),
        ],
        language="en",
    )
    progress: list[tuple[int, int]] = []
    logs: list[str] = []

    SubtitleTranslator(chunk_size=2).translate(
        document,
        target_language="Vietnamese",
        on_progress=lambda done, total: progress.append((done, total)),
        on_log=logs.append,
    )

    assert progress == [(1, 2), (2, 2)]
    assert "chunk 1/2" in logs[0]


def test_auto_translation_validation_rejects_cjk_for_vietnamese():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "喂 当老公干嘛", "喂 当老公干嘛")], language="zh")

    assert _auto_translation_issue_indices(document, target_language="Tiếng Việt") == [1]
    with pytest.raises(RuntimeError, match="Trung/Nhật/Hàn"):
        _ensure_auto_translation_is_usable(document, target_language="Tiếng Việt", provider_name="gemini")


def test_auto_translation_validation_rejects_garbled_question_marks_for_vietnamese():
    document = SubtitleDocument(
        [SubtitleLine(1, 0, 1200, "\u4ed6\u525b\u525b\u597d\u50cf\u8ddf\u60a8\u8001\u516c", "đãđãđãđãđãđã")],
        language="zh",
    )

    assert _auto_translation_issue_indices(document, target_language="vi") == [1]
    with pytest.raises(RuntimeError, match="loi/rong"):
        _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="google")


def test_auto_translation_validation_rejects_mixed_script_for_vietnamese():
    document = SubtitleDocument(
        [SubtitleLine(1, 0, 1200, "But I just can't do it.", "nhung to \u05e4\u05e9\u05d5\u05d8 khong lam noi.")],
        language="en",
    )

    assert _auto_translation_issue_indices(document, target_language="vi") == [1]
    with pytest.raises(RuntimeError, match="loi/rong"):
        _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="ninerouter")


def test_auto_translation_validation_rejects_source_english_leak_for_vietnamese():
    document = SubtitleDocument(
        [
            SubtitleLine(
                8,
                12150,
                14830,
                "My daddy wants to arrest 15 people in one night by himself.",
                "My daddy wants to arrest 15 people in one night by himself.",
            )
        ],
        language="en",
    )

    assert _auto_translation_issue_indices(document, target_language="vi") == [8]
    with pytest.raises(RuntimeError, match="gần như giống đầu vào"):
        _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="gemini")


def test_auto_translation_cache_ignores_cached_source_english_leak(tmp_path):
    path = tmp_path / "auto_translated_cache.json"
    meta = {"version": 2, "target_language": "vi", "engine": "gemini"}
    document = SubtitleDocument(
        [
            SubtitleLine(
                8,
                12150,
                14830,
                "My daddy wants to arrest 15 people in one night by himself.",
                "My daddy wants to arrest 15 people in one night by himself.",
            )
        ],
        language="en",
    )
    _write_auto_translation_cache(path, meta, document)

    assert _load_auto_translation_cache(path, meta) is None


def test_auto_translation_repair_uses_semantic_fallback_when_provider_keeps_english():
    class _EchoProvider:
        name = "echo"

        def translate_segments(self, payload, **kwargs):
            del kwargs
            return {int(item["index"]): str(item["text"]) for item in payload}

    document = SubtitleDocument(
        [
            SubtitleLine(
                8,
                12150,
                14830,
                "My daddy wants to arrest 15 people in one night by himself.",
                "My daddy wants to arrest 15 people in one night by himself.",
            )
        ],
        language="en",
    )

    repaired = _repair_auto_translation(
        document,
        provider=_EchoProvider(),
        issue_indices=[8],
        target_language="vi",
        source_language="en",
        length_policy="short",
    )

    assert "arrest" not in repaired.lines[0].translation.casefold()
    assert "15" in repaired.lines[0].translation
    _ensure_auto_translation_is_usable(repaired, target_language="vi", provider_name="echo")


def test_auto_translation_validation_allows_punctuation_only_lines():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 700, "!", "!"),
            SubtitleLine(2, 700, 1400, "...", ""),
            SubtitleLine(3, 1400, 2400, "hello", "xin chao"),
        ],
        language="en",
    )

    assert _auto_translation_issue_indices(document, target_language="vi") == []
    _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="openai_compatible")


def test_auto_translation_validation_allows_laughter_lines_for_vietnamese():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1200, "Ha-ha-ha.", "Ha ha ha.."),
            SubtitleLine(2, 1200, 2400, "Heh heh.", ""),
            SubtitleLine(3, 2400, 3600, "Let me tell you.", "De toi ke cho ban nghe."),
        ],
        language="en",
    )

    assert _auto_translation_issue_indices(document, target_language="vi") == []
    _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="openai_compatible")


def test_auto_translation_validation_rejects_pinyin_for_vietnamese():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "你再进来吧", "Ni Zai Jin Lai Ba")], language="zh")

    assert _auto_translation_issue_indices(document, target_language="vi") == [1]
    with pytest.raises(RuntimeError, match="loi/rong"):
        _ensure_auto_translation_is_usable(document, target_language="vi", provider_name="gemini")


def test_auto_translation_latinizes_short_cjk_name_leftovers():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1200, "大河", "大河"),
            SubtitleLine(2, 1200, 2400, "芳芹", "芳芹"),
            SubtitleLine(3, 2400, 3600, "你好今天怎么样", "你好今天怎么样"),
        ],
        language="zh",
    )

    cleaned, count = _latinize_short_cjk_names_for_vietnamese(document, target_language="Tiếng Việt")

    assert count == 2
    assert cleaned.lines[0].translation == "Đại Hà"
    assert cleaned.lines[1].translation == "Phương Cần"
    assert _auto_translation_issue_indices(cleaned, target_language="Tiếng Việt") == [3]


def test_auto_tts_validation_rejects_cjk_for_vietnamese_voice():
    document = _document_for_output_language(
        SubtitleDocument([SubtitleLine(1, 0, 1200, "喂 当老公干嘛", "喂 当老公干嘛")], language="zh"),
        translated=True,
    )

    with pytest.raises(RuntimeError, match="Phụ đề đưa vào TTS"):
        _ensure_tts_document_matches_target(document, target_language="Tiếng Việt", voice="vi-VN-HoaiMyNeural")


def test_tts_tab_uses_subtitle_text_as_script(qapp):
    tab = TtsTab()
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, "hello", "xin chao")], language="vi")

    tab.set_source_document(document, "outputs/movie.srt")
    qapp.processEvents()

    assert "xin chao" in tab.current_script_text()
    assert tab.provider.findData("melo") >= 0
    assert tab.provider.findData("piper") >= 0
    assert tab.provider.findData("nghitts") >= 0
    assert tab.provider.findData("edge") >= 0
    assert tab.provider.findData("fpt") >= 0
    assert tab.provider.findData("elevenlabs") >= 0
    assert tab.buttons["preview"].text() == "Test giọng 10 giây"
    assert tab.tts_options()["provider"] == "melo"
    assert tab.tts_options()["country"] == "vi-VN"
    assert tab.tts_options()["rate"] == "+12%"
    assert tab.tts_options()["pitch"] == "+4Hz"
    assert tab.tts_options()["chunk_chars"] == 120


def test_voice_preset_combo_returns_voice_code_for_preset_and_custom(qapp):
    combo = VoicePresetComboBox("vi-VN-HoaiMyNeural")

    combo.setCurrentIndex(combo.findData("edge:en-US-JennyNeural"))
    qapp.processEvents()
    assert combo.text() == "edge:en-US-JennyNeural"
    assert split_voice_choice(combo.text()) == ("edge", "en-US-JennyNeural")

    combo.setText("my-custom-voice")
    qapp.processEvents()
    assert combo.text() == "my-custom-voice"


def test_voice_preset_combo_filters_provider_and_keeps_vietnamese_first(qapp):
    combo = VoicePresetComboBox("melo:vi-VN-melo")

    combo.reload_choices("edge:vi-VN-NamMinhNeural", provider_id="edge", country="vi-VN")
    qapp.processEvents()

    assert combo.itemData(0) in {"edge:vi-VN-HoaiMyNeural", "edge:vi-VN-NamMinhNeural"}
    assert combo.findData("edge:vi-VN-NamMinhNeural") >= 0


def test_voice_preset_combo_includes_nghitts_presets_without_local_models(qapp):
    combo = VoicePresetComboBox("nghitts:calmwoman3688")

    combo.reload_choices("nghitts:calmwoman3688", provider_id="nghitts", country="vi-VN")
    qapp.processEvents()

    assert combo.findData("nghitts:calmwoman3688") >= 0
    assert combo.findData("nghitts:deepman3909") >= 0


def test_voice_preset_combo_includes_non_vietnamese_nghitts_models_by_country(qapp, monkeypatch):
    class _Adapter:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        def list_models(self):
            return [
                {
                    "id": "en/john",
                    "name": "john",
                    "country": "United States",
                    "language": "English",
                    "language_family": "en",
                    "locale": "en-US",
                    "gender": "male",
                    "celebrity": False,
                }
            ]

    monkeypatch.setattr("app.ui.voice_presets.NghiTtsAdapter", _Adapter)
    combo = VoicePresetComboBox("nghitts:en/john")

    combo.reload_choices("nghitts:en/john", provider_id="nghitts", country="en-US")
    qapp.processEvents()

    assert combo.findData("nghitts:en/john") >= 0


def test_settings_tab_nghitts_local_not_ready_reports_error(qapp, monkeypatch):
    tab = SettingsTab(AppConfig())
    errors: list[tuple[str, str, str]] = []
    oks: list[tuple[str, str]] = []

    class _Adapter:
        def check_connection(self):
            return {
                "ok": True,
                "mode": "local",
                "base_url": "http://localhost:5173",
                "runtime": {
                    "ready_for_synthesis": False,
                    "models": ["calmwoman3688"],
                },
            }

        def runtime_status(self):
            return {
                "ready_for_synthesis": False,
                "models": ["calmwoman3688"],
            }

        def runtime_hint(self):
            return "Chua thay runtime Piper."

    monkeypatch.setattr(tab, "_nghitts_adapter", lambda: _Adapter())
    monkeypatch.setattr(tab, "_report_error", lambda name, exc, hint: errors.append((name, str(exc), hint)))
    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))

    tab.test_nghitts_connection()

    assert not oks
    assert errors
    assert errors[0][0] == "NGHI-TTS"
    assert "local chua san sang" in errors[0][1].lower()


def test_settings_tab_exposes_ninerouter_test_button(qapp):
    tab = SettingsTab(AppConfig())

    assert "ninerouter" in tab.test_buttons
    assert tab.test_buttons["ninerouter"].text() == "Test NineRouter"


def test_settings_tab_system_ai_translation_flag_locks_default_engine(qapp):
    tab = SettingsTab(AppConfig(translation_use_system_ai=True))
    qapp.processEvents()

    assert tab.translation_use_system_ai.isChecked() is True
    assert tab.translation_default_engine.isEnabled() is False

    tab.translation_use_system_ai.setChecked(False)
    tab._sync_form_to_config()
    qapp.processEvents()

    assert tab.config.translation_use_system_ai is False
    assert tab.translation_default_engine.isEnabled() is True

    tab.translation_use_system_ai.setChecked(True)
    tab._sync_form_to_config()
    qapp.processEvents()

    assert tab.config.translation_use_system_ai is True
    assert tab.translation_default_engine.isEnabled() is False

def test_settings_tab_syncs_custom_ai_endpoint_and_key(qapp):
    tab = SettingsTab(AppConfig())

    tab.ai_provider.setCurrentText("custom")
    tab.custom_ai_endpoint.setText("https://api.example.com/v1")
    tab.custom_ai_key.setText("secret-key")
    tab._sync_form_to_config()

    assert tab.config.ai_provider == "custom"
    assert tab.config.custom_ai_endpoint == "https://api.example.com/v1"
    assert tab.config.secrets.custom_ai_api_key == "secret-key"

def test_settings_tab_exposes_online_9router_without_removing_local(qapp):
    tab = SettingsTab(AppConfig())

    assert tab.ai_provider.findText("local") >= 0
    assert tab.ai_provider.findText("ai_9router") >= 0
    assert tab.ninerouter_base_url.text() == "https://api.trannhatcse.tokyo/v1"
    assert tab.ninerouter_model.text() == "cx/gpt-5.5"

    tab.ai_provider.setCurrentText("ai_9router")
    tab.ninerouter_base_url.setText("https://router.example/v1")
    tab.ninerouter_model.setText("cx/gpt-5.5")
    tab.openai_compatible_key.setText("router-key")
    tab._sync_form_to_config()

    assert tab.config.ai_provider == "ai_9router"
    assert tab.config.ninerouter_base_url == "https://router.example/v1"
    assert tab.config.ninerouter_model == "cx/gpt-5.5"
    assert tab.config.secrets.openai_compatible_api_key == "router-key"


def test_settings_tab_test_ai_api_custom_requires_endpoint(qapp, monkeypatch):
    tab = SettingsTab(AppConfig())
    errors: list[tuple[str, str, str]] = []
    oks: list[tuple[str, str]] = []
    tab.ai_provider.setCurrentText("custom")
    tab.custom_ai_endpoint.setText("")
    monkeypatch.setattr(tab, "_report_error", lambda name, exc, hint: errors.append((name, str(exc), hint)))
    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))

    tab.test_ai_api()

    assert not oks
    assert errors
    assert errors[0][0] == "AI API"
    assert "endpoint" in errors[0][1].lower()


def test_settings_tab_test_ai_api_custom_uses_provider(qapp, monkeypatch):
    import app.ui.settings_tab as settings_module
    from app.providers.ai_base import AiResponse

    tab = SettingsTab(AppConfig())
    oks: list[tuple[str, str]] = []
    errors: list[tuple[str, str, str]] = []
    tab.ai_provider.setCurrentText("custom")
    tab.custom_ai_endpoint.setText("https://api.example.com/v1")
    tab.custom_ai_key.setText("secret-key")

    captured: dict[str, object] = {}

    class _FakeCustomProvider:
        def __init__(self, endpoint, api_key=""):
            captured["endpoint"] = endpoint
            captured["api_key"] = api_key

        def generate(self, request):
            captured["prompt"] = request.prompt
            return AiResponse(text="OK", provider="custom")

    monkeypatch.setattr(settings_module, "CustomAiProvider", _FakeCustomProvider)
    monkeypatch.setattr(tab, "_report_error", lambda name, exc, hint: errors.append((name, str(exc), hint)))
    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))

    tab.test_ai_api()

    assert not errors
    assert oks
    assert oks[0][0] == "Custom AI API"
    assert captured["endpoint"] == "https://api.example.com/v1"
    assert captured["api_key"] == "secret-key"


def test_settings_tab_exposes_validate_button(qapp):
    tab = SettingsTab(AppConfig())

    assert "validate" in tab.test_buttons
    assert tab.test_buttons["validate"].text() == "Kiểm tra cấu hình"


def test_settings_tab_syncs_tesseract_path_and_validates_ocr(qapp, monkeypatch):
    tab = SettingsTab(AppConfig())
    oks: list[tuple[str, str]] = []
    warns: list[tuple[str, str]] = []
    tab.tesseract.setText("definitely-not-tesseract-xyz")
    tab._sync_form_to_config()

    assert tab.config.tesseract_path == "definitely-not-tesseract-xyz"

    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))
    monkeypatch.setattr(tab, "_report_warning", lambda name, detail: warns.append((name, detail)))

    tab.validate_config()

    detail_text = "\n".join(detail for _name, detail in (oks + warns))
    # A non-default tesseract path opts into OCR validation.
    assert "Tesseract (OCR)" in detail_text


def test_settings_tab_validate_config_masks_api_keys(qapp, monkeypatch):
    tab = SettingsTab(AppConfig())
    oks: list[tuple[str, str]] = []
    warns: list[tuple[str, str]] = []
    secret = "sk-SUPERSECRET-should-never-appear"
    tab.openai.setText(secret)
    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))
    monkeypatch.setattr(tab, "_report_warning", lambda name, detail: warns.append((name, detail)))

    tab.validate_config()

    reports = oks + warns
    assert reports, "validate_config should report a result"
    detail_text = "\n".join(detail for _name, detail in reports)
    # The full secret must never be rendered in the UI/log output.
    assert secret not in detail_text
    assert "SUPERSECRET" not in detail_text
    # The masked indicator should be shown instead.
    assert "openai_api_key" in detail_text


def test_settings_tab_save_warns_on_missing_paths_but_saves(qapp, tmp_path, monkeypatch):
    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)
    monkeypatch.setattr(config_module, "CONFIG_PATH", tmp_path / "config.json", raising=False)

    tab = SettingsTab(AppConfig())
    oks: list[tuple[str, str]] = []
    warns: list[tuple[str, str]] = []
    tab.ffmpeg.setText("definitely-not-a-real-binary-xyz")
    monkeypatch.setattr(tab, "_report_ok", lambda name, detail: oks.append((name, detail)))
    monkeypatch.setattr(tab, "_report_warning", lambda name, detail: warns.append((name, detail)))

    tab.save()

    # Save still goes through (config object updated) but surfaces a warning.
    assert warns, "expected a path warning"
    assert "FFmpeg" in warns[0][1]
    assert tab.config.ffmpeg_path == "definitely-not-a-real-binary-xyz"


def test_nghitts_tab_splits_preview_blocks_by_blank_lines(qapp):
    tab = NghiTtsTab(AppConfig())

    tab.sample_text.setPlainText("Xin chao\n\nCam on\n\nHen gap lai")
    qapp.processEvents()

    assert tab._preview_text_blocks() == ["Xin chao", "Cam on", "Hen gap lai"]


def test_nghitts_tab_batch_preview_creates_multiple_voice_files(qapp, tmp_path, monkeypatch):
    tab = NghiTtsTab(AppConfig(temp_dir=str(tmp_path)))

    class _Adapter:
        def list_models(self):
            return [
                {
                    "id": "calmwoman3688",
                    "name": "calmwoman3688",
                    "language_family": "vi",
                    "recommended": True,
                    "celebrity": False,
                },
                {
                    "id": "deepman3909",
                    "name": "deepman3909",
                    "language_family": "vi",
                    "recommended": True,
                    "celebrity": False,
                },
            ]

        def get_default_model(self):
            return "calmwoman3688"

        def synthesize_text(self, text, model, speed, output_path):
            del speed
            Path(output_path).write_bytes(f"{model}|{text}".encode())
            return str(output_path)

    monkeypatch.setattr(tab, "_adapter", lambda: _Adapter())
    tab.preview_scope.setCurrentIndex(tab.preview_scope.findData("recommended"))
    tab.preview_limit.setCurrentIndex(tab.preview_limit.findData(8))
    tab.sample_text.setPlainText("Xin chao\n\nCam on")
    qapp.processEvents()

    tab.preview_voice_batch()

    created = sorted((tmp_path / "nghitts_preview").rglob("*.wav"))
    assert len(created) == 4
    assert any("calmwoman3688" in path.name for path in created)
    assert any("deepman3909" in path.name for path in created)
    assert "Đã tạo 4 file WAV thử" in tab.output_label.text()


def test_tts_tab_rate_preset_updates_manual_rate(qapp):
    tab = TtsTab()

    tab.tts_rate_preset.setCurrentIndex(tab.tts_rate_preset.findData("+10%"))
    qapp.processEvents()

    assert tab.rate.text() == "+10%"
    assert tab.tts_options()["rate"] == "+10%"


def test_auto_workflow_tab_tracks_sources_and_options(qapp):
    tab = AddSubtitleTab()
    config_tab_titles = [tab.config_drawer.tabs.tabText(index) for index in range(tab.config_drawer.tabs.count())]

    tab.set_current_video(r"C:\videos\movie.mp4")
    tab.set_subtitle_path(r"C:\videos\movie.ass")
    tab.set_voice_path(r"C:\videos\voice.mp3")
    qapp.processEvents()

    assert config_tab_titles == ["Tổng quan", "Dịch / Viết lại", "Lồng tiếng", "Phụ đề / Render"]

    payload = tab.options_payload()
    assert tab.current_video_path.endswith("movie.mp4")
    assert tab.subtitle_path.endswith("movie.ass")
    assert tab.voice_path.endswith("voice.mp3")
    assert payload["burn_subtitle"]
    assert payload["cover_old_subtitle"]
    assert payload["translate_if_needed"]
    assert payload["tts_if_needed"]
    assert payload["stt_model"] == DEFAULT_STT_PRESET
    assert payload["stt_language"] is None
    assert payload["stt_postprocess"] == "balanced"
    assert payload["translation_language"] == "Tiếng Việt"
    assert payload["translation_engine"] == "auto"
    assert tab.translation_engine.findData("auto") >= 0
    assert tab.translation_engine.findData("high_quality_api") >= 0
    assert tab.translation_engine.findData("ninerouter") >= 0
    assert tab.translation_engine.findData("groq") >= 0
    assert tab.translation_engine.findData("google_web") >= 0
    assert tab.translation_engine.findData("commercial_local") >= 0
    assert tab.translation_engine.findData("madlad400") >= 0
    assert tab.translation_engine.findData("opus_to_vi") >= 0
    assert tab.translation_engine.findData("opus_en_vi") >= 0
    assert tab.translation_engine.findData("nllb_ct2") >= 0
    assert tab.translation_engine.findData("argos") >= 0
    assert tab.translation_engine.findData("libretranslate") >= 0
    assert payload["translation_mode"] == RewriteMode.LITERAL.value
    assert payload["translation_length_policy"] == "Giữ nguyên độ dài"
    assert payload["translation_chunk_size"] == 35
    assert payload["tts_rate"] == "+12%"
    assert payload["tts_voice"] == "edge:vi-VN-NamMinhNeural"
    assert payload["tts_pitch"] == "+4Hz"
    assert payload["tts_chunk_chars"] == 120
    assert payload["tts_parallelism"] == 2
    assert tab.tts_voice.findData("edge:vi-VN-NamMinhNeural") >= 0
    assert payload["subtitle_style"] == "Default"
    assert payload["subtitle_font_size"] == 0
    assert payload["subtitle_margin_vertical"] == 0
    assert payload["subtitle_max_chars"] == 30
    assert payload["subtitle_max_lines"] == 2
    assert payload["render_speed"] == "balanced"
    assert payload["aspect_ratio"] == "9:16"
    assert payload["target_width"] == 1080
    assert payload["target_height"] == 1920
    assert payload["workflow_speed_profile"] == "balanced"
    assert payload["ocr_mask_enabled"] is True
    assert payload["ocr_target_language"] == ""
    assert payload["ocr_sample_count"] == 8
    assert payload["ocr_scan_every_frame"] is False
    assert payload["ocr_min_confidence"] == 45.0
    assert payload["ocr_blur_strength"] == 34
    assert payload["ocr_tesseract_path"] == ""

    tab.workflow_speed_profile.setCurrentIndex(tab.workflow_speed_profile.findData("fast"))
    qapp.processEvents()

    payload = tab.options_payload()
    assert payload["workflow_speed_profile"] == "fast"
    assert payload["stt_model"] == DEFAULT_STT_PRESET
    assert payload["translation_chunk_size"] == 35
    assert payload["tts_rate"] == "+15%"
    assert payload["tts_chunk_chars"] == 120
    assert payload["tts_parallelism"] == 2
    assert payload["render_speed"] == "fast"
    assert payload["crf"] == 24

    tab.stt_language.setCurrentIndex(tab.stt_language.findData("zh"))
    tab.translation_language.setCurrentText("English")
    tab.tts_chunk_chars.setCurrentIndex(tab.tts_chunk_chars.findData(120))
    qapp.processEvents()

    payload = tab.options_payload()
    assert payload["stt_language"] == "zh"
    assert payload["translation_language"] == "English"
    assert payload["tts_chunk_chars"] == 120

    tab.ocr_target_language.setCurrentIndex(tab.ocr_target_language.findData("en"))
    tab.ocr_sample_count.setValue(8)
    tab.ocr_min_confidence.setValue(60)
    tab.ocr_blur_strength.setValue(20)
    tab.ocr_tesseract_path.setText(r"C:\OCR\tesseract.exe")
    qapp.processEvents()

    payload = tab.options_payload()
    assert payload["ocr_target_language"] == "en"
    assert payload["ocr_sample_count"] == 8
    assert payload["ocr_scan_every_frame"] is False
    assert payload["ocr_min_confidence"] == 60.0
    assert payload["ocr_blur_strength"] == 20
    assert payload["ocr_tesseract_path"] == r"C:\OCR\tesseract.exe"


def test_mask_summary_reports_deferred_ocr_clean_regions():
    window = MainWindow.__new__(MainWindow)
    plan = SimpleNamespace(found_regions=False, regions=[])

    summary = window._mask_summary(
        plan,
        fallback_used=False,
        text_result={"timeline_count": 89, "removed_region_count": 89},
        clean_region_count=54,
    )

    assert "OCR" in summary
    assert "54" in summary
    assert "Khong ap dung" not in summary


def test_auto_workflow_status_paths_can_wrap_without_widening_cards(qapp):
    tab = AddSubtitleTab()

    long_path = (
        r"C:\Users\truon\Downloads\download-video-da-nen-tang\tiktok\filmzmoments1\video\movie_romance_"
        r"depression_couple_[7493491910460394798].mp4"
    )
    tab.set_current_video(long_path)
    qapp.processEvents()

    assert "<wbr>" in _wrap_status_path(long_path)
    assert tab.video_label.sizePolicy().horizontalPolicy().name == "Ignored"
    assert "<wbr>" in tab.video_label.text()


def test_editor_tabs_hide_unstable_choices(qapp):
    auto = AddSubtitleTab()
    subtitle = SubtitleTab()
    translate = TranslateTab()
    tts = TtsTab()
    overlay = OverlaySubtitleTab()
    render = RenderTab()
    merger = MergerTab()
    recap = RecapTab()
    style = SubtitleStyleTab()

    assert "tiny" in _combo_data(auto.stt_speed)
    assert "tiny" in _combo_data(subtitle.stt_model)
    assert DEFAULT_STT_PRESET in _combo_data(auto.stt_speed)
    assert DEFAULT_STT_PRESET in _combo_data(subtitle.stt_model)
    assert _combo_data(auto.stt_speed)[: len(STT_PRESET_CHOICES)] == [value for _label, value in STT_PRESET_CHOICES]
    assert 60 not in _combo_data(auto.translation_speed)
    assert 60 not in _combo_data(translate.translation_profile)
    assert "+20%" not in _combo_data(auto.tts_speed)
    assert "+20%" not in _combo_data(tts.tts_rate_preset)
    assert max(_combo_data(auto.tts_parallelism)) <= 20

    for tab in (auto, overlay, render, merger, recap, style):
        assert _combo_texts(tab.encoder) == ["libx264"]


def test_recap_tab_defaults_to_auto_movie_review(qapp):
    tab = RecapTab()

    payload = tab.options()

    assert payload["mode"] == "Review phim"
    assert payload["target_minutes"] == 10
    assert payload["auto_target_minutes"] is True
    assert payload["max_segments"] == 45
    assert "auto" in tab.ai_buttons


def test_recap_adaptive_target_for_two_hour_movie():
    target = recommended_recap_minutes(2 * 60 * 60, "Review phim")

    assert 10 <= target <= 20
    assert target == 12
    assert recommended_segment_count(target, "Review phim") >= 45


def test_recap_fit_segments_fills_movie_length_from_chunks():
    chunks = [
        TranscriptChunk(
            index=index + 1,
            start_ms=index * 300_000,
            end_ms=(index + 1) * 300_000,
            text=f"Chunk {index + 1}",
            line_indexes=[index + 1],
        )
        for index in range(24)
    ]

    segments = RecapCutter().fit_segments_to_target(
        [],
        chunks,
        duration_seconds=2 * 60 * 60,
        target_minutes=12,
        mode="Review phim",
        max_segments=48,
    )
    total_ms = sum(segment.end_ms - segment.start_ms for segment in segments)

    assert len(segments) == 24
    assert 9 * 60_000 <= total_ms <= 15 * 60_000
    assert segments == sorted(segments, key=lambda segment: segment.start_ms)


def test_auto_tts_chunks_group_short_subtitle_lines():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 0, 1000, "xin chao"),
            SubtitleLine(2, 1000, 2000, "ban khoe khong"),
            SubtitleLine(3, 2000, 3000, "day la cau dai hon mot chut"),
        ],
        language="vi",
    )

    chunks = _tts_chunks_from_document(document, max_chars=30)

    assert chunks == ["xin chao ban khoe khong", "day la cau dai hon mot chut"]


def test_timed_tts_segments_keep_subtitle_timestamps():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 1000, 2400, "xin chao ban"),
            SubtitleLine(2, 3000, 5200, "mot hai ba bon nam sau bay tam"),
        ],
        language="vi",
    )

    segments = _timed_tts_segments_from_document(document, max_chars=12)

    assert segments[0] == (1, 1000, 2400, "xin chao ban")
    assert segments[1][0] == 2
    assert segments[1][1] == 3000
    assert segments[-1][2] == 5200


def test_timed_tts_segments_split_long_line_into_progressive_windows():
    document = SubtitleDocument(
        [
            SubtitleLine(
                1,
                1000,
                5000,
                "mot cau rat dai, can tach nho theo nhip doc, de phu de khong bi don cuc va voice bam dung nhip goc",
            )
        ],
        language="vi",
    )

    segments = _timed_tts_segments_from_document(document, max_chars=28)

    assert len(segments) >= 2
    assert segments[0][1] == 1000
    assert segments[-1][2] == 5000
    for previous, current in zip(segments, segments[1:], strict=False):
        assert current[1] >= previous[2]
    assert all(len(segment[3]) <= 40 for segment in segments)


def test_timed_tts_segments_keep_auto_voice_lines_under_twelve_words():
    document = SubtitleDocument(
        [
            SubtitleLine(
                1,
                1000,
                7000,
                "mot hai ba bon nam sau bay tam chin muoi muoi mot muoi hai muoi ba muoi bon",
            )
        ],
        language="vi",
    )

    segments = _timed_tts_segments_from_document(document, max_chars=120)

    assert len(segments) >= 2
    assert all(len(segment[3].split()) <= 12 for segment in segments)


def test_tts_cache_key_changes_when_voice_rate_or_pitch_changes():
    text = "xin chao ban"

    male = _tts_cache_key("edge|vi-VN-NamMinhNeural|+12%|+4Hz", text)
    female = _tts_cache_key("edge|vi-VN-HoaiMyNeural|+12%|+4Hz", text)
    slower = _tts_cache_key("edge|vi-VN-NamMinhNeural|+10%|+4Hz", text)

    assert male != female
    assert male != slower


def test_subtitle_document_from_timed_tts_segments_matches_segment_windows():
    segments = [
        (1, 0, 1200, "xin chao"),
        (1, 1200, 2600, "ban khoe khong"),
    ]

    document = _subtitle_document_from_timed_tts_segments(segments, language="vi")

    assert document.language == "vi"
    assert len(document.lines) == 2
    assert document.lines[0].text == "xin chao"
    assert document.lines[1].start_ms == 1200
    assert document.lines[1].end_ms == 2600


def test_build_atempo_filter_chain_splits_large_speed_ratio():
    chain = _build_atempo_filter_chain(2.75)

    assert chain == "atempo=2.000000,atempo=1.375000"


class _FakeTimedTtsProbe:
    def __init__(self, durations: dict[str, float]):
        self.durations = durations

    def duration(self, path: str) -> float:
        return self.durations.get(path, 0.0)


class _FakeTimedTtsMixer:
    def __init__(self, durations: dict[str, float] | None = None):
        self.config = SimpleNamespace(ffmpeg_path="ffmpeg-test")
        self.media_probe = _FakeTimedTtsProbe(durations or {})
        self.commands: list[list[str]] = []

    def _run_ffmpeg_audio_command(self, command: list[str], *, on_log=None, error_message: str) -> None:
        del on_log, error_message
        self.commands.append(command)
        output = Path(command[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"RIFF" + b"0" * 128)
        if "-filter:a" in command:
            input_path = command[command.index("-i") + 1]
            source_duration = self.media_probe.durations.get(input_path, 0.0)
            self.media_probe.durations[str(output)] = min(source_duration, 1.0)


def test_timed_tts_batch_accepts_speed_ratio_field(tmp_path):
    mixer = _FakeTimedTtsMixer()
    first = tmp_path / "line_1.mp3"
    second = tmp_path / "line_2.mp3"
    first.write_bytes(b"mp3")
    second.write_bytes(b"mp3")

    MainWindow._mix_timed_tts_batch(
        mixer,
        [(first, 100, 900, 0.8, 1.0), (second, 1200, 2100, 0.9, 1.35)],
        tmp_path / "voice.wav",
    )

    command_text = " ".join(mixer.commands[-1])
    assert "-i" in mixer.commands[-1]
    assert "adelay=100|100" in command_text
    assert "adelay=1200|1200" in command_text


def test_fit_timed_tts_audio_returns_speed_ratio_after_atempo(tmp_path):
    source = tmp_path / "line.mp3"
    source.write_bytes(b"mp3")
    mixer = _FakeTimedTtsMixer({str(source): 2.5})

    adjusted_path, fitted_duration, speed_ratio = MainWindow._fit_timed_tts_audio_to_target(
        mixer,
        source,
        target_duration=1.0,
        label="line 1",
    )

    command_text = " ".join(mixer.commands[-1])
    assert adjusted_path.name == "line_fit_1000ms.wav"
    assert fitted_duration == 1.0
    assert speed_ratio == 2.5
    assert "atempo=2.000000,atempo=1.250000" in command_text


def test_auto_segment_tts_bridge_writes_translated_segments_and_uses_core_pipeline(monkeypatch, tmp_path):
    class FakeSegmentTtsResult:
        full_voice_track = str(tmp_path / "voice_timed.wav")
        voice_timeline_json = str(tmp_path / "voice_timeline.json")
        entries = []
        success_count = 1
        failed_count = 0
        long_count = 0

    class FakeCoreTtsPipeline:
        def __init__(self, tts_service, ffmpeg, builder):
            self.tts_service = tts_service
            self.ffmpeg = ffmpeg
            self.builder = builder

        def generate_from_translated_segments_json(self, translated_segments_json, output_dir, **kwargs):
            calls.append(
                {
                    "translated_segments_json": translated_segments_json,
                    "output_dir": output_dir,
                    "kwargs": kwargs,
                    "tts_service": self.tts_service,
                }
            )
            Path(FakeSegmentTtsResult.full_voice_track).write_bytes(b"RIFF" + b"0" * 256)
            Path(FakeSegmentTtsResult.voice_timeline_json).write_text('{"segments":[]}', encoding="utf-8")
            return FakeSegmentTtsResult()

    calls: list[dict] = []
    monkeypatch.setattr("app.ui.main_window.CoreSegmentTtsPipeline", FakeCoreTtsPipeline)
    window = SimpleNamespace(
        config=SimpleNamespace(ffmpeg_path="ffmpeg-test", ffprobe_path="ffprobe-test"),
        _global_stop_event=SimpleNamespace(is_set=lambda: False),
        _checkpoint_global_control=lambda: None,
    )

    source = SubtitleDocument([SubtitleLine(1, 100, 1200, "hello there")], language="en")
    target = SubtitleDocument([SubtitleLine(1, 100, 1200, "xin chao ban")], language="vi")

    result = MainWindow._synthesize_segment_tts_document_audio(
        window,
        object(),
        source,
        target,
        tmp_path / "tts",
        tmp_path / "voice_timed.wav",
        "vi-VN-NamMinhNeural",
        "+12%",
        "+4Hz",
        target_language="vi",
        on_log=None,
    )

    assert result["output_path"] == str(tmp_path / "voice_timed.wav")
    assert result["voice_timeline_json"] == str(tmp_path / "voice_timeline.json")
    assert calls
    translated_json = Path(calls[0]["translated_segments_json"])
    payload = json.loads(translated_json.read_text(encoding="utf-8"))
    assert payload["segments"][0]["start_time"] == 0.1
    assert payload["segments"][0]["translated_text"] == "xin chao ban"
    assert calls[0]["kwargs"]["reuse_cache"] is True


def test_auto_segment_tts_bridge_continues_when_one_translated_segment_fails(monkeypatch, tmp_path):
    class FakeTranslatedSegment:
        def __init__(self, status: str, translated_text: str, original_text: str, start: float, end: float):
            self.status = status
            self.translated_text = translated_text
            self.original_text = original_text
            self.start_time = start
            self.end_time = end

    class FakeTranslatedResult:
        failed_count = 1
        ok_count = 1
        segment_count = 2
        segments = [
            FakeTranslatedSegment("failed", "", "I", 0.1, 0.6),
            FakeTranslatedSegment("ok", "xin chao", "hello", 0.8, 1.6),
        ]

    class FakeSegmentTtsResult:
        full_voice_track = str(tmp_path / "voice_timed.wav")
        voice_timeline_json = str(tmp_path / "voice_timeline.json")
        success_count = 1
        failed_count = 1
        segment_count = 2

    class FakeCoreTtsPipeline:
        def __init__(self, *_args):
            pass

        def generate_from_translated_segments_json(self, translated_segments_json, output_dir, **kwargs):
            calls.append(
                {"translated_segments_json": translated_segments_json, "output_dir": output_dir, "kwargs": kwargs}
            )
            Path(FakeSegmentTtsResult.full_voice_track).write_bytes(b"RIFF" + b"0" * 256)
            Path(FakeSegmentTtsResult.voice_timeline_json).write_text('{"segments":[]}', encoding="utf-8")
            return FakeSegmentTtsResult()

    def fake_save_translated_track_as_segments(*args, **kwargs):
        Path(args[2]).write_text('{"segments":[]}', encoding="utf-8")
        return FakeTranslatedResult()

    calls: list[dict] = []
    logs: list[str] = []
    monkeypatch.setattr("app.ui.main_window.save_translated_track_as_segments", fake_save_translated_track_as_segments)
    monkeypatch.setattr("app.ui.main_window.CoreSegmentTtsPipeline", FakeCoreTtsPipeline)
    window = SimpleNamespace(
        config=SimpleNamespace(ffmpeg_path="ffmpeg-test", ffprobe_path="ffprobe-test"),
        _global_stop_event=SimpleNamespace(is_set=lambda: False),
        _checkpoint_global_control=lambda: None,
    )

    source = SubtitleDocument([SubtitleLine(1, 100, 600, "I"), SubtitleLine(2, 800, 1600, "hello")], language="en")
    target = SubtitleDocument([SubtitleLine(1, 100, 600, "Tôi"), SubtitleLine(2, 800, 1600, "xin chao")], language="vi")

    result = MainWindow._synthesize_segment_tts_document_audio(
        window,
        object(),
        source,
        target,
        tmp_path / "tts_partial",
        tmp_path / "voice_timed.wav",
        "vi-VN-NamMinhNeural",
        "+12%",
        "+4Hz",
        target_language="vi",
        on_log=logs.append,
    )

    assert result["output_path"] == str(tmp_path / "voice_timed.wav")
    assert calls
    assert any("bo qua 1/2 segment" in line for line in logs)


def test_auto_localization_decision_rejects_ui_fragment_and_writes_artifact(tmp_path):
    helper = getattr(main_window_module, "_write_auto_localization_decision", None)
    assert helper is not None

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 3.0,
                        "duration": 3.0,
                        "original_text": "Santa is coming to town tomorrow morning at 10.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 3.0,
                        "duration": 3.0,
                        "original_text": "Santa is coming to town tomorrow morning at 10.",
                        "full_vi": "Sang mai 10 gio, Noel den trong thi tran.",
                        "spoken_vi": "Trong thi tran",
                        "subtitle_vi": "Trong thi tran",
                        "translated_text": "Trong thi tran",
                        "status": "ok",
                        "needs_review": False,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    voice_json = tmp_path / "voice_timeline.json"
    voice_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 3.0,
                        "duration": 3.0,
                        "raw_duration": 1.1,
                        "final_duration": 3.0,
                        "status": "ok",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    srt_path = tmp_path / "target.srt"
    srt_path.write_text("1\n00:00:00,000 --> 00:00:03,000\nTrong thi tran\n\n", encoding="utf-8")
    output_video = tmp_path / "render.mp4"
    output_video.write_bytes(b"mp4")

    decision = helper(
        output_video=output_video,
        transcript_segments_json=transcript_json,
        translated_segments_json=translated_json,
        voice_timeline_json=voice_json,
        subtitle_srt=srt_path,
        subtitle_ass=None,
        text_region_timeline_json=None,
        text_removal_report_json=None,
        render_report={
            "blocking_errors": [],
            "subtitle_original_removed_score": 96.0,
            "resolution_match": True,
            "fps_match": True,
            "audio_exists": True,
            "total_score": 98.0,
        },
        require_tts=True,
        provider_name="ninerouter",
    )

    artifact_path = Path(decision["path"])
    assert decision["final_decision"] == "reject"
    assert artifact_path.exists()
    assert json.loads(artifact_path.read_text(encoding="utf-8"))["final_decision"] == "reject"


def test_auto_localization_decision_marks_literal_fallback_as_draft(tmp_path):
    helper = getattr(main_window_module, "_write_auto_localization_decision", None)
    assert helper is not None

    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0001",
                        "start_time": 0.0,
                        "end_time": 2.0,
                        "duration": 2.0,
                        "original_text": "Good morning.",
                        "full_vi": "Chao buoi sang.",
                        "spoken_vi": "Chao buoi sang.",
                        "subtitle_vi": "Chao buoi sang.",
                        "translated_text": "Chao buoi sang.",
                        "status": "ok",
                        "needs_review": False,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    output_video = tmp_path / "render.mp4"
    output_video.write_bytes(b"mp4")

    decision = helper(
        output_video=output_video,
        transcript_segments_json=None,
        translated_segments_json=translated_json,
        voice_timeline_json=None,
        subtitle_srt=None,
        subtitle_ass=None,
        text_region_timeline_json=None,
        text_removal_report_json=None,
        render_report={
            "blocking_errors": [],
            "subtitle_original_removed_score": 96.0,
            "resolution_match": True,
            "fps_match": True,
            "audio_exists": True,
            "total_score": 96.0,
        },
        require_tts=False,
        provider_name="google_web",
    )

    assert decision["final_decision"] == "draft"
    assert decision["quality"] == "draft"
    assert "literal_or_machine_translation_fallback" in decision["stage_results"]["translation_routing"]["issues"]


def test_auto_workflow_flags_rejected_localization_without_stopping_output(tmp_path):
    helper = getattr(main_window_module, "_raise_if_auto_localization_rejected", None)
    assert helper is not None

    output_video = tmp_path / "bad_output.mp4"
    output_video.write_bytes(b"mp4")
    eval_report = {
        "path": str(tmp_path / "bad_output_eval_report.json"),
        "localization_decision": {
            "final_decision": "reject",
            "reasons": [
                "translation: Segments failed translation: seg_0003.",
                "rewrite: Duration-aware text is dangling or fragmentary.",
            ],
        },
    }

    rejected = helper(eval_report, output_video)

    assert rejected is True
    assert output_video.exists()


def test_auto_pre_render_localization_gate_returns_reject_decision_for_retry(tmp_path):
    helper = getattr(main_window_module, "_raise_if_auto_pre_render_localization_blocked", None)
    assert helper is not None

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0003",
                        "start_time": 3.19,
                        "end_time": 4.91,
                        "duration": 1.72,
                        "original_text": "My father was also a policeman.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0003",
                        "start_time": 3.19,
                        "end_time": 4.91,
                        "duration": 1.72,
                        "original_text": "My father was also a policeman.",
                        "full_vi": "",
                        "spoken_vi": "",
                        "subtitle_vi": "",
                        "translated_text": "",
                        "status": "failed",
                        "needs_review": True,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    voice_json = tmp_path / "voice_timeline.json"
    voice_json.write_text(json.dumps({"segments": []}, ensure_ascii=False), encoding="utf-8")
    output_video = tmp_path / "would_render.mp4"

    decision = helper(
        output_video=output_video,
        transcript_segments_json=transcript_json,
        translated_segments_json=translated_json,
        voice_timeline_json=voice_json,
        subtitle_srt=None,
        subtitle_ass=None,
        text_region_timeline_json=None,
        text_removal_report_json=None,
        require_tts=True,
        provider_name="gemini",
    )

    assert decision["final_decision"] == "reject"
    assert "seg_0003" in str(decision.get("reasons") or decision.get("segments") or "")
    assert not output_video.exists()


def test_auto_pre_tts_localization_gate_returns_reject_decision_for_retry(tmp_path):
    helper = getattr(main_window_module, "_raise_if_auto_pre_tts_localization_blocked", None)
    assert helper is not None

    transcript_json = tmp_path / "transcript_segments.json"
    transcript_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0004",
                        "start_time": 11.39,
                        "end_time": 12.57,
                        "duration": 1.18,
                        "original_text": "Rose, listen to me. I can explain.",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0004",
                        "start_time": 11.39,
                        "end_time": 12.57,
                        "duration": 1.18,
                        "original_text": "Rose, listen to me. I can explain.",
                        "full_vi": "Rose, nghe anh noi. Anh co the giai thich.",
                        "spoken_vi": "Rose",
                        "subtitle_vi": "Rose",
                        "translated_text": "Rose",
                        "status": "ok",
                        "needs_review": False,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    output_video = tmp_path / "would_render.mp4"

    decision = helper(
        output_video=output_video,
        transcript_segments_json=transcript_json,
        translated_segments_json=translated_json,
        provider_name="gemini",
    )

    assert decision["final_decision"] == "reject"
    assert "seg_0004" in str(decision.get("segments") or "")
    assert not output_video.exists()
    assert Path(tmp_path / "would_render_localization_decision.json").exists()


def test_auto_pre_tts_localization_gate_does_not_block_tts_alignment_review(tmp_path):
    helper = getattr(main_window_module, "_raise_if_auto_pre_tts_localization_blocked", None)
    assert helper is not None

    translated_json = tmp_path / "translated_segments.json"
    translated_json.write_text(
        json.dumps(
            {
                "segments": [
                    {
                        "id": "seg_0002",
                        "start_time": 8.07,
                        "end_time": 8.63,
                        "duration": 0.56,
                        "original_text": "I'm... roughly.",
                        "full_vi": "Khoang do.",
                        "spoken_vi": "Khoang do.",
                        "subtitle_vi": "Khoang do.",
                        "translated_text": "Khoang do.",
                        "actual_tts_duration": 0.9,
                        "status": "ok",
                        "needs_review": True,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    decision = helper(
        output_video=tmp_path / "would_render.mp4",
        transcript_segments_json=None,
        translated_segments_json=translated_json,
        provider_name="gemini",
    )

    assert decision["final_decision"] == "draft"
    assert decision["stage_results"]["tts_alignment"]["status"] == "ok"


def test_on_auto_subtitle_finished_does_not_mark_draft_as_complete(tmp_path):
    class _FakeResultTab:
        def __init__(self):
            self.result = ("", "")
            self.voice_path = ""
            self.subtitle_path = ""
            self.analysis = ("", "")

        def set_busy(self, *_args, **_kwargs):
            return None

        def set_result(self, output_path: str, detail: str = ""):
            self.result = (output_path, detail)

        def set_voice_path(self, path: str):
            self.voice_path = path

        def set_subtitle_path(self, path: str):
            self.subtitle_path = path

        def set_video_analysis_summary(self, summary: str = "", metadata_path: str = ""):
            self.analysis = (summary, metadata_path)

    class _FakeSubtitleTab:
        def __init__(self):
            self.loaded = None

        def load_document(self, document, saved_path):
            self.loaded = (document, saved_path)

    class _FakeTranslateTab:
        def __init__(self):
            self.loaded = None

        def set_result_document(self, document, provider="", saved_path=""):
            self.loaded = (document, provider, saved_path)

    logs: list[str] = []
    auto_tab = _FakeResultTab()
    overlay_tab = _FakeResultTab()
    render_tab = _FakeResultTab()
    subtitle_tab = _FakeSubtitleTab()
    translate_tab = _FakeTranslateTab()

    window = SimpleNamespace(
        _release_worker=lambda _worker: None,
        _subtitle_render_running=True,
        auto_workflow_tab=auto_tab,
        overlay_subtitle_tab=overlay_tab,
        render_tab=render_tab,
        subtitle_tab=subtitle_tab,
        translate_tab=translate_tab,
        tts_tab=SimpleNamespace(set_audio_result=lambda **_kwargs: None),
        log_panel=SimpleNamespace(set_progress=lambda *_args, **_kwargs: None),
        current_video_path=str(tmp_path / "source.mp4"),
        log=lambda message: logs.append(message),
    )

    result = {
        "source_video": str(tmp_path / "source.mp4"),
        "output": str(tmp_path / "draft.mp4"),
        "document": SubtitleDocument([SubtitleLine(1, 0, 1000, "xin chao")], language="vi"),
        "srt_path": str(tmp_path / "draft.srt"),
        "ass_path": str(tmp_path / "draft.ass"),
        "provider": "google_web",
        "translation_language": "Tiếng Việt",
        "localization_decision": {
            "final_decision": "draft",
            "status": "needs_review",
            "quality": "draft",
            "reasons": ["translation_routing: literal_or_machine_translation_fallback"],
        },
        "localization_decision_path": str(tmp_path / "draft_localization_decision.json"),
    }

    MainWindow._on_auto_subtitle_finished(window, result, object())

    assert logs
    assert "hoàn tất" not in logs[-1].casefold()
    assert "draft" in logs[-1].casefold()
    assert "Localization gate" in auto_tab.result[1]
    assert "draft" in auto_tab.result[1].casefold()


def test_on_auto_subtitle_finished_auto_starts_batch_retry_on_reject(monkeypatch, tmp_path):
    class _FakeResultTab:
        def __init__(self):
            self.result = ("", "")
            self.voice_path = ""
            self.subtitle_path = ""
            self.analysis = ("", "")

        def set_busy(self, *_args, **_kwargs):
            return None

        def set_result(self, output_path: str, detail: str = ""):
            self.result = (output_path, detail)

        def set_voice_path(self, path: str):
            self.voice_path = path

        def set_subtitle_path(self, path: str):
            self.subtitle_path = path

        def set_video_analysis_summary(self, summary: str = "", metadata_path: str = ""):
            self.analysis = (summary, metadata_path)

    class _FakeSubtitleTab:
        def load_document(self, _document, _saved_path):
            return None

    class _FakeTranslateTab:
        def set_result_document(self, _document, provider="", saved_path=""):
            return None

    source = tmp_path / "source.mp4"
    source.write_bytes(b"video")
    retry_out = tmp_path / "retry_out"
    started: list[tuple[dict, bool]] = []
    logs: list[str] = []

    auto_tab = _FakeResultTab()
    auto_tab.selected_batch_options_payload = lambda: {
        "output_folder": str(retry_out),
        "max_parallel_videos": 2,
        "max_retry": 4,
        "quality_threshold": 85,
        "speed_ratio_threshold": 5.0,
        "use_saved_workflow_config": True,
        "evaluate_quality": True,
        "optimize_quality": True,
        "evaluate_speed": True,
        "optimize_speed": True,
    }

    monkeypatch.setattr(main_window_module.QTimer, "singleShot", lambda _delay, callback: callback())

    window = SimpleNamespace(
        _release_worker=lambda _worker: None,
        _subtitle_render_running=True,
        _batch_auto_running=False,
        auto_workflow_tab=auto_tab,
        overlay_subtitle_tab=_FakeResultTab(),
        render_tab=_FakeResultTab(),
        subtitle_tab=_FakeSubtitleTab(),
        translate_tab=_FakeTranslateTab(),
        tts_tab=SimpleNamespace(set_audio_result=lambda **_kwargs: None),
        log_panel=SimpleNamespace(set_progress=lambda *_args, **_kwargs: None),
        config=SimpleNamespace(output_dir=str(tmp_path / "outputs")),
        current_video_path=str(source),
        log=lambda message: logs.append(message),
        run_batch_auto_workflow=lambda payload, lane_panel=False: started.append((payload, lane_panel)),
    )

    result = {
        "source_video": str(source),
        "output": str(tmp_path / "draft.mp4"),
        "document": SubtitleDocument([SubtitleLine(1, 0, 1000, "xin chao")], language="vi"),
        "srt_path": str(tmp_path / "draft.srt"),
        "ass_path": str(tmp_path / "draft.ass"),
        "provider": "gemini",
        "translation_language": "Tiếng Việt",
        "localization_decision": {
            "final_decision": "reject",
            "reasons": ["translation: Segments failed translation: seg_0003."],
        },
        "localization_decision_path": str(tmp_path / "draft_localization_decision.json"),
    }

    MainWindow._on_auto_subtitle_finished(window, result, object())

    assert started
    payload, lane_panel = started[0]
    assert lane_panel is True
    assert payload["input_videos"] == [str(source)]
    assert payload["input_folder"] == str(tmp_path)
    assert payload["output_folder"] == str(retry_out)
    assert payload["max_parallel_videos"] == 1
    assert payload["max_retry"] == 4
    assert any("auto retry" in line.casefold() for line in logs)

def test_subtitle_document_from_translated_segments_result_uses_shortened_tts_text():
    result = SimpleNamespace(
        segments=[
            SimpleNamespace(
                start_time=3.11,
                end_time=5.89,
                translated_text="Em đã đi được xa đến thế",
                original_text="as far as you've come, you've faced your trauma.",
                status="ok",
            ),
            SimpleNamespace(
                start_time=16.75,
                end_time=17.67,
                translated_text="Nhìn em hôm",
                original_text="Look at you today.",
                status="ok",
            ),
        ]
    )

    document = _subtitle_document_from_translated_segments_result(result, language="vi")

    assert [line.text for line in document.lines] == ["Em đã đi được xa đến thế", "Nhìn em hôm"]
    assert document.lines[0].start_ms == 3110
    assert document.lines[0].end_ms == 5890


def test_subtitle_document_from_translated_segments_result_skips_failed_segments():
    result = SimpleNamespace(
        segments=[
            SimpleNamespace(
                start_time=0.1,
                end_time=0.6,
                translated_text="",
                original_text="I",
                status="failed",
            ),
            SimpleNamespace(
                start_time=0.8,
                end_time=1.6,
                translated_text="Xin chao",
                original_text="Hello.",
                status="ok",
            ),
        ]
    )

    document = _subtitle_document_from_translated_segments_result(result, language="vi")

    assert [line.text for line in document.lines] == ["Xin chao"]
    assert document.lines[0].index == 1


def test_overlay_subtitle_tab_tracks_sources_and_options(qapp):
    tab = OverlaySubtitleTab()

    tab.set_current_video(r"C:\videos\movie.mp4")
    tab.set_subtitle_path(r"C:\videos\movie.ass")
    tab.set_voice_path(r"C:\videos\voice.mp3")
    qapp.processEvents()

    payload = tab.options_payload()
    assert tab.current_video_path.endswith("movie.mp4")
    assert tab.subtitle_path.endswith("movie.ass")
    assert tab.voice_path.endswith("voice.mp3")
    assert payload["burn_subtitle"]
    assert payload["cover_old_subtitle"]
    assert payload["render_speed"] == "balanced"
    assert payload["aspect_ratio"] == "9:16"
    assert payload["target_width"] == 1080
    assert payload["target_height"] == 1920
    assert "translate_if_needed" not in payload
    assert payload["ocr_mask_enabled"] is True
    assert payload["ocr_target_language"] == ""
    assert payload["ocr_sample_count"] == 8
    assert payload["ocr_scan_every_frame"] is False
    assert payload["ocr_min_confidence"] == 45.0
    assert payload["ocr_blur_strength"] == 34
    assert payload["ocr_tesseract_path"] == ""


def test_render_tab_exposes_ocr_mask_payload(qapp):
    tab = RenderTab()

    payload = tab.options_payload()
    assert payload["export_quality"] == "balanced"
    assert payload["blur_enabled"] is True
    assert payload["manual_blur_enabled"] is False
    assert payload["ocr_mask_enabled"] is True
    assert payload["ocr_target_language"] == ""
    assert payload["ocr_sample_count"] == 6
    assert payload["ocr_scan_every_frame"] is False
    assert payload["ocr_min_confidence"] == 45.0
    assert payload["ocr_blur_strength"] == 12
    assert payload["ocr_tesseract_path"] == ""
    assert tab.ocr_mask_enabled.text() == "Dò chữ lạ và blur đúng vị trí"
    assert tab.action_buttons["preview"].text() == "Render thử 10 giây"

    tab.blur_old.setChecked(True)
    tab.ocr_target_language.setCurrentIndex(tab.ocr_target_language.findData("vi"))
    tab.ocr_sample_count.setValue(9)
    tab.ocr_min_confidence.setValue(55)
    tab.ocr_tesseract_path.setText(r"C:\OCR\tesseract.exe")
    qapp.processEvents()

    payload = tab.options_payload()
    assert payload["manual_blur_enabled"] is True
    assert payload["blur_enabled"] is True
    assert payload["ocr_target_language"] == "vi"
    assert payload["ocr_sample_count"] == 9
    assert payload["ocr_scan_every_frame"] is False
    assert payload["ocr_min_confidence"] == 55.0
    assert payload["ocr_tesseract_path"] == r"C:\OCR\tesseract.exe"


def test_video_selector_tracks_multiple_videos(qapp):
    selector = VideoSelectorWidget()
    selected: list[str] = []
    changed: list[list[str]] = []

    selector.current_video_changed.connect(selected.append)
    selector.video_list_changed.connect(changed.append)
    selector.set_videos([r"C:\videos\a.mp4", r"C:\videos\b.mp4"], r"C:\videos\b.mp4", emit=True)
    qapp.processEvents()

    assert selector.videos() == [r"C:\videos\a.mp4", r"C:\videos\b.mp4"]
    assert selector.selected_video().endswith("b.mp4")
    assert selected[-1].endswith("b.mp4")
    assert len(changed[-1]) == 2


def test_editor_tools_tab_keeps_nested_tabs_alive(qapp):
    auto = AddSubtitleTab()
    subtitle = SubtitleTab()
    translate = TranslateTab()
    tts = TtsTab()
    nghitts = NghiTtsTab(AppConfig())
    overlay = OverlaySubtitleTab()
    parent = EditorToolsTab(
        [
            ("Làm tự động", auto),
            ("Vietsub / SRT", subtitle),
            ("Dịch / Viết lại", translate),
            ("Lồng tiếng", tts),
            ("NGHI-TTS / Offline", nghitts),
            ("Đè phụ đề", overlay),
        ]
    )

    subtitle.set_current_video(r"C:\videos\movie.mp4")
    parent.tabs.setCurrentIndex(1)
    parent.tabs.setCurrentIndex(0)
    qapp.processEvents()

    assert parent.tabs.count() == 6
    assert subtitle.current_video_path.endswith("movie.mp4")
    assert parent.tabs.tabText(0) == "Làm tự động"
    assert parent.tabs.tabText(1) == "Vietsub / SRT"
    assert parent.tabs.tabText(4) == "NGHI-TTS / Offline"
    assert parent.tabs.tabText(5) == "Đè phụ đề"
