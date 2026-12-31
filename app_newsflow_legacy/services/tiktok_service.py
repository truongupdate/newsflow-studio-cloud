"""TikTok upload service backed by the external tiktok-uploader package."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, unquote, urlparse

import requests
from playwright.sync_api import sync_playwright

from app_newsflow_legacy.core.constants import TikTokAccountStatus
from app_newsflow_legacy.core.exceptions import TikTokUploadError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.tiktok_auth import TikTokAuthService, TikTokSession

logger = get_logger(__name__)

__all__ = [
    "TikTokService",
    "TikTokUploadOptions",
    "TikTokUploadRequest",
    "TikTokUploadResult",
    "TikTokUploaderClient",
]

TIKTOK_BROWSER_MODE_CHROME = "chrome"
TIKTOK_BROWSER_MODE_CLOAK = "cloak"
TIKTOK_BROWSER_MODE_GPM = "gpm"

# JS dùng để dọn các overlay TikTok hay chèn lên trang upload (onboarding tour
# `react-joyride`, banner cookie, dialog quảng bá tính năng mới). Các overlay
# này có ``pointer-events: auto`` nằm trên cùng nên chặn click vào ô caption /
# nút Post — đây là nguyên nhân package `tiktok-uploader` báo "Failed to set
# description" rồi "Failed to upload" mặc dù video đã được đẩy lên thành công.
_TIKTOK_OVERLAY_KILLER_JS = r"""
(() => {
  const selectors = [
    '#react-joyride-portal',
    '.react-joyride__overlay',
    '.react-joyride__spotlight',
    'div[role="presentation"][data-test-id="overlay"]',
    'tiktok-cookie-banner',
    '.TUXModal-overlay',
    'div[data-floating-ui-portal]',
  ];
  let removed = 0;
  for (const sel of selectors) {
    document.querySelectorAll(sel).forEach((node) => {
      try { node.remove(); removed += 1; } catch (e) {}
    });
  }
  // Belt-and-braces: any high-z-index full-screen overlay still intercepting
  // pointer events gets neutralised so clicks reach the caption box / Post.
  document.querySelectorAll('div[role="presentation"]').forEach((node) => {
    const style = window.getComputedStyle(node);
    const rect = node.getBoundingClientRect();
    if (
      style.position === 'fixed'
      && rect.width >= window.innerWidth * 0.8
      && rect.height >= window.innerHeight * 0.8
    ) {
      node.style.pointerEvents = 'none';
      removed += 1;
    }
  });
  return removed;
})();
"""



_TIKTOK_SCHEDULE_SWITCH_SELECTORS = [
    "xpath=//*[@data-e2e='schedule_container']//label[.//span[normalize-space()='Schedule'] or contains(normalize-space(.), 'Schedule') or contains(normalize-space(.), 'Lên lịch') or contains(normalize-space(.), 'Đặt lịch')]",
    "xpath=//*[@data-e2e='schedule_container']//input[@type='radio' and @value='schedule']",
    "xpath=//*[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'when to post')]//input[@type='radio' and @value='schedule']",
    "xpath=//input[@type='radio' and @value='schedule']",
    "xpath=//input[@type='checkbox' and (contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'schedule') or contains(translate(@name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'schedule'))]",
]


_TIKTOK_SCHEDULE_CONFIRM_SELECTORS = [
    "xpath=//div[@role='dialog' and (contains(., 'scheduled posting') or contains(., 'saved for scheduled'))]//button[contains(., 'Allow') or contains(., 'Confirm') or contains(., 'OK') or contains(., 'Got it')]",
    "xpath=//div[contains(@class, 'common-modal') and (contains(., 'scheduled posting') or contains(., 'saved for scheduled'))]//button[contains(., 'Allow') or contains(., 'Confirm') or contains(., 'OK') or contains(., 'Got it')]",
    "xpath=//button[contains(., 'Allow') or contains(., 'Confirm') or contains(., 'OK') or contains(., 'Got it')]",
]

_TIKTOK_SCHEDULE_CONFIRM_JS = r"""
(() => {
  const dialog = Array.from(document.querySelectorAll('[role="dialog"], .common-modal, .TUXModal'))
    .find((node) => /scheduled posting|saved for scheduled/i.test(node.innerText || node.textContent || ''));
  if (!dialog) return false;
  const buttons = Array.from(dialog.querySelectorAll('button, [role="button"]'));
  const wanted = buttons.find((button) => /allow|confirm|ok|got it/i.test(button.innerText || button.textContent || '')) || buttons[buttons.length - 1];
  if (!wanted) return false;
  wanted.scrollIntoView({block: 'center', inline: 'center'});
  wanted.click();
  return true;
})()
"""

_TIKTOK_SCHEDULE_SWITCH_JS = r"""
(() => {
  const textRe = /(schedule|lên lịch|đặt lịch)/i;
  const controlsFor = (root) => Array.from(root.querySelectorAll(
    'button[role="switch"], [role="switch"], button[aria-checked], [aria-checked], input[type="checkbox"]'
  ));
  const clickControl = (control) => {
    try {
      control.scrollIntoView({block: 'center', inline: 'center'});
      control.click();
      return true;
    } catch (e) {
      return false;
    }
  };

  const textNodes = Array.from(document.querySelectorAll('label, div, span, p, button'))
    .filter((node) => textRe.test(node.innerText || node.textContent || ''));
  for (const node of textNodes) {
    const roots = [
      node.closest('label'),
      node.closest('[data-e2e]'),
      node.parentElement,
      node.parentElement && node.parentElement.parentElement,
      node.closest('div'),
    ].filter(Boolean);
    for (const root of roots) {
      for (const control of controlsFor(root)) {
        if (clickControl(control)) return true;
      }
    }
    let sibling = node.nextElementSibling;
    for (let i = 0; i < 8 && sibling; i += 1, sibling = sibling.nextElementSibling) {
      if (sibling.matches && sibling.matches('button[role="switch"], [role="switch"], button[aria-checked], [aria-checked], input[type="checkbox"]')) {
        if (clickControl(sibling)) return true;
      }
      for (const control of controlsFor(sibling)) {
        if (clickControl(control)) return true;
      }
    }
  }
  return false;
})()
"""
def _kill_tiktok_overlays(page: Any) -> None:
    """Best-effort overlay sweep on a Playwright page.

    Called right after ``_go_to_upload`` (and again before ``_post_video``) so
    the upload form is actually clickable. ``Page.evaluate`` swallows JS errors
    in our JSON return path; any Python exception is logged and ignored — the
    upload should still try to proceed if overlay removal fails.
    """
    try:
        removed = page.evaluate(_TIKTOK_OVERLAY_KILLER_JS)
        if removed:
            logger.info("TikTok overlay killer removed %s nodes", removed)
    except Exception as exc:
        logger.debug("TikTok overlay killer failed: %s", exc)


def _first_locator(locator: Any) -> Any:
    first = getattr(locator, "first", None)
    if callable(first):
        return first()
    return first or locator


def _click_tiktok_schedule_switch(page: Any) -> None:
    """Click TikTok's schedule switch without relying on dynamic tux-* ids."""
    last_error: Exception | None = None
    for selector in _TIKTOK_SCHEDULE_SWITCH_SELECTORS:
        try:
            locator = _first_locator(page.locator(selector))
            locator.wait_for(state="visible", timeout=3_000)
            try:
                locator.scroll_into_view_if_needed()
            except Exception:
                pass
            locator.click(timeout=5_000)
            logger.info("TikTok schedule switch clicked with selector: %s", selector)
            return
        except Exception as exc:
            last_error = exc
            logger.debug("TikTok schedule switch selector failed (%s): %s", selector, exc)

    try:
        clicked = bool(page.evaluate(_TIKTOK_SCHEDULE_SWITCH_JS))
        if clicked:
            logger.info("TikTok schedule switch clicked with JS fallback")
            return
    except Exception as exc:
        last_error = exc
        logger.debug("TikTok schedule switch JS fallback failed: %s", exc)

    if last_error is not None:
        raise last_error
    raise RuntimeError("TikTok schedule switch not found")


