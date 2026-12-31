"""AI Script Generator for video content."""

from __future__ import annotations

import logging
import os
from typing import Literal
from openai import OpenAI

logger = logging.getLogger(__name__)


ContentType = Literal["news", "story", "tutorial", "funny", "educational", "product_review"]


class AIScriptGenerator:
    """Generate video scripts using AI."""
    
    def __init__(self, api_key: str | None = None, model: str = "gpt-4o-mini"):
        """Initialize AI script generator.
        
        Args:
            api_key: OpenAI API key (or use OPENAI_API_KEY env)
            model: Model to use (gpt-4o-mini, gpt-4o, gpt-3.5-turbo)
        """
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model
        self._client: OpenAI | None = None
    
    @property
    def client(self) -> OpenAI:
        """Lazy initialize OpenAI client."""
        if not self._client:
            self._client = OpenAI(api_key=self.api_key)
        return self._client
    
    def is_configured(self) -> bool:
        """Check if API key is configured."""
        return bool(self.api_key)
    
    def generate_script(
        self,
        topic: str,
        content_type: ContentType = "story",
        duration_seconds: int = 60,
        tone: str = "engaging",
        target_audience: str = "general",
        additional_context: str = ""
    ) -> dict[str, str]:
        """Generate a video script.
        
        Args:
            topic: Main topic/title
            content_type: Type of content
            duration_seconds: Target video duration
            tone: Tone of voice (engaging, professional, funny, educational)
            target_audience: Target audience description
            additional_context: Extra context or requirements
            
        Returns:
            Dict with keys: script, hook, main_points, cta
        """
        if not self.is_configured():
            raise ValueError("OpenAI API key not configured")
        
        prompt = self._build_prompt(
            topic=topic,
            content_type=content_type,
            duration_seconds=duration_seconds,
            tone=tone,
            target_audience=target_audience,
            additional_context=additional_context
        )
        
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": "You are a professional video script writer specializing in short-form viral content."
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                temperature=0.8,
                max_tokens=2000
            )
            
            script_text = response.choices[0].message.content
            
            # Parse the response
            parsed = self._parse_script(script_text)
            
            logger.info(f"Generated script for: {topic}")
            return parsed
            
        except Exception as e:
            logger.error(f"Failed to generate script: {e}")
            raise
    
    def generate_from_reddit_post(
        self,
        post_title: str,
        post_url: str,
        subreddit: str,
        content_type: ContentType = "funny",
        duration_seconds: int = 30
    ) -> dict[str, str]:
        """Generate script from Reddit post.
        
        Args:
            post_title: Reddit post title
            post_url: Post URL
            subreddit: Subreddit name
            content_type: Content type
            duration_seconds: Target duration
            
        Returns:
            Dict with script components
        """
        additional_context = f"""
        This is based on a Reddit post from r/{subreddit}.
        Original post: {post_title}
        URL: {post_url}
        
        Make it suitable for TikTok/YouTube Shorts format.
        Include a credit to the subreddit at the end.
        """
        
        return self.generate_script(
            topic=post_title,
            content_type=content_type,
            duration_seconds=duration_seconds,
            tone="engaging" if content_type == "funny" else "informative",
            target_audience="social media users",
            additional_context=additional_context
        )
    
    def improve_script(self, original_script: str, feedback: str) -> str:
        """Improve an existing script based on feedback.
        
        Args:
            original_script: The original script
            feedback: Improvement feedback
            
        Returns:
            Improved script
        """
        prompt = f"""
        Original script:
        {original_script}
        
        Feedback/Improvements needed:
        {feedback}
        
        Please rewrite the script incorporating the feedback. Keep the same structure but improve as requested.
        """
        
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": "You are a professional video script editor."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                max_tokens=2000
            )
            
            improved = response.choices[0].message.content
            logger.info("Script improved")
            return improved
            
        except Exception as e:
            logger.error(f"Failed to improve script: {e}")
            raise
    
    def _build_prompt(
        self,
        topic: str,
        content_type: ContentType,
        duration_seconds: int,
        tone: str,
        target_audience: str,
        additional_context: str
    ) -> str:
        """Build the prompt for script generation."""
        
        word_count = int(duration_seconds * 2.5)  # Approx 150 words per minute
        
        content_type_instructions = {
            "news": "Present factual information in a clear, authoritative manner. Start with the headline, provide context, then key details.",
            "story": "Tell a compelling narrative with a clear beginning, middle, and end. Build tension and include emotional elements.",
            "tutorial": "Provide step-by-step instructions. Be clear, concise, and actionable. Use 'you' to address the viewer directly.",
            "funny": "Be entertaining and humorous. Use punchy delivery, unexpected twists, or relatable observations.",
            "educational": "Explain concepts clearly with examples. Break down complex ideas into digestible parts.",
            "product_review": "Present honest pros and cons. Include personal experience and who it's best suited for."
        }
        
        instruction = content_type_instructions.get(content_type, content_type_instructions["story"])
        
        prompt = f"""
Write a {duration_seconds}-second video script (approximately {word_count} words) for {content_type} content.

Topic: {topic}
Tone: {tone}
Target audience: {target_audience}
{additional_context}

Instructions:
{instruction}

Format the script with these sections:

HOOK (first 3-5 seconds):
[An attention-grabbing opening that makes viewers stop scrolling]

MAIN CONTENT:
[The core script with natural speaking patterns, short sentences, and clear pacing]

KEY POINTS:
- [Bullet point 1]
- [Bullet point 2]
- [Bullet point 3]

CTA (Call to Action):
[Engagement request: like, follow, comment question, etc.]

Rules:
- Write for spoken delivery, not reading
- Use short, punchy sentences
- Include natural pauses with [PAUSE]
- Add emphasis markers like [EMPHASIZE] where needed
- Keep it conversational
- No fluff or filler words
- Every word must add value
"""
        
        return prompt
    
    def _parse_script(self, script_text: str) -> dict[str, str]:
        """Parse the AI response into structured components."""
        
        sections = {
            "full_script": script_text,
            "hook": "",
            "main_content": "",
            "key_points": "",
            "cta": ""
        }
        
        # Simple parsing - split by section headers
        lines = script_text.split("\n")
        current_section = None
        
        for line in lines:
            line_upper = line.upper().strip()
            
            if "HOOK" in line_upper:
                current_section = "hook"
            elif "MAIN CONTENT" in line_upper or "BODY" in line_upper:
                current_section = "main_content"
            elif "KEY POINTS" in line_upper:
                current_section = "key_points"
            elif "CTA" in line_upper or "CALL TO ACTION" in line_upper:
                current_section = "cta"
            elif current_section and line.strip():
                sections[current_section] += line + "\n"
        
        # Clean up
        for key in sections:
            sections[key] = sections[key].strip()
        
        return sections
