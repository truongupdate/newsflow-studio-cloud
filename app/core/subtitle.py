from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from textwrap import wrap

ASS_REFERENCE_PORTRAIT_WIDTH = 1080
ASS_REFERENCE_LANDSCAPE_WIDTH = 1920
DEFAULT_MIN_SUBTITLE_DURATION_MS = 500
DEFAULT_MAX_SUBTITLE_DURATION_MS = 7000
DEFAULT_SUBTITLE_GAP_MS = 20


@dataclass(slots=True)
class SubtitleLine:
    index: int
    start_ms: int
    end_ms: int
    text: str
    translation: str = ""

    def display_text(self, use_translation: bool = False) -> str:
        return self.translation if use_translation and self.translation else self.text


class SubtitleDocument:
    def __init__(self, lines: list[SubtitleLine] | None = None, language: str = "und"):
        self.lines = lines or []
        self.language = language

    def to_dict(self) -> dict:
        return {"language": self.language, "lines": [asdict(line) for line in self.lines]}

    @classmethod
    def from_dict(cls, data: dict) -> SubtitleDocument:
        return cls(
            [SubtitleLine(**line) for line in data.get("lines", [])],
            language=data.get("language", "und"),
        )


@dataclass(slots=True)
class SubtitleStyle:
    name: str = "Custom"
    font_name: str = "Arial"
    font_size: int = 44
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    outline_width: float = 3.0
    shadow: float = 1.0
    background_box: bool = False
    background_opacity: int = 70
    background_color: str = "#000000"
    position: str = "bottom"
    margin_vertical: int = 76
    custom_x: int = 0
    custom_y: int = 0
    max_chars_per_line: int = 42
    max_lines: int = 2
    center_align: bool = True
    bold: bool = False

    def normalized(self) -> SubtitleStyle:
        data = asdict(self)
        data["font_name"] = str(self.font_name or "Arial").strip() or "Arial"
        data["font_size"] = max(8, min(180, int(self.font_size or 44)))
        data["primary_color"] = normalize_hex_color(self.primary_color, "#FFFFFF")
        data["outline_color"] = normalize_hex_color(self.outline_color, "#000000")
        data["outline_width"] = max(0.0, min(20.0, float(self.outline_width or 0.0)))
        data["shadow"] = max(0.0, min(20.0, float(self.shadow or 0.0)))
        data["background_box"] = bool(self.background_box)
        data["background_opacity"] = max(0, min(100, int(self.background_opacity or 0)))
        data["background_color"] = normalize_hex_color(self.background_color, "#000000")
        data["position"] = self.position if self.position in {"top", "center", "bottom", "custom"} else "bottom"
        data["margin_vertical"] = max(0, min(1000, int(self.margin_vertical or 0)))
        data["custom_x"] = max(0, min(10000, int(self.custom_x or 0)))
        data["custom_y"] = max(0, min(10000, int(self.custom_y or 0)))
        data["max_chars_per_line"] = max(12, min(120, int(self.max_chars_per_line or 42)))
        data["max_lines"] = 1 if int(self.max_lines or 2) <= 1 else 2
        data["center_align"] = bool(self.center_align)
        data["bold"] = bool(self.bold)
        return SubtitleStyle(**data)

    def to_dict(self) -> dict:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict | None) -> SubtitleStyle:
        if not data:
            return cls()
        known = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        return cls(**known).normalized()