def _confirm_tiktok_schedule_permission(page: Any) -> bool:
    """Accept TikTok's one-time scheduled-posting storage modal if shown."""
    for selector in _TIKTOK_SCHEDULE_CONFIRM_SELECTORS:
        try:
            locator = _first_locator(page.locator(selector))
            locator.wait_for(state="visible", timeout=3_000)
            try:
                locator.scroll_into_view_if_needed()
            except Exception:
                pass
            locator.click(timeout=5_000)
            logger.info("TikTok schedule permission confirmed with selector: %s", selector)
            with suppress(Exception):
                page.wait_for_timeout(1_000)
            return True
        except Exception as exc:
            logger.debug("TikTok schedule permission selector failed (%s): %s", selector, exc)
    try:
        clicked = bool(page.evaluate(_TIKTOK_SCHEDULE_CONFIRM_JS))
        if clicked:
            logger.info("TikTok schedule permission confirmed with JS fallback")
            with suppress(Exception):
                page.wait_for_timeout(1_000)
            return True
    except Exception as exc:
        logger.debug("TikTok schedule permission JS fallback failed: %s", exc)
    return False

def _set_tiktok_schedule_inputs(page: Any, schedule: datetime) -> bool:
    """Set TikTok Studio's current inline date/time schedule controls."""
    payload = {
        "date": schedule.strftime("%Y-%m-%d"),
        "time": schedule.strftime("%H:%M"),
    }
    script = r"""
(payload) => {
  try {
    const root = document.querySelector('[data-e2e="schedule_container"]');
    if (!root) return {ok: false, reason: 'schedule_container not found'};
    const inputs = Array.from(root.querySelectorAll('input[type="text"], input.TUXTextInputCore-input'));
    const timeInput = inputs.find((input) => /^\d{1,2}:\d{2}$/.test(input.value || ''));
    const dateInput = inputs.find((input) => /^\d{4}-\d{2}-\d{2}$/.test(input.value || ''));
    if (!timeInput || !dateInput) {
      return {
        ok: false,
        reason: 'date/time inputs not found',
        values: inputs.map((input) => input.value || ''),
        text: (root.innerText || root.textContent || '').slice(0, 500),
      };
    }
    const setNativeValue = (input, value) => {
      input.scrollIntoView({block: 'center', inline: 'center'});
      input.removeAttribute('readonly');
      const descriptor = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
      if (descriptor && descriptor.set) descriptor.set.call(input, value);
      input.value = value;
      const inputEvent = typeof InputEvent === 'function'
        ? new InputEvent('input', {bubbles: true, inputType: 'insertText', data: value})
        : new Event('input', {bubbles: true});
      input.dispatchEvent(inputEvent);
      input.dispatchEvent(new Event('change', {bubbles: true}));
      input.dispatchEvent(new Event('blur', {bubbles: true}));
      input.setAttribute('readonly', '');
    };
    setNativeValue(dateInput, payload.date);
    setNativeValue(timeInput, payload.time);
    return {
      ok: dateInput.value === payload.date && timeInput.value === payload.time,
      date: dateInput.value,
      time: timeInput.value,
      values: inputs.map((input) => input.value || ''),
    };
  } catch (error) {
    return {ok: false, reason: String(error && (error.message || error)), stack: String(error && error.stack || '')};
  }
}
"""
    with suppress(Exception):
        _first_locator(
            page.locator("xpath=//*[@data-e2e='schedule_container']//input[@type='text']")
        ).wait_for(state="visible", timeout=8_000)

    last_result: Any = None
    for attempt in range(1, 9):
        try:
            result = page.evaluate(script, payload)
        except TypeError:
            result = page.evaluate(
                script.replace("(payload) =>", "(() =>")
                .replace("payload.date", json.dumps(payload["date"]))
                .replace("payload.time", json.dumps(payload["time"]))
            )
        except Exception as exc:
            last_result = repr(exc)
            logger.info("TikTok inline schedule input setter attempt %s failed: %s", attempt, exc)
            with suppress(Exception):
                page.wait_for_timeout(500)
            continue

        last_result = result
        ok = bool(result.get("ok") if isinstance(result, dict) else result)
        if ok:
            logger.info("TikTok schedule set with inline inputs: %s %s", payload["date"], payload["time"])
            with suppress(Exception):
                page.wait_for_timeout(500)
            return True
        logger.info("TikTok inline schedule input setter attempt %s returned: %s", attempt, result)
        with suppress(Exception):
            page.wait_for_timeout(500)

    logger.info("TikTok inline schedule input setter gave up: %s", last_result)
    return False
