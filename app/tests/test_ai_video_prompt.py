from __future__ import annotations

from app.core.ai_video_prompt import AiVideoPromptGenerator, PromptGeneratorInput
from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse


class _RecordingProvider(AiProviderBase):
    name = "recording"

    def __init__(self, text: str = "Scene 01:\nVisual: ai"):
        self.text = text
        self.last_request: AiRequest | None = None

    def generate(self, request: AiRequest) -> AiResponse:
        self.last_request = request
        return AiResponse(text=self.text, provider=self.name)


def test_generate_produces_one_block_per_scene():
    generator = AiVideoPromptGenerator()
    output = generator.generate(PromptGeneratorInput(topic="Ocean", scene_count=3))
    assert output.count("Scene 0") == 3
    assert "Scene 01:" in output
    assert "Scene 03:" in output


def test_build_ai_prompt_includes_all_context_fields():
    generator = AiVideoPromptGenerator()
    data = PromptGeneratorInput(
        topic="Volcano",
        language="Vietnamese",
        duration_seconds=90,
        scene_count=6,
        style="space documentary",
        audience="science fans",
        platform="YouTube long",
        fixed_character="A calm narrator",
        has_reference_image=True,
        has_audio_or_script=True,
    )
    prompt = generator.build_ai_prompt(data)
    assert "Volcano" in prompt
    assert "Vietnamese" in prompt
    assert "90 seconds" in prompt
    assert "6 scenes" in prompt
    assert "space documentary" in prompt
    assert "science fans" in prompt
    assert "YouTube long" in prompt
    assert "A calm narrator" in prompt
    assert "reference image is available" in prompt
    assert "audio script already exists" in prompt


def test_build_ai_prompt_handles_missing_optional_context():
    generator = AiVideoPromptGenerator()
    prompt = generator.build_ai_prompt(PromptGeneratorInput(topic="Forest"))
    assert "No fixed character" in prompt
    assert "No reference image" in prompt
    assert "No script provided" in prompt


def test_generate_with_ai_uses_provider_output():
    provider = _RecordingProvider(text="Scene 01:\nVisual: provider output")
    generator = AiVideoPromptGenerator(provider=provider)
    output = generator.generate_with_ai(PromptGeneratorInput(topic="City"))
    assert output == "Scene 01:\nVisual: provider output"
    assert provider.last_request is not None
    assert "City" in provider.last_request.prompt


def test_generate_with_ai_falls_back_to_template_on_empty_text():
    provider = _RecordingProvider(text="   ")
    generator = AiVideoPromptGenerator(provider=provider)
    data = PromptGeneratorInput(topic="Desert", scene_count=2)
    output = generator.generate_with_ai(data)
    assert output == generator.generate(data)
    assert "Scene 01" in output
    assert "Scene 02" in output
