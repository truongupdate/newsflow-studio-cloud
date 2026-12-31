from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import wave
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from app.core.subtitle import SubtitleProcessor

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NGHITTS_REPO = PROJECT_ROOT / "third_party" / "nghitts"
DEFAULT_NGHITTS_MODEL_DIR = DEFAULT_NGHITTS_REPO / "public" / "tts-model" / "vi"
DEFAULT_NORMALIZE_SCRIPT = PROJECT_ROOT / "scripts" / "nghitts_normalize.mjs"
DEFAULT_SERVER_LOG = PROJECT_ROOT / "temp" / "nghitts_logs" / "nghitts_dev.log"
MODEL_DOWNLOAD_URL = "https://drive.google.com/drive/folders/1f_pCpvgqfvO4fdNKM7WS4zTuXC0HBskLưusp=drive_link"
CELEBRITY_HINTS = ("ngocngan", "vietthao", "mytam", "tranthanh", "ngochủyen", "oryx")
GENERIC_MODEL_PRIORITY = ("calmwoman3688", "deepman3909")
LANGUAGE_LOCALE_MAP = {
    "vi": "vi-VN",
    "vi-vn": "vi-VN",
    "vi-vn-x-south": "vi-VN",
    "en": "en-US",
    "en-us": "en-US",
    "en-gb": "en-GB",
    "id": "id-ID",
    "id-id": "id-ID",
    "ja": "ja-JP",
    "ja-jp": "ja-JP",
    "ko": "ko-KR",
    "ko-kr": "ko-KR",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "fr": "fr-FR",
    "de": "de-DE",
    "es": "es-ES",
    "th": "th-TH",
    "ru": "ru-RU",
}
LANGUAGE_NAME_MAP = {
    "vi": "Vietnamese",
    "en": "English",
    "id": "Indonesian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "th": "Thai",
    "ru": "Russian",
}


class NghiTtsError(RuntimeError):
    pass


@dataclass(slots=True)
class NghiTtsConnectionStatus:
    ok: bool
    message: str
    base_url: str
    status_code: int | None = None
    mode: str = "local"
    models: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "message": self.message,
            "base_url": self.base_url,
            "status_code": self.status_code,
            "mode": self.mode,
            "models": list(self.models or []),
        }


