# -*- coding: utf-8 -*-
"""Navigation item definitions.

File: app/ui/windows/navigation.py
Purpose: Define the canonical list of navigation items (label, key, stack index)
    shared by the :class:`~app.ui.widgets.sidebar.Sidebar` and
    :class:`~app.ui.main_window.MainWindow`, keeping the sidebar buttons,
    QStackedWidget pages, and Ctrl+1..8 shortcuts in lockstep.
Author: NewsFlow AI Team
Date: 2026-06-01
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NavItem:
    """A single navigation destination.

    Attributes:
        key: Stable machine identifier (e.g. ``"dashboard"``).
        label: Human-readable label shown in the expanded sidebar.
        icon: Short glyph/letter shown in the collapsed sidebar (system font;
            no custom font required, per Req 3.9).
        index: Position in the content :class:`QStackedWidget`.
    """

    key: str
    label: str
    icon: str
    index: int


# Canonical, ordered navigation items (Req 3.2). Indices match both the stacked
# widget pages and the Ctrl+1..8 shortcuts (Req 3.8).
# Updated 2026-06-01: Video Queue + Renderer consolidated into Video Studio.
# Updated 2026-06-01: AI Content Studio added (Rewrite -> AI script generation).
# Updated 2026-06-02: AI Content Studio + Content Studio merged into one Studio
#   page (inner tabs preserve both feature sets).
NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("dashboard", "Dashboard", "\u25a0", 0),
    NavItem("news_feed", "News Feed", "\u25a4", 1),
    NavItem("studio", "Content Studio", "\u2728", 2),
    NavItem("video_studio", "Video Studio", "\u25b6", 3),
    NavItem("tiktok_manager", "TikTok Manager", "\u25c9", 4),
    NavItem("youtube_manager", "YouTube Manager", "\u25b7", 5),
    NavItem("facebook_manager", "Facebook Manager", "\u24bb", 6),
    NavItem("reviewphim_tools", "Editor Tools", "\u2702", 7),
    NavItem("settings", "Settings", "\u2638", 8),
    NavItem("theme_editor", "Theme", "\u25d0", 9),
    NavItem("logs", "Logs", "\u2261", 10),
    NavItem("auto_video_publisher", "Auto Video Publisher", "\u25b6\u25cf", 11),
    NavItem("video_downloader", "T\u1ea3i video \u0111a n\u1ec1n t\u1ea3ng", "\u2913", 12),
)

