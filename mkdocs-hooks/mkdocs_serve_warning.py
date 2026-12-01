"""MkDocs-only hook: warn when this site is previewed with `mkdocs serve`.

This site is built and deployed with Zensical (see .github/workflows/docs.yml).
Zensical does not run `hooks:` from mkdocs.yml at all (unsupported by design),
so this only ever runs under MkDocs. The warning is emitted for `serve` only,
never for `build`, so that `mkdocs build --strict` still passes cleanly.

Unlike the sibling repos in this fleet, this site has no MicroSim iframes, so
the warning doesn't repeat the usual "relative <iframe src> paths" caveat.
Instead it flags the one Zensical gap that actually matters here:
`mkdocs-hooks/sync_books_manifest.py` (the other hook in this file's
directory) regenerates docs/book-data/books.json on every MkDocs build, and
that regeneration simply never happens under Zensical. See docs/TODO.md.
"""

import logging
import sys

log = logging.getLogger("mkdocs.hooks.serve-warning")

MESSAGE = (
    "You are running `mkdocs serve`, but this site is built and deployed with "
    "Zensical.\n"
    "Zensical does not run `hooks:` entries at all, so "
    "`mkdocs-hooks/sync_books_manifest.py` never regenerates "
    "docs/book-data/books.json under `zensical build`. If you've added, "
    "removed, or renamed a book-data/*.json status file, run `mkdocs build` "
    "once locally to regenerate books.json and commit the result before "
    "deploying -- see docs/TODO.md.\n"
    "Use `zensical serve` from the `zensical` conda env for an accurate "
    "preview of production."
)


def _subcommand():
    """The mkdocs subcommand actually typed: the first non-option argument."""
    return next((arg for arg in sys.argv[1:] if not arg.startswith("-")), None)


def on_startup(command, dirty):
    # `mkdocs serve --clean` reports command == "build", so also check argv.
    if command == "serve" or _subcommand() == "serve":
        log.warning(MESSAGE)
