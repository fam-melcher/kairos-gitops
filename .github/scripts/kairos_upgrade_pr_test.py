#!/usr/bin/env python3
"""Tests for kairos_upgrade_pr.py. Offline: HTTP is a recording fake and the
change generator is injected.

Run: python3 .github/scripts/kairos_upgrade_pr_test.py
"""

import base64
import datetime
import re
import unittest

import kairos_upgrade_pr as pr

REPO = "owner/repo"
API = pr.API
TOKEN = "ghs_SECRETTOKEN"
TARGET = "quay.io/kairos/hadron:v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.35.10-k3s1"
BASE_SHA = "b" * 40
BRANCH_SHA = "c" * 40
NEW_OID = "d" * 40
TMP = "kairos-upgrade/tmp/k8s-prod/review-t1"
PATH = "clusters/k8s-prod/round.yaml"
NODE = "PR_kwDO7"
AUTO = "kairos-upgrade/k8s-prod/auto"
CONTENT = b"round: new\n"
CHANGES = {"additions": {PATH: CONTENT}, "deletions": ["clusters/k8s-prod/old.yaml"]}


def info(status="update"):
    return {"status": status, "target": TARGET, "reasons": ["newest in policy", "soaked on stage"]}


def plan(**statuses):
    return {
        "clusters": [
            {"cluster": "k8s-prod", "lanes": {"auto": info(statuses.get("auto", "update")),
                                               "review": info(statuses.get("review", "update"))}},
            {"cluster": "k8s-off", "enabled": False, "lanes": {"auto": info(), "review": info()}},
        ]
    }


def contents(data):
    return {"encoding": "base64", "content": base64.b64encode(data).decode()}


class Fake:
    """Records calls; routes by (method, path after the repo). Missing routes 404."""

    def __init__(self, routes=None, fail=None):
        self.calls = []
        self.routes = {
            ("GET", "/git/ref/heads/main"): {"object": {"sha": BASE_SHA}},
            ("GET", "/pulls?head=owner:kairos-upgrade/k8s-prod/review&state=open"): [],
            ("GET", "/pulls?head=owner:kairos-upgrade/k8s-prod/auto&state=open"): [],
            ("POST", "/git/refs"): {},
            ("PATCH", "/git/refs/heads/kairos-upgrade/k8s-prod/review"): {},
            ("DELETE", f"/git/refs/heads/{TMP}"): None,
            ("DELETE", f"/git/refs/heads/{TMP.replace('review', 'auto')}"): None,
            ("GET", "/pulls?head=owner:kairos-upgrade/k8s-prod/review&state=closed"): [],
            ("GET", "/pulls?head=owner:kairos-upgrade/k8s-prod/auto&state=closed"): [],
            ("POST", "/pulls"): {"number": 7, "html_url": "https://x/pull/7", "node_id": NODE},
            ("POST", "/labels"): {},
            ("POST", "/issues/7/labels"): [],
            ("POST", "/issues/7/assignees"): {},
            ("GET", "/labels/manual-review"): {},
            ("GET", "/labels/auto-patch"): {},
            ("POST", "GRAPHQL"): {"data": {"createCommitOnBranch": {"commit": {"oid": NEW_OID}}}},
            ("GET", "/labels/kairos-upgrade-blocked"): {},
            ("GET", "/issues?labels=kairos-upgrade-blocked&state=open"): [],
        }
        self.routes.update(routes or {})
        self.fail = fail
        self.enable_error = None

    def __call__(self, method, url, body=None):
        key = "GRAPHQL" if url == pr.GRAPHQL else url.replace(f"{API}/repos/{REPO}", "")
        self.calls.append((method, key, body))
        if self.fail and self.fail == (method, key):
            raise pr.HttpError(method, url, 500, "boom")
        if key == "GRAPHQL" and "AutoMerge" in body["query"]:
            if self.enable_error and "enable" in body["query"]:
                return {"errors": [{"message": self.enable_error}]}
            return {"data": {"x": {"pullRequest": {"number": 7}}}}
        if (method, key) not in self.routes:
            raise pr.HttpError(method, url, 404, "Not Found")
        return self.routes[(method, key)]

    def seen(self, method, key):
        found = [c for c in self.calls if c[0] == method and c[1] == key]
        if key == "GRAPHQL":  # the commit mutation only; see merges() for the rest
            found = [c for c in found if "AutoMerge" not in c[2]["query"]]
        return found

    def merges(self):
        """(mutation name, input) for every auto-merge mutation."""
        return [(re.search(r"(\w+AutoMerge)\(", c[2]["query"]).group(1), c[2]["variables"]["input"])
                for c in self.calls if c[1] == "GRAPHQL" and "AutoMerge" in c[2]["query"]]


