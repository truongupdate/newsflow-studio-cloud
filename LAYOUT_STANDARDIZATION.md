# TikTok Video Layout Standardization

## Layout Positions (9:16 format, 1080x1920)

```
┌─────────────────────────────────────┐
│  [Source]              [Brand Logo] │ ← Top corners (3.5% padding)
│   37,67                    903,67   │
│                                     │
│                                     │
│                                     │
│                                     │
│                                     │
│            CONTENT AREA             │
│                                     │
│                                     │
│                                     │
│                                     │
│                                     │
│          [Caption Area]             │ ← Safe zone (76% height = 1459px)
│        Subtitle baseline            │
│                                     │
│                                     │
│  [DD/MM/YYYY]                       │ ← Date badge (38, 1840)
└─────────────────────────────────────┘
```

## Element Specifications

### 1. Source Bar (Top-Left)
- **Position**: (37, 67) - 3.5% padding from top-left
- **Style**: Small text, 12pt font
- **Width**: 48% of frame width when at top
- **Background**: Transparent with text shadow, or semi-transparent black
- **Setting**: `source_bar_position: "top_left"`

### 2. Brand Bug / Logo (Top-Right)  
- **Position**: (903, 67) - 3.5% padding from top-right
- **Size**: ~140px width (13% of frame)
- **Style**: Clean logo or branded graphic
- **Setting**: `branded_overlay_style: "brand_bug"`

### 3. Date Badge (Bottom-Left)
- **Position**: (38, 1840) - Bottom-left corner
- **Format**: DD/MM/YYYY in rounded rectangle
- **Style**: White background (225 alpha), accent color text
- **Padding**: 38px from edges
- **Setting**: `branded_overlay_date_badge: True` ✨ NEW

### 4. Subtitle / Caption (Safe Zone)
- **Baseline Y**: 1459px (76% of frame height)
- **Safe Zone**: 70-80% of frame height
- **Style**: Classic with stroke/shadow
- **Max Lines**: Configurable (default 2-3)
- **Setting**: `subtitle_position: "lower_safe"`

## Code Changes

### File: `app_newsflow_legacy/services/render_backend.py`

**Line 3580-3586**: Date badge repositioned from top-right to bottom-left

```python
# OLD (top-right):
badge = (
    width - top_pad - date_w - date_pad_x * 2,
    top_pad,
    width - top_pad,
    top_pad + date_h + date_pad_y * 2,
)

# NEW (bottom-left):
bottom_pad = max(22, width // 28)
badge = (
    bottom_pad,
    height - bottom_pad - date_h - date_pad_y * 2,
    bottom_pad + date_w + date_pad_x * 2,
    height - bottom_pad,
)
```

### File: `app_newsflow_legacy/services/render_service.py`

**Lines 1178, 1278**: Date badge enabled by default

```python
# Changed from:
branded_overlay_date_badge: bool = False

# To:
branded_overlay_date_badge: bool = True
```

## Layout Validation

✅ **No overlapping elements**
- Source bar: top 30% region
- Brand bug: top 30% region  
- Caption: middle 70-80% region
- Date badge: bottom region (below subtitle zone)

✅ **Symmetrical positioning**
- Top elements: 3.5% padding
- Bottom elements: Consistent padding

✅ **Mobile-optimized**
- All text in safe zones
- Clear visual hierarchy
- No important content in dangerous zones

## Usage

Default preset now includes standardized layout:

```python
source_bar_enabled: bool = True
source_bar_position: str = "top_left"
branded_overlay_enabled: bool = True  
branded_overlay_style: str = "brand_bug"
branded_overlay_date_badge: bool = True  # ← Now enabled
subtitle_position: str = "lower_safe"
```

## Testing

Run verification script:

```bash
python test_layout_verification.py
```

Expected output confirms all positions are correctly calculated and non-overlapping.
