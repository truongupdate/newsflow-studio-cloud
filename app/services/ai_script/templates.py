"""Pre-built script templates for quick content creation."""

from __future__ import annotations

from typing import Literal


TemplateType = Literal[
    "viral_hook",
    "story_arc",
    "tutorial_3_steps",
    "top_5_list",
    "problem_solution",
    "reddit_reaction",
    "product_showcase",
    "before_after"
]


class ScriptTemplates:
    """Collection of proven video script templates."""
    
    @staticmethod
    def get_template(template_type: TemplateType) -> dict[str, str]:
        """Get a script template.
        
        Returns:
            Dict with keys: structure, example, variables
        """
        templates = {
            "viral_hook": {
                "structure": """
                HOOK: [Shocking statement/question that creates curiosity]
                CONTEXT: [Brief setup - why this matters]
                REVEAL: [The interesting/surprising information]
                PROOF: [Evidence or personal experience]
                CTA: [Ask viewers to engage]
                """,
                "example": """
                HOOK: "I spent $0 and made $10,000 in 30 days. Here's how."
                CONTEXT: "Everyone says you need money to make money, but that's not true."
                REVEAL: "I used this one Reddit strategy that nobody talks about."
                PROOF: "Here's my actual earnings screenshot..."
                CTA: "Want to know the exact method? Comment 'YES' below."
                """,
                "variables": ["hook_statement", "context", "reveal", "proof", "cta_question"]
            },
            
            "story_arc": {
                "structure": """
                HOOK: [Start in the middle of action]
                SETUP: [Brief backstory]
                CONFLICT: [The problem/challenge]
                CLIMAX: [The turning point]
                RESOLUTION: [How it ended]
                LESSON: [What you learned]
                CTA: [Engagement ask]
                """,
                "example": """
                HOOK: "I was about to lose everything when my phone rang."
                SETUP: "Three months ago, I quit my job to follow my passion."
                CONFLICT: "But by month two, I had $47 in my bank account."
                CLIMAX: "That phone call changed everything. It was my first client."
                RESOLUTION: "Fast forward to today, I'm making 3x my old salary."
                LESSON: "Sometimes you have to risk it all to win big."
                CTA: "Drop a 🔥 if you're taking risks too."
                """,
                "variables": ["hook_action", "setup_backstory", "conflict_problem", "climax_turning_point", "resolution_outcome", "lesson_learned"]
            },
            
            "tutorial_3_steps": {
                "structure": """
                HOOK: [Promise quick value]
                INTRO: [Why this matters]
                STEP 1: [First action + quick tip]
                STEP 2: [Second action + quick tip]
                STEP 3: [Third action + quick tip]
                BONUS: [Extra tip]
                CTA: [Save/share prompt]
                """,
                "example": """
                HOOK: "Here's how to edit videos 10x faster in 3 simple steps."
                INTRO: "I used to spend hours editing. Now it takes minutes."
                STEP 1: "Use keyboard shortcuts. J K L for playback control."
                STEP 2: "Create presets for your most-used effects. Saves tons of time."
                STEP 3: "Use adjustment layers. Change everything at once."
                BONUS: "Pro tip: Edit to the beat of music for instant flow."
                CTA: "Save this for later! You'll thank me."
                """,
                "variables": ["skill_name", "benefit", "step1", "step2", "step3", "bonus_tip"]
            },
            
            "top_5_list": {
                "structure": """
                HOOK: [Number + benefit]
                INTRO: [Why this list matters]
                #5: [Item with brief explanation]
                #4: [Item with brief explanation]
                #3: [Item with brief explanation]
                #2: [Item with brief explanation]
                #1: [The best one + why]
                CTA: [Ask for their #1]
                """,
                "example": """
                HOOK: "5 AI tools that are actually worth using in 2024."
                INTRO: "I tested 50 tools. These 5 changed how I work."
                #5: "Notion AI - for organizing everything"
                #4: "Runway - for video editing magic"
                #3: "Midjourney - for stunning visuals"
                #2: "Claude - for writing that sounds human"
                #1: "ChatGPT - still the most versatile"
                CTA: "What's YOUR #1 AI tool? Comment below!"
                """,
                "variables": ["number", "category", "item1", "item2", "item3", "item4", "item5"]
            },
            
            "problem_solution": {
                "structure": """
                HOOK: [Relatable problem]
                AGITATE: [Make the problem worse]
                SOLUTION: [Introduce your answer]
                HOW: [Explain the solution]
                RESULTS: [What changes]
                CTA: [Try it prompt]
                """,
                "example": """
                HOOK: "Struggling to wake up early? Same."
                AGITATE: "Snooze button, groggy mornings, late to everything."
                SOLUTION: "I fixed it with the 5-4-3-2-1 method."
                HOW: "Count down from 5, then move immediately. No thinking."
                RESULTS: "Now I'm up at 5 AM without struggle."
                CTA: "Try it tomorrow morning. Trust me."
                """,
                "variables": ["problem", "agitation", "solution_name", "how_it_works", "expected_results"]
            },
            
            "reddit_reaction": {
                "structure": """
                HOOK: [React to title]
                SOURCE: [Credit the post/subreddit]
                CONTEXT: [Explain the situation]
                REACTION: [Your take/opinion]
                INSIGHT: [Deeper observation]
                CTA: [Ask their opinion]
                """,
                "example": """
                HOOK: "Wait, someone on Reddit just exposed this scam."
                SOURCE: "Found on r/LifeProTips, and it's going viral."
                CONTEXT: "OP discovered that 'free trials' are charging hidden fees."
                REACTION: "This is actually genius - never thought about checking that."
                INSIGHT: "Companies count on you forgetting. Always read the fine print."
                CTA: "Have you been caught by this? Let me know."
                """,
                "variables": ["reaction_hook", "subreddit", "post_title", "your_reaction", "insight", "question"]
            },
            
            "product_showcase": {
                "structure": """
                HOOK: [Show result/benefit first]
                PROBLEM: [What it solves]
                PRODUCT: [What it is]
                DEMO: [Show it in action]
                PROS: [What's great]
                CONS: [Honest drawbacks]
                VERDICT: [Who it's for]
                CTA: [Link/follow for more]
                """,
                "example": """
                HOOK: "This $30 gadget saves me 2 hours every day."
                PROBLEM: "Tired of tangled cables and slow charging?"
                PRODUCT: "It's a magnetic charging station that just works."
                DEMO: "Watch - phone snaps on, charges fast, no fumbling."
                PROS: "Compact, fast, looks clean on my desk."
                CONS: "Only works with this brand's cases."
                VERDICT: "Perfect if you want simple, elegant charging."
                CTA: "Link in bio if you want one!"
                """,
                "variables": ["product_name", "main_benefit", "problem_solved", "key_features", "price", "target_user"]
            },
            
            "before_after": {
                "structure": """
                HOOK: [Show the contrast]
                BEFORE: [The struggle]
                TURNING POINT: [What changed]
                AFTER: [The new reality]
                METHOD: [How you did it]
                TIMEFRAME: [How long it took]
                CTA: [Inspire action]
                """,
                "example": """
                HOOK: "6 months ago vs today. Same person, different life."
                BEFORE: "Broke, unmotivated, scrolling all day."
                TURNING POINT: "Hit rock bottom and decided to change everything."
                AFTER: "Built a business, lost 30 lbs, wake up excited."
                METHOD: "Deleted social media, started waking at 5 AM, learned one skill deeply."
                TIMEFRAME: "Took 6 months. First 3 were hell. Last 3 were magic."
                CTA: "If I can do it, you can too. Start today."
                """,
                "variables": ["before_state", "after_state", "what_changed", "how_long", "key_actions"]
            }
        }
        
        return templates.get(template_type, templates["viral_hook"])
    
    @staticmethod
    def fill_template(template_type: TemplateType, **kwargs) -> str:
        """Fill a template with actual content.
        
        Args:
            template_type: Template to use
            **kwargs: Variables to fill (see template's 'variables' list)
            
        Returns:
            Filled script text
        """
        template = ScriptTemplates.get_template(template_type)
        structure = template["structure"]
        
        # Simple variable replacement
        for key, value in kwargs.items():
            placeholder = f"[{key}]"
            structure = structure.replace(placeholder, str(value))
        
        return structure
    
    @staticmethod
    def list_templates() -> list[dict[str, str]]:
        """List all available templates with descriptions."""
        return [
            {"name": "viral_hook", "description": "Hook-driven viral format", "best_for": "Attention-grabbing content"},
            {"name": "story_arc", "description": "Classic story structure", "best_for": "Personal narratives"},
            {"name": "tutorial_3_steps", "description": "Quick tutorial format", "best_for": "Educational content"},
            {"name": "top_5_list", "description": "Numbered list format", "best_for": "Reviews, recommendations"},
            {"name": "problem_solution", "description": "Problem-agitate-solve", "best_for": "Selling ideas/products"},
            {"name": "reddit_reaction", "description": "React to Reddit posts", "best_for": "Commentary content"},
            {"name": "product_showcase", "description": "Product review structure", "best_for": "Product reviews"},
            {"name": "before_after", "description": "Transformation story", "best_for": "Inspirational content"}
        ]
