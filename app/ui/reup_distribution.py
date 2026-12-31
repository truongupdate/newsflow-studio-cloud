"""Pure video<->channel distribution algorithms for the Reup mapping table.

Extracted from ``reup_tab.py``. ``distribution_pairs`` is side-effect free: it
takes the lists of videos and channels plus a ``label_for`` callback (to resolve
a human-readable channel label) and returns the list of (video, channel) pairs.
Logging / widget updates stay in the pane.
"""

from __future__ import annotations

import random as _random
from collections.abc import Callable
from pathlib import Path

# Supported distribution modes.
MODE_MANUAL = "manual"
MODE_ROUND_ROBIN = "round_robin"
MODE_RANDOM = "random"
MODE_FOLDER_PER_CHANNEL = "folder_per_channel"
MODE_ALL_CHANNELS = "all_channels"


def distribution_pairs(
    mode: str,
    videos: list[str],
    channels: list[str],
    *,
    label_for: Callable[[str], str] | None = None,
    rng: _random.Random | object = _random,
) -> list[tuple[str, str]]:
    """Return (video, channel) pairs for the given distribution ``mode``.

    - ``manual``: no automatic pairing.
    - ``round_robin``: each video to the next channel, cycling.
    - ``random``: each channel gets one randomly chosen video.
    - ``folder_per_channel``: pair a video with a channel when the video's
      parent folder name matches the channel id/label.
    - anything else (``all_channels``): full cross product.
    """
    if mode == MODE_MANUAL:
        return []
    if not videos or not channels:
        return []
    if mode == MODE_ROUND_ROBIN:
        return [(video, channels[index % len(channels)]) for index, video in enumerate(videos)]
    if mode == MODE_RANDOM:
        return [(rng.choice(videos), channel) for channel in channels]
    if mode == MODE_FOLDER_PER_CHANNEL:
        resolve = label_for or (lambda account_id: account_id)
        pairs: list[tuple[str, str]] = []
        for channel in channels:
            label = resolve(channel).lower()
            channel_key = channel.lower()
            for video in videos:
                parent = Path(video).parent.name.lower()
                if parent and (parent in label or parent in channel_key or channel_key in parent):
                    pairs.append((video, channel))
        return pairs
    return [(video, channel) for video in videos for channel in channels]
