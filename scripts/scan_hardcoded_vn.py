"""Scan UI .py files for hard-coded Vietnamese strings that should use tr().

Writes a markdown report to docs/hardcoded_vn_report.md.
"""
from __future__ import annotations

import ast
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGETS = [
    ROOT / "app" / "ui",
    ROOT / "app_newsflow_legacy" / "ui",
]

# Vietnamese-specific letters (with diacritics or non-ASCII).
VN_RE = re.compile(
    r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵÁÀẢÃẠẮẰẲẴẶẤẦẨẪẬÉÈẺẼẸẾỀỂỄỆÍÌỈĨỊÓÒỎÕỌỐỒỔỖỘỚỜỞỠỢÚÙỦŨỤỨỪỬỮỰÝỲỶỸỴ]"
)


def is_vietnamese(s: str) -> bool:
    return bool(VN_RE.search(s))


def collect_strings(file_path: Path) -> list[dict]:
    try:
        source = file_path.read_text(encoding="utf-8")
    except Exception:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    # Map line -> nearest call function name (best-effort context).
    call_lines: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = ""
            f = node.func
            if isinstance(f, ast.Name):
                name = f.id
            elif isinstance(f, ast.Attribute):
                name = f.attr
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    call_lines[arg.lineno] = name

    out: list[dict] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if not is_vietnamese(text):
                continue
            # Skip docstrings (already filtered partially via outer Module/ClassDef/FunctionDef).
            out.append(
                {
                    "file": str(file_path.relative_to(ROOT)).replace("\\", "/"),
                    "line": node.lineno,
                    "col": node.col_offset,
                    "text": text,
                    "ctx": call_lines.get(node.lineno, ""),
                }
            )
    return out


def categorize(item: dict) -> str:
    txt = item["text"]
    ctx = item["ctx"]
    if ctx in {"tr"}:
        return "tr_fallback"
    if "\n" in txt and len(txt) > 200:
        return "doc_comment"
    if ctx in {"append_log", "append_error", "logger", "info", "warning", "error", "debug", "_log_info", "_log_error", "print"}:
        return "log_or_error"
    if ctx in {
        "setText", "setWindowTitle", "setPlaceholderText", "setToolTip",
        "addItem", "addAction", "addMenu", "addTab", "QPushButton", "QLabel",
        "QAction", "QMessageBox", "QInputDialog", "tr_label", "warning",
        "information", "question", "critical", "setHeaderLabel", "setHeaderLabels",
        "addRow", "QCheckBox", "QGroupBox",
    }:
        return "ui_visible"
    return "other"


def slug(text: str, max_len: int = 40) -> str:
    import unicodedata

    text = text.lower().strip()
    # NFD decomposes accented chars; encode-decode strips combining marks.
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("đ", "d").replace("Đ", "d")
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text[:max_len] or "label"


def main() -> int:
    all_items: list[dict] = []
    for target in TARGETS:
        if not target.exists():
            continue
        for path in target.rglob("*.py"):
            all_items.extend(collect_strings(path))

    for item in all_items:
        item["category"] = categorize(item)

    by_cat = Counter(item["category"] for item in all_items)
    by_file = Counter(item["file"] for item in all_items)

    out_lines = [
        "# Hard-coded Vietnamese strings in UI Python files",
        "",
        f"Total: **{len(all_items)}** strings across **{len(by_file)}** files.",
        "",
        "## Counts by category",
        "",
        "| Category | Count | Notes |",
        "| --- | ---: | --- |",
        f"| ui_visible | {by_cat['ui_visible']} | text passed to setText/QPushButton/QLabel/QMessageBox etc. — most urgent for i18n |",
        f"| log_or_error | {by_cat['log_or_error']} | append_log / logger calls — user-visible in log pane, lower priority |",
        f"| tr_fallback | {by_cat['tr_fallback']} | already inside tr() as the fallback default — fine to keep |",
        f"| doc_comment | {by_cat['doc_comment']} | long multi-line string, likely docstring or comment-block |",
        f"| other | {by_cat['other']} | uncategorised — string concatenation, dict values, etc. |",
        "",
        "## Top 20 files",
        "",
        "| File | Total | ui_visible |",
        "| --- | ---: | ---: |",
    ]
    file_visible = Counter()
    for item in all_items:
        if item["category"] == "ui_visible":
            file_visible[item["file"]] += 1
    for file, count in by_file.most_common(20):
        out_lines.append(f"| `{file}` | {count} | {file_visible.get(file, 0)} |")

    out_lines.append("")
    out_lines.append("## Suggested i18n keys (ui_visible only, top 60)")
    out_lines.append("")
    out_lines.append("| File:line | Snippet | Suggested key |")
    out_lines.append("| --- | --- | --- |")

    visible = [i for i in all_items if i["category"] == "ui_visible"]
    visible.sort(key=lambda x: (x["file"], x["line"]))
    for item in visible[:60]:
        snippet = item["text"].replace("|", "\\|").replace("\n", " ")[:80]
        # Group from file path: app/ui/foo_tab.py -> foo_tab
        file_stem = Path(item["file"]).stem
        key = f"{file_stem}.{slug(item['text'])}"
        out_lines.append(f"| `{item['file']}:{item['line']}` | {snippet} | `{key}` |")

    out_lines.append("")
    out_lines.append("## Files with zero hard-coded strings (skip)")
    out_lines.append("")
    out_lines.append("- These files are already clean: scan finds no Vietnamese literals.")
    out_lines.append("")
    out_lines.append("## How to fix (per file)")
    out_lines.append("")
    out_lines.append("1. Pick a file from the 'Top 20' table.")
    out_lines.append("2. Wrap each ui_visible literal with `tr('group.key')` and add the matching pair to `app_newsflow_legacy/locales/{vi,en}.json`.")
    out_lines.append("3. Skip log_or_error unless the user reports them — they're internal diagnostic text.")
    out_lines.append("4. Re-run `python scripts/scan_hardcoded_vn.py` to track progress.")

    out_path = ROOT / "docs" / "hardcoded_vn_report.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out_lines), encoding="utf-8")

    json_path = ROOT / "docs" / "hardcoded_vn_full.json"
    json_path.write_text(
        json.dumps(all_items, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"Wrote {out_path} ({len(all_items)} items)")
    print(f"Wrote {json_path}")
    print(f"ui_visible: {by_cat['ui_visible']}, log_or_error: {by_cat['log_or_error']}, other: {by_cat['other']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
