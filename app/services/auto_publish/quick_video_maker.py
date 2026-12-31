"""One-click Major-Media Short News Video Generator.

End-to-end headless generator used both by the Web Dashboard ("Tạo Video Ngay")
and CLI verification:
  1. Uses EditorialRadar to pick the top viral single-story article (or a user-picked URL).
  2. Extracts full article body + real photos via ArticleCollector (never mixes 2 stories).
  3. Generates a fast-paced VTV24/TheAnh28-style script via Gemini (or configured AI provider),
     strictly enforcing: no cliché hooks, no interactive question endings, concrete facts only.
  4. Synthesizes Vietnamese narration via Edge TTS (or configured voice) at +8% newsroom pace.
  5. Renders vertical 720x1280 MP4 via shared RenderService with 2.5s fast-cut pacing,
     Ken Burns motion, word-highlighted subtitles, progress bar, and custom channel accent color.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import AppConfig
from app.services.auto_publish.collectors import ArticleCollector
from app.services.auto_publish.editorial_radar import (
    MAJOR_MEDIA_EDITING_PRESET,
    RankedArticle,
    scan_trending_articles,
)
from app.services.auto_publish.narration_sanitizer import sanitize_narration_text
from app.services.auto_publish.render_spec_builder import build_render_spec
from app.services.auto_publish.script_generator import ScriptGenerator
from app.services.auto_publish.shared_render_service import (
    get_shared_render_service,
    get_video_studio_output_dir,
)
from app.ui._auto_publish_backend import _build_ai_provider

logger = logging.getLogger(__name__)
ROOT_DIR = Path(__file__).resolve().parents[3]

_SPEECH_ABBREV_MAP: tuple[tuple[str, str], ...] = (
    (r"\bTP\.?\s*HCM\b", "Thành phố Hồ Chí Minh"),
    (r"\bTPHCM\b", "Thành phố Hồ Chí Minh"),
    (r"\bUBND\b", "Ủy ban nhân dân"),
    (r"\bHĐND\b", "Hội đồng nhân dân"),
    (r"\bMTTQ\b", "Mặt trận Tổ quốc"),
    (r"\bCSGT\b", "Cảnh sát giao thông"),
    (r"\bPCCC\b", "Phòng cháy chữa cháy"),
    (r"\bBHXH\b", "Bảo hiểm xã hội"),
    (r"\bBHYT\b", "Bảo hiểm y tế"),
    (r"\bVNĐ\b", "đồng"),
    (r"\bVND\b", "đồng"),
    (r"\bUSD\b", "đô la Mỹ"),
    (r"\bLHQ\b", "Liên Hợp Quốc"),
    (r"\bkm/h\b", "ki lô mét trên giờ"),
    (r"/tháng\b", " mỗi tháng"),
    (r"/năm\b", " mỗi năm"),
    (r"/ngày\b", " mỗi ngày"),
    (r"/giờ\b", " mỗi giờ"),
)


def _prepare_fluid_speech_text(text: str) -> str:
    """Normalize abbreviations, dates, and punctuation so TTS reads smoothly in human clauses."""
    out = sanitize_narration_text(text)
    if not out:
        return ""
    for pat, repl in _SPEECH_ABBREV_MAP:
        out = re.sub(pat, repl, out, flags=re.IGNORECASE)
    # Natural spoken Vietnamese dates: 31/3/2027 -> ngày 31 tháng 3 năm 2027
    out = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", r"\1 tháng \2 năm \3", out)
    out = re.sub(r"\b(\d{1,2})/(\d{4})\b", r"tháng \1 năm \2", out)
    # Replace choppy dashes/colons/parentheses with natural breathing commas
    out = re.sub(r"\s*[—–\-]{1,2}\s+", ", ", out)
    out = re.sub(r":\s+", ", ", out)
    out = re.sub(r"[()\[\]\"“”]", "", out)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def _master_voice_track(raw_path: Path, out_path: Path, *, tempo: float = 1.0) -> Path:
    """Run broadcast voice mastering via FFmpeg: trim awkward dead-air + warm EQ + smooth compression + -14 LUFS."""
    if not raw_path.exists():
        return raw_path
    tempo_filter = f"atempo={max(0.8, min(1.5, tempo)):.2f}," if abs(tempo - 1.0) > 0.02 else ""
    af = (
        f"{tempo_filter}"
        "highpass=f=85,"
        "silenceremove=stop_periods=-1:stop_duration=0.35:stop_threshold=-38dB:leave_silence=0.16,"
        "equalizer=f=210:t=q:w=1.2:g=2.2,"
        "equalizer=f=3200:t=q:w=1.4:g=1.8,"
        "acompressor=threshold=-18dB:ratio=2.4:attack=12:release=110:makeup=2,"
        "loudnorm=I=-14:TP=-1.2:LRA=7"
    )
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(raw_path),
                "-af",
                af,
                "-ar",
                "44100",
                "-ac",
                "1",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 2048:
            return out_path
    except Exception as exc:
        logger.debug("Voice mastering skipped: %s", exc)
    return raw_path


def _ensure_default_news_bgm() -> Path | None:
    """Generate & cache a subtle, warm, copyright-free ambient newsroom pulse BGM (60s WAV)."""
    bgm_path = ROOT_DIR / "data" / "assets" / "news_bgm_ambient.wav"
    if bgm_path.exists() and bgm_path.stat().st_size > 50_000:
        return bgm_path
    try:
        import wave
        import numpy as np

        bgm_path.parent.mkdir(parents=True, exist_ok=True)
        sr = 22050
        dur = 60.0
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False, dtype=np.float32)

        # Warm soft minor-9th newsroom pad (D2, A2, F3, C4) with slow breathing swell
        pad = (
            0.30 * np.sin(2.0 * np.pi * 73.42 * t)
            + 0.22 * np.sin(2.0 * np.pi * 110.00 * t)
            + 0.16 * np.sin(2.0 * np.pi * 174.61 * t)
            + 0.10 * np.sin(2.0 * np.pi * 261.63 * t)
        )
        swell = 0.65 + 0.35 * np.sin(2.0 * np.pi * 0.125 * t)

        # Subtle muted news-ticker low pulse (116 BPM -> 1.933 beats/sec)
        beat_phase = (t * 1.9333) % 1.0
        pulse_env = np.exp(-beat_phase * 14.0)
        pulse = 0.26 * np.sin(2.0 * np.pi * 98.0 * t) * pulse_env

        mix = (pad * swell + pulse) * 0.26
        # Gentle 1s fade-in and fade-out
        fade = int(sr * 1.0)
        mix[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        mix[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
        pcm = np.clip(mix * 32767.0, -32767.0, 32767.0).astype(np.int16)

        with wave.open(str(bgm_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
        return bgm_path
    except Exception as exc:
        logger.debug("Procedural BGM generation failed: %s", exc)
        return None


def _split_api_keys(raw: str) -> list[str]:
    seen: list[str] = []
    for part in re.split(r"[\s,;]+", str(raw or "").strip()):
        k = part.strip()
        if k and k not in seen:
            seen.append(k)
    return seen


class _RotatingAiProvider:
    """Try multiple API keys / providers sequentially so rate limits (429) never stall."""

    def __init__(self, candidates: list[tuple[str, Any]]) -> None:
        self._candidates = candidates

    def _call_one(self, provider: Any, method: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(provider, method, None)
        if not callable(fn):
            raise AttributeError(method)
        res = fn(*args, **kwargs)
        if isinstance(res, str):
            res = re.sub(r"<think>[\s\S]*?</think>", "", res, flags=re.IGNORECASE).strip()
        elif isinstance(getattr(res, "text", None), str):
            res.text = re.sub(r"<think>[\s\S]*?</think>", "", res.text, flags=re.IGNORECASE).strip()
        return res

    def __getattr__(self, name: str) -> Any:
        if not self._candidates:
            raise AttributeError(name)
        first = self._candidates[0][1]
        attr = getattr(first, name)
        if not callable(attr):
            return attr

        def _dispatch(*args: Any, **kwargs: Any) -> Any:
            last_exc: Exception | None = None
            for label, prov in self._candidates:
                try:
                    return self._call_one(prov, name, *args, **kwargs)
                except Exception as exc:
                    last_exc = exc
                    logger.warning("AI provider %s failed (%s), rotating to next key...", label, exc)
            if last_exc is not None:
                raise last_exc
            raise RuntimeError("No AI provider candidates configured.")

        return _dispatch


def _resolve_ai_provider():
    cfg = AppConfig.load()
    preferred = (os.getenv("AI_PROVIDER", "") or getattr(cfg, "ai_provider", "") or "auto").strip().lower()
    gemini_keys = _split_api_keys(os.getenv("GEMINI_API_KEY", "") or (cfg.secrets.gemini_api_key or ""))
    groq_keys = _split_api_keys(os.getenv("GROQ_API_KEY", "") or (cfg.secrets.groq_api_key or ""))
    compat_keys = _split_api_keys(os.getenv("OPENAI_COMPATIBLE_API_KEY", "") or (cfg.secrets.openai_compatible_api_key or ""))

    gemini_model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.1-flash-lite"
    groq_model = os.getenv("GROQ_MODEL", "").strip() or "qwen/qwen3.8-27b"

    candidates: list[tuple[str, Any]] = []
    gem_provs: list[tuple[str, Any]] = []
    if gemini_keys:
        from app.providers.gemini_provider import GeminiProvider

        for idx, k in enumerate(gemini_keys, 1):
            gem_provs.append((f"gemini#{idx}:{gemini_model}", GeminiProvider(k, model=gemini_model)))

    groq_provs: list[tuple[str, Any]] = []
    if groq_keys:
        from app.providers.custom_ai_provider import CustomAiProvider

        for idx, k in enumerate(groq_keys, 1):
            groq_provs.append(
                (
                    f"groq#{idx}:{groq_model}",
                    CustomAiProvider(
                        endpoint="https://api.groq.com/openai/v1",
                        api_key=k,
                        model=groq_model,
                    ),
                )
            )

    if preferred == "groq":
        candidates.extend(groq_provs)
        candidates.extend(gem_provs)
    elif preferred in {"openai_compatible", "custom"} and compat_keys:
        from app.providers.custom_ai_provider import CustomAiProvider

        base_url = (getattr(cfg, "openai_compatible_base_url", "") or "https://api.groq.com/openai/v1").strip()
        model = (getattr(cfg, "openai_compatible_model", "") or groq_model).strip()
        for idx, k in enumerate(compat_keys, 1):
            candidates.append((f"compat#{idx}:{model}", CustomAiProvider(endpoint=base_url, api_key=k, model=model)))
        candidates.extend(gem_provs)
        candidates.extend(groq_provs)
    else:
        candidates.extend(gem_provs)
        candidates.extend(groq_provs)

    if candidates:
        return _RotatingAiProvider(candidates)
    return _build_ai_provider(cfg)


def _probe_audio_duration(path: Path) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            text=True,
            timeout=15,
        ).strip()
        val = float(out)
        if val > 0:
            return val
    except Exception:
        pass
    try:
        from moviepy.editor import AudioFileClip

        clip = AudioFileClip(str(path))
        dur = float(clip.duration or 0.0)
        clip.close()
        if dur > 0:
            return dur
    except Exception:
        pass
    return 35.0


def _synthesize_voice(text: str, *, voice: str, speed_pct: int, out_path: Path) -> tuple[Path, list[dict[str, Any]]]:
    """Synthesize fluid narration + broadcast voice mastering (smooth EQ, -14 LUFS, zero dead air)."""
    clean_text = _prepare_fluid_speech_text(text)
    if not clean_text:
        raise ValueError("Kịch bản rỗng, không thể tạo giọng đọc.")

    voice_spec = (voice or "edge:vi-VN-HoaiMyNeural").strip()
    rate_delta = max(-30, min(40, int(speed_pct or 108) - 100))
    rate_str = f"{rate_delta:+d}%"
    errors: list[str] = []

    def _try_edge(edge_voice_name: str) -> tuple[Path, list[dict[str, Any]]] | None:
        try:
            import edge_tts

            cues: list[dict[str, Any]] = []

            async def _run_edge() -> None:
                comm = edge_tts.Communicate(clean_text, voice=edge_voice_name, rate=rate_str)
                words_buf: list[tuple[float, float, str]] = []
                with out_path.open("wb") as fh:
                    async for chunk in comm.stream():
                        ctype = chunk.get("type")
                        if ctype == "audio":
                            fh.write(chunk["data"])
                        elif ctype == "WordBoundary":
                            start_s = float(chunk.get("offset", 0)) / 10_000_000.0
                            dur_s = float(chunk.get("duration", 0)) / 10_000_000.0
                            word = str(chunk.get("text") or "").strip()
                            if word:
                                words_buf.append((start_s, start_s + max(0.08, dur_s), word))
                chunk_size = 5
                for i in range(0, len(words_buf), chunk_size):
                    grp = words_buf[i : i + chunk_size]
                    if grp:
                        cues.append(
                            {
                                "index": len(cues) + 1,
                                "start": grp[0][0],
                                "end": grp[-1][1],
                                "text": " ".join(w[2] for w in grp),
                            }
                        )

            asyncio.run(_run_edge())
            if out_path.exists() and out_path.stat().st_size > 1024:
                return out_path, cues
        except Exception as exc:
            errors.append(f"edge({edge_voice_name}): {exc}")
            logger.warning("Edge TTS failed (%s): %s", edge_voice_name, exc)
        return None

    def _try_runtime(target_voice: str) -> tuple[Path, list[dict[str, Any]]] | None:
        try:
            if target_voice.startswith("nghitts:"):
                os.environ["NGHITTS_ENABLED"] = "1"
            from app.core.services.tts_provider_system import make_tts_runtime_provider

            wav_out = out_path.with_suffix(".wav")
            provider = make_tts_runtime_provider(
                preferred_provider=target_voice.split(":", 1)[0] if ":" in target_voice else "",
                nghitts_enabled=target_voice.startswith("nghitts:"),
            )
            provider.synthesize(
                clean_text,
                voice=target_voice,
                speed=max(0.7, min(1.4, speed_pct / 100.0)),
                output_path=str(wav_out),
            )
            if wav_out.exists() and wav_out.stat().st_size > 1024:
                return wav_out, []
        except Exception as exc:
            errors.append(f"runtime({target_voice}): {exc}")
            logger.warning("Runtime TTS failed (%s): %s", target_voice, exc)
        return None

    def _try_gtts() -> tuple[Path, list[dict[str, Any]]] | None:
        try:
            from gtts import gTTS

            mp3_out = out_path.with_suffix(".mp3")
            gTTS(text=clean_text, lang="vi", slow=False).save(str(mp3_out))
            if mp3_out.exists() and mp3_out.stat().st_size > 1024:
                return mp3_out, []
        except Exception:
            pass
        # Zero-dependency fallback: direct chunked Google TTS endpoint via httpx
        try:
            import httpx
            from urllib.parse import quote_plus

            chunks: list[str] = []
            buf = ""
            for sentence in re.split(r"(?<=[.!?,;])\s+", clean_text):
                if len(buf) + len(sentence) + 1 <= 170:
                    buf = (buf + " " + sentence).strip()
                else:
                    if buf:
                        chunks.append(buf)
                    buf = sentence[:170]
            if buf:
                chunks.append(buf)

            mp3_out = out_path.with_suffix(".mp3")
            with mp3_out.open("wb") as fh:
                for ch in chunks:
                    url = (
                        "https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob"
                        f"&tl=vi&q={quote_plus(ch)}"
                    )
                    r = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15.0)
                    r.raise_for_status()
                    fh.write(r.content)
            if mp3_out.exists() and mp3_out.stat().st_size > 1024:
                return mp3_out, []
        except Exception as exc:
            errors.append(f"gtts_http: {exc}")
        return None

    if voice_spec.startswith("gtts"):
        res = _try_gtts()
        if res:
            return res
        res = _try_runtime("nghitts:banmai")
        if res:
            return res
    elif voice_spec.startswith("edge:") or voice_spec.endswith("Neural"):
        edge_name = voice_spec.split(":", 1)[1] if voice_spec.startswith("edge:") else voice_spec
        res = _try_edge(edge_name)
        if res:
            return res
        res = _try_gtts()
        if res:
            return res
        for fb in ("nghitts:banmai", "omnivoice:clone:the-anh-28-nu"):
            res = _try_runtime(fb)
            if res:
                return res
    else:
        res = _try_runtime(voice_spec)
        if res:
            return res
        res = _try_gtts()
        if res:
            return res
        for fb_edge in ("vi-VN-HoaiMyNeural",):
            res = _try_edge(fb_edge)
            if res:
                return res
            return res

    raise RuntimeError("Mọi bộ TTS đều thất bại: " + " | ".join(errors[:4]))


def _enforce_strict_editorial_script(raw_script: str, title: str, summary: str) -> str:
    """Enforce user rules: no cliché hooks, no interactive question endings, clean punctuation."""
    text = re.sub(r"\s+", " ", str(raw_script or "")).strip()
    if not text:
        text = f"{title}. {summary}".strip()

    # Strip banned AI/cliché prefixes
    banned_starts = (
        r"^(?:dạ|vâng|xin chào(?: các bạn)?|dưới đây là|theo yêu cầu(?: của bạn)?|"
        r"thông tin mới nhất về|vụ việc .*? đang gây sốt|sự việc .*? đang thu hút)[^.!?]*[.!?]\s*"
    )
    text = re.sub(banned_starts, "", text, flags=re.IGNORECASE).strip()

    # Strip trailing interactive question if any slipped through
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    while len(sentences) > 2 and (
        sentences[-1].endswith("?")
        or any(
            kw in sentences[-1].casefold()
            for kw in ("bạn nghĩ sao", "theo bạn", "ý kiến của bạn", "bình luận bên dưới", "follow kênh")
        )
    ):
        sentences.pop()

    # Merge dangling short transition fragments (e.g. "Cụ thể, ngay sau khi kết thúc...") into the next sentence
    _connector_re = re.compile(
        r"^(?:Cụ thể|Đáng chú ý|Theo đó|Ngay sau đó|Không dừng lại ở đó|Tuy nhiên),\s+",
        re.IGNORECASE,
    )
    _prep_lower_re = re.compile(r"^(Tại|Trong|Khi|Ở|Trên|Sau|Với|Từ|Để|Các|Những|Nhiều|Người)\b")
    merged: list[str] = []
    i = 0
    while i < len(sentences):
        cur = sentences[i]
        if (
            i + 1 < len(sentences)
            and _connector_re.match(cur)
            and len(cur.split()) <= 14
            and cur.endswith(".")
        ):
            nxt = sentences[i + 1]
            nxt = _prep_lower_re.sub(lambda m: m.group(1).lower(), nxt, count=1)
            merged.append(f"{cur[:-1].rstrip()}, {nxt}")
            i += 2
            continue
        merged.append(cur)
        i += 1
    return " ".join(merged).strip()


def _unique_valid_images(images: list[Path]) -> list[Path]:
    """Deduplicate identical image bytes and drop tiny icons/thumbnails (< 320x200)."""
    import hashlib
    from PIL import Image

    seen_hashes: set[str] = set()
    unique: list[Path] = []
    for src in images:
        try:
            data = src.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen_hashes:
                continue
            with Image.open(src) as im:
                w, h = im.size
            if w < 320 or h < 200:
                continue
            seen_hashes.add(digest)
            unique.append(src)
        except Exception:
            continue
    return unique


def _sharpen_editorial_images(images: list[Path], out_dir: Path) -> list[Path]:
    """Deduplicate, Lanczos-upscale, and subtly sharpen article photos so cover_crop never looks blurry."""
    import hashlib
    from PIL import Image, ImageEnhance, ImageFilter

    seen_hashes: set[str] = set()
    out: list[Path] = []
    for idx, src in enumerate(images):
        try:
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            if digest in seen_hashes:
                continue
            with Image.open(src) as im:
                im = im.convert("RGB")
                w, h = im.size
                if w < 320 or h < 200:
                    continue
                seen_hashes.add(digest)
                # Preserve native dimensions on small images so render_backend shows them in crisp compact mode,
                # and only Lanczos-upscale high-res images (>= 800x680) for full-screen cover_crop.
                if w >= 800 and h >= 680 and h < 1280:
                    scale = 1280.0 / max(1, h)
                    new_w = max(720, int(round(w * scale)))
                    im = im.resize((new_w, 1280), Image.Resampling.LANCZOS)
                im = im.filter(ImageFilter.UnsharpMask(radius=1.0, percent=105, threshold=2))
                im = ImageEnhance.Contrast(im).enhance(1.04)
                dst = out_dir / f"hd_{idx:02d}_{src.stem}.jpg"
                im.save(dst, quality=95, subsampling=0)
                out.append(dst)
        except Exception:
            out.append(src)
    return out or images


def _create_fallback_editorial_slide(title: str, source: str, out_dir: Path, accent_hex: str) -> Path:
    """Create a clean editorial background image if an article has zero downloadable photos."""
    from PIL import Image, ImageDraw

    w, h = 720, 1280
    img = Image.new("RGB", (w, h), (16, 18, 26))
    draw = ImageDraw.Draw(img)
    try:
        r, g, b = int(accent_hex[1:3], 16), int(accent_hex[3:5], 16), int(accent_hex[5:7], 16)
    except Exception:
        r, g, b = 192, 39, 70
    for y in range(h):
        alpha = y / h
        cr = int(14 + r * 0.22 * (1 - alpha))
        cg = int(16 + g * 0.18 * (1 - alpha))
        cb = int(24 + b * 0.22 * (1 - alpha))
        draw.line([(0, y), (w, y)], fill=(cr, cg, cb))
    target = out_dir / f"editorial_bg_{uuid.uuid4().hex[:8]}.jpg"
    img.save(target, quality=92)
    return target


def generate_major_media_video(
    *,
    article_url: str = "",
    article_hint: dict[str, Any] | None = None,
    voice: str = "",
    accent_color: str = "#C02746",
    channel_label: str = "TIN NÓNG 24H",
    scene_cut_seconds: float = 2.5,
    voice_speed: int = 108,
    target_seconds: int = 38,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Generate 1 complete vertical 9:16 news video modeled on major VN media channels."""
    t0 = time.monotonic()
    picked: RankedArticle | None = None
    url = (article_url or "").strip()

    work_dir = Path(tempfile.mkdtemp(prefix="major_media_vid_"))
    collector = ArticleCollector(media_dir=work_dir)
    images: list[Path] = []
    article: dict[str, Any] = {}

    if not url:
        candidates = scan_trending_articles(limit=15)
        if not candidates:
            raise RuntimeError("Không quét được bài báo nào từ các nguồn RSS.")
        for cand in candidates:
            c = ArticleCollector(media_dir=work_dir)
            imgs = _unique_valid_images(c.collect(cand.url))
            art = c.article or {}
            body_len = len(str(art.get("body") or ""))
            if len(imgs) >= 3 and body_len >= 220:
                picked = cand
                url = cand.url
                article_hint = cand.to_dict()
                images = imgs
                article = art
                break
        if not url:
            for cand in candidates:
                c = ArticleCollector(media_dir=work_dir)
                imgs = _unique_valid_images(c.collect(cand.url))
                art = c.article or {}
                body_len = len(str(art.get("body") or ""))
                if len(imgs) >= 2 and body_len >= 220:
                    picked = cand
                    url = cand.url
                    article_hint = cand.to_dict()
                    images = imgs
                    article = art
                    break
        if not url:
            picked = next((a for a in candidates if a.image_url), candidates[0])
            url = picked.url
            article_hint = picked.to_dict()
            images = collector.collect(url)
            article = collector.article or {}
    else:
        images = collector.collect(url, strict_direct=True)
        article = collector.article or {}
        logger.info(
            "[DirectURL] article_url=%s | title=%s | body_len=%d | images=%d | source=%s",
            url,
            str(article.get("title") or "")[:80],
            len(str(article.get("body") or "")),
            len(images),
            str(article.get("extract_source") or "unknown"),
        )
        if not article or not str(article.get("title") or "").strip():
            raise RuntimeError(f"Không trích xuất được bài báo chính từ URL: {url}")

    title = str(article.get("title") or (article_hint or {}).get("title") or "").strip()
    if not title or "tin nóng trong ngày" in title.casefold():
        raise RuntimeError(f"Tiêu đề bài báo không hợp lệ hoặc bị generic cho URL: {url}")
    summary = str(article.get("summary") or (article_hint or {}).get("summary") or "").strip()
    body = str(article.get("body") or summary).strip()
    if url and (len(body) < 180 or "chờ cung cấp thông tin" in body.casefold()):
        raise RuntimeError(f"Nội dung bài báo quá ngắn/generic ({len(body)} ký tự) cho URL: {url}")
    source_name = str(
        (article_hint or {}).get("source")
        or article.get("source_name")
        or (url.split("/")[2].replace("www.", "") if "://" in url else "Báo chí")
    ).strip()

    # Use ONLY real images from the article itself (never pull unrelated external web/stock images)
    if not images:
        images = [_create_fallback_editorial_slide(title, source_name, work_dir, accent_color)]
    else:
        images = _sharpen_editorial_images(images, work_dir)

    # Generate fast-paced newsroom script (strictly 1 article, zero cliché hooks, zero question endings)
    provider = _resolve_ai_provider()
    script_gen = ScriptGenerator(provider=provider)
    raw_script_data = script_gen.generate_script(
        analysis={
            "description": body[:2400] or summary,
            "mood": "breaking news, urgent, factual",
            "context": f"Nguồn: {source_name}. Chỉ viết đúng 1 sự kiện duy nhất trong bài này.",
        },
        topic=title,
        duration=max(25, min(55, int(target_seconds or 38))),
        tone="direct",
    )
    narration = _enforce_strict_editorial_script(
        raw_script_data.get("script") or "",
        title=title,
        summary=summary or body[:400],
    )
    clean_title = str(raw_script_data.get("title") or title).strip() or title
    if any(p in f"{clean_title} {narration}".casefold() for p in ("chờ cung cấp thông tin", "tin nóng trong ngày")):
        raise RuntimeError(f"Kịch bản AI tạo ra nội dung generic không hợp lệ cho URL: {url}")

    # Calibrate speech pace per TTS engine so WPM stays in the 185-210 WPM newsroom sweet spot
    has_theanh_clone = (ROOT_DIR / "data" / "voice_clones" / "audio" / "the-anh-28-nu.m4a").is_file()
    default_voice = "omnivoice:clone:the-anh-28-nu" if has_theanh_clone else "edge:vi-VN-HoaiMyNeural"
    active_voice = (voice or os.getenv("CLOUD_TTS_VOICE") or default_voice).strip()
    if active_voice == "nghitts:banmai" and not voice:
        active_voice = default_voice
    effective_speed = int(voice_speed or 108)
    if active_voice.startswith("nghitts:") and effective_speed > 84:
        effective_speed = 80
    raw_voice_path = work_dir / "narration_raw.mp3"
    raw_voice_path, subtitle_cues = _synthesize_voice(
        narration,
        voice=active_voice,
        speed_pct=effective_speed,
        out_path=raw_voice_path,
    )
    tts_tempo = 1.15 if active_voice.startswith("gtts") else 1.0
    voice_path = _master_voice_track(raw_voice_path, work_dir / "narration_mastered.wav", tempo=tts_tempo)
    voice_duration = _probe_audio_duration(voice_path)

    # Assemble Major-Media Fast-Cut RenderSpec
    out_dir = output_dir or get_video_studio_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    video_cfg = dict(MAJOR_MEDIA_EDITING_PRESET)
    video_cfg.update(
        {
            "inherit_from_studio": False,
            "scene_cut_seconds": max(2.4, min(6.0, float(scene_cut_seconds or 3.6))),
            "image_per_segment": max(2.4, min(6.0, float(scene_cut_seconds or 3.6))),
            "image_fit_mode": "fit_blur",
            "blur_background": True,
            "image_motion_enabled": True,
            "image_motion_style": "slide",
            "zoom_intensity": "gentle",
            "branded_overlay_color": accent_color,
            "banner_color": accent_color,
            "branded_overlay_label": channel_label.strip() or "TIN NÓNG 24H",
            "news_banner": True,
            "banner_style": "compact",
            "subtitle_box": True,
            "subtitle_size": 44,
            "number_popups": True,
            "source_bar_enabled": True,
            "background_music": False,
            "bgm_path": "",
            "duck_music": False,
            "bgm_volume": 0.0,
            "voice": active_voice,
            "voice_speed": effective_speed,
            "template": "breaking_news",
        }
    )

    video_id = int(time.time()) % 1_000_000
    spec, resolution, warnings = build_render_spec(
        video_id=video_id,
        images=images[:10],
        script={
            "title": clean_title,
            "hook": clean_title,
            "script": narration,
            "spoken_headline": clean_title,
        },
        voice_path=voice_path,
        voice_duration=voice_duration,
        auto_publish_video=video_cfg,
        output_dir=out_dir,
        source_name=source_name,
        subtitle_cues=subtitle_cues or None,
    )
    # Clean voice only: disable procedural sine BGM & synthetic whoosh/hit SFX
    spec.hook_sfx = []
    spec.transition_sfx = []
    spec.use_all_visuals_before_repeat = True

    render_service = get_shared_render_service()
    render_result = asyncio.run(render_service.render(spec, resolution=resolution))
    final_path = Path(getattr(render_result, "output_path", "") or getattr(render_result, "video_path", "") or "")
    if not final_path.exists():
        # Locate newest mp4 in out_dir if result object used another field name
        mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not mp4s:
            raise RuntimeError("Render xong nhưng không tìm thấy file MP4 đầu ra.")
        final_path = mp4s[0]

    elapsed = round(time.monotonic() - t0, 1)
    meta = {
        "filename": final_path.name,
        "path": str(final_path.resolve()),
        "title": clean_title,
        "source": source_name,
        "article_url": url,
        "viral_score": (article_hint or {}).get("viral_score"),
        "reasons": (article_hint or {}).get("reasons") or [],
        "script": narration,
        "voice": active_voice,
        "accent_color": accent_color,
        "channel_label": channel_label,
        "scene_cut_seconds": video_cfg["scene_cut_seconds"],
        "images_used": len(images[:10]),
        "duration_seconds": round(voice_duration, 1),
        "render_elapsed_seconds": elapsed,
        "size_mb": round(final_path.stat().st_size / (1024 * 1024), 2),
        "warnings": warnings,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_path = final_path.with_suffix(".meta.json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def list_rendered_videos(limit: int = 25) -> list[dict[str, Any]]:
    out_dir = get_video_studio_output_dir()
    if not out_dir.exists():
        return []
    mp4s = sorted(out_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    items: list[dict[str, Any]] = []
    for mp4 in mp4s:
        meta_path = mp4.with_suffix(".meta.json")
        if meta_path.exists():
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                data["filename"] = mp4.name
                data["url"] = f"/videos/{mp4.name}"
                items.append(data)
                continue
            except Exception:
                pass
        stat = mp4.stat()
        items.append(
            {
                "filename": mp4.name,
                "path": str(mp4.resolve()),
                "url": f"/videos/{mp4.name}",
                "title": mp4.stem,
                "source": "Local Studio",
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "created_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items
