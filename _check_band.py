from app.core.subtitle_overlay import _looks_like_final_render_subtitle_band

samples = [
    (180, 975, 120, 69),
    (460, 975, 85, 69),
    (992, 975, 88, 69),
    (488, 916, 85, 61),
    (152, 1396, 757, 127),
    (67, 1026, 402, 58),
    (729, 916, 180, 61),
]
for x, y, w, h in samples:
    band = _looks_like_final_render_subtitle_band(
        "subtitle", x=x, y=y, w=w, h=h, canvas_width=1080, canvas_height=1920
    )
    wr = w / 1080
    cy = (y + h / 2) / 1920
    print(f"  ({x},{y},{w},{h}) w_r={wr:.3f} cy={cy:.3f} -> band={band}")
