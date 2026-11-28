#!/usr/bin/env python3
"""Tests for kairos_upgrade_pr.py. Offline: HTTP is a recording fake and the
change generator is injected.

Run: python3 .github/scripts/kairos_upgrade_pr_test.py
"""

import base64
import unittest

import kairos_upgrade_pr as pr

REPO = "owner/repo"
API = pr.API
TOKEN = "ghs_SECRETTOKEN"
TARGET = "quay.io/kairos/hadron:v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.35.10-k3s1"
BASE_SHA = "b" * 40
BRANCH_SHA = "c" * 40
PATH = "clusters/k8s-prod/round.yaml"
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
            ("POST", "/pulls"): {"number": 7, "html_url": "https://x/pull/7"},
            ("POST", "/labels"): {},
            ("POST", "/issues/7/labels"): [],
            ("POST", "/issues/7/assignees"): {},
            ("GET", "/labels/manual-review"): {},
            ("GET", "/labels/auto-patch"): {},
            ("POST", "GRAPHQL"): {"data": {"createCommitOnBranch": {"commit": {"oid": "d"}}}},
        }
        self.routes.update(routes or {})
        self.fail = fail

    def __call__(self, method, url, body=None):
        key = "GRAPHQL" if url == pr.GRAPHQL else url.replace(f"{API}/repos/{REPO}", "")
        self.calls.append((method, key, body))
        if self.fail and self.fail == (method, key):
            raise pr.HttpError(method, url, 500, "boom")
        if (method, key) not in self.routes:
            raise pr.HttpError(method, url, 404, "Not Found")
        return self.routes[(method, key)]

    def seen(self, method, key):
        return [c for c in self.calls if c[0] == method and c[1] == key]


def run(fake, lane="review", plan_=None, assignee="Vonor"):
    out = []
    p = pr.Proposer(fake, REPO, "main", "https://run/1", assignee,
                    generate=lambda c, l, tmp: (CHANGES, "## Body\n"), log=out.append)
    code = p.run(plan_ or plan(), lane)
    return code, out


REVIEW = "kairos-upgrade/k8s-prod/review"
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


class ProposeTest(unittest.TestCase):
    def test_new_branch(self):
        fake = Fake()
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / review: opened #7 https://x/pull/7"])
        ref = fake.seen("POST", "/git/refs")[0][2]
        self.assertEqual(ref, {"ref": f"refs/heads/{REVIEW}", "sha": BASE_SHA})
        inp = fake.seen("POST", "GRAPHQL")[0][2]["variables"]["input"]
        self.assertEqual(inp["expectedHeadOid"], BASE_SHA)
        self.assertEqual(inp["branch"], {"repositoryNameWithOwner": REPO, "branchName": REVIEW})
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
        self.assertEqual(fake.seen("PATCH", f"/git/refs/heads/{REVIEW}")[0][2], {"sha": BASE_SHA, "force": True})
        self.assertEqual(len(fake.seen("POST", "GRAPHQL")), 1)
        self.assertEqual(fake.seen("POST", "/pulls"), [])
        self.assertEqual(fake.seen("POST", "/git/refs"), [])
        patched = fake.seen("PATCH", "/pulls/7")[0][2]
        self.assertTrue(patched["title"].startswith("chore(kairos): k8s-prod"))

    def test_idempotent(self):
        fake = Fake({
            **ON_BRANCH,
            ("GET", f"/compare/{BASE_SHA}...{BRANCH_SHA}"): {"ahead_by": 1, "behind_by": 0},
            ("GET", f"/contents/{PATH}?ref={REVIEW}"): contents(CONTENT),
            ("GET", f"/pulls?head=owner:{REVIEW}&state=open"): [{"number": 7, "html_url": "https://x/pull/7"}],
        })
        code, out = run(fake)
        self.assertEqual(code, 0)
        self.assertEqual(out, ["k8s-prod / review: unchanged #7 https://x/pull/7"])
        writes = [c for c in fake.calls if c[0] != "GET"]
        self.assertEqual(writes, [])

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
        self.assertEqual(out, ["k8s-prod / auto: opened #7 https://x/pull/7"])
        self.assertEqual(fake.seen("POST", "/issues/7/labels")[0][2], {"labels": ["auto-patch", "k8s-prod"]})
        self.assertEqual(fake.seen("POST", "/issues/7/assignees"), [])

    def test_lane_filtering_and_disabled(self):
        fake = Fake()
        run(fake, lane="auto")
        self.assertTrue(all("review" not in c[1] for c in fake.calls))
        fake = Fake()
        code, out = run(fake, lane="both")
        self.assertEqual(len(out), 2)  # k8s-off is disabled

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
