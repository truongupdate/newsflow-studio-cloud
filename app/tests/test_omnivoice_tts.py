from __future__ import annotations

import subprocess
import types
import urllib.request
from pathlib import Path

from app.core.voice_clone_store import VoiceCloneStore
from app.providers.tts_omnivoice import (
    _PYTHON_MODEL_CACHE,
    _PYTHON_PROMPT_CACHE,
    OmniVoiceTtsProvider,
    _apply_omnivoice_tempo,
    _best_device_and_dtype,
    _finalize_omnivoice_audio,
    _merge_clone_instruct,
    _prepare_omnivoice_synth_text,
    _sanitize_omnivoice_text,
)


def test_audiocpp_request_rejects_zero_length_wav_payload(monkeypatch) -> None:
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return b"RIFF" + b"0" * 256

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: _Response())
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._ensure_audiocpp_server",
        lambda: None,
    )

    from app.providers.tts_omnivoice import _audiocpp_server_request

    try:
        _audiocpp_server_request({"model": "omnivoice-q8"})
    except RuntimeError as exc:
        assert "khong hop le" in str(exc).lower()
    else:  # pragma: no cover - assertion guard
        raise AssertionError("Expected invalid WAV response to be rejected")


def test_omnivoice_tempo_uses_safe_slowdown_floor(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    source.write_bytes(b"audio")
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        captured.append(list(command))
        target = Path(command[-1])
        target.write_bytes(b"audio")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.delenv("OMNIVOICE_MIN_TEMPO", raising=False)
    monkeypatch.setattr("app.providers.tts_omnivoice.subprocess.run", fake_run)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.valid_audio_file",
        lambda path: Path(path).exists(),
    )

    _apply_omnivoice_tempo(source, speed=0.2, ffmpeg_path="ffmpeg")

    assert "atempo=0.5000" in captured[0]


def test_omnivoice_tempo_allows_requested_130_percent(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    source.write_bytes(b"audio")
    captured: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        captured.append(list(command))
        Path(command[-1]).write_bytes(b"audio")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.delenv("OMNIVOICE_MAX_TEMPO", raising=False)
    monkeypatch.setattr("app.providers.tts_omnivoice.subprocess.run", fake_run)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.valid_audio_file",
        lambda path: Path(path).exists(),
    )

    _apply_omnivoice_tempo(source, speed=1.3, ffmpeg_path="ffmpeg")

    assert "atempo=1.3000" in captured[0]


def test_omnivoice_uses_cpu_when_cuda_memory_is_too_small(monkeypatch) -> None:
    fake_cuda = types.SimpleNamespace(
        is_available=lambda: True,
        get_device_properties=lambda _index: types.SimpleNamespace(
            total_memory=4 * 1024**3
        ),
    )
    fake_torch = types.SimpleNamespace(
        cuda=fake_cuda,
        float16="float16",
        float32="float32",
    )
    monkeypatch.delenv("OMNIVOICE_DEVICE", raising=False)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._import_optional_module",
        lambda name: fake_torch if name == "torch" else None,
    )

    assert _best_device_and_dtype() == ("cpu", "float32")


def test_omnivoice_allows_explicit_cuda_on_low_memory(monkeypatch) -> None:
    fake_cuda = types.SimpleNamespace(
        is_available=lambda: True,
        get_device_properties=lambda _index: types.SimpleNamespace(
            total_memory=4 * 1024**3
        ),
    )
    fake_torch = types.SimpleNamespace(
        cuda=fake_cuda,
        float16="float16",
        float32="float32",
    )
    monkeypatch.setenv("OMNIVOICE_DEVICE", "cuda")
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._import_optional_module",
        lambda name: fake_torch if name == "torch" else None,
    )

    assert _best_device_and_dtype() == ("cuda", "float16")


