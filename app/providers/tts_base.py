from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class TtsVoice:
    provider: str
    voice: str
    label: str
    country: str = ""
    language: str = ""
    locale: str = ""
    gender: str = ""
    online: bool = False
    experimental: bool = False

    @property
    def choice(self) -> str:
        return f"{self.provider}:{self.voice}" if self.provider and self.voice else self.voice


@dataclass(slots=True)
class TtsSynthesisRequest:
    text: str
    voice: str
    speed: float
    output_path: str
    rate: str = "+0%"
    pitch: str = "+0Hz"


def parse_synthesize_request(
    text: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    default_voice: str = "",
    default_output_path: str = "",
    default_rate: str = "+0%",
    default_pitch: str = "+0Hz",
) -> TtsSynthesisRequest:
    """Accept both old synthesize(text, output_path, voice=...) and the new common API.

    New common API: synthesize(text, voice, speed, output_path).
    """

    data = dict(kwargs)
    voice = str(data.pop("voice", "") or default_voice or "")
    output_path = str(data.pop("output_path", "") or default_output_path or "")
    rate = str(data.pop("rate", "") or default_rate or "+0%")
    pitch = str(data.pop("pitch", "") or default_pitch or "+0Hz")
    speed_value: Any = data.pop("speed", None)

    if len(args) >= 3:
        voice = str(args[0] or voice)
        speed_value = args[1]
        output_path = str(args[2] or output_path)
    elif len(args) == 2:
        first, second = args
        if _looks_like_audio_path(second):
            voice = str(first or voice)
            output_path = str(second or output_path)
        else:
            voice = str(first or voice)
            speed_value = second
    elif len(args) == 1:
        first = args[0]
        if _looks_like_audio_path(first) and not output_path:
            output_path = str(first)
        else:
            voice = str(first or voice)

    speed = _speed_to_float(speed_value, rate)
    if not rate and speed:
        rate = speed_to_edge_rate(speed)
    return TtsSynthesisRequest(
        text=normalize_tts_text(text, truncate_chars=0),
        voice=voice.strip(),
        speed=speed,
        output_path=output_path.strip(),
        rate=rate.strip() or speed_to_edge_rate(speed),
        pitch=pitch.strip() or "+0Hz",
    )


def normalize_tts_text(text: str, *, truncate_chars: int = 0) -> str:
    value = str(text or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", value)
    value = value.replace("…", ".").replace("“", '"').replace("”", '"').replace("’", "'")
    
    # Vietnamese specific TTS fixes
    value = re.sub(r"\b9\.999\b", "9999", value)  # Vàng 4 số 9
    value = re.sub(r"\bDOJI\b", "Đô-zi", value, flags=re.IGNORECASE)
    value = re.sub(r"\bgram\b", "gam", value, flags=re.IGNORECASE)
    
    # Dates: 23/8 -> ngày 23 tháng 8
    value = re.sub(r"\b(\d{1,2})/(\d{1,2})\b", r"ngày \1 tháng \2", value)
    
    # Ranges: 14,46 - 14,76 -> từ 14,46 đến 14,76
    value = re.sub(r"\b(\d+(?:,\d+)?)\s*-\s*(\d+(?:,\d+)?)\b", r"từ \1 đến \2", value)
    
    value = " ".join(value.split())
    if not any(char.isalnum() for char in value):
        return ""
    if truncate_chars and len(value) > truncate_chars:
        return value[:truncate_chars].strip()
    return value.strip()


def speed_to_edge_rate(speed: float) -> str:
    percent = int(round((max(0.25, float(speed or 1.0)) - 1.0) * 100))
    return f"{percent:+d}%"


def edge_rate_to_speed(rate: str) -> float:
    match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", str(rate or ""))
    if not match:
        return 1.0
    return max(0.25, 1.0 + float(match.group(1)) / 100.0)


def finalize_audio_output(
    source_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg_path: str = "ffmpeg",
) -> str:
    source = Path(source_path)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() == output.resolve():
        return str(output)
    if output.suffix.lower() == source.suffix.lower():
        shutil.copy2(source, output)
        return str(output)
    if output.suffix.lower() in {".mp3", ".wav"} and _ffmpeg_available(ffmpeg_path):
        command = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            str(source),
        ]
        if output.suffix.lower() == ".wav":
            command.extend(["-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le"])
        else:
            command.extend(["-c:a", "libmp3lame", "-b:a", "192k"])
        command.append(str(output))
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if process.returncode == 0 and valid_audio_file(output):
            return str(output)
        raise RuntimeError((process.stderr or process.stdout or "FFmpeg audio conversion failed")[-1200:])
    shutil.copy2(source, output)
    return str(output)


def valid_audio_file(path: str | Path, *, min_bytes: int = 128) -> bool:
    target = Path(path)
    if not target.exists() or target.stat().st_size <= min_bytes:
        return False
    if target.suffix.lower() == ".wav":
        try:
            with wave.open(str(target), "rb") as wav:
                return wav.getnchannels() >= 1 and wav.getframerate() > 0 and wav.getnframes() > 0
        except Exception:
            return False
    return True


