from __future__ import annotations

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.services.auto_publish.analyzer import ImageAnalyzer


class _StoryboardProvider(AiProviderBase):
    name = "storyboard"

    def generate(self, request: AiRequest) -> AiResponse:
        return AiResponse(
            text=(
                "Scene 01:\n"
                "Duration: 6 seconds\n"
                "Visual: A clear, cinematic shot matching the user's topic.\n"
                "Camera: Slow push-in with stable framing."
            ),
            provider=self.name,
        )


def test_analyzer_does_not_store_visual_storyboard_as_description(tmp_path):
    image = tmp_path / "frame.jpg"
    image.write_bytes(b"image")

    result = ImageAnalyzer(_StoryboardProvider()).analyze_images(
        [image],
        topic="Bão Yagi đổ bộ miền Bắc",
    )

    combined = " ".join(result.values())
    assert "Scene 01" not in combined
    assert "Duration:" not in combined
    assert "Visual:" not in combined
    assert result["description"] == "Bão Yagi đổ bộ miền Bắc"
