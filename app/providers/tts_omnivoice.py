from __future__ import annotations

import atexit
import hashlib
import importlib
import io
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

# Reduces CUDA allocator fragmentation on repeated OmniVoice generations.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

from app.core.voice_clone_store import VoiceCloneStore
from app.providers.tts_base import (
    TtsVoice,
    finalize_audio_output,
    parse_synthesize_request,
    safe_error,
    valid_audio_file,
)

_PYTHON_MODEL_CACHE: dict[tuple[str, str, str], object] = {}
_PYTHON_PROMPT_CACHE: dict[str, object] = {}
_AUDIOCPP_SERVER_LOCK = threading.Lock()
_AUDIOCPP_SERVER_PROCESS: subprocess.Popen[str] | None = None
_AUDIOCPP_CLEANUP_REGISTERED = False
_DESIGN_INSTRUCT_ALIASES = {
    "vietnamese warm female narrator": "female, young adult, moderate pitch",
    "vietnamese deep male documentary narrator": "male, middle-aged, low pitch",
    "deep vietnamese narrator": "male, middle-aged, low pitch",
    "vietnamese emotional storyteller": "female, young adult, high pitch",
}
_VALID_DESIGN_ITEMS = {
    "male",
    "female",
    "child",
    "teenager",
    "young adult",
    "middle-aged",
    "elderly",
    "very low pitch",
    "low pitch",
    "moderate pitch",
    "high pitch",
    "very high pitch",
    "whisper",
    "american accent",
    "british accent",
    "australian accent",
}
_MAX_CHUNK_CHARS = int(os.getenv("OMNIVOICE_MAX_CHUNK_CHARS", "260") or "260")
_AUDIOCPP_CLONE_MAX_CHUNK_CHARS = int(
    os.getenv("OMNIVOICE_AUDIOCPP_CLONE_MAX_CHUNK_CHARS", "420") or "420"
)
_AUDIOCPP_PACED_CLONE_MAX_CHUNK_CHARS = int(
    os.getenv("OMNIVOICE_AUDIOCPP_PACED_CLONE_MAX_CHUNK_CHARS", "180") or "180"
)
_CHUNK_PACE_TARGET_WPM = 200.0
_CHUNK_PACE_MIN_WPM = 180.0
_CHUNK_PACE_MAX_WPM = 220.0
_REPEATED_WORD_EXCEPTIONS = {"tu", "từ", "dan", "dần", "lan", "lần", "mai", "mãi"}
_FILLER_REPEAT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(?:\bth\u00f4ng tin n\u00e0y\b[\s,.;:-]*){1,}"),
)
logger = logging.getLogger(__name__)

