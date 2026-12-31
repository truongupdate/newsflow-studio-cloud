from app.core.vietnamese_subtitle_rewriter import rewrite_vietnamese_subtitle_text


def test_rewrite_pursuit_of_happyness_literal_lines():
    assert (
        rewrite_vietnamese_subtitle_text(
            "Con không làm được gì đó, kể cả bố.",
            source_text="you can't do something, not even me",
        )
        == "Đừng để ai nói rằng con không làm được, kể cả bố."
    )
    assert (
        rewrite_vietnamese_subtitle_text(
            "Và nỗi thất vọng triền miên về thứ máy Galvanade hỏng, về chính tôi.",
            source_text="a constant disappointment in my 10-gallon head",
        )
        == "Và bố lúc nào cũng thấy thất vọng về bản thân."
    )
    assert (
        rewrite_vietnamese_subtitle_text(
            "Con có ước mơ, con phải bảo vệ nó, và làm",
            source_text="you got a dream, you gotta protect it",
        )
        == "Nếu con có ước mơ, con phải bảo vệ nó."
    )