def _patch_tiktok_schedule(upload_mod: Any) -> None:
    """Patch upstream schedule picker to survive TikTok dynamic selector churn."""
    if getattr(upload_mod, "_newsflow_schedule_patched", False):
        return
    if not callable(getattr(upload_mod, "_set_schedule_video", None)):
        return

    def patched_schedule(page: Any, schedule: datetime) -> None:
        upload_mod.logger.debug(upload_mod.green("Setting schedule"))
        timezone_str = page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone")
        driver_timezone = upload_mod.pytz.timezone(timezone_str)
        schedule_local = schedule.astimezone(driver_timezone)

        try:
            _kill_tiktok_overlays(page)
            _click_tiktok_schedule_switch(page)
            _confirm_tiktok_schedule_permission(page)
            if not _set_tiktok_schedule_inputs(page, schedule_local):
                upload_mod.__date_picker(page, schedule_local.month, schedule_local.day)
                upload_mod.__time_picker(page, schedule_local.hour, schedule_local.minute)
        except Exception as exc:
            msg = f"Failed to set schedule: {exc}"
            upload_mod.logger.error(upload_mod.red(msg))
            raise upload_mod.FailedToUpload() from exc

    patched_schedule.__name__ = "_set_schedule_video"
    patched_schedule.__doc__ = getattr(upload_mod._set_schedule_video, "__doc__", None)
    upload_mod._set_schedule_video = patched_schedule
    upload_mod._newsflow_schedule_patched = True
    logger.info("Patched tiktok_uploader.upload schedule picker.")

