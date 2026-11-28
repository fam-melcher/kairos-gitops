#!/usr/bin/env python3
"""Open or update the Kairos upgrade pull requests (ADR 0018, phase 3).

For every enabled cluster and selected lane whose plan status is "update", it
generates the change in a throwaway worktree, puts one fresh signed commit on
the branch kairos-upgrade/<cluster>/<lane> through the GraphQL
createCommitOnBranch mutation, and opens or updates the pull request. It never
merges and never enables auto-merge. Standard library only.

The token comes from $GH_TOKEN. The commit is made through the API because
main requires signed commits: GitHub signs commits made with an App token.

Run: GH_TOKEN=... python3 kairos_upgrade_pr.py --plan plan.json --lane both \
       --repo owner/name --run-url URL
"""

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import kairos_upgrade as ku

API = "https://api.github.com"
GRAPHQL = "https://api.github.com/graphql"
LANES = ("auto", "review")
LANE_LABEL = {"review": "manual-review", "auto": "auto-patch"}
LABEL_COLOR = "ededed"

COMMIT_MUTATION = """
mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid url } }
}
"""


class HttpError(Exception):
    def __init__(self, method, url, status, message):
        super().__init__(f"{method} {url} failed: HTTP {status}: {message}")
        self.status = status


# --- pure parts -------------------------------------------------------------


def selected_lanes(lane):
    return LANES if lane == "both" else (lane,)


def branch_name(cluster, lane):
    return f"kairos-upgrade/{cluster}/{lane}"


def headline(cluster, lane, target):
    image = ku.Image.parse(target)
    if image is None:
        return f"chore(kairos): {cluster} to {target} ({lane})"
    return (
        f"chore(kairos): {cluster} to Kairos {image.kairos} / Hadron {image.hadron}"
        f" / k3s {image.k3s} ({lane})"
    )


ZWSP = "\u200b"
# `#123` and `owner/repo#123`, but not `&#8203;`, `abc#1`, a path `x/#1` or an
# already escaped `#<ZWSP>123`. Headings (`# Title`) have no digit after `#`.
_REF = re.compile(r"(?<![\w/&\u200b])((?:[\w.-]+/[\w.-]+)?#)(\d+)")
# `@name` at the start of the text or after whitespace or an opening bracket,
# quote or emphasis mark. `user@example.com` has a word character before the @.
_MENTION = re.compile(r"(?<![^\s(\[{*_\"'>,;])@(?=[A-Za-z0-9])")


