# Pipeline Tổng Video Tự Động - Workflow Chi Tiết

## Tổng Quan

Pipeline tạo video từ tin tức có 5 bước tuần tự. Mỗi bước cần output từ bước trước.

```
Crawl → Script → Media → Voice → Render
  ↓       ↓        ↓       ↓        ↓
Articles Script  Images  Audio   Video
```

## Chi Tiết Từng Bước

### 1. Crawl Nguồn Tin
**Input:** URL nguồn (VnExpress, Tuổi Trẻ, etc.)  
**Output:** List articles

```python
articles = [
    {
        "title": "...",
        "url": "...",
        "content": "...",
        "category": "..."
    }
]
```

**Status:** ✅ Đã implement (`test_crawl_sync_simple`)

---

### 2. Tạo Kịch Bản (Script Generation)
**Input:** Article content  
**Output:** Structured script

```python
script = {
    "title": "Video title",
    "style": "TikTok/YouTube/Professional",
    "duration": 60,  # seconds
    "segments": [
        {
            "text": "Đoạn 1...",
            "duration": 5,
            "media_keywords": ["keyword1", "keyword2"]
        },
        {
            "text": "Đoạn 2...",
            "duration": 5,
            "media_keywords": ["keyword3"]
        }
    ]
}
```

**Cần implement:**
- Parser nội dung bài báo
- AI/template để tạo script theo style
- Chia script thành segments phù hợp
- Tạo keywords cho media search

**Status:** ❌ Chưa implement (chỉ có mock)

---

### 3. Tìm Media (Images/Videos)
**Input:** Keywords từ script segments  
**Output:** Media files cho từng segment

```python
media_files = [
    {
        "segment_id": 0,
        "file_path": "/path/to/image1.jpg",
        "type": "image",
        "duration": 5
    },
    {
        "segment_id": 1,
        "file_path": "/path/to/video1.mp4",
        "type": "video",
        "duration": 5
    }
]
```

**Cần implement:**
- Search API (Pexels, Unsplash, Pixabay)
- Download và cache media
- Resize/crop cho đúng aspect ratio
- Fallback nếu không tìm thấy

**Status:** ❌ Chưa implement

---

### 4. Generate Voice (Text-to-Speech)
**Input:** Script text  
**Output:** Audio files

```python
audio_files = [
    {
        "segment_id": 0,
        "file_path": "/path/to/audio0.mp3",
        "duration": 5.2
    }
]
```

**Cần implement:**
- TTS engine (Google TTS, ElevenLabs, etc.)
- Chọn voice phù hợp
- Điều chỉnh speed/pitch
- Export audio files

**Status:** ❌ Chưa implement

---

### 5. Render Video (Video Composition)
**Input:** Script + Media + Audio  
**Output:** Final video file

```python
video_config = {
    "resolution": "1920x1080",
    "fps": 30,
    "quality": "high",
    "segments": [
        {
            "media": "/path/to/image1.jpg",
            "audio": "/path/to/audio0.mp3",
            "duration": 5.2
        }
    ]
}
```

**Cần implement:**
- Video composition engine (MoviePy/FFmpeg)
- Add transitions
- Add subtitles
- Add background music
- Export final video

**Status:** ❌ Chưa implement

---

## Current Status - Tab "Tổng Video Tự Động"

### Đã có:
- ✅ UI framework
- ✅ Test crawl articles
- ✅ Validation workflow (không cho render nếu chưa có script)

### Chưa có:
- ❌ Script generator thực
- ❌ Media finder
- ❌ Voice generator
- ❌ Video renderer

### Test Được Gì Hiện Tại:

1. **Test Crawl** → Hoạt động, crawl được articles
2. **Test Script** → Chỉ show mock, chưa tạo script thực
3. **Test Render** → Show warning, yêu cầu có script trước

---

## Next Steps

### Ưu tiên 1: Script Generator
```python
from app_newsflow_legacy.script_generation import ScriptGenerator

generator = ScriptGenerator()
script = generator.generate(
    article=article,
    style="TikTok",
    duration=60
)
```

### Ưu tiên 2: Media Finder
```python
from app_newsflow_legacy.media_finder import MediaFinder

finder = MediaFinder(api_key="...")
media = finder.find_media(
    keywords=["công nghệ", "AI"],
    count=5
)
```

### Ưu tiên 3: Voice Generator
```python
from app_newsflow_legacy.voice_generator import VoiceGenerator

voice = VoiceGenerator()
audio_file = voice.generate(
    text="Xin chào...",
    voice="vi-VN-female"
)
```

### Ưu tiên 4: Video Renderer
```python
from app_newsflow_legacy.video_renderer import VideoRenderer

renderer = VideoRenderer()
video_file = renderer.render(
    script=script,
    media=media_files,
    audio=audio_files,
    config=config
)
```

---

## Architecture Recommendation

```
app_newsflow_legacy/
├── pipeline/
│   ├── __init__.py
│   ├── crawl.py         # ✅ Có rồi
│   ├── script.py        # ❌ Cần tạo
│   ├── media.py         # ❌ Cần tạo
│   ├── voice.py         # ❌ Cần tạo
│   └── render.py        # ❌ Cần tạo
│
├── ui/
│   └── pages/
│       └── auto_video_publisher.py  # ✅ UI có rồi
│
└── config/
    └── pipeline_config.yaml  # ❌ Cần tạo
```

---

## Tóm Tắt

**Vấn đề bạn chỉ ra hoàn toàn đúng:**  
Không thể test render vì chưa có script, media, voice.

**Giải pháp đã apply:**  
- Thêm validation để block render nếu chưa có script
- Show message giải thích workflow đúng
- Hướng dẫn user phải làm đủ 5 bước

**Để hoàn thiện:**  
Cần implement 4 modules còn lại (script, media, voice, render).
