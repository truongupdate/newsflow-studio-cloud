from __future__ import annotations

from app.core.models.render import AudioMixConfig


class AudioService:
    def build_audio_filter(self, config: AudioMixConfig) -> str:
        filters: list[str] = []
        if config.original_audio_volume != 1.0:
            filters.append(f"volume={config.original_audio_volume:.3f}")
        if config.fade_in_ms > 0:
            filters.append(f"afade=t=in:st=0:d={config.fade_in_ms / 1000:.3f}")
        if config.fade_out_ms > 0:
            filters.append(f"afade=t=out:st=0:d={config.fade_out_ms / 1000:.3f}")
        if config.normalize_loudness:
            filters.append("loudnorm")
        return ",".join(filters)
