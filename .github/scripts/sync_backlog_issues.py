#!/usr/bin/env python3
"""One-way sync of Trinary backlog items to GitHub Issues.

Source of truth: trinary-workspace/backlog/BL-XXXX--<slug>.md. Each item maps to
one issue, matched by a hidden marker in the issue body. The script overwrites
the issue's title, body, managed labels, and state on every sync. Issue comments
and labels outside the managed set are left untouched.

Status mapping:
  open, discussing -> open issue
  promoted         -> closed as completed
  dropped          -> closed as not planned

Usage:
  sync_backlog_issues.py --dry-run   # validate and print the plan (PR preview)
  sync_backlog_issues.py --apply     # create/update/close issues (main only)

Environment: GITHUB_TOKEN, GITHUB_REPOSITORY (owner/name). Without a token,
--dry-run validates the files and plans against an empty issue list.

Stdlib only so it runs in CI without installing dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

BACKLOG_DIR = Path("trinary-workspace/backlog")
FILE_RE = re.compile(r"^(BL-\d{4})--[a-z0-9][a-z0-9-]*\.md$")
MARKER_RE = re.compile(r"<!--\s*trinary-backlog-id:\s*(BL-\d{4})\s*-->")
VALID_TYPES = {"bug", "idea"}
VALID_STATUSES = {"open", "discussing", "promoted", "dropped"}
CLOSED_REASON = {"promoted": "completed", "dropped": "not_planned"}

BASE_LABEL = "backlog"
LABEL_COLORS = {
    BASE_LABEL: "5319e7",
    "type:bug": "d73a4a",
    "type:idea": "a2eeef",
    "status:open": "0e8a16",
    "status:discussing": "fbca04",
    "status:promoted": "1d76db",
    "status:dropped": "cfd3d7",
}
MAX_BODY = 60000  # GitHub caps issue bodies at 65536 characters.


class BacklogError(Exception):
    """Invalid backlog files; the sync must not run."""


@dataclass
class Item:
    id: str
    title: str
    type: str
    status: str
    path: str
    body: str
    promoted_to: str | None = None

    @property
    def labels(self) -> set[str]:
        return {BASE_LABEL, f"type:{self.type}", f"status:{self.status}"}

    @property
    def state(self) -> str:
        return "closed" if self.status in CLOSED_REASON else "open"

    @property
    def issue_title(self) -> str:
        return f"[{self.id}] {self.title}"


@dataclass
class Issue:
    number: int
    title: str
    body: str
    state: str
    state_reason: str | None
    labels: set[str] = field(default_factory=set)


@dataclass
class Action:
    kind: str  # create | update
    item: Item
    issue: Issue | None
    payload: dict
    changes: list[str]


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        raise ValueError("missing frontmatter")
    end = text.find("\n---", 4)
    if end == -1:
        raise ValueError("unterminated frontmatter")
    meta: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"bad frontmatter line: {line!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[key.strip()] = value
    body = text[end + 4 :].lstrip("\n")
    return meta, body


def load_items(root: Path) -> list[Item]:
    directory = root / BACKLOG_DIR
    if not directory.is_dir():
        return []
    items: list[Item] = []
    errors: list[str] = []
    seen: dict[str, str] = {}
    for path in sorted(directory.glob("*.md")):
        rel = path.relative_to(root).as_posix()
        match = FILE_RE.match(path.name)
        if not match:
            if path.name.startswith("BL-"):
                errors.append(f"{rel}: file name must be BL-XXXX--<slug>.md")
            continue
        try:
            meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            errors.append(f"{rel}: {exc}")
            continue
        missing = [k for k in ("id", "title", "type", "status") if not meta.get(k)]
        if missing:
            errors.append(f"{rel}: missing frontmatter keys {missing}")
            continue
        if meta["id"] != match.group(1):
            errors.append(f"{rel}: id {meta['id']} does not match file name")
        if meta["type"] not in VALID_TYPES:
            errors.append(f"{rel}: type must be one of {sorted(VALID_TYPES)}")
        if meta["status"] not in VALID_STATUSES:
            errors.append(f"{rel}: status must be one of {sorted(VALID_STATUSES)}")
        if meta["id"] in seen:
            errors.append(f"{rel}: duplicate id {meta['id']} (also {seen[meta['id']]})")
        seen[meta["id"]] = rel
        promoted_to = meta.get("promoted_to")
        if promoted_to in ("", "null", "None", "~"):
            promoted_to = None
        items.append(
            Item(
                id=meta["id"],
                title=meta["title"],
                type=meta["type"],
                status=meta["status"],
                path=rel,
                body=body,
                promoted_to=promoted_to,
            )
        )
    if errors:
        raise BacklogError("\n".join(errors))
    return items


def render_body(item: Item, repo: str, branch: str) -> str:
    body = item.body
    # The issue title already carries the id and title; drop a leading H1.
    body = re.sub(r"\A#\s+[^\n]*\n+", "", body)
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n\n_…truncated; see the source file._\n"
    link = f"https://github.com/{repo}/blob/{branch}/{item.path}" if repo else item.path
    header = [
        (
            f"> Synced from [`{item.path}`]({link}). Edit the file, not this issue: "
            "title, body, and labels here are overwritten on every sync."
        ),
        ">",
        f"> **Type:** `{item.type}` · **Status:** `{item.status}`"
        + (f" · **Promoted to:** `{item.promoted_to}`" if item.promoted_to else ""),
    ]
    return "\n".join(header) + "\n\n" + body.rstrip() + f"\n\n<!-- trinary-backlog-id: {item.id} -->\n"


def plan(items: list[Item], issues: list[Issue], repo: str, branch: str) -> tuple[list[Action], list[str]]:
    by_id: dict[str, Issue] = {}
    warnings: list[str] = []
    for issue in issues:
        match = MARKER_RE.search(issue.body or "")
        if not match:
            continue
        bl_id = match.group(1)
        if bl_id in by_id:
            warnings.append(f"{bl_id}: multiple issues (#{by_id[bl_id].number}, #{issue.number}); using the first")
            continue
        by_id[bl_id] = issue

    actions: list[Action] = []
    for item in items:
        body = render_body(item, repo, branch)
        issue = by_id.pop(item.id, None)
        if issue is None:
            payload = {"title": item.issue_title, "body": body, "labels": sorted(item.labels)}
            changes = ["create"]
            if item.state == "closed":
                changes.append(f"close ({CLOSED_REASON[item.status]})")
            actions.append(Action("create", item, None, payload, changes))
            continue

        payload: dict = {}
        changes: list[str] = []
        if issue.title != item.issue_title:
            payload["title"] = item.issue_title
            changes.append("title")
        if (issue.body or "").strip() != body.strip():
            payload["body"] = body
            changes.append("body")
        unmanaged = {
            lbl for lbl in issue.labels if lbl not in LABEL_COLORS and not lbl.startswith(("type:", "status:"))
        }
        wanted = unmanaged | item.labels
        if wanted != issue.labels:
            payload["labels"] = sorted(wanted)
            changes.append("labels")
        if item.state == "closed":
            reason = CLOSED_REASON[item.status]
            if issue.state != "closed" or issue.state_reason != reason:
                payload["state"] = "closed"
                payload["state_reason"] = reason
                changes.append(f"close ({reason})")
        elif issue.state != "open":
            payload["state"] = "open"
            payload["state_reason"] = "reopened"
            changes.append("reopen")
        if payload:
            actions.append(Action("update", item, issue, payload, changes))

    for bl_id, issue in sorted(by_id.items()):
        warnings.append(f"{bl_id}: issue #{issue.number} has no backlog file; left unchanged")
    return actions, warnings


class GitHub:
    def __init__(self, token: str, repo: str) -> None:
        self.token = token
        self.repo = repo

    def request(self, method: str, path: str, data: dict | None = None):
        url = path if path.startswith("https://") else f"https://api.github.com/repos/{self.repo}{path}"
        req = urllib.request.Request(
            url,
            method=method,
            data=json.dumps(data).encode() if data is not None else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "trinary-backlog-sync",
            },
        )
        try:
            with urllib.request.urlopen(req) as resp:
                payload = resp.read()
                return json.loads(payload) if payload else None, resp.headers
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise RuntimeError(f"{method} {url} -> {exc.code}: {detail}") from exc

    def list_backlog_issues(self) -> list[Issue]:
        issues: list[Issue] = []
        query = urllib.parse.urlencode({"labels": BASE_LABEL, "state": "all", "per_page": 100})
        url: str | None = f"https://api.github.com/repos/{self.repo}/issues?{query}"
        while url:
            data, headers = self.request("GET", url)
            for raw in data:
                if "pull_request" in raw:
                    continue
                issues.append(
                    Issue(
                        number=raw["number"],
                        title=raw["title"],
                        body=raw.get("body") or "",
                        state=raw["state"],
                        state_reason=raw.get("state_reason"),
                        labels={lbl["name"] for lbl in raw.get("labels", [])},
                    )
                )
            match = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link") or "")
            url = match.group(1) if match else None
        return issues

    def ensure_labels(self) -> None:
        for name, color in LABEL_COLORS.items():
            try:
                self.request("GET", f"/labels/{urllib.parse.quote(name, safe='')}")
            except RuntimeError as exc:
                if "-> 404" not in str(exc):
                    raise
                self.request("POST", "/labels", {"name": name, "color": color})

    def apply(self, action: Action) -> int:
        if action.kind == "create":
            created, _ = self.request("POST", "/issues", action.payload)
            number = created["number"]
            if action.item.state == "closed":
                self.request(
                    "PATCH",
                    f"/issues/{number}",
                    {"state": "closed", "state_reason": CLOSED_REASON[action.item.status]},
                )
            return number
        self.request("PATCH", f"/issues/{action.issue.number}", action.payload)
        return action.issue.number


def describe(action: Action) -> str:
    target = "new issue" if action.issue is None else f"#{action.issue.number}"
    return f"- `{action.item.id}` → {target}: {', '.join(action.changes)} — {action.item.title}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="validate and print the plan only")
    mode.add_argument("--apply", action="store_true", help="create/update/close issues")
    parser.add_argument("--root", default=".", help="repository root")
    parser.add_argument("--branch", default="main", help="branch used for source-file links")
    args = parser.parse_args(argv)

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")

    try:
        items = load_items(Path(args.root))
    except BacklogError as exc:
        print("## Backlog validation failed\n")
        for line in str(exc).splitlines():
            print(f"- {line}")
        return 1

    gh: GitHub | None = None
    if token and repo:
        gh = GitHub(token, repo)
        issues = gh.list_backlog_issues()
    elif args.apply:
        print("GITHUB_TOKEN and GITHUB_REPOSITORY are required for --apply", file=sys.stderr)
        return 2
    else:
        issues = []

    actions, warnings = plan(items, issues, repo, args.branch)

    heading = "Backlog → Issues sync" + (" (dry run)" if args.dry_run else "")
    print(f"## {heading}\n")
    print(f"{len(items)} backlog item(s), {len(issues)} existing backlog issue(s).\n")
    if not gh:
        print("_No GitHub token: planned against an empty issue list._\n")
    if actions:
        print("\n".join(describe(a) for a in actions))
    else:
        print("No changes.")
    if warnings:
        print("\n### Warnings\n")
        print("\n".join(f"- {w}" for w in warnings))

    if args.apply and actions:
        gh.ensure_labels()
        print("\n### Applied\n")
        for action in actions:
            number = gh.apply(action)
            print(f"- `{action.item.id}` → #{number}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
