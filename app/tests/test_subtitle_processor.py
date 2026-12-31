from app.core.subtitle import (
    SubtitleDocument,
    SubtitleLine,
    SubtitleProcessor,
    SubtitleStyle,
    ass_margin_lr,
    fit_subtitle_style_to_canvas,
    format_subtitle_text,
)


def test_write_ass_scales_style_for_narrow_portrait_canvas(tmp_path):
    processor = SubtitleProcessor()
    style = SubtitleStyle(font_size=44, margin_vertical=76, max_chars_per_line=42, max_lines=2)
    document = SubtitleDocument(
        [
            SubtitleLine(
                1,
                0,
                2000,
                "Bạn hãy nói cho tôi biết, bạn sử dụng công nghệ thường xuyên như thế nào?",
            )
        ]
    )
    output = tmp_path / "portrait.ass"

    processor.write_ass(document, str(output), style=style, video_width=576, video_height=1024)

    ass_text = output.read_text(encoding="utf-8-sig")
    fitted = fit_subtitle_style_to_canvas(style, 576, 1024)
    margin_lr = ass_margin_lr(576, 1024)
    dialogue = next(line for line in ass_text.splitlines() if line.startswith("Dialogue:"))
    payload = dialogue.rsplit(",,", 1)[1].replace(r"\N", "\n")

    assert "WrapStyle: 0" in ass_text
    assert f"Style: Default,Arial,{fitted.font_size}" in ass_text
    assert f",2,{margin_lr},{margin_lr},{fitted.margin_vertical},1" in ass_text
    assert fitted.font_size < style.font_size
    assert all(len(line) <= fitted.max_chars_per_line for line in payload.splitlines())


def test_fit_subtitle_style_keeps_landscape_720p_readable():
    style = SubtitleStyle(font_size=44, margin_vertical=76, max_chars_per_line=42, max_lines=2)

    fitted = fit_subtitle_style_to_canvas(style, 1280, 720)

    assert fitted.font_size >= 36
    assert fitted.font_size <= style.font_size


def test_format_subtitle_text_prefers_fit_over_strict_two_line_limit():
    style = SubtitleStyle(max_chars_per_line=18, max_lines=2)
    text = "Một câu phụ đề khá dài cần được bẻ dòng để không tràn khỏi khung video dọc"

    formatted = format_subtitle_text(text, style)
    lines = formatted.splitlines()

    assert len(lines) > 2
    assert all(len(line) <= style.max_chars_per_line for line in lines)


def test_clean_timing_sorts_splits_and_removes_overlap():
    processor = SubtitleProcessor()
    document = SubtitleDocument(
        [
            SubtitleLine(2, 900, 1100, "short subtitle"),
            SubtitleLine(
                1,
                0,
                5200,
                "this is a long subtitle segment that should be split into smaller readable chunks",
            ),
            SubtitleLine(3, 1000, 1300, "overlap fixed"),
            SubtitleLine(4, 6000, 6200, "tiny line"),
        ],
        language="en",
    )

    cleaned = processor.clean_timing(document, min_duration_ms=500, max_duration_ms=2000, min_gap_ms=20)
    formatted = processor.split_long_lines(cleaned, max_chars=22)

    assert len(formatted.lines) > len(document.lines)
    assert [line.index for line in formatted.lines] == list(range(1, len(formatted.lines) + 1))
    for previous, current in zip(formatted.lines, formatted.lines[1:], strict=False):
        assert current.start_ms >= previous.end_ms + 20
    for line in formatted.lines:
        assert 500 <= line.end_ms - line.start_ms <= 2000
        assert all(len(part) <= 22 for part in line.text.splitlines())