NOW = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
OLD = NOW - datetime.timedelta(hours=48)


def run(fake, lane="review", plan_=None, assignee="Vonor", **gates):
    out = []
    gates = {"unattended": True, "round_changed": lambda c: OLD, "now": lambda: NOW, **gates}
    p = pr.Proposer(fake, REPO, "main", "https://run/1", assignee,
                    generate=lambda c, l, tmp: (CHANGES, "## Body\n"), log=out.append,
                    suffix=lambda: "t1", **gates)
    code = p.run(plan_ or plan(), lane)
    return code, out


REVIEW = "kairos-upgrade/k8s-prod/review"
NOTES = "## Highlights\n\n### v0.6.0\n\n- fix (#4650, #4907) by @Itxaka\n- fixes https://github.com/kairos-io/kairos/issues/4304\n- see kairos-io/kairos#5334, [#592](https://github.com/x/y/pull/592)\n"
TITLE = "chore(kairos): k8s-prod to Kairos v4.4.0 / Hadron v0.6.3 / k3s v1.35.10 (review)"


def open_pr(body=None, title=TITLE, notes="## Body\n"):
    if body is None:
        body = pr.unlink(pr.pr_body(notes, "https://run/1", REVIEW))
    return {"number": 7, "html_url": "https://x/pull/7", "title": title, "body": body}


UNESCAPED_REF = re.compile(r"(?<![\w/&\u200b])((?:[\w.-]+/[\w.-]+)?#)\d")
ON_BRANCH = {
    ("GET", f"/git/ref/heads/{REVIEW}"): {"object": {"sha": BRANCH_SHA}},
}


class PureTest(unittest.TestCase):
    def test_branch_and_headline(self):
        self.assertEqual(pr.branch_name("k8s-prod", "auto"), "kairos-upgrade/k8s-prod/auto")
        self.assertEqual(
            pr.headline("k8s-prod", "review", TARGET),
            "chore(kairos): k8s-prod to Kairos v4.4.0 / Hadron v0.6.3 / k3s v1.35.10 (review)",
        )

    def test_pr_body_footer(self):
        body = pr.pr_body("notes\n", "https://run/1", "b")
        self.assertIn("\n---\n\nOpened by the kairos-upgrade workflow: https://run/1\n", body)
        self.assertIn("Branch `b` is rewritten on every run; do not push to it by hand.", body)

    def test_file_changes(self):
        entries = pr.parse_name_status("M\0a.yaml\0D\0b.yaml\0A\0c.yaml\0")
        fc = pr.file_changes(entries, lambda p: p.encode())
        self.assertEqual(fc, {"additions": {"a.yaml": b"a.yaml", "c.yaml": b"c.yaml"}, "deletions": ["b.yaml"]})


