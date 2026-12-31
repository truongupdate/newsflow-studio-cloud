from __future__ import annotations

import json
import re

from app.providers.ai_base import AiProviderBase, AiRequest, AiResponse


class LocalMockProvider(AiProviderBase):
    name = "local"

    def generate(self, request: AiRequest) -> AiResponse:
        text = request.prompt.strip()
        if "JSON schema" in text and "Segments:" in text:
            return AiResponse(text=_mock_subtitle_json(text), provider=self.name, usage={"mock": True})
        if "Scene 01" in text:
            output = text
        else:
            output = (
                "Scene 01:\n"
                "Duration: 6 seconds\n"
                "Visual: A clear, cinematic shot matching the user's topic.\n"
                "Character: None unless provided.\n"
                "Action: The main subject moves through a concise story beat.\n"
                "Camera: Slow push-in with stable framing.\n"
                "Lighting: Soft directional light with high readability.\n"
                "Mood: Focused and engaging.\n"
                "Style: Documentary realism.\n"
                "Voice-over: A short explanatory narration.\n"
                "Subtitle: A concise one-line subtitle.\n"
                "Negative prompt: low quality, distorted faces, unreadable text, watermark.\n"
            )
        return AiResponse(text=output, provider=self.name, usage={"mock": True})


def _mock_subtitle_json(prompt: str) -> str:
    match = re.search(r"Segments:\s*(\[.*\])\s*$", prompt, re.DOTALL)
    segments = []
    if match:
        try:
            segments = json.loads(match.group(1))
        except json.JSONDecodeError:
            segments = []
    output = {
        "segments": [
            {
                "index": int(item.get("index", index + 1)),
                "translation": f"[local mock] {str(item.get('text', '')).strip()}",
            }
            for index, item in enumerate(segments)
            if isinstance(item, dict)
        ]
    }
    return json.dumps(output, ensure_ascii=False)
