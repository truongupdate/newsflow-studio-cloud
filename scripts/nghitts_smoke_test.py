from __future__ import annotations

from pathlib import Path
import shutil
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.nghitts_adapter import NghiTtsAdapter, NghiTtsError  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


SAMPLE_TEXT = "Hom nay la 05/05/2026, luc 15:51, giam 20% con 150.000 dong."


def _paired_models(model_dir: Path) -> list[str]:
    models: list[str] = []
    if not model_dir.exists():
        return models
    for onnx_path in sorted(model_dir.glob("*.onnx")):
        if Path(f"{onnx_path}.json").exists():
            models.append(onnx_path.stem)
    return models


def _prepare_model_dir(work_dir: Path) -> tuple[Path, bool]:
    model_dir = PROJECT_ROOT / "third_party" / "nghitts" / "public" / "tts-model" / "vi"
    if _paired_models(model_dir):
        return model_dir, False

    fallback_dir = work_dir / "models"
    fallback_dir.mkdir(parents=True, exist_ok=True)
    source_dir = PROJECT_ROOT / "third_party" / "nghitts" / "train" / "tests"
    shutil.copy2(source_dir / "test_voice.onnx", fallback_dir / "calmwoman3688.onnx")
    shutil.copy2(source_dir / "test_voice.onnx.json", fallback_dir / "calmwoman3688.onnx.json")
    return fallback_dir, True


def _write_srt(path: Path, deterministic: bool) -> None:
    if deterministic:
        content = (
            "1\n00:00:00,000 --> 00:00:01,500\n[[ test ]]\n\n"
            "2\n00:00:02,000 --> 00:00:03,700\n[[ voice ]]\n"
        )
    else:
        content = (
            "1\n00:00:00,000 --> 00:00:01,900\nHom nay giam 20 phan tram.\n\n"
            "2\n00:00:02,000 --> 00:00:04,200\nGia con 150.000 dong.\n"
        )
    path.write_text(content, encoding="utf-8")


def main() -> int:
    work_dir = PROJECT_ROOT / "temp" / "nghitts_smoke"
    work_dir.mkdir(parents=True, exist_ok=True)
    model_dir, using_bundled_test_model = _prepare_model_dir(work_dir)

    adapter = NghiTtsAdapter(
        enabled=True,
        mode="local",
        model_dir=model_dir,
        ffmpeg_path="ffmpeg",
        ffprobe_path="ffprobe",
        on_log=lambda line: print(f"[NGHI-TTS] {line}"),
    )

    normalized = adapter.normalize_vietnamese_text(SAMPLE_TEXT)
    print(f"[OK] Normalized text: {normalized}")

    model_name = adapter.get_default_model()
    preview_path = work_dir / "preview.wav"
    srt_path = work_dir / "sample.srt"
    final_wav = work_dir / "voice_final.wav"

    preview_text = SAMPLE_TEXT
    deterministic_srt = False
    if using_bundled_test_model:
        preview_text = "[[ test ]]"
        deterministic_srt = True
        print("[INFO] No Vietnamese model found in third_party/nghitts/public/tts-model/vi, using bundled test voice for deterministic smoke test.")

    try:
        adapter.synthesize_text(preview_text, model_name, 1.0, preview_path)
    except NghiTtsError:
        if not using_bundled_test_model:
            raise
        preview_text = "[[ test ]]"
        adapter.synthesize_text(preview_text, model_name, 1.0, preview_path)
        deterministic_srt = True

    _write_srt(srt_path, deterministic_srt)
    adapter.synthesize_srt(srt_path, model_name, final_wav)

    if not preview_path.exists():
        raise RuntimeError(f"Missing preview WAV: {preview_path}")
    if not final_wav.exists():
        raise RuntimeError(f"Missing final WAV: {final_wav}")

    print(f"[OK] Preview WAV: {preview_path}")
    print(f"[OK] Sample SRT: {srt_path}")
    print(f"[OK] Final WAV: {final_wav}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
