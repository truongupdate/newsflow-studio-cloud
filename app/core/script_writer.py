from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.subtitle import SubtitleDocument, SubtitleLine
from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider


@dataclass(slots=True)
class ScriptOptions:
    preset: str = "Review phim"
    target_minutes: int = 4
    include_cta: bool = True


class ScriptWriter:
    def __init__(self, provider: AiProviderBase | None = None):
        self.provider = provider or LocalMockProvider()

    def write_recap_script(
        self, transcript: str, *, preset: str = "Review phim", target_minutes: int = 3, include_cta: bool = True
    ) -> str:
        prompt = (
            f"Viết kịch bản voice-over tiếng Việt cho dạng {preset}.\n"
            f"Độ dài mục tiêu: khoảng {target_minutes} phút.\n"
            f"{'Thêm CTA ngắn cuối video.' if include_cta else 'Không thêm CTA.'}\n"
            "Yêu cầu: tự nhiên, có nhận xét/bình luận, không chép nguyên văn transcript, chia đoạn dễ đọc cho TTS.\n"
            f"Transcript:\n{transcript[:18000]}"
        )
        response = self.provider.generate(
            AiRequest(prompt=prompt, system=_system_prompt(), temperature=0.55, max_tokens=4096)
        )
        return _clean_script(response.text) or self._fallback_script(transcript, preset=preset, include_cta=include_cta)

    def rewrite_script(self, script: str, *, preset: str = "Review phim") -> str:
        return self._transform(
            script,
            instruction=f"Viết lại kịch bản theo phong cách {preset}, giữ ý chính, tự nhiên hơn và không làm sai nội dung.",
        )

    def shorten_script(self, script: str, *, target_percent: int = 65) -> str:
        target_percent = max(20, min(95, int(target_percent or 65)))
        return self._transform(
            script, instruction=f"Rút gọn kịch bản còn khoảng {target_percent}% độ dài, giữ hook, cao trào và ý chính."
        )

    def naturalize_script(self, script: str) -> str:
        return self._transform(
            script,
            instruction="Làm kịch bản tự nhiên hơn như lời kể voice-over, câu ngắn, dễ đọc, tránh văn viết cứng.",
        )

    def script_to_srt(
        self,
        script: str,
        *,
        total_duration_ms: int = 0,
        min_line_ms: int = 1800,
        max_line_ms: int = 5200,
    ) -> SubtitleDocument:
        parts = _split_script_lines(script)
        if not parts:
            return SubtitleDocument()
        if total_duration_ms <= 0:
            total_duration_ms = len(parts) * 3500
        total_chars = max(1, sum(len(part) for part in parts))
        lines: list[SubtitleLine] = []
        cursor = 0
        for index, part in enumerate(parts, start=1):
            proportional = int(total_duration_ms * (len(part) / total_chars))
            duration = max(min_line_ms, min(max_line_ms, proportional))
            if index == len(parts):
                end = max(cursor + min_line_ms, total_duration_ms)
            else:
                end = min(total_duration_ms, cursor + duration)
            lines.append(SubtitleLine(index, cursor, end, part))
            cursor = end
        return SubtitleDocument(lines, language="vi")

    def _transform(self, script: str, *, instruction: str) -> str:
        script = (script or "").strip()
        if not script:
            raise RuntimeError("Chưa có script để xử lý.")
        response = self.provider.generate(
            AiRequest(
                prompt=f"{instruction}\n\nScript:\n{script[:18000]}",
                system=_system_prompt(),
                temperature=0.5,
                max_tokens=4096,
            )
        )
        return _clean_script(response.text) or script

    def _fallback_script(self, transcript: str, *, preset: str, include_cta: bool) -> str:
        text = re.sub(r"\[[^\]]+\]", "", transcript or "")
        text = " ".join(text.split())
        sentences = re.split(r"(?<=[.!?。！？])\s+", text)
        selected = [sentence.strip() for sentence in sentences if sentence.strip()][:16]
        if not selected and text:
            selected = [text[:1200]]
        hook = f"Trong video này, chúng ta sẽ nhìn lại những điểm quan trọng nhất theo hướng {preset.lower()}."
        body = "\n\n".join(selected)
        cta = "\n\nNếu bạn muốn mình phân tích tiếp phần sau, hãy lưu video này lại." if include_cta else ""
        return f"{hook}\n\n{body}{cta}".strip()


def _system_prompt() -> str:
    return "Bạn là biên tập viên kịch bản recap tiếng Việt. Nội dung phải biến đổi, tự nhiên, phù hợp TTS và không chép máy móc transcript."


def _clean_script(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:text|markdown)?", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```$", "", text).strip()
    return text


def _split_script_lines(script: str) -> list[str]:
    raw = [line.strip(" -\t") for line in (script or "").splitlines()]
    lines: list[str] = []
    for block in raw:
        if not block:
            continue
        sentences = re.split(r"(?<=[.!?。！？])\s+", block)
        if len(block) <= 90 and len([item for item in sentences if item.strip()]) <= 1:
            lines.append(block)
            continue
        current = ""
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            candidate = f"{current} {sentence}".strip()
            if current and len(candidate) > 90:
                lines.append(current)
                current = sentence
            else:
                current = candidate
        if current:
            lines.append(current)
    return lines
