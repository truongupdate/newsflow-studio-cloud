from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field

from app.core.ai_video_prompt import AiVideoPromptGenerator, PromptGeneratorInput
from app.providers.ai_base import AiProviderBase, AiRequest
from app.providers.local_provider import LocalMockProvider

TREND_PRESETS = [
    "Space documentary",
    "Natural disaster survival",
    "Japanese psychology",
    "Japanese economy/politics explainer",
    "Dog loyalty story",
    "Cat viral story",
    "Stickman educational story",
    "Animated war/geopolitics",
    "Korean food ranking",
    "Chinese animation recap",
    "Anime recap",
    "Movie recap",
    "Silent video narration",
]


PRESET_HINTS: dict[str, dict[str, str]] = {
    "Space documentary": {
        "niche": "space/science",
        "visual_style": "cinematic space documentary, high contrast cosmic visuals, readable diagrams",
        "voice_style": "calm expert narration with mystery and scale",
        "subtitle_style": "bold concise captions, key numbers highlighted",
        "hook_pattern": "Start with an impossible-sounding cosmic fact, then reveal why it matters.",
        "content_structure": "hook -> scale comparison -> scientific explanation -> human consequence -> open question",
        "pacing": "medium-fast with visual resets every 4-6 seconds",
        "audience": "science-curious viewers",
    },
    "Natural disaster survival": {
        "niche": "survival/natural disaster",
        "visual_style": "realistic disaster reconstruction, maps, warning graphics",
        "voice_style": "urgent but factual narration",
        "subtitle_style": "large warning-style captions",
        "hook_pattern": "Put the viewer inside the first dangerous moment.",
        "content_structure": "danger moment -> survival rule -> escalation -> mistake to avoid -> takeaway",
        "pacing": "fast, escalating",
        "audience": "survival and documentary audience",
    },
    "Japanese psychology": {
        "niche": "psychology/Japan",
        "visual_style": "minimal Japanese editorial visuals, quiet urban scenes",
        "voice_style": "soft analytical narration",
        "subtitle_style": "clean minimal captions",
        "hook_pattern": "Open with a counterintuitive behavior pattern.",
        "content_structure": "hook -> cultural context -> psychology principle -> example -> reflective ending",
        "pacing": "calm but dense",
        "audience": "self-improvement and culture viewers",
    },
    "Japanese economy/politics explainer": {
        "niche": "economy/politics/Japan",
        "visual_style": "maps, charts, Tokyo city b-roll, clean explainer graphics",
        "voice_style": "neutral news explainer",
        "subtitle_style": "fact-focused captions",
        "hook_pattern": "Start with a surprising economic contradiction.",
        "content_structure": "hook -> timeline -> actors -> data point -> implication",
        "pacing": "medium, evidence driven",
        "audience": "geopolitics/economy viewers",
    },
    "Dog loyalty story": {
        "niche": "animal story",
        "visual_style": "warm cinematic storybook realism",
        "voice_style": "emotional short-story narration",
        "subtitle_style": "short emotional captions",
        "hook_pattern": "Start with the dog making an unexpected loyal choice.",
        "content_structure": "hook -> bond setup -> conflict -> loyal action -> emotional payoff",
        "pacing": "emotional beats every 5 seconds",
        "audience": "viral animal story viewers",
    },
    "Cat viral story": {
        "niche": "animal story",
        "visual_style": "cute expressive cinematic cat shots",
        "voice_style": "playful narration with a twist",
        "subtitle_style": "short punchline captions",
        "hook_pattern": "Open with a cat doing something suspicious or clever.",
        "content_structure": "setup -> misdirection -> reveal -> cute payoff",
        "pacing": "fast punchy",
        "audience": "shorts/reels animal viewers",
    },
    "Stickman educational story": {
        "niche": "education/story",
        "visual_style": "simple stickman animation, clear symbols, whiteboard diagrams",
        "voice_style": "clear teacher narration",
        "subtitle_style": "large readable educational text",
        "hook_pattern": "Ask a simple question with a surprising answer.",
        "content_structure": "question -> simple model -> example -> lesson -> recap",
        "pacing": "quick but easy to follow",
        "audience": "students and casual learners",
    },
    "Animated war/geopolitics": {
        "niche": "war/geopolitics",
        "visual_style": "animated maps, units, timeline arrows, neutral colors",
        "voice_style": "serious neutral narration",
        "subtitle_style": "map labels and concise captions",
        "hook_pattern": "Start with one strategic decision that changed the situation.",
        "content_structure": "hook -> map context -> opposing goals -> turning point -> consequence",
        "pacing": "medium-fast",
        "audience": "history/geopolitics viewers",
    },
    "Korean food ranking": {
        "niche": "food/ranking",
        "visual_style": "bright food closeups, ranking cards, Korean street-food b-roll",
        "voice_style": "energetic ranking narration",
        "subtitle_style": "numbered bold captions",
        "hook_pattern": "Tease the most surprising item before starting the list.",
        "content_structure": "hook -> ranked items -> texture/taste detail -> final winner",
        "pacing": "fast listicle",
        "audience": "food and travel viewers",
    },
    "Chinese animation recap": {
        "niche": "animation recap",
        "visual_style": "dramatic Chinese animation recap framing",
        "voice_style": "fast recap narration",
        "subtitle_style": "bold recap captions",
        "hook_pattern": "Start with a betrayal or power reveal.",
        "content_structure": "hook -> character goal -> conflict chain -> twist -> cliffhanger",
        "pacing": "very fast",
        "audience": "recap viewers",
    },
    "Anime recap": {
        "niche": "anime recap",
        "visual_style": "anime recap montage, dramatic framing",
        "voice_style": "energetic narrator",
        "subtitle_style": "bold high-contrast subtitles",
        "hook_pattern": "Start with the most shocking transformation or reveal.",
        "content_structure": "hook -> protagonist state -> threat -> power shift -> next conflict",
        "pacing": "very fast",
        "audience": "anime recap viewers",
    },
    "Movie recap": {
        "niche": "movie recap",
        "visual_style": "cinematic recap, clear character focus, scene montage",
        "voice_style": "story recap narrator",
        "subtitle_style": "clean readable captions",
        "hook_pattern": "Start with the central dilemma without naming too much.",
        "content_structure": "hook -> setup -> escalating choices -> twist -> takeaway",
        "pacing": "medium-fast",
        "audience": "movie recap viewers",
    },
    "Silent video narration": {
        "niche": "silent/visual storytelling",
        "visual_style": "clear visual-first storytelling, expressive actions, no dialogue dependency",
        "voice_style": "optional minimal narration",
        "subtitle_style": "few captions, visual labels only",
        "hook_pattern": "Open with a visual anomaly or immediate action.",
        "content_structure": "visual hook -> cause -> escalation -> visual payoff",
        "pacing": "visual beat every 2-4 seconds",
        "audience": "international short-form viewers",
    },
}