# Fenced code blocks and inline code spans are left exactly as they are.
_CODE = re.compile(
    r"^[ ]{0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n.*?(?:^[ ]{0,3}(?P=fence)[`~]*[ ]*$|\Z)"
    r"|(?<!`)(?P<tick>`+)(?!`)[^\n]+?(?<!`)(?P=tick)(?!`)",
    re.S | re.M,
)
_GH = "https://github.com/"
_REDIRECT = "https://redirect.github.com/"
_URLS = re.compile(
    # [text](https://github.com/... "title"): rewrite only the host of the target
    r"(?P<link>\[[^\]\n]*\]\((?P<target>[^)\s]*)(?:\s+\"[^\"\n]*\")?\))"
    # <https://github.com/...>
    r"|(?P<auto><https://github\.com/[^>\s]*>)"
    # [ref]: https://github.com/...
    r"|(?P<refdef>^[ ]{0,3}\[[^\]\n]+\]:[ ]*https://github\.com/\S*)"
    # a bare URL, not part of a longer URL, attribute or e-mail
    r"|(?<![\w/@.=#\"'-])(?P<bare>https://github\.com/[^\s<>\[\]`\"]+)",
    re.M,
)
_ISSUE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/(issues|pull)/(\d+)(?:[#?].*)?")
_RELEASE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/releases/tag/([^#?]+)")
_RUN = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/(\d+)(?:[#?].*)?")


def _redirect(url):
    return _REDIRECT + url[len(_GH):] if url.startswith(_GH) else url


def _split_trailing(url):
    """Split trailing punctuation that is not part of the URL."""
    tail = ""
    while url and (url[-1] in ".,;:" or (url[-1] == ")" and url.count(")") > url.count("("))):
        tail = url[-1] + tail
        url = url[:-1]
    return url, tail


def _bare_link(url):
    """A bare github.com URL as a Markdown link to redirect.github.com."""
    m = _ISSUE.fullmatch(url)
    if m:
        owner, repo, kind, num = m.groups()
        return f"[{owner}/{repo}#{ZWSP}{num}]({_REDIRECT}{owner}/{repo}/{kind}/{num})"
    m = _RELEASE.fullmatch(url)
    if m:
        owner, repo, tag = m.groups()
        return f"[{owner}/{repo} {urllib.parse.unquote(tag)}]({_redirect(url)})"
    m = _RUN.fullmatch(url)
    if m:
        return f"[workflow run {m.group(1)}]({_redirect(url)})"
    return f"[{url[len(_GH):]}]({_redirect(url)})"


def _rewrite_urls(m):
    if m.group("link"):
        return m.group(0).replace(m.group("target"), _redirect(m.group("target")), 1)
    if m.group("auto") or m.group("refdef"):
        return _redirect_all(m.group(0))
    url, tail = _split_trailing(m.group("bare"))
    return _bare_link(url) + tail


def _redirect_all(text):
    return text.replace(_GH, _REDIRECT)


def _escape(text):
    text = _REF.sub(lambda m: m.group(1) + ZWSP + m.group(2), text)
    return _MENTION.sub("@" + ZWSP, text)


def unlink(text, markdown=True):
    """Stop GitHub from cross-referencing or notifying from upstream text.

    Same idea as Renovate: github.com links go through redirect.github.com, issue
    and PR references and @mentions get a zero-width space. With markdown=True
    (PR bodies) bare URLs become [short label](redirect url); with markdown=False
    (commit messages) only the host changes. Code is untouched. Idempotent."""
    out, last = [], 0
    for m in list(_CODE.finditer(text)) + [None]:
        end = m.start() if m else len(text)
        part = text[last:end]
        if markdown:
            part = _URLS.sub(_rewrite_urls, part)
        out.append(_escape(_redirect_all(part)))
        if m:
            out.append(m.group(0))
            last = m.end()
    return "".join(out)


def commit_body(reasons):
    return "\n".join(f"- {r}" for r in reasons or [])


def pr_body(notes, run_url, branch):
    return (
        f"{notes.rstrip()}\n\n---\n\n"
        f"Opened by the kairos-upgrade workflow: {run_url}\n\n"
        f"Branch `{branch}` is rewritten on every run; do not push to it by hand.\n"
    )


def same_text(a, b):
    """Compare API text with ours; GitHub may return CRLF and null for empty."""
    return (a or "").replace("\r\n", "\n") == (b or "").replace("\r\n", "\n")


def labels_for(cluster, lane):
    return [LANE_LABEL[lane], cluster]


def parse_name_status(raw):
    """Parse `git diff --name-status -z --no-renames` into (status, path) pairs."""
    parts = raw.split("\0")
    return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def file_changes(entries, read):
    """Split (status, path) pairs into additions {path: bytes} and deletions."""
    additions, deletions = {}, []
    for status, path in entries:
        if status.startswith("D"):
            deletions.append(path)
        else:
            additions[path] = read(path)
    return {"additions": additions, "deletions": sorted(deletions)}


def wanted(plan, lane):
    """Yield (cluster, lane, info) for every enabled update in the selected lanes."""
    for entry in plan.get("clusters", []):
        if entry.get("enabled") is False or "lanes" not in entry:
            continue
        for ln in selected_lanes(lane):
            info = entry["lanes"].get(ln)
            if info and info.get("status") == "update":
                yield entry["cluster"], ln, info


# --- I/O --------------------------------------------------------------------


def make_request(token):
    """The real HTTP client: request(method, url, body=None) -> parsed JSON."""

    def request(method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            message = ""
            try:
                message = json.loads(err.read()).get("message", "")
            except (ValueError, AttributeError):
                pass
            finally:
                err.close()
            raise HttpError(method, url, err.code, message or err.reason) from None
        except urllib.error.URLError as err:
            raise HttpError(method, url, 0, str(err.reason)) from None
        return json.loads(raw) if raw else None

    return request


def git(root, *args, text=True):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=text, check=True).stdout


def generate_change(root, base, cluster, lane, tmp):
    """Run the planner in a detached worktree off origin/<base>.

    Returns (changes, notes) with changes as from file_changes."""
    tree = os.path.join(tmp, f"tree-{cluster}-{lane}")
    plan_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kairos_upgrade_plan.py")
    git(root, "worktree", "add", "--detach", tree, f"origin/{base}")
    try:
        # The notes live outside the tree so `add -A` does not pick them up.
        notes_file = os.path.join(tmp, f"body-{cluster}-{lane}.md")
        run = subprocess.run(
            [sys.executable, plan_script, "--root", tree, "--cluster", cluster, "--lane", lane,
             "--apply", "--notes", notes_file],
            capture_output=True, text=True,
        )
        if run.returncode:
            raise RuntimeError(run.stderr.strip() or f"planner exited {run.returncode}")
        git(tree, "add", "-A")
        entries = parse_name_status(git(tree, "diff", "--cached", "--name-status", "-z", "--no-renames"))

        def read(path):
            with open(os.path.join(tree, path), "rb") as fh:
                return fh.read()

        with open(notes_file, encoding="utf-8") as fh:
            notes = fh.read()
        return file_changes(entries, read), notes
    finally:
        subprocess.run(["git", "-C", root, "worktree", "remove", "--force", tree], capture_output=True)


class Proposer:
    def __init__(self, request, repo, base, run_url, assignee="", generate=None, log=print, suffix=None):
        self.request = request
        self.repo = repo
        self.base = base
        self.run_url = run_url
        self.assignee = assignee
        self.generate = generate
        self.log = log
        self.suffix = suffix or (lambda: os.environ.get("GITHUB_RUN_ID", "") + secrets.token_hex(3))

    def api(self, method, path, body=None):
        return self.request(method, f"{API}/repos/{self.repo}{path}", body)

    def get_or_none(self, path):
        try:
            return self.api("GET", path)
        except HttpError as err:
            if err.status == 404:
                return None
            raise

    def branch_matches(self, base_sha, branch, branch_sha, changes):
        """True if the branch is exactly one commit on base_sha holding changes."""
        cmp = self.api("GET", f"/compare/{base_sha}...{branch_sha}")
        if cmp.get("ahead_by") != 1 or cmp.get("behind_by") != 0:
            return False
        for path, content in changes["additions"].items():
            found = self.get_or_none(f"/contents/{path}?ref={branch}")
            if not found or found.get("encoding") != "base64":
                return False
            if base64.b64decode(found.get("content", "")) != content:
                return False
        for path in changes["deletions"]:
            if self.get_or_none(f"/contents/{path}?ref={branch}") is not None:
                return False
        return True

    def branch_state(self, base_sha, branch, changes):
        """Returns (current sha or None, whether it already holds exactly the change)."""
        existing = self.get_or_none(f"/git/ref/heads/{branch}")
        if existing is None:
            return None, False
        sha = existing["object"]["sha"]
        return sha, self.branch_matches(base_sha, branch, sha, changes)

    def write_branch(self, cluster, lane, branch, exists, base_sha, title, body, changes):
        """Put one new signed commit on the PR branch and return its oid.

        The PR branch must only ever move from one real commit to another. If it
        were reset to base_sha first, the open PR would have 0 commits and GitHub
        would close it for good. So the commit is built on a temporary branch and
        the PR branch is then moved onto it in a single ref update."""
        tmp_branch = f"kairos-upgrade/tmp/{cluster}/{lane}-{self.suffix()}"
        created = False
        try:
            self.api("POST", "/git/refs", {"ref": f"refs/heads/{tmp_branch}", "sha": base_sha})
            created = True
            oid = self.commit(tmp_branch, base_sha, title, body, changes)
            if exists:
                self.api("PATCH", f"/git/refs/heads/{branch}", {"sha": oid, "force": True})
            else:
                self.api("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": oid})
            return oid
        finally:
            if created:
                try:
                    self.api("DELETE", f"/git/refs/heads/{tmp_branch}")
                except HttpError as err:
                    self.log(f"warning: could not delete {tmp_branch}: {err}")

    def commit(self, branch, base_sha, title, body, changes):
        fc = {}
        if changes["additions"]:
            fc["additions"] = [
                {"path": p, "contents": base64.b64encode(c).decode()}
                for p, c in sorted(changes["additions"].items())
            ]
        if changes["deletions"]:
            fc["deletions"] = [{"path": p} for p in changes["deletions"]]
        result = self.request("POST", GRAPHQL, {
            "query": COMMIT_MUTATION,
            "variables": {"input": {
                "branch": {"repositoryNameWithOwner": self.repo, "branchName": branch},
                "message": {"headline": title, "body": body},
                "fileChanges": fc,
                "expectedHeadOid": base_sha,
            }},
        })
        if result.get("errors"):
            msgs = "; ".join(e.get("message", "?") for e in result["errors"])
            raise HttpError("POST", GRAPHQL, 200, f"createCommitOnBranch: {msgs}")
        return result["data"]["createCommitOnBranch"]["commit"]["oid"]

    def find_pr(self, branch):
        """Returns (pr, state): the open PR, else the newest closed unmerged one."""
        owner = self.repo.split("/")[0]
        found = self.api("GET", f"/pulls?head={owner}:{branch}&state=open")
        if found:
            return found[0], "open"
        closed = self.api("GET", f"/pulls?head={owner}:{branch}&state=closed") or []
        closed = [p for p in closed if not p.get("merged_at")]
        if closed:
            return max(closed, key=lambda p: p["number"]), "closed"
        return None, None

    def ensure_label(self, name):
        if self.get_or_none(f"/labels/{name}") is None:
            self.api("POST", "/labels", {"name": name, "color": LABEL_COLOR})

    def propose(self, cluster, lane, info):
        """Returns (verb, number, url, note)."""
        branch = branch_name(cluster, lane)
        title = headline(cluster, lane, info["target"])
        with tempfile.TemporaryDirectory(prefix="kairos-pr-", dir=os.environ.get("RUNNER_TEMP")) as tmp:
            changes, notes = self.generate(cluster, lane, tmp)
        if not changes["additions"] and not changes["deletions"]:
            raise RuntimeError("the planner produced no change")
        base_sha = self.api("GET", f"/git/ref/heads/{self.base}")["object"]["sha"]
        body = unlink(pr_body(notes, self.run_url, branch))

        tip, matches = self.branch_state(base_sha, branch, changes)
        changed = not matches
        if changed:
            tip = self.write_branch(cluster, lane, branch, tip is not None, base_sha, title,
                                    unlink(commit_body(info.get("reasons")), markdown=False), changes)
        pr, state = self.find_pr(branch)
        if state == "closed":
            # Reopen a closed, unmerged PR only if this run wrote a new commit, or
            # the branch is not what the PR last had as head (so a human who closed
            # it while the identical change was on the branch is not overruled).
            # A merged PR is never reopened and a new one is opened instead.
            if not changed and (pr.get("head") or {}).get("sha") == tip:
                return "left closed", pr["number"], pr["html_url"], ""
            self.api("PATCH", f"/pulls/{pr['number']}", {"state": "open"})
            self.api("PATCH", f"/pulls/{pr['number']}", {"title": title, "body": body})
            verb = "reopened"
        elif pr and not changed:
            # The branch is right; the title or body may still be stale.
            if same_text(pr.get("title"), title) and same_text(pr.get("body"), body):
                return "unchanged", pr["number"], pr["html_url"], ""
            self.api("PATCH", f"/pulls/{pr['number']}", {"title": title, "body": body})
            return "updated", pr["number"], pr["html_url"], " (body)"
        elif pr:
            pr = self.api("PATCH", f"/pulls/{pr['number']}", {"title": title, "body": body})
            verb = "updated"
        else:
            pr = self.api("POST", "/pulls", {"title": title, "head": branch, "base": self.base, "body": body})
            verb = "opened"
        number = pr["number"]
        labels = labels_for(cluster, lane)
        for name in labels:
            self.ensure_label(name)
        self.api("POST", f"/issues/{number}/labels", {"labels": labels})
        if lane == "review" and self.assignee:
            self.api("POST", f"/issues/{number}/assignees", {"assignees": [self.assignee]})
        return verb, number, pr["html_url"], ""

    def run(self, plan, lane):
        failures = 0
        for cluster, ln, info in wanted(plan, lane):
            try:
                verb, number, url, note = self.propose(cluster, ln, info)
                self.log(f"{cluster} / {ln}: {verb} #{number}{note} {url}")
            except (HttpError, RuntimeError, OSError, subprocess.CalledProcessError) as err:
                failures += 1
                self.log(f"{cluster} / {ln}: FAILED: {err}")
        return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", required=True)
    parser.add_argument("--lane", choices=("auto", "review", "both"), required=True)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--base", default="main")
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--root", default=os.getcwd(), help="repo checkout")
    parser.add_argument("--assignee", default="", help="assigned on the review lane only")
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("error: GH_TOKEN is not set", file=sys.stderr)
        return 1
    with open(args.plan, encoding="utf-8") as fh:
        plan = json.load(fh)
    root = os.path.abspath(args.root)
    proposer = Proposer(
        make_request(token), args.repo, args.base, args.run_url, args.assignee,
        generate=lambda c, l, tmp: generate_change(root, args.base, c, l, tmp),
    )
    return proposer.run(plan, args.lane)


if __name__ == "__main__":
    sys.exit(main())
