from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.character_consistency import CharacterCard
from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider


@dataclass(slots=True)
class ConsistencyCheckResult:
    status: str
    score: int
    differences: list[str]
    detail: str
    reference_image: str = ""
    candidate_image: str = ""
    used_ai: bool = False


class AiVisionService:
    def __init__(self, provider: AiProviderBase | None = None):
        self.provider = provider or LocalMockProvider()

    def describe_frames(self, frame_paths: list[str]) -> str:
        existing = [path for path in frame_paths if Path(path).exists()]
        if not existing:
            return "Không có frame để mô tả."
        prompt = (
            "Describe these video frames for a legal, transformative narration script. "
            "Do not identify private people or copy source content verbatim.\n" + "\n".join(existing[:40])
        )
        return self.provider.generate(AiRequest(prompt=prompt)).text

    def compare_character(
        self, card: CharacterCard, candidate_image: str, *, reference_image: str = ""
    ) -> ConsistencyCheckResult:
        reference = (
            reference_image
            or card.primary_reference_image
            or (card.reference_images[0] if card.reference_images else "")
        )
        if not reference or not Path(reference).exists():
            return ConsistencyCheckResult(
                status="manual_required",
                score=0,
                differences=["Chưa có ảnh reference để so sánh."],
                detail="Hãy upload ít nhất một ảnh reference và đặt ảnh chính.",
                candidate_image=candidate_image,
            )
        if not Path(candidate_image).exists():
            raise FileNotFoundError(f"Không tìm thấy ảnh/frame cần kiểm tra: {candidate_image}")
        if isinstance(self.provider, LocalMockProvider):
            return ConsistencyCheckResult(
                status="manual_required",
                score=50,
                differences=["Chưa cấu hình AI vision provider thật; hiển thị preview cạnh nhau để kiểm tra thủ công."],
                detail=(
                    "Manual check: so sánh khuôn mặt, tóc, trang phục, độ tuổi, body type và style giữa ảnh reference "
                    "và output. Nếu khác các điểm này, hãy tăng prompt consistency hoặc dùng lại reference image."
                ),
                reference_image=reference,
                candidate_image=candidate_image,
                used_ai=False,
            )
        prompt = (
            "You are a visual consistency checker for AI-generated character images. "
            "Compare the reference image path and candidate image path. Return concise Vietnamese analysis with: "
            "same/not same, score 0-100, differences in hair, face, outfit, age, style. "
            "Do not identify real people; only compare visual consistency.\n\n"
            f"Character card:\n{card.character_card_text()}\n\n"
            f"Reference image: {reference}\nCandidate image: {candidate_image}"
        )
        text = self.provider.generate(AiRequest(prompt=prompt, system="Compare visual character consistency.")).text
        return ConsistencyCheckResult(
            status="ai_checked",
            score=_extract_score(text),
            differences=_extract_difference_lines(text),
            detail=text,
            reference_image=reference,
            candidate_image=candidate_image,
            used_ai=True,
        )


def _extract_score(text: str) -> int:
    import re

    match = re.search(r"(\d{1,3})\s*/\s*100|score\D+(\d{1,3})|điểm\D+(\d{1,3})", text, re.IGNORECASE)
    if not match:
        return 0
    value = next((group for group in match.groups() if group), "0")
    return max(0, min(100, int(value)))


def _extract_difference_lines(text: str) -> list[str]:
    lines = [line.strip("- •\t ") for line in text.splitlines() if line.strip()]  # noqa: B005 - strip a set of bullet chars intentionally
    keywords = ("hair", "face", "outfit", "age", "style", "tóc", "mặt", "trang phục", "tuổi", "khác")
    return [line for line in lines if any(keyword in line.lower() for keyword in keywords)][:8]
