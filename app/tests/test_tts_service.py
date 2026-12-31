import asyncio
import sys
import types
import wave
from pathlib import Path

from app.core.models.errors import ProviderError
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack
from app.core.services.tts_provider_system import (
    EdgeTtsOnlineProvider,
    FallbackTtsRuntimeProvider,
    OmniVoiceRuntimeProvider,
    ProviderAvailability,
    make_tts_provider,
)
from app.core.services.tts_service import EdgeTtsService, ProviderBackedTtsService, TtsService, make_tts_service
from app.providers.tts_custom import CustomTtsProvider
from app.providers.tts_edge import EdgeTtsProvider


class CountingWavTtsService(TtsService):
    def __init__(self):
        self.calls: list[str] = []

    def synthesize_text(
        self,
        text: str,
        output_path: str,
        *,
        voice: str = "",
        rate: str = "+0%",
        pitch: str = "+0Hz",
    ) -> str:
        del voice, rate, pitch
        self.calls.append(text)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with wave.open(output_path, "w") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 1600)
        return output_path


def test_edge_tts_retries_transient_failure(monkeypatch, tmp_path):
    calls = {"count": 0}

    class FakeCommunicate:
        def __init__(self, text, *, voice, rate, pitch):
            self.text = text
            self.voice = voice
            self.rate = rate
            self.pitch = pitch

        async def save(self, output_path):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("No audio was received")
            Path(output_path).write_bytes(b"x" * 512)

    fake_edge_tts = types.SimpleNamespace(Communicate=FakeCommunicate)
    monkeypatch.setitem(sys.modules, "edge_tts", fake_edge_tts)

    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr("app.core.services.tts_service.asyncio.sleep", fake_sleep)
    monkeypatch.setattr("app.core.services.tts_service.random.uniform", lambda _start, _end: 0.0)

    output_path = tmp_path / "tts.mp3"
    service = EdgeTtsService()
    result = service.synthesize_text("Xin chao", str(output_path), voice="vi-VN-HoaiMyNeural")

    assert result == str(output_path)
    assert output_path.exists()
    assert output_path.stat().st_size == 512
    assert calls["count"] == 2


def test_edge_runtime_provider_retries_transient_failure(monkeypatch, tmp_path):
    calls = {"count": 0}

    class FakeCommunicate:
        def __init__(self, text, *, voice, rate, pitch):
            self.text = text
            self.voice = voice
            self.rate = rate
            self.pitch = pitch

        async def save(self, output_path):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("No audio was received")
            Path(output_path).write_bytes(b"x" * 512)

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=FakeCommunicate))
    monkeypatch.setattr("app.core.services.tts_provider_system._module_available", lambda _name: True)
    monkeypatch.setattr("app.core.services.tts_provider_system.time.sleep", lambda _seconds: None)

    output_path = tmp_path / "runtime_edge.mp3"
    result = EdgeTtsOnlineProvider().synthesize(
        "Xin chao",
        "vi-VN-NamMinhNeural",
        1.0,
        str(output_path),
        rate="+12%",
        pitch="+4Hz",
    )

    assert result == str(output_path)
    assert output_path.stat().st_size == 512
    assert calls["count"] == 2


def test_edge_runtime_provider_does_not_reuse_stale_output(monkeypatch, tmp_path):
    class FakeCommunicate:
        def __init__(self, text, *, voice, rate, pitch):
            self.text = text
            self.voice = voice
            self.rate = rate
            self.pitch = pitch

        async def save(self, output_path):
            del output_path

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=FakeCommunicate))
    monkeypatch.setattr("app.core.services.tts_provider_system._module_available", lambda _name: True)

    output_path = tmp_path / "runtime_edge.mp3"
    output_path.write_bytes(b"stale" * 200)
    provider = EdgeTtsOnlineProvider()
    provider.max_retries = 1

    try:
        provider.synthesize("Xin chao", "vi-VN-NamMinhNeural", 1.0, str(output_path))
    except ProviderError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("Stale output should not make an empty Edge response look successful")

    assert not output_path.exists()


def test_edge_tts_track_limits_provider_concurrency(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace())
    service = EdgeTtsService()
    service.provider_parallelism_limit = 3
    active = 0
    max_active = 0

    async def fake_save(edge_tts, text, output_path, *, voice, rate, pitch, should_cancel=None):
        del edge_tts, text, voice, rate, pitch, should_cancel
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        Path(output_path).write_bytes(b"x" * 512)
        active -= 1

    monkeypatch.setattr(service, "_save_edge_audio", fake_save)
    track = SubtitleTrack(
        segments=[SubtitleSegment(index * 1000, index * 1000 + 500, f"line {index}") for index in range(12)]
    )

    service.synthesize_track(track, str(tmp_path / "edge"), parallelism=99)

    assert max_active <= 3