SUBTITLE_STYLE_PRESETS: dict[str, SubtitleStyle] = {
    "Reels White Box": SubtitleStyle(
        name="Reels White Box",
        font_name="Arial",
        font_size=68,
        primary_color="#000000",
        outline_color="#FFFFFF",
        outline_width=8.0,
        shadow=0.0,
        background_box=True,
        background_opacity=100,
        background_color="#FFFFFF",
        position="bottom",
        margin_vertical=210,
        max_chars_per_line=30,
        max_lines=2,
        bold=True,
    ),
    "TikTok Bold": SubtitleStyle(
        name="TikTok Bold",
        font_name="Arial",
        font_size=62,
        primary_color="#FFFFFF",
        outline_color="#000000",
        outline_width=5.0,
        shadow=1.5,
        background_box=False,
        position="bottom",
        margin_vertical=150,
        max_chars_per_line=28,
        max_lines=2,
        bold=True,
    ),
    "Clean": SubtitleStyle(
        name="Clean",
        font_name="Arial",
        font_size=48,
        primary_color="#FFFFFF",
        outline_color="#101010",
        outline_width=3.0,
        shadow=0.8,
        background_box=False,
        position="bottom",
        margin_vertical=108,
        max_chars_per_line=36,
        max_lines=2,
    ),
    "Anime Recap": SubtitleStyle(
        name="Anime Recap",
        font_name="Arial",
        font_size=50,
        primary_color="#FFF2A8",
        outline_color="#2A1200",
        outline_width=4.0,
        shadow=1.2,
        background_box=True,
        background_opacity=48,
        position="bottom",
        margin_vertical=92,
        max_chars_per_line=40,
        max_lines=2,
        bold=True,
    ),
    "Documentary": SubtitleStyle(
        name="Documentary",
        font_name="Georgia",
        font_size=42,
        primary_color="#F5F2E9",
        outline_color="#151515",
        outline_width=2.2,
        shadow=0.6,
        background_box=True,
        background_opacity=58,
        position="bottom",
        margin_vertical=80,
        max_chars_per_line=48,
        max_lines=2,
    ),
    "YouTube Review": SubtitleStyle(
        name="YouTube Review",
        font_name="Arial",
        font_size=46,
        primary_color="#FFFFFF",
        outline_color="#000000",
        outline_width=3.4,
        shadow=1.0,
        background_box=True,
        background_opacity=42,
        position="bottom",
        margin_vertical=88,
        max_chars_per_line=42,
        max_lines=2,
        bold=True,
    ),
    "Minimal": SubtitleStyle(
        name="Minimal",
        font_name="Arial",
        font_size=38,
        primary_color="#F7F7F7",
        outline_color="#000000",
        outline_width=1.6,
        shadow=0.0,
        background_box=False,
        position="bottom",
        margin_vertical=68,
        max_chars_per_line=52,
        max_lines=2,
    ),
}