def content_cache_key(
    *,
    provider_chain: list[str],
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    output_suffix: str,
) -> str:
    payload = json.dumps(
        {
            "providers": provider_chain,
            "text": normalize_tts_text(text, truncate_chars=0),
            "voice": voice,
            "rate": rate,
            "pitch": pitch,
            "output_suffix": output_suffix.lower(),
            "version": 1,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def provider_cache_dir(output_path: str | Path) -> Path:
    return Path(output_path).parent / ".tts_cache"


def safe_error(exc: Exception | str, *, limit: int = 500) -> str:
    text = str(exc)
    text = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", text, flags=re.IGNORECASE)
    text = re.sub(r"(api[_-]?key|token|secret)=([^\s&]+)", r"\1=***", text, flags=re.IGNORECASE)
    return text[:limit]


def piper_model_candidates(project_root: Path | None = None) -> list[Path]:
    roots: list[Path] = []
    if project_root is not None:
        roots.append(project_root / "models" / "piper")
    roots.extend(
        [
            Path.cwd() / "models" / "piper",
            Path.home() / ".local" / "share" / "piper",
            Path.home() / "piper",
        ]
    )
    env_dir = os.environ.get("PIPER_VOICE_DIR") or os.environ.get("PIPER_MODELS_DIR")
    if env_dir:
        roots.insert(0, Path(env_dir))

    seen: set[str] = set()
    models: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.onnx")):
            if path.name.endswith(".onnx.json"):
                continue
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            models.append(path)
    return models


def infer_country_from_locale(locale: str) -> str:
    value = str(locale or "").strip()
    mapping = {
        "vi-vn": "Vietnam",
        "en-us": "United States",
        "en-gb": "United Kingdom",
        "ja-jp": "Japan",
        "ko-kr": "South Korea",
        "zh-cn": "China",
        "fr-fr": "France",
        "de-de": "Germany",
        "es-es": "Spain",
        "th-th": "Thailand",
        "id-id": "Indonesia",
        "pt-br": "Brazil",
        "it-it": "Italy",
        "ru-ru": "Russia",
        "ar-sa": "Saudi Arabia",
        "hi-in": "India",
    }
    return mapping.get(value.lower(), value.upper() if value else "")


def retry_sleep(attempt: int, *, base: float = 0.8, cap: float = 8.0) -> None:
    time.sleep(min(cap, base * (2 ** max(0, attempt - 1))))


def _speed_to_float(value: Any, rate: str) -> float:
    if value is None or value == "":
        return edge_rate_to_speed(rate)
    if isinstance(value, (int, float)):
        return max(0.25, float(value))
    text = str(value).strip()
    if text.endswith("%") or text.startswith(("+", "-")):
        return edge_rate_to_speed(text)
    with contextlib.suppress(ValueError):
        return max(0.25, float(text))
    return edge_rate_to_speed(rate)


def _looks_like_audio_path(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    suffix = Path(text).suffix.lower()
    return suffix in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"} or "\\" in text or "/" in text


def _ffmpeg_available(ffmpeg_path: str) -> bool:
    if Path(ffmpeg_path).exists():
        return True
    return bool(shutil.which(ffmpeg_path))


def retry_backoff_seconds(attempt: int, *, base: float = 0.9, cap: float = 8.0, jitter: float = 0.0) -> float:
    """Exponential backoff with optional jitter, shared by retrying TTS providers."""
    delay = min(cap, base * (2 ** max(0, int(attempt) - 1)))
    if jitter:
        delay += random.uniform(0.0, jitter)
    return delay


class FileBasedTtsProvider:
    """Base for TTS providers that render audio into a temp file then finalize.

    Centralizes the parse-request / validate / tempdir / validate-audio / finalize
    skeleton that was duplicated across the ElevenLabs, FPT, Melo and Piper
    providers. Subclasses implement ``_render_audio`` to write audio into the given
    temp path; the base validates the result and copies/transcodes to the final path.
    """

    name = "tts"
    display_name = "TTS"
    default_voice = ""
    file_extension = "wav"
    temp_prefix = "tts_"
    ffmpeg_path = "ffmpeg"

    def _require_ready(self, request: TtsSynthesisRequest) -> None:
        """Hook for subclasses to validate config/text. Raise on failure."""
        return None

    def _render_audio(self, request: TtsSynthesisRequest, tmp_path: Path) -> None:
        raise NotImplementedError

    def _resolve_voice(self, request: TtsSynthesisRequest) -> TtsSynthesisRequest:
        """Hook for subclasses to adjust the request (e.g. resolve a model path)."""
        return request

    def synthesize(self, text: str, *args: Any, **kwargs: Any) -> str:
        request = parse_synthesize_request(
            text,
            args,
            kwargs,
            default_voice=self.default_voice,
        )
        request = self._resolve_voice(request)
        self._require_ready(request)
        if not request.output_path:
            raise RuntimeError(f"Thieu output_path cho {self.display_name}.")
        output = Path(request.output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=self.temp_prefix) as tmp:
            tmp_path = Path(tmp) / f"audio.{self.file_extension}"
            self._render_audio(request, tmp_path)
            if not valid_audio_file(tmp_path):
                raise RuntimeError(f"{self.display_name} khong tao duoc audio {self.file_extension.upper()} hop le.")
            return finalize_audio_output(tmp_path, output, ffmpeg_path=self.ffmpeg_path)