class OmniVoiceTtsProvider:
    name = "omnivoice"
    display_name = "OmniVoice voice clone"
    default_voice = "auto"

    def __init__(
        self,
        *,
        cli_path: str = "omnivoice-infer",
        ffmpeg_path: str = "ffmpeg",
        clone_store: VoiceCloneStore | None = None,
        backend: str | None = None,
    ) -> None:
        self.cli_path = cli_path or "omnivoice-infer"
        self.ffmpeg_path = ffmpeg_path
        self.clone_store = clone_store or VoiceCloneStore()
        self.backend = str(
            backend or os.getenv("OMNIVOICE_BACKEND", "auto") or "auto"
        ).strip().lower()

    def synthesize(self, text: str, *args, **kwargs) -> str:
        preview = bool(kwargs.pop("preview", False))
        cancel_event = kwargs.pop("cancel_event", None)
        quality_attempt = int(kwargs.pop("quality_attempt", 0) or 0)
        normalize_chunk_pace = bool(kwargs.pop("normalize_chunk_pace", False))
        emotion_segments = _coerce_emotion_segments(kwargs.pop("emotion_segments", None))
        request = parse_synthesize_request(text, args, kwargs, default_voice=self.default_voice)
        if not request.output_path:
            raise ValueError("Thieu output_path cho OmniVoice.")
        if not request.text:
            raise ValueError("Khong co noi dung hop le de tao voice OmniVoice.")
        voice, emotion = _split_emotion(request.voice or self.default_voice)
        voice_mode = _parse_voice_mode(voice)
        clean_text = _sanitize_omnivoice_text(request.text)
        output = Path(request.output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        started = time.perf_counter()
        logger.info(
            "OmniVoice synth start voice=%s mode=%s preview=%s chars=%d output=%s",
            voice,
            voice_mode["mode"],
            preview,
            len(request.text),
            output,
        )
        continuous_clone = voice_mode["mode"] == "clone" and self._uses_audiocpp()
        if continuous_clone and emotion_segments:
            logger.info(
                "OmniVoice clone ignores %d emotion segments to preserve one voice",
                len(emotion_segments),
            )
        with tempfile.TemporaryDirectory(prefix="omnivoice_tts_") as tmp_dir:
            tmp_wav = Path(tmp_dir) / "omnivoice.wav"
            if emotion_segments and not preview and not continuous_clone:
                chunk_wavs: list[Path] = []
                logger.info("OmniVoice synth emotion segments=%d", len(emotion_segments))
                for index, segment in enumerate(emotion_segments, start=1):
                    segment_text = _prepare_omnivoice_synth_text(segment["text"])
                    if not segment_text:
                        continue
                    chunk_path = Path(tmp_dir) / f"omnivoice_emotion_{index:03d}.wav"
                    self._synthesize_one(
                        segment_text,
                        chunk_path,
                        voice_mode=voice_mode,
                        emotion=segment["emotion"] or emotion,
                        preview=False,
                        speed=request.speed,
                        cancel_event=cancel_event,
                        quality_attempt=quality_attempt,
                    )
                    if not valid_audio_file(chunk_path):
                        raise RuntimeError(f"OmniVoice emotion segment {index} khong tao file audio hop le.")
                    chunk_wavs.append(chunk_path)
                if not chunk_wavs:
                    raise RuntimeError("OmniVoice khong co emotion segment hop le.")
                _concat_wav_chunks(chunk_wavs, tmp_wav, ffmpeg_path=self.ffmpeg_path)
            elif not continuous_clone and self._uses_native_long_form():
                self._synthesize_one(
                    _prepare_omnivoice_synth_text(clean_text),
                    tmp_wav,
                    voice_mode=voice_mode,
                    emotion=emotion,
                    preview=preview,
                    speed=request.speed,
                    cancel_event=cancel_event,
                    quality_attempt=quality_attempt,
                )
            else:
                max_chunk_chars = (
                    (
                        _AUDIOCPP_PACED_CLONE_MAX_CHUNK_CHARS
                        if normalize_chunk_pace
                        else _AUDIOCPP_CLONE_MAX_CHUNK_CHARS
                    )
                    if continuous_clone
                    else _MAX_CHUNK_CHARS
                )
                chunks = _split_omnivoice_chunks(clean_text, max_chars=max_chunk_chars)
                if preview or len(chunks) <= 1:
                    self._synthesize_one(
                        _prepare_omnivoice_synth_text(clean_text),
                        tmp_wav,
                        voice_mode=voice_mode,
                        emotion=emotion,
                        preview=preview,
                        speed=request.speed,
                        cancel_event=cancel_event,
                        quality_attempt=quality_attempt,
                    )
                else:
                    chunk_wavs = []
                    logger.info(
                        "OmniVoice synth chunked chunks=%d max_chars=%d",
                        len(chunks),
                        max_chunk_chars,
                    )
                    for index, chunk in enumerate(chunks, start=1):
                        chunk_path = Path(tmp_dir) / f"omnivoice_part_{index:03d}.wav"
                        self._synthesize_one(
                            _prepare_omnivoice_synth_text(chunk),
                            chunk_path,
                            voice_mode=voice_mode,
                            emotion=emotion,
                            preview=False,
                            speed=request.speed,
                            cancel_event=cancel_event,
                            quality_attempt=quality_attempt,
                        )
                        if not valid_audio_file(chunk_path):
                            raise RuntimeError(f"OmniVoice chunk {index} khong tao file audio hop le.")
                        if continuous_clone and normalize_chunk_pace:
                            _normalize_omnivoice_chunk_pace(
                                chunk,
                                chunk_path,
                                ffmpeg_path=self.ffmpeg_path,
                            )
                        chunk_wavs.append(chunk_path)
                    _concat_wav_chunks(chunk_wavs, tmp_wav, ffmpeg_path=self.ffmpeg_path)
            if not valid_audio_file(tmp_wav):
                raise RuntimeError("OmniVoice khong tao file audio hop le.")
            result = _finalize_omnivoice_audio(tmp_wav, output, ffmpeg_path=self.ffmpeg_path)
        elapsed = time.perf_counter() - started
        size = output.stat().st_size if output.exists() else 0
        logger.info(
            "OmniVoice synth done voice=%s preview=%s elapsed=%.2fs size=%d output=%s",
            voice,
            preview,
            elapsed,
            size,
            output,
        )
        return result

    def _synthesize_one(
        self,
        text: str,
        output_path: Path,
        *,
        voice_mode: dict[str, str],
        emotion: str,
        preview: bool,
        speed: float,
        cancel_event: object | None = None,
        quality_attempt: int = 0,
    ) -> None:
        if _event_is_set(cancel_event):
            raise RuntimeError("OmniVoice synthesis cancelled")
        if self._uses_audiocpp():
            self._synthesize_with_audiocpp(
                text,
                output_path,
                voice_mode=voice_mode,
                emotion=emotion,
                speed=speed,
                preview=preview,
                quality_attempt=quality_attempt,
            )
        elif self._uses_python_api():
            self._synthesize_with_python_api(
                text,
                output_path,
                voice_mode=voice_mode,
                emotion=emotion,
                speed=speed,
                preview=preview,
                quality_attempt=quality_attempt,
            )
        elif self._has_cli():
            self._synthesize_with_cli(
                text,
                output_path,
                voice_mode=voice_mode,
                emotion=emotion,
                preview=preview,
                speed=speed,
                cancel_event=cancel_event,
            )
        else:
            self._synthesize_with_python_api(
                text,
                output_path,
                voice_mode=voice_mode,
                emotion=emotion,
                speed=speed,
                preview=preview,
                quality_attempt=quality_attempt,
            )
        if _event_is_set(cancel_event):
            raise RuntimeError("OmniVoice synthesis cancelled")

    def _uses_python_api(self) -> bool:
        if self.backend in {"cli", "audiocpp"}:
            return False
        if self.backend not in {"python", "auto"}:
            raise ValueError(f"OmniVoice backend khong hop le: {self.backend}")
        if self.backend == "auto" and self._audiocpp_available():
            return False
        return _import_optional_module("omnivoice") is not None

    def _uses_audiocpp(self) -> bool:
        if self.backend == "audiocpp":
            if not self._audiocpp_available():
                raise RuntimeError(_audiocpp_install_hint())
            return True
        return self.backend == "auto" and self._audiocpp_available()

    def _uses_native_long_form(self) -> bool:
        return self._uses_audiocpp() or self._uses_python_api()

    def _audiocpp_available(self) -> bool:
        return _audiocpp_server_path().exists() and _audiocpp_model_path().exists()

    def list_voices(self) -> list[TtsVoice]:
        voices = [
            TtsVoice(
                "omnivoice",
                "auto",
                "[OmniVoice clone] Auto voice",
                "Multilingual",
                "Multilingual",
                "",
                experimental=True,
            ),
            TtsVoice(
                "omnivoice",
                "design:female, young adult, moderate pitch",
                "[OmniVoice design] Female warm narrator",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Female",
                experimental=True,
            ),
            TtsVoice(
                "omnivoice",
                "design:male, middle-aged, low pitch",
                "[OmniVoice design] Male deep documentary narrator",
                "Vietnam",
                "Vietnamese",
                "vi-VN",
                "Male",
                experimental=True,
            ),
        ]
        for profile in self.clone_store.list_profiles():
            voices.append(
                TtsVoice(
                    "omnivoice",
                    f"clone:{profile.profile_id}",
                    f"[OmniVoice cloned] {profile.name}",
                    "Custom",
                    profile.language,
                    "",
                    "",
                    experimental=True,
                )
            )
        return voices

    def check_available(self) -> tuple[bool, str]:
        if self._audiocpp_available():
            return True, "audio.cpp OmniVoice Q8 CUDA OK"
        cli_path = self._resolved_cli_path()
        if cli_path:
            return True, f"{cli_path} OK"
        if _import_optional_module("omnivoice") is not None:
            return True, "OmniVoice Python package OK"
        return (
            False,
            _install_hint(),
        )

    def _synthesize_with_audiocpp(
        self,
        text: str,
        output_path: Path,
        *,
        voice_mode: dict[str, str],
        emotion: str,
        speed: float,
        preview: bool,
        quality_attempt: int = 0,
    ) -> None:
        payload: dict[str, object] = {
            "model": "omnivoice-q8",
            "input": text,
            "response_format": "wav",
            "seed": _audiocpp_seed() + max(0, int(quality_attempt)),
            "options": {
                "audio_chunk_duration": _audiocpp_chunk_duration(),
                "audio_chunk_threshold": _audiocpp_chunk_threshold(),
                "num_inference_steps": _audiocpp_num_steps(preview=preview),
            },
        }
        if voice_mode["mode"] == "clone":
            profile = self.clone_store.get_profile(voice_mode["value"])
            if profile is None:
                raise ValueError(
                    f"Khong tim thay giong clone OmniVoice: {voice_mode['value']}"
                )
            payload["voice_ref"] = str(
                _audiocpp_reference_wav(
                    Path(profile.ref_audio),
                    ffmpeg_path=self.ffmpeg_path,
                ).resolve()
            )
            if not profile.ref_text:
                raise ValueError(
                    "Giong clone OmniVoice can transcript khop voi audio mau."
                )
            payload["reference_text"] = profile.ref_text
            if profile.language:
                payload["language"] = _omnivoice_language_code(profile.language)
        elif voice_mode["mode"] == "design":
            payload["instruct"] = _normalise_design_instruct(voice_mode["value"])
        elif emotion and emotion != "neutral":
            payload["instruct"] = _emotion_instruction(emotion)

        started = time.perf_counter()
        cache_path = _audiocpp_audio_cache_path(payload)
        if valid_audio_file(cache_path):
            shutil.copy2(cache_path, output_path)
            cache_hit = True
        else:
            audio = _audiocpp_server_request(payload)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(audio)
            shutil.copy2(cache_path, output_path)
            cache_hit = False
        _apply_omnivoice_tempo(
            output_path,
            speed=float(speed or 1.0),
            ffmpeg_path=self.ffmpeg_path,
        )
        logger.info(
            "OmniVoice audio.cpp done elapsed=%.2fs cache_hit=%s output=%s",
            time.perf_counter() - started,
            cache_hit,
            output_path,
        )

    def _has_cli(self) -> bool:
        return bool(self._resolved_cli_path())

    def _resolved_cli_path(self) -> str:
        configured = os.getenv("OMNIVOICE_CLI_PATH", "").strip() or self.cli_path
        resolved = shutil.which(configured)
        if resolved:
            return resolved
        configured_path = Path(configured)
        if configured_path.exists():
            return str(configured_path)
        for candidate in _common_cli_candidates():
            if candidate.exists():
                return str(candidate)
        return ""

    def _synthesize_with_cli(
        self,
        text: str,
        output_path: Path,
        *,
        voice_mode: dict[str, str],
        emotion: str,
        preview: bool = False,
        speed: float = 1.0,
        cancel_event: object | None = None,
    ) -> None:
        command = self._build_command(
            text,
            output_path,
            voice_mode=voice_mode,
            emotion=emotion,
            preview=preview,
        )
        started = time.perf_counter()
        logger.info(
            "OmniVoice CLI start mode=%s preview=%s device=%s num_step=%s command=%s",
            voice_mode["mode"],
            preview,
            _command_option_value(command, "--device") or "auto",
            _command_option_value(command, "--num_step") or "default",
            " ".join(_command_for_log(command)),
        )
        def run_command(run_command: list[str]) -> subprocess.CompletedProcess[str]:
            return _run_cancellable_command(run_command, cancel_event=cancel_event)

        try:
            process = run_command(command)
        except FileNotFoundError as exc:
            raise RuntimeError(_install_hint()) from exc
        if process.returncode != 0 and _command_has_option(command, "--instruct"):
            first_error = safe_error((process.stderr or process.stdout or "")[-800:])
            retry_command = _command_without_option(command, "--instruct")
            logger.warning(
                "OmniVoice CLI failed with instruct; retrying without instruct stderr=%s command=%s",
                first_error,
                " ".join(_command_for_log(retry_command)),
            )
            try:
                process = run_command(retry_command)
                command = retry_command
            except FileNotFoundError as exc:
                raise RuntimeError(_install_hint()) from exc
        elapsed = time.perf_counter() - started
        if process.returncode != 0:
            logger.error(
                "OmniVoice CLI failed elapsed=%.2fs returncode=%s stderr=%s",
                elapsed,
                process.returncode,
                safe_error((process.stderr or process.stdout or "")[-800:]),
            )
            raise RuntimeError(
                "OmniVoice CLI failed: "
                + safe_error((process.stderr or process.stdout or "")[-1400:])
            )
        _apply_omnivoice_tempo(
            output_path,
            speed=float(speed or 1.0),
            ffmpeg_path=self.ffmpeg_path,
        )
        logger.info(
            "OmniVoice CLI done elapsed=%.2fs output=%s",
            elapsed,
            output_path,
        )

    def _synthesize_with_python_api(
        self,
        text: str,
        output_path: Path,
        *,
        voice_mode: dict[str, str],
        emotion: str,
        speed: float,
        preview: bool = False,
        quality_attempt: int = 0,
    ) -> None:
        omnivoice_module = _import_optional_module("omnivoice")
        soundfile_module = _import_optional_module("soundfile")
        if omnivoice_module is None or soundfile_module is None:
            raise RuntimeError(_install_hint())
        model_cls = getattr(omnivoice_module, "OmniVoice", None)
        if model_cls is None:
            raise RuntimeError("Package omnivoice khong co class OmniVoice. Hay cap nhat bang: python -m pip install -U omnivoice soundfile")
        model_id = _local_model_source(
            os.getenv("OMNIVOICE_MODEL", "k2-fsa/OmniVoice")
        )
        device, dtype = _best_device_and_dtype()
        model = self._load_python_model(model_cls, model_id, device=device, dtype=dtype)
        kwargs: dict[str, object] = {"text": text}
        instruct = _python_instruct_for_voice_mode(
            voice_mode,
            emotion=emotion,
            clone_store=self.clone_store,
        )
        if instruct:
            kwargs["instruct"] = instruct
        if voice_mode["mode"] == "clone":
            profile = self.clone_store.get_profile(voice_mode["value"])
            if profile is None:
                raise ValueError(f"Khong tim thay giong clone OmniVoice: {voice_mode['value']}")
            kwargs["voice_clone_prompt"] = self._voice_clone_prompt(
                model,
                omnivoice_module,
                profile,
            )
            if profile.language:
                kwargs["language"] = profile.language
        if speed and abs(float(speed) - 1.0) > 0.001:
            kwargs["speed"] = float(speed)
        kwargs["num_step"] = _python_num_steps(preview=preview)
        _release_cuda_cache(device)
        try:
            audios = model.generate(**kwargs)
        finally:
            _release_cuda_cache(device)
        audio = audios[0] if isinstance(audios, (list, tuple)) else audios
        sample_rate = int(
            getattr(model, "sampling_rate", 0)
            or os.getenv("OMNIVOICE_SAMPLE_RATE", "24000")
        )
        soundfile_module.write(str(output_path), audio, sample_rate)

    def _voice_clone_prompt(self, model: object, omnivoice_module: object, profile: object) -> object:
        ref_audio = Path(str(getattr(profile, "ref_audio", "") or ""))
        ref_text = str(getattr(profile, "ref_text", "") or "")
        cache_key = _voice_prompt_cache_key(
            str(getattr(profile, "profile_id", "") or "clone"),
            ref_audio,
            ref_text,
        )
        cached = _PYTHON_PROMPT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        prompt_path = _voice_prompt_cache_path(self.clone_store, cache_key)
        prompt_cls = getattr(omnivoice_module, "VoiceClonePrompt", None)
        if prompt_path.exists() and prompt_cls is not None and callable(getattr(prompt_cls, "load", None)):
            prompt = prompt_cls.load(str(prompt_path))
        else:
            create_prompt = getattr(model, "create_voice_clone_prompt", None)
            if not callable(create_prompt):
                raise RuntimeError("OmniVoice hien tai khong ho tro cache voice clone prompt.")
            prompt = create_prompt(ref_audio=str(ref_audio), ref_text=ref_text or None)
            save_prompt = getattr(prompt, "save", None)
            if callable(save_prompt):
                prompt_path.parent.mkdir(parents=True, exist_ok=True)
                save_prompt(str(prompt_path))
        _PYTHON_PROMPT_CACHE[cache_key] = prompt
        return prompt

    def _load_python_model(
        self,
        model_cls: object,
        model_id: str,
        *,
        device: str,
        dtype: object,
    ) -> object:
        dtype_key = str(dtype or "")
        cache_key = (model_id, device, dtype_key)
        if cache_key in _PYTHON_MODEL_CACHE:
            return _PYTHON_MODEL_CACHE[cache_key]
        kwargs: dict[str, object] = {}
        if device:
            kwargs["device_map"] = device
        if dtype is not None:
            kwargs["dtype"] = dtype
        model = model_cls.from_pretrained(model_id, **kwargs)
        _PYTHON_MODEL_CACHE[cache_key] = model
        return model

    def _build_command(
        self,
        text: str,
        output_path: Path,
        *,
        voice_mode: dict[str, str],
        emotion: str,
        preview: bool = False,
    ) -> list[str]:
        command = [
            self._resolved_cli_path() or self.cli_path,
            "--model",
            os.getenv("OMNIVOICE_MODEL", "k2-fsa/OmniVoice"),
            "--text",
            text,
            "--output",
            str(output_path),
        ]
        if voice_mode["mode"] == "clone":
            profile = self.clone_store.get_profile(voice_mode["value"])
            if profile is None:
                raise ValueError(f"Khong tim thay giong clone OmniVoice: {voice_mode['value']}")
            command.extend(["--ref_audio", profile.ref_audio])
            if profile.ref_text:
                command.extend(["--ref_text", profile.ref_text])
            if profile.language:
                command.extend(["--language", profile.language])
            instruct = _merge_clone_instruct(
                profile.instruct,
                emotion if emotion and emotion != "neutral" else profile.emotion,
            )
            if instruct:
                command.extend(["--instruct", instruct])
        elif voice_mode["mode"] == "design":
            instruct = _normalise_design_instruct(voice_mode["value"])
            if instruct:
                command.extend(["--instruct", instruct])
        elif emotion and emotion != "neutral":
            command.extend(["--instruct", _emotion_instruction(emotion)])
        extra_args = _split_extra_args(os.getenv("OMNIVOICE_EXTRA_ARGS", "").strip())
        if not _command_has_option(command + extra_args, "--device"):
            device = _default_cli_device()
            if device:
                command.extend(["--device", device])
        if not _command_has_option(command + extra_args, "--num_step"):
            num_step = os.getenv("OMNIVOICE_NUM_STEP", "").strip()
            if preview and not num_step:
                num_step = os.getenv("OMNIVOICE_PREVIEW_NUM_STEP", "8").strip()
            elif not preview and not num_step:
                num_step = os.getenv("OMNIVOICE_RENDER_NUM_STEP", "8").strip()
            if num_step:
                command.extend(["--num_step", num_step])
        command.extend(extra_args)
        return command

def _parse_voice_mode(voice: str) -> dict[str, str]:
    raw = str(voice or "auto").strip()
    if raw.startswith("omnivoice:"):
        raw = raw.split(":", 1)[1].strip()
    if raw.startswith("clone:"):
        return {"mode": "clone", "value": raw.split(":", 1)[1].strip()}
    if raw.startswith("design:"):
        return {"mode": "design", "value": raw.split(":", 1)[1].strip()}
    return {"mode": "auto", "value": raw}

def _split_emotion(voice: str) -> tuple[str, str]:
    raw = str(voice or "auto").strip()
    if "|emotion=" not in raw:
        return raw, "neutral"
    voice_part, emotion = raw.split("|emotion=", 1)
    return voice_part.strip() or "auto", emotion.strip().lower() or "neutral"

def _coerce_emotion_segments(value: object) -> list[dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        return []
    allowed = {
        "calm_explainer",
        "warm",
        "happy",
        "sad",
        "serious",
        "urgent",
        "surprised",
        "dramatic",
        "whisper",
    }
    segments: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        text = _sanitize_omnivoice_text(str(item.get("text") or ""))
        emotion = str(item.get("emotion") or item.get("profile") or "").strip().lower()
        if not text or emotion not in allowed:
            continue
        segments.append({"text": text, "emotion": emotion})
    return segments

def _sanitize_omnivoice_text(text: str) -> str:
    clean = str(text or "").strip()
    if not clean:
        return ""
    clean = re.sub(r"\s+", " ", clean)
    clean = _collapse_repeated_omnivoice_phrases(clean)
    for pattern in _FILLER_REPEAT_PATTERNS:
        clean = pattern.sub("", clean)
    clean = re.sub(r"\s+([,.;:!?])", r"\1", clean)
    clean = re.sub(r"\s{2,}", " ", clean)
    return clean.strip(" ,")

def _prepare_omnivoice_synth_text(text: str) -> str:
    clean = _sanitize_omnivoice_text(text)
    if not clean:
        return ""
    if clean[-1] not in ".!?":
        clean = clean.rstrip(" ,;:") + "."
    return clean

def _collapse_repeated_omnivoice_phrases(text: str) -> str:
    clean = str(text or "").strip()
    if not clean:
        return ""
    phrase = r"([^\W_]+(?:\s+[^\W_]+){0,3})"
    multi_word_phrase = r"([^\W_]+(?:\s+[^\W_]+){1,3})"
    previous = None
    while previous != clean:
        previous = clean
        clean = re.sub(
            rf"(?<!\w)\b{phrase}\b\s*[,;:]\s*\b\1\b(?!\w)",
            r"\1",
            clean,
            flags=re.IGNORECASE | re.UNICODE,
        )
        clean = re.sub(
            rf"(?<!\w)\b{multi_word_phrase}\b\s+\b\1\b(?!\w)",
            r"\1",
            clean,
            flags=re.IGNORECASE | re.UNICODE,
        )
        clean = re.sub(
            r"(?<!\w)\b(\d+(?:\s+\d+){0,2})\b\s+\b\1\b(?!\w)",
            r"\1",
            clean,
            flags=re.IGNORECASE | re.UNICODE,
        )
        clean = re.sub(
            r"(?<!\w)\b([^\W_]+)\b\s+\b\1\b(?!\w)",
            _collapse_repeated_word_match,
            clean,
            flags=re.IGNORECASE | re.UNICODE,
        )
    return re.sub(r"\s{2,}", " ", clean).strip()

def _collapse_repeated_word_match(match: re.Match[str]) -> str:
    word = match.group(1)
    if word.casefold() in _REPEATED_WORD_EXCEPTIONS:
        return match.group(0)
    return word

def _split_omnivoice_chunks(text: str, *, max_chars: int) -> list[str]:
    clean = _sanitize_omnivoice_text(text)
    if not clean:
        return []
    max_len = max(120, int(max_chars or 260))
    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+", clean)
        if part.strip()
    ]
    chunks: list[str] = []
    current = ""
    for sentence in sentences or [clean]:
        pieces = _split_long_sentence(sentence, max_len)
        for piece in pieces:
            candidate = f"{current} {piece}".strip() if current else piece
            if current and len(candidate) > max_len:
                chunks.append(current)
                current = piece
            else:
                current = candidate
    if current:
        chunks.append(current)
    return chunks

def _split_long_sentence(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    parts = [part.strip() for part in re.split(r"(?<=[,;:])\s+", sentence) if part.strip()]
    if len(parts) > 1:
        return parts
    words = sentence.split()
    chunks: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join([*current, word])
        if current and len(candidate) > max_chars:
            chunks.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        chunks.append(" ".join(current))
    return chunks

def _concat_wav_chunks(chunks: list[Path], output_path: Path, *, ffmpeg_path: str) -> None:
    if not chunks:
        raise RuntimeError("Khong co chunk OmniVoice de ghep.")
    if len(chunks) == 1:
        shutil.copy2(chunks[0], output_path)
        return
    list_path = output_path.with_suffix(".concat.txt")
    list_path.write_text(
        "\n".join(f"file '{str(path).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for path in chunks),
        encoding="utf-8",
    )
    command = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-ac",
        "2",
        "-ar",
        "48000",
        "-c:a",
        "pcm_s16le",
        str(output_path),
    ]
    process = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if process.returncode != 0:
        raise RuntimeError((process.stderr or process.stdout or "FFmpeg concat OmniVoice chunks failed")[-1200:])

def _finalize_omnivoice_audio(
    source_path: str | Path,
    output_path: str | Path,
    *,
    ffmpeg_path: str = "ffmpeg",
) -> str:
    source = Path(source_path)
    output = Path(output_path)
    if (
        _omnivoice_loudnorm_enabled()
        and source.exists()
        and source.stat().st_size > 128
        and output.suffix.lower() in {".mp3", ".wav"}
        and _ffmpeg_binary_available(ffmpeg_path)
    ):
        output.parent.mkdir(parents=True, exist_ok=True)
        command = [
            ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-af",
            "loudnorm=I=-17:LRA=11:TP=-1.5,alimiter=limit=0.97",
            "-ac",
            "2",
            "-ar",
            "48000",
        ]
        if output.suffix.lower() == ".wav":
            command.extend(["-c:a", "pcm_s16le"])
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
        logger.warning(
            "OmniVoice loudness normalize failed; falling back to plain finalize: %s",
            safe_error((process.stderr or process.stdout or "")[-800:]),
        )
        output.unlink(missing_ok=True)
    return finalize_audio_output(source, output, ffmpeg_path=ffmpeg_path)

def _omnivoice_loudnorm_enabled() -> bool:
    value = os.getenv("OMNIVOICE_NORMALIZE_LOUDNESS", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}

def _ffmpeg_binary_available(ffmpeg_path: str) -> bool:
    value = str(ffmpeg_path or "ffmpeg").strip()
    return bool(Path(value).exists() or shutil.which(value))

def _emotion_instruction(emotion: str) -> str:
    mapping = {
        "warm": "young adult, moderate pitch",
        "happy": "young adult, high pitch",
        "urgent": "young adult, high pitch",
        "sad": "middle-aged, low pitch",
        "serious": "middle-aged, low pitch",
        "surprised": "young adult, high pitch",
        "dramatic": "middle-aged, low pitch",
        "calm_explainer": "young adult, moderate pitch",
        "whisper": "whisper",
    }
    return mapping.get(str(emotion or "").lower(), "")


def _omnivoice_language_code(language: str) -> str:
    """Use the compact language IDs expected by the audio.cpp adapter."""
    value = str(language or "").strip().lower()
    return {
        "vietnamese": "vi",
        "english": "en",
        "chinese": "zh",
        "japanese": "ja",
        "korean": "ko",
    }.get(value, value)

def _merge_clone_instruct(base: str, emotion: str) -> str:
    items_by_category: dict[str, str] = {}
    extra_items: list[str] = []

    def add_items(value: str, *, override: bool) -> None:
        for item in _normalise_design_instruct(value).split(","):
            clean_item = item.strip().lower()
            if not clean_item:
                continue
            category = _instruct_item_category(clean_item)
            if not category:
                if clean_item not in extra_items:
                    extra_items.append(clean_item)
                continue
            if override or category not in items_by_category:
                items_by_category[category] = clean_item

    add_items(str(base or ""), override=False)
    emotion_text = _emotion_instruction(emotion)
    if emotion_text:
        add_items(emotion_text, override=True)

    ordered: list[str] = []
    for category in ("gender", "age", "pitch", "style", "accent"):
        item = items_by_category.get(category)
        if item and item not in ordered:
            ordered.append(item)
    for item in extra_items:
        if item not in ordered:
            ordered.append(item)
    return ", ".join(ordered)

def _python_instruct_for_voice_mode(
    voice_mode: dict[str, str],
    *,
    emotion: str,
    clone_store: VoiceCloneStore,
) -> str:
    if voice_mode["mode"] == "design":
        return _normalise_design_instruct(voice_mode["value"])
    if voice_mode["mode"] == "clone":
        profile = clone_store.get_profile(voice_mode["value"])
        if profile is None:
            raise ValueError(f"Khong tim thay giong clone OmniVoice: {voice_mode['value']}")
        return _merge_clone_instruct(profile.instruct, emotion or profile.emotion)
    if emotion and emotion != "neutral":
        return _emotion_instruction(emotion)
    return ""

def _import_optional_module(name: str):
    try:
        return importlib.import_module(name)
    except ImportError:
        return None

def _split_extra_args(value: str) -> list[str]:
    if not value:
        return []
    try:
        return shlex.split(value, posix=os.name != "nt")
    except ValueError:
        return value.split()

def _command_has_option(command: list[str], option: str) -> bool:
    prefix = f"{option}="
    return any(item == option or item.startswith(prefix) for item in command)

def _command_option_value(command: list[str], option: str) -> str:
    prefix = f"{option}="
    for index, item in enumerate(command):
        if item.startswith(prefix):
            return item.split("=", 1)[1]
        if item == option and index + 1 < len(command):
            return command[index + 1]
    return ""

def _command_without_option(command: list[str], option: str) -> list[str]:
    cleaned: list[str] = []
    skip_next = False
    prefix = f"{option}="
    for item in command:
        if skip_next:
            skip_next = False
            continue
        if item == option:
            skip_next = True
            continue
        if item.startswith(prefix):
            continue
        cleaned.append(item)
    return cleaned

def _run_cancellable_command(
    command: list[str],
    *,
    cancel_event: object | None = None,
) -> subprocess.CompletedProcess[str]:
    if _event_is_set(cancel_event):
        raise RuntimeError("OmniVoice synthesis cancelled")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        creationflags=_subprocess_creationflags(),
    )
    while process.poll() is None:
        if _event_is_set(cancel_event):
            logger.info("OmniVoice CLI cancel requested; terminating pid=%s", process.pid)
            process.terminate()
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("OmniVoice CLI did not terminate; killing pid=%s", process.pid)
                process.kill()
                stdout, stderr = process.communicate(timeout=5)
            return subprocess.CompletedProcess(
                command,
                process.returncode if process.returncode is not None else -9,
                stdout=stdout,
                stderr=(stderr or "") + "\nOmniVoice synthesis cancelled",
            )
        time.sleep(0.25)
    stdout, stderr = process.communicate()
    return subprocess.CompletedProcess(
        command,
        process.returncode,
        stdout=stdout,
        stderr=stderr,
    )

def _event_is_set(cancel_event: object | None) -> bool:
    return bool(
        cancel_event is not None
        and callable(getattr(cancel_event, "is_set", None))
        and cancel_event.is_set()
    )

def _command_for_log(command: list[str]) -> list[str]:
    redacted = list(command)
    for option in ("--text", "--ref_text"):
        if option in redacted:
            index = redacted.index(option)
            if index + 1 < len(redacted):
                redacted[index + 1] = f"<{len(redacted[index + 1])} chars>"
    return redacted

def _default_cli_device() -> str:
    explicit_device = os.getenv("OMNIVOICE_DEVICE", "").strip()
    if explicit_device:
        return explicit_device
    if shutil.which("nvidia-smi"):
        return "cuda"
    return ""

def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    cpu_threads = str(os.getenv("OMNIVOICE_CPU_THREADS", "2") or "2").strip()
    for key in (
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "TORCH_NUM_THREADS",
    ):
        env.setdefault(key, cpu_threads)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env

def _subprocess_creationflags() -> int:
    if os.name != "nt":
        return 0
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    flags |= int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return flags

def _common_cli_candidates() -> list[Path]:
    """Find OmniVoice CLI when the app runtime differs from the install Python."""
    names = ["omnivoice-infer.exe", "omnivoice-infer"] if os.name == "nt" else ["omnivoice-infer"]
    roots: list[Path] = []
    executable = Path(sys.executable)
    if executable.parent.name.lower() == "scripts":
        roots.append(executable.parent)
    else:
        roots.append(executable.parent / "Scripts")
    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if local_app_data:
        programs = Path(local_app_data) / "Programs" / "Python"
        if programs.exists():
            roots.extend(path / "Scripts" for path in programs.glob("Python*"))
    candidates: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        for name in names:
            candidate = root / name
            key = str(candidate).casefold()
            if key not in seen:
                seen.add(key)
                candidates.append(candidate)
    return candidates

def _best_device_and_dtype() -> tuple[str, object]:
    explicit_device = os.getenv("OMNIVOICE_DEVICE", "").strip()
    explicit_dtype = os.getenv("OMNIVOICE_DTYPE", "").strip()
    torch_module = _import_optional_module("torch")
    if torch_module is None:
        return explicit_device or "", None
    device = explicit_device
    if not device:
        cuda = getattr(torch_module, "cuda", None)
        if cuda is not None and callable(getattr(cuda, "is_available", None)) and cuda.is_available():
            minimum_gib = _minimum_cuda_memory_gib()
            total_gib = _cuda_total_memory_gib(cuda)
            device = "cuda" if total_gib <= 0 or total_gib >= minimum_gib else "cpu"
        else:
            device = "cpu"
    if explicit_dtype:
        return device, getattr(torch_module, explicit_dtype, None)
    if device.startswith("cuda"):
        return device, getattr(torch_module, "float16", None)
    return device, getattr(torch_module, "float32", None)


def _minimum_cuda_memory_gib() -> float:
    raw = os.getenv("OMNIVOICE_MIN_CUDA_GIB", "6").strip()
    try:
        return max(0.0, float(raw or "6"))
    except ValueError:
        return 6.0


def _cuda_total_memory_gib(cuda: object) -> float:
    get_properties = getattr(cuda, "get_device_properties", None)
    if not callable(get_properties):
        return 0.0
    try:
        properties = get_properties(0)
        return float(getattr(properties, "total_memory", 0) or 0) / (1024**3)
    except Exception:
        return 0.0


def _release_cuda_cache(device: str) -> None:
    if not str(device).startswith("cuda"):
        return
    torch_module = _import_optional_module("torch")
    cuda = getattr(torch_module, "cuda", None) if torch_module is not None else None
    empty_cache = getattr(cuda, "empty_cache", None)
    if callable(empty_cache):
        empty_cache()

def _local_model_source(model_id: str) -> str:
    """Prefer an existing Hugging Face snapshot to avoid startup network checks."""
    source = str(model_id or "k2-fsa/OmniVoice").strip()
    if Path(source).exists():
        return source
    hub = _import_optional_module("huggingface_hub")
    snapshot_download = getattr(hub, "snapshot_download", None) if hub is not None else None
    if callable(snapshot_download):
        try:
            return str(snapshot_download(source, local_files_only=True))
        except Exception:
            pass
    return source

def _python_num_steps(*, preview: bool) -> int:
    key = "OMNIVOICE_PREVIEW_NUM_STEP" if preview else "OMNIVOICE_RENDER_NUM_STEP"
    raw = os.getenv("OMNIVOICE_NUM_STEP", "").strip() or os.getenv(key, "8").strip()
    try:
        return max(1, int(raw or "8"))
    except ValueError:
        return 8

def _voice_prompt_cache_key(profile_id: str, ref_audio: Path, ref_text: str) -> str:
    try:
        stat = ref_audio.stat()
        audio_version = f"{ref_audio.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        audio_version = str(ref_audio)
    digest = hashlib.sha256(f"{audio_version}\0{ref_text}".encode()).hexdigest()[:16]
    safe_profile = re.sub(r"[^a-zA-Z0-9_-]+", "-", profile_id).strip("-") or "clone"
    return f"{safe_profile}-{digest}"

def _voice_prompt_cache_path(clone_store: VoiceCloneStore, cache_key: str) -> Path:
    return clone_store.path.parent / "voice_clones" / "prompts" / f"{cache_key}.pt"


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _audiocpp_server_path() -> Path:
    configured = os.getenv("OMNIVOICE_AUDIOCPP_SERVER", "").strip()
    if configured:
        return Path(configured)
    name = "audiocpp_server.exe" if os.name == "nt" else "audiocpp_server"
    return _project_root() / ".runtime" / "audiocpp" / "cuda-balance" / name


def _audiocpp_model_path() -> Path:
    configured = os.getenv("OMNIVOICE_AUDIOCPP_MODEL", "").strip()
    if configured:
        return Path(configured)
    return (
        _project_root()
        / ".runtime"
        / "models"
        / "OmniVoice-GGUF"
        / "omnivoice-q8_0.gguf"
    )


def _audiocpp_server_port() -> int:
    try:
        return int(os.getenv("OMNIVOICE_AUDIOCPP_PORT", "18082") or "18082")
    except ValueError:
        return 18082


def _audiocpp_seed() -> int:
    try:
        return int(os.getenv("OMNIVOICE_AUDIOCPP_SEED", "3407") or "3407")
    except ValueError:
        return 3407


def _audiocpp_num_steps(*, preview: bool) -> int:
    key = "OMNIVOICE_PREVIEW_NUM_STEP" if preview else "OMNIVOICE_RENDER_NUM_STEP"
    default = "32"
    raw = os.getenv("OMNIVOICE_NUM_STEP", "").strip() or os.getenv(key, default).strip()
    try:
        return max(1, int(raw or default))
    except ValueError:
        return int(default)


def _audiocpp_chunk_duration() -> float:
    try:
        return max(
            10.0,
            float(os.getenv("OMNIVOICE_AUDIO_CHUNK_SECONDS", "24") or "24"),
        )
    except ValueError:
        return 24.0


def _audiocpp_chunk_threshold() -> float:
    try:
        return max(
            _audiocpp_chunk_duration(),
            float(os.getenv("OMNIVOICE_AUDIO_CHUNK_THRESHOLD", "28") or "28"),
        )
    except ValueError:
        return 28.0


def _audiocpp_audio_cache_path(payload: dict[str, object]) -> Path:
    cache_payload = dict(payload)
    versions: list[str] = []
    for path_value in (payload.get("voice_ref"), _audiocpp_model_path()):
        path = Path(str(path_value or ""))
        try:
            stat = path.stat()
            versions.append(f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}")
        except OSError:
            versions.append(str(path))
    encoded = json.dumps(
        {"payload": cache_payload, "versions": versions},
        ensure_ascii=False,
        sort_keys=True,
    ).encode()
    digest = hashlib.sha256(encoded).hexdigest()[:24]
    return (
        _project_root()
        / ".runtime"
        / "audiocpp"
        / "audio_cache"
        / f"{digest}.wav"
    )


def _apply_omnivoice_tempo(
    audio_path: Path,
    *,
    speed: float,
    ffmpeg_path: str,
) -> None:
    requested = float(speed or 1.0)
    minimum = float(os.getenv("OMNIVOICE_MIN_TEMPO", "0.50") or "0.50")
    maximum = float(os.getenv("OMNIVOICE_MAX_TEMPO", "1.60") or "1.60")
    effective = min(maximum, max(minimum, requested))
    if abs(effective - 1.0) <= 0.005:
        return
    if abs(effective - requested) > 0.005:
        logger.warning(
            "OmniVoice tempo clamped requested=%.3f effective=%.3f",
            requested,
            effective,
        )
    target = audio_path.with_name(f"{audio_path.stem}.tempo.wav")
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(audio_path),
        "-af",
        f"atempo={effective:.4f}",
        "-ar",
        "48000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(target),
    ]
    process = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_subprocess_creationflags(),
    )
    if process.returncode != 0 or not valid_audio_file(target):
        target.unlink(missing_ok=True)
        raise RuntimeError(
            "Khong dieu chinh duoc toc do OmniVoice: "
            + safe_error(process.stderr or process.stdout)
        )
    os.replace(target, audio_path)


