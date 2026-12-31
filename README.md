# NewsFlow AI Desktop

Automated news-to-video pipeline: crawl news sources, score and fact-check articles, generate
scripts, voiceovers, and visuals, render vertical (9:16) videos, and publish to multiple platforms
with analytics tracking.

## Status

Under active development. See `.kiro/specs/newsflow-ai/` for the requirements, design, and task plan.

## Tech stack

- Python 3.12+
- PySide6 (desktop UI)
- SQLAlchemy 2.0 + SQLite + Alembic (persistence)
- httpx, feedparser, trafilatura, newspaper3k (crawl/extract)
- OpenAI / Gemini / Claude (AI), ElevenLabs / Vbee / FPT (TTS)
- FFmpeg + MoviePy (video)
- PyInstaller (packaging)

## Development setup

```bash
# Create and activate a virtual environment (Python 3.12+)
py -3.12 -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate    # macOS/Linux

# Install dependencies
pip install -r requirements-dev.txt

# Copy environment template and fill in keys
copy .env.example .env         # Windows
# cp .env.example .env          # macOS/Linux
```

## Quality gates

```bash
ruff check app
mypy app --strict
pytest --cov=app
```

## Project layout

```
app/
  core/         configuration, logging, settings, exceptions, constants
  database/     engine, session, models, migrations
  repositories/ generic + per-entity data access
  services/     business logic + external provider adapters
  workers/      QThread workers bridging async services to the UI
  ui/           MainWindow, pages, widgets, theme engine
tests/          unit, integration, fixtures
docs/           commit logs and reports
scripts/        build and tooling
```

## Requirements

- FFmpeg and ffprobe must be installed and on `PATH` for voice/render features.

## License

Proprietary. All rights reserved.
