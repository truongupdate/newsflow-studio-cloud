from __future__ import annotations

import contextlib
from pathlib import Path

from PySide6.QtWidgets import QComboBox

from app.providers.tts_base import TtsVoice, infer_country_from_locale, piper_model_candidates
from app.providers.tts_edge import EdgeTtsProvider
from app.providers.tts_elevenlabs import ElevenLabsTtsProvider
from app.providers.tts_factory import normalize_tts_provider_name
from app.providers.tts_fpt import FptAiTtsProvider
from app.providers.tts_omnivoice import OmniVoiceTtsProvider
from app.providers.tts_melo import MeloTtsVietnameseProvider
from modules.nghitts_adapter import NghiTtsAdapter

MELO_PREFIX = "melo"
EDGE_PREFIX = "edge"
PIPER_PREFIX = "piper"
NGHITTS_PREFIX = "nghitts"
SYSTEM_PREFIX = "system"
CUSTOM_PREFIX = "custom"
FPT_PREFIX = "fpt"
ELEVENLABS_PREFIX = "elevenlabs"
OMNIVOICE_PREFIX = "omnivoice"
_KNOWN_PREFIXES = {
    MELO_PREFIX,
    EDGE_PREFIX,
    PIPER_PREFIX,
    NGHITTS_PREFIX,
    SYSTEM_PREFIX,
    CUSTOM_PREFIX,
    FPT_PREFIX,
    ELEVENLABS_PREFIX,
    OMNIVOICE_PREFIX,
}
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_NGHITTS_FALLBACK_MODELS = (
    {"name": "calmwoman3688", "gender": "female", "celebrity": False},
    {"name": "deepman3909", "gender": "male", "celebrity": False},
    {"name": "ngocngan3701", "gender": "female", "celebrity": True},
    {"name": "vietthao3886", "gender": "female", "celebrity": True},
)


def make_voice_choice(source: str, value: str) -> str:
    clean_source = (source or "").strip().lower()
    clean_value = (value or "").strip()
    if clean_source not in _KNOWN_PREFIXES or not clean_value:
        return clean_value
    return f"{clean_source}:{clean_value}"


def split_voice_choice(choice: str) -> tuple[str, str]:
    value = (choice or "").strip()
    for prefix in sorted(_KNOWN_PREFIXES, key=len, reverse=True):
        marker = f"{prefix}:"
        if value.lower().startswith(marker):
            return prefix, value[len(marker) :].strip()
    if value and _looks_like_edge_voice(value):
        return EDGE_PREFIX, value
    return "", value


def normalize_voice_choice(choice: str) -> str:
    source, raw = split_voice_choice(choice)
    if source and raw:
        return make_voice_choice(source, raw)
    return raw


def build_voice_catalog() -> list[TtsVoice]:
    voices: list[TtsVoice] = []
    voices.extend(_recommended_voice_presets())
    voices.extend(OmniVoiceTtsProvider().list_voices())
    voices.extend(MeloTtsVietnameseProvider().list_voices())
    voices.extend(EdgeTtsProvider().list_voices())
    voices.extend(_static_nghitts_voices())
    voices.extend(_static_piper_voices())
    voices.extend(FptAiTtsProvider().list_voices())
    voices.extend(ElevenLabsTtsProvider().list_voices())
    voices.extend(_system_voice_objects())
    return _dedupe_voices(voices)

