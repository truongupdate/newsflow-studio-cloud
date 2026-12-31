"""Resolve Auto Publish proxy settings per platform/account."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProxyAssignment:
    platform: str
    account_id: str
    proxy_url: str
    mode: str
    source: str


def resolve_proxy(
    proxy_settings: dict[str, Any] | None,
    *,
    platform: str,
    account_id: str | None = None,
) -> ProxyAssignment | None:
    """Return the proxy selected for a platform/account, if any.

    Account-specific assignment wins, then platform default. Rotating mode uses
    the last resolved proxy from settings; the API rotation step can update that
    value before calling this resolver.
    """
    settings = proxy_settings if isinstance(proxy_settings, dict) else {}
    if not bool(settings.get("enabled")):
        return None

    platform_key = _normalize_platform(platform)
    account_key = str(account_id or "").strip()
    assignments = settings.get("assignments") if isinstance(settings.get("assignments"), dict) else {}
    account_assignments = assignments.get("accounts") if isinstance(assignments.get("accounts"), dict) else {}

    for key in _account_keys(platform_key, account_key):
        assignment = account_assignments.get(key)
        resolved = _resolve_assignment(
            assignment,
            settings=settings,
            platform=platform_key,
            account_id=account_key,
            source="account",
        )
        if resolved is not None:
            return resolved

    return _resolve_assignment(
        assignments.get(platform_key),
        settings=settings,
        platform=platform_key,
        account_id=account_key,
        source="platform",
    )


def _normalize_platform(platform: str) -> str:
    text = str(platform or "").strip().lower()
    if text in {"facebook-reels", "facebook_reels", "fb"}:
        return "facebook"
    if text in {"yt", "youtube-shorts"}:
        return "youtube"
    return text


def _account_keys(platform: str, account_id: str) -> list[str]:
    if not account_id:
        return []
    keys = [f"{platform}:{account_id}", account_id]
    if platform == "facebook":
        keys.insert(1, f"facebook-reels:{account_id}")
    return keys


def _resolve_assignment(
    assignment: object,
    *,
    settings: dict[str, Any],
    platform: str,
    account_id: str,
    source: str,
) -> ProxyAssignment | None:
    if not isinstance(assignment, dict):
        return None
    mode = str(assignment.get("mode") or "none").strip().lower()
    if mode in {"", "none", "off", "disabled"}:
        return None
    proxy_url = str(assignment.get("proxy") or "").strip()
    if mode == "static" and not proxy_url:
        proxy_url = _selected_static_proxy(settings)
    if mode == "rotating" and not proxy_url:
        rotating = settings.get("rotating") if isinstance(settings.get("rotating"), dict) else {}
        proxy_url = str(rotating.get("last_proxy") or "").strip()
    if mode == "manual" and not proxy_url:
        return None
    if not proxy_url:
        return None
    return ProxyAssignment(platform, account_id, proxy_url, mode, source)


def _selected_static_proxy(settings: dict[str, Any]) -> str:
    static = settings.get("static") if isinstance(settings.get("static"), dict) else {}
    items = static.get("items") if isinstance(static.get("items"), list) else []
    selected = {str(value) for value in static.get("selected_ids", []) or []}
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "")
        if selected and item_id not in selected:
            continue
        proxy = str(item.get("proxy_url") or item.get("proxy") or "").strip()
        if proxy:
            return proxy
    return ""
