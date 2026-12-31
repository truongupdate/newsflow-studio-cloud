"""Unit tests for ScriptGenerator output parsing.

The generator forwards a prompt to an AI provider, then re-extracts the
TITLE / HOOK / SCRIPT sections out of the free-form text the provider
returns. Real providers vary in how strictly they follow the format, so
these tests pin the parser against the response shapes we expect to see
in the wild.
"""

from __future__ import annotations

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse
from app.services.auto_publish.script_generator import ScriptGenerator
from app.services.auto_publish.script_timing import narration_word_range


class _StubProvider(AiProviderBase):
    """AI provider that returns a canned text, ignoring the prompt."""

    name = "stub"

    def __init__(self, text: str) -> None:
        self._text = text
        self.last_request: AiRequest | None = None

    def generate(self, request: AiRequest) -> AiResponse:
        self.last_request = request
        return AiResponse(text=self._text, provider=self.name)


def _generate(text: str) -> dict[str, str]:
    gen = ScriptGenerator(provider=_StubProvider(text))
    return gen.generate_script(
        analysis={
            "description": "Tóm tắt bài",
            "mood": "trang trọng",
            "subjects": "tin tức",
            "context": "",
        },
        topic="Bão Yagi đổ bộ miền Bắc",
        duration=45,
        tone="Phóng viên",
    )


def test_parse_well_formed_response():
    """Provider returns the exact 3-section format the prompt asks for."""
    result = _generate(
        "TITLE: Bão Yagi tiến vào Vịnh Bắc Bộ\n"
        "HOOK: Sóng cao 8 mét, gió giật cấp 14 đang ập vào Hải Phòng.\n"
        "SCRIPT: Trong hai giờ qua, bão Yagi đã tăng tốc...\n"
        "Chính quyền yêu cầu sơ tán toàn bộ tàu thuyền."
    )
    assert result["title"] == "Bão Yagi tiến vào Vịnh Bắc Bộ"
    assert result["hook"].startswith("Sóng cao 8 mét")
    assert "tăng tốc" in result["script"]
    assert "sơ tán toàn bộ tàu thuyền" in result["script"]


def test_parse_out_of_order_sections():
    """Provider emits SCRIPT first, then HOOK, then TITLE — parser still works."""
    result = _generate(
        "SCRIPT: Đoạn lời đọc dài hai câu. Câu thứ hai chốt vấn đề.\n"
        "HOOK: Câu hook gây tò mò.\n"
        "TITLE: Tiêu đề ngắn gọn"
    )
    assert result["title"] == "Tiêu đề ngắn gọn"
    assert result["hook"] == "Câu hook gây tò mò."
    assert result["script"].startswith("Đoạn lời đọc dài hai câu.")


def test_parse_response_missing_hook_falls_back():
    """When the AI skips HOOK, hook stays empty but title/script are populated."""
    result = _generate(
        "TITLE: Tiêu đề\n"
        "SCRIPT: Phần lời đọc đầy đủ ở đây."
    )
    assert result["title"] == "Tiêu đề"
    assert result["hook"] == ""
    assert result["script"] == "Phần lời đọc đầy đủ ở đây."


def test_parse_unstructured_response_keeps_text_as_script():
    """If the provider returns prose without TITLE/HOOK/SCRIPT markers, the
    full text becomes the script and title falls back to the topic."""
    result = _generate("Đây là một đoạn văn không có nhãn nào cả.")
    assert result["title"] == "Bão Yagi đổ bộ miền Bắc"  # falls back to topic
    assert result["hook"] == ""
    assert result["script"] == "Đây là một đoạn văn không có nhãn nào cả."


def test_visual_storyboard_response_falls_back_to_vietnamese_news_script():
    """Local/mock AI-video prompt output must not become spoken subtitles."""
    result = _generate(
        "Scene 01:\n"
        "Duration: 6 seconds\n"
        "Visual: A clear, cinematic shot matching the user's topic.\n"
        "Camera: Slow push-in with stable framing.\n"
        "Voice-over: A short explanatory narration.\n"
        "Subtitle: A concise one-line subtitle.\n"
    )

    combined = " ".join(result.values())
    assert "Scene 01" not in combined
    assert "Duration:" not in combined
    assert "Visual:" not in combined
    assert "Camera:" not in combined
    assert result["title"] == "Bão Yagi đổ bộ miền Bắc"
    assert "Tóm tắt bài" in result["script"]


def test_prompt_is_vietnamese_news_format():
    """Smoke test the prompt itself: it should brief the model in Vietnamese
    and require the 3-section output. This catches regressions where someone
    accidentally reverts the prompt to the old English social-media template."""
    provider = _StubProvider("TITLE: x\nHOOK: y\nSCRIPT: z")
    gen = ScriptGenerator(provider=provider)
    gen.generate_script(
        analysis={"description": "d", "mood": "m", "subjects": "s", "context": ""},
        topic="Sự kiện X",
        duration=30,
        tone="Chính thống",
    )
    assert provider.last_request is not None
    prompt = provider.last_request.prompt
    assert "tiếng Việt" in prompt
    assert "HOOK" in prompt and "SCRIPT" in prompt and "TITLE" in prompt
    assert "Sự kiện X" in prompt
    assert "Chính thống" in prompt


def test_prompt_uses_duration_specific_word_budget():
    provider = _StubProvider("TITLE: x\nHOOK: y\nSCRIPT: z")
    gen = ScriptGenerator(provider=provider)

    gen.generate_script(
        analysis={"description": "d", "mood": "m", "subjects": "s", "context": ""},
        topic="Sự kiện X",
        duration=40,
        tone="Chính thống",
    )

    assert provider.last_request is not None
    minimum, maximum = narration_word_range(40)
    assert f"40 giây" in provider.last_request.prompt
    assert f"{minimum}-{maximum} từ" in provider.last_request.prompt
    assert "40-50 giây" not in provider.last_request.prompt
