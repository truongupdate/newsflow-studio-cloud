from __future__ import annotations

import json
from pathlib import Path

from app.providers.video_provider_base import VideoGenerationRequest, VideoGenerationResult, VideoProviderBase


class ManualBrowserVideoProvider(VideoProviderBase):
    name = "manual"

    def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        Path(request.output_dir).mkdir(parents=True, exist_ok=True)
        prompt_path = Path(request.output_dir) / "manual_video_prompt.json"
        prompt_path.write_text(
            json.dumps(
                {
                    "provider": self.name,
                    "mode": request.mode,
                    "ratio": request.ratio,
                    "duration_seconds": request.duration_seconds,
                    "prompt": request.prompt,
                    "negative_prompt": request.negative_prompt,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return VideoGenerationResult(
            provider=self.name,
            status="manual_required",
            output_paths=[str(prompt_path)],
            message="Provider chưa có API chính thức. Prompt đã được lưu để chạy thủ công trong trình duyệt.",
        )
