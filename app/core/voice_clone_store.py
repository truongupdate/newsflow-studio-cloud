from __future__ import annotations

import json
import re
import shutil
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SUPPORTED_VOICE_SAMPLE_EXTENSIONS = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".wav",
}

@dataclass(slots=True)
class VoiceCloneProfile:
    profile_id: str
    name: str
    ref_audio: str
    ref_text: str = ""
    instruct: str = ""
    emotion: str = "neutral"
    language: str = "Vietnamese"

    @property
    def voice_choice(self) -> str:
        return f"omnivoice:clone:{self.profile_id}"

def default_voice_clone_store_path() -> Path:
    return Path("data") / "voice_clones.json"

def default_voice_clone_audio_dir(store_path: str | Path | None = None) -> Path:
    path = Path(store_path) if store_path else default_voice_clone_store_path()
    return path.parent / "voice_clones" / "audio"

def slugify_voice_name(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "").strip()).strip("-")
    return text.lower() or f"voice-{uuid.uuid4().hex[:8]}"

class VoiceCloneStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else default_voice_clone_store_path()

    def list_profiles(self) -> list[VoiceCloneProfile]:
        data = self._read()
        profiles = data.get("profiles") if isinstance(data, dict) else []
        if not isinstance(profiles, list):
            return []
        result: list[VoiceCloneProfile] = []
        for raw in profiles:
            if not isinstance(raw, dict):
                continue
            try:
                profile = VoiceCloneProfile(
                    profile_id=str(raw.get("profile_id") or raw.get("id") or "").strip(),
                    name=str(raw.get("name") or "").strip(),
                    ref_audio=str(raw.get("ref_audio") or "").strip(),
                    ref_text=str(raw.get("ref_text") or "").strip(),
                    instruct=str(raw.get("instruct") or "").strip(),
                    emotion=str(raw.get("emotion") or "neutral").strip() or "neutral",
                    language=str(raw.get("language") or "Vietnamese").strip() or "Vietnamese",
                )
            except Exception:
                continue
            if profile.profile_id and profile.name and profile.ref_audio:
                result.append(profile)
        return result

    def get_profile(self, profile_id: str) -> VoiceCloneProfile | None:
        wanted = str(profile_id or "").strip()
        return next((profile for profile in self.list_profiles() if profile.profile_id == wanted), None)

    def upsert_profile(
        self,
        *,
        name: str,
        ref_audio: str,
        ref_text: str = "",
        instruct: str = "",
        emotion: str = "neutral",
        language: str = "Vietnamese",
        profile_id: str = "",
    ) -> VoiceCloneProfile:
        clean_name = str(name or "").strip()
        clean_audio = str(ref_audio or "").strip()
        if not clean_name:
            raise ValueError("Thieu ten giong clone.")
        if not clean_audio:
            raise ValueError("Thieu file audio mau de clone giong.")
        profile = VoiceCloneProfile(
            profile_id=profile_id or slugify_voice_name(clean_name),
            name=clean_name,
            ref_audio=clean_audio,
            ref_text=str(ref_text or "").strip(),
            instruct=str(instruct or "").strip(),
            emotion=str(emotion or "neutral").strip() or "neutral",
            language=str(language or "Vietnamese").strip() or "Vietnamese",
        )
        profiles = [item for item in self.list_profiles() if item.profile_id != profile.profile_id]
        profiles.append(profile)
        self._write({"profiles": [asdict(item) for item in profiles]})
        return profile

    def import_audio_profile(
        self,
        audio_path: str | Path,
        *,
        name: str = "",
        ref_text: str = "",
        instruct: str = "",
        emotion: str = "neutral",
        language: str = "Vietnamese",
        profile_id: str = "",
    ) -> VoiceCloneProfile:
        source = Path(audio_path).expanduser()
        if not source.exists() or not source.is_file():
            raise FileNotFoundError(f"Khong tim thay file audio mau: {source}")
        suffix = source.suffix.lower()
        if suffix not in SUPPORTED_VOICE_SAMPLE_EXTENSIONS:
            raise ValueError(
                "File audio mau khong duoc ho tro. Hay dung mp3, wav, m4a, aac, flac hoac ogg."
            )
        clean_name = str(name or source.stem).strip()
        clean_profile_id = profile_id or slugify_voice_name(clean_name)
        audio_dir = default_voice_clone_audio_dir(self.path)
        audio_dir.mkdir(parents=True, exist_ok=True)
        target = audio_dir / f"{clean_profile_id}{suffix}"
        if source.resolve() != target.resolve():
            shutil.copy2(source, target)
        return self.upsert_profile(
            name=clean_name,
            ref_audio=str(target),
            ref_text=ref_text,
            instruct=instruct,
            emotion=emotion,
            language=language,
            profile_id=clean_profile_id,
        )

    def delete_profile(self, profile_id: str) -> bool:
        profiles = self.list_profiles()
        kept = [item for item in profiles if item.profile_id != profile_id]
        if len(kept) == len(profiles):
            return False
        self._write({"profiles": [asdict(item) for item in kept]})
        return True

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"profiles": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"profiles": []}
        return data if isinstance(data, dict) else {"profiles": []}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
