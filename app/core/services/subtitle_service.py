from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path
from textwrap import wrap
from typing import Any

from app.core.models.errors import ValidationError
from app.core.models.render import RenderConfig
from app.core.models.subtitle import SubtitleSegment, SubtitleTrack

logger = logging.getLogger(__name__)

DEFAULT_MIN_SUBTITLE_DURATION_MS = 500
DEFAULT_MAX_SUBTITLE_DURATION_MS = 7000
DEFAULT_SUBTITLE_GAP_MS = 20
DEFAULT_MAX_SUBTITLE_CHARS = 42
DEFAULT_MAX_SUBTITLE_LINES = 2


def ms_to_srt_time(ms: int) -> str:
    hours, remainder = divmod(max(ms, 0), 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{millis:03}"


def ms_to_vtt_time(ms: int) -> str:
    return ms_to_srt_time(ms).replace(",", ".")


def ms_to_ass_time(ms: int) -> str:
    hours, remainder = divmod(max(ms, 0), 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    centiseconds = millis // 10
    return f"{hours}:{minutes:02}:{seconds:02}.{centiseconds:02}"


def srt_time_to_ms(value: str) -> int:
    match = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", value.strip())
    if not match:
        raise ValidationError(f"Mốc thời gian phụ đề không hợp lệ: {value}")
    hours, minutes, seconds, millis = [int(item) for item in match.groups()]
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def vtt_time_to_ms(value: str) -> int:
    return srt_time_to_ms(value.replace(".", ","))


class SubtitleService:
    def normalize_after_stt(
        self,
        track: SubtitleTrack,
        *,
        min_duration_ms: int = DEFAULT_MIN_SUBTITLE_DURATION_MS,
        max_duration_ms: int = DEFAULT_MAX_SUBTITLE_DURATION_MS,
        min_gap_ms: int = DEFAULT_SUBTITLE_GAP_MS,
        max_chars_per_line: int = DEFAULT_MAX_SUBTITLE_CHARS,
        max_lines: int = DEFAULT_MAX_SUBTITLE_LINES,
    ) -> SubtitleTrack:
        min_duration_ms = max(120, int(min_duration_ms or DEFAULT_MIN_SUBTITLE_DURATION_MS))
        max_duration_ms = max(min_duration_ms, int(max_duration_ms or DEFAULT_MAX_SUBTITLE_DURATION_MS))
        min_gap_ms = max(0, int(min_gap_ms or 0))
        max_chars_per_line = max(12, int(max_chars_per_line or DEFAULT_MAX_SUBTITLE_CHARS))
        max_lines = max(1, int(max_lines or DEFAULT_MAX_SUBTITLE_LINES))

        candidates: list[SubtitleSegment] = []
        for segment in track.sorted_segments():
            text = _clean_subtitle_text(segment.text)
            translation = _clean_subtitle_text(segment.translation)
            if not text and not translation:
                continue
            start = max(0, int(segment.start_ms or 0))
            end = max(int(segment.end_ms or 0), start + min_duration_ms)
            candidates.extend(
                _split_segment_by_duration(
                    start,
                    end,
                    text,
                    translation,
                    min_duration_ms=min_duration_ms,
                    max_duration_ms=max_duration_ms,
                )
            )
        candidates.sort(key=lambda item: (item.start_ms, item.end_ms))

        normalized: list[SubtitleSegment] = []
        for segment in candidates:
            start = max(0, int(segment.start_ms))
            end = max(int(segment.end_ms), start + min_duration_ms)
            end = min(end, start + max_duration_ms)
            if normalized:
                previous = normalized[-1]
                if start < previous.end_ms + min_gap_ms:
                    shortened_end = start - min_gap_ms
                    if shortened_end >= previous.start_ms + min_duration_ms:
                        previous.end_ms = shortened_end
                    if start < previous.end_ms + min_gap_ms:
                        start = previous.end_ms + min_gap_ms
                end = max(end, start + min_duration_ms)
                end = min(end, start + max_duration_ms)
            normalized.append(
                SubtitleSegment(
                    start,
                    end,
                    _format_subtitle_text(segment.text, max_chars_per_line=max_chars_per_line, max_lines=max_lines),
                    _format_subtitle_text(
                        segment.translation,
                        max_chars_per_line=max_chars_per_line,
                        max_lines=max_lines,
                    ),
                )
            )
        return SubtitleTrack(language=track.language, name=track.name, segments=normalized, style=dict(track.style))

    def shift_track(self, track: SubtitleTrack, delta_ms: int) -> SubtitleTrack:
        return SubtitleTrack(
            language=track.language,
            name=track.name,
            style=dict(track.style),
            segments=[
                SubtitleSegment(
                    start_ms=max(0, segment.start_ms + delta_ms),
                    end_ms=max(0, segment.end_ms + delta_ms),
                    text=segment.text,
                    translation=segment.translation,
                )
                for segment in track.segments
            ],
        )

    def split_segment(self, track: SubtitleTrack, index: int, split_ms: int) -> SubtitleTrack:
        if index < 0 or index >= len(track.segments):
            raise ValidationError("Chỉ số dòng phụ đề nằm ngoài phạm vi")
        segment = track.segments[index]
        if split_ms <= segment.start_ms or split_ms >= segment.end_ms:
            raise ValidationError("Điểm tách phải nằm bên trong dòng phụ đề")
        first = SubtitleSegment(segment.start_ms, split_ms, segment.text, segment.translation)
        second = SubtitleSegment(split_ms, segment.end_ms, "", "")
        new_segments = [*track.segments[:index], first, second, *track.segments[index + 1 :]]
        return SubtitleTrack(language=track.language, name=track.name, segments=new_segments, style=dict(track.style))

    def merge_segments(self, track: SubtitleTrack, first_index: int) -> SubtitleTrack:
        if first_index < 0 or first_index + 1 >= len(track.segments):
            raise ValidationError("Cần hai dòng phụ đề liền nhau để gộp")
        first = track.segments[first_index]
        second = track.segments[first_index + 1]
        merged = SubtitleSegment(
            start_ms=first.start_ms,
            end_ms=max(first.end_ms, second.end_ms),
            text="\n".join(filter(None, [first.text, second.text])),
            translation="\n".join(filter(None, [first.translation, second.translation])),
        )
        new_segments = [*track.segments[:first_index], merged, *track.segments[first_index + 2 :]]
        return SubtitleTrack(language=track.language, name=track.name, segments=new_segments, style=dict(track.style))

    def import_file(self, path: str, language: str = "und", name: str = "Đã nhập") -> SubtitleTrack:
        suffix = Path(path).suffix.lower()
        if suffix == ".srt":
            return self.import_srt(path, language=language, name=name)
        if suffix == ".vtt":
            return self.import_vtt(path, language=language, name=name)
        if suffix == ".json":
            return self.import_json(path, language=language, name=name)
        if suffix == ".ass":
            return self.import_with_pysubs2(path, language=language, name=name)
        raise ValidationError("Định dạng phụ đề hỗ trợ: .srt, .vtt, .json, .ass")

    def export_file(self, track: SubtitleTrack, path: str, use_translation: bool = False) -> None:
        suffix = Path(path).suffix.lower()
        if suffix == ".srt":
            self.export_srt(track, path, use_translation=use_translation)
            return
        if suffix == ".vtt":
            self.export_vtt(track, path, use_translation=use_translation)
            return
        if suffix == ".json":
            self.export_bilingual_json(track, path)
            return
        if suffix == ".ass":
            self.export_with_pysubs2(track, path, use_translation=use_translation)
            return
        raise ValidationError("Định dạng phụ đề hỗ trợ: .srt, .vtt, .json, .ass")

    def export_overlay_ass(
        self,
        track: SubtitleTrack,
        path: str,
        *,
        use_translation: bool = True,
        video_width: int = 1920,
        video_height: int = 1080,
        render: RenderConfig | None = None,
    ) -> None:
        track = self.normalize_after_stt(track)
        style = self.resolve_style(video_width, video_height, render=render)
        stats = self.describe_track(track)
        style["count"] = stats["count"]
        style["first_start_ms"] = stats["first_start_ms"]
        style["last_end_ms"] = stats["last_end_ms"]
        width = style["play_res_x"]
        height = style["play_res_y"]
        lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "YCbCr Matrix: TV.709",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "",
            "[V4+ Styles]",
            (
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
                "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
                "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
            ),
            (
                f"Style: SubtitleText,{style['font']},{style['font_size']},&H00FFFFFF,&H000000FF,&H00000000,"
                f"&HFF000000,0,0,0,0,100,100,0,0,1,{style['outline']:.1f},{style['shadow']:.1f},"
                f"{style['alignment']},{style['margin_lr']},{style['margin_lr']},{style['margin_bottom']},1"
            ),
            (
                "Style: SubtitleBand,Arial,1,&H00000000,&H000000FF,&H00000000,&H00000000,"
                "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1"
            ),
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
        for segment in track.sorted_segments():
            text = segment.translation if use_translation and segment.translation else segment.text
            text = self._escape_ass_text(text)
            if not text:
                continue
            start = ms_to_ass_time(segment.start_ms)
            end = ms_to_ass_time(segment.end_ms)
            if style["background_box"]:
                lines.append(f"Dialogue: 0,{start},{end},SubtitleBand,,0,0,0,,{self._band_drawing(style)}")
            override = self._text_override(style)
            payload = f"{override}{text}" if override else text
            lines.append(f"Dialogue: 1,{start},{end},SubtitleText,,0,0,0,,{payload}")

        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("\n".join(lines), encoding="utf-8-sig")
        logger.info(
            "Subtitle ASS đã xuất: file=%s count=%s first=%s last=%s style=%s",
            path,
            style["count"],
            style["first_start_ms"],
            style["last_end_ms"],
            style,
        )

    def import_srt(self, path: str, language: str = "und", name: str = "Đã nhập") -> SubtitleTrack:
        text = self._read_text_file(path)
        blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip())
        segments: list[SubtitleSegment] = []
        for block in blocks:
            lines = [line for line in block.splitlines() if line.strip()]
            if len(lines) < 2:
                continue
            if "-->" in lines[0]:
                time_line = lines[0]
                body = lines[1:]
            else:
                time_line = lines[1]
                body = lines[2:]
            start, end = [part.strip().split(" ")[0] for part in time_line.split("-->", 1)]
            segments.append(SubtitleSegment(srt_time_to_ms(start), srt_time_to_ms(end), "\n".join(body)))
        return SubtitleTrack(language=language, name=name, segments=segments)

    def export_srt(self, track: SubtitleTrack, path: str, use_translation: bool = False) -> None:
        lines: list[str] = []
        export_track = self.normalize_after_stt(track)
        for index, segment in enumerate(export_track.sorted_segments(), start=1):
            text = segment.translation if use_translation and segment.translation else segment.text
            lines.extend(
                [
                    str(index),
                    f"{ms_to_srt_time(segment.start_ms)} --> {ms_to_srt_time(segment.end_ms)}",
                    text.strip() or " ",
                    "",
                ]
            )
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("\n".join(lines), encoding="utf-8")

    def import_vtt(self, path: str, language: str = "und", name: str = "Đã nhập") -> SubtitleTrack:
        text = self._read_text_file(path).replace("\r\n", "\n").strip()
        text = re.sub(r"^WEBVTT.*?(?:\n\n|\Z)", "", text, flags=re.DOTALL).strip()
        blocks = re.split(r"\n\s*\n", text)
        segments: list[SubtitleSegment] = []
        for block in blocks:
            lines = [line for line in block.splitlines() if line.strip()]
            if len(lines) < 2:
                continue
            if "-->" in lines[0]:
                time_line = lines[0]
                body = lines[1:]
            else:
                time_line = lines[1]
                body = lines[2:]
            if "-->" not in time_line:
                continue
            start, end = [part.strip().split(" ")[0] for part in time_line.split("-->", 1)]
            segments.append(SubtitleSegment(vtt_time_to_ms(start), vtt_time_to_ms(end), "\n".join(body)))
        return SubtitleTrack(language=language, name=name, segments=segments)

    def export_vtt(self, track: SubtitleTrack, path: str, use_translation: bool = False) -> None:
        lines = ["WEBVTT", ""]
        export_track = self.normalize_after_stt(track)
        for index, segment in enumerate(export_track.sorted_segments(), start=1):
            text = segment.translation if use_translation and segment.translation else segment.text
            lines.extend(
                [
                    str(index),
                    f"{ms_to_vtt_time(segment.start_ms)} --> {ms_to_vtt_time(segment.end_ms)}",
                    text.strip() or " ",
                    "",
                ]
            )
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("\n".join(lines), encoding="utf-8")

    def import_json(self, path: str, language: str = "und", name: str = "Đã nhập") -> SubtitleTrack:
        import json

        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = data.get("segments") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValidationError("JSON phụ đề cần là mảng segments")
        segments: list[SubtitleSegment] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            start = item.get("start_ms", item.get("start", 0))
            end = item.get("end_ms", item.get("end", 0))
            if isinstance(start, float):
                start = int(start * 1000)
            if isinstance(end, float):
                end = int(end * 1000)
            segments.append(
                SubtitleSegment(
                    int(start or 0),
                    int(end or 0),
                    str(item.get("text") or item.get("source") or ""),
                    str(item.get("translation") or item.get("vi") or ""),
                )
            )
        return SubtitleTrack(
            language=str(data.get("language", language)) if isinstance(data, dict) else language,
            name=name,
            segments=segments,
        )

    def export_bilingual_json(self, track: SubtitleTrack, path: str) -> None:
        import json

        payload = {
            "language": track.language,
            "segments": [
                {
                    "index": index,
                    "start_ms": segment.start_ms,
                    "end_ms": segment.end_ms,
                    "source": segment.text,
                    "translation": segment.translation,
                }
                for index, segment in enumerate(track.sorted_segments(), start=1)
            ],
        }
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def describe_track(self, track: SubtitleTrack) -> dict[str, Any]:
        segments = track.sorted_segments()
        first = segments[0].start_ms if segments else None
        last = segments[-1].end_ms if segments else None
        non_empty = sum(1 for segment in segments if (segment.translation or segment.text).strip())
        return {
            "count": len(segments),
            "first_start_ms": first,
            "last_end_ms": last,
            "non_empty_count": non_empty,
            "style": dict(track.style),
        }

    def build_visibility_expression(
        self,
        track: SubtitleTrack,
        *,
        lead_in_ms: int = 60,
        lead_out_ms: int = 90,
    ) -> str:
        ranges: list[list[float]] = []
        for segment in track.sorted_segments():
            text = (segment.translation or segment.text).strip()
            if not text:
                continue
            start = max(segment.start_ms - lead_in_ms, 0) / 1000
            end = max(segment.end_ms + lead_out_ms, segment.start_ms) / 1000
            if ranges and start <= ranges[-1][1] + 0.08:
                ranges[-1][1] = max(ranges[-1][1], end)
            else:
                ranges.append([start, end])
        return "+".join(f"between(t,{start:.3f},{end:.3f})" for start, end in ranges)

    def resolve_style(
        self, video_width: int, video_height: int, *, render: RenderConfig | None = None
    ) -> dict[str, Any]:
        width = max(int(video_width or 1920), 320)
        height = max(int(video_height or 1080), 240)
        reference_span = min(width, height)
        font_size = (
            int(render.subtitle_font_size)
            if render and int(render.subtitle_font_size or 0) > 0
            else max(
                24,
                min(54, round(reference_span * 0.05)),
            )
        )
        margin_bottom = (
            int(render.subtitle_margin_bottom)
            if render and int(render.subtitle_margin_bottom or 0) > 0
            else max(28, round(height * 0.08))
        )
        position_mode = render.subtitle_position_mode if render else "bottom"
        if position_mode == "center-bottom":
            margin_bottom = max(margin_bottom, round(height * 0.14))
        outline = (
            float(render.subtitle_outline)
            if render and float(render.subtitle_outline or 0) > 0
            else max(2.6, round(font_size * 0.085, 1))
        )
        shadow = (
            float(render.subtitle_shadow)
            if render and float(render.subtitle_shadow or 0) > 0
            else max(0.9, round(font_size * 0.03, 1))
        )
        margin_lr = max(20, min(70, round(width * 0.06)))
        box_height = max(round(font_size * 2.15), round(height * 0.10))
        box_height = min(box_height, max(round(height * 0.13), round(font_size * 2.2)))
        max_box_width = max(1, width - margin_lr * 2)
        preferred_box_width = max(round(font_size * 12), round(width * 0.72))
        box_width = min(max_box_width, preferred_box_width)
        box_x = max(0, (width - box_width) // 2)
        box_y = max(0, height - margin_bottom - box_height - round(font_size * 0.15))
        box_opacity = int(render.subtitle_box_opacity) if render else 96
        if box_opacity < 40 or box_opacity > 120:
            box_opacity = 88
        style = {
            "play_res_x": width,
            "play_res_y": height,
            "font": (render.subtitle_font if render and render.subtitle_font else "Arial"),
            "font_size": font_size,
            "outline": outline,
            "shadow": shadow,
            "margin_bottom": margin_bottom,
            "margin_lr": margin_lr,
            "position_mode": position_mode,
            "custom_y": int(render.subtitle_custom_y) if render and render.subtitle_custom_y is not None else None,
            "alignment": 2,
            "background_box": bool(render.subtitle_background_box) if render else True,
            "box_opacity": box_opacity,
            "box_rgb": (20, 26, 34),
            "box_blur": 5.0,
            "box_x": box_x,
            "box_width": box_width,
            "box_y": box_y,
            "box_height": box_height,
            "count": 0,
            "first_start_ms": None,
            "last_end_ms": None,
        }
        if position_mode == "custom" and style["custom_y"] is not None:
            style["alignment"] = 8
        return style

    def import_with_pysubs2(self, path: str, language: str = "und", name: str = "Đã nhập") -> SubtitleTrack:
        try:
            import pysubs2
        except ImportError as exc:
            raise ValidationError("Cần cài pysubs2 để nhập/xuất ASS") from exc
        subs = pysubs2.load(path)
        segments = [
            SubtitleSegment(event.start, event.end, self._normalize_ass_text(event.text)) for event in subs.events
        ]
        return SubtitleTrack(language=language, name=name, segments=segments)

    def export_with_pysubs2(self, track: SubtitleTrack, path: str, use_translation: bool = False) -> None:
        try:
            import pysubs2
        except ImportError as exc:
            raise ValidationError("Cần cài pysubs2 để nhập/xuất ASS") from exc
        subs = pysubs2.SSAFile()
        for segment in track.sorted_segments():
            text = segment.translation if use_translation and segment.translation else segment.text
            subs.events.append(pysubs2.SSAEvent(start=segment.start_ms, end=segment.end_ms, text=text))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        subs.save(path)

    def _band_drawing(self, style: dict[str, Any]) -> str:
        return (
            rf"{{\an7\pos({style['box_x']},{style['box_y']})\1c&H221A14&\1a&H{self._ass_alpha_from_opacity(style['box_opacity'])}&\bord0\shad0\blur{style['box_blur']:.1f}\p1}}"
            f"m 0 0 l {style['box_width']} 0 l {style['box_width']} {style['box_height']} l 0 {style['box_height']}"
        )

    def _text_override(self, style: dict[str, Any]) -> str:
        if style["position_mode"] != "custom" or style["custom_y"] is None:
            return ""
        x = style["play_res_x"] // 2
        y = max(0, min(style["custom_y"], style["play_res_y"]))
        return rf"{{\an8\pos({x},{y})}}"

    def _ass_alpha_from_opacity(self, opacity: int) -> str:
        opacity = max(0, min(int(opacity), 255))
        alpha = 255 - opacity
        return f"{alpha:02X}"

    def _escape_ass_text(self, text: str) -> str:
        return (
            text.replace("\\", r"\\")
            .replace("{", r"\{")
            .replace("}", r"\}")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
            .replace("\n", r"\N")
            .strip()
        )

    def _normalize_ass_text(self, text: str) -> str:
        return text.replace(r"\N", "\n").replace("{\\i1}", "").replace("{\\i0}", "").strip()

    def _read_text_file(self, path: str) -> str:
        for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
            with contextlib.suppress(UnicodeDecodeError):
                return Path(path).read_text(encoding=encoding)
        return Path(path).read_text(encoding="utf-8", errors="replace")


def _split_segment_by_duration(
    start_ms: int,
    end_ms: int,
    text: str,
    translation: str,
    *,
    min_duration_ms: int,
    max_duration_ms: int,
) -> list[SubtitleSegment]:
    duration = max(end_ms - start_ms, min_duration_ms)
    source_for_split = text or translation
    word_count = max(1, len(source_for_split.split()))
    piece_count = max(1, (duration + max_duration_ms - 1) // max_duration_ms)
    piece_count = min(piece_count, word_count)
    if piece_count <= 1:
        return [SubtitleSegment(start_ms, max(end_ms, start_ms + min_duration_ms), text, translation)]

    text_chunks = _split_text_evenly(text, piece_count) if text else [""] * piece_count
    translation_chunks = _split_text_evenly(translation, piece_count) if translation else [""] * piece_count
    segments: list[SubtitleSegment] = []
    for index in range(piece_count):
        chunk_start = start_ms + round(duration * index / piece_count)
        chunk_end = start_ms + round(duration * (index + 1) / piece_count)
        segments.append(
            SubtitleSegment(
                chunk_start,
                max(chunk_end, chunk_start + min_duration_ms),
                text_chunks[index].strip(),
                translation_chunks[index].strip(),
            )
        )
    return segments


def _split_text_evenly(text: str, piece_count: int) -> list[str]:
    words = _clean_subtitle_text(text).split()
    if not words:
        return [""] * piece_count
    chunks: list[str] = []
    for index in range(piece_count):
        start = round(len(words) * index / piece_count)
        end = round(len(words) * (index + 1) / piece_count)
        chunks.append(" ".join(words[start:end]).strip())
    return chunks


def _clean_subtitle_text(text: str) -> str:
    text = str(text or "")
    text = text.replace("\\N", "\n").replace("\\n", "\n")
    text = re.sub(r"\{[^}]*\}", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\ufeff", "")
    return "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()


def _format_subtitle_text(text: str, *, max_chars_per_line: int, max_lines: int) -> str:
    text = _clean_subtitle_text(text).replace("\n", " ")
    if not text:
        return ""
    if max_lines <= 1:
        return " ".join(text.split())
    wrapped = wrap(text, width=max_chars_per_line, break_long_words=False, break_on_hyphens=False)
    if len(wrapped) <= max_lines:
        return "\n".join(wrapped)
    balanced = _balance_two_lines(text, max_chars_per_line)
    if all(len(line) <= max_chars_per_line for line in balanced):
        return "\n".join(balanced)
    return "\n".join(wrapped)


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
