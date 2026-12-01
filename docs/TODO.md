# TODO: books.json auto-regeneration is lost under Zensical

**Repository:** book-dashboard
**Date:** 2026-12-01
**Status:** Known limitation, left unfixed by design — a decision for the
author, not a mechanical fix. Not a live regression today.

## What breaks

`mkdocs-hooks/sync_books_manifest.py` is an mkdocs `hooks:` entry (an
`on_pre_build` hook) that scans `docs/book-data/*.json` and regenerates
`docs/book-data/books.json` — the manifest the dashboard's book-selector
dropdown fetches at runtime (`docs/dashboard/data.js` calls
`fetch("../book-data/books.json")`). Its whole purpose is to let a new book
be added by just dropping a `<slug>.json` file in `docs/book-data/`, with no
manifest edits.

Zensical ignores `hooks:` entirely (no equivalent, by design), so this
regeneration step never runs under `zensical build`. Since this repo's
production deploy (`.github/workflows/docs.yml`, added by this migration)
now runs `zensical build --clean`, `books.json` is frozen at whatever was
last committed.

**Not a live regression right now:** the committed `docs/book-data/books.json`
already matches the 5 real `docs/book-data/*.json` status files committed
alongside it, because the hook was last run (under `mkdocs build`) before
this migration. The dashboard's book selector will work correctly as
deployed today.

**When it will bite:** the next time a `docs/book-data/<slug>.json` file is
added, removed, or renamed without also running `mkdocs build` (or hand-
editing `books.json`) before committing. At that point `books.json` silently
drifts out of sync with the directory contents, exactly as the hook's own
docstring warns happens without it.

## How to fix (needs a decision, not a mechanical fix)

Pick one:

1. **Run the sync as a pre-build step in CI** — add a step to
   `.github/workflows/docs.yml` that runs
   `python mkdocs-hooks/sync_books_manifest.py`'s logic (it would need a tiny
   refactor to run standalone, outside the mkdocs hook API) before
   `zensical build --clean`. Keeps the "drop a file, it just works" workflow
   for authors, without depending on mkdocs at all in production.
2. **Keep running `mkdocs build` once locally after any book-data change**,
   as a manual step before committing, and treat `books.json` as a derived-
   but-committed file (what already happened for every commit up to now).
   Simplest, but relies on remembering to do it.
3. **Hand-edit `books.json`** when adding/removing a book, same as before
   the hook existed. Removes the one benefit the hook was written for.

Whichever approach, re-verify the live dashboard's book selector
(`https://dmccreary.github.io/book-dashboard/dashboard/book-dashboard.html`)
lists every book in `docs/book-data/` after the next time a status file is
added or removed.