def _normalize_omnivoice_chunk_pace(
    text: str,
    audio_path: Path,
    *,
    ffmpeg_path: str,
) -> None:
    """Keep Auto Publish clone chunks near one consistent spoken pace."""
    word_count = len(re.findall(r"\w+", str(text or ""), flags=re.UNICODE))
    if word_count < 5:
        return
    try:
        with wave.open(str(audio_path), "rb") as wav_file:
            duration = wav_file.getnframes() / max(1, wav_file.getframerate())
    except (OSError, wave.Error):
        return
    if duration <= 0.0:
        return
    measured_wpm = word_count * 60.0 / duration
    if _CHUNK_PACE_MIN_WPM <= measured_wpm <= _CHUNK_PACE_MAX_WPM:
        return
    correction = max(
        0.72,
        min(1.25, _CHUNK_PACE_TARGET_WPM / measured_wpm),
    )
    _apply_omnivoice_tempo(
        audio_path,
        speed=correction,
        ffmpeg_path=ffmpeg_path,
    )
    logger.info(
        "OmniVoice chunk pace normalized words=%d wpm=%.1f tempo=%.3f",
        word_count,
        measured_wpm,
        correction,
    )


def _audiocpp_server_request(payload: dict[str, object]) -> bytes:
    _ensure_audiocpp_server()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{_audiocpp_server_port()}/v1/audio/speech",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    timeout = float(os.getenv("OMNIVOICE_AUDIOCPP_TIMEOUT", "240") or "240")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            audio = response.read()
    except urllib.error.HTTPError as exc:
        detail = safe_error(exc.read().decode("utf-8", errors="replace"))
        raise RuntimeError(f"audio.cpp OmniVoice failed: {detail}") from exc
    except OSError as exc:
        raise RuntimeError(f"Khong ket noi duoc audio.cpp OmniVoice: {safe_error(exc)}") from exc
    if not _valid_wav_bytes(audio):
        raise RuntimeError("audio.cpp OmniVoice tra ve audio khong hop le.")
    return audio


