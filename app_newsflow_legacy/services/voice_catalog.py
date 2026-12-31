"""Approved local Vietnamese voice model catalog."""

from __future__ import annotations

from pathlib import Path

__all__ = [
    "ALLOWED_VOICE_IDS",
    "DEFAULT_VOICE_ID",
    "filter_allowed_model_paths",
    "filter_allowed_voice_ids",
    "is_allowed_voice_id",
    "safe_voice_id",
]

# User-approved local ONNX voice models. Do not add other model ids here unless
# the operator explicitly approves them.
ALLOWED_VOICE_IDS: tuple[str, ...] = (
    "adam1",
    "banmai",
    "calmwoman3688",
    "chieuthanh",
    "deepman3909",
    "duyoryx3175",
    "lacphi",
    "maiphuong",
    "manhdung",
    "minhquang",
    "mytam2",
    "mytam2794",
    "ngochuyen",
    "ngochuyennew",
    "ngocngan3701",
    "phuongtrang",
    "taian2",
    "taian4",
    "thanhphuong2",
    "thientam",
    "tranthanh3870",
    "vi_VN-vais1000-medium",
    "vietthao3886",
    "yannew",
)

DEFAULT_VOICE_ID = "banmai"
_ALLOWED_SET = set(ALLOWED_VOICE_IDS)


def is_allowed_voice_id(voice_id: object) -> bool:
    """Return whether ``voice_id`` is in the approved catalog."""
    return str(voice_id or "").strip() in _ALLOWED_SET


def safe_voice_id(voice_id: object, *, fallback: str = DEFAULT_VOICE_ID) -> str:
    """Return an approved voice id, falling back when the input is unsafe."""
    candidate = str(voice_id or "").strip()
    if candidate in _ALLOWED_SET:
        return candidate
    return fallback if fallback in _ALLOWED_SET else DEFAULT_VOICE_ID


def filter_allowed_voice_ids(voice_ids: list[str] | tuple[str, ...]) -> list[str]:
    """Return de-duplicated approved voice ids preserving input order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in voice_ids:
        voice_id = str(raw or "").strip()
        if voice_id and voice_id in _ALLOWED_SET and voice_id not in seen:
            result.append(voice_id)
            seen.add(voice_id)
    return result


def filter_allowed_model_paths(paths: list[Path]) -> list[Path]:
    """Return only model paths whose filename stem is approved."""
    return [path for path in paths if is_allowed_voice_id(path.stem)]
