from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.translator import SubtitleTranslator


def _u(hex_text: str) -> str:
    return bytes.fromhex(hex_text).decode("utf-8")


BAD_TRANSLATION = _u(
    "53617520c491c3b3206368c3ba6e672074c3b46920c49169206cc3a06d2074c3ac6e682076e1bb9b6920c3b46e6720476573616e672e"
)
SOURCE_LINE = _u("e982a3e68891e4bbace58ebbe689bee6a0bce6a191e58588e7949fe5819ae68385e4ba86e5989be38082")
FIXED_TRANSLATION = _u(
    "56e1baad79206368c3ba6e6720746120c491692074c3ac6d20c3b46e6720476573616e67206e68e1bb9d206769c3ba702063687579e1bb876e206ec3a07920c491692e"
)


class _SegmentProvider:
    name = "fake_segment"

    def translate_segments(self, payload, **kwargs):
        del kwargs
        return {int(item["index"]): BAD_TRANSLATION for item in payload}


class _FullDocumentProvider:
    name = "fake_full_document"
    force_full_document_translation = True

    def translate_document(self, document, **kwargs):
        return SubtitleDocument(
            [
                SubtitleLine(line.index, line.start_ms, line.end_ms, line.text, BAD_TRANSLATION)
                for line in document.lines
            ],
            language=str(kwargs.get("target_language") or "vi"),
        )


def test_subtitle_translator_rewrites_contextual_chinese_segment_translations():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, SOURCE_LINE)], language="zh")

    translated = SubtitleTranslator(_SegmentProvider(), chunk_size=1).translate(
        document,
        target_language="Vietnamese",
        source_language="Chinese",
    )

    assert translated.lines[0].translation == FIXED_TRANSLATION


def test_subtitle_translator_rewrites_forced_full_document_translations():
    document = SubtitleDocument([SubtitleLine(1, 0, 1200, SOURCE_LINE)], language="zh")

    translated = SubtitleTranslator(_FullDocumentProvider(), chunk_size=1).translate(
        document,
        target_language="Vietnamese",
        source_language="Chinese",
    )

    assert translated.lines[0].translation == FIXED_TRANSLATION
