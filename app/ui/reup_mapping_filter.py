"""Pure visibility predicate for the Reup mapping table filter.

Extracted from ``reup_tab.py``. The pane reads the filter widgets and each
row's cell values, then asks :func:`mapping_row_visible` whether the row should
be shown. No Qt types are referenced here so the rule is trivially testable.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MappingFilterCriteria:
    """Active filter values (already lower-cased where comparison is case-insensitive)."""

    search: str = ""
    status: str = ""
    channel: str = ""
    video: str = ""
    date: str = ""


@dataclass(frozen=True)
class MappingRowValues:
    """The values pulled from a single mapping-table row."""

    haystack: str  # space-joined searchable text, lower-cased
    status_text: str  # status cell text, lower-cased
    channel_value: str  # channel id (or text fallback)
    video_value: str  # video path (or text fallback)
    schedule_text: str  # schedule cell text, trimmed


def mapping_row_visible(criteria: MappingFilterCriteria, row: MappingRowValues) -> bool:
    """Return ``True`` when ``row`` satisfies every active filter in ``criteria``.

    An empty criterion is treated as "no constraint". Search and status match
    as substrings; channel and video must match exactly; date matches as a
    schedule-time prefix (so a day filter keeps every time on that day).
    """
    return (
        (not criteria.search or criteria.search in row.haystack)
        and (not criteria.status or criteria.status in row.status_text)
        and (not criteria.channel or row.channel_value == criteria.channel)
        and (not criteria.video or row.video_value == criteria.video)
        and (not criteria.date or row.schedule_text.startswith(criteria.date))
    )
