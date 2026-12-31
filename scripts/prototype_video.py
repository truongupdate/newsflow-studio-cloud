"""End-to-end vertical-slice prototype: article -> script -> voice -> 9:16 video.

File: scripts/prototype_video.py
Purpose: Prove the full NewsFlow pipeline visually with ZERO API keys, at a
    quality level approaching real TikTok news channels (Kenh14-style). It turns
    a news article (built-in sample, --title/--content, or a --url) into a
    vertical 9:16 MP4 featuring:
      - a synthesized Vietnamese voiceover (edge-tts, free),
      - multiple image "scenes" with Ken Burns motion and crossfades,
      - word-synced burned-in captions with yellow keyword highlighting,
      - a branding overlay (badge + watermark + headline + lower-third),
      - optional ducked background music.

    This reuses the real pipeline's pure logic (subtitle splitter + verbatim
    guard + 9:16 crop math from app.services) so what you see maps onto the
    production phases 9 (voice), 10 (visual) and 11 (render).

Dependencies (all already installed, all free/offline except network for TTS):
    edge-tts, Pillow, requests, ffmpeg.

Usage:
    python scripts/prototype_video.py
    python scripts/prototype_video.py --url https://vnexpress.net/....html
    python scripts/prototype_video.py --images a.jpg,b.jpg,c.jpg
    python scripts/prototype_video.py --voice vi-VN-NamMinhNeural --music bg.mp3

Output:
    output/prototype/news_video.mp4  (+ thumbnail.jpg, scenes, overlay, subs.ass)
"""

from __future__ import annotations

import argparse
import asyncio
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Make the repo root importable so we can reuse the real pipeline's pure logic.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from app.services.render_service import build_subtitles  # noqa: E402
from app.services.script_service import max_consecutive_verbatim  # noqa: E402
from app.services.visual_service import compute_crop_box  # noqa: E402

# ---------------------------------------------------------------------------
# Configuration / constants
# ---------------------------------------------------------------------------

WIDTH, HEIGHT = 1080, 1920
FPS = 30
DEFAULT_VOICE = "vi-VN-HoaiMyNeural"  # free Vietnamese neural voice (female)
BRAND = "NEWSFLOW"  # use YOUR brand, never copy Kenh14's logo
WORDS_PER_CUE = 5
XFADE = 0.6          # crossfade duration between scenes (seconds)
MUSIC_VOLUME = 0.12  # background music gain, ducked under the voice
MAX_SCENES = 6
MIN_SCENE_SEC = 2.8
OUT_DIR = _REPO_ROOT / "output" / "prototype"

# Distinct gradient palettes used for offline (no-photo) scenes.
_GRADIENTS = [
    ((18, 28, 58), (6, 8, 16)),
    ((58, 18, 28), (16, 6, 8)),
    ((18, 48, 40), (6, 14, 12)),
    ((40, 30, 60), (12, 8, 20)),
]

# Vietnamese stopwords excluded from keyword highlighting.
_STOPWORDS = {
    "của", "và", "các", "một", "những", "được", "cho", "với", "đã", "là",
    "có", "trong", "khi", "này", "đó", "ra", "lại", "rằng", "thì", "mà",
    "the", "and", "for", "with", "that", "this",
}

SAMPLE_TITLE = "Người hùng đỡ bé gái rơi từ tầng 12 chung cư"
SAMPLE_CONTENT = (
    "Chiều qua, một bé gái 3 tuổi bất ngờ trèo ra lan can tầng 12 của một chung "
    "cư và rơi xuống. Đúng lúc đó, một nam thanh niên đi ngang qua đã lao tới, "
    "kịp thời đưa tay đỡ lấy em bé. Cú đỡ giúp bé gái thoát nạn trong gang tấc, "
    "chỉ bị xây xát nhẹ. Đoạn clip ghi lại khoảnh khắc này nhanh chóng lan truyền "
    "trên mạng xã hội, khiến cộng đồng xúc động và gọi anh là người hùng đời thực. "
    "Nhiều người cho rằng hành động dũng cảm của anh xứng đáng được khen thưởng."
)


# ---------------------------------------------------------------------------
# Step 1 — Article -> short-form script (rule-based, offline)
# ---------------------------------------------------------------------------


@dataclass
class Script:
    """A minimal TikTok-news script."""

    hook: str
    body: str
    ending: str
    title: str
    hashtags: list[str]
    keywords: list[str]

    @property
    def narration(self) -> str:
        """Full spoken text."""
        return f"{self.hook} {self.body} {self.ending}".strip()


