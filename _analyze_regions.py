"""Analyze text regions to understand filter behavior."""
import json
from pathlib import Path

timeline_path = Path(r"C:\Users\truon\.ai_video_factory_pro\test_render_benchmark\work\round_01\text_processing\text_region_timeline.json")
data = json.loads(timeline_path.read_text(encoding="utf-8"))
tl = data.get("timeline", [])

print(f"Total regions: {len(tl)}")
from collections import Counter
regions = Counter(item.get("region", "?") for item in tl)
print(f"By region type: {dict(regions)}")

# Canvas is 1080x1920 (portrait)
canvas_w, canvas_h = 1080, 1920

print("\n=== SUBTITLE REGIONS ===")
subs = [r for r in tl if r.get("region") == "subtitle"]
for r in subs[:10]:
    b = r["bbox"]
    w_ratio = b["w"] / canvas_w
    h_ratio = b["h"] / canvas_h
    area_ratio = (b["w"] * b["h"]) / (canvas_w * canvas_h)
    center_y_ratio = (b["y"] + b["h"] / 2) / canvas_h
    print(f"  bbox=({b['x']},{b['y']},{b['w']},{b['h']}) w_r={w_ratio:.3f} h_r={h_ratio:.3f} area_r={area_ratio:.4f} cy={center_y_ratio:.3f} text='{r.get('text','')[:30]}'")

print("\n=== WATERMARK_RIGHT REGIONS ===")
wrs = [r for r in tl if r.get("region") == "watermark_right"]
for r in wrs[:5]:
    b = r["bbox"]
    w_ratio = b["w"] / canvas_w
    h_ratio = b["h"] / canvas_h
    area_ratio = (b["w"] * b["h"]) / (canvas_w * canvas_h)
    print(f"  bbox=({b['x']},{b['y']},{b['w']},{b['h']}) w_r={w_ratio:.3f} h_r={h_ratio:.3f} area_r={area_ratio:.4f} text='{r.get('text','')[:30]}'")

print("\n=== WATERMARK_CENTER REGIONS ===")
wcs = [r for r in tl if r.get("region") == "watermark_center"]
for r in wcs[:5]:
    b = r["bbox"]
    w_ratio = b["w"] / canvas_w
    h_ratio = b["h"] / canvas_h
    area_ratio = (b["w"] * b["h"]) / (canvas_w * canvas_h)
    center_x_ratio = (b["x"] + b["w"] / 2) / canvas_w
    center_y_ratio = (b["y"] + b["h"] / 2) / canvas_h
    print(f"  bbox=({b['x']},{b['y']},{b['w']},{b['h']}) w_r={w_ratio:.3f} h_r={h_ratio:.3f} area_r={area_ratio:.4f} cx={center_x_ratio:.3f} cy={center_y_ratio:.3f}")

# Now simulate the filter
print("\n=== FILTER SIMULATION ===")
from app.core.subtitle_overlay import filter_final_render_text_regions
from types import SimpleNamespace

ns_regions = []
for r in tl:
    b = r["bbox"]
    ns_regions.append(SimpleNamespace(
        region=r.get("region", "body"),
        start_time=r.get("start_time", 0),
        end_time=r.get("end_time", 0),
        text=r.get("text", ""),
        bbox=SimpleNamespace(x=b["x"], y=b["y"], w=b["w"], h=b["h"]),
        confidence=r.get("confidence", 90),
    ))

filtered = filter_final_render_text_regions(
    ns_regions,
    canvas_width=canvas_w,
    canvas_height=canvas_h,
    max_regions=48,
)
print(f"Input: {len(ns_regions)}, Filtered output: {len(filtered)}")
filtered_types = Counter(getattr(r, "region", "?") for r in filtered)
print(f"Filtered by type: {dict(filtered_types)}")

# Which ones were dropped?
filtered_set = set(id(r) for r in filtered)
dropped = [r for r in ns_regions if id(r) not in filtered_set]
dropped_types = Counter(getattr(r, "region", "?") for r in dropped)
print(f"\nDropped: {len(dropped)}")
print(f"Dropped by type: {dict(dropped_types)}")

# Sample dropped subtitle regions
dropped_subs = [r for r in dropped if getattr(r, "region", "") == "subtitle"]
print(f"\nDropped subtitle samples ({len(dropped_subs)} total):")
for r in dropped_subs[:8]:
    b = r.bbox
    w_ratio = b.w / canvas_w
    h_ratio = b.h / canvas_h
    area_ratio = (b.w * b.h) / (canvas_w * canvas_h)
    center_y_ratio = (b.y + b.h / 2) / canvas_h
    print(f"  ({b.x},{b.y},{b.w},{b.h}) w={w_ratio:.3f} h={h_ratio:.3f} area={area_ratio:.4f} cy={center_y_ratio:.3f}")