class UnlinkTest(unittest.TestCase):
    Z = "\u200b"

    def test_urls(self):
        self.assertEqual(
            pr.unlink("see https://github.com/kairos-io/kairos/issues/4304"),
            f"see [kairos-io/kairos#{self.Z}4304](https://redirect.github.com/kairos-io/kairos/issues/4304)")
        self.assertEqual(pr.unlink("https://github.com/o/r/pull/5#issuecomment-9"),
                         f"[o/r#{self.Z}5](https://redirect.github.com/o/r/pull/5)")

    def test_release_run_other(self):
        self.assertEqual(
            pr.unlink("https://github.com/kairos-io/kairos/releases/tag/v4.4.0%2Bk3s1"),
            "[kairos-io/kairos v4.4.0+k3s1](https://redirect.github.com/kairos-io/kairos/releases/tag/v4.4.0%2Bk3s1)")
        self.assertEqual(pr.unlink("https://github.com/o/r/actions/runs/123"),
                         "[workflow run 123](https://redirect.github.com/o/r/actions/runs/123)")
        self.assertEqual(pr.unlink("https://github.com/o/r/compare/v1...v2"),
                         "[o/r/compare/v1...v2](https://redirect.github.com/o/r/compare/v1...v2)")

    def test_trailing_punctuation(self):
        Z = self.Z
        link = f"[o/r#{Z}1](https://redirect.github.com/o/r/issues/1)"
        self.assertEqual(pr.unlink("(fixes https://github.com/o/r/issues/1)"), f"(fixes {link})")
        self.assertEqual(pr.unlink("see https://github.com/o/r/issues/1."), f"see {link}.")
        self.assertEqual(pr.unlink("a https://github.com/o/r/issues/1, b"), f"a {link}, b")
        self.assertEqual(pr.unlink("x: https://github.com/o/r/issues/1;"), f"x: {link};")
        self.assertEqual(pr.unlink("(https://github.com/o/r/issues/1)."), f"({link}).")

    def test_existing_links_not_rewrapped(self):
        Z = self.Z
        self.assertEqual(pr.unlink("[the fix](https://github.com/o/r/pull/9)"),
                         "[the fix](https://redirect.github.com/o/r/pull/9)")
        self.assertEqual(pr.unlink("[#9](https://github.com/o/r/pull/9)"),
                         f"[#{Z}9](https://redirect.github.com/o/r/pull/9)")
        self.assertEqual(pr.unlink("<https://github.com/o/r/pull/9>"), "<https://redirect.github.com/o/r/pull/9>")
        self.assertEqual(pr.unlink('[t](https://github.com/o/r "title")'),
                         '[t](https://redirect.github.com/o/r "title")')
        self.assertEqual(pr.unlink("[1]: https://github.com/o/r/pull/9"), "[1]: https://redirect.github.com/o/r/pull/9")

    def test_code_untouched(self):
        for text in ("`https://github.com/o/r/issues/1 #5 @bob`",
                     "```\nhttps://github.com/o/r/issues/1\n#5 @bob\n```",
                     "~~~\nhttps://github.com/o/r\n~~~\n"):
            self.assertEqual(pr.unlink(text), text)
        mixed = pr.unlink("a https://github.com/o/r/pull/1 `https://github.com/o/r/pull/1` b #2")
        self.assertIn("`https://github.com/o/r/pull/1`", mixed)
        self.assertTrue(mixed.startswith("a [o/r#"))
        self.assertTrue(mixed.endswith(f"b #{self.Z}2"))

    def test_plain_mode_only_changes_host(self):
        self.assertEqual(pr.unlink("x https://github.com/a/b/issues/1", markdown=False),
                         "x https://redirect.github.com/a/b/issues/1")

    def test_no_github_host_or_refs_left(self):
        out = pr.unlink(NOTES + "https://example.com/https://github.com/a\n(see https://github.com/o/r/pull/2)\n")
        self.assertNotIn("https://github.com/", out)
        self.assertIsNone(UNESCAPED_REF.search(out), out)

    def test_references(self):
        Z = self.Z
        self.assertEqual(pr.unlink("#123"), f"#{Z}123")
        self.assertEqual(pr.unlink("(#4650, #4907)"), f"(#{Z}4650, #{Z}4907)")
        self.assertEqual(pr.unlink("kairos-io/kairos#5334"), f"kairos-io/kairos#{Z}5334")
        self.assertEqual(pr.unlink("[#592](https://github.com/x/y/pull/592)"),
                         f"[#{Z}592](https://redirect.github.com/x/y/pull/592)")
        self.assertEqual(pr.unlink("fixes #1\n#2"), f"fixes #{Z}1\n#{Z}2")

    def test_untouched(self):
        for text in ("## Highlights", "### v0.6.0", "# Title\n## 2 things", "&#8203;", "a&#35;b", "page#section"):
            self.assertEqual(pr.unlink(text), text)

    def test_idempotent(self):
        once = pr.unlink(NOTES)
        self.assertEqual(pr.unlink(once), once)
        self.assertNotEqual(once, NOTES)

    def test_mentions(self):
        Z = self.Z
        self.assertEqual(pr.unlink("by @Itxaka"), f"by @{Z}Itxaka")
        self.assertEqual(pr.unlink("@a first, (@b) and @org/team"), f"@{Z}a first, (@{Z}b) and @{Z}org/team")
        self.assertEqual(pr.unlink("user@example.com"), "user@example.com")
        self.assertEqual(pr.unlink("fam-melcher-automation[bot]"), "fam-melcher-automation[bot]")
        self.assertEqual(pr.unlink("@ alone and 5 @"), "@ alone and 5 @")

    def test_headline_has_no_references(self):
        self.assertEqual(pr.unlink(TITLE), TITLE)


