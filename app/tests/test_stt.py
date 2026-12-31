from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

from app.core.services.asr_service import FasterWhisperAsrService
from app.core.stt import (
    SpeechToTextService,
    _ensure_device_can_run_model,
    _requires_preloaded_model,
    _transcription_options,
)
from app.core.stt_presets import (
    DEFAULT_STT_PRESET,
    STT_PRESET_AUTO,
    STT_PRESET_LARGE_V3,
    STT_PRESET_LARGE_V3_TURBO,
    STT_PRESET_MEDIUM,
    STT_PRESET_SMALL,
    resolve_stt_runtime_plan,
)
from app.core.subtitle import SubtitleDocument, SubtitleProcessor


def test_stt_allows_small_models_to_download_on_first_run():
    assert not _requires_preloaded_model("base")
    assert not _requires_preloaded_model("small")


def test_stt_allows_builtin_large_models_to_download_or_fallback(tmp_path: Path):
    assert not _requires_preloaded_model("large-v3")
    assert not _requires_preloaded_model("large-v3-turbo")
    assert not _requires_preloaded_model("distil-whisper/distil-large-v3")
    assert _requires_preloaded_model("Systran/faster-whisper-large-v3")
    local_model_dir = tmp_path / "local-whisper"
    local_model_dir.mkdir()
    assert not _requires_preloaded_model(str(local_model_dir))


def test_stt_allows_large_model_on_cpu_with_int8_fallback(monkeypatch):
    monkeypatch.setattr("app.core.stt._has_cuda_device", lambda: False)

    _ensure_device_can_run_model("large-v3", "auto")
    _ensure_device_can_run_model("small", "auto")
    _ensure_device_can_run_model("large-v3", "cuda")
    plan = resolve_stt_runtime_plan("large-v3-turbo", device="cpu", has_cuda=False)
    assert plan.model == "large-v3-turbo"
    assert plan.compute_types == ("int8",)


def test_stt_uses_quality_transcription_defaults():
    base_options = _transcription_options("base", "en")
    small_options = _transcription_options("small", "en")

    assert base_options["beam_size"] == 5
    assert base_options["condition_on_previous_text"] is False
    assert base_options["word_timestamps"] is True
    assert base_options["task"] == "transcribe"
    assert small_options["beam_size"] == 5
    assert small_options["condition_on_previous_text"] is False
    assert small_options["vad_parameters"] == {"min_silence_duration_ms": 500, "speech_pad_ms": 300}


def test_stt_keeps_word_timestamps_for_small_model_on_short_audio():
    plan = resolve_stt_runtime_plan("small", language="en", audio_duration_seconds=30.0, device="cpu", has_cuda=False)
    small_options = _transcription_options("small", "en", plan=plan)

    assert small_options["word_timestamps"] is True


def test_stt_uses_chinese_transcription_defaults():
    zh_options = _transcription_options(
        "medium", "zh", plan=resolve_stt_runtime_plan("medium", language="zh", device="cpu", has_cuda=False)
    )

    assert zh_options["beam_size"] == 5
    assert zh_options["best_of"] == 5
    assert zh_options["condition_on_previous_text"] is False
    assert zh_options["task"] == "transcribe"
    assert zh_options["no_speech_threshold"] == 0.6


def test_distil_preset_warns_for_non_english_language():
    plan = resolve_stt_runtime_plan("distil-large-v3", language="vi", device="cpu", has_cuda=False)

    assert plan.model == "distil-large-v3"
    assert "tiếng Anh" in plan.warning
    assert plan.compute_types == ("int8",)