def _valid_wav_bytes(audio: bytes) -> bool:
    """Reject truncated/zero-length RIFF responses before they enter the cache."""
    if len(audio) <= 128:
        return False
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            return wav.getnchannels() >= 1 and wav.getframerate() > 0 and wav.getnframes() > 0
    except (EOFError, OSError, wave.Error):
        return False


def _ensure_audiocpp_server() -> None:
    global _AUDIOCPP_CLEANUP_REGISTERED, _AUDIOCPP_SERVER_PROCESS
    if _audiocpp_health_ok():
        return
    with _AUDIOCPP_SERVER_LOCK:
        if _audiocpp_health_ok():
            return
        server = _audiocpp_server_path().resolve()
        model = _audiocpp_model_path().resolve()
        if not server.exists() or not model.exists():
            raise RuntimeError(_audiocpp_install_hint())
        runtime_dir = _project_root() / ".runtime" / "audiocpp"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        config_path = runtime_dir / "server.generated.json"
        config = {
            "host": "127.0.0.1",
            "port": _audiocpp_server_port(),
            "backend": "cuda",
            "device": 0,
            "threads": int(os.getenv("OMNIVOICE_AUDIOCPP_THREADS", "4") or "4"),
            "lazy_load": True,
            "busy_timeout_ms": 240000,
            "models": [
                {
                    "id": "omnivoice-q8",
                    "family": "omnivoice",
                    "path": str(model),
                    "task": "tts",
                    "mode": "offline",
                    "session_options": {"omnivoice.mem_saver": "true"},
                }
            ],
        }
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _AUDIOCPP_SERVER_PROCESS = subprocess.Popen(
            [str(server), "--config", str(config_path)],
            cwd=str(server.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=_subprocess_creationflags(),
        )
        if not _AUDIOCPP_CLEANUP_REGISTERED:
            atexit.register(_stop_owned_audiocpp_server)
            _AUDIOCPP_CLEANUP_REGISTERED = True
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            if _audiocpp_health_ok():
                return
            if _AUDIOCPP_SERVER_PROCESS.poll() is not None:
                break
            time.sleep(0.25)
        raise RuntimeError("audio.cpp OmniVoice server khong khoi dong duoc.")


def _stop_owned_audiocpp_server() -> None:
    process = _AUDIOCPP_SERVER_PROCESS
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def _audiocpp_health_ok() -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{_audiocpp_server_port()}/health",
            timeout=0.5,
        ) as response:
            return response.status == 200
    except OSError:
        return False


