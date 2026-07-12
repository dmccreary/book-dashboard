#!/usr/bin/env python3
"""Scan an intelligent-textbook repo and emit a dashboard book-status JSON.

Points at a local textbook project (a directory containing mkdocs.yml built
by the /ibook pipeline) and deterministically derives the status of every
workflow step defined in docs/dashboard/workflow-steps.json, writing
docs/book-data/<slug>.json in the schema the dashboard loader expects.

Usage:
    python3 src/book-status-scanner.py <path-to-book-repo> [options]

Options:
    --slug SLUG    output filename stem (default: basename of the repo path)
    --title TITLE  book title (default: site_name from the book's mkdocs.yml)
    --out DIR      output directory (default: this repo's docs/book-data)
    --dry-run      print the JSON to stdout instead of writing a file
    --verbose      print per-step detection evidence to stderr

Status mapping principle (deterministic, no LLM calls, no network):
    exists                          -> drafted
    size/completeness threshold met -> reviewed
    reviewed + site deployed        -> published
"deployed" means the repo has a gh-pages branch (local or remote). All
thresholds are the named constants below.

Documented limits:
  * "reviewed" means size thresholds passed, not that a human reviewed it.
  * LLM-judged gates from the runbook (description score >= 85, learning-graph
    quality) are approximated by structural checks (word counts, node counts).
  * "published" literally means the site is deployed, not editorially final.
  * book-metrics.json counts can be stale relative to the filesystem, so
    structure (chapter/sim lists) always comes from disk; metrics are used
    only for counts the filesystem can't cheaply provide (glossary terms,
    FAQ count).

The workflow file is the source of truth: step ids, aggregate kinds, and
default token targets come from it, and the scanner refuses to run if any
workflow step has no registered detector, so the two files cannot drift
silently.
"""

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

# ── Thresholds (see module docstring) ─────────────────────────────────
TOKENS_PER_WORD = 1.33          # rough prose words -> LLM output tokens
DESCRIPTION_REVIEWED_WORDS = 300
GRAPH_REVIEWED_NODES = 50
STRUCTURE_REVIEWED_CHAPTERS = 5
CHAPTER_DRAFTED_WORDS = 500     # below this an index.md is outline-only
CHAPTER_REVIEWED_WORDS = 1500   # calibrated: finished chapters in real books run ~1,400-3,000 words
IMAGES_REVIEWED_FRACTION = 0.5
GLOSSARY_REVIEWED_TERMS = 50
GLOSSARY_REVIEWED_WORDS = 3000
FAQ_REVIEWED_COUNT = 20
FAQ_REVIEWED_WORDS = 1500
PER_CHAPTER_FILE_REVIEWED_FRACTION = 0.8   # quiz.md / references.md coverage
STORIES_REVIEWED_COUNT = 3
GUIDE_REVIEWED_WORDS = 2000     # the instructors-guide template is a long-form document
GA4_RE = re.compile(r"G-[A-Z0-9]{6,}")

STATUS_ORDER = ["not-started", "drafted", "reviewed", "published"]


# ── Repo-level signals ────────────────────────────────────────────────

def strip_frontmatter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:]
    return text


def word_count(path):
    try:
        return len(strip_frontmatter(path.read_text(errors="ignore")).split())
    except OSError:
        return 0