@dataclass(slots=True)
class TrendCard:
    trend_id: str = field(default_factory=lambda: f"trend_{uuid.uuid4().hex[:12]}")
    title: str = ""
    niche: str = ""
    country: str = ""
    language: str = ""
    platform: str = ""
    source_url: str = ""
    visual_style: str = ""
    voice_style: str = ""
    subtitle_style: str = ""
    video_length: str = ""
    hook_pattern: str = ""
    content_structure: str = ""
    pacing: str = ""
    audience: str = ""
    why_it_works: str = ""
    risk_notes: str = ""
    original_notes: str = ""
    view_count: str = ""
    like_count: str = ""
    comment_count: str = ""
    media_samples: list[str] = field(default_factory=list)
    ai_analysis: str = ""
    generated_ideas: str = ""
    generated_script: str = ""
    generated_prompt: str = ""
    prompt_preset_json: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # Backward-compatible aliases for older skeleton code.
    reference_url: str = ""
    country_language: str = ""
    duration: str = ""
    hook_structure: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        if self.reference_url and not self.source_url:
            self.source_url = self.reference_url
        if self.country_language and not (self.country or self.language):
            self.country = self.country_language
        if self.duration and not self.video_length:
            self.video_length = self.duration
        if self.hook_structure and not self.hook_pattern:
            self.hook_pattern = self.hook_structure
        if self.notes and not self.original_notes:
            self.original_notes = self.notes

    @classmethod
    def from_dict(cls, payload: dict) -> TrendCard:
        data = dict(payload or {})
        if "id" in data and "trend_id" not in data:
            data["trend_id"] = str(data["id"])
        allowed = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in allowed})

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["reference_url"] = self.source_url
        payload["country_language"] = " / ".join(part for part in [self.country, self.language] if part)
        payload["duration"] = self.video_length
        payload["hook_structure"] = self.hook_pattern
        payload["notes"] = self.original_notes
        return payload

    def compact_context(self) -> str:
        return (
            f"Title: {self.title}\n"
            f"Niche: {self.niche}\nCountry: {self.country}\nLanguage: {self.language}\nPlatform: {self.platform}\n"
            f"Source URL: {self.source_url}\nVisual style: {self.visual_style}\nVoice style: {self.voice_style}\n"
            f"Subtitle style: {self.subtitle_style}\nVideo length: {self.video_length}\nHook pattern: {self.hook_pattern}\n"
            f"Content structure: {self.content_structure}\nPacing: {self.pacing}\nAudience: {self.audience}\n"
            f"Why it works: {self.why_it_works}\nRisk notes: {self.risk_notes}\nOriginal notes: {self.original_notes}\n"
            f"Metrics: views={self.view_count}, likes={self.like_count}, comments={self.comment_count}"
        )