def _audiocpp_reference_wav(source: Path, *, ffmpeg_path: str) -> Path:
    source = source.resolve()
    if source.suffix.lower() == ".wav":
        return source
    try:
        stat = source.stat()
    except OSError as exc:
        raise ValueError(f"Khong tim thay audio clone OmniVoice: {source}") from exc
    digest = hashlib.sha256(
        f"{source}:{stat.st_size}:{stat.st_mtime_ns}".encode()
    ).hexdigest()[:16]
    target_dir = _project_root() / ".runtime" / "audiocpp" / "voice_refs"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{source.stem}-{digest}.wav"
    if valid_audio_file(target):
        return target
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-ar",
        "24000",
        "-ac",
        "1",
        str(target),
    ]
    process = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_subprocess_creationflags(),
    )
    if process.returncode != 0 or not valid_audio_file(target):
        raise RuntimeError(
            "Khong chuyen duoc audio clone sang WAV: "
            + safe_error(process.stderr or process.stdout)
        )
    return target


def _audiocpp_install_hint() -> str:
    return (
        "Thieu audio.cpp CUDA Q8 cho OmniVoice. Can audiocpp_server va "
        "omnivoice-q8_0.gguf trong thu muc .runtime."
    )

def _install_hint() -> str:
    return (
        "Chua cai OmniVoice backend. Hay chay: python -m pip install omnivoice soundfile. "
        "Neu da cai roi ma van loi, dam bao lenh omnivoice-infer nam trong PATH "
        "hoac package Python 'omnivoice' import duoc."
    )