class SubtitleProcessor:
    def load(self, path: str, language: str = "und") -> SubtitleDocument:
        suffix = Path(path).suffix.lower()
        if suffix == ".srt":
            return self.load_srt(path, language=language)
        if suffix in {".ass", ".ssa"}:
            return self.load_ass(path, language=language)
        raise ValueError(f"Định dạng phụ đề không hỗ trợ: {suffix or path}")

    def parse_srt(self, text: str, language: str = "und") -> SubtitleDocument:
        blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
        lines: list[SubtitleLine] = []
        for block in blocks:
            raw_lines = [line.strip() for line in block.splitlines() if line.strip()]
            if len(raw_lines) < 2:
                continue
            time_line = raw_lines[1] if "-->" not in raw_lines[0] and len(raw_lines) > 1 else raw_lines[0]
            body = raw_lines[2:] if time_line == raw_lines[1] else raw_lines[1:]
            if "-->" not in time_line:
                continue
            start, end = [part.strip().split(" ")[0] for part in time_line.split("-->", 1)]
            lines.append(
                SubtitleLine(
                    index=len(lines) + 1,
                    start_ms=srt_time_to_ms(start),
                    end_ms=srt_time_to_ms(end),
                    text=clean_subtitle_text("\n".join(body)),
                )
            )
        return SubtitleDocument(lines, language=language)

    def load_srt(self, path: str, language: str = "und") -> SubtitleDocument:
        return self.parse_srt(Path(path).read_text(encoding="utf-8-sig"), language=language)

    def parse_ass(self, text: str, language: str = "und") -> SubtitleDocument:
        lines: list[SubtitleLine] = []
        in_events = False
        format_fields: list[str] = []
        for raw in text.replace("\r\n", "\n").splitlines():
            line = raw.strip()
            if not line:
                continue
            if line.startswith("["):
                in_events = line.lower() == "[events]"
                continue
            if not in_events:
                continue
            if line.lower().startswith("format:"):
                format_fields = [part.strip().lower() for part in line.split(":", 1)[1].split(",")]
                continue
            if not line.lower().startswith("dialogue:"):
                continue
            if not format_fields:
                format_fields = [
                    "layer",
                    "start",
                    "end",
                    "style",
                    "name",
                    "marginl",
                    "marginr",
                    "marginv",
                    "effect",
                    "text",
                ]
            payload = line.split(":", 1)[1].lstrip()
            parts = payload.split(",", max(0, len(format_fields) - 1))
            if len(parts) < len(format_fields):
                continue
            data = {format_fields[index]: parts[index].strip() for index in range(len(format_fields))}
            try:
                start_ms = ass_time_to_ms(data.get("start", "0:00:00.00"))
                end_ms = ass_time_to_ms(data.get("end", "0:00:00.00"))
            except ValueError:
                continue
            body = clean_subtitle_text(data.get("text", ""))
            lines.append(SubtitleLine(len(lines) + 1, start_ms, end_ms, body))
        return SubtitleDocument(lines, language=language)

    def load_ass(self, path: str, language: str = "und") -> SubtitleDocument:
        return self.parse_ass(Path(path).read_text(encoding="utf-8-sig"), language=language)

    def write_srt(self, document: SubtitleDocument, path: str, *, use_translation: bool = False) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        blocks: list[str] = []
        for index, line in enumerate(document.lines, start=1):
            blocks.append(
                "\n".join(
                    [
                        str(index),
                        f"{ms_to_srt_time(line.start_ms)} --> {ms_to_srt_time(line.end_ms)}",
                        clean_subtitle_text(line.display_text(use_translation)).strip() or " ",
                    ]
                )
            )
        Path(path).write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
        return path

    def write_ass(
        self,
        document: SubtitleDocument,
        path: str,
        *,
        use_translation: bool = False,
        font: str = "Arial",
        font_size: int = 44,
        style: SubtitleStyle | None = None,
        video_width: int = 1920,
        video_height: int = 1080,
    ) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        width = max(1, int(video_width or 1920))
        height = max(1, int(video_height or 1080))
        style = fit_subtitle_style_to_canvas(
            style or SubtitleStyle(font_name=font, font_size=font_size),
            width,
            height,
        )
        margin_lr = ass_margin_lr(width, height)
        border_style = 3 if style.background_box else 1
        back_alpha = int(round(255 * (1.0 - (style.background_opacity / 100.0))))
        bold = -1 if style.bold else 0
        lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Default,{_clean_ass_field(style.font_name)},{style.font_size},{ass_color(style.primary_color)},"
            f"&H000000FF,{ass_color(style.outline_color)},{ass_color(style.background_color, back_alpha)},"
            f"{bold},0,0,0,100,100,0,0,{border_style},{style.outline_width:.1f},{style.shadow:.1f},"
            f"{_ass_alignment(style)},{margin_lr},{margin_lr},{style.margin_vertical},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
        for line in document.lines:
            display_text = format_subtitle_text(line.display_text(use_translation), style)
            text = _escape_ass(display_text)
            if style.position == "custom" and style.custom_y > 0:
                x = style.custom_x if style.custom_x > 0 else width // 2
                text = f"{{\\pos({x},{style.custom_y})}}{text}"
            lines.append(
                f"Dialogue: 0,{ms_to_ass_time(line.start_ms)},{ms_to_ass_time(line.end_ms)},Default,,0,0,0,,{text}"
            )
        Path(path).write_text("\n".join(lines), encoding="utf-8-sig")
        return path

    def clean_timing(
        self,
        document: SubtitleDocument,
        *,
        min_duration_ms: int = DEFAULT_MIN_SUBTITLE_DURATION_MS,
        max_duration_ms: int = DEFAULT_MAX_SUBTITLE_DURATION_MS,
        min_gap_ms: int = DEFAULT_SUBTITLE_GAP_MS,
    ) -> SubtitleDocument:
        min_duration_ms = max(120, int(min_duration_ms or DEFAULT_MIN_SUBTITLE_DURATION_MS))
        max_duration_ms = max(min_duration_ms, int(max_duration_ms or DEFAULT_MAX_SUBTITLE_DURATION_MS))
        min_gap_ms = max(0, int(min_gap_ms or 0))
        candidates: list[SubtitleLine] = []
        for line in document.lines:
            text = clean_subtitle_text(line.text)
            translation = clean_subtitle_text(line.translation)
            if not text and not translation:
                continue
            start = max(0, int(line.start_ms or 0))
            end = max(int(line.end_ms or 0), start + min_duration_ms)
            candidates.extend(
                _split_line_by_duration(
                    start,
                    end,
                    text,
                    translation,
                    min_duration_ms=min_duration_ms,
                    max_duration_ms=max_duration_ms,
                )
            )
        candidates.sort(key=lambda item: (item.start_ms, item.end_ms))

        cleaned: list[SubtitleLine] = []
        for line in candidates:
            start = max(0, int(line.start_ms))
            end = max(int(line.end_ms), start + min_duration_ms)
            end = min(end, start + max_duration_ms)
            if cleaned:
                previous = cleaned[-1]
                if start < previous.end_ms + min_gap_ms:
                    shortened_end = start - min_gap_ms
                    if shortened_end >= previous.start_ms + min_duration_ms:
                        previous.end_ms = shortened_end
                    if start < previous.end_ms + min_gap_ms:
                        start = previous.end_ms + min_gap_ms
                end = max(end, start + min_duration_ms)
                end = min(end, start + max_duration_ms)
            cleaned.append(
                SubtitleLine(
                    len(cleaned) + 1,
                    start,
                    end,
                    line.text.strip(),
                    line.translation.strip(),
                )
            )
        return SubtitleDocument(cleaned, language=document.language)

    def split_long_lines(self, document: SubtitleDocument, max_chars: int = 42, max_lines: int = 2) -> SubtitleDocument:
        style = SubtitleStyle(max_chars_per_line=max_chars, max_lines=max_lines)
        lines: list[SubtitleLine] = []
        for line in document.lines:
            split_lines = _split_line_by_readability(line, style)
            for item in split_lines:
                lines.append(SubtitleLine(len(lines) + 1, item.start_ms, item.end_ms, item.text, item.translation))
        return SubtitleDocument(lines, language=document.language)

    def clean_for_export(self, document: SubtitleDocument, *, style: SubtitleStyle | None = None) -> SubtitleDocument:
        style = (style or SubtitleStyle()).normalized()
        timed = self.clean_timing(document)
        return self.split_long_lines(timed, max_chars=style.max_chars_per_line, max_lines=style.max_lines)

    def validate_timing(self, document: SubtitleDocument, duration_seconds: float) -> list[str]:
        warnings: list[str] = []
        if duration_seconds <= 0:
            return warnings
        duration_ms = int(duration_seconds * 1000)
        for line in document.lines:
            if line.start_ms < 0:
                warnings.append(f"Dòng {line.index}: thời điểm bắt đầu âm.")
            if line.end_ms <= line.start_ms:
                warnings.append(f"Dòng {line.index}: thời điểm kết thúc không lớn hơn bắt đầu.")
            if line.end_ms > duration_ms:
                warnings.append(
                    f"Dòng {line.index}: timing {ms_to_srt_time(line.end_ms)} vượt duration video {ms_to_srt_time(duration_ms)}."
                )
        return warnings

    def to_json(self, document: SubtitleDocument, path: str) -> str:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(document.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path


def _split_line_by_duration(
    start_ms: int,
    end_ms: int,
    text: str,
    translation: str,
    *,
    min_duration_ms: int,
    max_duration_ms: int,
) -> list[SubtitleLine]:
    duration = max(end_ms - start_ms, min_duration_ms)
    source_for_split = text or translation
    word_count = max(1, len(source_for_split.split()))
    piece_count = max(1, (duration + max_duration_ms - 1) // max_duration_ms)
    piece_count = min(piece_count, word_count)
    if piece_count <= 1:
        return [SubtitleLine(1, start_ms, max(end_ms, start_ms + min_duration_ms), text, translation)]

    text_chunks = _split_text_evenly(text, piece_count) if text else [""] * piece_count
    translation_chunks = _split_text_evenly(translation, piece_count) if translation else [""] * piece_count
    lines: list[SubtitleLine] = []
    for index in range(piece_count):
        chunk_start = start_ms + round(duration * index / piece_count)
        chunk_end = start_ms + round(duration * (index + 1) / piece_count)
        lines.append(
            SubtitleLine(
                index + 1,
                chunk_start,
                max(chunk_end, chunk_start + min_duration_ms),
                text_chunks[index].strip(),
                translation_chunks[index].strip(),
            )
        )
    return lines


def _split_line_by_readability(line: SubtitleLine, style: SubtitleStyle) -> list[SubtitleLine]:
    style = style.normalized()
    text = clean_subtitle_text(line.text)
    translation = clean_subtitle_text(line.translation)
    display = translation or text
    if not display:
        return [SubtitleLine(line.index, line.start_ms, line.end_ms, text, translation)]
    formatted_display = format_subtitle_text(display, style)
    if len(formatted_display.splitlines()) <= style.max_lines:
        return [
            SubtitleLine(
                line.index,
                line.start_ms,
                line.end_ms,
                format_subtitle_text(text, style) if text else "",
                format_subtitle_text(translation, style) if translation else "",
            )
        ]
    capacity = max(style.max_chars_per_line, style.max_chars_per_line * max(1, style.max_lines))
    piece_count = max(2, (len(display) + capacity - 1) // capacity)
    words = max(1, len(display.split()))
    piece_count = min(piece_count, words)
    text_chunks = _split_text_evenly(text, piece_count) if text else [""] * piece_count
    translation_chunks = _split_text_evenly(translation, piece_count) if translation else [""] * piece_count
    duration = max(1, int(line.end_ms) - int(line.start_ms))
    output: list[SubtitleLine] = []
    for index in range(piece_count):
        chunk_start = int(line.start_ms) + round(duration * index / piece_count)
        chunk_end = int(line.start_ms) + round(duration * (index + 1) / piece_count)
        output.append(
            SubtitleLine(
                line.index,
                chunk_start,
                max(chunk_end, chunk_start + 250),
                format_subtitle_text(text_chunks[index], style) if text_chunks[index] else "",
                format_subtitle_text(translation_chunks[index], style) if translation_chunks[index] else "",
            )
        )
    return output


def _split_text_evenly(text: str, piece_count: int) -> list[str]:
    words = clean_subtitle_text(text).split()
    if not words:
        return [""] * piece_count
    chunks: list[str] = []
    for index in range(piece_count):
        start = round(len(words) * index / piece_count)
        end = round(len(words) * (index + 1) / piece_count)
        chunks.append(" ".join(words[start:end]).strip())
    return chunks


def ms_to_srt_time(ms: int) -> str:
    hours, remainder = divmod(max(ms, 0), 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def srt_time_to_ms(value: str) -> int:
    match = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", value.strip())
    if not match:
        raise ValueError(f"Timestamp SRT không hợp lệ: {value}")
    hours, minutes, seconds, millis = [int(item) for item in match.groups()]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def ass_time_to_ms(value: str) -> int:
    match = re.match(r"(\d+):(\d{1,2}):(\d{1,2})(?:[.](\d{1,2}))?", value.strip())
    if not match:
        raise ValueError(f"Timestamp ASS không hợp lệ: {value}")
    hours, minutes, seconds, centis = match.groups()
    return ((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int((centis or "0").ljust(2, "0")[:2]) * 10


def ms_to_ass_time(ms: int) -> str:
    hours, remainder = divmod(max(ms, 0), 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours}:{minutes:02}:{seconds:02}.{millis // 10:02}"


def clean_subtitle_text(text: str) -> str:
    text = str(text or "")
    text = text.replace("\\N", "\n").replace("\\n", "\n")
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\ufeff", "")
    return "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()


def format_subtitle_text(text: str, style: SubtitleStyle | None = None) -> str:
    style = (style or SubtitleStyle()).normalized()
    text = clean_subtitle_text(text).replace("\n", " ")
    if not text:
        return ""
    if style.max_lines <= 1:
        return " ".join(text.split())
    wrapped = wrap(text, width=style.max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    if len(wrapped) <= style.max_lines:
        return "\n".join(wrapped)
    balanced = _balance_two_lines(text, style.max_chars_per_line)
    if all(len(line) <= style.max_chars_per_line for line in balanced):
        return "\n".join(balanced)
    return "\n".join(wrapped)


def fit_subtitle_style_to_canvas(style: SubtitleStyle, video_width: int, video_height: int) -> SubtitleStyle:
    style = style.normalized()
    width = max(1, int(video_width or 1920))
    height = max(1, int(video_height or 1080))
    reference_width = ASS_REFERENCE_PORTRAIT_WIDTH if height >= width else ASS_REFERENCE_LANDSCAPE_WIDTH
    scale = min(1.0, width / reference_width)
    data = asdict(style)
    scaled_font_size = max(16, int(round(style.font_size * scale)))
    fitted_font_size = min(style.font_size, scaled_font_size)
    if width > height:
        min_readable_font_size = max(28, min(38, int(round(height * 0.05))))
        fitted_font_size = max(fitted_font_size, min(style.font_size, min_readable_font_size))
    data["font_size"] = fitted_font_size
    data["outline_width"] = round(style.outline_width * scale, 1) if style.outline_width > 0 else 0.0
    if style.outline_width > 0:
        data["outline_width"] = max(1.0, data["outline_width"])
    data["shadow"] = round(style.shadow * scale, 1) if style.shadow > 0 else 0.0
    data["margin_vertical"] = max(12, int(round(style.margin_vertical * scale)))
    fitted = SubtitleStyle(**data).normalized()
    safe_chars = max_chars_for_canvas(width, height, fitted)
    fitted.max_chars_per_line = max(12, min(fitted.max_chars_per_line, safe_chars))
    return fitted


def ass_margin_lr(video_width: int, video_height: int) -> int:
    width = max(1, int(video_width or 1920))
    height = max(1, int(video_height or 1080))
    reference_width = ASS_REFERENCE_PORTRAIT_WIDTH if height >= width else ASS_REFERENCE_LANDSCAPE_WIDTH
    scale = min(1.0, width / reference_width)
    return max(18, min(70, int(round(70 * scale))))


def max_chars_for_canvas(video_width: int, video_height: int, style: SubtitleStyle) -> int:
    width = max(1, int(video_width or 1920))
    margin_lr = ass_margin_lr(width, video_height)
    usable_width = max(120, width - margin_lr * 2)
    char_width = max(1.0, style.font_size * (0.62 if style.bold else 0.58))
    return max(12, int(usable_width // char_width))


def normalize_hex_color(value: str, fallback: str = "#FFFFFF") -> str:
    value = str(value or "").strip()
    if not value:
        value = fallback
    if not value.startswith("#"):
        value = f"#{value}"
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.upper()
    return fallback.upper()


def ass_color(hex_color: str, alpha: int = 0) -> str:
    value = normalize_hex_color(hex_color)
    red = value[1:3]
    green = value[3:5]
    blue = value[5:7]
    return f"&H{max(0, min(255, int(alpha))):02X}{blue}{green}{red}"


def preset_style(name: str) -> SubtitleStyle:
    return SUBTITLE_STYLE_PRESETS.get(name, SubtitleStyle(name=name)).normalized()


def _escape_ass(text: str) -> str:
    return text.replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def _balance_two_lines(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if len(words) <= 1:
        return [text]
    best_index = 1
    best_score = 10**9
    for index in range(1, len(words)):
        left = " ".join(words[:index])
        right = " ".join(words[index:])
        overflow = max(0, len(left) - max_chars) + max(0, len(right) - max_chars)
        score = abs(len(left) - len(right)) + overflow * 100
        if score < best_score:
            best_score = score
            best_index = index
    return [" ".join(words[:best_index]), " ".join(words[best_index:])]


def _ass_alignment(style: SubtitleStyle) -> int:
    if style.center_align:
        return {"bottom": 2, "center": 5, "top": 8, "custom": 5}.get(style.position, 2)
    return {"bottom": 1, "center": 4, "top": 7, "custom": 4}.get(style.position, 1)


def _clean_ass_field(value: str) -> str:
    return str(value or "").replace(",", " ").strip() or "Arial"