def _patch_tiktok_uploader_overlays() -> None:
    """Wrap ``tiktok_uploader.upload`` so overlays are killed before each step.

    The upstream package walks straight from ``_go_to_upload`` to
    ``_set_interactivity`` / ``_set_description`` / ``_post_video``. When TikTok
    shows the onboarding tour these later steps fail because a fixed overlay
    eats their click. We monkey-patch each function with a thin wrapper that
    runs the overlay killer first; idempotent (won't double-wrap) so importing
    this module twice — once from Auto Publish and once from the manager tab —
    still ends up with a single layer of patches.
    """
    try:
        upload_mod = importlib.import_module("tiktok_uploader.upload")
    except ImportError:
        logger.debug("tiktok_uploader.upload not installed; skipping overlay patch")
        return
    overlay_already_patched = bool(getattr(upload_mod, "_newsflow_overlay_patched", False))

    def _wrap(name: str) -> None:
        original = getattr(upload_mod, name, None)
        if original is None or not callable(original):
            return

        def patched(page, *args, **kwargs):
            _kill_tiktok_overlays(page)
            return original(page, *args, **kwargs)

        patched.__name__ = original.__name__
        patched.__doc__ = original.__doc__
        setattr(upload_mod, name, patched)

    if not overlay_already_patched:
        for fn_name in (
            "_set_interactivity",
            "_set_description",
            "_remove_split_window",
            "_post_video",
        ):
            _wrap(fn_name)

        upload_mod._newsflow_overlay_patched = True  # type: ignore[attr-defined]
        logger.info("Patched tiktok_uploader.upload to kill onboarding overlays.")

    _patch_tiktok_schedule(upload_mod)

# Apply the patch as soon as this module loads — both Auto Publish and the
# TikTok manager tab import this module before driving an upload, so the patch
# is guaranteed to be in place before any browser flow runs.
_patch_tiktok_uploader_overlays()
DEFAULT_GPM_API_URL = "http://127.0.0.1:19995"


@dataclass(frozen=True)
class TikTokUploadOptions:
    """User-controlled TikTok upload switches."""

    comments_enabled: bool = True
    duet_enabled: bool = True
    stitch_enabled: bool = True
    schedule_time: datetime | None = None
    browser_mode: str = TIKTOK_BROWSER_MODE_CHROME
    gpm_profile_id: str | None = None
    gpm_api_url: str = DEFAULT_GPM_API_URL

@dataclass(frozen=True)
class TikTokUploadRequest:
    """A normalized TikTok upload request."""

    video_path: Path
    caption: str
    hashtags: list[str]
    mentions: list[str]
    session: TikTokSession
    proxy: str | None = None
    options: TikTokUploadOptions = field(default_factory=TikTokUploadOptions)

    @property
    def description(self) -> str:
        """Return caption combined with hashtags and mentions."""
        tags = [f"#{tag.lstrip('#')}" for tag in self.hashtags if tag.strip()]
        mentions = [f"@{name.lstrip('@')}" for name in self.mentions if name.strip()]
        return " ".join(part for part in [self.caption.strip(), *tags, *mentions] if part)

@dataclass(frozen=True)
class TikTokUploadResult:
    """Outcome from tiktok-uploader."""

    success: bool
    post_url: str | None = None
    raw: Any | None = None

