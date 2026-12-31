"""Strip non-content image URLs (logos/icons/SVGs) from persisted article data.

File: scripts/clean_article_images.py
Purpose: One-off / repeatable maintenance task that re-applies the shared
    content-image filter (:func:`app.services.image_filter.is_content_image`) to
    every article's ``images`` JSON column and removes junk ``article_assets``
    rows. This repairs data persisted before the image filter existed, which
    could otherwise surface a site logo (e.g. the VnExpress logo) in the feed or
    pick a logo as a video's visual.

Usage:
    python -m scripts.clean_article_images [--db data/newsflow.db] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from app.services.image_filter import is_content_image


def _clean_articles(cur: sqlite3.Cursor, *, dry_run: bool) -> int:
    """Re-filter the ``images`` JSON column of every article.

    Args:
        cur: An open SQLite cursor.
        dry_run: When True, count changes without writing them.

    Returns:
        The number of articles whose image list changed.
    """
    cur.execute("SELECT id, images FROM articles WHERE images IS NOT NULL AND images != ''")
    changed = 0
    for row in cur.fetchall():
        raw = row["images"]
        try:
            images = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(images, list):
            continue
        kept = [u for u in images if isinstance(u, str) and is_content_image(u)]
        if kept != images:
            changed += 1
            if not dry_run:
                cur.execute(
                    "UPDATE articles SET images = ? WHERE id = ?",
                    (json.dumps(kept), row["id"]),
                )
    return changed


def _clean_assets(cur: sqlite3.Cursor, *, dry_run: bool) -> int:
    """Delete junk image rows from ``article_assets``.

    Args:
        cur: An open SQLite cursor.
        dry_run: When True, count deletions without performing them.

    Returns:
        The number of asset rows removed (or that would be removed).
    """
    cur.execute("SELECT id, url FROM article_assets WHERE type = 'image'")
    junk_ids = [
        row["id"]
        for row in cur.fetchall()
        if not (isinstance(row["url"], str) and is_content_image(row["url"]))
    ]
    if not dry_run:
        for asset_id in junk_ids:
            cur.execute("DELETE FROM article_assets WHERE id = ?", (asset_id,))
    return len(junk_ids)


def main(argv: list[str] | None = None) -> int:
    """Run the cleanup against a SQLite database.

    Args:
        argv: Optional CLI arguments (defaults to ``sys.argv``).

    Returns:
        Process exit code (0 on success, 2 when the database is missing).
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default="data/newsflow.db",
        help="Path to the SQLite database (default: data/newsflow.db).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what would change without writing.",
    )
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"Database not found: {db_path}", file=sys.stderr)
        return 2

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        articles_changed = _clean_articles(cur, dry_run=args.dry_run)
        assets_removed = _clean_assets(cur, dry_run=args.dry_run)
        if not args.dry_run:
            con.commit()
    finally:
        con.close()

    verb = "would change" if args.dry_run else "changed"
    print(f"Articles {verb}: {articles_changed}")
    verb = "would remove" if args.dry_run else "removed"
    print(f"Junk image assets {verb}: {assets_removed}")
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())
