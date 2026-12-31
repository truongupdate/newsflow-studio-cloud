from __future__ import annotations

from pathlib import Path

from app.core.services.tts_provider_system import make_tts_runtime_provider
from app.core.subtitle import SubtitleDocument


class TtsPipeline:
    def __init__(self, provider=None):
        self.provider = provider or make_tts_runtime_provider("melo")

    def synthesize_script(
        self,
        script: str,
        output_path: str,
        *,
        voice: str = "vi-VN-NamMinhNeural",
        rate: str = "+12%",
        pitch: str = "+4Hz",
    ) -> str:
        return self.provider.synthesize(script, output_path, voice=voice, rate=rate, pitch=pitch)

    def synthesize_from_subtitles(
        self,
        document: SubtitleDocument,
        output_dir: str,
        *,
        use_translation: bool = True,
        voice: str = "vi-VN-NamMinhNeural",
        rate: str = "+12%",
        pitch: str = "+4Hz",
    ) -> list[str]:
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        outputs: list[str] = []
        for line in document.lines:
            text = line.display_text(use_translation).strip()
            if not text:
                continue
            path = str(Path(output_dir) / f"{line.index:05d}.mp3")
            outputs.append(self.provider.synthesize(text, path, voice=voice, rate=rate, pitch=pitch))
        return outputs
