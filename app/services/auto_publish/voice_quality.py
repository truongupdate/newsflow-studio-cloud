"""Post-TTS quality checks shared by the Auto Publish pipeline."""

from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MIN_VOICE_SECONDS = 45.0
TARGET_VOICE_WPM_MIN = 175.0
TARGET_VOICE_WPM_MAX = 205.0
# Whisper can produce a semantically usable Vietnamese transcript with a lower
# token similarity than the strict validation threshold.  Keep a floor so very
# poor or truncated audio still fails the render gate.
MIN_USABLE_ASR_SIMILARITY = 0.60

_LOCAL_WHISPER_TRANSCRIBE_LOCK = threading.Lock()
_LOCAL_WHISPER_CUDA_BROKEN = False


@dataclass(frozen=True, slots=True)
class VoicePaceResult:
    duration_seconds: float
    word_count: int
    wpm: float
    accepted: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TranscriptComparison:
    similarity: float
    accepted: bool
    missing_final_sentence: bool
    critical_mismatches: tuple[str, ...]
    repeated_phrases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AudioContinuityResult:
    accepted: bool
    silence_events: int
    silence_density: float
    opening_silence_events: int
    max_volume_db: float | None
    reasons: tuple[str, ...]


def is_usable_auto_publish_transcript(comparison: TranscriptComparison | None) -> bool:
    """Return whether a noisy ASR result is safe to keep as a warning.

    Auto Publish must not stall on normal Whisper substitutions (especially
    Vietnamese names and numbers), but it still rejects truncated transcripts
    and the phrase loops that indicate broken TTS output.
    """
    return bool(
        comparison
        and comparison.similarity >= MIN_USABLE_ASR_SIMILARITY
        and not comparison.missing_final_sentence
        and not comparison.repeated_phrases
    )


def select_voice_speed_percent(voice_name: object, saved_percent: object) -> int:
    """Return a bounded speed; OmniVoice defaults to the requested 1.3x pace."""
    is_omnivoice = str(voice_name or "").casefold().startswith("omnivoice:")
    try:
        saved = round(float(saved_percent))
    except (TypeError, ValueError):
        saved = 130 if is_omnivoice else 100
    # 100% was the legacy OmniVoice default and produced the slow narration
    # reported by Auto Publish. Promote that legacy value to the requested
    # 1.3x target while preserving other explicit user speeds.
    if is_omnivoice and saved == 100:
        saved = 130
    return max(60, min(160, saved))


def _word_tokens(text: object) -> list[str]:
    return re.findall(r"\w+", str(text or ""), flags=re.UNICODE)


def evaluate_voice_pace(text: object, *, duration_seconds: object) -> VoicePaceResult:
    try:
        duration = max(0.0, float(duration_seconds))
    except (TypeError, ValueError):
        duration = 0.0
    word_count = len(_word_tokens(text))
    wpm = round((word_count * 60.0 / duration), 1) if duration > 0 else 0.0
    reasons: list[str] = []
    if duration < MIN_VOICE_SECONDS:
        reasons.append("duration")
    if wpm < TARGET_VOICE_WPM_MIN or wpm > TARGET_VOICE_WPM_MAX:
        reasons.append("pace")
    return VoicePaceResult(duration, word_count, wpm, not reasons, tuple(reasons))