class TrendAnalyzer:
    def __init__(self, prompt_generator: AiVideoPromptGenerator | None = None, provider: AiProviderBase | None = None):
        self.provider = provider or LocalMockProvider()
        self.prompt_generator = prompt_generator or AiVideoPromptGenerator(provider=self.provider)

    def preset_card(self, preset_name: str) -> TrendCard:
        hint = PRESET_HINTS.get(preset_name, {})
        return TrendCard(
            title=preset_name,
            niche=hint.get("niche", ""),
            visual_style=hint.get("visual_style", ""),
            voice_style=hint.get("voice_style", ""),
            subtitle_style=hint.get("subtitle_style", ""),
            hook_pattern=hint.get("hook_pattern", ""),
            content_structure=hint.get("content_structure", ""),
            pacing=hint.get("pacing", ""),
            audience=hint.get("audience", ""),
            risk_notes="Use this as format inspiration only. Do not copy original names, wording, or exact timeline.",
        )

    def analyze(self, card: TrendCard) -> str:
        if isinstance(self.provider, LocalMockProvider):
            return self.analyze_local(card)
        prompt = (
            "Analyze this trend card for a video creator. Do not fetch or copy the linked content. "
            "Only use the user-provided notes and metadata. Return Vietnamese sections: Hook, Structure, Visual style, "
            "Subtitle style, Voice-over style, Why it works, 10 original new ideas, Prompt generator preset JSON, "
            "and a warning not to copy exact content.\n\n"
            f"{card.compact_context()}"
        )
        try:
            return self.provider.generate(
                AiRequest(
                    prompt=prompt, system="You are a trend research assistant.", temperature=0.45, max_tokens=4096
                )
            ).text
        except Exception as exc:
            return f"AI analysis failed, using local template.\nError: {exc}\n\n{self.analyze_local(card)}"

    def analyze_local(self, card: TrendCard) -> str:
        return (
            "Phan tich trend local tu du lieu nguoi dung nhap:\n\n"
            f"Hook: {card.hook_pattern or 'Mo dau bang mot cau hoi/ket qua gay to mo trong 3 giay dau.'}\n"
            f"Cau truc: {card.content_structure or 'hook -> context -> escalation -> payoff -> CTA nhe.'}\n"
            f"Style hinh anh: {card.visual_style or 'ro chu the, de doc, nhat quan mau sac.'}\n"
            f"Subtitle: {card.subtitle_style or 'caption ngan, nhan vao keyword/number.'}\n"
            f"Voice-over: {card.voice_style or 'giong ke chuyen ro rang, tranh copy cau chu goc.'}\n"
            f"Why it works: {card.why_it_works or 'format co hook nhanh, nhip dung ro va loi hua noi dung cu the.'}\n"
            "Canh bao: chi hoc format, nhip dung, hook pattern va style; khong copy ten rieng, cau chu, timeline y nguyen.\n\n"
            f"{self.generate_ideas(card, count=10)}\n\n"
            f"Prompt generator preset JSON:\n{self.prompt_preset(card)}"
        )

    def generate_ideas(self, card: TrendCard, *, count: int = 10, new_topic: str = "") -> str:
        topic = new_topic or card.title or card.niche or "new topic"
        ideas = []
        for index in range(1, count + 1):
            ideas.append(
                f"{index}. {topic}: original angle #{index} using the hook pattern '{card.hook_pattern or 'surprising first fact'}' "
                f"and the structure '{card.content_structure or 'hook-context-payoff'}', without copying source content."
            )
        return "New original ideas:\n" + "\n".join(ideas)

    def generate_script(self, card: TrendCard, *, new_topic: str = "") -> str:
        topic = new_topic or card.title or card.niche or "new topic"
        if not isinstance(self.provider, LocalMockProvider):
            prompt = (
                "Write an original Vietnamese video script based only on the format of this trend card. "
                "Do not copy names, wording, or exact timeline from the source.\n\n"
                f"New topic: {topic}\nTrend format:\n{card.compact_context()}"
            )
            try:
                return self.provider.generate(
                    AiRequest(
                        prompt=prompt,
                        system="Write original short-form video scripts.",
                        temperature=0.6,
                        max_tokens=4096,
                    )
                ).text
            except Exception:
                pass
        return (
            f"Hook: Ban co biet {topic} co mot chi tiet rat de bi bo qua?\n\n"
            f"Body: Mo dau bang pattern: {card.hook_pattern or 'mot su that bat ngo'}. "
            f"Sau do trien khai theo cau truc: {card.content_structure or 'context -> escalation -> payoff'}. "
            "Moi doan dung vi du moi, khong dung ten rieng hay cau chu cua video goc.\n\n"
            "Ending: Tom lai bai hoc chinh va dat mot cau hoi de nguoi xem binh luan."
        )

    def create_prompt_from_trend(self, card: TrendCard, *, new_topic: str) -> str:
        topic = (
            f"{new_topic}. Inspired by the FORMAT ONLY: hook pattern={card.hook_pattern}, "
            f"structure={card.content_structure}, pacing={card.pacing}, visual style={card.visual_style}. "
            "Create original content. Do not copy source names, wording, shots, or exact timeline."
        )
        return self.prompt_generator.generate(
            PromptGeneratorInput(
                topic=topic,
                style=card.visual_style or "cinematic documentary",
                platform=card.platform or "YouTube Shorts",
                audience=card.audience or "general audience",
                scene_count=5,
                duration_seconds=60,
            )
        )

    def prompt_preset(self, card: TrendCard) -> str:
        payload = {
            "title": card.title,
            "niche": card.niche,
            "platform": card.platform,
            "visual_style": card.visual_style,
            "voice_style": card.voice_style,
            "subtitle_style": card.subtitle_style,
            "hook_pattern": card.hook_pattern,
            "content_structure": card.content_structure,
            "pacing": card.pacing,
            "audience": card.audience,
            "copy_policy": "Learn format only. Do not copy names, wording, source timeline, or distinctive plot details.",
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
