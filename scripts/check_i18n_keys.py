"""Scan tr("...") usages and report missing translation keys.

Walks app/ and app_newsflow_legacy/, extracts every literal key passed to
``tr(...)``, then loads the matching ``locales/{en,vi}.json`` files and
reports keys that are used in code but missing in either locale (or vice
versa).

Exit code is non-zero when missing keys are found, so it can run in CI.

Usage::

    python scripts/check_i18n_keys.py            # report and exit 1 on issues
    python scripts/check_i18n_keys.py --json     # machine-readable output
    python scripts/check_i18n_keys.py --strict   # also fail on orphan keys
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (source_dir, [locale_files...])
SCAN_TARGETS: list[tuple[Path, list[Path]]] = [
    (
        ROOT / "app",
        [ROOT / "app" / "locales" / "en.json", ROOT / "app" / "locales" / "vi.json"],
    ),
    (
        ROOT / "app_newsflow_legacy",
        [
            ROOT / "app_newsflow_legacy" / "locales" / "en.json",
            ROOT / "app_newsflow_legacy" / "locales" / "vi.json",
        ],
    ),
]

# Skip auto-generated, vendored, or cache directories when walking source.
SKIP_DIR_NAMES = {"__pycache__", ".mypy_cache", "locales", "tests"}


class _TrCallVisitor(ast.NodeVisitor):
    """Collect literal string keys passed as the first arg of ``tr(...)``."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.dynamic_call_count = 0

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = ""
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name == "tr" and node.args:
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                self.keys.add(first.value)
            else:
                self.dynamic_call_count += 1
        self.generic_visit(node)


def _iter_python_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        files.append(path)
    return files


def _collect_used_keys(source_dir: Path) -> tuple[set[str], int, list[Path]]:
    visitor = _TrCallVisitor()
    parse_errors: list[Path] = []
    for path in _iter_python_files(source_dir):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            parse_errors.append(path)
            continue
        visitor.visit(tree)
    return visitor.keys, visitor.dynamic_call_count, parse_errors


def _flatten(data: dict, parent: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in data.items():
        new_key = f"{parent}.{key}" if parent else key
        if isinstance(value, dict):
            flat.update(_flatten(value, new_key))
        else:
            flat[new_key] = str(value)
    return flat


def _load_locale(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    return _flatten(data)


def check(strict: bool = False) -> dict:
    report: dict = {"targets": [], "ok": True}
    for source_dir, locale_files in SCAN_TARGETS:
        used, dynamic, parse_errors = _collect_used_keys(source_dir)
        target = {
            "source": str(source_dir.relative_to(ROOT)),
            "used_keys": len(used),
            "dynamic_calls": dynamic,
            "parse_errors": [str(p.relative_to(ROOT)) for p in parse_errors],
            "locales": [],
        }
        for locale_path in locale_files:
            translations = _load_locale(locale_path)
            missing = sorted(k for k in used if k not in translations)
            orphans = sorted(k for k in translations if k not in used)
            target["locales"].append(
                {
                    "file": str(locale_path.relative_to(ROOT)),
                    "exists": locale_path.exists(),
                    "key_count": len(translations),
                    "missing_in_locale": missing,
                    "orphans_unused_in_code": orphans,
                }
            )
            if missing:
                report["ok"] = False
            if strict and orphans:
                report["ok"] = False
        report["targets"].append(target)
    return report


def _print_human(report: dict) -> None:
    for target in report["targets"]:
        print(f"\n=== {target['source']} ===")
        print(
            f"  used keys: {target['used_keys']} | "
            f"dynamic tr() calls (skipped): {target['dynamic_calls']}"
        )
        if target["parse_errors"]:
            print("  parse errors:")
            for path in target["parse_errors"]:
                print(f"    - {path}")
        for locale in target["locales"]:
            status = "ok" if locale["exists"] else "MISSING FILE"
            print(
                f"\n  -- {locale['file']} ({status}, {locale['key_count']} keys)"
            )
            if locale["missing_in_locale"]:
                print(f"     missing translations ({len(locale['missing_in_locale'])}):")
                for key in locale["missing_in_locale"]:
                    print(f"       - {key}")
            else:
                print("     no missing translations")
            orphans = locale["orphans_unused_in_code"]
            if orphans:
                print(f"     orphan keys unused in code ({len(orphans)}):")
                for key in orphans[:20]:
                    print(f"       - {key}")
                if len(orphans) > 20:
                    print(f"       ... +{len(orphans) - 20} more")
    print("\nResult:", "OK" if report["ok"] else "FAIL")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit JSON report")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="also fail when locales contain keys not used in code",
    )
    args = parser.parse_args(argv)

    report = check(strict=args.strict)
    if args.json:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        _print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
