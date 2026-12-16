"""Rebuild the "Open Source Contributions" table in README.md.

Lists pull requests opened by GITHUB_USER in repositories owned by someone
else with at least MIN_STARS stars (skipping names matching SKIP_REPO_REGEX), using GitHub's search API. Merged PRs come first, then open ones; PRs
that were closed without merging are left out. The table is written between
the OSS-PRS markers in README.md, and the file is only rewritten if it changed.
"""
from __future__ import annotations

import html
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

USER = os.environ.get("GITHUB_USER", "debojyoti10CC")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
README = os.environ.get("README_PATH", "README.md")
# Only list repositories with at least this many stars, to keep out practice
# and personal repos.
MIN_STARS = int(os.environ.get("MIN_STARS", "20"))
# Repository names matching this are skipped (e.g. Hacktoberfest practice repos).
# PRs to leave out of the table even though they are open.
EXCLUDE_URLS = {
    "https://github.com/keep-starknet-strange/awesome-starkzap/pull/38",
}
# PRs closed without a merge whose change still landed (e.g. cherry-picked, or folded into
# another PR). Format: "owner/repo#123=note,owner/repo#456=note".
LANDED = dict(
    item.split("=", 1)
    for item in os.environ.get("LANDED_PRS", "").split(",")
    if "=" in item
)
SKIP_REPO = re.compile(os.environ.get("SKIP_REPO_REGEX", r"hacktober|hactober|pull-a-thon"), re.I)
# Maximum table rows. Merged and landed rows are always kept, even past this.
MAX_ROWS = int(os.environ.get("MAX_ROWS", "60"))
# Merged and landed rows that never change between runs.
FIXED_MERGED_PATH = os.environ.get(
    "FIXED_MERGED_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "oss_merged.json"),
)
# PRs that skip the MIN_STARS filter, for repositories under the star threshold. Each run reads
# their state from the API: merged ones join the fixed rows, open ones join the open rows.
PINNED_PRS = [
    url.strip()
    for url in os.environ.get(
        "PINNED_PRS",
        "https://github.com/hydra-db/hydradb-claude-code/pull/31,"
        "https://github.com/hydra-db/hydradb-claude-code/pull/32,"
        "https://github.com/hydra-db/selfgraph/pull/1398,"
        "https://github.com/hydra-db/selfgraph/pull/1399,"
        "https://github.com/bitcoindevkit/bdk-sp/pull/80,"
        "https://github.com/bitcoindevkit/bdk/pull/2472",
    ).split(",")
    if url.strip()
]
START, END = "<!-- OSS-PRS:START -->", "<!-- OSS-PRS:END -->"


def api(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if TOKEN:
        req.add_header("Authorization", f"Bearer {TOKEN}")
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)


_stars: dict[str, int] = {}


def stars(repo: str) -> int:
    if repo not in _stars:
        try:
            _stars[repo] = api(f"https://api.github.com/repos/{repo}").get("stargazers_count", 0)
        except urllib.error.HTTPError:
            _stars[repo] = 0
    return _stars[repo]


def search(query: str) -> list[dict]:
    items, page = [], 1
    while True:
        url = "https://api.github.com/search/issues?" + urllib.parse.urlencode(
            {"q": query, "sort": "created", "order": "desc", "per_page": 100, "page": page}
        )
        data = api(url)
        items += data["items"]
        if len(items) >= data["total_count"] or not data["items"] or page >= 10:
            return items
        page += 1


def cell(text: str) -> str:
    return html.escape(text, quote=False).replace("|", r"\|")


def pinned_rows() -> list[tuple]:
    out = []
    for url in PINNED_PRS:
        match = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", url)
        if not match:
            continue
        repo, number = match.group(1), match.group(2)
        pr = api(f"https://api.github.com/repos/{repo}/pulls/{number}")
        if pr.get("merged_at"):
            out.append((0, pr["merged_at"], repo, pr["title"], pr["html_url"], "✅ Merged"))
        elif pr.get("state") == "open":
            status, order = ("📝 Draft", 2) if pr.get("draft") else ("🟡 Open", 1)
            out.append((order, pr["created_at"], repo, pr["title"], pr["html_url"], status))
    return out


def build_table() -> str:
    prs = search(f"is:pr author:{USER} -user:{USER}")
    rows = []
    for pr in prs:
        repo = pr["repository_url"].split("/repos/", 1)[1]
        merged = bool(pr.get("pull_request", {}).get("merged_at"))
        landed = LANDED.get(f"{repo}#{pr['number']}")
        if pr["state"] == "closed" and not merged and not landed:
            continue
        if SKIP_REPO.search(repo) or stars(repo) < MIN_STARS:
            continue
        if pr["html_url"] in EXCLUDE_URLS:
            continue
        if merged:
            status, order = "✅ Merged", 0
        elif landed:
            status, order = f"✅ Landed ({landed})", 0
        elif pr.get("draft"):
            status, order = "📝 Draft", 2
        else:
            status, order = "🟡 Open", 1
        rows.append((order, pr["created_at"], repo, pr["title"], pr["html_url"], status))
    # Merged and landed rows are fixed: they come from FIXED_MERGED_PATH, not from the API, so they
    # never change between runs. Only open and draft rows are refreshed.
    rows = [r for r in rows if r[0] != 0]
    pinned = pinned_rows()
    fixed = [
        (0, "", item["repo"], item["title"], item["url"], item["status"])
        for item in json.loads(pathlib.Path(FIXED_MERGED_PATH).read_text(encoding="utf-8"))
    ]
    seen = {row[4] for row in fixed}
    fixed += [row for row in pinned if row[0] == 0 and row[4] not in seen]
    seen_open = {row[4] for row in rows}
    rows += [row for row in pinned if row[0] != 0 and row[4] not in seen_open]
    # Merged first, then open, then drafts; newest first within each group.
    rows.sort(key=lambda r: r[1], reverse=True)
    rows.sort(key=lambda r: r[0])
    # Fill the rest of the table with open and draft rows.
    other_rows = rows[: max(0, MAX_ROWS - len(fixed))]
    rows = fixed + other_rows
    lines = ["| Repository | Pull Request | Status |", "| :--- | :--- | :--- |"]
    for _, _, repo, title, url, status in rows:
        lines.append(f"| **{repo}** | [{cell(title)}]({url}) | {status} |")
    merged_count = sum(1 for r in rows if r[0] == 0)
    lines.append("")
    lines.append(f"<sub>{merged_count} merged · {len(rows)} total · updated automatically</sub>")
    return "\n".join(lines)


def main() -> int:
    with open(README, encoding="utf-8") as f:
        text = f.read()
    if START not in text or END not in text:
        print(f"Markers {START} / {END} not found in {README}", file=sys.stderr)
        return 1
    new = re.sub(
        re.escape(START) + r".*?" + re.escape(END),
        lambda _: f"{START}\n{build_table()}\n{END}",
        text,
        flags=re.S,
    )
    if new != text:
        with open(README, "w", encoding="utf-8", newline="\n") as f:
            f.write(new)
        print("README updated")
    else:
        print("No changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
