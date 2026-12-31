"""Model benchmark harness for short-form video script generation.

File: scripts/benchmark/__init__.py
Purpose: Package marker for the standalone model-benchmark tooling. The harness
    discovers every model exposed by the configured OpenAI-compatible router,
    asks each one to turn a real crawled article into a 30s / 45s / 60s
    short-form video script (hook, body, ending, CTA, voice-over, caption,
    hashtags, and a scene breakdown), then auto-scores and ranks the results.
Author: NewsFlow AI Team
Date: 2026-06-02
"""
