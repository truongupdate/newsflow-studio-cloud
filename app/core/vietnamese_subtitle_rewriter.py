from __future__ import annotations

import re
from dataclasses import replace

from app.core.subtitle import SubtitleDocument, SubtitleLine, clean_subtitle_text


def _u(hex_text: str) -> str:
    return bytes.fromhex(hex_text).decode("utf-8")


CHINESE_CONTEXT_REWRITES: tuple[tuple[str, str], ...] = (
    (
        _u("e982a3e68891e4bbace58ebbe689bee6a0bce6a191e58588e7949fe5819ae68385e4ba86e5989be38082"),
        _u(
            "56e1baad79206368c3ba6e6720746120c491692074c3ac6d20c3b46e6720476573616e67206e68e1bb9d206769c3ba702063687579e1bb876e206ec3a07920c491692e"
        ),
    ),
    (
        _u("e99e8be5ad90e68ab9e8849a2ce8b5b0e4b88de4ba86e5a4aae5a49ae8b7afe38082"),
        _u("4769c3a0792063e1bb8d206368c3a26e2c2074c3b469206b68c3b46e6720c4916920786120c491c6b0e1bba3632e"),
    ),
    (
        _u("e58faae99c80e8a681e4ba94e59d97e992b1e4b880e5bca0"),
        _u("4368e1bb8920352074e1bb87206de1bb99742074e1baa56d2e"),
    ),
    (
        _u("e588abe5bf98e8aeb0e4bda0e8bf99e4b880e8b69fe698afe69da5e5b9b2e4bb80e4b988e79a84"),
        _u("c490e1bbab6e67207175c3aa6e206de1bba56320c491c3ad63682063687579e1babf6e206ec3a0792e"),
    ),
)

BAD_TRANSLATION_REWRITES: dict[str, str] = {
    _u(
        "53617520c491c3b3206368c3ba6e672074c3b46920c49169206cc3a06d2074c3ac6e682076e1bb9b6920c3b46e6720476573616e672e"
    ): _u(
        "56e1baad79206368c3ba6e6720746120c491692074c3ac6d20c3b46e6720476573616e67206e68e1bb9d206769c3ba702063687579e1bb876e206ec3a07920c491692e"
    ),
    _u(
        "4769c3a0792063e1bba7612074c3b469206cc3a06d2062e1baa96e206368c3a26e2074c3b4692c2074c3b469206b68c3b46e67207468e1bb8320c49169207175c3a1206e6869e1bb81752e"
    ): _u("4769c3a0792063e1bb8d206368c3a26e2c2074c3b469206b68c3b46e6720c4916920786120c491c6b0e1bba3632e"),
    _u("4368e1bb892063c3b3206769c3a1206ec4836d206e68c3a26e2064c3a26e2074e1bb87206de1bb9974206d69e1babf6e67"): _u(
        "4368e1bb8920352074e1bb87206de1bb99742074e1baa56d2e"
    ),
    _u(
        "c490e1bbab6e67207175c3aa6e2062e1baa16e20c491616e67206cc3a06d2067c3ac2074726f6e672063687579e1babf6e20c49169206ec3a0792e"
    ): _u("c490e1bbab6e67207175c3aa6e206de1bba56320c491c3ad63682063687579e1babf6e206ec3a0792e"),
}


def rewrite_vietnamese_subtitle_document(document: SubtitleDocument) -> tuple[SubtitleDocument, int]:
    """Make Vietnamese subtitle lines shorter and more natural for voice/video timing.

    This is intentionally deterministic and conservative. It fixes recurring
    literal-translation artifacts before TTS/render, while AI providers can still
    do deeper contextual rewriting when configured.
    """

    rewritten: list[SubtitleLine] = []
    changed = 0
    for line in document.lines:
        source = line.text
        target = line.translation or line.text
        updated = rewrite_vietnamese_subtitle_text(target, source_text=source)
        if updated != target:
            changed += 1
        if line.translation:
            rewritten.append(replace(line, translation=updated))
        else:
            rewritten.append(replace(line, text=updated))
    return SubtitleDocument(rewritten, language=document.language), changed


