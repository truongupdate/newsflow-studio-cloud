from __future__ import annotations

import re
import shutil
import tempfile
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class TtsAdapter(Protocol):
    def synthesize_text(self, text: str, model: str, speed: float, output_wav: str | Path) -> str:
        ...


@dataclass(frozen=True)
class SynthesisResult:
    output_path: Path
    chunks: int
    characters: int


def read_text_file(path: str | Path) -> str:
    source = Path(path)
    last_error: UnicodeDecodeError | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1258", "cp1252"):
        try:
            return source.read_text(encoding=encoding).strip()
        except UnicodeDecodeError as exc:
            last_error = exc
    raise UnicodeError(f"Cannot read text file with supported encodings: {source}") from last_error


def chunk_text(text: str, *, max_chars: int = 1000) -> list[str]:
    if max_chars < 1:
        raise ValueError("max_chars must be at least 1.")
    cleaned = re.sub(r"[ \t]+", " ", str(text or "")).strip()
    if not cleaned:
        return []

    pieces = re.split(r"(?:\n{2,}|(?<=[.!?;:])\s+)", cleaned)
    chunks: list[str] = []
    pending = ""
    for piece in (part.strip() for part in pieces):
        if not piece:
            continue
        if len(piece) > max_chars:
            if pending:
                chunks.append(pending)
                pending = ""
            chunks.extend(_split_long_piece(piece, max_chars=max_chars))
            continue

        candidate = f"{pending} {piece}".strip() if pending else piece
        if len(candidate) <= max_chars:
            pending = candidate
            continue

        if pending:
            chunks.append(pending)
        pending = piece

    if pending:
        chunks.append(pending)
    return chunks


def build_output_path(
    txt_path: str | Path,
    voice_id: str,
    output_dir: str | Path,
    *,
    timestamp: str | None = None,
) -> Path:
    folder = Path(output_dir)
    safe_stem = _safe_filename(Path(txt_path).stem) or "txt"
    safe_voice = _safe_filename(str(voice_id).split(":", 1)[-1]) or "voice"
    output = folder / f"{safe_stem}__{safe_voice}.wav"
    if output.exists():
        stamp = timestamp or time.strftime("%Y%m%d_%H%M%S")
        output = folder / f"{safe_stem}__{safe_voice}__{stamp}.wav"
    return output


def concatenate_wav_segments(segment_paths: list[Path], output_path: str | Path) -> Path:
    if not segment_paths:
        raise ValueError("No WAV segments to concatenate.")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    audio_format: tuple[int, int, int, str, str] | None = None

    with wave.open(str(output), "wb") as output_wav:
        for segment in segment_paths:
            with wave.open(str(segment), "rb") as input_wav:
                params = input_wav.getparams()
                current_format = (
                    params.nchannels,
                    params.sampwidth,
                    params.framerate,
                    params.comptype,
                    params.compname,
                )
                if audio_format is None:
                    audio_format = current_format
                    output_wav.setnchannels(params.nchannels)
                    output_wav.setsampwidth(params.sampwidth)
                    output_wav.setframerate(params.framerate)
                    output_wav.setcomptype(params.comptype, params.compname)
                elif current_format != audio_format:
                    raise ValueError(f"Incompatible WAV segment format: {segment}")
                output_wav.writeframes(input_wav.readframes(params.nframes))
    return output


def synthesize_txt_to_wav(
    txt_path: str | Path,
    *,
    adapter: TtsAdapter,
    model: str,
    speed: float,
    output_dir: str | Path,
    progress: Callable[[int, int, str], None] | None = None,
) -> SynthesisResult:
    text = read_text_file(txt_path)
    if not text:
        raise ValueError("Text file is empty.")

    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("Text file has no readable content.")

    output_path = build_output_path(txt_path, model, output_dir)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="txt_nghitts_", dir=str(output_path.parent)))
    segments: list[Path] = []
    try:
        total = len(chunks)
        for index, chunk in enumerate(chunks, start=1):
            segment = temp_dir / f"segment_{index:04d}.wav"
            if progress is not None:
                progress(index, total, f"Creating segment {index}/{total}")
            adapter.synthesize_text(chunk, model, speed, segment)
            segments.append(segment)
        if progress is not None:
            progress(total, total, "Joining audio segments")
        concatenate_wav_segments(segments, output_path)
        return SynthesisResult(output_path=output_path, chunks=len(chunks), characters=len(text))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _split_long_piece(text: str, *, max_chars: int) -> list[str]:
    chunks: list[str] = []
    pending = ""
    for word in text.split():
        if len(word) > max_chars:
            if pending:
                chunks.append(pending)
                pending = ""
            chunks.extend(word[index : index + max_chars] for index in range(0, len(word), max_chars))
            continue

        candidate = f"{pending} {word}".strip() if pending else word
        if len(candidate) <= max_chars:
            pending = candidate
            continue

        if pending:
            chunks.append(pending)
        pending = word

    if pending:
        chunks.append(pending)
    return chunks


def _safe_filename(value: str) -> str:
    normalized = re.sub(r"[^\w.-]+", "_", value.strip(), flags=re.UNICODE)
    normalized = re.sub(r"_+", "_", normalized).strip("._ ")
    return normalized[:120]