def test_omnivoice_audiocpp_backend_sends_clone_request(
    monkeypatch,
    tmp_path: Path,
) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    sample = tmp_path / "sample.wav"
    sample.write_bytes(b"RIFF" + b"0" * 256)
    store.upsert_profile(
        name="News Anchor",
        ref_audio=str(sample),
        ref_text="Xin chao cac ban.",
        language="Vietnamese",
        profile_id="news-anchor",
    )
    requests: list[dict[str, object]] = []

    def fake_request(payload: dict[str, object]) -> bytes:
        requests.append(payload)
        return b"RIFF" + b"0" * 256

    monkeypatch.setattr(
        "app.providers.tts_omnivoice._audiocpp_server_request",
        fake_request,
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._audiocpp_server_path",
        lambda: sample,
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._audiocpp_model_path",
        lambda: sample,
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.valid_audio_file",
        lambda path: Path(path).exists(),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._finalize_omnivoice_audio",
        lambda source, output, **_kwargs: str(
            Path(output).write_bytes(Path(source).read_bytes()) and output
        ),
    )
    provider = OmniVoiceTtsProvider(clone_store=store, backend="audiocpp")

    result = provider.synthesize(
        "Oman de xuat co che quan ly eo bien Hormuz.",
        str(tmp_path / "out.wav"),
        voice="omnivoice:clone:news-anchor",
        preview=True,
    )

    assert result == str(tmp_path / "out.wav")
    assert requests[0]["voice_ref"] == str(sample.resolve())
    assert requests[0]["reference_text"] == "Xin chao cac ban."
    assert requests[0]["language"] == "vi"
    assert requests[0]["seed"] == 3407
    assert requests[0]["options"] == {
        "audio_chunk_duration": 24.0,
        "audio_chunk_threshold": 28.0,
        "num_inference_steps": 32,
    }


def test_omnivoice_audiocpp_rejects_missing_reference_text(
    monkeypatch,
    tmp_path: Path,
) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    sample = tmp_path / "sample.wav"
    sample.write_bytes(b"RIFF" + b"0" * 256)
    store.upsert_profile(
        name="News Anchor",
        ref_audio=str(sample),
        ref_text="",
        language="Vietnamese",
        profile_id="news-anchor",
    )
    monkeypatch.setattr("app.providers.tts_omnivoice._audiocpp_server_path", lambda: sample)
    monkeypatch.setattr("app.providers.tts_omnivoice._audiocpp_model_path", lambda: sample)

    try:
        OmniVoiceTtsProvider(clone_store=store, backend="audiocpp").synthesize(
            "Ban tin moi.",
            str(tmp_path / "out.wav"),
            voice="omnivoice:clone:news-anchor",
            preview=True,
        )
    except ValueError as exc:
        assert "transcript" in str(exc).lower()
    else:  # pragma: no cover - assertion guard
        raise AssertionError("Expected missing reference transcript to be rejected")