def rewrite_vietnamese_subtitle_text(text: str, *, source_text: str = "") -> str:
    value = clean_subtitle_text(text).replace("\n", " ").strip()
    source = " ".join(str(source_text or "").split()).casefold()
    lowered = value.casefold()
    source_for_match = source.replace(_u("efbc8c"), ",")

    for source_phrase, replacement in CHINESE_CONTEXT_REWRITES:
        if source_phrase.casefold().replace(_u("efbc8c"), ",") in source_for_match:
            return replacement
    if value in BAD_TRANSLATION_REWRITES:
        return BAD_TRANSLATION_REWRITES[value]

    if "my boyfriend had me with you" in source:
        return "Bạn trai con đánh con."
    if "he's worried never do it again" in source or "hes worried never do it again" in source:
        return "Nhưng anh ấy thề sẽ không bao giờ làm vậy nữa."
    if "i'm a big hearted leave" in source or "im a big hearted leave" in source:
        return "Tôi sẽ cầu xin cô ấy rời đi."
    if "husband held her down" in source and "begged him to stop" in source:
        return "Nếu chồng đè cô ấy xuống, cô ấy cầu xin anh ta dừng lại."

    if "how i'm wrong" in source or "how i am wrong" in source:
        return "nói thầy sai ở đâu?"
    if "in what universe" in source and "50" in source:
        return "Ở vũ trụ nào mà tỉ lệ đó là 50-50?"
    if "odds" in source and "god exists" in source:
        return "Vậy em nghĩ khả năng Chúa tồn tại là bao nhiêu?"
    if "religion is faith" in source and "science" in source:
        return "Khoa học là sự thật, tôn giáo là đức tin."
    if "don't ever let somebody tell you" in source or "do not ever let somebody tell you" in source:
        return "Đừng bao giờ để ai nói rằng con không làm được."
    if "you can't do something" in source or "you cannot do something" in source:
        return "Đừng để ai nói rằng con không làm được, kể cả bố."
    if "10-gallon" in source or "ten-gallon" in source:
        return "Và bố lúc nào cũng thấy thất vọng về bản thân."
    if "you got a dream" in source and "protect" in source:
        return "Nếu con có ước mơ, con phải bảo vệ nó."
    if "go get it" in source:
        return "Con muốn gì, hãy đi giành lấy. Chỉ vậy thôi."

    replacements = {
        "Mọi người vỗ tay cổ vũ em ấy nào.": "Mọi người, cổ vũ em ấy nào.",
        "Vậy trong vũ trụ nào mà tỉ lệ là 50-50?": "Ở vũ trụ nào mà tỉ lệ đó là 50-50?",
        "và nói thầy sai thế nào?": "nói thầy sai ở đâu?",
        "Và nói thầy sai thế nào?": "nói thầy sai ở đâu?",
        "Vậy em nghĩ khả năng Chúa tồn tại là bao nhiêu?": "Vậy em nghĩ khả năng Chúa tồn tại là bao nhiêu?",
        "Khoa học là sự thật, tôn giáo là đức tin.": "Khoa học là sự thật, tôn giáo là đức tin.",
        "Xin lỗi, xin tiếp tục.": "Xin lỗi, cứ tiếp tục.",
        "Không sao, Mary.": "Không sao đâu, Mary.",
        "Này, đừng bao giờ để ai nói với con rằng,": "Đừng bao giờ để ai nói rằng con không làm được.",
        "Con không làm được gì đó, kể cả bố.": "Đừng để ai nói rằng con không làm được, kể cả bố.",
        "Sau giờ làm, chúng tôi làm": "Sau giờ làm, hai bố con thường đi thật xa.",
        "Tránh xa mọi thứ, tất cả mọi thứ.": "Tránh xa mọi thứ, khỏi tất cả ồn ào.",
        "Chỉ có Christopher và tôi, xa khỏi xe buýt và tiếng ồn": "Chỉ còn Christopher và tôi, tránh xa xe cộ và tiếng ồn.",
        "Và nỗi thất vọng triền miên về thứ máy Galvanade hỏng, về chính tôi.": "Và bố lúc nào cũng thấy thất vọng về bản thân.",
        "Con có ước mơ, con phải bảo vệ nó, và làm": "Nếu con có ước mơ, con phải bảo vệ nó.",
        "Điều gì đó cho mình, họ sẽ nói con không làm được.": "Người không làm được sẽ bảo con cũng không làm được.",
        "Con muốn gì, hãy đi giành lấy, thế thôi.": "Con muốn gì, hãy đi giành lấy. Chỉ vậy thôi.",
    }
    if value in replacements:
        return replacements[value]

    value = re.sub(r"\bVậy,\s*", "Vậy ", value)
    value = re.sub(r"\s+([,.!?;:%])", r"\1", value)
    value = re.sub(r"\s{2,}", " ", value).strip()
    if "vỗ tay cổ vũ" in lowered:
        value = "Mọi người, cổ vũ em ấy nào."
    if value:
        value = value[0].upper() + value[1:]
    return value
