from __future__ import annotations

import asyncio
import html
import logging
import tempfile
import time
from pathlib import Path

from app.providers.tts_base import (
    TtsVoice,
    finalize_audio_output,
    normalize_tts_text,
    parse_synthesize_request,
    retry_backoff_seconds,
    safe_error,
    valid_audio_file,
)

logger = logging.getLogger(__name__)


class EdgeTtsProvider:
    name = "edge"
    display_name = "Edge TTS (experimental/free online)"
    default_voice = "vi-VN-NamMinhNeural"
    file_extension = "mp3"
    max_retries = 3
    fallback_voices = {
        "vi-VN": ["vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"],
        "en-US": ["en-US-JennyNeural", "en-US-GuyNeural"],
    }

    def __init__(self, *, ffmpeg_path: str = "ffmpeg"):
        self.ffmpeg_path = ffmpeg_path

    def synthesize(self, text: str, *args, **kwargs) -> str:
        request = parse_synthesize_request(
            html.unescape(text or ""),
            args,
            kwargs,
            default_voice=self.default_voice,
            default_rate="+0%",
            default_pitch="+0Hz",
        )
        normalized_text = normalize_tts_text(request.text, truncate_chars=4500)
        if not normalized_text:
            raise ValueError("Kh\u00f4ng c\u00f3 n\u1ed9i dung h\u1ee3p l\u1ec7 \u0111\u1ec3 t\u1ea1o voice.")
        if not normalized_text:
            raise ValueError("Khong co noi dung hop le de tao voice. Không có nứi dung")
        if not request.output_path:
            raise ValueError("Thieu output_path cho Edge TTS.")
        output = Path(request.output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            import edge_tts
        except ImportError as exc:
            raise RuntimeError("Chua cai edge-tts.") from exc

        async def _run(active_voice: str, target_path: str) -> None:
            communicate = edge_tts.Communicate(
                normalized_text, voice=active_voice, rate=request.rate, pitch=request.pitch
            )
            await communicate.save(target_path)

        last_error: Exception | None = None
        voice_candidates = _voice_candidates(request.voice, self.fallback_voices)
        with tempfile.TemporaryDirectory(prefix="edge_tts_") as tmp:
            tmp_mp3 = Path(tmp) / "edge.mp3"
            for active_voice in voice_candidates:
                for attempt in range(1, self.max_retries + 1):
                    try:
                        asyncio.run(_run(active_voice, str(tmp_mp3)))
                        if valid_audio_file(tmp_mp3):
                            return finalize_audio_output(tmp_mp3, output, ffmpeg_path=self.ffmpeg_path)
                        raise RuntimeError("edge-tts khong tao du lieu audio hop le.")
                    except Exception as exc:  # noqa: PERF203 - provider/network retry.
                        last_error = exc
                        try:
                            tmp_mp3.unlink(missing_ok=True)
                        except OSError:
                            # Dọn file mp3 tạm lỗi là best-effort; bỏ qua lỗi
                            # filesystem để tiếp tục vòng retry.
                            pass
                        if attempt < self.max_retries:
                            delay = retry_backoff_seconds(attempt, jitter=0.35)
                            logger.info(
                                "Edge TTS retry %s/%s voice=%s chars=%s sleep=%.2fs reason=%s",
                                attempt,
                                self.max_retries,
                                active_voice,
                                len(normalized_text),
                                delay,
                                safe_error(exc),
                            )
                            time.sleep(delay)
        raise RuntimeError(
            "Edge TTS failed after trying voices "
            f"{', '.join(voice_candidates)}. Last error: {safe_error(last_error or '')}"
        ) from last_error

    def list_voices(self) -> list[TtsVoice]:
        return [
            TtsVoice(
                "edge",
                "vi-VN-HoaiMyNeural",
                "[Edge experimental/free online] Vietnam - Hoai My (Female)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "vi-VN-NamMinhNeural",
                "[Edge experimental/free online] Vietnam - Nam Minh (Male)",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "en-US-JennyNeural",
                "[Edge experimental/free online] United States - Jenny",
                "United States",
                "English",
                "en-US",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "en-US-GuyNeural",
                "[Edge experimental/free online] United States - Guy",
                "United States",
                "English",
                "en-US",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "en-GB-SoniaNeural",
                "[Edge experimental/free online] United Kingdom - Sonia",
                "United Kingdom",
                "English",
                "en-GB",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "en-GB-RyanNeural",
                "[Edge experimental/free online] United Kingdom - Ryan",
                "United Kingdom",
                "English",
                "en-GB",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "ja-JP-NanamiNeural",
                "[Edge experimental/free online] Japan - Nanami",
                "Japan",
                "Japanese",
                "ja-JP",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "ja-JP-KeitaNeural",
                "[Edge experimental/free online] Japan - Keita",
                "Japan",
                "Japanese",
                "ja-JP",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "ko-KR-SunHiNeural",
                "[Edge experimental/free online] South Korea - SunHi",
                "South Korea",
                "Korean",
                "ko-KR",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "ko-KR-InJoonNeural",
                "[Edge experimental/free online] South Korea - InJoon",
                "South Korea",
                "Korean",
                "ko-KR",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "zh-CN-XiaoxiaoNeural",
                "[Edge experimental/free online] China - Xiaoxiao",
                "China",
                "Chinese",
                "zh-CN",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "zh-CN-YunxiNeural",
                "[Edge experimental/free online] China - Yunxi",
                "China",
                "Chinese",
                "zh-CN",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "fr-FR-DeniseNeural",
                "[Edge experimental/free online] France - Denise",
                "France",
                "French",
                "fr-FR",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "fr-FR-HenriNeural",
                "[Edge experimental/free online] France - Henri",
                "France",
                "French",
                "fr-FR",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "de-DE-KatjaNeural",
                "[Edge experimental/free online] Germany - Katja",
                "Germany",
                "German",
                "de-DE",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "de-DE-ConradNeural",
                "[Edge experimental/free online] Germany - Conrad",
                "Germany",
                "German",
                "de-DE",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "es-ES-ElviraNeural",
                "[Edge experimental/free online] Spain - Elvira",
                "Spain",
                "Spanish",
                "es-ES",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "es-ES-AlvaroNeural",
                "[Edge experimental/free online] Spain - Alvaro",
                "Spain",
                "Spanish",
                "es-ES",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "th-TH-PremwadeeNeural",
                "[Edge experimental/free online] Thailand - Premwadee",
                "Thailand",
                "Thai",
                "th-TH",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "th-TH-NiwatNeural",
                "[Edge experimental/free online] Thailand - Niwat",
                "Thailand",
                "Thai",
                "th-TH",
                "Male",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "id-ID-GadisNeural",
                "[Edge experimental/free online] Indonesia - Gadis",
                "Indonesia",
                "Indonesian",
                "id-ID",
                "Female",
                online=True,
                experimental=True,
            ),
            TtsVoice(
                "edge",
                "id-ID-ArdiNeural",
                "[Edge experimental/free online] Indonesia - Ardi",
                "Indonesia",
                "Indonesian",
                "id-ID",
                "Male",
                online=True,
                experimental=True,
            ),
        ]

    def check_available(self) -> tuple[bool, str]:
        try:
            import edge_tts  # noqa: F401
        except Exception as exc:
            return False, f"Chua cai edge-tts: {safe_error(exc)}"
        return True, "edge-tts import OK. Provider nay la experimental/free online va can mang."


def _voice_candidates(voice: str, fallback_voices: dict[str, list[str]]) -> list[str]:
    requested = (voice or "vi-VN-NamMinhNeural").strip()
    if requested in {"vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural"}:
        return [requested]
    prefix = requested[:5]
    candidates = [requested]
    candidates.extend(fallback_voices.get(prefix, []))
    candidates.extend(["vi-VN-HoaiMyNeural", "vi-VN-NamMinhNeural", "en-US-JennyNeural"])
    result: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in result:
            result.append(candidate)
    return result