def test_omnivoice_clone_uses_one_continuous_take_when_emotion_segments_exist(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(backend="audiocpp")
    calls: list[str] = []
    monkeypatch.setattr(provider, "_audiocpp_available", lambda: True)
    monkeypatch.setattr(
        provider,
        "_synthesize_with_audiocpp",
        lambda text, output_path, **_kwargs: (
            calls.append(text),
            output_path.write_bytes(b"RIFF" + b"0" * 256),
        ),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.valid_audio_file",
        lambda path: Path(path).exists(),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._finalize_omnivoice_audio",
        lambda source, output, **_kwargs: str(
            Path(output).write_bytes(Path(source).read_bytes()) and output
        ),
    )

    provider.synthesize(
        "Cau mot. Cau hai.",
        str(tmp_path / "out.wav"),
        voice="omnivoice:clone:news-anchor",
        emotion_segments=[
            {"text": "Cau mot.", "emotion": "serious"},
            {"text": "Cau hai.", "emotion": "warm"},
        ],
    )

    assert calls == ["Cau mot. Cau hai."]

def test_voice_clone_store_upserts_and_lists_profiles(tmp_path: Path) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")

    profile = store.upsert_profile(
        name="Narrator VN",
        ref_audio="sample.wav",
        ref_text="Xin chao",
        instruct="Vietnamese warm narrator",
        emotion="dramatic",
    )

    assert profile.voice_choice == "omnivoice:clone:narrator-vn"
    assert store.get_profile("narrator-vn") is not None
    assert store.list_profiles()[0].instruct == "Vietnamese warm narrator"

def test_voice_clone_store_imports_audio_file_into_managed_folder(tmp_path: Path) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    sample = tmp_path / "Tai lieu giong nam.m4a"
    sample.write_bytes(b"sample-audio")

    profile = store.import_audio_profile(
        sample,
        name="Giong Nam Tin Tuc",
        instruct="male, middle-aged, moderate pitch",
    )

    assert profile.profile_id == "giong-nam-tin-tuc"
    assert profile.voice_choice == "omnivoice:clone:giong-nam-tin-tuc"
    copied = Path(profile.ref_audio)
    assert copied.exists()
    assert copied.parent == tmp_path / "voice_clones" / "audio"
    assert copied.read_bytes() == b"sample-audio"
    assert store.get_profile("giong-nam-tin-tuc") == profile

def test_voice_clone_store_rejects_non_audio_import(tmp_path: Path) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    sample = tmp_path / "not-audio.txt"
    sample.write_text("nope", encoding="utf-8")

    try:
        store.import_audio_profile(sample)
    except ValueError as exc:
        assert "File audio mau khong duoc ho tro" in str(exc)
    else:  # pragma: no cover - assertion guard
        raise AssertionError("Expected non-audio voice sample to be rejected")

def test_omnivoice_provider_builds_clone_command(monkeypatch, tmp_path: Path) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    store.upsert_profile(
        name="Story Voice",
        ref_audio=str(tmp_path / "ref.wav"),
        ref_text="Noi dung mau",
        instruct="Deep Vietnamese narrator",
    )
    provider = OmniVoiceTtsProvider(
        cli_path="omnivoice-infer", clone_store=store, backend="cli"
    )
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: "omnivoice-infer")
    monkeypatch.setattr("app.providers.tts_omnivoice._run_cancellable_command", fake_run)
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda _path: True)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.finalize_audio_output",
        lambda _source, output, **_kwargs: str(output),
    )

    output = tmp_path / "out.mp3"
    result = provider.synthesize(
        "Xin chao",
        str(output),
        voice="omnivoice:clone:story-voice|emotion=dramatic",
    )

    assert result == str(output)
    command = calls[0]
    assert command[:6] == [
        "omnivoice-infer",
        "--model",
        "k2-fsa/OmniVoice",
        "--text",
        "Xin chao.",
        "--output",
    ]
    assert Path(command[6]).name == "omnivoice.wav"
    assert "--ref_audio" in command
    assert "--ref_text" in command
    assert "--language" in command
    assert command[command.index("--language") + 1] == "Vietnamese"
    assert "--instruct" in command
    instruct = command[command.index("--instruct") + 1]
    assert "male" in instruct
    assert "middle-aged" in instruct
    assert "low pitch" in instruct

def test_omnivoice_clone_emotion_replaces_conflicting_instruct_categories() -> None:
    instruct = _merge_clone_instruct("female, young adult, moderate pitch", "dramatic")

    assert instruct == "female, middle-aged, low pitch"
    assert "young adult" not in instruct
    assert "moderate pitch" not in instruct

def test_omnivoice_sanitize_removes_repeated_fillers() -> None:
    text = "ngày ngày 20 20 thông tin này, Công an thông tin này xác định."

    clean = _sanitize_omnivoice_text(text)

    assert "ngày ngày" not in clean
    assert "20 20" not in clean
    assert "thông tin này" not in clean.lower()

def test_omnivoice_synth_text_keeps_terminal_punctuation() -> None:
    assert _prepare_omnivoice_synth_text("Tin nong ve thoi su") == "Tin nong ve thoi su."
    assert _prepare_omnivoice_synth_text("Tin nong?") == "Tin nong?"

