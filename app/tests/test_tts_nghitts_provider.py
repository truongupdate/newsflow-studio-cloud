from __future__ import annotations

from pathlib import Path

from app.providers.tts_factory import make_single_provider
from app.providers.tts_nghitts import NghiTtsProvider

def test_nghitts_provider_uses_nghitts_adapter(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, str, float, Path]] = []

    class FakeAdapter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def synthesize_text(self, text, model, speed, output_wav):
            output = Path(output_wav)
            output.write_bytes(b"wav")
            calls.append((text, model, speed, output))
            return str(output)

        def list_models(self):
            return []

        def check_connection(self):
            return {"ok": True, "ready_for_synthesis": True, "message": "OK"}

    monkeypatch.setattr("app.providers.tts_nghitts.NghiTtsAdapter", FakeAdapter)
    monkeypatch.setattr("app.providers.tts_nghitts.valid_audio_file", lambda _path: True)
    monkeypatch.setattr(
        "app.providers.tts_nghitts.finalize_audio_output",
        lambda _source, output, **_kwargs: str(output),
    )

    provider = NghiTtsProvider(model_dir=str(tmp_path))
    output = tmp_path / "voice.mp3"

    result = provider.synthesize("Xin chao", str(output), voice="nghitts:deepman3909", speed=1.2)

    assert result == str(output)
    assert calls[0][0] == "Xin chao"
    assert calls[0][1] == "deepman3909"
    assert calls[0][2] == 1.2

def test_tts_factory_returns_nghitts_provider() -> None:
    provider = make_single_provider("nghitts")

    assert isinstance(provider, NghiTtsProvider)

def test_nghitts_provider_reports_not_ready_when_runtime_missing(monkeypatch) -> None:
    class FakeAdapter:
        def __init__(self, **_kwargs):
            pass

        def check_connection(self):
            return {
                "ok": True,
                "ready_for_synthesis": False,
                "message": "local configured",
            }

        def runtime_hint(self):
            return "missing model"

    monkeypatch.setattr("app.providers.tts_nghitts.NghiTtsAdapter", FakeAdapter)

    ok, message = NghiTtsProvider().check_available()

    assert ok is False
    assert "missing model" in message
