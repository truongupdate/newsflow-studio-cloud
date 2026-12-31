# 🤖 AI Script Generator

Automatically generate professional video scripts using AI (OpenAI GPT-4).

## Features

### 1. AI Script Generation
- Generate scripts from any topic
- Multiple content types: story, news, tutorial, funny, educational, product reviews
- Customizable tone, duration, target audience
- Structured output: hook, main content, key points, CTA

### 2. Pre-built Templates
8 proven script templates:
- **Viral Hook** - Attention-grabbing viral format
- **Story Arc** - Classic narrative structure
- **Tutorial 3 Steps** - Quick how-to format
- **Top 5 List** - Numbered list format
- **Problem Solution** - Problem-agitate-solve
- **Reddit Reaction** - React to Reddit posts
- **Product Showcase** - Product review structure
- **Before After** - Transformation story

### 3. Script Improvement
- AI-powered script editing
- Get feedback and improvements
- Compare original vs improved

### 4. Automated Workflow
- Topic → Script → Video (coming soon)
- Reddit post → Video (coming soon)
- Batch video creation

## Setup

### 1. Install Dependencies
```bash
pip install openai python-dotenv streamlit
```

### 2. Get OpenAI API Key
1. Go to https://platform.openai.com/api-keys
2. Create a new API key
3. Copy the key (starts with `sk-...`)

### 3. Configure API Key

**Option A: Environment Variable (Recommended)**
```bash
# Windows (PowerShell)
$env:OPENAI_API_KEY="sk-your-key-here"

# Linux/Mac
export OPENAI_API_KEY="sk-your-key-here"
```

**Option B: .env File**
```bash
# Create .env file
echo OPENAI_API_KEY=sk-your-key-here > .env
```

## Usage

### Web Interface (Streamlit)

```bash
streamlit run streamlit_app.py
```

Navigate to: **🤖 AI Script Generator**

### Python API

```python
from app.services.ai_script import AIScriptGenerator

# Initialize
generator = AIScriptGenerator()

# Generate script
result = generator.generate_script(
    topic="How to learn Python in 30 days",
    content_type="educational",
    duration_seconds=60,
    tone="engaging"
)

print(result["full_script"])
```

### Using Templates

```python
from app.services.ai_script import ScriptTemplates

# List templates
templates = ScriptTemplates.list_templates()

# Get template
template = ScriptTemplates.get_template("tutorial_3_steps")

# Fill template
script = ScriptTemplates.fill_template(
    "tutorial_3_steps",
    skill_name="video editing",
    benefit="10x faster",
    step1="Use keyboard shortcuts",
    step2="Create presets",
    step3="Use adjustment layers"
)
```

### Reddit to Video

```python
result = generator.generate_from_reddit_post(
    post_title="I quit my job to become a content creator",
    post_url="https://reddit.com/r/...",
    subreddit="contentcreation",
    content_type="story"
)
```

## Examples

Run examples:
```bash
python examples/ai_script_examples.py
```

## Script Structure

Generated scripts include:

- **HOOK** - First 3-5 seconds, attention-grabbing opening
- **MAIN CONTENT** - Core script with natural speaking patterns
- **KEY POINTS** - Bullet-point summary
- **CTA** - Call to action for engagement

## Content Types

| Type | Best For | Tone |
|------|----------|------|
| `story` | Personal narratives | Engaging |
| `news` | Factual information | Authoritative |
| `tutorial` | How-to content | Clear, actionable |
| `funny` | Entertainment | Humorous |
| `educational` | Teaching concepts | Informative |
| `product_review` | Product reviews | Honest |

## Pricing

OpenAI API pricing (as of 2024):
- GPT-4o-mini: $0.15 / 1M input tokens, $0.60 / 1M output tokens
- GPT-4o: $5 / 1M input tokens, $15 / 1M output tokens

Average script generation:
- Input: ~500 tokens
- Output: ~400 tokens
- Cost per script: ~$0.001 (gpt-4o-mini) or ~$0.008 (gpt-4o)

**Budget-friendly:** Use `gpt-4o-mini` for most scripts. Quality is excellent.

## Tips for Best Results

1. **Be Specific** - "How to fix a leaky faucet" vs "plumbing tips"
2. **Set Context** - Use `additional_context` for specific requirements
3. **Right Duration** - 30s for TikTok, 60s for YouTube Shorts, 90s+ for full videos
4. **Match Tone to Platform** - Casual for TikTok, professional for LinkedIn
5. **Iterate** - Use "Improve Script" feature to refine output

## Automated Workflow (Coming Soon)

Full automation:
```python
from app.services.video_workflow import AutoVideoWorkflow

workflow = AutoVideoWorkflow(ai_generator, video_generator)

# Topic → Script → Video
result = workflow.create_video_from_topic(
    topic="5 Python Tips for Beginners",
    content_type="tutorial",
    duration_seconds=60
)

print(f"Video created: {result['video_path']}")
```

## Troubleshooting

**"OpenAI API key not configured"**
- Set `OPENAI_API_KEY` environment variable
- Or pass `api_key` to `AIScriptGenerator(api_key="sk-...")`

**"Rate limit exceeded"**
- You hit OpenAI's rate limit
- Wait a minute or upgrade your API plan

**"Script is too short/long"**
- Adjust `duration_seconds` parameter
- 1 second ≈ 2.5 words of script

## Architecture

```
app/services/ai_script/
├── generator.py       # Main AI generator
├── templates.py       # Pre-built templates
└── __init__.py

app/services/
└── video_workflow.py  # Automated workflows

app/ui/
└── ai_script_page.py  # Streamlit UI

streamlit_app.py       # Web app entry point
examples/              # Usage examples
```

## License

Part of the NewsFlow AI project.