def test_chinese_runtime_plan_prefers_large_models():
    auto_cuda = resolve_stt_runtime_plan(STT_PRESET_AUTO, language="zh", device="auto", has_cuda=True, cpu_count=16)
    auto_cpu = resolve_stt_runtime_plan(STT_PRESET_AUTO, language="zh", device="cpu", has_cuda=False, cpu_count=12)
    auto_weak_cpu = resolve_stt_runtime_plan(STT_PRESET_AUTO, language="zh", device="cpu", has_cuda=False, cpu_count=4)
    forced_light = resolve_stt_runtime_plan("base", language="zh", device="cpu", has_cuda=False, cpu_count=4)
    turbo = resolve_stt_runtime_plan(
        STT_PRESET_LARGE_V3_TURBO, language="zh", device="cpu", has_cuda=False, cpu_count=8
    )
    large = resolve_stt_runtime_plan(STT_PRESET_LARGE_V3, language="zh", device="cpu", has_cuda=False, cpu_count=8)

    assert auto_cuda.model == STT_PRESET_LARGE_V3
    assert auto_cuda.model_candidates == (STT_PRESET_LARGE_V3, STT_PRESET_LARGE_V3_TURBO, STT_PRESET_MEDIUM)
    assert auto_cpu.model == STT_PRESET_LARGE_V3_TURBO
    assert auto_cpu.beam_size == 5
    assert auto_weak_cpu.model == STT_PRESET_MEDIUM
    assert forced_light.model == STT_PRESET_MEDIUM
    assert forced_light.model_candidates == (STT_PRESET_MEDIUM,)
    assert turbo.model_candidates == (STT_PRESET_LARGE_V3_TURBO, STT_PRESET_LARGE_V3, STT_PRESET_MEDIUM)
    assert large.model_candidates == (STT_PRESET_LARGE_V3, STT_PRESET_LARGE_V3_TURBO, STT_PRESET_MEDIUM)


def test_chinese_runtime_plan_keeps_explicit_small_model():
    plan = resolve_stt_runtime_plan("small", language="zh", device="cpu", has_cuda=False, cpu_count=12)

    assert plan.model == STT_PRESET_SMALL
    assert plan.model_candidates == (STT_PRESET_SMALL, "base")

def test_transcribe_video_reuses_cached_16k_audio(monkeypatch, tmp_path):
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"video bytes with audio")
    temp_audio = tmp_path / "temp.wav"
    cache_dir = tmp_path / "stt_cache"
    extract_calls: list[tuple[str, str]] = []
    transcribed_audio: list[str] = []

    monkeypatch.setattr("app.core.stt.FfmpegService.probe_video", lambda self, path, require_audio=False: object())

    def fake_extract(self, input_path, output_path, *, sample_rate=16000, cancel_event=None, on_log=None):
        del self, sample_rate, cancel_event, on_log
        extract_calls.append((input_path, output_path))
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"RIFF" + b"0" * 256)
        return output_path

    def fake_transcribe(self, audio_path, **kwargs):
        del kwargs
        transcribed_audio.append(audio_path)
        return SubtitleDocument([], language="vi")

    monkeypatch.setattr("app.core.stt.AudioProcessor.extract_audio", fake_extract)
    monkeypatch.setattr(SpeechToTextService, "transcribe", fake_transcribe)

    service = SpeechToTextService()
    first_logs: list[str] = []
    second_logs: list[str] = []
    service.transcribe_video(str(video), str(temp_audio), cache_dir=str(cache_dir), on_log=first_logs.append)
    service.transcribe_video(str(video), str(temp_audio), cache_dir=str(cache_dir), on_log=second_logs.append)

    assert len(extract_calls) == 1
    assert len(transcribed_audio) == 2
    assert transcribed_audio[0] == transcribed_audio[1]
    assert any("cache audio" in line for line in second_logs)