class TikTokUploaderProtocol(Protocol):
    """Port for the external uploader wrapper, injectable in tests."""

    async def upload(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        """Upload a video with tiktok-uploader."""
        ...

class TikTokUploaderClient:
    """Adapter around the installed ``tiktok-uploader`` package."""

    async def upload(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        """Call the external package without blocking the Qt thread."""
        return await asyncio.to_thread(self._upload_sync, request)

    def _upload_sync(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        """Run the uploader in a worker thread."""
        if not request.video_path.is_file():
            raise TikTokUploadError(f"TikTok video file not found: {request.video_path}")
        if self._browser_mode(request) == TIKTOK_BROWSER_MODE_GPM:
            return self._upload_with_gpm(request)
        try:
            return self._upload_with_class_api(request)
        except ImportError:
            return self._upload_with_function_api(request)

    def _upload_with_gpm(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        """Attach to a live GPM browser profile and reuse package upload selectors."""
        profile_id = str(request.options.gpm_profile_id or "").strip()
        if not profile_id:
            raise TikTokUploadError("TikTok GPM mode requires a GPM profile id.")

        remote_debugging_address = self._start_gpm_profile(
            api_url=str(request.options.gpm_api_url or DEFAULT_GPM_API_URL),
            profile_id=profile_id,
        )
        upload_module = importlib.import_module("tiktok_uploader.upload")
        playwright = sync_playwright().start()
        page = None
        try:
            browser = playwright.chromium.connect_over_cdp(f"http://{remote_debugging_address}")
            if not browser.contexts:
                raise TikTokUploadError(
                    "GPM browser profile connected, but no Playwright context was available."
                )
            context = browser.contexts[0]
            page = context.new_page()
            page.set_default_timeout(60_000)
            upload_module.complete_upload_form(
                page,
                str(request.video_path),
                request.description,
                request.options.schedule_time,
                False,
                None,
                None,
                "everyone",
                1,
                False,
                comment=request.options.comments_enabled,
                stitch=request.options.stitch_enabled,
                duet=request.options.duet_enabled,
            )
            return TikTokUploadResult(
                success=True,
                post_url=None,
                raw={
                    "browser_mode": TIKTOK_BROWSER_MODE_GPM,
                    "profile_id": profile_id,
                    "remote_debugging_address": remote_debugging_address,
                },
            )
        finally:
            if page is not None:
                with suppress(Exception):
                    page.close()
            with suppress(Exception):
                playwright.stop()
        return final_cookies

    def _upload_with_class_api(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        module = importlib.import_module("tiktok_uploader")
        uploader_cls = module.TikTokUploader
        uploader = uploader_cls(**self._auth_kwargs(request))
        try:
            result = uploader.upload_video(**self._upload_kwargs(request))
            return TikTokUploadResult(
                success=bool(result),
                post_url=self._post_url(result),
                raw=result,
            )
        finally:
            self._close_upload_resources(uploader)

    def _upload_with_function_api(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        upload_module = importlib.import_module("tiktok_uploader.upload")
        kwargs = self._upload_kwargs(request)
        kwargs.update(self._auth_kwargs(request))
        try:
            result = upload_module.upload_video(**kwargs)
            return TikTokUploadResult(
                success=not bool(result),
                post_url=self._post_url(result),
                raw=result,
            )
        finally:
            self._close_upload_resources(upload_module)

    def _close_upload_resources(self, target: object) -> None:
        """Best-effort cleanup for browser resources opened by tiktok-uploader."""
        seen: set[int] = set()
        for resource in self._upload_cleanup_targets(target):
            resource_id = id(resource)
            if resource_id in seen:
                continue
            seen.add(resource_id)
            self._close_one_resource(resource)

    @staticmethod
    def _upload_cleanup_targets(target: object) -> list[object]:
        """Return likely browser/session resources held by an uploader object."""
        resources: list[object] = []
        for attr in ("driver", "browser", "context", "page"):
            resource = getattr(target, attr, None)
            if resource is not None:
                resources.append(resource)
        resources.append(target)
        return resources

    @staticmethod
    def _close_one_resource(resource: object) -> None:
        """Call a close/quit method on one browser resource if available."""
        for method_name in ("quit", "close", "stop"):
            method = getattr(resource, method_name, None)
            if not callable(method):
                continue
            try:
                method()
                logger.info(
                    "Closed TikTok uploader browser resource: %s.%s",
                    type(resource).__name__,
                    method_name,
                )
            except Exception as exc:  # pragma: no cover - defensive cleanup path
                logger.warning(
                    "Failed to close TikTok uploader browser resource %s.%s: %s",
                    type(resource).__name__,
                    method_name,
                    exc,
                )
            return

    def _upload_kwargs(self, request: TikTokUploadRequest) -> dict[str, Any]:
        """Build upload kwargs accepted by tiktok-uploader 1.2.x."""
        kwargs: dict[str, Any] = {
            "filename": str(request.video_path),
            "description": request.description,
            "comment": request.options.comments_enabled,
            "duet": request.options.duet_enabled,
            "stitch": request.options.stitch_enabled,
        }
        if request.options.schedule_time is not None:
            kwargs["schedule"] = request.options.schedule_time
        return kwargs

    def _auth_kwargs(self, request: TikTokUploadRequest) -> dict[str, Any]:
        """Build authentication kwargs for tiktok-uploader 1.2.x."""
        kwargs: dict[str, Any] = {}
        if request.session.storage_state_path:
            kwargs["cookies"] = request.session.storage_state_path
        if request.session.cookies:
            kwargs["cookies_list"] = request.session.cookies
        if request.session.sessionid:
            kwargs["sessionid"] = request.session.sessionid
        if request.proxy:
            kwargs["proxy"] = self._proxy_dict(request.proxy)
        headless_env = os.getenv("TIKTOK_HEADLESS", "").strip().lower()
        is_headless_linux = sys.platform.startswith("linux") and not os.getenv("DISPLAY")
        if headless_env in {"1", "true", "yes"} or (headless_env == "" and is_headless_linux):
            kwargs["headless"] = True
            kwargs["browser"] = os.getenv("TIKTOK_BROWSER", "chromium").strip() or "chromium"
        return kwargs

    @staticmethod
    def _browser_mode(request: TikTokUploadRequest) -> str:
        return str(request.options.browser_mode or TIKTOK_BROWSER_MODE_CHROME).strip().lower()

    @staticmethod
    def _start_gpm_profile(api_url: str, profile_id: str) -> str:
        base = api_url.strip().rstrip("/") or DEFAULT_GPM_API_URL
        if base.endswith("/api/v3"):
            endpoint = f"{base}/profiles/start/{quote(profile_id, safe='')}"
        else:
            endpoint = f"{base}/api/v3/profiles/start/{quote(profile_id, safe='')}"

        try:
            response = requests.get(endpoint, timeout=30)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise TikTokUploadError(f"Could not start GPM profile {profile_id}: {exc}") from exc
        except ValueError as exc:
            raise TikTokUploadError(f"GPM returned invalid JSON for profile {profile_id}.") from exc
        if not isinstance(payload, dict):
            raise TikTokUploadError(f"Unexpected GPM response: {payload!r}")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict):
            raise TikTokUploadError(f"Unexpected GPM response data: {payload!r}")

        remote_debugging_address = data.get("remote_debugging_address") or data.get(
            "remote_debugging_url"
        )
        if not remote_debugging_address:
            raise TikTokUploadError(f"GPM did not return a remote debugging address: {payload!r}")

        normalized = str(remote_debugging_address).strip()
        parsed = urlparse(normalized)
        if parsed.netloc:
            return parsed.netloc
        if parsed.path and not parsed.scheme:
            return parsed.path.lstrip("/")
        if "://" in normalized:
            return normalized.split("://", 1)[1].strip("/")
        return normalized

    @staticmethod
    def _proxy_dict(value: str) -> dict[str, str]:
        """Convert a proxy URL/string into tiktok-uploader's ProxyDict shape."""
        parsed = urlparse(value)
        if parsed.hostname and parsed.port:
            host = f"{parsed.scheme}://{parsed.hostname}" if parsed.scheme else parsed.hostname
            proxy: dict[str, str] = {"host": host, "port": str(parsed.port)}
            if parsed.username:
                proxy["user"] = unquote(parsed.username)
            if parsed.password:
                proxy["password"] = unquote(parsed.password)
            return proxy

        host, sep, port = value.rpartition(":")
        if sep and host and port:
            return {"host": host, "port": port}
        return {"host": value, "port": ""}

    @staticmethod
    def _post_url(result: Any) -> str | None:
        """Best-effort public URL extraction from package return values."""
        if isinstance(result, dict):
            for key in ("url", "post_url", "video_url"):
                value = result.get(key)
                if value:
                    return str(value)
        value = getattr(result, "post_url", None) or getattr(result, "url", None)
        return str(value) if value else None

    @classmethod
    def open_profile(
        cls,
        *,
        browser_mode: str,
        session: TikTokSession,
        proxy: str | None = None,
        profile_id: str | None = None,
        gpm_api_url: str = DEFAULT_GPM_API_URL,
        user_data_dir: str | Path | None = None,
        start_url: str = "https://www.tiktok.com",
    ) -> dict[str, Any]:
        """Open a real browser window that already contains the account.

        In GPM mode the GPM app launches its own browser for the profile; this
        only triggers the start API and returns the remote-debugging address.
        In Chrome mode a persistent Playwright Chromium window is launched with
        the account cookies applied, then kept open until the user closes it.
        """
        if (browser_mode or "").strip().lower() == TIKTOK_BROWSER_MODE_GPM:
            pid = str(profile_id or "").strip()
            if not pid:
                raise TikTokUploadError("GPM mode requires a GPM profile id to open.")
            url = cls._start_gpm_profile(api_url=gpm_api_url, profile_id=pid)
            return {"url": url, "cookies": []}
        cookies = cls._open_chrome_profile(
            session=session,
            proxy=proxy,
            user_data_dir=user_data_dir,
            start_url=start_url,
            browser_mode=browser_mode,
        )
        return {"url": start_url, "cookies": cookies}

    @classmethod
    def _open_chrome_profile(
        cls,
        *,
        session: TikTokSession,
        proxy: str | None,
        user_data_dir: str | Path | None,
        start_url: str,
        browser_mode: str = "chrome",
    ) -> list[dict[str, Any]]:
        """Launch a persistent Chromium window with the account cookies loaded.

        Blocks until the user closes the browser so the caller (a background
        worker) keeps the Playwright process alive for the whole session.
        """
        cookies = cls._session_cookies(session)
        final_cookies = []
        playwright = None
        context = None
        try:
            launch_kwargs: dict[str, Any] = {"headless": False}
            if proxy:
                launch_kwargs["proxy"] = cls._playwright_proxy(proxy)
            
            if browser_mode == TIKTOK_BROWSER_MODE_CLOAK:
                import cloakbrowser
                cloak_kwargs = launch_kwargs.copy()
                cloak_kwargs["humanize"] = True
                # Integrate latest CloakBrowser v0.5.9 technologies:
                cloak_kwargs["geoip"] = True  # Auto-resolves proxy exit IP & spoofs WebRTC ICE
                
                args = list(cloak_kwargs.get("args", []))
                if "--fingerprint-webrtc-ip=auto" not in args:
                    args.append("--fingerprint-webrtc-ip=auto")
                cloak_kwargs["args"] = args
                
                # Ensure we run headed if not explicitly headless (some anti-detect systems require headed mode)
                if cloak_kwargs.get("headless") is not True:
                    cloak_kwargs["headless"] = False
                    
                if user_data_dir:
                    Path(user_data_dir).mkdir(parents=True, exist_ok=True)
                    context = cloakbrowser.launch_persistent_context(
                        str(user_data_dir), **cloak_kwargs
                    )
                else:
                    browser = cloakbrowser.launch(**cloak_kwargs)
                    context = browser.new_context()
            else:
                playwright = sync_playwright().start()
                if user_data_dir:
                    Path(user_data_dir).mkdir(parents=True, exist_ok=True)
                    context = playwright.chromium.launch_persistent_context(
                        str(user_data_dir), **launch_kwargs
                    )
                else:
                    browser = playwright.chromium.launch(**launch_kwargs)
                    context = browser.new_context()
            if cookies:
                try:
                    # Force cookies to be persistent (1 year expiry) so Chrome doesn't delete them on close
                    import time
                    future_expiry = int(time.time()) + 31536000
                    for c in cookies:
                        if "expires" not in c or c["expires"] < future_expiry - 31536000:
                            c["expires"] = future_expiry
                            
                    should_inject = True
                    if user_data_dir:
                        existing = context.cookies()
                        
                        db_sessionid = next((c.get("value") for c in cookies if c.get("name") == "sessionid"), None)
                        browser_sessionid = next((c.get("value") for c in existing if c.get("name") == "sessionid"), None)
                        
                        if browser_sessionid and db_sessionid == browser_sessionid:
                            # The browser already has the exact same sessionid.
                            # Skip injection so we don't overwrite fresh anti-bot tokens (msToken, etc.) that Chrome collected.
                            should_inject = False
                            print("DEBUG: Persistent context already has the same sessionid. Skipping injection to preserve fresh tokens.")
                        elif browser_sessionid:
                            print(f"DEBUG: Session ID changed from {browser_sessionid[:5]}... to {db_sessionid[:5]}... Forcing injection.")
                            context.clear_cookies()
                    
                    if should_inject:
                        context.add_cookies(cookies)
                        print(f"DEBUG: Successfully added {len(cookies)} cookies to context.")
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).error(f"Failed to add cookies: {e}\nCookies: {cookies}")
                    print(f"FAILED TO ADD COOKIES: {e}")
            page = context.pages[0] if context.pages else context.new_page()
            with suppress(Exception):
                page.goto(start_url, wait_until="domcontentloaded", timeout=60_000)
            closed = {"flag": False}
            context.on("close", lambda *_a: closed.__setitem__("flag", True))
            while not closed["flag"]:
                time.sleep(0.5)
                try:
                    if not context.pages:
                        # Grab cookies before breaking, while context is still alive
                        try:
                            final_cookies = context.cookies()
                        except Exception:
                            pass
                        break
                except Exception:
                    break
            # Also try grabbing if flag was set via close event
            if not final_cookies and not context.pages:
                try:
                    final_cookies = context.cookies()
                except Exception:
                    pass
        finally:
            with suppress(Exception):
                if context is not None:
                    context.close()
            with suppress(Exception):
                playwright.stop()
        return final_cookies

    @classmethod
    def _session_cookies(cls, session: TikTokSession) -> list[dict[str, Any]]:
        """Build a Playwright cookie list from a stored session."""
        if session.cookies:
            return [cls._normalize_cookie(c) for c in session.cookies if isinstance(c, dict)]
        if session.storage_state_path:
            try:
                raw = json.loads(Path(session.storage_state_path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
                return [cls._normalize_cookie(c) for c in raw["cookies"] if isinstance(c, dict)]
        if session.sessionid:
            return [
                {
                    "name": "sessionid",
                    "value": session.sessionid,
                    "domain": ".tiktok.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                }
            ]
        return []

    @staticmethod
    def _normalize_cookie(cookie: dict[str, Any]) -> dict[str, Any]:
        """Coerce a stored cookie into a Playwright-accepted cookie dict."""
        result: dict[str, Any] = {
            "name": str(cookie.get("name") or ""),
            "value": str(cookie.get("value") or ""),
            "domain": str(cookie.get("domain") or ".tiktok.com"),
            "path": str(cookie.get("path") or "/"),
        }
        if "secure" in cookie:
            result["secure"] = bool(cookie.get("secure"))
        if "httpOnly" in cookie or "httponly" in cookie:
            result["httpOnly"] = bool(cookie.get("httpOnly", cookie.get("httponly")))
        with suppress(TypeError, ValueError):
            expires = float(cookie.get("expires", 0) or 0)
            if expires > 0:
                result["expires"] = expires
        same_site = cookie.get("sameSite") or cookie.get("samesite")
        if isinstance(same_site, str) and same_site.capitalize() in {"Strict", "Lax", "None"}:
            result["sameSite"] = same_site.capitalize()
        return result

    @classmethod
    def _playwright_proxy(cls, value: str) -> dict[str, str]:
        """Convert a proxy string into Playwright's ``proxy`` launch option."""
        parsed = urlparse(value if "://" in value else f"http://{value}")
        server = (
            f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
            if parsed.hostname and parsed.port
            else value
        )
        proxy: dict[str, str] = {"server": server}
        if parsed.username:
            proxy["username"] = unquote(parsed.username)
        if parsed.password:
            proxy["password"] = unquote(parsed.password)
        return proxy

class TikTokService:
    """Application-facing TikTok upload service."""

    def __init__(self, uploader: TikTokUploaderProtocol | None = None) -> None:
        self._uploader = uploader or TikTokUploaderClient()

    def validate_upload_request(self, request: TikTokUploadRequest) -> None:
        """Run local no-network validation shared by real and dry-run uploads."""
        if self._browser_mode(request) == TIKTOK_BROWSER_MODE_GPM:
            profile_id = str(request.options.gpm_profile_id or "").strip()
            if not profile_id:
                raise TikTokUploadError("TikTok GPM mode requires a GPM profile id.")
            return
        if not request.session.sessionid and not request.session.cookies:
            raise TikTokUploadError("TikTok account has no saved session or cookies.")
        status = TikTokAuthService().status_for_session(request.session)
        if status is TikTokAccountStatus.EXPIRED:
            raise TikTokUploadError("TikTok account session is expired.")

    @staticmethod
    def _browser_mode(request: TikTokUploadRequest) -> str:
        return TikTokUploaderClient._browser_mode(request)

    async def upload_video(self, request: TikTokUploadRequest) -> TikTokUploadResult:
        """Validate and upload a TikTok video."""
        self.validate_upload_request(request)
        logger.info("Uploading TikTok video: %s", request.video_path)
        return await self._uploader.upload(request)