class ProposeTest(unittest.TestCase):
    def test_new_branch(self):
        fake = Fake()
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / review: opened #7 https://x/pull/7"])
        self.assertEqual([c[2] for c in fake.seen("POST", "/git/refs")],
                         [{"ref": f"refs/heads/{TMP}", "sha": BASE_SHA},
                          {"ref": f"refs/heads/{REVIEW}", "sha": NEW_OID}])
        self.assertEqual(len(fake.seen("DELETE", f"/git/refs/heads/{TMP}")), 1)
        inp = fake.seen("POST", "GRAPHQL")[0][2]["variables"]["input"]
        self.assertEqual(inp["expectedHeadOid"], BASE_SHA)
        self.assertEqual(inp["branch"], {"repositoryNameWithOwner": REPO, "branchName": TMP})
        self.assertEqual(inp["fileChanges"]["additions"],
                         [{"path": PATH, "contents": base64.b64encode(CONTENT).decode()}])
        self.assertEqual(inp["fileChanges"]["deletions"], [{"path": "clusters/k8s-prod/old.yaml"}])
        self.assertEqual(inp["message"]["body"], "- newest in policy\n- soaked on stage")
        created = fake.seen("POST", "/pulls")[0][2]
        self.assertEqual((created["head"], created["base"]), (REVIEW, "main"))
        self.assertIn("Opened by the kairos-upgrade workflow: https://run/1", created["body"])
        # manual-review exists; the cluster label is missing and gets created.
        self.assertEqual([c[2]["name"] for c in fake.seen("POST", "/labels")], ["k8s-prod"])
        self.assertEqual(fake.seen("POST", "/issues/7/labels")[0][2], {"labels": ["manual-review", "k8s-prod"]})
        self.assertEqual(fake.seen("POST", "/issues/7/assignees")[0][2], {"assignees": ["Vonor"]})
        self.assertEqual(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}"), [])

    def test_existing_branch_and_pr_differ(self):
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 3},
            ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [{"number": 7, "html_url": "https://x/pull/7"}],
            ("PATCH", "/pulls/7"): {"number": 7, "html_url": "https://x/pull/7"},
        })
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / review: updated #7 https://x/pull/7"])
        self.assertEqual(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}")[0][2], {"sha": NEW_OID, "force": True})
        self.assertEqual(len(fake.seen("POST", "GRAPHQL")), 1)
        self.assertEqual(fake.seen("POST", "/pulls"), [])
        patched = fake.seen("PATCH", "/pulls/7")[0][2]
        self.assertTrue(patched["title"].startswith("chore(kairos): k8s-prod"))

    def changed_branch(self, extra=None):
        return Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 3},
            ("PATCH", "/pulls/7"): {"number": 7, "html_url": "https://x/pull/7"},
            **(extra or {}),
        })

    def test_exact_sequence_and_never_base(self):
        fake = self.changed_branch({("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [open_pr()]})
        code, out = run(fake)
        self.assertEqual(code, 0)
        order = [(c[0], c[1]) for c in fake.calls if (c[0], c[1]) in {
            ("POST", "/git/refs"), ("POST", "GRAPHQL"), ("PATCH", f"/git/refs/heads/{REVIEW}"),
            ("DELETE", f"/git/refs/heads/{TMP}")}]
        self.assertEqual(order, [
            ("POST", "/git/refs"), ("POST", "GRAPHQL"),
            ("PATCH", f"/git/refs/heads/{REVIEW}"), ("DELETE", f"/git/refs/heads/{TMP}")])
        self.assertEqual(fake.seen("POST", "/git/refs")[0][2], {"ref": f"refs/heads/{TMP}", "sha": BASE_SHA})
        inp = fake.seen("POST", "GRAPHQL")[0][2]["variables"]["input"]
        self.assertEqual((inp["branch"]["branchName"], inp["expectedHeadOid"]), (TMP, BASE_SHA))
        patches = [c[2] for c in fake.calls if c[0] == "PATCH" and c[1].startswith("/git/refs/heads/")]
        self.assertEqual(patches, [{"sha": NEW_OID, "force": True}])
        self.assertTrue(all(c[2].get("sha") != BASE_SHA for c in fake.calls
                            if c[0] == "PATCH" and c[1] == f"/git/refs/heads/{REVIEW}"))

    def test_temp_ref_deleted_when_graphql_fails(self):
        fake = self.changed_branch({("POST", "GRAPHQL"): {"errors": [{"message": "bad oid"}]}})
        code, out = run(fake)
        self.assertEqual(code, 1)
        self.assertEqual(len(fake.seen("DELETE", f"/git/refs/heads/{TMP}")), 1)
        self.assertEqual(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}"), [])

    def test_failed_temp_delete_is_not_fatal(self):
        fake = self.changed_branch({("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [open_pr()]})
        fake.fail = ("DELETE", f"/git/refs/heads/{TMP}")
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertIn("could not delete", out[0])

    def test_closed_unmerged_pr_is_reopened_after_branch_moves(self):
        closed = {**open_pr(), "state": "closed", "merged_at": None, "head": {"sha": BRANCH_SHA}}
        older = {**closed, "number": 3}
        fake = self.changed_branch({
            ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [],
            ("GET", f"/pulls?head=owner:{REVIEW}&state=closed"): [older, closed],
        })
        code, out = run(fake)
        self.assertEqual(out, ["k8s-prod / review: reopened #7 https://x/pull/7"])
        calls = [(c[0], c[1]) for c in fake.calls]
        self.assertLess(calls.index(("PATCH", f"/git/refs/heads/{REVIEW}")), calls.index(("PATCH", "/pulls/7")))
        patches = [c[2] for c in fake.seen("PATCH", "/pulls/7")]
        self.assertEqual(patches[0], {"state": "open"})
        self.assertEqual(set(patches[1]), {"title", "body"})
        self.assertEqual(fake.seen("POST", "/pulls"), [])

    def test_merged_closed_pr_is_not_reopened(self):
        merged = {**open_pr(), "state": "closed", "merged_at": "2026-01-01T00:00:00Z"}
        fake = self.changed_branch({
            ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [],
            ("GET", f"/pulls?head=owner:{REVIEW}&state=closed"): [merged],
        })
        code, out = run(fake)
        self.assertEqual(out, ["k8s-prod / review: opened #7 https://x/pull/7"])
        self.assertEqual(fake.seen("PATCH", "/pulls/7"), [])
        self.assertEqual(len(fake.seen("POST", "/pulls")), 1)

    def test_closed_pr_with_identical_branch_stays_closed(self):
        closed = {**open_pr(), "merged_at": None, "head": {"sha": BRANCH_SHA}}
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
            ("GET", f"/pulls?head=owner:{REVIEW}&state=closed"): [closed],
        })
        code, out = run(fake)
        self.assertEqual(out, ["k8s-prod / review: left closed #7 https://x/pull/7"])
        self.assertEqual([c for c in fake.calls if c[0] != "GET"], [])

    def test_closed_pr_with_new_branch_head_is_reopened_without_commit(self):
        closed = {**open_pr(), "merged_at": None, "head": {"sha": BASE_SHA}}
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
            ("GET", f"/pulls?head=owner:{REVIEW}&state=closed"): [closed],
            ("PATCH", "/pulls/7"): {"number": 7, "html_url": "https://x/pull/7"},
        })
        code, out = run(fake)
        self.assertEqual(out, ["k8s-prod / review: reopened #7 https://x/pull/7"])
        self.assertEqual(fake.seen("POST", "GRAPHQL"), [])

    def test_idempotent(self):
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
            ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [open_pr()],
        })
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / review: unchanged #7 https://x/pull/7"])
        writes = [c for c in fake.calls if c[0] != "GET"]
        self.assertEqual(writes, [])

    def test_bodies_are_unlinked(self):
        def gen(c, l, tmp):
            return CHANGES, NOTES

        for existing, key in ((False, "POST"), (True, "PATCH")):
            routes = {}
            if existing:
                routes = {
                    **ON_BRANCH,
                    ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 3},
                    ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [open_pr()],
                    ("PATCH", "/pulls/7"): {"number": 7, "html_url": "https://x/pull/7"},
                }
            fake = Fake(routes)
            p = pr.Proposer(fake, REPO, "main", "https://run/1", "", generate=gen, log=lambda m: None)
            p.run(plan(), "review")
            body = fake.seen(key, "/pulls/7" if existing else "/pulls")[0][2]["body"]
            self.assertNotIn("https://github.com/", body)
            self.assertIsNone(UNESCAPED_REF.search(body), body)
            self.assertNotIn(" @I", body)
            self.assertIn("## Highlights", body)

    def test_commit_body_is_unlinked(self):
        fake = Fake()
        p = pr.Proposer(fake, REPO, "main", "https://run/1", "", generate=lambda c, l, t: (CHANGES, "n"),
                        log=lambda m: None)
        pl = plan()
        pl["clusters"][0]["lanes"]["review"]["reasons"] = ["fixes #12 by @bob https://github.com/a/b/issues/1"]
        p.run(pl, "review")
        body = fake.seen("POST", "GRAPHQL")[0][2]["variables"]["input"]["message"]["body"]
        self.assertEqual(body, "- fixes #\u200b12 by @\u200bbob https://redirect.github.com/a/b/issues/1")

    def test_unchanged_branch_stale_body_is_patched(self):
        for stale in (open_pr(body="old body"), open_pr(title="old title")):
            fake = Fake({
                **ON_BRANCH,
                ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
                ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
                ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [stale],
                ("PATCH", "/pulls/7"): {"number": 7, "html_url": "https://x/pull/7"},
            })
            code, out = run(fake)
            self.assertEqual(code, 0)
            self.assertEqual(out, ["k8s-prod / review: updated #7 (body) https://x/pull/7"])
            self.assertEqual(len(fake.seen("PATCH", "/pulls/7")), 1)
            self.assertEqual(fake.seen("POST", "GRAPHQL"), [])
            self.assertEqual(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}"), [])
            self.assertEqual(fake.seen("POST", "/git/refs"), [])

    def test_same_files_but_deleted_path_still_present_is_not_idempotent(self):
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
            ("GET", f"/contents/clusters/k8s-prod/old.yaml?ref={REVIEW}"): contents(b"x"),
        })
        run(fake)
        self.assertEqual(len(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}")), 1)

    def test_changed_content_is_not_idempotent(self):
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(b"stale\n"),
        })
        run(fake)
        self.assertEqual(len(fake.seen("POST", "GRAPHQL")), 1)

    def test_auto_lane(self):
        fake = Fake()
        code, out = run(fake, lane="auto")
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / auto: opened #7 https://x/pull/7",
                               "k8s-prod / auto: auto-merge enabled #7"])
        self.assertEqual(fake.seen("POST", "/issues/7/labels")[0][2], {"labels": ["auto-patch", "k8s-prod"]})
        self.assertEqual(fake.seen("POST", "/issues/7/assignees"), [])

    def test_errored_cluster_is_skipped_and_others_proceed(self):
        mixed = plan()
        mixed["clusters"].insert(0, {"cluster": "k8s-dev", "error": "no round found", "exit_code": 3})
        fake = Fake()
        code, out = run(fake, lane="review", plan_=mixed)
        self.assertEqual(code, 0)
        self.assertEqual(out[0], "skipped 1 cluster(s) whose planning failed: k8s-dev")
        self.assertIn("k8s-prod / review: opened #7 https://x/pull/7", out)
        self.assertTrue(all("k8s-dev" not in o for o in out[1:]))

    def test_lane_filtering_and_disabled(self):
        fake = Fake()
        run(fake, lane="auto")
        self.assertTrue(all("review" not in c[1] for c in fake.calls))
        fake = Fake()
        code, out = run(fake, lane="both")
        self.assertEqual(len([o for o in out if "opened" in o]), 2)  # k8s-off is disabled


