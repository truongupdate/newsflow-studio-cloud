"""Persistent settings store for the Auto Publish pipeline.

Mirrors the four-tab settings dialog (Source / Script / Video / Schedule) into
``AppConfig.ui_tab_settings["auto_publish"]`` so every control hydrates from
the same JSON the rest of the app already reads through AppConfig. This is
the seam the pipeline reads from at run time, not the dialog widget tree.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.core.config import AppConfig

logger = logging.getLogger(__name__)

TAB_KEY = "auto_publish"


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


@dataclass
class AutoPublishSettings:
    """In-memory mirror of the settings dialog state."""

    news_sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    crawl: dict[str, Any] = field(default_factory=dict)
    script: dict[str, Any] = field(default_factory=dict)
    video: dict[str, Any] = field(default_factory=dict)
    schedule: dict[str, Any] = field(default_factory=dict)
    proxy: dict[str, Any] = field(default_factory=dict)
    affiliate: dict[str, Any] = field(default_factory=dict)
    donate: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "news_sources": {k: _as_dict(v) for k, v in self.news_sources.items()},
            "crawl": _as_dict(self.crawl),
            "script": _as_dict(self.script),
            "video": _as_dict(self.video),
            "schedule": _as_dict(self.schedule),
            "proxy": _as_dict(self.proxy),
            "affiliate": _as_dict(self.affiliate),
            "donate": _as_dict(self.donate),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "AutoPublishSettings":
        data = _as_dict(data)
        return cls(
            news_sources={k: _as_dict(v) for k, v in _as_dict(data.get("news_sources")).items()},
            crawl=_as_dict(data.get("crawl")),
            script=_as_dict(data.get("script")),
            video=_as_dict(data.get("video")),
            schedule=_as_dict(data.get("schedule")),
            proxy=_as_dict(data.get("proxy")),
            affiliate=_as_dict(data.get("affiliate")),
            donate=_as_dict(data.get("donate")),
        )


class AutoPublishSettingsStore:
    """Read/write Auto Publish settings through AppConfig.

    The store is intentionally thin: it owns no state beyond the AppConfig it
    was constructed with, so callers can either share a single AppConfig
    instance across the app or pass a fresh one to keep things isolated.
    """

    def __init__(self, config: AppConfig | None = None):
        self._reload_on_load = False
        if config is not None:
            self._config = config
            return
        # AppConfig.load() may not exist when the legacy pydantic AppConfig is
        # aliased in (e.g. inside the test harness). Fall back to None so the
        # store still works in-memory instead of blowing up at construction.
        loader = getattr(AppConfig, "load", None)
        if callable(loader):
            try:
                self._config = loader()
                self._reload_on_load = True
            except Exception:
                logger.exception("AppConfig.load() failed, using in-memory fallback")
                self._config = None
        else:
            self._config = None

    @property
    def config(self) -> AppConfig | None:
        return self._config

    def load(self) -> AutoPublishSettings:
        # The settings dialog and the long-lived pipeline own separate store
        # instances. Refresh the default file-backed store so a pipeline that
        # was created before the user clicked Save sees the latest selections.
        if self._reload_on_load:
            loader = getattr(AppConfig, "load", None)
            if callable(loader):
                try:
                    self._config = loader()
                except Exception:
                    logger.exception(
                        "Failed to refresh Auto Publish settings; using cached config"
                    )
        raw_bucket = getattr(self._config, "ui_tab_settings", None) if self._config else None
        raw = _as_dict(raw_bucket).get(TAB_KEY)
        return AutoPublishSettings.from_dict(raw)

    def save(self, settings: AutoPublishSettings) -> None:
        if self._config is None:
            logger.warning("AutoPublishSettingsStore: no AppConfig — save is a no-op")
            return
        bucket = getattr(self._config, "ui_tab_settings", None)
        if not isinstance(bucket, dict):
            bucket = {}
            try:
                self._config.ui_tab_settings = bucket
            except Exception:
                logger.exception("Failed to attach ui_tab_settings to config")
                return
        bucket[TAB_KEY] = settings.to_dict()
        save_fn = getattr(self._config, "save", None)
        if not callable(save_fn):
            return
        try:
            save_fn()
        except Exception:
            logger.exception("Failed to persist Auto Publish settings")
            raise