def test_omnivoice_provider_builds_design_command_with_emotion(tmp_path: Path) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer")

    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "design", "value": "Vietnamese emotional storyteller"},
        emotion="happy",
    )

    assert Path(command[0]).name.lower() in {"omnivoice-infer", "omnivoice-infer.exe"}
    assert command[1:6] == [
        "--model",
        "k2-fsa/OmniVoice",
        "--text",
        "Xin chao",
        "--output",
    ]
    assert command[6] == str(tmp_path / "out.wav")
    instruct_index = command.index("--instruct")
    assert command[instruct_index + 1] == "female, young adult, high pitch"

def test_omnivoice_provider_chunks_long_clone_text(monkeypatch, tmp_path: Path) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    store.upsert_profile(
        name="Story Voice",
        ref_audio=str(tmp_path / "ref.wav"),
        ref_text="Noi dung mau",
        instruct="female, young adult",
    )
    provider = OmniVoiceTtsProvider(
        cli_path="missing-cli", clone_store=store, backend="cli"
    )
    calls: list[str] = []

    monkeypatch.setattr("app.providers.tts_omnivoice._MAX_CHUNK_CHARS", 120)
    monkeypatch.setattr(provider, "_has_cli", lambda: False)
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda _path: True)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.finalize_audio_output",
        lambda _source, output, **_kwargs: str(output),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._concat_wav_chunks",
        lambda chunks, output, **_kwargs: output.write_bytes(b"wav"),
    )

    def fake_python_api(text: str, output_path: Path, **_kwargs: object) -> None:
        calls.append(text)
        output_path.write_bytes(b"wav")

    monkeypatch.setattr(provider, "_synthesize_with_python_api", fake_python_api)
    text = (
        "Cau mot ve ban tin tai chinh co nhieu chi tiet can doc ro rang. "
        "Cau hai noi ve thoi gian, dia diem va so tien trong vu viec. "
        "Cau ba tiep tuc bo sung canh bao cho nguoi xem ve rui ro vay tien. "
        "Cau bon ket lai bang loi khuyen ngan gon va de hieu."
    )

    provider.synthesize(
        text,
        output_path=str(tmp_path / "out.mp3"),
        voice="omnivoice:clone:story-voice|emotion=warm",
    )

    assert len(calls) >= 2
    assert all(len(call) < len(text) for call in calls)


def test_omnivoice_audiocpp_chunks_long_clone_text_without_losing_order(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(backend="audiocpp")
    calls: list[tuple[str, dict[str, object]]] = []
    concatenated: list[Path] = []

    monkeypatch.setattr(provider, "_audiocpp_available", lambda: True)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._AUDIOCPP_CLONE_MAX_CHUNK_CHARS",
        120,
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.valid_audio_file",
        lambda path: Path(path).exists(),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._finalize_omnivoice_audio",
        lambda source, output, **_kwargs: str(
            Path(output).write_bytes(Path(source).read_bytes()) and output
        ),
    )

    def fake_audiocpp(text: str, output_path: Path, **kwargs: object) -> None:
        calls.append((text, kwargs))
        output_path.write_bytes(b"RIFF" + bytes([len(calls)]) * 256)

    def fake_concat(chunks: list[Path], output: Path, **_kwargs: object) -> None:
        concatenated.extend(chunks)
        output.write_bytes(b"RIFF" + b"0" * 256)

    monkeypatch.setattr(provider, "_synthesize_with_audiocpp", fake_audiocpp)
    monkeypatch.setattr("app.providers.tts_omnivoice._concat_wav_chunks", fake_concat)
    text = (
        "Cau mot trinh bay day du su kien va moc thoi gian quan trong. "
        "Cau hai giai thich tac dong de nguoi xem nam dung boi canh. "
        "Cau ba bo sung so lieu va khuyen cao can thiet cho cong chung. "
        "Cau bon ket lai ban tin mot cach ro rang va khong lap noi dung."
    )

    provider.synthesize(
        text,
        output_path=str(tmp_path / "out.wav"),
        voice="omnivoice:clone:news-anchor|emotion=calm_explainer",
        rate="-15%",
        quality_attempt=2,
    )

    spoken_chunks = [spoken for spoken, _kwargs in calls]
    assert len(spoken_chunks) >= 2
    assert " ".join(spoken_chunks) == text
    assert [path.name for path in concatenated] == [
        f"omnivoice_part_{index:03d}.wav"
        for index in range(1, len(spoken_chunks) + 1)
    ]
    assert all(kwargs["emotion"] == "calm_explainer" for _text, kwargs in calls)
    assert all(kwargs["speed"] == 0.85 for _text, kwargs in calls)
    assert all(kwargs["quality_attempt"] == 2 for _text, kwargs in calls)