def test_edge_provider_does_not_fallback_from_male_to_female(monkeypatch, tmp_path):
    voices: list[str] = []

    class FakeCommunicate:
        def __init__(self, text, *, voice, rate, pitch):
            self.text = text
            self.voice = voice
            self.rate = rate
            self.pitch = pitch

        async def save(self, output_path):
            del output_path
            voices.append(self.voice)
            raise RuntimeError("No audio was received")

    fake_edge_tts = types.SimpleNamespace(Communicate=FakeCommunicate)
    monkeypatch.setitem(sys.modules, "edge_tts", fake_edge_tts)
    monkeypatch.setattr("app.providers.tts_edge.time.sleep", lambda _seconds: None)

    output_path = tmp_path / "provider.mp3"
    try:
        EdgeTtsProvider().synthesize("Xin chào <b>bạn</b>", str(output_path), voice="vi-VN-NamMinhNeural")
    except RuntimeError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("Nam Minh failure should not silently use Hoai My")

    assert voices == ["vi-VN-NamMinhNeural"] * EdgeTtsProvider.max_retries


def test_custom_tts_retries_transient_http_error(monkeypatch, tmp_path):
    calls = {"count": 0}

    class FakeResponse:
        def __init__(self, status_code, content=b"", text=""):
            self.status_code = status_code
            self.content = content
            self.text = text

    def fake_post(endpoint, *, json, headers, timeout):
        del endpoint, json, timeout
        calls["count"] += 1
        assert headers["Authorization"] == "Bearer secret-token"
        if calls["count"] == 1:
            return FakeResponse(503, text="rate limit token=secret-token Bearer secret-token")
        return FakeResponse(200, content=b"x" * 512)

    monkeypatch.setattr("app.providers.tts_custom.requests.post", fake_post)
    monkeypatch.setattr("app.providers.tts_custom.time.sleep", lambda _seconds: None)
    monkeypatch.setattr("app.providers.tts_custom.random.uniform", lambda _start, _end: 0.0)

    output_path = tmp_path / "custom.mp3"
    result = CustomTtsProvider("https://tts.example.test", "secret-token").synthesize("Xin chao", str(output_path))

    assert result == str(output_path)
    assert output_path.stat().st_size == 512
    assert calls["count"] == 2


def test_custom_tts_error_hides_token(monkeypatch, tmp_path):
    class FakeResponse:
        status_code = 500
        content = b""
        text = "failed token=secret-token Bearer secret-token"

    monkeypatch.setattr("app.providers.tts_custom.requests.post", lambda *args, **kwargs: FakeResponse())

    try:
        CustomTtsProvider("https://tts.example.test", "secret-token", max_retries=1).synthesize(
            "Xin chao",
            str(tmp_path / "custom.mp3"),
        )
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("Custom TTS should fail")

    assert "secret-token" not in message
    assert "token=***" in message


def test_edge_provider_rejects_non_speech_text(tmp_path):
    output_path = tmp_path / "empty.mp3"

    try:
        EdgeTtsProvider().synthesize("... !!!", str(output_path))
    except ValueError as exc:
        assert "Không có nội dung" in str(exc)
    else:
        raise AssertionError("Expected invalid TTS text to be rejected")


def test_tts_content_cache_reuses_segments_when_line_order_shifts(tmp_path):
    service = CountingWavTtsService()
    output_dir = tmp_path / "tts"
    first_track = SubtitleTrack(
        segments=[
            SubtitleSegment(0, 1000, "A"),
            SubtitleSegment(1000, 2000, "B"),
            SubtitleSegment(2000, 3000, "C"),
        ]
    )

    service.synthesize_track(first_track, str(output_dir), voice="voice-a")
    assert service.calls == ["A", "B", "C"]

    second_track = SubtitleTrack(
        segments=[
            SubtitleSegment(0, 1000, "X"),
            SubtitleSegment(1000, 2000, "A"),
            SubtitleSegment(2000, 3000, "B"),
            SubtitleSegment(3000, 4000, "C"),
        ]
    )
    service.synthesize_track(second_track, str(output_dir), voice="voice-a")

    assert service.calls == ["A", "B", "C", "X"]
    assert all((output_dir / f"tts_{index:04}.wav").exists() for index in range(1, 5))


def test_tts_cache_ignores_broken_segment_and_content_file(tmp_path):
    service = CountingWavTtsService()
    output_dir = tmp_path / "tts"
    track = SubtitleTrack(segments=[SubtitleSegment(0, 1000, "A")])

    service.synthesize_track(track, str(output_dir), voice="voice-a")
    assert service.calls == ["A"]
    segment_path = output_dir / "tts_0001.wav"
    signature = service._cache_signature("A", voice="voice-a", rate="+0%", pitch="+0Hz")
    content_path = service._content_cache_path(output_dir, signature)
    segment_path.write_bytes(b"bad")
    content_path.write_bytes(b"bad")

    service.synthesize_track(track, str(output_dir), voice="voice-a")

    assert service.calls == ["A", "A"]
    assert segment_path.stat().st_size > 128
    assert content_path.stat().st_size > 128


