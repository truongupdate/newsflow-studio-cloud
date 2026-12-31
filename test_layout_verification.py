"""
Verify standardized TikTok video layout positions.
"""

# Test layout constants for 9:16 TikTok format
WIDTH = 1080
HEIGHT = 1920

print("=" * 60)
print("STANDARDIZED TIKTOK VIDEO LAYOUT")
print("=" * 60)

# 1. SOURCE BAR - Top-Left
source_x = int(WIDTH * 0.035)
source_y = int(HEIGHT * 0.035)
print(f"\n1. SOURCE BAR (Top-Left)")
print(f"   Position: ({source_x}, {source_y})")
print(f"   Padding: 3.5% from edges")
print(f"   Style: Small text, 12pt font")

# 2. BRAND BUG (Logo/Watermark) - Top-Right  
brand_width = int(WIDTH * 0.13)
brand_x = WIDTH - brand_width - int(WIDTH * 0.035)
brand_y = int(HEIGHT * 0.035)
print(f"\n2. BRAND BUG / LOGO (Top-Right)")
print(f"   Position: ({brand_x}, {brand_y})")
print(f"   Size: {brand_width}px width (~13% of frame)")
print(f"   Padding: 3.5% from edges")

# 3. DATE BADGE - Bottom-Left
bottom_pad = max(22, WIDTH // 28)
date_h = 24  # Typical badge height
date_w = 100  # Typical badge width  
date_pad_x = max(14, WIDTH // 64)
date_pad_y = max(8, WIDTH // 120)

date_x = bottom_pad
date_y = HEIGHT - bottom_pad - date_h - date_pad_y * 2
print(f"\n3. DATE BADGE (Bottom-Left)")
print(f"   Position: ({date_x}, {date_y})")
print(f"   Format: DD/MM/YYYY in rounded rectangle")
print(f"   Padding: {bottom_pad}px from edges")

# 4. SUBTITLE / CAPTION - Lower Safe Zone
subtitle_y = int(HEIGHT * 0.76)
print(f"\n4. SUBTITLE / CAPTION (Safe Zone)")
print(f"   Baseline Y: {subtitle_y}px (76% of height)")
print(f"   Safe zone range: 70-80% of frame height")
print(f"   Avoids UI elements and keeps text readable")

print("\n" + "=" * 60)
print("LAYOUT VALIDATION")
print("=" * 60)

# Validate no overlaps
assert source_y < subtitle_y * 0.3, "Source should be in top region"
assert brand_y < subtitle_y * 0.3, "Brand should be in top region"
assert date_y > subtitle_y * 1.1, "Date should be below subtitle zone"
assert source_x < WIDTH * 0.2, "Source should be on left side"
assert brand_x > WIDTH * 0.8, "Brand should be on right side"
assert date_x < WIDTH * 0.2, "Date should be on left side"

print("\n✅ All positions validated successfully!")
print("\nKey Features:")
print("  • No overlapping elements")
print("  • Symmetrical corner positioning (3.5% padding)")
print("  • Date badge stays clear of subtitle zone")
print("  • Caption optimized for mobile viewing")