class NghiTtsAdapter:
    def __init__(
        self,
        *,
        enabled: bool = False,
        mode: str = "local",
        base_url: str = "http://localhost:5173",
        repo_path: str | Path = DEFAULT_NGHITTS_REPO,
        model_dir: str | Path = DEFAULT_NGHITTS_MODEL_DIR,
        fallback_edge_tts: bool = True,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        piper_path: str = "piper",
        python_executable: str | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.mode = str(mode or "local").strip().lower()
        self.base_url = (base_url or "http://localhost:5173").rstrip("/")
        self.repo_path = self._resolve_path(repo_path)
        self.model_dir = self._resolve_path(model_dir)
        self.fallback_edge_tts = bool(fallback_edge_tts)
        self.ffmpeg_path = ffmpeg_path or "ffmpeg"
        self.ffprobe_path = ffprobe_path or "ffprobe"
        self.piper_path = piper_path or "piper"
        self.python_executable = python_executable or sys.executable
        self.on_log = on_log
        self.normalize_script = DEFAULT_NORMALIZE_SCRIPT
        self.server_log_path = DEFAULT_SERVER_LOG
        self._python_piper_available_cache: bool | None = None

    def check_connection(self) -> dict[str, Any]:
        runtime = self.runtime_status()
        if self.mode == "local":
            payload = NghiTtsConnectionStatus(
                ok=True,
                message="NGHI-TTS local đã được cấu hình.",
                base_url=self.base_url,
                mode=self.mode,
                models=[item["name"] for item in self.list_models()],
            ).to_dict()
            payload["runtime"] = runtime
            payload["ready_for_synthesis"] = bool(runtime.get("ready_for_synthesis"))
            return payload
        try:
            response = requests.get(self.base_url, timeout=3)
            status_code = response.status_code
            models: list[str] = []
            with contextlib.suppress(Exception):
                model_response = requests.get(f"{self.base_url}/api/models", timeout=3)
                if model_response.status_code < 400:
                    payload = model_response.json()
                    models = [str(item) for item in (payload.get("models") or [])]
            payload = NghiTtsConnectionStatus(
                ok=status_code < 400,
                message="Đã kết nối web NGHI-TTS." if status_code < 400 else f"NGHI-TTS trả HTTP {status_code}.",
                base_url=self.base_url,
                status_code=status_code,
                mode=self.mode,
                models=models,
            ).to_dict()
            payload["runtime"] = runtime
            payload["ready_for_synthesis"] = bool(runtime.get("ready_for_synthesis"))
            return payload
        except requests.ConnectionError as exc:
            payload = NghiTtsConnectionStatus(
                ok=False,
                message=f"Chưa kết nối được NGHI-TTS: {exc}",
                base_url=self.base_url,
                mode=self.mode,
                models=[],
            ).to_dict()
            payload["runtime"] = runtime
            payload["ready_for_synthesis"] = bool(runtime.get("ready_for_synthesis"))
            return payload
        except requests.RequestException as exc:
            payload = NghiTtsConnectionStatus(
                ok=False,
                message=f"Lỗi kiểm tra NGHI-TTS: {exc}",
                base_url=self.base_url,
                mode=self.mode,
                models=[],
            ).to_dict()
            payload["runtime"] = runtime
            payload["ready_for_synthesis"] = bool(runtime.get("ready_for_synthesis"))
            return payload

    def runtime_status(self) -> dict[str, Any]:
        models = self.list_models()
        python_version = ".".join(str(part) for part in sys.version_info[:3])
        piper_python = self._python_has_piper_runtime()
        piper_cli_path = self._resolve_binary(self.piper_path)
        piper_cli = piper_cli_path is not None
        runtime_ok = bool(piper_python or piper_cli)
        models_ok = bool(models)
        return {
            "python_version": python_version,
            "python_executable": self.python_executable,
            "model_dir": str(self.model_dir),
            "model_count": len(models),
            "models_ok": models_ok,
            "models": [item["name"] for item in models],
            "piper_python": piper_python,
            "piper_cli": piper_cli,
            "piper_path": self.piper_path,
            "piper_cli_path": piper_cli_path or "",
            "runtime_ok": runtime_ok,
            "ready_for_synthesis": bool(models_ok and runtime_ok),
            "download_url": MODEL_DOWNLOAD_URL,
        }

    def runtime_hint(self) -> str:
        runtime = self.runtime_status()
        lines: list[str] = []
        if not runtime["models_ok"]:
            lines.append(
                "Chưa có model `.onnx` + `.onnx.json`. "
                f"Hãy tải `calmwoman3688` hoặc `deepman3909` từ {MODEL_DOWNLOAD_URL} "
                f"và chép vào {runtime['model_dir']}."
            )
        if not runtime["runtime_ok"]:
            if sys.version_info >= (3, 13):
                lines.append(
                    "Bạn đang chạy Python 3.13, trong khi `requirements.txt` của project chỉ cài `piper-tts` cho Python < 3.13. "
                    "Hãy đổi sang Python 3.11/3.12 hoặc cài `piper.exe` rồi điền vào Settings -> Piper binary."
                )
            else:
                lines.append(
                    "Chưa thấy runtime Piper. Hãy cài `piper-tts` hoặc cài `piper.exe` và cấu hình Settings -> Piper binary."
                )
        return "\n".join(lines) or "NGHI-TTS offline đã sẵn sàng."

    def start_server(self) -> dict[str, Any]:
        self._require_repo()
        self._ensure_nodejs()
        status = self.check_connection()
        if status.get("ok"):
            return {
                "ok": True,
                "started": False,
                "message": "NGHI-TTS đã chạy sẵn.",
                "base_url": self.base_url,
                "log_path": str(self.server_log_path),
            }

        self.server_log_path.parent.mkdir(parents=True, exist_ok=True)
        if not (self.repo_path / "node_modules").exists():
            self._log("Đang cài dependency NGHI-TTS bằng npm install...")
            install_result = subprocess.run(
                ["npm", "install"],
                cwd=str(self.repo_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1800,
                check=False,
            )
            self.server_log_path.write_text(install_result.stdout or "", encoding="utf-8", errors="ignore")
            if install_result.returncode != 0:
                raise NghiTtsError(
                    "Không cài được dependency NGHI-TTS bằng npm install.\n"
                    f"Repo: {self.repo_path}\n"
                    f"Log: {self.server_log_path}"
                )

        port = self._base_url_port()
        with self.server_log_path.open("a", encoding="utf-8") as log_handle:
            creationflags = 0
            if sys.platform.startswith("win"):
                creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(self.repo_path),
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )

        deadline = time.time() + 45.0
        while time.time() < deadline:
            time.sleep(1.0)
            status = self.check_connection()
            if status.get("ok"):
                return {
                    "ok": True,
                    "started": True,
                    "message": "Đã khởi động NGHI-TTS.",
                    "base_url": self.base_url,
                    "log_path": str(self.server_log_path),
                }
        raise NghiTtsError(
            "Không khởi động được NGHI-TTS. "
            "Hãy chạy `npm install` rồi `npm run dev` trong repo nghitts.\n"
            f"Repo: {self.repo_path}\n"
            f"Log: {self.server_log_path}\n"
            f"Cuối log:\n{self._tail_server_log()}"
        )

    def list_models(self) -> list[dict[str, Any]]:
        self.organize_models_by_language()
        models: list[dict[str, Any]] = []
        search_root = self._model_search_root()
        if not search_root.exists():
            return models
        for pair in self._discover_model_pairs(search_root, organize=False):
            onnx_path = pair["onnx_path"]
            json_path = pair["json_path"]
            metadata = pair["metadata"]
            language_code = self._language_code_from_metadata(metadata)
            language_family = self._language_family(language_code)
            locale = self._locale_from_language_code(language_code)
            country = self._country_from_locale_or_language(locale, language_family)
            language_name = self._language_name_from_code(language_code, locale)
            name = onnx_path.stem
            lowered = name.lower()
            gender = "female" if "woman" in lowered or "female" in lowered else "male" if "man" in lowered or "male" in lowered else ""
            model_id = self._model_identifier(onnx_path)
            models.append(
                {
                    "id": model_id,
                    "name": name,
                    "onnx_path": str(onnx_path),
                    "config_path": str(json_path),
                    "language_code": language_code,
                    "language": language_name,
                    "language_family": language_family,
                    "locale": locale,
                    "country": country,
                    "folder": onnx_path.parent.name,
                    "relative_path": str(onnx_path.relative_to(search_root)).replace("\\", "/"),
                    "celebrity": self.is_celebrity_model(name),
                    "recommended": lowered in GENERIC_MODEL_PRIORITY,
                    "gender": gender,
                }
            )
        models.sort(
            key=lambda item: (
                0 if item.get("language_family") == "vi" and item["name"].lower() in GENERIC_MODEL_PRIORITY else 1,
                0 if item.get("language_family") == "vi" else 1,
                0 if not item["celebrity"] else 1,
                str(item.get("language_family") or ""),
                item["name"].lower(),
            )
        )
        return models

    def get_default_model(self) -> str:
        models = self.list_models()
        for item in models:
            if item.get("language_family") == "vi" and item["name"].lower() in GENERIC_MODEL_PRIORITY:
                return str(item.get("id") or item["name"])
        for item in models:
            if item.get("language_family") == "vi":
                return str(item.get("id") or item["name"])
        return str(models[0].get("id") or models[0]["name"]) if models else "calmwoman3688"

    def organize_models_by_language(self) -> dict[str, Any]:
        search_root = self._model_search_root()
        if not self._supports_language_folders(search_root):
            return {"moved": 0, "moved_files": []}
        moved_files: list[str] = []
        for pair in self._discover_model_pairs(search_root, organize=False):
            onnx_path = pair["onnx_path"]
            json_path = pair["json_path"]
            metadata = pair["metadata"]
            expected_json_path = Path(f"{onnx_path}.json")
            if json_path != expected_json_path and not expected_json_path.exists():
                json_path.parent.mkdir(parents=True, exist_ok=True)
                json_path.rename(expected_json_path)
                moved_files.append(str(expected_json_path))
                json_path = expected_json_path
            target_dir = search_root / self._language_bucket(self._language_code_from_metadata(metadata))
            target_dir.mkdir(parents=True, exist_ok=True)
            if onnx_path.parent != target_dir:
                target_onnx = target_dir / onnx_path.name
                target_json = target_dir / json_path.name
                if target_onnx.exists():
                    target_onnx.unlink()
                if target_json.exists():
                    target_json.unlink()
                onnx_path.rename(target_onnx)
                json_path.rename(target_json)
                moved_files.extend([str(target_onnx), str(target_json)])
        return {"moved": len(moved_files), "moved_files": moved_files}

    def normalize_vietnamese_text(self, text: str) -> str:
        raw_text = str(text or "").strip()
        if not raw_text:
            return ""
        if self._looks_like_raw_phoneme_block(raw_text):
            return raw_text
        self._ensure_nodejs()
        if not self.normalize_script.exists():
            raise NghiTtsError(f"Thiếu script normalize NGHI-TTS: {self.normalize_script}")
        command = ["node", str(self.normalize_script)]
        completed = subprocess.run(
            command,
            input=raw_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip() or "Node normalize thất bại."
            raise NghiTtsError(f"NGHI-TTS không chủẩn hóa được văn bản: {detail}")
        try:
            payload = json.loads(completed.stdout or "{}")
        except Exception as exc:
            raise NghiTtsError(f"NGHI-TTS trả JSON normalize không hợp lệ: {completed.stdout[:400]}") from exc
        normalized = str(payload.get("text") or "").strip()
        if not normalized:
            raise NghiTtsError("NGHI-TTS chủẩn hóa ra chủỗi rỗng.")
        return normalized

    def normalize_text_for_model(self, text: str, model: str | Path = "") -> str:
        raw_text = str(text or "").strip()
        if not raw_text:
            return ""
        if self._looks_like_raw_phoneme_block(raw_text):
            return raw_text
        model_info = self.find_model(model)
        language_family = str((model_info or {}).get("language_family") or "vi").strip().lower()
        if language_family == "vi":
            normalized = self.normalize_vietnamese_text(raw_text)
            if self._looks_like_corrupted_normalized_text(raw_text, normalized):
                self._log("NGHI-TTS normalize co dau hieu loi encoding, dung text goc de giu tieng Viet.")
                return self._basic_normalize_text(raw_text)
            return normalized
        return self._basic_normalize_text(raw_text)

    def synthesize_text(self, text: str, model: str, speed: float, output_wav: str | Path) -> str:
        self._log("Đang chủẩn hóa văn bản cho NGHI-TTS...")
        normalized = self.normalize_text_for_model(text, model)
        prepared_text = self._sanitize_text_for_synthesis(normalized)
        if not prepared_text:
            raise NghiTtsError("Không có nội dung hợp lệ để tạo giọng.")
        model_path = self._resolve_model_path(model)
        output = Path(output_wav).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        temp_wav = output.with_name(f"{output.stem}_nghitts_raw.wav")
        backend_errors: dict[str, str] = {}
        errors: list[str] = []

        if self._synthesize_with_python_piper(prepared_text, model_path, temp_wav, speed, backend_errors):
            self._finalize_wav(temp_wav, output)
            with contextlib.suppress(Exception):
                temp_wav.unlink()
            return str(output)
        errors.append(f"python_piper: {backend_errors.get('python_piper', 'failed')}")

        if self._synthesize_with_piper_cli(prepared_text, model_path, temp_wav, speed, backend_errors):
            self._finalize_wav(temp_wav, output)
            with contextlib.suppress(Exception):
                temp_wav.unlink()
            return str(output)
        errors.append(f"piper_cli: {backend_errors.get('piper_cli', 'failed')}")

        with contextlib.suppress(Exception):
            temp_wav.unlink()
        raise NghiTtsError(
            "NGHI-TTS không tạo được WAV. "
            "Hãy cài `piper-tts` hoặc cấu hình `piper` CLI, rồi chép model `.onnx` + `.onnx.json` vào thư mục model.\n"
            f"Model: {model_path}\n"
            f"Chi tiet: {' | '.join(errors)}"
        )

    def synthesize_srt(self, srt_path: str | Path, model: str, output_wav: str | Path) -> str:
        processor = SubtitleProcessor()
        model_info = self.find_model(model)
        document = processor.load_srt(str(srt_path), language=str((model_info or {}).get("language_family") or "und"))
        segments = [line for line in document.lines if (line.translation or line.text).strip()]
        if not segments:
            raise NghiTtsError(f"Không có dòng SRT hợp lệ trong {srt_path}")
        output = Path(output_wav).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        segment_dir = output.parent / f"{output.stem}_segments"
        segment_dir.mkdir(parents=True, exist_ok=True)

        mix_inputs: list[tuple[Path, int]] = []
        total = len(segments)
        for ordinal, line in enumerate(segments, start=1):
            self._log(f"Đang tạo giọng đoạn {ordinal}/{total}...")
            line_text = (line.translation or line.text).replace("\n", " ").strip()
            chủnk_path = segment_dir / f"line_{ordinal:04d}.wav"
            self.synthesize_text(line_text, model, 1.0, chủnk_path)
            target_duration = max(0.4, (line.end_ms - line.start_ms) / 1000.0)
            fitted_path = self._fit_wav_duration(chủnk_path, target_duration)
            mix_inputs.append((fitted_path, int(line.start_ms)))
        self._log("Đang ghép audio NGHI-TTS...")
        self._mix_wav_segments(mix_inputs, output)
        self._log(f"Hoàn tất {output.name}")
        return str(output)

    def is_celebrity_model(self, model_name: str) -> bool:
        lowered = str(model_name or "").strip().lower()
        return any(hint in lowered for hint in CELEBRITY_HINTS)

    def find_model(self, model: str | Path) -> dict[str, Any] | None:
        raw = str(model or "").strip()
        if not raw:
            return None
        normalized = raw.replace("\\", "/").strip()
        if normalized.lower().startswith("nghitts:"):
            normalized = normalized.split(":", 1)[1].strip()
        for item in self.list_models():
            candidates = {
                str(item.get("id") or "").strip(),
                str(item.get("name") or "").strip(),
                str(item.get("onnx_path") or "").replace("\\", "/").strip(),
                str(item.get("relative_path") or "").strip(),
            }
            candidates = {candidate for candidate in candidates if candidate}
            if normalized in candidates:
                return item
            if normalized.endswith(".onnx") and Path(normalized).stem == str(item.get("name") or ""):
                return item
        return None

    def _model_search_root(self) -> Path:
        if (self.model_dir / "voices.json").exists():
            return self.model_dir
        if (self.model_dir.parent / "voices.json").exists():
            return self.model_dir.parent
        return self.model_dir

    def _supports_language_folders(self, path: Path) -> bool:
        return bool(path.exists() and path.is_dir() and (path / "voices.json").exists())

    def _discover_model_pairs(self, search_root: Path, *, organize: bool = True) -> list[dict[str, Any]]:
        if organize:
            self.organize_models_by_language()
            search_root = self._model_search_root()

        if self._supports_language_folders(search_root):
            onnx_paths = sorted(path for path in search_root.rglob("*.onnx") if not path.name.endswith(".onnx.json"))
            json_paths = sorted(search_root.rglob("*.onnx.json"))
        else:
            onnx_paths = sorted(path for path in search_root.glob("*.onnx") if not path.name.endswith(".onnx.json"))
            json_paths = sorted(search_root.glob("*.onnx.json"))

        json_by_dir: dict[Path, list[Path]] = {}
        for json_path in json_paths:
            json_by_dir.setdefault(json_path.parent, []).append(json_path)

        used_json: set[Path] = set()
        pairs: list[dict[str, Any]] = []
        for onnx_path in onnx_paths:
            exact_json_path = Path(f"{onnx_path}.json")
            json_path = exact_json_path if exact_json_path.exists() else None
            if json_path is None:
                json_path = self._best_sidecar_match(onnx_path, json_by_dir.get(onnx_path.parent, []), used_json)
            if json_path is None or not json_path.exists():
                continue
            used_json.add(json_path)
            metadata = self._read_model_metadata(json_path)
            pairs.append(
                {
                    "onnx_path": onnx_path.resolve(),
                    "json_path": json_path.resolve(),
                    "metadata": metadata,
                }
            )
        return pairs

    def _best_sidecar_match(self, onnx_path: Path, candidates: list[Path], used_json: set[Path]) -> Path | None:
        unmatched = [path for path in candidates if path not in used_json]
        if not unmatched:
            return None
        target = onnx_path.stem.lower()
        best_path: Path | None = None
        best_score = 0.0
        for candidate in unmatched:
            candidate_stem = self._json_model_stem(candidate).lower()
            score = SequenceMatcher(None, target, candidate_stem).ratio()
            if target in candidate_stem or candidate_stem in target:
                score += 0.08
            if score > best_score:
                best_score = score
                best_path = candidate
        return best_path if best_path is not None and best_score >= 0.88 else None

    def _json_model_stem(self, json_path: Path) -> str:
        name = json_path.name
        if name.endswith(".onnx.json"):
            return name[: -len(".onnx.json")]
        return json_path.stem

    def _read_model_metadata(self, json_path: Path) -> dict[str, Any]:
        try:
            return json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _language_code_from_metadata(self, metadata: dict[str, Any]) -> str:
        espeak_voice = str(((metadata.get("espeak") or {}).get("voice")) or "").strip()
        language_value = str(metadata.get("language") or "").strip()
        raw = espeak_voice or language_value or "vi"
        return raw.replace("_", "-").lower()

    def _language_family(self, code: str) -> str:
        value = str(code or "").strip().lower()
        if not value:
            return "vi"
        return value.split("-", 1)[0]

    def _language_bucket(self, code: str) -> str:
        family = self._language_family(code)
        return family or "vi"

    def _locale_from_language_code(self, code: str) -> str:
        value = str(code or "").strip().lower().replace("_", "-")
        if not value:
            return "vi-VN"
        locale = LANGUAGE_LOCALE_MAP.get(value)
        if locale:
            return locale
        family = value.split("-", 1)[0]
        return LANGUAGE_LOCALE_MAP.get(family, family)

    def _language_name_from_code(self, code: str, locale: str) -> str:
        family = self._language_family(code or locale)
        if family in LANGUAGE_NAME_MAP:
            return LANGUAGE_NAME_MAP[family]
        if locale:
            return locale
        return family.upper() if family else "Unknown"

    def _country_from_locale_or_language(self, locale: str, language_family: str) -> str:
        country = self._infer_country_from_locale(locale)
        if country:
            return country
        if language_family == "vi":
            return "Vietnam"
        return self._language_name_from_code(language_family, locale)

    def _model_identifier(self, onnx_path: Path) -> str:
        search_root = self._model_search_root()
        try:
            relative = onnx_path.resolve().relative_to(search_root.resolve())
        except Exception:
            relative = onnx_path.name
        family = relative.parts[0] if len(relative.parts) > 1 else ""
        if family.lower() == "vi":
            return onnx_path.stem
        if len(relative.parts) > 1:
            return f"{family}/{onnx_path.stem}"
        return onnx_path.stem

    def _infer_country_from_locale(self, locale: str) -> str:
        value = str(locale or "").strip().lower()
        mapping = {
            "vi-vn": "Vietnam",
            "en-us": "United States",
            "en-gb": "United Kingdom",
            "id-id": "Indonesia",
            "ja-jp": "Japan",
            "ko-kr": "South Korea",
            "zh-cn": "China",
            "fr-fr": "France",
            "de-de": "Germany",
            "es-es": "Spain",
            "th-th": "Thailand",
            "ru-ru": "Russia",
        }
        return mapping.get(value, "")

    def _basic_normalize_text(self, text: str) -> str:
        value = str(text or "").replace("\r", " ").replace("\n", " ")
        value = re.sub(r"\s+", " ", value).strip()
        return value

    def _looks_like_corrupted_normalized_text(self, original: str, normalized: str) -> bool:
        if not normalized:
            return False
        if "\ufffd" in normalized:
            return True
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in normalized):
            return True
        original_questions = str(original or "").count("?")
        normalized_questions = str(normalized or "").count("?")
        if normalized_questions > original_questions + 1 and any(ord(ch) > 127 for ch in str(original or "")):
            return True
        suspicious_tokens = ("Ã", "Â", "Ä‘", "Äƒ", "Æ°")
        return any(token in normalized for token in suspicious_tokens)

    def _sanitize_text_for_synthesis(self, text: str) -> str:
        value = unicodedata.normalize("NFC", str(text or ""))
        removed = 0
        cleaned: list[str] = []
        for ch in value:
            code = ord(ch)
            if 0xD800 <= code <= 0xDFFF:
                removed += 1
                continue
            if ch in "\r\n\t":
                cleaned.append(" ")
                continue
            if code == 0 or unicodedata.category(ch) == "Cs":
                removed += 1
                continue
            cleaned.append(ch)
        sanitized = re.sub(r"\s+", " ", "".join(cleaned)).strip()
        if removed:
            self._log(f"NGHI-TTS da loai {removed} ky tu khong hop le truoc khi synth.")
        return sanitized

    def _utf8_subprocess_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    def _resolve_binary(self, value: str | Path | None) -> str | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        candidate = Path(raw).expanduser()
        if candidate.exists():
            return str(candidate.resolve())
        found = shutil.which(raw)
        return found or None

    def _python_has_piper_runtime(self) -> bool:
        if self._python_piper_available_cache is not None:
            return self._python_piper_available_cache
        configured = str(self.python_executable or sys.executable).strip() or sys.executable
        with contextlib.suppress(Exception):
            current_executable = Path(sys.executable).resolve()
            configured_path = Path(configured)
            if configured == sys.executable or (configured_path.exists() and configured_path.resolve() == current_executable):
                self._python_piper_available_cache = importlib.util.find_spec("piper") is not None
                return self._python_piper_available_cache
        try:
            completed = subprocess.run(
                [
                    configured,
                    "-c",
                    "import importlib.util, json; print(json.dumps(importlib.util.find_spec('piper') is not None))",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            if completed.returncode == 0:
                output_lines = (completed.stdout or "").strip().splitlines()
                flag = json.loads(output_lines[-1]) if output_lines else False
                self._python_piper_available_cache = bool(flag)
                return self._python_piper_available_cache
        except Exception:
            pass
        self._python_piper_available_cache = False
        return False

    def _record_backend_error(self, backend: str, detail: str, backend_errors: dict[str, str]) -> None:
        message = str(detail or "").strip() or "failed"
        backend_errors[backend] = message

    def _synthesize_with_python_piper(
        self,
        text: str,
        model_path: Path,
        output_path: Path,
        speed: float,
        backend_errors: dict[str, str],
    ) -> bool:
        if not self._python_has_piper_runtime():
            self._record_backend_error("python_piper", f"skip: khong tim thay module piper trong {self.python_executable}", backend_errors)
            return False
        output_path.parent.mkdir(parents=True, exist_ok=True)
        config_path = Path(f"{model_path}.json")
        wrapper = """
import json
import re
import sys
import wave
from pathlib import Path

import numpy as np
from piper import PiperVoice
from piper.config import SynthesisConfig

model_path = Path(sys.argv[1])
config_path = Path(sys.argv[2])
output_path = Path(sys.argv[3])
speed = max(0.25, float(sys.argv[4]))
text = sys.stdin.read()

def looks_like_raw(text_value):
    return text_value.strip().startswith("[[") and "]]" in text_value

def extract_raw_phonemes(text_value):
    phonemes = []
    for block in re.findall(r"\\[\\[(.*?)\\]\\]", text_value, flags=re.S):
        stripped = block.strip()
        if not stripped:
            continue
        phonemes.extend(list(stripped))
        phonemes.append(" ")
    if phonemes and phonemes[-1] == " ":
        phonemes.pop()
    return phonemes

try:
    voice = PiperVoice.load(model_path, config_path=config_path if config_path.exists() else None)
    syn = SynthesisConfig(
        length_scale=max(0.2, min(4.0, 1.0 / speed)),
        noise_scale=0.55,
        noise_w_scale=0.65,
    )
    if looks_like_raw(text):
        phonemes = extract_raw_phonemes(text)
        phoneme_ids = voice.phonemes_to_ids(phonemes)
        result = voice.phoneme_ids_to_audio(phoneme_ids, syn)
        audio = result[0] if isinstance(result, tuple) else result
        max_val = float(np.max(np.abs(audio))) if getattr(audio, "size", 0) else 0.0
        if max_val > 1e-8:
            audio = audio / max_val
        audio = np.clip(audio, -1.0, 1.0).astype(np.float32)
        audio_int16 = np.clip(audio * 32767.0, -32767.0, 32767.0).astype(np.int16)
        with wave.open(str(output_path), "wb") as wav_file:
            wav_file.setframerate(int(getattr(voice.config, "sample_rate", 22050)))
            wav_file.setsampwidth(2)
            wav_file.setnchannels(1)
            wav_file.writeframes(audio_int16.tobytes())
    else:
        with wave.open(str(output_path), "wb") as wav_file:
            voice.synthesize_wav(text, wav_file, syn_config=syn, set_wav_format=True)
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    raise SystemExit(1)
print(json.dumps({"ok": True, "output": str(output_path)}))
"""
        completed = subprocess.run(
            [
                self.python_executable,
                "-c",
                wrapper,
                str(model_path),
                str(config_path),
                str(output_path),
                f"{float(speed or 1.0):.6f}",
            ],
            input=text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            env=self._utf8_subprocess_env(),
            check=False,
        )
        if completed.returncode == 0 and self._valid_wav(output_path):
            return True
        detail = (completed.stderr or completed.stdout or "").strip()
        if completed.returncode == 0 and not detail:
            detail = "python runtime da chay xong nhung WAV khong hop le"
        self._record_backend_error("python_piper", detail, backend_errors)
        if detail:
            self._log(f"NGHI-TTS python runtime loi: {detail[-300:]}")
        return False

    def _synthesize_with_piper_cli(
        self,
        text: str,
        model_path: Path,
        output_path: Path,
        speed: float,
        backend_errors: dict[str, str],
    ) -> bool:
        binary = self._resolve_binary(self.piper_path)
        if not binary:
            self._record_backend_error("piper_cli", f"skip: khong tim thay binary {self.piper_path}", backend_errors)
            return False
        config_path = Path(f"{model_path}.json")
        length_scale = max(0.2, min(4.0, 1.0 / max(0.25, float(speed or 1.0))))
        input_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", errors="replace", suffix=".txt", delete=False) as handle:
                handle.write(text)
                input_path = Path(handle.name)
            command = [
                binary,
                "--model",
                str(model_path),
            ]
            if config_path.exists():
                command.extend(["--config", str(config_path)])
            command.extend(["--input_file", str(input_path), "--output_file", str(output_path), "--length_scale", f"{length_scale:.4f}"])
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                env=self._utf8_subprocess_env(),
                check=False,
            )
            if completed.returncode != 0:
                command = [
                    binary,
                    "--model",
                    str(model_path),
                ]
                if config_path.exists():
                    command.extend(["--config", str(config_path)])
                command.extend(["--input_file", str(input_path), "--output_file", str(output_path)])
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=600,
                    env=self._utf8_subprocess_env(),
                    check=False,
                )
        finally:
            if input_path is not None:
                with contextlib.suppress(Exception):
                    input_path.unlink()
        if completed.returncode == 0 and self._valid_wav(output_path):
            return True
        detail = (completed.stderr or completed.stdout or "").strip()
        if completed.returncode == 0 and not detail:
            detail = "piper cli da chay xong nhung WAV khong hop le"
        self._record_backend_error("piper_cli", detail, backend_errors)
        if detail:
            self._log(f"NGHI-TTS piper CLI loi: {detail[-300:]}")
        return False

    def _resolve_model_path(self, model: str | Path) -> Path:
        raw = str(model or "").strip()
        if raw.lower().startswith("nghitts:"):
            raw = raw.split(":", 1)[1].strip()
        if raw.endswith(".onnx") and Path(raw).exists():
            model_path = Path(raw).resolve()
            self._ensure_exact_sidecar_for_model(model_path)
            return model_path
        if raw:
            model_info = self.find_model(raw)
            if model_info:
                model_path = Path(str(model_info.get("onnx_path") or "")).resolve()
                self._ensure_exact_sidecar_for_model(model_path)
                return model_path
            candidate = Path(raw)
            if candidate.exists() and candidate.suffix.lower() == ".onnx":
                model_path = candidate.resolve()
                self._ensure_exact_sidecar_for_model(model_path)
                return model_path
        default_info = self.find_model(self.get_default_model())
        if default_info:
            model_path = Path(str(default_info.get("onnx_path") or "")).resolve()
            self._ensure_exact_sidecar_for_model(model_path)
            return model_path
        raise NghiTtsError(
            "Thiếu model NGHI-TTS. "
            f"Hãy chép `*.onnx` và `*.onnx.json` vào {self.model_dir}"
        )

    def _ensure_exact_sidecar_for_model(self, model_path: Path) -> None:
        json_path = Path(f"{model_path}.json")
        if json_path.exists():
            return
        search_root = self._model_search_root()
        directory_jsons = sorted(model_path.parent.glob("*.onnx.json"))
        candidate = self._best_sidecar_match(model_path, directory_jsons, set())
        if candidate is None and self._supports_language_folders(search_root):
            all_jsons = sorted(search_root.rglob("*.onnx.json"))
            candidate = self._best_sidecar_match(model_path, all_jsons, set())
        if candidate is None:
            raise NghiTtsError(f"Thiếu file config `.onnx.json` cho model {model_path}")
        candidate.rename(json_path)

    def _fit_wav_duration(self, input_path: Path, target_duration: float) -> Path:
        source_duration = self._wav_duration(input_path)
        target_duration = max(0.4, float(target_duration or 0.0))
        if source_duration <= 0:
            raise NghiTtsError(f"Không đọc được duration WAV: {input_path}")
        if source_duration <= target_duration + max(0.08, target_duration * 0.05):
            return input_path
        speed_ratio = source_duration / target_duration
        atempo = self._build_atempo_chain(speed_ratio)
        output_path = input_path.with_name(f"{input_path.stem}_fit.wav")
        command = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            str(input_path),
            "-filter:a",
            atempo,
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(output_path),
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
        if completed.returncode != 0 or not self._valid_wav(output_path):
            raise NghiTtsError(f"FFmpeg nén tempo NGHI-TTS thất bại: {(completed.stderr or completed.stdout)[-300:]}")
        return output_path

    def _mix_wav_segments(self, segments: list[tuple[Path, int]], output_path: Path) -> None:
        if not segments:
            raise NghiTtsError("Không có đoạn audio NGHI-TTS để ghép.")
        command = [self.ffmpeg_path, "-y", "-hide_banner"]
        for path, _start_ms in segments:
            command.extend(["-i", str(path)])
        filters = []
        labels = []
        for index, (_path, start_ms) in enumerate(segments):
            label = f"a{index}"
            filters.append(
                f"[{index}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS,adelay={start_ms}|{start_ms}[{label}]"
            )
            labels.append(f"[{label}]")
        filters.append(
            f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0,alimiter=limit=0.97[aout]"
        )
        command.extend(
            [
                "-filter_complex",
                ";".join(filters),
                "-map",
                "[aout]",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(output_path),
            ]
        )
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
        if completed.returncode != 0 or not self._valid_wav(output_path):
            raise NghiTtsError(f"FFmpeg ghép NGHI-TTS thất bại: {(completed.stderr or completed.stdout)[-300:]}")

    def _finalize_wav(self, source_path: Path, output_path: Path) -> None:
        command = [
            self.ffmpeg_path,
            "-y",
            "-hide_banner",
            "-i",
            str(source_path),
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(output_path),
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
        if completed.returncode != 0 or not self._valid_wav(output_path):
            raise NghiTtsError(f"FFmpeg chủẩn hóa WAV NGHI-TTS thất bại: {(completed.stderr or completed.stdout)[-300:]}")

    def _valid_wav(self, path: Path) -> bool:
        if not path.exists() or path.stat().st_size <= 128:
            return False
        try:
            with wave.open(str(path), "rb") as wav_file:
                return wav_file.getnframes() > 0 and wav_file.getframerate() > 0
        except Exception:
            return False

    def _wav_duration(self, path: Path) -> float:
        with wave.open(str(path), "rb") as wav_file:
            frames = wav_file.getnframes()
            rate = wav_file.getframerate()
            return frames / float(rate or 1)

    def _build_atempo_chain(self, ratio: float) -> str:
        pending = max(0.25, float(ratio or 1.0))
        parts: list[str] = []
        while pending > 2.0:
            parts.append("atempo=2.000000")
            pending /= 2.0
        while pending < 0.5:
            parts.append("atempo=0.500000")
            pending /= 0.5
        parts.append(f"atempo={pending:.6f}")
        return ",".join(parts)

    def _ensure_nodejs(self) -> None:
        completed = subprocess.run(
            ["node", "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if completed.returncode != 0:
            raise NghiTtsError("Thiếu Node.js 18+. Hãy cài Node.js 18 hoặc mới hơn để chạy NGHI-TTS.")
        version_text = (completed.stdout or completed.stderr or "").strip().lstrip("v")
        major_text = version_text.split(".", 1)[0]
        try:
            major = int(major_text)
        except ValueError as exc:
            raise NghiTtsError(f"Không đọc được version Node.js: {version_text}") from exc
        if major < 18:
            raise NghiTtsError(f"Node.js hiện tại là {version_text}. NGHI-TTS cần Node.js 18+.")

    def _base_url_port(self) -> int:
        parsed = urlparse(self.base_url)
        if parsed.port:
            return int(parsed.port)
        return 443 if parsed.scheme == "https" else 80

    def _require_repo(self) -> None:
        if not self.repo_path.exists():
            raise NghiTtsError(f"Không tìm thấy repo NGHI-TTS: {self.repo_path}")
        if not (self.repo_path / "package.json").exists():
            raise NghiTtsError(f"Thiếu package.json trong repo NGHI-TTS: {self.repo_path}")

    def _resolve_path(self, value: str | Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    def _binary_exists(self, value: str) -> bool:
        return self._resolve_binary(value) is not None

    def _looks_like_raw_phoneme_block(self, text: str) -> bool:
        return text.strip().startswith("[[") and "]]" in text

    def _tail_server_log(self, max_lines: int = 30) -> str:
        if not self.server_log_path.exists():
            return "(chưa có log)"
        lines = self.server_log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        return "\n".join(lines[-max_lines:]).strip() or "(log rỗng)"

    def _log(self, message: str) -> None:
        if callable(self.on_log):
            self.on_log(message)


_DEFAULT_ADAPTER: NghiTtsAdapter | None = None


def default_adapter() -> NghiTtsAdapter:
    global _DEFAULT_ADAPTER
    if _DEFAULT_ADAPTER is None:
        _DEFAULT_ADAPTER = NghiTtsAdapter()
    return _DEFAULT_ADAPTER


def check_connection() -> dict[str, Any]:
    return default_adapter().check_connection()


def start_server() -> dict[str, Any]:
    return default_adapter().start_server()


def list_models() -> list[dict[str, Any]]:
    return default_adapter().list_models()


def synthesize_text(text: str, model: str, speed: float, output_wav: str) -> str:
    return default_adapter().synthesize_text(text, model, speed, output_wav)


def synthesize_srt(srt_path: str, model: str, output_wav: str) -> str:
    return default_adapter().synthesize_srt(srt_path, model, output_wav)


def normalize_vietnamese_text(text: str) -> str:
    return default_adapter().normalize_vietnamese_text(text)
