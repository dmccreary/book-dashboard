"""Unit tests for book-status-scanner.py (stdlib unittest, no dependencies).

Run from the repo root:  python3 -m unittest discover src
"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

spec = importlib.util.spec_from_file_location(
    "book_status_scanner", Path(__file__).parent / "book-status-scanner.py"
)
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)

WORKFLOW = json.loads(
    (REPO_ROOT / "docs/dashboard/workflow-steps.json").read_text()
)
STEP_IDS = [s["id"] for s in WORKFLOW["steps"]]
AGGREGATE_IDS = {s["id"] for s in WORKFLOW["steps"] if s.get("childIdPrefix")}


def make_repo(tmp, chapters=(), sims=(), files=()):
    """Build a fixture textbook repo.

    chapters: list of dicts {name, words, quiz, references, images}
    sims:     list of dicts {name, indexed (index.md+metadata.json), png}
    files:    list of (relpath, content) extra files
    """
    repo = Path(tmp)
    for c in chapters:
        d = repo / "docs/chapters" / c["name"]
        d.mkdir(parents=True)
        body = ("word " * c.get("words", 0)).strip()
        img = "\n![figure](img.png)\n" if c.get("images") else ""
        (d / "index.md").write_text(f"# {c['name']}\n\n{body}{img}\n")
        if c.get("quiz"):
            (d / "quiz.md").write_text("# Quiz\n\n" + "question " * 200)
        if c.get("references"):
            (d / "references.md").write_text("# References\n\n" + "ref " * 100)
    for s in sims:
        d = repo / "docs/sims" / s["name"]
        d.mkdir(parents=True)
        (d / "main.html").write_text("<html></html>")
        if s.get("indexed"):
            (d / "index.md").write_text(f"# {s['name']}\n")
            (d / "metadata.json").write_text(json.dumps({"title": s["name"].title()}))
        if s.get("png"):
            (d / f"{s['name']}.png").write_bytes(b"\x89PNG")
    for rel, content in files:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return repo


SCAFFOLD_FILES = [
    ("mkdocs.yml", "site_name: 'Test Book'\nsite_author: 'Test Author'\n"),
    ("docs/index.md", "# Test Book\n"),
]


class TestEmptyRepo(unittest.TestCase):
    def test_all_sections_not_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = scanner.scan(Path(tmp), workflow=WORKFLOW)
            for step_id, section in result["sections"].items():
                if step_id in AGGREGATE_IDS:
                    self.assertEqual(section["children"], [], step_id)
                else:
                    self.assertEqual(section["status"], "not-started", step_id)
                    self.assertEqual(section["tokensDone"], 0, step_id)


class TestScaffoldOnly(unittest.TestCase):
    def test_scaffold_published_rest_not_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, files=SCAFFOLD_FILES)
            result = scanner.scan(repo, workflow=WORKFLOW)
            self.assertEqual(result["sections"]["scaffold"]["status"], "published")
            for step_id in STEP_IDS:
                if step_id in ("scaffold",) or step_id in AGGREGATE_IDS:
                    continue
                self.assertEqual(
                    result["sections"][step_id]["status"], "not-started", step_id
                )
            self.assertEqual(result["project"]["title"], "Test Book")
            self.assertEqual(result["project"]["author"], "Test Author")


class TestMidFlight(unittest.TestCase):
    """3 chapters (outline / drafted / full), 2 sims, glossary present."""

    def scan_fixture(self, tmp):
        repo = make_repo(
            tmp,
            chapters=[
                {"name": "01-outline", "words": 100},
                {"name": "02-drafted", "words": 800},
                {"name": "03-full", "words": 2500, "quiz": True, "references": True},
            ],
            sims=[
                {"name": "alpha-sim", "indexed": True, "png": True},
                {"name": "beta-sim"},
            ],
            files=SCAFFOLD_FILES + [
                ("docs/glossary.md", "# Glossary\n\n" + "term def " * 60),
            ],
        )
        return scanner.scan(repo, workflow=WORKFLOW)

    def test_expected_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.scan_fixture(tmp)
            sections = result["sections"]

            chapters = {c["n"]: c for c in sections["chapter-content"]["children"]}
            self.assertEqual(chapters[1]["status"], "not-started")  # outline only
            self.assertEqual(chapters[2]["status"], "drafted")
            self.assertEqual(chapters[3]["status"], "reviewed")     # not deployed

            sims = {c["title"]: c for c in sections["microsims"]["children"]}
            self.assertEqual(sims["Alpha-Sim"]["status"], "published")  # png screenshot
            self.assertEqual(sims["Beta Sim"]["status"], "drafted")

            # 3 chapter dirs < STRUCTURE_REVIEWED_CHAPTERS -> drafted
            self.assertEqual(sections["chapter-structure"]["status"], "drafted")
            # glossary: 120 words < thresholds, no metrics -> drafted
            self.assertEqual(sections["glossary"]["status"], "drafted")
            # quiz/references exist in 1 of 3 chapters -> drafted
            self.assertEqual(sections["quiz"]["status"], "drafted")
            self.assertEqual(sections["reference"]["status"], "drafted")
            self.assertEqual(sections["faq"]["status"], "not-started")
            self.assertEqual(sections["publish"]["status"], "not-started")

    def test_count_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            sections = self.scan_fixture(tmp)["sections"]
            self.assertEqual(sections["chapter-content"]["countLabel"], "3 chapters")
            self.assertEqual(sections["microsims"]["countLabel"], "2 simulations")


class TestShapeConformance(unittest.TestCase):
    def test_sections_match_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, files=SCAFFOLD_FILES)
            result = scanner.scan(repo, workflow=WORKFLOW)
            self.assertEqual(list(result["sections"].keys()), STEP_IDS)
            for step in WORKFLOW["steps"]:
                section = result["sections"][step["id"]]
                if step.get("childIdPrefix"):
                    self.assertIn("children", section, step["id"])
                    self.assertIn("countLabel", section, step["id"])
                    for c in section["children"]:
                        self.assertLessEqual(
                            {"n", "title", "status", "tokens"}, set(c), step["id"]
                        )
                else:
                    self.assertLessEqual(
                        {"status", "tokensTarget", "tokensDone"}, set(section), step["id"]
                    )
                    self.assertIn(section["status"], scanner.STATUS_ORDER)

    def test_every_step_has_detector(self):
        self.assertEqual(set(STEP_IDS) - set(scanner.DETECTORS), set())


class TestTeachersGuide(unittest.TestCase):
    def test_both_directory_conventions_detected(self):
        for dirname in ("teachers-guide", "instructors-guide"):
            with tempfile.TemporaryDirectory() as tmp:
                repo = make_repo(tmp, files=SCAFFOLD_FILES + [
                    (f"docs/{dirname}/index.md", "# Guide\n\n" + "word " * 2500),
                ])
                result = scanner.scan(repo, workflow=WORKFLOW)
                self.assertEqual(
                    result["sections"]["teachers-guide"]["status"], "reviewed", dirname
                )

    def test_short_guide_is_drafted(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, files=SCAFFOLD_FILES + [
                ("docs/teachers-guide/index.md", "# Guide\n\nstub"),
            ])
            result = scanner.scan(repo, workflow=WORKFLOW)
            self.assertEqual(result["sections"]["teachers-guide"]["status"], "drafted")


class TestDeterminism(unittest.TestCase):
    def test_two_runs_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(
                tmp,
                chapters=[{"name": "01-a", "words": 2500, "quiz": True}],
                sims=[{"name": "x-sim", "indexed": True}],
                files=SCAFFOLD_FILES,
            )
            a = json.dumps(scanner.scan(repo, workflow=WORKFLOW), indent=2)
            b = json.dumps(scanner.scan(repo, workflow=WORKFLOW), indent=2)
            self.assertEqual(a, b)


class TestSlugTitleFallbacks(unittest.TestCase):
    def test_title_falls_back_to_dir_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, files=[("mkdocs.yml", "theme: material\n")])
            result = scanner.scan(repo, workflow=WORKFLOW)
            self.assertEqual(result["project"]["title"], repo.name)
            self.assertEqual(result["project"]["author"], "Unknown")

    def test_explicit_title_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, files=SCAFFOLD_FILES)
            result = scanner.scan(repo, title="Override", workflow=WORKFLOW)
            self.assertEqual(result["project"]["title"], "Override")


if __name__ == "__main__":
    unittest.main()