def _normalise_design_instruct(instruct: str) -> str:
    value = str(instruct or "").strip()
    if not value:
        return ""
    lowered = value.lower()
    if lowered in _DESIGN_INSTRUCT_ALIASES:
        return _DESIGN_INSTRUCT_ALIASES[lowered]
    raw_items = [item.strip().lower() for item in value.replace("，", ",").split(",")]
    valid_items = [item for item in raw_items if item in _VALID_DESIGN_ITEMS]
    if valid_items:
        return ", ".join(valid_items)

    inferred: list[str] = []
    if any(token in lowered for token in ("female", "woman", "girl", "nu", "nữ")):
        inferred.append("female")
    elif any(token in lowered for token in ("male", "man", "boy", "nam", "deep")):
        inferred.append("male")
    if "child" in lowered:
        inferred.append("child")
    elif "teen" in lowered:
        inferred.append("teenager")
    elif any(token in lowered for token in ("old", "elderly")):
        inferred.append("elderly")
    elif any(token in lowered for token in ("middle", "documentary", "deep")):
        inferred.append("middle-aged")
    else:
        inferred.append("young adult")
    if any(token in lowered for token in ("very low", "deep", "documentary")):
        inferred.append("low pitch")
    elif any(token in lowered for token in ("very high",)):
        inferred.append("very high pitch")
    elif any(token in lowered for token in ("high", "happy", "bright", "emotional")):
        inferred.append("high pitch")
    else:
        inferred.append("moderate pitch")
    if "whisper" in lowered:
        inferred.append("whisper")
    return ", ".join(dict.fromkeys(inferred))

def _instruct_item_category(item: str) -> str:
    clean = str(item or "").strip().lower()
    if clean in {"male", "female"}:
        return "gender"
    if clean in {"child", "teenager", "young adult", "middle-aged", "elderly"}:
        return "age"
    if clean in {
        "very low pitch",
        "low pitch",
        "moderate pitch",
        "high pitch",
        "very high pitch",
    }:
        return "pitch"
    if clean == "whisper":
        return "style"
    if clean in {"american accent", "british accent", "australian accent"}:
        return "accent"
    return ""
