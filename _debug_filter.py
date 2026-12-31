"""Debug why subtitle regions are dropped."""
import json
from types import SimpleNamespace
from app.core.subtitle_overlay import (
    _looks_like_final_render_subtitle_band,
    _dominant_visual_subtitle_lane,
    _stable_centered_visual_subtitle_lane,
    _visual_detector_fallback_mode,
    _has_mixed_visual_region_types,
    _looks_like_scattered_visual_scene_text,
    _looks_like_time_covered_visual_subtitle_timeline,
)

data = json.loads(open(
    r"C:\Users\truon\.ai_video_factory_pro\test_render_benchmark\work\round_01\text_processing\text_region_timeline.json",
    encoding="utf-8",
).read())
tl = data["timeline"]
ns = [
    SimpleNamespace(
        region=r.get("region", "body"),
        text=r.get("text", ""),
        bbox=SimpleNamespace(**r["bbox"]),
        start_time=r.get("start_time", 0),
        end_time=r.get("end_time", 0),
        confidence=r.get("confidence", 90),
    )
    for r in tl
]

canvas_w, canvas_h = 1080, 1920

# Check preconditions
vf = _visual_detector_fallback_mode(ns)
mixed = _has_mixed_visual_region_types(ns) if vf else False
scattered = _looks_like_scattered_visual_scene_text(ns, canvas_width=canvas_w, canvas_height=canvas_h)
time_covered = _looks_like_time_covered_visual_subtitle_timeline(ns, canvas_width=canvas_w, canvas_height=canvas_h)

print(f"visual_fallback_mode: {vf}")
print(f"mixed_visual_fallback: {mixed}")
print(f"scattered_scene_text: {scattered}")
print(f"time_covered_subtitle: {time_covered}")

if scattered and not time_covered and not mixed:
    print(">>> EARLY RETURN [] due to scattered scene text!")
else:
    print(">>> Will proceed to per-region filtering")

lane = _dominant_visual_subtitle_lane(ns, canvas_width=canvas_w, canvas_height=canvas_h)
stable = _stable_centered_visual_subtitle_lane(ns, canvas_width=canvas_w, canvas_height=canvas_h)
print(f"dominant_lane: {lane}")
print(f"stable_center_lane: {stable}")