def is_deployed(repo):
    """True when the repo has a gh-pages branch (local or remote)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "branch", "-a", "--list", "*gh-pages*"],
            capture_output=True, text=True, timeout=10,
        )
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False


def read_metrics(repo):
    path = repo / "docs/learning-graph/book-metrics.json"
    try:
        return json.loads(path.read_text()).get("metrics", {})
    except Exception:
        return {}


def mkdocs_field(repo, field):
    try:
        text = (repo / "mkdocs.yml").read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(rf"^{field}:\s*['\"]?(.+?)['\"]?\s*$", text, re.MULTILINE)
    return m.group(1) if m else None


class Ctx:
    """Everything a step detector needs, computed once per scan."""

    def __init__(self, repo, verbose=False):
        self.repo = repo
        self.docs = repo / "docs"
        self.verbose = verbose
        self.deployed = is_deployed(repo)
        self.metrics = read_metrics(repo)
        self.chapter_dirs = sorted(
            d for d in (self.docs / "chapters").iterdir()
            if d.is_dir() and (d / "index.md").exists()
        ) if (self.docs / "chapters").is_dir() else []
        self.sim_dirs = sorted(
            d for d in (self.docs / "sims").iterdir()
            if d.is_dir() and (d / "main.html").exists()
        ) if (self.docs / "sims").is_dir() else []

    def note(self, step_id, msg):
        if self.verbose:
            print(f"  [{step_id}] {msg}", file=sys.stderr)


# ── Shared helpers for detectors ──────────────────────────────────────

def publish_if_deployed(ctx, status):
    return "published" if status == "reviewed" and ctx.deployed else status


def prose_leaf(ctx, step, path, status):
    """Leaf section whose output is a prose file: measure tokensDone."""
    words = word_count(path) if path.exists() else 0
    measured = round(words * TOKENS_PER_WORD)
    target = max(measured, step["tokensTargetDefault"])
    done = min(measured, target)
    return {"status": status, "tokensTarget": target, "tokensDone": done}


def weighted_leaf(step, status, statusWeight):
    """Leaf section without a measurable prose artifact: shape-consistent."""
    target = step["tokensTargetDefault"]
    return {
        "status": status,
        "tokensTarget": target,
        "tokensDone": round(target * statusWeight[status]),
    }


def heading_title(path, fallback):
    try:
        for line in path.read_text(errors="ignore").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    except OSError:
        pass
    return fallback


def dir_ordinal(d, i):
    m = re.match(r"^(\d+)", d.name)
    return int(m.group(1)) if m else i + 1


# ── Step detectors (one per workflow step id) ─────────────────────────

def detect_scaffold(ctx, step, weights):
    ok = (ctx.repo / "mkdocs.yml").exists() and (ctx.docs / "index.md").exists()
    status = "published" if ok else "not-started"
    ctx.note(step["id"], f"mkdocs.yml + docs/index.md {'present' if ok else 'missing'}")
    return weighted_leaf(step, status, weights)


def detect_course_description(ctx, step, weights):
    path = ctx.docs / "course-description.md"
    if not path.exists():
        return weighted_leaf(step, "not-started", weights)
    words = word_count(path)
    status = "reviewed" if words >= DESCRIPTION_REVIEWED_WORDS else "drafted"
    status = publish_if_deployed(ctx, status)
    ctx.note(step["id"], f"{words} words -> {status}")
    return prose_leaf(ctx, step, path, status)


def detect_learning_graph(ctx, step, weights):
    path = ctx.docs / "learning-graph/learning-graph.json"
    if not path.exists():
        return weighted_leaf(step, "not-started", weights)
    status = "drafted"
    try:
        g = json.loads(path.read_text())
        nodes = g.get("nodes") or g.get("concepts") or []
        edges = g.get("edges") or g.get("links") or []
        if len(nodes) >= GRAPH_REVIEWED_NODES and len(edges) >= 1:
            status = "reviewed"
        ctx.note(step["id"], f"{len(nodes)} nodes, {len(edges)} edges -> {status}")
    except Exception:
        ctx.note(step["id"], "learning-graph.json exists but does not parse -> drafted")
    return weighted_leaf(step, publish_if_deployed(ctx, status), weights)


def detect_chapter_structure(ctx, step, weights):
    n = len(ctx.chapter_dirs)
    if n == 0:
        status = "not-started"
    elif n >= STRUCTURE_REVIEWED_CHAPTERS:
        status = publish_if_deployed(ctx, "reviewed")
    else:
        status = "drafted"
    ctx.note(step["id"], f"{n} chapter dirs -> {status}")
    return weighted_leaf(step, status, weights)


def chapter_child_status(ctx, d):
    words = word_count(d / "index.md")
    if words < CHAPTER_DRAFTED_WORDS:
        return "not-started", words
    if words < CHAPTER_REVIEWED_WORDS:
        return "drafted", words
    status = "reviewed"
    if ctx.deployed and (d / "quiz.md").exists() and (d / "references.md").exists():
        status = "published"
    return status, words


def detect_chapter_content(ctx, step, weights):
    children = []
    for i, d in enumerate(ctx.chapter_dirs):
        status, words = chapter_child_status(ctx, d)
        fallback = re.sub(r"^\d+-?", "", d.name).replace("-", " ").title() or d.name
        tokens = max(round(words * TOKENS_PER_WORD), step["tokensTargetDefault"])
        children.append({
            "n": dir_ordinal(d, i),
            "title": heading_title(d / "index.md", fallback),
            "status": status,
            "tokens": tokens,
        })
    ctx.note(step["id"], f"{len(children)} chapters enumerated")
    return {"countLabel": f"{len(children)} chapters", "children": children}


def detect_chapter_images(ctx, step, weights):
    if not ctx.chapter_dirs:
        return weighted_leaf(step, "not-started", weights)
    with_images = 0
    for d in ctx.chapter_dirs:
        try:
            text = (d / "index.md").read_text(errors="ignore")
        except OSError:
            continue
        if "![" in text or "<img" in text:
            with_images += 1
    if with_images == 0:
        status = "not-started"
    elif with_images / len(ctx.chapter_dirs) >= IMAGES_REVIEWED_FRACTION:
        status = publish_if_deployed(ctx, "reviewed")
    else:
        status = "drafted"
    ctx.note(step["id"], f"{with_images}/{len(ctx.chapter_dirs)} chapters have images -> {status}")
    return weighted_leaf(step, status, weights)


def detect_microsims(ctx, step, weights):
    children = []
    for i, d in enumerate(ctx.sim_dirs):
        status = "drafted"
        if (d / "index.md").exists() and (d / "metadata.json").exists():
            status = "reviewed"
            has_screenshot = any(d.glob("*.png"))
            if has_screenshot or ctx.deployed:
                status = "published"
        title = d.name.replace("-", " ").title()
        meta = d / "metadata.json"
        if meta.exists():
            try:
                title = json.loads(meta.read_text()).get("title") or title
            except Exception:
                pass
        children.append({
            "n": i + 1,
            "title": title,
            "status": status,
            "tokens": step["tokensTargetDefault"],
        })
    ctx.note(step["id"], f"{len(children)} sims enumerated")
    return {"countLabel": f"{len(children)} simulations", "children": children}


def detect_glossary(ctx, step, weights):
    path = ctx.docs / "glossary.md"
    if not path.exists():
        return weighted_leaf(step, "not-started", weights)
    words = word_count(path)
    terms = ctx.metrics.get("glossaryTerms", 0)
    status = "reviewed" if (terms >= GLOSSARY_REVIEWED_TERMS or words >= GLOSSARY_REVIEWED_WORDS) else "drafted"
    status = publish_if_deployed(ctx, status)
    ctx.note(step["id"], f"{words} words, {terms} terms (metrics) -> {status}")
    return prose_leaf(ctx, step, path, status)


def detect_faq(ctx, step, weights):
    path = ctx.docs / "faq.md"
    if not path.exists():
        return weighted_leaf(step, "not-started", weights)
    words = word_count(path)
    faqs = ctx.metrics.get("faqs", 0)
    status = "reviewed" if (faqs >= FAQ_REVIEWED_COUNT or words >= FAQ_REVIEWED_WORDS) else "drafted"
    status = publish_if_deployed(ctx, status)
    ctx.note(step["id"], f"{words} words, {faqs} faqs (metrics) -> {status}")
    return prose_leaf(ctx, step, path, status)


def per_chapter_file_leaf(ctx, step, weights, filename):
    """Steps whose output is one file per chapter (quiz.md, references.md)."""
    files = [d / filename for d in ctx.chapter_dirs if (d / filename).exists()]
    if not files:
        return weighted_leaf(step, "not-started", weights)
    coverage = len(files) / len(ctx.chapter_dirs)
    status = "reviewed" if coverage >= PER_CHAPTER_FILE_REVIEWED_FRACTION else "drafted"
    status = publish_if_deployed(ctx, status)
    measured = round(sum(word_count(f) for f in files) * TOKENS_PER_WORD)
    target = max(measured, step["tokensTargetDefault"])
    ctx.note(step["id"], f"{len(files)}/{len(ctx.chapter_dirs)} chapters have {filename} -> {status}")
    return {"status": status, "tokensTarget": target, "tokensDone": min(measured, target)}


def detect_quiz(ctx, step, weights):
    return per_chapter_file_leaf(ctx, step, weights, "quiz.md")


def detect_reference(ctx, step, weights):
    return per_chapter_file_leaf(ctx, step, weights, "references.md")


def detect_teachers_guide(ctx, step, weights):
    # book-installer's instructors-guide feature writes docs/teachers-guide/
    # (or docs/instructors-guide/ for college-level books)
    path = next(
        (p for p in (ctx.docs / "teachers-guide/index.md",
                     ctx.docs / "instructors-guide/index.md") if p.exists()),
        None,
    )
    if path is None:
        return weighted_leaf(step, "not-started", weights)
    words = word_count(path)
    status = "reviewed" if words >= GUIDE_REVIEWED_WORDS else "drafted"
    status = publish_if_deployed(ctx, status)
    ctx.note(step["id"], f"{path.parent.name}/index.md, {words} words -> {status}")
    return prose_leaf(ctx, step, path, status)


def detect_book_metrics(ctx, step, weights):
    path = ctx.docs / "learning-graph/book-metrics.json"
    if not path.exists():
        return weighted_leaf(step, "not-started", weights)
    status = "drafted"
    try:
        generated = json.loads(path.read_text()).get("metricsGeneratedOnISO", "")
        newest_chapter = max(
            ((d / "index.md").stat().st_mtime for d in ctx.chapter_dirs), default=0
        )
        gen_ts = datetime.datetime.fromisoformat(generated).timestamp() if generated else 0
        if gen_ts >= newest_chapter:
            status = "reviewed"
        ctx.note(step["id"], f"metrics {'fresh' if status == 'reviewed' else 'stale'} ({generated})")
    except Exception:
        ctx.note(step["id"], "book-metrics.json exists but freshness unknown -> drafted")
    return weighted_leaf(step, publish_if_deployed(ctx, status), weights)


def detect_publish(ctx, step, weights):
    if not (ctx.repo / "README.md").exists():
        return weighted_leaf(step, "not-started", weights)
    status = "drafted"
    try:
        if GA4_RE.search((ctx.repo / "mkdocs.yml").read_text(errors="ignore")):
            status = "reviewed"
    except OSError:
        pass
    status = publish_if_deployed(ctx, status)
    ctx.note(step["id"], f"README yes, GA4 {'yes' if status != 'drafted' else 'no'}, deployed {ctx.deployed} -> {status}")
    return weighted_leaf(step, status, weights)


def detect_stories(ctx, step, weights):
    stories_dir = ctx.docs / "stories"
    files = sorted(stories_dir.glob("**/*.md")) if stories_dir.is_dir() else []
    files = [f for f in files if f.name != "index.md"]
    if not files:
        return weighted_leaf(step, "not-started", weights)
    status = "reviewed" if len(files) >= STORIES_REVIEWED_COUNT else "drafted"
    status = publish_if_deployed(ctx, status)
    measured = round(sum(word_count(f) for f in files) * TOKENS_PER_WORD)
    target = max(measured, step["tokensTargetDefault"])
    ctx.note(step["id"], f"{len(files)} story files -> {status}")
    return {"status": status, "tokensTarget": target, "tokensDone": min(measured, target)}


DETECTORS = {
    "scaffold": detect_scaffold,
    "course-description": detect_course_description,
    "learning-graph": detect_learning_graph,
    "chapter-structure": detect_chapter_structure,
    "chapter-content": detect_chapter_content,
    "chapter-images": detect_chapter_images,
    "microsims": detect_microsims,
    "glossary": detect_glossary,
    "faq": detect_faq,
    "quiz": detect_quiz,
    "reference": detect_reference,
    "teachers-guide": detect_teachers_guide,
    "book-metrics": detect_book_metrics,
    "publish": detect_publish,
    "stories": detect_stories,
}


# ── Scan driver ───────────────────────────────────────────────────────

def load_workflow():
    path = Path(__file__).resolve().parent.parent / "docs/dashboard/workflow-steps.json"
    return json.loads(path.read_text())


def scan(repo, title=None, verbose=False, workflow=None):
    workflow = workflow or load_workflow()
    weights = workflow["constants"]["statusWeight"]

    step_ids = {s["id"] for s in workflow["steps"]}
    missing = step_ids - set(DETECTORS)
    if missing:
        raise SystemExit(
            f"workflow steps with no scanner detector: {sorted(missing)} — "
            "add detectors so the scanner and workflow-steps.json stay in sync"
        )

    ctx = Ctx(repo, verbose=verbose)
    sections = {}
    for step in workflow["steps"]:
        sections[step["id"]] = DETECTORS[step["id"]](ctx, step, weights)

    stage = ctx.metrics.get("developmentStage")
    if stage and stage.strip().lower() == "not specified":
        stage = None
    return {
        "project": {
            "title": title or mkdocs_field(repo, "site_name") or repo.name,
            "subtitle": "Auto-scanned intelligent textbook" + (f" · {stage}" if stage else ""),
            "author": mkdocs_field(repo, "site_author") or "Unknown",
            "costPerMTokens": 15,
            "sessionBudget": {"pro": 900000, "max": 3500000},
        },
        "sections": sections,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Scan an intelligent-textbook repo into a dashboard book-status JSON."
    )
    parser.add_argument("repo", type=Path, help="path to the textbook repo (contains mkdocs.yml)")
    parser.add_argument("--slug", help="output filename stem (default: repo dir name)")
    parser.add_argument("--title", help="book title (default: site_name from mkdocs.yml)")
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).resolve().parent.parent / "docs/book-data",
                        help="output directory (default: this repo's docs/book-data)")
    parser.add_argument("--dry-run", action="store_true", help="print JSON to stdout, write nothing")
    parser.add_argument("--verbose", action="store_true", help="print per-step evidence to stderr")
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    if not repo.is_dir():
        parser.error(f"{repo} is not a directory")
    if not (repo / "mkdocs.yml").exists():
        print(f"warning: {repo} has no mkdocs.yml — scanning anyway, most steps will be not-started",
              file=sys.stderr)

    result = scan(repo, title=args.title, verbose=args.verbose)
    text = json.dumps(result, indent=2) + "\n"

    if args.dry_run:
        sys.stdout.write(text)
        return

    slug = args.slug or repo.name
    out_path = args.out / f"{slug}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text)
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