def test_omnivoice_provider_synthesizes_emotion_segments_without_tags(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="missing-cli", backend="cli")
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr(provider, "_has_cli", lambda: False)
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda _path: True)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.finalize_audio_output",
        lambda _source, output, **_kwargs: str(output),
    )
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._concat_wav_chunks",
        lambda chunks, output, **_kwargs: output.write_bytes(b"wav"),
    )

    def fake_python_api(text: str, output_path: Path, **kwargs: object) -> None:
        calls.append((text, str(kwargs.get("emotion") or "")))
        output_path.write_bytes(b"wav")

    monkeypatch.setattr(provider, "_synthesize_with_python_api", fake_python_api)

    provider.synthesize(
        "Tin goc khong bi doc neu da co segments",
        output_path=str(tmp_path / "out.mp3"),
        voice="omnivoice:auto",
        emotion_segments=[
            {"text": "Doan mot ve chinh sach.", "emotion": "serious"},
            {"text": "Doan hai ve tac dong tich cuc.", "emotion": "warm"},
        ],
    )

    assert calls == [
        ("Doan mot ve chinh sach.", "serious"),
        ("Doan hai ve tac dong tich cuc.", "warm"),
    ]
    assert all("[" not in text and "]" not in text for text, _emotion in calls)

def test_omnivoice_provider_defaults_cli_to_cuda_when_nvidia_exists(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer", backend="cli")

    monkeypatch.delenv("OMNIVOICE_DEVICE", raising=False)
    monkeypatch.delenv("OMNIVOICE_EXTRA_ARGS", raising=False)
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda path: "nvidia-smi" if path == "nvidia-smi" else None)

    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="neutral",
    )

    device_index = command.index("--device")
    assert command[device_index + 1] == "cuda"

def test_omnivoice_provider_extra_args_can_override_cli_device(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer")

    monkeypatch.setenv("OMNIVOICE_EXTRA_ARGS", "--device cpu --num_step 6")
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda path: "nvidia-smi" if path == "nvidia-smi" else None)

    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="neutral",
    )

    assert command.count("--device") == 1
    assert command[command.index("--device") + 1] == "cpu"
    assert command[command.index("--num_step") + 1] == "6"

def test_omnivoice_preview_adds_fast_num_step_by_default(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer")

    monkeypatch.delenv("OMNIVOICE_NUM_STEP", raising=False)
    monkeypatch.delenv("OMNIVOICE_EXTRA_ARGS", raising=False)
    monkeypatch.delenv("OMNIVOICE_PREVIEW_NUM_STEP", raising=False)
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: None)

    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="neutral",
        preview=True,
    )

    assert command[command.index("--num_step") + 1] == "8"

def test_omnivoice_cli_retries_without_instruct_when_provider_rejects_it(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer", backend="cli")
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(list(command))
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="Unsupported instruct")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("app.providers.tts_omnivoice._run_cancellable_command", fake_run)
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: "omnivoice-infer")

    provider._synthesize_with_cli(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="dramatic",
    )

    assert len(calls) == 2
    assert "--instruct" in calls[0]
    assert "--instruct" not in calls[1]