class AutoMergeTest(unittest.TestCase):
    BLOCKERS = ("GET", "/issues?labels=kairos-upgrade-blocked&state=open")

    def test_gates_pass_enables(self):
        fake = Fake()
        code, out = run(fake, lane="auto")
        self.assertEqual(code, 0)
        self.assertEqual(out[-1], "k8s-prod / auto: auto-merge enabled #7")
        self.assertEqual(fake.merges(), [("enablePullRequestAutoMerge", {"pullRequestId": NODE, "mergeMethod": "MERGE"})])

    def test_block_label_creates_missing_label(self):
        fake = Fake()
        del fake.routes[("GET", "/labels/kairos-upgrade-blocked")]
        run(fake, lane="auto")
        created = [c[2] for c in fake.seen("POST", "/labels") if c[2]["name"] == "kairos-upgrade-blocked"]
        self.assertEqual(created, [{"name": "kairos-upgrade-blocked", "color": pr.LABEL_COLOR,
                                    "description": "Stops kairos-upgrade auto-merge until closed"}])

    def test_blocked_holds_without_enable(self):
        fake = Fake({self.BLOCKERS: [{"number": 99}]})
        code, out = run(fake, lane="auto")
        self.assertEqual(code, 0)
        self.assertEqual(out[-1], "k8s-prod / auto: auto-merge held #7: 1 open item(s) carry the block label")
        self.assertEqual(fake.merges(), [])

    def test_blocked_disables_when_previously_enabled(self):
        enabled = {**open_pr(), "node_id": NODE, "auto_merge": {"merge_method": "merge"}}
        fake = Fake({
            self.BLOCKERS: [{"number": 99}],
            ("GET", f"/git/ref/heads/{AUTO}"): {"object": {"sha": BRANCH_SHA}},
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={AUTO}"): contents(CONTENT),
            ("GET", f"/contents/clusters/k8s-prod/old.yaml?ref={AUTO}"): None,
            ("GET", f"/pulls?head=owner:{AUTO}&state=open"): [
                {**enabled, "title": headline_auto(), "body": pr.unlink(pr.pr_body("## Body\n", "https://run/1", AUTO))}],
        })
        code, out = run(fake, lane="auto")
        self.assertEqual(out[0], "k8s-prod / auto: unchanged #7 https://x/pull/7")
        self.assertEqual(out[1], "k8s-prod / auto: auto-merge held #7: 1 open item(s) carry the block label")
        self.assertEqual(fake.merges(), [("disablePullRequestAutoMerge", {"pullRequestId": NODE})])

    def clean_fake(self, **kw):
        fake = Fake({("PUT", "/pulls/7/merge"): {"merged": True},
                     ("POST", "/pulls"): {"number": 7, "html_url": "https://x/pull/7", "node_id": NODE,
                                          "head": {"sha": BRANCH_SHA}}})
        fake.enable_error = "Pull request Pull request is in clean status"
        return fake

    def test_clean_status_merges_directly_with_sha(self):
        fake = self.clean_fake()
        code, out = run(fake, lane="auto")
        self.assertEqual(code, 0)
        self.assertEqual(out[-1], "k8s-prod / auto: merged #7 (checks already green)")
        self.assertEqual(fake.seen("PUT", "/pulls/7/merge")[0][2], {"merge_method": "merge", "sha": BRANCH_SHA})

    def test_direct_merge_refused_is_failure(self):
        for status in (405, 409):
            fake = self.clean_fake()
            fake.routes.pop(("PUT", "/pulls/7/merge"))
            real = fake.__call__

            def refuse(method, url, body=None, real=real, status=status, fake=fake):
                if method == "PUT":
                    fake.calls.append((method, "/pulls/7/merge", body))
                    raise pr.HttpError(method, url, status, "Head branch was modified")
                return real(method, url, body)

            code, out = run(refuse, lane="auto")
            self.assertEqual(code, 1, status)
            self.assertIn(f"HTTP {status}", out[-1])

    def test_unrelated_graphql_error_is_failure(self):
        fake = self.clean_fake()
        fake.enable_error = "Resource not accessible by integration"
        code, out = run(fake, lane="auto")
        self.assertEqual(code, 1)
        self.assertIn("Resource not accessible", out[-1])
        self.assertEqual(fake.seen("PUT", "/pulls/7/merge"), [])

    def test_gap_too_short_holds(self):
        fake = Fake()
        code, out = run(fake, lane="auto", round_changed=lambda c: NOW - datetime.timedelta(hours=5))
        self.assertEqual(out[-1], "k8s-prod / auto: auto-merge held #7: the round file changed 5.0h ago, minimum 24h")
        self.assertEqual(fake.merges(), [])

    def test_no_round_history_holds(self):
        fake = Fake()
        code, out = run(fake, lane="auto", round_changed=lambda c: None)
        self.assertIn("held #7: the round file has no history", out[-1])
        self.assertEqual(fake.merges(), [])

    def test_unattended_off_holds(self):
        fake = Fake()
        code, out = run(fake, lane="auto", unattended=False)
        self.assertEqual(out[-1], "k8s-prod / auto: auto-merge held #7: unattended is off in the policy")
        self.assertEqual(fake.merges(), [])
        self.assertEqual(fake.seen("GET", self.BLOCKERS[1]), [])

    def test_review_lane_never_enables(self):
        fake = Fake()
        code, out = run(fake, lane="review")
        self.assertEqual(out, ["k8s-prod / review: opened #7 https://x/pull/7"])
        self.assertEqual(fake.merges(), [])
        self.assertEqual(fake.seen("GET", self.BLOCKERS[1]), [])

    def test_both_lanes_only_auto_enabled(self):
        fake = Fake()
        code, out = run(fake, lane="both")
        self.assertEqual([o for o in out if "auto-merge" in o], ["k8s-prod / auto: auto-merge enabled #7"])
        self.assertEqual(len(fake.merges()), 1)


