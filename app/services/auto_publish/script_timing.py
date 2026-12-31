"""Shared duration and word-budget rules for Auto Publish narration."""

from __future__ import annotations

import math
import re

MIN_NARRATION_SECONDS = 45
MAX_NARRATION_SECONDS = 120
MIN_TARGET_WPM = 175
MAX_TARGET_WPM = 205


def clamp_narration_seconds(value: object) -> int:
    try:
        seconds = int(round(float(value)))
    except (TypeError, ValueError):
        seconds = MIN_NARRATION_SECONDS
    return max(MIN_NARRATION_SECONDS, min(MAX_NARRATION_SECONDS, seconds))


def narration_word_range(duration_seconds: object) -> tuple[int, int]:
    seconds = clamp_narration_seconds(duration_seconds)
    minimum = int(math.ceil(seconds * MIN_TARGET_WPM / 60.0))
    maximum = int(math.floor(seconds * MAX_TARGET_WPM / 60.0))
    return minimum, max(minimum, maximum)


def target_narration_words(duration_seconds: object) -> int:
    minimum, maximum = narration_word_range(duration_seconds)
    return int(round((minimum + maximum) / 2.0))


def trim_narration_to_word_range(text: object, duration_seconds: object) -> str:
    """Remove whole low-priority sentences when narration exceeds its budget."""
    narration = re.sub(r"\s+", " ", str(text or "")).strip()
    minimum, maximum = narration_word_range(duration_seconds)
    sentences = [
        part.strip()
        for part in re.split(r"(?<=[.!?])\s+", narration)
        if part.strip()
    ]
    if len(re.findall(r"\w+", narration, re.UNICODE)) <= maximum:
        return narration
    for index in range(len(sentences) - 2, 0, -1):
        candidate = " ".join([*sentences[:index], *sentences[index + 1 :]])
        word_count = len(re.findall(r"\w+", candidate, re.UNICODE))
        if word_count < minimum:
            continue
        sentences.pop(index)
        if word_count <= maximum:
            break
    return " ".join(sentences)