def build_pause_aware_text(text: object) -> str:
    """Add punctuation tokens that Vietnamese local TTS treats as brief rests."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return ""
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()]
    if len(sentences) < 2:
        return cleaned
    output = sentences[0]
    for sentence in sentences[1:]:
        is_closing = bool(
            re.match(r"^(?:theo\s+bạn|bạn\s+nghĩ|bạn\s+sẽ|bạn\s+thấy)\b", sentence, re.IGNORECASE)
        )
        output += (" ... ... " if is_closing else " ... ") + sentence
    return output


def _number_to_vietnamese(value: int) -> str:
    if value == 0:
        return "không"
    if value >= 1_000_000:
        millions, rest = divmod(value, 1_000_000)
        prefix = f"{_number_to_vietnamese(millions)} triệu"
        return prefix if rest == 0 else f"{prefix} {_number_to_vietnamese(rest)}"
    if value >= 1000:
        thousands, rest = divmod(value, 1000)
        prefix = f"{_number_to_vietnamese(thousands)} nghìn"
        return prefix if rest == 0 else f"{prefix} {_number_to_vietnamese(rest)}"
    if value >= 100:
        hundreds, rest = divmod(value, 100)
        prefix = f"{_number_to_vietnamese(hundreds)} trăm"
        if rest == 0:
            return prefix
        if rest < 10:
            return f"{prefix} linh {_number_to_vietnamese(rest)}"
        return f"{prefix} {_number_to_vietnamese(rest)}"
    if value >= 10:
        tens, ones = divmod(value, 10)
        prefix = "mười" if tens == 1 else f"{_number_to_vietnamese(tens)} mươi"
        if ones == 0:
            return prefix
        if ones == 1 and tens > 1:
            return f"{prefix} mốt"
        if ones == 5:
            return f"{prefix} lăm"
        return f"{prefix} {_number_to_vietnamese(ones)}"
    return ("", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")[value]


def _expand_digits(text: str) -> str:
    text = re.sub(r"\b(\d{1,2})[./-](\d{1,2})\b", r"\1 tháng \2", text)

    def replace(match: re.Match[str]) -> str:
        digits = match.group(0).replace(".", "").replace(",", "")
        return _number_to_vietnamese(int(digits)) if digits.isdigit() else match.group(0)

    return re.sub(r"\b\d+(?:[.,]\d+)?\b", replace, text)


def _canonical_text(text: object) -> str:
    source = str(text or "").casefold()
    source = re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)", " ", source)
    expanded = _expand_digits(source)
    folded = unicodedata.normalize("NFD", expanded)
    stripped = "".join(ch for ch in folded if not unicodedata.combining(ch)).replace("đ", "d")
    stripped = re.sub(r"\b(?:ki|ky)\s+lo\s+gam\b", "kilogam", stripped)
    stripped = re.sub(r"\bkg\b", "kilogam", stripped)
    return re.sub(r"[^a-z0-9]+", " ", stripped).strip()


def _last_sentence(text: object) -> str:
    parts = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+", str(text or "").strip())
        if part.strip()
    ]
    return parts[-1] if parts else str(text or "")


def compare_voice_transcript(
    expected: object,
    actual: object,
    *,
    critical_text: object | None = None,
) -> TranscriptComparison:
    expected_text = str(expected or "").strip()
    actual_text = str(actual or "").strip()
    canonical_expected = _canonical_text(expected_text)
    canonical_actual = _canonical_text(actual_text)
    similarity = SequenceMatcher(
        None,
        canonical_expected.split(),
        canonical_actual.split(),
    ).ratio()

    final_expected = set(_canonical_text(_last_sentence(expected_text)).split())
    actual_tail = set(canonical_actual.split()[-max(12, len(final_expected) * 2) :])
    final_overlap = len(final_expected & actual_tail) / max(1, len(final_expected))
    missing_final = bool(final_expected) and final_overlap < 0.65

    mismatches: list[str] = []
    expected_tokens = canonical_expected.split()
    actual_tokens = canonical_actual.split()
    repeated_phrases: list[str] = []
    # Reject a phrase that occurs contiguously more often in ASR than in the
    # source. This catches OmniVoice loops that text-level dedupe cannot see.
    for size in range(min(8, len(expected_tokens)), 2, -1):
        for start in range(0, len(expected_tokens) - size + 1):
            phrase_tokens = expected_tokens[start : start + size]
            expected_count = sum(
                expected_tokens[index : index + size] == phrase_tokens
                for index in range(len(expected_tokens) - size + 1)
            )
            actual_count = sum(
                actual_tokens[index : index + size] == phrase_tokens
                for index in range(len(actual_tokens) - size + 1)
            )
            if actual_count > expected_count and actual_count >= 2:
                repeated_phrases.append(" ".join(phrase_tokens))
        if repeated_phrases:
            break
    critical_source = str(expected_text if critical_text is None else critical_text)
    actual_numbers = set(re.findall(r"\d+(?:[.,]\d+)?", actual_text))
    for raw in re.findall(r"\b\d+(?:[.,]\d+)?\b", critical_source):
        spoken = _canonical_text(raw)
        normalized_actual_numbers = {value.replace(",", ".") for value in actual_numbers}
        decimal_asr_match = False
        decimal_parts = re.fullmatch(r"(\d+)\.(\d)", raw)
        if decimal_parts:
            left = _canonical_text(decimal_parts.group(1))
            right = _canonical_text(decimal_parts.group(2))
            decimal_asr_match = bool(
                re.search(
                    rf"(?:^| ){re.escape(left)}\s+(?:phay|phai)\s+{re.escape(right)}(?: |$)",
                    canonical_actual,
                )
            )
        numeric_mismatch = (
            bool(actual_numbers)
            and raw.replace(",", ".") not in normalized_actual_numbers
            and not decimal_asr_match
        )
        spoken_mismatch = bool(spoken) and not re.search(
            rf"(?:^| ){re.escape(spoken)}(?: |$)",
            canonical_actual,
        )
        if numeric_mismatch or (not actual_numbers and spoken_mismatch):
            mismatches.append(raw)

    accepted = similarity >= 0.72 and not missing_final and not mismatches and not repeated_phrases
    return TranscriptComparison(
        similarity=round(similarity, 4),
        accepted=accepted,
        missing_final_sentence=missing_final,
        critical_mismatches=tuple(dict.fromkeys(mismatches)),
        repeated_phrases=tuple(dict.fromkeys(repeated_phrases)),
    )


def normalize_audio_file(
    audio_path: Path,
    *,
    ffmpeg_path: str = "ffmpeg",
    runner: Callable[..., Any] = subprocess.run,
) -> bool:
    """Normalize narration with MP3-safe headroom, replacing the source safely."""
    source = Path(audio_path)
    if not source.exists():
        return False
    target = source.with_name(f"{source.stem}.normalized{source.suffix}")
    codec = "pcm_s16le" if source.suffix.casefold() == ".wav" else "libmp3lame"
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-af",
        "loudnorm=I=-15:LRA=11:TP=-4,alimiter=limit=0.631:level=false",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-c:a",
        codec,
    ]
    if codec == "libmp3lame":
        command.extend(["-b:a", "128k"])
    command.append(str(target))
    try:
        result = runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except Exception:
        return False
    if result.returncode != 0 or not target.exists() or target.stat().st_size < 8:
        target.unlink(missing_ok=True)
        return False
    try:
        target.replace(source)
    except PermissionError:
        # Windows can briefly hold the source MP3 open (for example while an
        # audio probe is finishing). Copy the completed temp file in place so
        # normalization does not fail the quality loop spuriously.
        source.write_bytes(target.read_bytes())
        target.unlink(missing_ok=True)
    return True


def evaluate_audio_continuity(
    audio_path: Path,
    *,
    duration_seconds: float,
    ffmpeg_path: str = "ffmpeg",
    runner: Callable[..., Any] = subprocess.run,
) -> AudioContinuityResult:
    """Detect excessive micro-pauses and clipping in rendered narration."""
    source = Path(audio_path)
    try:
        duration = max(0.0, float(duration_seconds))
    except (TypeError, ValueError):
        duration = 0.0
    unavailable = AudioContinuityResult(True, 0, 0.0, 0, None, ())
    if not source.exists() or duration <= 0:
        return unavailable

    command = [
        ffmpeg_path,
        "-hide_banner",
        "-i",
        str(source),
        "-af",
        "silencedetect=noise=-38dB:d=0.12,volumedetect",
        "-f",
        "null",
        "-",
    ]
    try:
        result = runner(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except Exception:
        return unavailable
    if result.returncode != 0:
        return unavailable

    stderr = str(result.stderr or "")
    silence_starts = [
        float(value)
        for value in re.findall(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)", stderr)
    ]
    volume_match = re.search(
        r"max_volume:\s*(-?(?:inf|[0-9]+(?:\.[0-9]+)?))\s*dB",
        stderr,
        re.IGNORECASE,
    )
    max_volume_db: float | None = None
    if volume_match and "inf" not in volume_match.group(1).casefold():
        max_volume_db = float(volume_match.group(1))

    silence_events = len(silence_starts)
    silence_density = silence_events / duration
    opening_events = sum(start <= 5.0 for start in silence_starts)
    reasons: list[str] = []
    if silence_density > 0.80:
        reasons.append("fragmentation")
    if opening_events > 6:
        reasons.append("opening_fragmentation")
    if max_volume_db is not None and max_volume_db > -0.3:
        reasons.append("clipping")

    return AudioContinuityResult(
        accepted=not reasons,
        silence_events=silence_events,
        silence_density=round(silence_density, 4),
        opening_silence_events=opening_events,
        max_volume_db=max_volume_db,
        reasons=tuple(reasons),
    )


@lru_cache(maxsize=4)
def _load_local_whisper_model(model_source: str, device: str) -> Any:
    from faster_whisper import WhisperModel

    if device == "cuda":
        return WhisperModel(
            model_source,
            device="cuda",
            compute_type="int8_float16",
            local_files_only=True,
            num_workers=1,
        )
    if device == "cpu":
        return WhisperModel(
            model_source,
            device="cpu",
            compute_type="int8",
            cpu_threads=max(1, (os.cpu_count() or 2) - 1),
            local_files_only=True,
            num_workers=1,
        )
    raise ValueError(f"Unsupported Whisper device: {device}")


@lru_cache(maxsize=1)
def _local_whisper_cuda_runtime_available() -> bool:
    """Return whether the CUDA runtime required by faster-whisper is loadable."""
    if os.name != "nt":
        return True
    try:
        ctypes.WinDLL("cublas64_12.dll")
    except OSError:
        return False
    return True


def transcribe_local_audio(audio_path: Path, *, model_name: str = "small") -> str | None:
    """Transcribe with a locally cached faster-whisper model, never downloading."""
    global _LOCAL_WHISPER_CUDA_BROKEN

    source = Path(audio_path)
    if not source.exists():
        return None

    with _LOCAL_WHISPER_TRANSCRIBE_LOCK:
        if (
            not _LOCAL_WHISPER_CUDA_BROKEN
            and not _local_whisper_cuda_runtime_available()
        ):
            _LOCAL_WHISPER_CUDA_BROKEN = True
            logger.warning(
                "Local Whisper CUDA unavailable because cublas64_12.dll is missing; "
                "falling back to CPU"
            )
        try:
            from faster_whisper.utils import download_model
        except Exception as exc:
            logger.warning("Local Whisper model unavailable: %s", exc)
            return None
        devices = ("cpu",) if _LOCAL_WHISPER_CUDA_BROKEN else ("cuda", "cpu")
        for device in devices:
            try:
                runtime_model = model_name if device == "cuda" else "base"
                model_source = str(
                    download_model(runtime_model, local_files_only=True)
                )
                model = _load_local_whisper_model(model_source, device)
                logger.info(
                    "Local Whisper transcribe start device=%s model=%s audio=%s",
                    device,
                    runtime_model,
                    source,
                )
                segments, _info = model.transcribe(
                    str(source),
                    language="vi",
                    beam_size=3 if device == "cuda" else 1,
                    best_of=3 if device == "cuda" else 1,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 300, "speech_pad_ms": 200},
                    temperature=0.0,
                    condition_on_previous_text=False,
                )
                transcript = " ".join(
                    str(segment.text or "").strip() for segment in segments
                ).strip()
                return transcript or None
            except Exception as exc:
                logger.warning(
                    "Local Whisper transcribe failed device=%s audio=%s: %s",
                    device,
                    source,
                    exc,
                )
                if device == "cuda":
                    _LOCAL_WHISPER_CUDA_BROKEN = True
        return None