def test_stt_falls_back_to_cpu_int8_when_cuda_model_load_fails(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF" + b"0" * 256)
    model_devices: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            del model_name
            model_devices.append(str(kwargs["device"]))
            if kwargs["device"] == "cuda":
                raise RuntimeError("CUDA driver unavailable")
            assert kwargs["compute_type"] == "int8"

        def transcribe(self, audio_path, **kwargs):
            del audio_path, kwargs
            return [SimpleNamespace(start=0.0, end=1.0, text=" hello")], SimpleNamespace(duration=1.0, language="en")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    service = SpeechToTextService(model_name="small", device="cuda")
    progress: list[int] = []
    document = service.transcribe(str(audio), on_progress=progress.append)

    assert model_devices == ["cuda", "cpu"]
    assert service.last_runtime_device == "cpu"
    assert service.last_compute_type == "int8"
    assert document.language == "en"
    assert document.lines[0].text == "hello"
    assert progress[-1] == 100


def test_stt_falls_back_to_lighter_model_when_turbo_load_fails(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF" + b"0" * 256)
    loaded_models: list[str] = []
    logs: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            del kwargs
            loaded_models.append(str(model_name))
            if str(model_name) == "large-v3-turbo":
                raise RuntimeError("model download failed")

        def transcribe(self, audio_path, **kwargs):
            del audio_path
            assert kwargs["language"] == "en"
            assert kwargs["beam_size"] == 3
            assert kwargs["best_of"] == 3
            assert kwargs["condition_on_previous_text"] is False
            assert kwargs["word_timestamps"] is True
            return [SimpleNamespace(start=0.0, end=1.0, text=" fast slang")], SimpleNamespace(
                duration=1.0, language="en"
            )

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    service = SpeechToTextService(model_name=DEFAULT_STT_PRESET, device="cpu")
    document = service.transcribe(str(audio), language="en", on_log=logs.append)

    assert loaded_models[:2] == ["large-v3-turbo", "medium"]
    assert service.last_model_used == "medium"
    assert service.last_fallback_used is True
    assert document.language == "en"
    assert document.lines[0].text == "fast slang"
    assert any("[STT] fallback=true" in line for line in logs)


def test_stt_writes_standard_transcript_segments_json(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    output_json = tmp_path / "transcript_segments.json"
    audio.write_bytes(b"RIFF" + b"0" * 256)

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            del model_name, kwargs

        def transcribe(self, audio_path, **kwargs):
            del audio_path, kwargs
            return [
                SimpleNamespace(start=0.0, end=0.4, text=" Xin", confidence=0.9),
                SimpleNamespace(start=0.5, end=0.9, text=" chao", confidence=0.8),
            ], SimpleNamespace(duration=1.0, language="vi")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    document = SpeechToTextService(model_name="small", device="cpu").transcribe(
        str(audio),
        transcript_segments_output_path=output_json,
    )
    data = json.loads(output_json.read_text(encoding="utf-8"))
    srt_path = tmp_path / "out.srt"
    SubtitleProcessor().write_srt(document, str(srt_path))
    parsed = SubtitleProcessor().load_srt(str(srt_path), language="vi")

    assert document.lines[0].text == "Xin chao"
    assert data["segments"][0]["id"] == "seg_0001"
    assert data["segments"][0]["original_text"] == "Xin chao"
    assert parsed.lines[0].start_ms == 0
    assert parsed.lines[0].end_ms == 900


def test_stt_reuses_loaded_model_for_same_runtime(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF" + b"0" * 256)
    load_count = 0

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            nonlocal load_count
            del model_name, kwargs
            load_count += 1

        def transcribe(self, audio_path, **kwargs):
            del audio_path, kwargs
            return [SimpleNamespace(start=0.0, end=1.0, text=" xin chao")], SimpleNamespace(duration=1.0, language="vi")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    SpeechToTextService(model_name="small", device="cpu").transcribe(str(audio))
    SpeechToTextService(model_name="small", device="cpu").transcribe(str(audio))

    assert load_count == 1


def test_stt_falls_back_to_cpu_int8_when_cuda_transcribe_fails(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF" + b"0" * 256)
    model_devices: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            del model_name
            self.device = str(kwargs["device"])
            model_devices.append(self.device)

        def transcribe(self, audio_path, **kwargs):
            del audio_path, kwargs
            if self.device == "cuda":
                raise RuntimeError("CUDA kernel failed")
            return [SimpleNamespace(start=0.0, end=1.0, text=" xin chao")], SimpleNamespace(duration=1.0, language="vi")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    service = SpeechToTextService(model_name="small", device="cuda")
    document = service.transcribe(str(audio))

    assert model_devices == ["cuda", "cpu"]
    assert service.last_runtime_device == "cpu"
    assert service.last_compute_type == "int8"
    assert document.language == "vi"
    assert document.lines[0].text == "xin chao"


def test_asr_service_falls_back_to_cpu_int8_when_cuda_model_load_fails(monkeypatch, tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFF" + b"0" * 256)
    model_devices: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model_name, **kwargs):
            del model_name
            model_devices.append(str(kwargs["device"]))
            if kwargs["device"] == "cuda":
                raise RuntimeError("CUDA device busy")
            assert kwargs["compute_type"] == "int8"

        def transcribe(self, audio_path, **kwargs):
            del audio_path, kwargs
            return [SimpleNamespace(start=0.0, end=1.0, text=" subtitle")], SimpleNamespace(language="en")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))

    service = FasterWhisperAsrService(model_name="small", device="cuda")
    progress: list[int] = []
    track = service.transcribe(str(audio), duration_seconds=1.0, on_progress=progress.append)

    assert model_devices == ["cuda", "cpu"]
    assert service._runtime_device == "cpu"
    assert service._runtime_compute_type == "int8"
    assert track.language == "en"
    assert track.segments[0].text == "subtitle"
    assert progress[-1] == 100