def test_omnivoice_render_adds_fast_num_step_by_default(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer")

    monkeypatch.delenv("OMNIVOICE_NUM_STEP", raising=False)
    monkeypatch.delenv("OMNIVOICE_RENDER_NUM_STEP", raising=False)
    monkeypatch.delenv("OMNIVOICE_EXTRA_ARGS", raising=False)
    monkeypatch.delenv("OMNIVOICE_PREVIEW_NUM_STEP", raising=False)
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: None)

    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="neutral",
        preview=False,
    )

    assert command[command.index("--num_step") + 1] == "8"

def test_omnivoice_provider_finds_cli_outside_current_python_path(
    monkeypatch,
    tmp_path: Path,
) -> None:
    cli_path = tmp_path / "Python311" / "Scripts" / "omnivoice-infer.exe"
    cli_path.parent.mkdir(parents=True)
    cli_path.write_text("", encoding="utf-8")
    provider = OmniVoiceTtsProvider(cli_path="omnivoice-infer")

    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: None)
    monkeypatch.setattr("app.providers.tts_omnivoice._common_cli_candidates", lambda: [cli_path])

    assert provider._resolved_cli_path() == str(cli_path)
    command = provider._build_command(
        "Xin chao",
        tmp_path / "out.wav",
        voice_mode={"mode": "auto", "value": "auto"},
        emotion="neutral",
    )
    assert command[0] == str(cli_path)

def test_omnivoice_provider_uses_python_api_when_cli_missing(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(
        cli_path="missing-omnivoice-infer", backend="python"
    )
    calls: list[dict[str, object]] = []

    class _Model:
        def generate(self, **kwargs):
            calls.append(dict(kwargs))
            return [[0.0, 0.1, -0.1]]

    class _OmniVoice:
        @classmethod
        def from_pretrained(cls, model_id, **kwargs):
            calls.append({"model_id": model_id, **kwargs})
            return _Model()

    fake_omnivoice = types.SimpleNamespace(OmniVoice=_OmniVoice)
    fake_soundfile = types.SimpleNamespace(
        write=lambda path, audio, sample_rate: calls.append(
            {"write_path": str(path), "audio": audio, "sample_rate": sample_rate}
        )
    )
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: None)
    monkeypatch.setattr("app.providers.tts_omnivoice.Path.exists", lambda _path: False)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._import_optional_module",
        lambda name: {"omnivoice": fake_omnivoice, "soundfile": fake_soundfile}.get(name),
    )
    monkeypatch.setattr("app.providers.tts_omnivoice._best_device_and_dtype", lambda: ("cpu", None))
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda _path: True)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice.finalize_audio_output",
        lambda _source, output, **_kwargs: str(output),
    )

    output = tmp_path / "out.mp3"
    result = provider.synthesize(
        "Xin chao",
        str(output),
        voice="omnivoice:design:Vietnamese warm female narrator",
    )

    assert result == str(output)
    assert calls[0]["model_id"] == "k2-fsa/OmniVoice"
    assert calls[1]["text"] == "Xin chao."
    assert calls[1]["instruct"] == "female, young adult, moderate pitch"
    assert calls[2]["sample_rate"] == 24000

