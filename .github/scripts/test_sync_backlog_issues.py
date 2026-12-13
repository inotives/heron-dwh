"""Unit tests for sync_backlog_issues (stdlib unittest, no network).

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py'
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sync_backlog_issues as s

REPO = "owner/repo"


def write_item(root: Path, name: str, **meta: str) -> None:
    fields = {"id": "BL-0001", "title": "Example", "type": "idea", "status": "open", "promoted_to": "null"}
    fields.update(meta)
    front = "\n".join(f"{k}: {v}" for k, v in fields.items())
    directory = root / s.BACKLOG_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        f"---\n{front}\n---\n\n# {fields['id']}: {fields['title']}\n\n## Description\nText.\n"
    )


def issue_for(item: s.Item, **overrides) -> s.Issue:
    base = {
        "number": 7,
        "title": item.issue_title,
        "body": s.render_body(item, REPO, "main"),
        "state": item.state,
        "state_reason": s.CLOSED_REASON.get(item.status),
        "labels": set(item.labels),
    }
    base.update(overrides)
    return s.Issue(**base)


class LoadItemsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_missing_dir_is_empty(self) -> None:
        self.assertEqual(s.load_items(self.root), [])

    def test_parses_valid_item(self) -> None:
        write_item(self.root, "BL-0001--example.md", title='"Quoted: title"', promoted_to="IP-0002", status="promoted")
        [item] = s.load_items(self.root)
        self.assertEqual(item.title, "Quoted: title")
        self.assertEqual(item.promoted_to, "IP-0002")
        self.assertEqual(item.state, "closed")
        self.assertTrue(item.body.startswith("# BL-0001"))

    def test_null_promoted_to(self) -> None:
        write_item(self.root, "BL-0001--example.md")
        [item] = s.load_items(self.root)
        self.assertIsNone(item.promoted_to)

    def test_rejects_invalid_files(self) -> None:
        write_item(self.root, "BL-0001--example.md", id="BL-0009")
        write_item(self.root, "BL-0002--bad-type.md", id="BL-0002", type="chore")
        write_item(self.root, "BL-0003--bad-status.md", id="BL-0003", status="done")
        write_item(self.root, "BL-4--badname.md", id="BL-0004")
        with self.assertRaises(s.BacklogError) as ctx:
            s.load_items(self.root)
        message = str(ctx.exception)
        self.assertIn("does not match file name", message)
        self.assertIn("type must be", message)
        self.assertIn("status must be", message)
        self.assertIn("file name must be", message)

    def test_ignores_non_item_files(self) -> None:
        (self.root / s.BACKLOG_DIR).mkdir(parents=True)
        (self.root / s.BACKLOG_DIR / "README.md").write_text("# Backlog\n")
        self.assertEqual(s.load_items(self.root), [])


class PlanTest(unittest.TestCase):
    def make(self, **kw) -> s.Item:
        fields = {
            "id": "BL-0001",
            "title": "Example",
            "type": "idea",
            "status": "open",
            "path": "trinary-workspace/backlog/BL-0001--example.md",
            "body": "# BL-0001: Example\n\nText.\n",
        }
        fields.update(kw)
        return s.Item(**fields)

    def test_creates_missing_issue(self) -> None:
        item = self.make()
        actions, warnings = s.plan([item], [], REPO, "main")
        self.assertEqual([a.kind for a in actions], ["create"])
        self.assertEqual(actions[0].payload["title"], "[BL-0001] Example")
        self.assertEqual(actions[0].payload["labels"], ["backlog", "status:open", "type:idea"])
        self.assertIn("<!-- trinary-backlog-id: BL-0001 -->", actions[0].payload["body"])
        self.assertNotIn("# BL-0001: Example", actions[0].payload["body"])
        self.assertEqual(warnings, [])

    def test_in_sync_is_noop(self) -> None:
        item = self.make()
        actions, _ = s.plan([item], [issue_for(item)], REPO, "main")
        self.assertEqual(actions, [])

    def test_promoted_closes_completed(self) -> None:
        item = self.make(status="promoted", promoted_to="IP-0002")
        open_issue = issue_for(self.make(), body=s.render_body(item, REPO, "main"))
        [action] = s.plan([item], [open_issue], REPO, "main")[0]
        self.assertEqual(action.payload["state"], "closed")
        self.assertEqual(action.payload["state_reason"], "completed")
        self.assertEqual(action.payload["labels"], ["backlog", "status:promoted", "type:idea"])

    def test_dropped_closes_not_planned(self) -> None:
        item = self.make(status="dropped")
        open_issue = issue_for(self.make(), body=s.render_body(item, REPO, "main"))
        [action] = s.plan([item], [open_issue], REPO, "main")[0]
        self.assertEqual(action.payload["state_reason"], "not_planned")

    def test_reopens_when_status_reverts(self) -> None:
        item = self.make(status="discussing")
        closed = issue_for(item, state="closed", state_reason="not_planned")
        [action] = s.plan([item], [closed], REPO, "main")[0]
        self.assertEqual(action.payload["state"], "open")
        self.assertEqual(action.changes, ["reopen"])

    def test_preserves_unmanaged_labels(self) -> None:
        item = self.make(type="bug")
        issue = issue_for(self.make(), labels={"backlog", "type:idea", "status:open", "good first issue"})
        [action] = s.plan([item], [issue], REPO, "main")[0]
        self.assertEqual(action.payload["labels"], ["backlog", "good first issue", "status:open", "type:bug"])

    def test_overwrites_edited_title_and_body(self) -> None:
        item = self.make()
        issue = issue_for(item, title="edited", body="edited <!-- trinary-backlog-id: BL-0001 -->")
        [action] = s.plan([item], [issue], REPO, "main")[0]
        self.assertEqual(action.changes, ["title", "body"])

    def test_warns_on_orphan_and_duplicate_issues(self) -> None:
        item = self.make()
        orphan = s.Issue(9, "[BL-0099] Gone", "<!-- trinary-backlog-id: BL-0099 -->", "open", None, {"backlog"})
        dup = issue_for(item, number=8)
        actions, warnings = s.plan([item], [issue_for(item), dup, orphan], REPO, "main")
        self.assertEqual(actions, [])
        self.assertEqual(len(warnings), 2)
        self.assertIn("multiple issues", warnings[0])
        self.assertIn("no backlog file", warnings[1])

    def test_issue_without_marker_is_ignored(self) -> None:
        item = self.make()
        manual = s.Issue(3, "[BL-0001] Example", "hand-written", "open", None, {"backlog"})
        actions, _ = s.plan([item], [manual], REPO, "main")
        self.assertEqual([a.kind for a in actions], ["create"])


class MainTest(unittest.TestCase):
    def test_dry_run_without_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_item(Path(tmp), "BL-0001--example.md")
            env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "GITHUB_REPOSITORY")}
            with (
                mock.patch.dict(os.environ, env, clear=True),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(s.main(["--dry-run", "--root", tmp]), 0)
                self.assertEqual(s.main(["--apply", "--root", tmp]), 2)

    def test_invalid_backlog_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_item(Path(tmp), "BL-0001--example.md", status="done")
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(s.main(["--dry-run", "--root", tmp]), 1)
            self.assertIn("status must be", out.getvalue())


if __name__ == "__main__":
    unittest.main()
