from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.core.vietnamese_subtitle_rewriter import (
    rewrite_vietnamese_subtitle_document,
    rewrite_vietnamese_subtitle_text,
)


def test_rewrite_known_literal_movie_subtitle_lines():
    assert (
        rewrite_vietnamese_subtitle_text(
            "Vậy trong vũ trụ nào mà tỉ lệ là 50-50?",
            source_text="In what universe is thatừ 50/50",
        )
        == "Ở vũ trụ nào mà tỉ lệ đó là 50-50?"
    )
    assert (
        rewrite_vietnamese_subtitle_text(
            "Mọi người vỗ tay cổ vũ em ấy nào.",
            source_text="Everybody just off.",
        )
        == "Mọi người, cổ vũ em ấy nào."
    )


def _u(hex_text: str) -> str:
    return bytes.fromhex(hex_text).decode("utf-8")


def test_rewrite_contextual_chinese_drama_lines():
    assert rewrite_vietnamese_subtitle_text(
        _u(
            "53617520c491c3b3206368c3ba6e672074c3b46920c49169206cc3a06d2074c3ac6e682076e1bb9b6920c3b46e6720476573616e672e"
        ),
        source_text=_u("e982a3e68891e4bbace58ebbe689bee6a0bce6a191e58588e7949fe5819ae68385e4ba86e5989be38082"),
    ) == _u(
        "56e1baad79206368c3ba6e6720746120c491692074c3ac6d20c3b46e6720476573616e67206e68e1bb9d206769c3ba702063687579e1bb876e206ec3a07920c491692e"
    )
    assert rewrite_vietnamese_subtitle_text(
        _u(
            "4769c3a0792063e1bba7612074c3b469206cc3a06d2062e1baa96e206368c3a26e2074c3b4692c2074c3b469206b68c3b46e67207468e1bb8320c49169207175c3a1206e6869e1bb81752e"
        ),
        source_text=_u("e99e8be5ad90e68ab9e8849a2ce8b5b0e4b88de4ba86e5a4aae5a49ae8b7afe38082"),
    ) == _u("4769c3a0792063e1bb8d206368c3a26e2c2074c3b469206b68c3b46e6720c4916920786120c491c6b0e1bba3632e")
    assert rewrite_vietnamese_subtitle_text(
        _u("4368e1bb892063c3b3206769c3a1206ec4836d206e68c3a26e2064c3a26e2074e1bb87206de1bb9974206d69e1babf6e67"),
        source_text=_u("e58faae99c80e8a681e4ba94e59d97e992b1e4b880e5bca0"),
    ) == _u("4368e1bb8920352074e1bb87206de1bb99742074e1baa56d2e")
    assert rewrite_vietnamese_subtitle_text(
        _u(
            "c490e1bbab6e67207175c3aa6e2062e1baa16e20c491616e67206cc3a06d2067c3ac2074726f6e672063687579e1babf6e20c49169206ec3a0792e"
        ),
        source_text=_u("e588abe5bf98e8aeb0e4bda0e8bf99e4b880e8b69fe698afe69da5e5b9b2e4bb80e4b988e79a84"),
    ) == _u("c490e1bbab6e67207175c3aa6e206de1bba56320c491c3ad63682063687579e1babf6e206ec3a0792e")


def test_rewrite_document_preserves_timing_and_indexes():
    document = SubtitleDocument(
        [
            SubtitleLine(1, 1000, 2000, "Everybody just off.", "Mọi người vỗ tay cổ vũ em ấy nào."),
            SubtitleLine(2, 2000, 3000, "Okay.", "Được rồi."),
        ],
        language="vi",
    )

    rewritten, count = rewrite_vietnamese_subtitle_document(document)

    assert count == 1
    assert rewritten.lines[0].index == 1
    assert rewritten.lines[0].start_ms == 1000
    assert rewritten.lines[0].translation == "Mọi người, cổ vũ em ấy nào."
    assert rewritten.lines[1].translation == "Được rồi."
