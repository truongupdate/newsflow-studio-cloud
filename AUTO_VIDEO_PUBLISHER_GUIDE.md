# Auto Video Publisher - Quick Reference

## What Was Done

✅ Integrated backend pipeline with UI
✅ Added "Auto Video Publisher" tab to the app (icon: ⚡)
✅ Created AI provider factory
✅ Connected all components

## How It Works

**Workflow**: Images → Analysis → Script → Video → Publish

1. **Collect**: Gather images from folder or URL
2. **Analyze**: AI analyzes image content
3. **Script**: Generate video script and narration
4. **Render**: Create video with images + audio
5. **Publish**: Upload to TikTok/YouTube/Facebook

## Usage

### Start the App
```bash
python -m app.main
```

### Create a Job
1. Navigate to "Auto Video Publisher" tab
2. Set source (folder/URL) and topic
3. Configure duration, platforms, and publishing options
4. Click "Bắt đầu"

### Monitor Jobs
- View all jobs in the table
- Check status and progress
- Use Retry/Stop buttons as needed

## Key Files

- **UI**: `app_newsflow_legacy/ui/pages/auto_video_publisher.py`
- **Pipeline**: `app/services/auto_publish/pipeline.py`
- **Factory**: `app/providers/factory.py`
- **Nav**: `app_newsflow_legacy/ui/windows/navigation.py`

## Configuration

Set environment variables (optional):
```bash
export AI_PROVIDER=openai  # or gemini, custom, local
export OPENAI_API_KEY=your_key
export GEMINI_API_KEY=your_key
```

## Status

🎉 **READY TO USE** - All components integrated and tested!
