"""Image analyzer using AI vision."""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.ai_vision import AiVisionService
from app.providers.ai_base import AiProviderBase, AiRequest
from app.services.auto_publish.narration_sanitizer import (
    looks_like_visual_storyboard_text,
    sanitize_narration_text,
)

logger = logging.getLogger(__name__)


class ImageAnalyzer:
    """Analyze images to extract metadata and descriptions."""
    
    def __init__(self, provider: AiProviderBase | None = None):
        """Initialize with AI provider."""
        self.vision = AiVisionService(provider)
        self.provider = provider
    
    def analyze_images(self, image_paths: list[Path], topic: str = "") -> dict[str, str]:
        """Analyze images and return descriptions.
        
        Args:
            image_paths: List of image paths to analyze
            topic: Optional topic/theme for context
            
        Returns:
            Dict with 'description', 'mood', 'subjects', 'context'
        """
        if not image_paths:
            return {
                "description": "No images provided",
                "mood": "neutral",
                "subjects": "",
                "context": ""
            }
        
        # Use vision service to describe images
        image_str_paths = [str(p) for p in image_paths[:5]]  # Limit to first 5
        raw_vision_desc = self.vision.describe_frames(image_str_paths)
        fallback_description = topic or f"{len(image_paths)} ảnh bài viết"
        vision_desc = sanitize_narration_text(
            raw_vision_desc,
            fallback=fallback_description,
        )
        
        # Get structured analysis if provider available
        if self.provider:
            prompt = f"""Analyze these images for a short video script.
Topic: {topic or "general"}
Images: {len(image_paths)} total

Vision description: {vision_desc}

Provide a structured analysis:
- Description: Brief summary of what's shown
- Mood: Overall emotional tone
- Subjects: Main subjects or objects
- Context: Setting or environment

Keep it concise and suitable for a 15-30 second video."""
            
            response = self.provider.generate(AiRequest(prompt=prompt))
            if looks_like_visual_storyboard_text(response.text):
                return {
                    "description": vision_desc,
                    "mood": "neutral",
                    "subjects": f"{len(image_paths)} images",
                    "context": topic,
                }
            
            # Parse response (simple approach)
            lines = response.text.split("\n")
            result = {
                "description": vision_desc[:200],
                "mood": "neutral",
                "subjects": "",
                "context": ""
            }
            
            for line in lines:
                if ":" in line:
                    key, value = line.split(":", 1)
                    key = key.strip().lower().replace(" ", "_")
                    value = value.strip()
                    if key in result:
                        result[key] = sanitize_narration_text(
                            value,
                            fallback=vision_desc if key == "description" else "",
                        )
            result["description"] = sanitize_narration_text(
                result.get("description", ""),
                fallback=fallback_description,
            )
            
            return result
        
        # Fallback
        return {
            "description": vision_desc,
            "mood": "neutral",
            "subjects": f"{len(image_paths)} images",
            "context": topic
        }