def _recommended_voice_presets() -> list[TtsVoice]:
    return [
        TtsVoice(
            provider=EDGE_PREFIX,
            voice="vi-VN-HoaiMyNeural",
            label="[De xuat] Nu Viet Nam tu nhien - Edge Hoai My",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            gender="Female",
            online=True,
            experimental=True,
        ),
        TtsVoice(
            provider=EDGE_PREFIX,
            voice="vi-VN-NamMinhNeural",
            label="[De xuat] Nam Viet Nam ro rang - Edge Nam Minh",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            gender="Male",
            online=True,
            experimental=True,
        ),
        TtsVoice(
            provider=NGHITTS_PREFIX,
            voice="calmwoman3688",
            label="[De xuat NGHI-TTS] Nu ke chuyen nhe - calmwoman3688",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            gender="Female",
        ),
        TtsVoice(
            provider=NGHITTS_PREFIX,
            voice="deepman3909",
            label="[De xuat NGHI-TTS] Nam tram am - deepman3909",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            gender="Male",
        ),
        TtsVoice(
            provider=OMNIVOICE_PREFIX,
            voice="design:Vietnamese emotional bedtime storyteller",
            label="[OmniVoice design] Vietnamese emotional bedtime storyteller",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            experimental=True,
        ),
        TtsVoice(
            provider=OMNIVOICE_PREFIX,
            voice="design:Vietnamese clear long-form news narrator",
            label="[OmniVoice design] Vietnamese clear long-form news narrator",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            experimental=True,
        ),
        TtsVoice(
            provider=OMNIVOICE_PREFIX,
            voice="design:Vietnamese suspense story narrator",
            label="[OmniVoice design] Vietnamese suspense story narrator",
            country="Vietnam",
            language="Vietnamese",
            locale="vi-VN",
            experimental=True,
        ),
    ]


def build_voice_choices(provider: str = "", country: str = "", query: str = "") -> list[tuple[str, str]]:
    provider_filter = normalize_tts_provider_name(provider) if provider else ""
    if provider_filter == "all":
        provider_filter = ""
    country_filter = (country or "").strip().casefold()
    if country_filter in {"all", "tat ca", "tat ca quoc gia", "tất cả", "tất cả quốc gia"}:
        country_filter = ""
    query_filter = (query or "").strip().casefold()

    choices: list[tuple[str, str]] = []
    for voice in build_voice_catalog():
        if provider_filter and voice.provider != provider_filter:
            continue
        searchable = " ".join(
            [
                voice.label,
                voice.country,
                voice.language,
                voice.locale,
                voice.gender,
                voice.choice,
            ]
        ).casefold()
        if country_filter and country_filter not in " ".join([voice.country, voice.locale, voice.language]).casefold():
            continue
        if query_filter and query_filter not in searchable:
            continue
        choices.append((voice.label, voice.choice))
    return choices


def voice_countries(provider: str = "", query: str = "") -> list[str]:
    provider_filter = normalize_tts_provider_name(provider) if provider else ""
    if provider_filter == "all":
        provider_filter = ""
    query_filter = (query or "").strip().casefold()
    countries: set[str] = set()
    for voice in build_voice_catalog():
        if provider_filter and voice.provider != provider_filter:
            continue
        searchable = " ".join([voice.label, voice.country, voice.language, voice.locale, voice.choice]).casefold()
        if query_filter and query_filter not in searchable:
            continue
        if voice.country:
            countries.add(voice.country)
    return sorted(countries, key=lambda item: (0 if item == "Vietnam" else 1, item))


class VoicePresetComboBox(QComboBox):
    def __init__(self, default_voice: str = "edge:vi-VN-NamMinhNeural"):
        super().__init__()
        self.setEditable(True)
        self._provider_filter = ""
        self._country_filter = ""
        self._query_filter = ""
        self.reload_choices(default_voice)

    def reload_choices(
        self,
        selected_voice: str = "",
        *,
        provider: str = "",
        provider_id: str = "",
        country: str = "",
        query: str = "",
        **_ignored,
    ) -> None:
        current = selected_voice or self.text()
        provider = provider or provider_id
        if provider or country or query:
            self._provider_filter = provider
            self._country_filter = country
            self._query_filter = query
        self.blockSignals(True)
        self.clear()
        for label, value in build_voice_choices(self._provider_filter, self._country_filter, self._query_filter):
            self.addItem(label, value)
        self.blockSignals(False)
        self.setText(current)

    def text(self) -> str:
        index = self.currentIndex()
        if index >= 0 and self.currentText() == self.itemText(index):
            voice_code = self.itemData(index)
            if isinstance(voice_code, str) and voice_code.strip():
                return voice_code.strip()
        return normalize_voice_choice(self.currentText().strip())

    def setText(self, value: str) -> None:
        voice = normalize_voice_choice(value)
        if not voice:
            self.setCurrentIndex(-1)
            self.setEditText("")
            return
        for candidate in (voice, (value or "").strip()):
            index = self.findData(candidate)
            if index >= 0:
                self.setCurrentIndex(index)
                return
        self.setCurrentIndex(-1)
        self.setEditText(voice)


