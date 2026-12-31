from __future__ import annotations

import json
import shutil
import wave
from pathlib import Path

import pytest

from modules.nghitts_adapter import NghiTtsAdapter


def _prepare_test_model_dir(tmp_path: Path) -> Path:
    model_dir = tmp_path / "models"
    model_dir.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parents[2]
    shutil.copy2(
        root / "third_party" / "nghitts" / "train" / "tests" / "test_voice.onnx", model_dir / "calmwoman3688.onnx"
    )
    shutil.copy2(
        root / "third_party" / "nghitts" / "train" / "tests" / "test_voice.onnx.json",
        model_dir / "calmwoman3688.onnx.json",
    )
    return model_dir


def test_nghitts_list_models_filters_missing_json(tmp_path):
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "calmwoman3688.onnx").write_bytes(b"onnx")
    (model_dir / "calmwoman3688.onnx.json").write_text("{}", encoding="utf-8")
    (model_dir / "broken.onnx").write_bytes(b"onnx")

    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir)
    models = adapter.list_models()

    assert [item["name"] for item in models] == ["calmwoman3688"]
    assert models[0]["recommended"] is True
    assert models[0]["celebrity"] is False


def test_nghitts_list_models_organizes_language_folders_and_repairs_sidecar(tmp_path):
    root = tmp_path / "tts-model"
    root.mkdir()
    (root / "voices.json").write_text("{}", encoding="utf-8")
    vi_dir = root / "vi"
    vi_dir.mkdir()

    def _write_model(name: str, voice: str, *, json_name: str | None = None) -> None:
        (vi_dir / f"{name}.onnx").write_bytes(b"onnx")
        payload = {
            "audio": {"sample_rate": 22050},
            "espeak": {"voice": voice},
        }
        target_name = json_name or f"{name}.onnx.json"
        (vi_dir / target_name).write_text(json.dumps(payload), encoding="utf-8")

    _write_model("calmwoman3688", "vi")
    _write_model("john", "en")
    _write_model("indo_goreng", "id")
    _write_model("duyoryx3175", "vi", json_name="duyorynx3175.onnx.json")

    adapter = NghiTtsAdapter(enabled=True, model_dir=vi_dir)
    models = adapter.list_models()

    ids = {item["id"] for item in models}
    assert "calmwoman3688" in ids
    assert "duyoryx3175" in ids
    assert "en/john" in ids
    assert "id/indo_goreng" in ids
    assert (root / "en" / "john.onnx").exists()
    assert (root / "en" / "john.onnx.json").exists()
    assert (root / "id" / "indo_goreng.onnx").exists()
    assert (root / "id" / "indo_goreng.onnx.json").exists()
    assert (root / "vi" / "duyoryx3175.onnx.json").exists()
    assert not (root / "vi" / "duyorynx3175.onnx.json").exists()


def test_nghitts_runtime_status_accepts_cli_without_python_runtime(tmp_path, monkeypatch):
    model_dir = _prepare_test_model_dir(tmp_path)
    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir, piper_path="piper")
    monkeypatch.setattr(adapter, "_python_has_piper_runtime", lambda: False)
    monkeypatch.setattr(
        adapter, "_resolve_binary", lambda value: "C:/tools/piper.exe" if str(value) == "piper" else None
    )

    runtime = adapter.runtime_status()

    assert runtime["piper_python"] is False
    assert runtime["piper_cli"] is True
    assert runtime["ready_for_synthesis"] is True
    assert runtime["piper_cli_path"] == "C:/tools/piper.exe"


def test_nghitts_python_backend_skips_cleanly_without_module(tmp_path, monkeypatch):
    model_dir = _prepare_test_model_dir(tmp_path)
    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir)
    monkeypatch.setattr(adapter, "_python_has_piper_runtime", lambda: False)

    backend_errors: dict[str, str] = {}
    ok = adapter._synthesize_with_python_piper(
        "Xin chao", model_dir / "calmwoman3688.onnx", tmp_path / "skip.wav", 1.0, backend_errors
    )

    assert ok is False
    assert "skip:" in backend_errors["python_piper"]


def test_nghitts_sanitize_text_strips_surrogates_and_controls():
    adapter = NghiTtsAdapter(enabled=True)

    sanitized = adapter._sanitize_text_for_synthesis("Xin\udc9d chao\x00\nban")

    assert sanitized == "Xin chao ban"


def test_nghitts_normalize_text_for_model_falls_back_when_normalized_is_corrupted(tmp_path, monkeypatch):
    model_dir = _prepare_test_model_dir(tmp_path)
    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir)
    monkeypatch.setattr(adapter, "normalize_vietnamese_text", lambda _text: "Hôm nay l?")

    normalized = adapter.normalize_text_for_model("Hôm nay là", "calmwoman3688")

    assert normalized == "Hôm nay là"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_nghitts_normalize_vietnamese_text_uses_repo_rules():
    adapter = NghiTtsAdapter(enabled=True)

    normalized = adapter.normalize_vietnamese_text("Hom nay 05/05/2026 giam 20% con 150.000 dong.")

    assert "20%" not in normalized
    assert "150.000" not in normalized
    assert "phần trăm" in normalized
    assert "một trăm năm mươi nghìn" in normalized


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg required")
def test_nghitts_synthesize_text_with_raw_phoneme_block(tmp_path):
    model_dir = _prepare_test_model_dir(tmp_path)
    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir, ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    output_path = tmp_path / "preview.wav"

    result = adapter.synthesize_text("[[ test ]]", "calmwoman3688", 1.0, output_path)

    assert result == str(output_path)
    assert output_path.exists()
    with wave.open(str(output_path), "rb") as wav_file:
        assert wav_file.getframerate() == 48000
        assert wav_file.getnframes() > 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg required")
def test_nghitts_synthesize_srt_builds_voice_final(tmp_path):
    model_dir = _prepare_test_model_dir(tmp_path)
    adapter = NghiTtsAdapter(enabled=True, model_dir=model_dir, ffmpeg_path="ffmpeg", ffprobe_path="ffprobe")
    srt_path = tmp_path / "sample.srt"
    srt_path.write_text(
        "1\n00:00:00,000 --> 00:00:01,500\n[[ test ]]\n\n2\n00:00:02,000 --> 00:00:03,700\n[[ voice ]]\n",
        encoding="utf-8",
    )
    output_path = tmp_path / "voice_final.wav"

    result = adapter.synthesize_srt(srt_path, "calmwoman3688", output_path)

    assert result == str(output_path)
    assert output_path.exists()
    with wave.open(str(output_path), "rb") as wav_file:
        assert wav_file.getframerate() == 48000
        assert wav_file.getnframes() > 0