def headline_auto():
    return pr.headline("k8s-prod", "auto", TARGET)

    def test_non_update_skipped(self):
        fake = Fake()
        code, out = run(fake, lane="both", plan_=plan(auto="held", review="current"))
        self.assertEqual((code, out, fake.calls), (0, [], []))

    def test_commit_has_no_attribution(self):
        fake = Fake()
        run(fake)
        message = fake.seen("POST", "GRAPHQL")[0][2]["variables"]["input"]["message"]
        text = (message["headline"] + message["body"]).lower()
        self.assertNotIn("co-authored-by", text)
        self.assertNotIn("generated with", text)

    def test_http_error_fails_without_token(self):
        fake = Fake(fail=("POST", "/pulls"))
        code, out = run(fake)
        self.assertEqual(code, 1)
        self.assertIn("POST", out[0])
        self.assertIn("HTTP 500", out[0])
        self.assertIn("boom", out[0])
        self.assertNotIn(TOKEN, "\n".join(out))

    def test_graphql_errors_fail(self):
        fake = Fake({("POST", "GRAPHQL"): {"errors": [{"message": "bad oid"}]}})
        code, out = run(fake)
        self.assertEqual(code, 1)
        self.assertIn("bad oid", out[0])

    def test_real_client_error_hides_token(self):
        import io
        import urllib.error
        from unittest import mock

        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"message": "no access"}'))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(pr.HttpError) as ctx:
                pr.make_request(TOKEN)("GET", f"{API}/repos/x")
        self.assertIn("403", str(ctx.exception))
        self.assertIn("no access", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