def test_omnivoice_python_backend_reuses_model_and_clone_prompt(
    monkeypatch,
    tmp_path: Path,
) -> None:
    store = VoiceCloneStore(tmp_path / "voice_clones.json")
    sample = tmp_path / "sample.wav"
    sample.write_bytes(b"RIFF" + b"0" * 256)
    store.upsert_profile(
        name="News Anchor",
        ref_audio=str(sample),
        ref_text="Xin chao cac ban.",
        instruct="female, young adult, moderate pitch",
        profile_id="news-anchor",
    )
    calls: list[dict[str, object]] = []

    class _Prompt:
        def save(self, path: str) -> None:
            calls.append({"saved_prompt": path})
            Path(path).write_bytes(b"prompt")

    class _Model:
        sampling_rate = 24000

        def create_voice_clone_prompt(self, **kwargs):
            calls.append({"create_prompt": dict(kwargs)})
            return _Prompt()

        def generate(self, **kwargs):
            calls.append({"generate": dict(kwargs)})
            return [[0.0, 0.1, -0.1]]

    class _OmniVoice:
        @classmethod
        def from_pretrained(cls, model_id, **kwargs):
            calls.append({"model_id": model_id, **kwargs})
            return _Model()

    fake_omnivoice = types.SimpleNamespace(OmniVoice=_OmniVoice, VoiceClonePrompt=None)

    def fake_write(path, _audio, _sample_rate):
        Path(path).write_bytes(b"RIFF" + b"0" * 256)

    fake_soundfile = types.SimpleNamespace(write=fake_write)
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._import_optional_module",
        lambda name: {"omnivoice": fake_omnivoice, "soundfile": fake_soundfile}.get(name),
    )
    monkeypatch.setattr("app.providers.tts_omnivoice._local_model_source", lambda value: value)
    monkeypatch.setattr("app.providers.tts_omnivoice._best_device_and_dtype", lambda: ("cpu", None))
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda path: Path(path).exists())
    monkeypatch.setattr(
        "app.providers.tts_omnivoice._finalize_omnivoice_audio",
        lambda source, output, **_kwargs: str(Path(output).write_bytes(Path(source).read_bytes()) and output),
    )
    _PYTHON_MODEL_CACHE.clear()
    _PYTHON_PROMPT_CACHE.clear()
    provider = OmniVoiceTtsProvider(clone_store=store, backend="python")

    provider.synthesize(
        "Ban tin thu nhat.",
        str(tmp_path / "first.wav"),
        voice="omnivoice:clone:news-anchor",
    )
    provider.synthesize(
        "Ban tin thu hai.",
        str(tmp_path / "second.wav"),
        voice="omnivoice:clone:news-anchor",
    )

    assert len([call for call in calls if "model_id" in call]) == 1
    assert len([call for call in calls if "create_prompt" in call]) == 1
    assert len([call for call in calls if "generate" in call]) == 2
    assert len([call for call in calls if "saved_prompt" in call]) == 1
    assert all(
        "voice_clone_prompt" in call["generate"]
        for call in calls
        if "generate" in call
    )

def test_omnivoice_finalize_normalizes_loudness(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    output = tmp_path / "out.mp3"
    source.write_bytes(b"RIFF" + b"0" * 256)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        del kwargs
        calls.append(list(command))
        output.write_bytes(b"mp3" * 100)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: "ffmpeg")
    monkeypatch.setattr("app.providers.tts_omnivoice.subprocess.run", fake_run)
    monkeypatch.setattr("app.providers.tts_omnivoice.valid_audio_file", lambda path: Path(path).exists())

    result = _finalize_omnivoice_audio(source, output, ffmpeg_path="ffmpeg")

    assert result == str(output)
    assert calls
    assert "loudnorm=I=-17:LRA=11:TP=-1.5,alimiter=limit=0.97" in calls[0]

def test_omnivoice_provider_reports_install_hint_when_backend_missing(
    monkeypatch,
    tmp_path: Path,
) -> None:
    provider = OmniVoiceTtsProvider(
        cli_path="missing-omnivoice-infer", backend="python"
    )
    monkeypatch.setattr("app.providers.tts_omnivoice.shutil.which", lambda _path: None)
    monkeypatch.setattr("app.providers.tts_omnivoice.Path.exists", lambda _path: False)
    monkeypatch.setattr("app.providers.tts_omnivoice._import_optional_module", lambda _name: None)

    try:
        provider.synthesize("Xin chao", str(tmp_path / "out.mp3"), voice="omnivoice:auto")
    except RuntimeError as exc:
        assert "python -m pip install omnivoice soundfile" in str(exc)
    else:  # pragma: no cover - assertion guard
        raise AssertionError("Expected missing OmniVoice backend to raise RuntimeError")