def _looks_like_edge_voice(value: str) -> bool:
    sample = (value or "").strip()
    return sample.count("-") >= 2 and sample.endswith("Neural")


def _static_piper_voices() -> list[TtsVoice]:
    voices: list[TtsVoice] = []
    for path in piper_model_candidates(_PROJECT_ROOT):
        stem = path.stem
        locale = _infer_piper_locale(stem)
        country = infer_country_from_locale(locale)
        language = "Vietnamese" if locale.lower().startswith("vi") else locale[:2].upper()
        voices.append(
            TtsVoice(
                provider=PIPER_PREFIX,
                voice=str(path),
                label=f"[Piper local] {country or 'Local'} - {stem}",
                country=country,
                language=language,
                locale=locale,
            )
        )
    return voices


def _static_nghitts_voices() -> list[TtsVoice]:
    adapter = NghiTtsAdapter(enabled=True)
    voices: list[TtsVoice] = []
    installed_names: set[str] = set()
    for item in adapter.list_models():
        name = str(item.get("name") or "")
        model_id = str(item.get("id") or name)
        if not name:
            continue
        installed_names.add(name)
        country = str(item.get("country") or item.get("language") or "Local")
        language = str(item.get("language") or "")
        locale = str(item.get("locale") or "")
        label = f"[NGHI-TTS offline] {country} - {item['name']}"
        if item.get("celebrity"):
            label += " [celebrity]"
        gender = str(item.get("gender") or "")
        voices.append(
            TtsVoice(
                provider=NGHITTS_PREFIX,
                voice=model_id,
                label=label,
                country=country,
                language=language,
                locale=locale,
                gender=gender,
            )
        )
    for item in _NGHITTS_FALLBACK_MODELS:
        name = str(item.get("name") or "")
        if not name or name in installed_names:
            continue
        label = f"[NGHI-TTS offline] Viet Nam - {name} [preset]"
        if item.get("celebrity"):
            label += " [celebrity]"
        voices.append(
            TtsVoice(
                provider=NGHITTS_PREFIX,
                voice=name,
                label=label,
                country="Vietnam",
                language="Vietnamese",
                locale="vi-VN",
                gender=str(item.get("gender") or ""),
            )
        )
    return voices


def _system_voice_objects() -> list[TtsVoice]:
    try:
        import pyttsx3
    except ImportError:
        return []

    voices: list[TtsVoice] = []
    seen: set[str] = set()
    try:
        engine = pyttsx3.init()
    except Exception:
        return []
    try:
        for voice in engine.getProperty("voices") or []:
            voice_id = str(getattr(voice, "id", "") or "").strip()
            if not voice_id or voice_id in seen:
                continue
            seen.add(voice_id)
            name = str(getattr(voice, "name", "") or voice_id).strip()
            languages = getattr(voice, "languages", []) or []
            locale = ""
            if languages:
                raw_language = languages[0]
                if isinstance(raw_language, bytes):
                    raw_language = raw_language.decode("utf-8", errors="ignore")
                locale = str(raw_language).replace("\x05", "").strip()
            country = infer_country_from_locale(locale)
            voices.append(
                TtsVoice(
                    provider=SYSTEM_PREFIX,
                    voice=voice_id,
                    label=f"[System local] {country or 'System'} - {name}",
                    country=country,
                    language=locale[:2].upper(),
                    locale=locale,
                )
            )
    except Exception:
        return []
    finally:
        with contextlib.suppress(Exception):
            engine.stop()
    return voices


def _infer_piper_locale(stem: str) -> str:
    lowered = stem.lower().replace("-", "_")
    if lowered.startswith("vi_vn") or lowered.startswith("vi_"):
        return "vi-VN"
    parts = lowered.split("_")
    if len(parts) >= 2 and len(parts[0]) == 2 and len(parts[1]) == 2:
        return f"{parts[0]}-{parts[1].upper()}"
    return parts[0] if parts else ""


def _dedupe_voices(voices: list[TtsVoice]) -> list[TtsVoice]:
    output: list[TtsVoice] = []
    seen: set[str] = set()
    for voice in voices:
        key = voice.choice
        if key in seen:
            continue
        seen.add(key)
        output.append(voice)
    return output
