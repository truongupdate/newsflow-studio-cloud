from __future__ import annotations

from PySide6.QtWidgets import QComboBox

# Danh sách rút gọn các engine "chất lượng cao / nhiều ngữ cảnh" để hiển thị nổi
# bật (ví dụ dropdown khuyến nghị). Các engine local ngữ cảnh thấp bị ẩn khỏi đây.
TRANSLATION_ENGINE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Auto Quality API (khuyen nghi)", "auto"),
    ("NineRouter auto model", "ninerouter"),
    ("9Router Local - dich sat nghia", "ninerouter_local"),
    ("Groq API - sat ngu canh", "groq"),
    ("High Quality API - Gemini/OpenAI", "high_quality_api"),
    ("KRouter / OpenAI-compatible API", "openai_compatible"),
    ("Gemini API", "gemini"),
    ("OpenAI API", "openai"),
)

# Danh sách đầy đủ mọi engine, dùng để đổ vào combo cho phép người dùng chọn cả
# các engine local/offline khi cần. Quản lý engine vẫn hỗ trợ toàn bộ giá trị này.
TRANSLATION_ENGINE_FULL_CHOICES: tuple[tuple[str, str], ...] = (
    *TRANSLATION_ENGINE_CHOICES,
    ("Google Web Translate", "google_web"),
    ("Commercial Local (MADLAD + OPUS)", "commercial_local"),
    ("MADLAD-400 Local", "madlad400"),
    ("OPUS auto -> Vietnamese", "opus_to_vi"),
    ("OPUS English -> Vietnamese", "opus_en_vi"),
    ("NLLB CTranslate2 Local", "nllb_ct2"),
    ("Argos Translate Local", "argos"),
    ("LibreTranslate", "libretranslate"),
)

TRANSLATION_ENGINE_ALIASES: dict[str, str] = {
    "madlad": "madlad400",
    "madlad-400": "madlad400",
    "opus": "opus_to_vi",
    "opus_mt": "opus_to_vi",
    "opus-mt": "opus_to_vi",
    "local_auto_vi": "opus_to_vi",
    "9router": "ninerouter",
    "nine_router": "ninerouter",
    "9router_local": "ninerouter_local",
    "nine_router_local": "ninerouter_local",
    "ninerouter-local": "ninerouter_local",
    "9router-local": "ninerouter_local",
    "local_ninerouter": "ninerouter_local",
    "krouter": "openai_compatible",
    "groq_api": "groq",
    "groq-openai": "groq",
    "groq_openai": "groq",
    "openai-compatible": "openai_compatible",
    "openai_compatible_api": "openai_compatible",
}


def populate_translation_engine_combo(combo: QComboBox, current_value: str = "") -> None:
    combo.clear()
    combo.setMaxVisibleItems(max(combo.maxVisibleItems(), min(len(TRANSLATION_ENGINE_FULL_CHOICES), 18)))
    for label, value in TRANSLATION_ENGINE_FULL_CHOICES:
        combo.addItem(label, value)
    set_translation_engine_combo(combo, current_value)


def set_translation_engine_combo(combo: QComboBox, value: str) -> None:
    normalized = (value or "auto").strip().lower()
    normalized = TRANSLATION_ENGINE_ALIASES.get(normalized, normalized)
    index = combo.findData(normalized)
    if index >= 0:
        combo.setCurrentIndex(index)
