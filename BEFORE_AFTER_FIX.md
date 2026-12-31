# TRƯỚC KHI UPDATE - Có vấn đề

```
┌─────────────────────────────────────┐
│  Tab "Render Video"                 │
│                                     │
│  [Độ phân giải: 1920x1080]         │
│  [FPS: 30]                          │
│  [Chất lượng: Cao]                  │
│                                     │
│  [▶ Test render video]  <-- Click  │
└─────────────────────────────────────┘
         ↓
         ↓ Không có check gì
         ↓
┌─────────────────────────────────────┐
│  Đang test render video với:        │
│  • Chất lượng: Cao                  │
│  • Độ phân giải: 1920x1080          │
│                                     │
│  Chức năng này sẽ render một        │
│  video mẫu ngắn.                    │
└─────────────────────────────────────┘

❌ VẤN ĐỀ: Không có:
   - Kịch bản (script)
   - Hình ảnh/video
   - Audio voice-over
   
   → Render cái gì???
```

---

# SAU KHI UPDATE - Có validation

```
┌─────────────────────────────────────┐
│  Tab "Render Video"                 │
│                                     │
│  [Độ phân giải: 1920x1080]         │
│  [FPS: 30]                          │
│  [Chất lượng: Cao]                  │
│                                     │
│  [▶ Test render video]  <-- Click  │
└─────────────────────────────────────┘
         ↓
         ↓ Check: self.generated_script?
         ↓
┌─────────────────────────────────────┐
│  ⚠️ Chưa Có Kịch Bản                │
│                                     │
│  Không thể render video vì chưa     │
│  có kịch bản.                       │
│                                     │
│  Workflow đúng:                     │
│  1. Test crawl nguồn tin            │
│     → có bài báo                    │
│  2. Tạo kịch bản từ bài báo         │
│     → có script                     │
│  3. Tìm media (hình/video)          │
│     → có media files                │
│  4. Generate voice → có audio       │
│  5. Render video → ghép tất cả      │
│                                     │
│  Hiện tại: Bạn đang ở bước 1/2.     │
│  Vui lòng tạo kịch bản trước.       │
└─────────────────────────────────────┘

✅ ĐÃ FIX:
   - Show warning rõ ràng
   - Giải thích workflow 5 bước
   - Không cho render khi chưa đủ data
```

---

# WORKFLOW HOÀN CHỈNH - 5 Bước

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   STEP 1    │────→│   STEP 2    │────→│   STEP 3    │
│   Crawl     │     │   Script    │     │   Media     │
│             │     │  Generator  │     │   Finder    │
│  Input:     │     │             │     │             │
│  - URL      │     │  Input:     │     │  Input:     │
│             │     │  - Article  │     │  - Keywords │
│  Output:    │     │             │     │             │
│  - Articles │     │  Output:    │     │  Output:    │
│             │     │  - Script   │     │  - Images   │
│             │     │  - Segments │     │  - Videos   │
└─────────────┘     └─────────────┘     └─────────────┘
      ✅                   ❌                   ❌
  Đã implement        Chưa có              Chưa có

         │
         │
         ↓
┌─────────────┐     ┌─────────────┐
│   STEP 4    │────→│   STEP 5    │
│   Voice     │     │   Render    │
│  Generator  │     │             │
│             │     │  Input:     │
│  Input:     │     │  - Script   │
│  - Script   │     │  - Media    │
│             │     │  - Audio    │
│  Output:    │     │             │
│  - Audio    │     │  Output:    │
│             │     │  - Video    │
└─────────────┘     └─────────────┘
      ❌                   ❌
   Chưa có              Chưa có
```

---

# CODE CHANGES

## 1. Thêm biến lưu script

```python
def __init__(self, db, parent=None):
    super().__init__(parent)
    self.db = db
    self.crawled_articles = []
    self.generated_script = None  # 👈 NEW: Store script
```

## 2. Update _test_render với validation

```python
@Slot()
def _test_render(self):
    """Test video rendering - requires script first."""
    
    # 👇 NEW: Check validation
    if not self.generated_script:
        QMessageBox.warning(
            self,
            "Chưa Có Kịch Bản",
            "Workflow đúng:\n"
            "1. Crawl → articles\n"
            "2. Script → script\n"
            "3. Media → images/videos\n"
            "4. Voice → audio\n"
            "5. Render → video\n\n"
            "Hiện tại: Chưa có kịch bản."
        )
        return  # 👈 Block render
    
    # Only runs if has script
    quality = self.render_quality.currentText()
    ...
```

---

# NEXT STEPS

## Để hoàn thiện, cần implement:

### 1. Script Generator Module
```python
# app_newsflow_legacy/pipeline/script.py
class ScriptGenerator:
    def generate(self, article, style, duration):
        # Parse article
        # Generate segments
        # Add keywords
        return script
```

### 2. Media Finder Module
```python
# app_newsflow_legacy/pipeline/media.py
class MediaFinder:
    def find_media(self, keywords, count):
        # Search Pexels/Unsplash
        # Download files
        # Return paths
        return media_files
```

### 3. Voice Generator Module
```python
# app_newsflow_legacy/pipeline/voice.py
class VoiceGenerator:
    def generate(self, text, voice):
        # Call TTS API
        # Export audio
        return audio_file
```

### 4. Video Renderer Module
```python
# app_newsflow_legacy/pipeline/render.py
class VideoRenderer:
    def render(self, script, media, audio, config):
        # Compose with MoviePy/FFmpeg
        # Add transitions/subtitles
        return video_file
```
