"""CI guard: every tr() key used in code must exist in vi.json + en.json.

This is the test we missed when the Facebook context-menu shipped with raw
``facebook_manager.ctx_*`` strings instead of Vietnamese labels.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.check_i18n_keys import check  # noqa: E402


def test_no_missing_translation_keys() -> None:
    report = check(strict=False)
    failures: list[str] = []
    for target in report["targets"]:
        for locale in target["locales"]:
            missing = locale["missing_in_locale"]
            if missing:
                preview = ", ".join(missing[:10])
                more = "" if len(missing) <= 10 else f" (+{len(missing) - 10} more)"
                failures.append(
                    f"{locale['file']}: {len(missing)} missing — {preview}{more}"
                )
    if failures:
        pytest.fail(
            "Translation keys used in code but missing from locale files:\n  - "
            + "\n  - ".join(failures)
        )
