#!/usr/bin/env python3
"""Job summary for the kairos-upgrade workflow (ADR 0018, phase 2: dry run).

Reads the planner's JSON, previews each proposed change in a throwaway git
worktree and writes Markdown to $GITHUB_STEP_SUMMARY. It never pushes, and it
leaves the checkout it runs in untouched. Standard library only.

Run: python3 kairos_upgrade_summary.py --plan plan.json --lane both --trigger schedule
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

LANES = ("auto", "review")


def selected_lanes(lane):
    return LANES if lane == "both" else (lane,)


def fence(text):
    """A code fence longer than any backtick run inside text."""
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def render(plan, lane, previews, trigger="manual", exit_code=0):
    """Markdown for the summary. previews maps (cluster, lane) to
    {"body": str, "status": str, "diff": str} or {"error": str}."""
    lanes = selected_lanes(lane)
    out = [
        "# Kairos upgrade plan",
        "",
        f"- Trigger: `{trigger}`",
        f"- Lanes: {', '.join(lanes)}",
        "- Dry run: nothing was pushed, no pull request or issue was created.",
        "",
    ]
    for entry in plan.get("clusters", []):
        name = entry["cluster"]
        out += [f"## {name}", ""]
        if entry.get("enabled") is False:
            out += ["Disabled in `.github/kairos-upgrade.json`; not planned.", ""]
            continue
        if "error" in entry:
            out += [f"**Error** (exit code {entry.get('exit_code', '?')}): {entry['error']}", ""]
            continue
        source = "the listed manifest" if entry.get("source") == "listed" else "git history"
        out += [f"Current image: `{entry['current']}` (from {source}).", ""]
        for warning in entry.get("warnings") or []:
            out.append(f"- Warning: {warning}")
        if entry.get("warnings"):
            out.append("")
        out += ["| Lane | Status | Target | Reasons |", "| --- | --- | --- | --- |"]
        for ln in lanes:
            info = entry["lanes"][ln]
            target = f"`{info['target']}`" if info.get("target") else ""
            reasons = "<br>".join(info.get("reasons") or [])
            out.append(f"| {ln} | {info['status']} | {target} | {reasons} |")
        out.append("")
        for ln in lanes:
            info = entry["lanes"][ln]
            if info["status"] != "update":
                continue
            out += [f"### {name} / {ln}: proposed update", ""]
            if info.get("release_url"):
                out += [f"Release: {info.get('release', '')} {info['release_url']}", ""]
            preview = previews.get((name, ln))
            if preview is None:
                out += ["_No preview was produced._", ""]
            elif "error" in preview:
                out += [f"**Preview failed:** {preview['error']}", ""]
            else:
                for title, text, lang in (
                    ("Pull request body", preview["body"], "markdown"),
                    ("Diff", preview["diff"], "diff"),
                ):
                    f = fence(text)
                    out += [
                        f"<details><summary>{title}</summary>",
                        "",
                        f"{f}{lang}",
                        text.rstrip("\n"),
                        f,
                        "",
                        "</details>",
                        "",
                    ]
    if exit_code:
        out += [f"The planner exited with code {exit_code}; this job fails after the summary.", ""]
    return "\n".join(out)


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=True).stdout


def preview_one(plan_script, repo, cluster, lane, tmp, env):
    """Apply one lane in a detached worktree and return its notes and diff."""
    tree = os.path.join(tmp, f"preview-{cluster}-{lane}")
    notes = os.path.join(tmp, f"body-{cluster}-{lane}.md")
    git(repo, "worktree", "add", "--detach", tree, "HEAD")
    try:
        run = subprocess.run(
            [sys.executable, plan_script, "--root", tree, "--cluster", cluster, "--lane", lane, "--apply", "--notes", notes],
            capture_output=True,
            text=True,
            env=env,
        )
        if run.returncode:
            return {"error": (run.stderr.strip() or f"planner exited {run.returncode}")}
        # `add -A` so files the change creates show up in the diff.
        git(tree, "add", "-A")
        with open(notes, encoding="utf-8") as fh:
            body = fh.read()
        return {"body": body, "status": git(tree, "status", "--short"), "diff": git(tree, "diff", "--cached")}
    finally:
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", tree], capture_output=True)


def collect_previews(plan, lane, repo, plan_script, tmp, env=None):
    previews = {}
    for entry in plan.get("clusters", []):
        if "lanes" not in entry:
            continue
        for ln in selected_lanes(lane):
            if entry["lanes"][ln]["status"] == "update":
                previews[(entry["cluster"], ln)] = preview_one(plan_script, repo, entry["cluster"], ln, tmp, env)
    return previews


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", required=True, help="the planner's JSON output")
    parser.add_argument("--lane", choices=("auto", "review", "both"), required=True)
    parser.add_argument("--trigger", default="manual")
    parser.add_argument("--exit-code", type=int, default=0, help="the planner's exit code")
    parser.add_argument("--repo", default=os.getcwd(), help="checkout to preview against")
    args = parser.parse_args(argv)

    try:
        with open(args.plan, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError) as err:
        plan = {"clusters": []}
        print(f"warning: no usable plan: {err}", file=sys.stderr)
    plan_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kairos_upgrade_plan.py")
    tmp = tempfile.mkdtemp(prefix="kairos-preview-", dir=os.environ.get("RUNNER_TEMP"))
    try:
        previews = collect_previews(plan, args.lane, args.repo, plan_script, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    text = render(plan, args.lane, previews, args.trigger, args.exit_code)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