def _sentences(text: str) -> list[str]:
    """Split text into trimmed sentences."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _extract_keywords(title: str, content: str, limit: int = 12) -> list[str]:
    """Pick salient keywords for caption highlighting (frequency-based)."""
    words = re.findall(r"\w+", f"{title} {content}".lower(), re.UNICODE)
    freq: dict[str, int] = {}
    for w in words:
        if len(w) >= 4 and w not in _STOPWORDS and not w.isdigit():
            freq[w] = freq.get(w, 0) + 1
    # Title words are always salient.
    title_words = {w for w in re.findall(r"\w+", title.lower()) if len(w) >= 4}
    ranked = sorted(freq, key=lambda w: (w in title_words, freq[w]), reverse=True)
    return ranked[:limit]


def build_script(title: str, content: str, *, target_words: int = 80) -> Script:
    """Build a punchy short-form script from an article (no AI needed).

    Lightweight stand-in for the production ScriptService: keeps the source
    language, adds a hook and a call-to-action, trims the body to a word budget,
    then checks the verbatim-overlap guard used by the real pipeline (Req 8.2).
    """
    hook = f"Khoảnh khắc gây bão mạng: {title.rstrip('.')}!"
    sents = _sentences(content)
    body_parts: list[str] = []
    word_total = 0
    for sent in sents:
        body_parts.append(sent)
        word_total += len(sent.split())
        if word_total >= target_words:
            break
    body = " ".join(body_parts)
    ending = "Bạn nghĩ sao về câu chuyện này? Để lại bình luận và theo dõi kênh nhé!"
    hashtags = [
        "#tinnong", "#tiktoknews", "#newsflow", "#viral", "#xuhuong",
        "#tintuc", "#mangxahoi", "#fyp", "#nguoihung", "#capnhat",
    ]
    keywords = _extract_keywords(title, content)
    script = Script(hook, body, ending, title, hashtags, keywords)

    overlap = max_consecutive_verbatim(content, script.narration)
    if overlap > 10:
        print(
            f"  [warn] script copies {overlap} consecutive words from the source "
            "(>10). The production AI ScriptService rewrites this away.",
            file=sys.stderr,
        )
    return script


# ---------------------------------------------------------------------------
# Step 2 — Script -> voiceover with timing (edge-tts, free)
# ---------------------------------------------------------------------------


@dataclass
class Span:
    """A spoken text span (word or sentence) and when it occurs (seconds)."""

    start: float
    end: float
    text: str


async def _synthesize(text: str, voice: str, out_mp3: Path) -> list[Span]:
    """Synthesize narration; capture word- or sentence-boundary timing.

    Several non-English neural voices emit ``SentenceBoundary`` instead of
    ``WordBoundary``; we accept either so captions stay in sync.
    """
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    spans: list[Span] = []
    with out_mp3.open("wb") as fh:
        async for chunk in communicate.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                fh.write(chunk["data"])
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                start = chunk["offset"] / 1e7  # 100-ns units -> seconds
                dur = chunk["duration"] / 1e7
                spans.append(Span(start, start + dur, chunk["text"]))
    return spans


def synth_voice(text: str, voice: str, out_mp3: Path) -> list[Span]:
    """Blocking wrapper around the async edge-tts synthesis."""
    return asyncio.run(_synthesize(text, voice, out_mp3))


def probe_duration(path: Path) -> float:
    """Return media duration in seconds via ffprobe (authoritative)."""
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True,
    )
    try:
        return float(out.stdout.decode().strip())
    except ValueError:
        return 0.0


# ---------------------------------------------------------------------------
# Step 3 — Timing -> subtitle cues (with keyword highlighting)
# ---------------------------------------------------------------------------


@dataclass
class Cue:
    """A timed subtitle line."""

    start: float
    end: float
    text: str


def cues_from_spans(spans: list[Span], words_per_cue: int = WORDS_PER_CUE) -> list[Cue]:
    """Group timed spans into readable, synced cues.

    Handles word-level spans (group by count) and sentence-level spans (split
    each sentence into chunks and distribute its time window evenly).
    """
    sentence_mode = any(len(s.text.split()) > words_per_cue for s in spans)
    cues: list[Cue] = []

    if not sentence_mode:
        for i in range(0, len(spans), words_per_cue):
            group = spans[i : i + words_per_cue]
            text = " ".join(s.text for s in group).strip()
            if text:
                cues.append(Cue(group[0].start, group[-1].end, text))
        return cues

    for span in spans:
        words = span.text.split()
        if not words:
            continue
        chunks = [words[i : i + words_per_cue] for i in range(0, len(words), words_per_cue)]
        window = max(span.end - span.start, 0.1)
        total = len(words)
        elapsed = span.start
        for idx, chunk in enumerate(chunks):
            share = len(chunk) / total
            end = span.end if idx == len(chunks) - 1 else elapsed + window * share
            cues.append(Cue(round(elapsed, 3), round(end, 3), " ".join(chunk)))
            elapsed = end
    return cues


def cues_fallback(text: str, duration: float) -> list[Cue]:
    """Fallback to the production subtitle splitter when no timing exists."""
    return [Cue(c.start, c.end, c.text) for c in build_subtitles(text, duration)]


# ---------------------------------------------------------------------------
# Step 4 — Visuals: real-photo scenes or gradient scenes + branding overlay
# ---------------------------------------------------------------------------


def _load_font(size: int, *, bold: bool = False) -> object:
    """Load a Unicode-capable system font (Arial), falling back to default."""
    from PIL import ImageFont

    candidates = (
        ["arialbd.ttf", "ARIALBD.TTF", "segoeuib.ttf"]
        if bold
        else ["arial.ttf", "ARIAL.TTF", "segoeui.ttf"]
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap(draw: object, text: str, font: object, max_w: int) -> list[str]:
    """Word-wrap text to a maximum pixel width."""
    words = text.split()
    lines: list[str] = []
    cur = ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w:  # type: ignore[attr-defined]
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def make_gradient_scene(out_png: Path, palette_index: int) -> None:
    """Render an opaque 1080x1920 gradient background scene (offline mode)."""
    from PIL import Image, ImageDraw

    top, bottom = _GRADIENTS[palette_index % len(_GRADIENTS)]
    img = Image.new("RGB", (WIDTH, HEIGHT), bottom)
    draw = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        t = y / HEIGHT
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b))
    img.save(out_png)


def prepare_photo(data: bytes, out_png: Path) -> bool:
    """Crop/resize a real photo to a 1080x1920 scene (reuses crop math).

    Returns True on success; rejects tiny/broken images.
    """
    import io

    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return False
    w, h = img.size
    if min(w, h) < 360:
        return False
    box = compute_crop_box(w, h)  # centered 9:16 crop (production logic)
    img = img.crop(box).resize((WIDTH, HEIGHT), Image.LANCZOS)
    img.save(out_png, quality=90)
    return True


def make_overlay(out_png: Path, title: str, source: str) -> None:
    """Render a transparent 1080x1920 branding overlay over the photo scenes.

    Top: red TIN NÓNG badge + brand watermark + headline.
    Bottom: legibility scrim + red-accented lower-third (source + datetime).
    The middle stays transparent for the photo and captions.
    """
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Top scrim for badge/headline contrast.
    for y in range(0, 560):
        a = int(170 * (1 - y / 560))
        draw.line([(0, y), (WIDTH, y)], fill=(0, 0, 0, a))

    # Bottom scrim for captions + lower-third.
    for y in range(HEIGHT - 760, HEIGHT):
        t = (y - (HEIGHT - 760)) / 760
        draw.line([(0, y), (WIDTH, y)], fill=(0, 0, 0, int(200 * t)))

    # TIN NÓNG badge.
    badge_font = _load_font(46, bold=True)
    badge_text = "  TIN NÓNG  "
    bw = draw.textlength(badge_text, font=badge_font)
    draw.rectangle([60, 110, 60 + bw + 20, 182], fill=(220, 38, 38, 255))
    draw.text((70, 122), badge_text, font=badge_font, fill=(255, 255, 255, 255))

    # Brand watermark (top-right) — YOUR brand, not Kenh14's.
    wm_font = _load_font(44, bold=True)
    wm_w = draw.textlength(BRAND, font=wm_font)
    draw.text((WIDTH - wm_w - 60, 122), BRAND, font=wm_font, fill=(255, 255, 255, 235))

    # Headline near the top.
    title_font = _load_font(70, bold=True)
    for i, line in enumerate(_wrap(draw, title, title_font, WIDTH - 140)[:4]):
        draw.text((70, 300 + i * 88), line, font=title_font, fill=(255, 255, 255, 255))

    # Lower-third bar.
    lt_font = _load_font(40, bold=False)
    draw.rectangle([0, HEIGHT - 150, WIDTH, HEIGHT - 60], fill=(0, 0, 0, 235))
    draw.rectangle([0, HEIGHT - 150, 16, HEIGHT - 60], fill=(220, 38, 38, 255))
    stamp = datetime.now().astimezone().strftime("%d/%m/%Y %H:%M")
    draw.text((44, HEIGHT - 138), f"{source}  •  {stamp}", font=lt_font, fill=(235, 235, 235, 255))

    img.save(out_png)


# ---------------------------------------------------------------------------
# Step 5 — ASS subtitles (styled + yellow keyword highlight, burned by ffmpeg)
# ---------------------------------------------------------------------------


def _ass_time(seconds: float) -> str:
    """Format seconds as ASS H:MM:SS.cs."""
    cs = int(round(seconds * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


# ASS inline tag fragments for the three per-word states.
_ACTIVE_TAG = r"{\fscx120\fscy120\c&H00FFFF&\3c&H103060&}"  # spoken now: pop + yellow
_KEYWORD_TAG = r"{\c&H00E5FF&}"  # salient keyword (always tinted)
_NORMAL_TAG = r"{\c&HFFFFFF&}"  # plain white
_RESET = r"{\r}"


def _word_times(words: list[str], start: float, end: float) -> list[tuple[float, float]]:
    """Distribute a cue window across words proportionally to their length."""
    weights = [max(len(w), 1) for w in words]
    total = sum(weights)
    span = max(end - start, 0.001)
    times: list[tuple[float, float]] = []
    elapsed = start
    for i, weight in enumerate(weights):
        wend = end if i == len(words) - 1 else elapsed + span * (weight / total)
        times.append((round(elapsed, 3), round(wend, 3)))
        elapsed = wend
    return times


def _render_word_line(words: list[str], active: int, keywords: set[str]) -> str:
    """Build the cue text with one word popped and keywords tinted."""
    parts: list[str] = []
    for i, word in enumerate(words):
        if i == active:
            parts.append(f"{_ACTIVE_TAG}{word}{_RESET}")
        elif word.lower().strip(".,!?;:") in keywords:
            parts.append(f"{_KEYWORD_TAG}{word}{_RESET}")
        else:
            parts.append(f"{_NORMAL_TAG}{word}{_RESET}")
    return " ".join(parts)


def write_ass(cues: list[Cue], out_ass: Path, keywords: set[str], *, word_pop: bool = True) -> None:
    """Write a styled ASS subtitle file with optional per-word pop highlighting.

    When ``word_pop`` is enabled, each cue emits one Dialogue event per word; the
    currently-spoken word is scaled up and turned yellow (karaoke-style), while
    salient keywords stay tinted throughout. Events within a cue do not overlap,
    so exactly one state shows at any moment.
    """
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {WIDTH}
PlayResY: {HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Arial,88,&H00FFFFFF,&H000000FF,&H00101010,&H64000000,-1,0,0,0,100,100,0,0,1,7,3,2,90,90,560,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for cue in cues:
        words = cue.text.replace("\n", " ").split()
        if not words:
            continue
        if not word_pop:
            text = _render_word_line(words, -1, keywords)
            lines.append(
                f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Caption,,0,0,0,,{text}"
            )
            continue
        for i, (wstart, wend) in enumerate(_word_times(words, cue.start, cue.end)):
            text = _render_word_line(words, i, keywords)
            lines.append(
                f"Dialogue: 0,{_ass_time(wstart)},{_ass_time(wend)},Caption,,0,0,0,,{text}"
            )
    out_ass.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# Step 6 — Compose with ffmpeg (multi-scene Ken Burns + xfade + overlay + audio)
# ---------------------------------------------------------------------------


def _run(cmd: list[str], cwd: Path) -> None:
    """Run a subprocess, raising with stderr tail on failure."""
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="ignore")[-1800:])


def _scene_durations(n: int, total: float) -> list[float]:
    """Even per-scene durations so that, with crossfades, the video == total."""
    if n <= 1:
        return [total]
    each = (total + (n - 1) * XFADE) / n
    each = max(each, MIN_SCENE_SEC)
    return [each] * n


_TRANSITIONS = ["fade", "slideup", "wipeleft", "fade", "slideright", "circleopen"]


def build_filtergraph(n: int, durations: list[float], *, has_music: bool) -> tuple[str, str]:
    """Build the ffmpeg ``-filter_complex`` string and the audio map label.

    Inputs order: scenes 0..n-1, voice (n), overlay (n+1), music (n+2, optional).
    """
    parts: list[str] = []
    frames = [max(int(round(d * FPS)), FPS) for d in durations]
    actual = [f / FPS for f in frames]

    for i in range(n):
        parts.append(
            f"[{i}:v]scale=2160:3840,"
            f"zoompan=z='min(zoom+0.0006,1.15)':d={frames[i]}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"s={WIDTH}x{HEIGHT}:fps={FPS},format=yuv420p,setsar=1[v{i}]"
        )

    if n == 1:
        last = "[v0]"
    else:
        acc = actual[0]
        prev = "[v0]"
        for i in range(1, n):
            offset = acc - XFADE
            trans = _TRANSITIONS[(i - 1) % len(_TRANSITIONS)]
            out = f"[x{i}]"
            parts.append(
                f"{prev}[v{i}]xfade=transition={trans}:duration={XFADE}:"
                f"offset={offset:.3f}{out}"
            )
            acc += actual[i] - XFADE
            prev = out
        last = prev

    voice_idx = n
    ovl_idx = n + 1
    parts.append(f"[{ovl_idx}:v]scale={WIDTH}:{HEIGHT},format=rgba,fps={FPS}[ovl]")
    parts.append(f"{last}[ovl]overlay=0:0:format=auto[vovl]")
    parts.append("[vovl]ass=subs.ass[vout]")

    if has_music:
        music_idx = n + 2
        parts.append(
            f"[{voice_idx}:a]volume=1.0[va];"
            f"[{music_idx}:a]volume={MUSIC_VOLUME}[ma];"
            f"[va][ma]amix=inputs=2:duration=first:normalize=0[aout]"
        )
        audio_map = "[aout]"
    else:
        audio_map = f"{voice_idx}:a"

    return ";".join(parts), audio_map


def render_video(
    scenes: list[str],
    voice: str,
    duration: float,
    out: str,
    cwd: Path,
    *,
    music: str | None = None,
) -> None:
    """Compose the final 9:16 MP4 (multi-scene Ken Burns + xfade + overlay)."""
    n = len(scenes)
    durations = _scene_durations(n, duration)
    filtergraph, audio_map = build_filtergraph(n, durations, has_music=bool(music))

    cmd: list[str] = ["ffmpeg", "-y"]
    for scene in scenes:
        cmd += ["-i", scene]
    cmd += ["-i", voice, "-loop", "1", "-i", "overlay.png"]
    if music:
        cmd += ["-i", music]
    cmd += [
        "-filter_complex", filtergraph,
        "-map", "[vout]", "-map", audio_map,
        "-t", f"{duration:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", out,
    ]
    _run(cmd, cwd)


def grab_thumbnail(video: str, out: str, cwd: Path, at: float = 2.0) -> None:
    """Grab a thumbnail frame at ``at`` seconds (Requirement 11.5)."""
    _run(["ffmpeg", "-y", "-ss", f"{at:.2f}", "-i", video, "-frames:v", "1", out], cwd)


# ---------------------------------------------------------------------------
# Optional: fetch article text + images from a URL (best-effort, no heavy deps)
# ---------------------------------------------------------------------------


def fetch_url(url: str) -> tuple[str, str, list[str], str]:
    """Best-effort title/content/image extraction from a news URL.

    Returns ``(title, content, image_urls, referer)``. Prefers an article's
    ``og:image`` (usually hotlink-allowed) and also collects ``src``/``data-src``
    candidates. ``referer`` is the page origin, sent when downloading images so
    CDNs with hotlink protection are more likely to serve the file.
    """
    from urllib.parse import urlparse

    import requests

    html = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text
    parsed = urlparse(url)
    referer = f"{parsed.scheme}://{parsed.netloc}/"

    title_m = re.search(r'<meta\s+property=["\']og:title["\']\s+content=["\'](.*?)["\']', html, re.I)
    if not title_m:
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    title = re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else "Tin tức"

    paras = re.findall(r"<p[^>]*>(.*?)</p>", html, re.S | re.I)
    cleaned = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", p)).strip() for p in paras]
    content = " ".join(p for p in cleaned if len(p) > 40)[:1400] or SAMPLE_CONTENT

    images: list[str] = []
    images += re.findall(r'<meta\s+property=["\']og:image["\']\s+content=["\'](.*?)["\']', html, re.I)
    pattern = r'(?:src|data-src)=["\'](https?://[^"\']+\.(?:jpg|jpeg|png|webp))'
    for m in re.findall(f"<img[^>]+{pattern}", html, re.I):
        if m not in images:
            images.append(m)
    return title, content, images[:16], referer


def fetch_images(urls: list[str], cwd: Path, *, want: int, referer: str = "") -> list[str]:
    """Download and prepare up to ``want`` real photos into 9:16 scenes."""
    import requests

    headers = {"User-Agent": "Mozilla/5.0"}
    if referer:
        headers["Referer"] = referer
    scenes: list[str] = []
    for url in urls:
        if len(scenes) >= want:
            break
        try:
            resp = requests.get(url, timeout=20, headers=headers)
        except Exception:
            continue
        if resp.status_code != 200 or "image" not in resp.headers.get("content-type", ""):
            continue
        name = f"scene_{len(scenes)}.jpg"
        if prepare_photo(resp.content, cwd / name):
            scenes.append(name)
    return scenes


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    """Run the full prototype pipeline and write the video."""
    parser = argparse.ArgumentParser(description="NewsFlow vertical-slice video prototype")
    parser.add_argument("--title", default=None, help="Article title")
    parser.add_argument("--content", default=None, help="Article body text")
    parser.add_argument("--url", default=None, help="Fetch title/content/images from a news URL")
    parser.add_argument("--images", default=None, help="Comma-separated local image paths")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="edge-tts voice id")
    parser.add_argument("--music", default=None, help="Optional background music file")
    parser.add_argument("--source", default="NewsFlow AI", help="Lower-third source label")
    parser.add_argument(
        "--no-word-pop",
        action="store_true",
        help="Disable per-word karaoke pop (show whole cue at once)",
    )
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    image_urls: list[str] = []
    referer = ""
    if args.url:
        print(f"[1/6] Fetching article + images from {args.url} ...")
        title, content, image_urls, referer = fetch_url(args.url)
        print(f"      found {len(image_urls)} candidate images")
    else:
        title = args.title or SAMPLE_TITLE
        content = args.content or SAMPLE_CONTENT

    print("[2/6] Building short-form script ...")
    script = build_script(title, content)
    print(f"      hook: {script.hook}")

    print(f"[3/6] Synthesizing voiceover ({args.voice}) ...")
    mp3 = OUT_DIR / "voice.mp3"
    spans = synth_voice(script.narration, args.voice, mp3)
    duration = probe_duration(mp3) or ((spans[-1].end if spans else 30.0) + 0.6)
    print(f"      {len(spans)} timed spans, {duration:.1f}s of audio")

    want = max(1, min(MAX_SCENES, int(duration // MIN_SCENE_SEC)))
    print(f"[4/6] Preparing visuals (up to {want} scenes) ...")
    scenes: list[str] = []
    if args.images:
        for i, p in enumerate(s.strip() for s in args.images.split(",") if s.strip()):
            try:
                if prepare_photo(Path(p).read_bytes(), OUT_DIR / f"scene_{i}.jpg"):
                    scenes.append(f"scene_{i}.jpg")
            except OSError:
                continue
    elif image_urls:
        scenes = fetch_images(image_urls, OUT_DIR, want=want, referer=referer)
    if not scenes:
        n = min(want, 3)
        for i in range(n):
            make_gradient_scene(OUT_DIR / f"scene_{i}.jpg", i)
            scenes.append(f"scene_{i}.jpg")
        print(f"      no photos available, using {n} gradient scenes")
    else:
        print(f"      using {len(scenes)} photo scenes")

    print("[5/6] Building captions + overlay, rendering with ffmpeg ...")
    cues = cues_from_spans(spans) if spans else cues_fallback(script.narration, duration)
    write_ass(
        cues,
        OUT_DIR / "subs.ass",
        {k.lower() for k in script.keywords},
        word_pop=not args.no_word_pop,
    )
    make_overlay(OUT_DIR / "overlay.png", title, args.source)
    render_video(scenes, "voice.mp3", duration, "news_video.mp4", OUT_DIR, music=args.music)

    print("[6/6] Grabbing thumbnail ...")
    grab_thumbnail("news_video.mp4", "thumbnail.jpg", OUT_DIR)

    out = OUT_DIR / "news_video.mp4"
    print(f"\nDone. Video: {out}")
    print(f"Caption: {script.hook}\nHashtags: {' '.join(script.hashtags)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
