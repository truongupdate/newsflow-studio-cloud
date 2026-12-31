from __future__ import annotations

from app.providers.translation_base import (
    CachedTranslationMixin,
    ProgressCallback,
    TranslationProgress,
    TranslationProvider,
    detect_language_from_text,
    emit_progress,
    normalize_language_code,
)


class ArgosTranslationProvider(CachedTranslationMixin, TranslationProvider):
    name = "argos"

    def __init__(self, *, enable_cache: bool = True):
        super().__init__(enable_cache=enable_cache)

    def validate_config(self) -> bool:
        try:
            import argostranslate.translate  # noqa: F401
        except ImportError:
            return False
        return True

    def supported_languages(self) -> list[str]:
        try:
            import argostranslate.translate as argos_translate
        except ImportError:
            return []
        return sorted({language.code for language in argos_translate.get_installed_languages()})

    def _translate_uncached_texts(
        self,
        texts: list[str],
        source_lang: str,
        target_lang: str,
        progress_callback: ProgressCallback | None = None,
    ) -> list[str]:
        try:
            import argostranslate.translate as argos_translate
        except ImportError as exc:
            raise RuntimeError("Chua cai Argos Translate. Cai them: pip install argostranslate") from exc

        source_code = normalize_language_code(source_lang)
        target_code = normalize_language_code(target_lang)
        if not source_code or source_code == "auto":
            source_code = detect_language_from_text(" ".join(texts[:8]))
        translation = _find_translation(argos_translate.get_installed_languages(), source_code, target_code)
        if translation is None:
            raise RuntimeError(
                f"Argos chua co language package {source_code}->{target_code}. "
                "Cai package trong Argos package manager roi thu lai."
            )

        output: list[str] = []
        for text in texts:
            output.append(translation.translate(str(text or "")).strip() or str(text or ""))
            emit_progress(
                progress_callback,
                TranslationProgress(engine=self.name, done=len(output), total=len(texts), message="argos"),
            )
        return output


def _find_translation(languages, source_code: str, target_code: str):
    source = next((language for language in languages if language.code == source_code), None)
    target = next((language for language in languages if language.code == target_code), None)
    if source is None or target is None:
        return None
    try:
        return source.get_translation(target)
    except Exception:
        return None
