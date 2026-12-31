"""Theme palettes.

File: app/ui/theme/palette.py
Purpose: Define dark and light color palettes as plain data so colors are never
    hardcoded inside widgets.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace

from app_newsflow_legacy.core.constants import THEME_DARK, THEME_LIGHT


@dataclass(frozen=True)
class Palette:
    """A named set of UI colors.

    All values are CSS-style color strings (hex or ``rgba(...)``).
    """

    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    text_muted: str
    primary: str
    primary_hover: str
    #: Translucent accent used for active-nav highlight and row selection.
    primary_soft: str
    success: str
    warning: str
    error: str
    info: str

    def as_dict(self) -> dict[str, str]:
        """Return the palette as a plain string mapping."""
        return {k: str(v) for k, v in asdict(self).items()}

    def with_overrides(self, overrides: Mapping[str, str]) -> Palette:
        """Return a copy with the given per-field color overrides applied.

        Only known, editable color fields are honored; the immutable ``name`` and
        any unknown keys are ignored so persisted overrides from an older schema
        never crash a newer build.

        Args:
            overrides: Mapping of palette field name to a CSS color string.

        Returns:
            A new :class:`Palette` with the overrides applied, or ``self`` when
            no valid override is supplied.
        """
        valid = {
            field: value
            for field, value in overrides.items()
            if field in PALETTE_FIELDS and isinstance(value, str) and value.strip()
        }
        if not valid:
            return self
        return replace(self, **valid)


DARK_PALETTE = Palette(
    name=THEME_DARK,
    bg="#101418",
    surface="#151a21",
    surface_alt="#202832",
    border="#303947",
    text="#eef2f6",
    text_muted="#9aa6b4",
    primary="#14b8a6",
    primary_hover="#0d9488",
    primary_soft="rgba(20, 184, 166, 0.18)",
    success="#22c55e",
    warning="#f59e0b",
    error="#f87171",
    info="#38bdf8",
)

LIGHT_PALETTE = Palette(
    name=THEME_LIGHT,
    bg="#f7f8fb",
    surface="#ffffff",
    surface_alt="#eef3f2",
    border="#d6dee4",
    text="#172026",
    text_muted="#64717f",
    primary="#0f766e",
    primary_hover="#115e59",
    primary_soft="rgba(15, 118, 110, 0.13)",
    success="#16a34a",
    warning="#d97706",
    error="#dc2626",
    info="#0284c7",
)

PALETTES: dict[str, Palette] = {
    DARK_PALETTE.name: DARK_PALETTE,
    LIGHT_PALETTE.name: LIGHT_PALETTE,
}


def get_palette(name: str) -> Palette:
    """Return the palette for a theme name, defaulting to dark.

    Args:
        name: Theme identifier (``"dark"`` or ``"light"``).

    Returns:
        The matching :class:`Palette`, or the dark palette if unknown.
    """
    return PALETTES.get(name, DARK_PALETTE)


# --- Editable field metadata (Theme Editor) ----------------------------------


@dataclass(frozen=True)
class PaletteField:
    """Editor metadata for a single editable palette color.

    Attributes:
        key: The :class:`Palette` field name (e.g. ``"primary"``).
        label: Human-readable label shown in the Theme Editor.
        group: UI-component grouping for the editor (e.g. ``"Surfaces"``).
        supports_alpha: Whether the value may carry an alpha channel
            (``rgba(...)``); only the translucent accent does.
    """

    key: str
    label: str
    group: str
    supports_alpha: bool = False


# Ordered, grouped catalog of editable palette colors. The Theme Editor renders
# one color row per entry, grouped by ``group``. Mirrors the UI components called
# out in the requirements (Sidebar/Topbar/Table/Buttons/Status labels...).
PALETTE_FIELD_SPECS: tuple[PaletteField, ...] = (
    PaletteField("bg", "Background", "Base"),
    PaletteField("surface", "Surface / Sidebar / Cards", "Base"),
    PaletteField("surface_alt", "Surface Alt / Table Header", "Base"),
    PaletteField("border", "Border / Divider", "Base"),
    PaletteField("text", "Text", "Typography"),
    PaletteField("text_muted", "Muted Text", "Typography"),
    PaletteField("primary", "Primary / Buttons", "Accent"),
    PaletteField("primary_hover", "Primary Hover", "Accent"),
    PaletteField("primary_soft", "Selected Row / Active Nav", "Accent", supports_alpha=True),
    PaletteField("success", "Success", "Status"),
    PaletteField("warning", "Warning", "Status"),
    PaletteField("error", "Error", "Status"),
    PaletteField("info", "Info", "Status"),
)

# Set of editable field names, used by :meth:`Palette.with_overrides` to filter
# persisted overrides down to known colors.
PALETTE_FIELDS: frozenset[str] = frozenset(spec.key for spec in PALETTE_FIELD_SPECS)


def palette_fields_by_group() -> dict[str, list[PaletteField]]:
    """Return the editable fields grouped by their ``group`` in catalog order.

    Returns:
        An ordered mapping of group name to its fields (insertion order matches
        :data:`PALETTE_FIELD_SPECS`).
    """
    groups: dict[str, list[PaletteField]] = {}
    for spec in PALETTE_FIELD_SPECS:
        groups.setdefault(spec.group, []).append(spec)
    return groups
