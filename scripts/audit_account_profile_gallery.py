"""Audit that each gallery profile resolves into the render spec as configured."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.auto_publish.render_spec_builder import build_render_spec

OUT = ROOT / "output" / "account_profile_gallery"


def thumb_fingerprint(path: Path) -> str:
    image = Image.open(path).convert("L").resize((16, 16))
    pixels = list(image.getdata())
    average = sum(pixels) / len(pixels)
    return "".join("1" if pixel >= average else "0" for pixel in pixels)


def main() -> None:
    source = json.loads((OUT / "report.json").read_text(encoding="utf-8"))
    audio = OUT / "voice.m4a"
    rows = []
    for item in source:
        profile = item["profile"]
        spec, _resolution, warnings = build_render_spec(
            video_id=int(item["index"]),
            images=[
                ROOT / "output" / "videos_style_v5" / "ffmpeg_assets" / "video_3" / f"scene_src_{i:02d}.jpg"
                for i in (1, 3, 5)
            ],
            script={"title": f"Mẫu video tài khoản {item['index']}", "script": "Tin tức mới nhất đang được cập nhật."},
            voice_path=audio,
            voice_duration=6.0,
            auto_publish_video={"_account_video_profile": profile, "style_preset": "newsflow_viral_news"},
            output_dir=OUT,
            source_name="NewsFlow",
        )
        expected = {
            "channel_name": spec.source_name == profile.get("channel_name"),
            "brand_label": spec.branded_overlay_label == profile.get("brand_label"),
            "primary_color": spec.branded_overlay_color == profile.get("primary_color"),
            "subtitle_color": spec.subtitle_color == profile.get("subtitle_color"),
            "font_size": spec.subtitle_font_size == profile.get("font_size"),
            "outline": spec.subtitle_stroke == profile.get("outline_enabled"),
            "shadow": spec.subtitle_shadow == profile.get("shadow_enabled"),
            "opening_style": spec.branded_overlay_style == profile.get("opening_style"),
            "source_bar": spec.source_bar_enabled == profile.get("source_bar_enabled"),
            "date_badge": spec.branded_overlay_date_badge == profile.get("date_badge_enabled"),
            "transition": spec.transition == profile.get("transition"),
            "watermark": bool(spec.watermark_path) == bool(profile.get("watermark_enabled")),
            "intro": (spec.intro_path or "") == (profile.get("intro_path") or ""),
            "outro": (spec.outro_path or "") == (profile.get("outro_path") or ""),
        }
        watermark_exists = not profile.get("watermark_enabled") or Path(profile.get("watermark_path", "")).is_file()
        rows.append({"index": item["index"], "all_fields_match": all(expected.values()), "fields": expected, "watermark_exists": watermark_exists, "warnings": warnings})
    result = {"all_profiles_match": all(row["all_fields_match"] and row["watermark_exists"] for row in rows), "rows": rows}
    path = OUT / "profile_audit.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"all_profiles_match": result["all_profiles_match"], "audit": str(path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