def test_fallback_tts_runtime_provider_uses_next_available_provider(tmp_path):
    calls: list[str] = []

    class FakeProvider:
        display_name = "Fake"

        def __init__(self, provider_id: str):
            self.provider_id = provider_id

        def check_available(self):
            return ProviderAvailability(True, "ok")

        def synthesize(self, text, voice, speed, output_path, **kwargs):
            del text, voice, speed, kwargs
            calls.append(self.provider_id)
            if self.provider_id == "melo":
                raise RuntimeError("melo failed")
            Path(output_path).write_bytes(b"x" * 512)
            return output_path

    runtime = FallbackTtsRuntimeProvider("melo", enable_cache=False)
    runtime._make_provider = lambda provider_id: FakeProvider(provider_id)  # type: ignore[method-assign]

    output = tmp_path / "voice.mp3"
    runtime.synthesize("Xin chao", str(output), voice="melo:vi-VN-melo", rate="+12%", pitch="+4Hz")

    assert output.exists()
    assert calls[:2] == ["melo", "piper"]
    assert runtime.name == "piper"


def test_fallback_tts_runtime_provider_reports_provider_errors(tmp_path):
    class FakeProvider:
        display_name = "Fake"

        def __init__(self, provider_id: str):
            self.provider_id = provider_id

        def check_available(self):
            if self.provider_id == "edge":
                return ProviderAvailability(True, "ok")
            return ProviderAvailability(False, f"missing {self.provider_id}")

        def synthesize(self, text, voice, speed, output_path, **kwargs):
            del text, voice, speed, output_path, kwargs
            raise RuntimeError("No audio was received")

    runtime = FallbackTtsRuntimeProvider("edge", enable_cache=False)
    runtime._make_provider = lambda provider_id: FakeProvider(provider_id)  # type: ignore[method-assign]

    try:
        runtime.synthesize("Xin chao", str(tmp_path / "voice.mp3"), voice="edge:vi-VN-NamMinhNeural")
    except ProviderError as exc:
        message = str(exc)
    else:  # pragma: no cover - defensive
        raise AssertionError("Fallback runtime should fail")

    assert "edge: No audio was received" in message
    assert "elevenlabs: missing elevenlabs" in message


def test_fallback_tts_runtime_provider_does_not_disable_edge_after_runtime_timeout(tmp_path):
    calls: list[str] = []

    class FakeProvider:
        display_name = "Fake"

        def __init__(self, provider_id: str):
            self.provider_id = provider_id

        def check_available(self):
            if self.provider_id == "edge":
                return ProviderAvailability(True, "ok")
            return ProviderAvailability(False, f"missing {self.provider_id}")

        def synthesize(self, text, voice, speed, output_path, **kwargs):
            del text, voice, speed, output_path, kwargs
            calls.append(self.provider_id)
            raise RuntimeError("Connection timeout to host")

    runtime = FallbackTtsRuntimeProvider("edge", enable_cache=False)
    runtime._make_provider = lambda provider_id: FakeProvider(provider_id)  # type: ignore[method-assign]

    for _ in range(2):
        try:
            runtime.synthesize("Xin chao", str(tmp_path / "voice.mp3"), voice="edge:vi-VN-NamMinhNeural")
        except ProviderError:
            pass

    assert calls.count("edge") == 2


def test_fallback_tts_runtime_provider_caches_single_audio(monkeypatch, tmp_path):
    monkeypatch.setattr("app.core.services.tts_provider_system.PROVIDER_CACHE_DIR", tmp_path / "cache")
    calls = {"count": 0}

    class FakeProvider:
        provider_id = "edge"
        display_name = "Fake Edge"

        def check_available(self):
            return ProviderAvailability(True, "ok")

        def synthesize(self, text, voice, speed, output_path, **kwargs):
            del text, voice, speed, kwargs
            calls["count"] += 1
            Path(output_path).write_bytes(b"y" * 512)
            return output_path

    runtime = FallbackTtsRuntimeProvider("edge", enable_cache=True)
    runtime._make_provider = lambda _provider_id: FakeProvider()  # type: ignore[method-assign]

    first = tmp_path / "first.mp3"
    second = tmp_path / "second.mp3"
    runtime.synthesize("Xin chao", str(first), voice="edge:vi-VN-NamMinhNeural", rate="+12%", pitch="+4Hz")
    runtime.synthesize("Xin chao", str(second), voice="edge:vi-VN-NamMinhNeural", rate="+12%", pitch="+4Hz")

    assert calls["count"] == 1
    assert first.read_bytes() == second.read_bytes()


def test_fallback_tts_runtime_provider_exposes_nghitts_parallelism():
    runtime = FallbackTtsRuntimeProvider("nghitts", enable_cache=False, nghitts_enabled=True)

    assert runtime.provider_parallelism_limit >= 2


def test_make_tts_service_supports_nghitts_provider():
    service = make_tts_service("nghitts", nghitts_enabled=True)

    assert isinstance(service, ProviderBackedTtsService)
    assert service.provider_parallelism_limit >= 2

def test_make_tts_provider_supports_omnivoice_provider():
    provider = make_tts_provider("omnivoice")

    assert isinstance(provider, OmniVoiceRuntimeProvider)
    assert provider.provider_id == "omnivoice"
