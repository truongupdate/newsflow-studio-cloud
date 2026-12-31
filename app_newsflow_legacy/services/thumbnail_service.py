"""Thumbnail generation service (Requirement 12).

File: app/services/thumbnail_service.py
Purpose: Generate click-worthy thumbnails by compositing a video frame with an
    auto-fitted headline overlay (Pillow). Produces 2-3 A/B variants per video
    using template presets matching the four video templates, exports PNG and
    JPG at 1280x720 (YouTube) and 1080x1920 (TikTok), and persists each
    thumbnail linked to its video.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageFont

from app_newsflow_legacy.core.exceptions import RenderError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "EXPORT_SIZES",
    "ThumbnailResult",
    "ThumbnailService",
    "ThumbnailStore",
    "fit_font_size",
]

# Export sizes keyed by label (Requirement 12.5).
EXPORT_SIZES: dict[str, tuple[int, int]] = {
    "youtube": (1280, 720),
    "tiktok": (1080, 1920),
}

# Template presets matching the four video templates (Requirement 12.2). Each
# maps to an RGBA headline color and a banner color.
TEMPLATE_PRESETS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    "breaking_news": ((255, 255, 255), (200, 30, 30)),
    "tiktok_news": ((255, 255, 255), (20, 20, 20)),
    "modern_news": ((20, 20, 20), (240, 240, 240)),
    "fast_news": ((255, 255, 0), (10, 10, 60)),
}

# A/B variant labels generated per video (2-3 variants — Requirement 12.4).
AB_VARIANTS = ("A", "B", "C")
DEFAULT_VARIANT_COUNT = 3

# Headline fitting bounds.
_MIN_FONT_SIZE = 18
_MAX_FONT_SIZE = 140


@dataclass
class ThumbnailResult:
    """A generated thumbnail variant.

    Attributes:
        ab_variant: Variant label (``"A"``/``"B"``/``"C"``).
        template: Template preset used.
        files: Mapping of ``"{size}_{ext}"`` -> output path.
    """

    ab_variant: str
    template: str
    files: dict[str, Path]


class ThumbnailStore(Protocol):
    """Persistence port for thumbnails (satisfied by ``ThumbnailRepository``)."""

    async def create(self, **fields: Any) -> Any:
        """Persist a thumbnail row and return it."""
        ...


def fit_font_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    font_path: str | None,
    max_width: int,
    *,
    min_size: int = _MIN_FONT_SIZE,
    max_size: int = _MAX_FONT_SIZE,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Find the largest font size whose rendered text fits ``max_width``.

    Args:
        draw: A Pillow drawing context used to measure text.
        text: The headline text to fit.
        font_path: Optional TrueType font path; falls back to the default font.
        max_width: Maximum allowed text width in pixels.
        min_size: Smallest font size to consider.
        max_size: Largest font size to consider.

    Returns:
        The largest fitting font object (default bitmap font if no TTF given).
    """
    def _load(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        if font_path:
            try:
                return ImageFont.truetype(font_path, size)
            except OSError:  # pragma: no cover - font load edge
                return ImageFont.load_default()
        return ImageFont.load_default()

    best = _load(min_size)
    for size in range(max_size, min_size - 1, -4):
        font = _load(size)
        width = draw.textlength(text, font=font)
        if width <= max_width:
            return font
    return best


class ThumbnailService:
    """Generate, export, and persist A/B thumbnail variants (Req 12)."""

    def __init__(
        self,
        *,
        output_dir: Path,
        store: ThumbnailStore | None = None,
        font_path: str | None = None,
    ) -> None:
        """Initialize the thumbnail service.

        Args:
            output_dir: Directory for exported thumbnail files.
            store: Optional persistence port to link thumbnails to a video.
            font_path: Optional TrueType font for headlines; uses Pillow's
                default bitmap font when omitted (system fonts, no install).
        """
        self._output_dir = output_dir
        self._store = store
        self._font_path = font_path

    async def generate_auto(
        self,
        *,
        video_id: int,
        frame_path: Path,
        headline: str,
        template: str = "breaking_news",
        variant_count: int = DEFAULT_VARIANT_COUNT,
    ) -> list[ThumbnailResult]:
        """Generate A/B thumbnail variants from a frame and headline (Req 12.1).

        Args:
            video_id: The owning video id.
            frame_path: Path to a source video frame image.
            headline: Headline text overlaid on the thumbnail.
            template: Template preset name.
            variant_count: Number of A/B variants (clamped to 2-3).

        Returns:
            The generated :class:`ThumbnailResult` variants.

        Raises:
            RenderError: If the source frame cannot be opened.
        """
        count = max(2, min(variant_count, len(AB_VARIANTS)))
        try:
            base = Image.open(frame_path).convert("RGB")
        except OSError as exc:
            raise RenderError(f"Cannot open thumbnail frame {frame_path}: {exc}") from exc

        results: list[ThumbnailResult] = []
        for variant in AB_VARIANTS[:count]:
            result = await self._build_variant(
                video_id=video_id,
                base=base,
                headline=headline,
                template=template,
                variant=variant,
            )
            results.append(result)
        return results

    async def _build_variant(
        self,
        *,
        video_id: int,
        base: Image.Image,
        headline: str,
        template: str,
        variant: str,
    ) -> ThumbnailResult:
        """Render and export one variant across all export sizes."""
        text_color, banner_color = TEMPLATE_PRESETS.get(
            template, TEMPLATE_PRESETS["breaking_news"]
        )
        files: dict[str, Path] = {}
        self._output_dir.mkdir(parents=True, exist_ok=True)

        for size_label, (width, height) in EXPORT_SIZES.items():
            canvas = self._compose(
                base, (width, height), headline, text_color, banner_color, variant
            )
            for ext in ("png", "jpg"):
                out_path = (
                    self._output_dir
                    / f"thumb_{video_id}_{variant}_{size_label}.{ext}"
                )
                save_format = "JPEG" if ext == "jpg" else "PNG"
                canvas.convert("RGB").save(out_path, format=save_format)
                files[f"{size_label}_{ext}"] = out_path

        if self._store is not None:
            await self._store.create(
                video_id=video_id,
                file_path=str(files.get("youtube_jpg", next(iter(files.values())))),
                template=template,
                ab_variant=variant,
            )
        return ThumbnailResult(ab_variant=variant, template=template, files=files)

    def _compose(
        self,
        base: Image.Image,
        size: tuple[int, int],
        headline: str,
        text_color: tuple[int, int, int],
        banner_color: tuple[int, int, int],
        variant: str,
    ) -> Image.Image:
        """Compose a frame + headline banner into a sized thumbnail."""
        width, height = size
        canvas = base.resize(size)
        draw = ImageDraw.Draw(canvas)

        # Banner occupies the lower third; variants nudge its height for A/B.
        variant_offset = {"A": 0, "B": 40, "C": -30}.get(variant, 0)
        banner_top = int(height * 0.66) + variant_offset
        draw.rectangle([(0, banner_top), (width, height)], fill=banner_color)

        margin = int(width * 0.05)
        font = fit_font_size(draw, headline, self._font_path, width - 2 * margin)
        text_y = banner_top + int((height - banner_top) * 0.25)
        draw.text((margin, text_y), headline, fill=text_color, font=font)
        return canvas
