"""
Generate docs/book-data/books.json from the *.json status files in that directory.

Runs at the start of every `mkdocs build` and `mkdocs serve` rebuild. Each
status file's `project.title` becomes the display name in the dashboard's
book-selector dropdown; the filename stem becomes the slug.

Without this hook, books.json must be edited by hand and silently falls out of
sync with the directory contents. With it, dropping a new <slug>.json in
docs/book-data/ is enough — no code changes, no manifest edits.
"""

import json
import logging
from pathlib import Path

log = logging.getLogger("mkdocs.hooks.sync_books_manifest")
MANIFEST_NAME = "books.json"


def on_pre_build(config, **kwargs):
    book_data_dir = Path(config["docs_dir"]) / "book-data"
    if not book_data_dir.is_dir():
        return

    entries = []
    for path in sorted(book_data_dir.glob("*.json")):
        if path.name == MANIFEST_NAME:
            continue
        with path.open() as f:
            data = json.load(f)
        title = data.get("project", {}).get("title") or path.stem
        entries.append({"slug": path.stem, "title": title})

    manifest_path = book_data_dir / MANIFEST_NAME
    new_content = json.dumps(entries, indent=2) + "\n"
    if not manifest_path.exists() or manifest_path.read_text() != new_content:
        manifest_path.write_text(new_content)
        log.info("Regenerated %s (%d books)", MANIFEST_NAME, len(entries))
