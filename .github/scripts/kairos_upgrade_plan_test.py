#!/usr/bin/env python3
"""Tests for kairos_upgrade_plan.py. Offline: upstream and git are fixtures.

Run: python3 .github/scripts/kairos_upgrade_plan_test.py
"""

import datetime
import io
import json
import os
import unittest
import urllib.parse

import kairos_upgrade as ku
import kairos_upgrade_plan as kp
from kairos_upgrade_test import CURRENT_TAG, KUSTOMIZATION, MANIFEST, V440_BODY, RepoCase, release

TODAY = datetime.date(2026, 11, 28)
NOW = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)

SECURITY_ONLY = "## Security fixes\n\n- CVE-2026-1 in openssh\n\n# Changes since previous version\n## Kairos changes\n- x\n"


def assets(kairos, hadron, *k3s):
    return [f"kairos-hadron-{hadron}-standard-amd64-generic-{kairos}-k3sv{v}+k3s1.iso" for v in k3s]


# Current round: Hadron v0.5.1, Kairos v4.3.0, k3s v1.35.8 (CURRENT_TAG).
# v4.3.2 is the auto-class step: Hadron patch, k3s patch, security notes only.
# v4.4.0 is review: Hadron minor and breaking notes.
RELEASES = [
    release("v4.4.0", assets("v4.4.0", "v0.6.3", "1.35.10", "1.36.6"), body=V440_BODY),
    release("v4.3.2", assets("v4.3.2", "v0.5.2", "1.35.9", "1.36.5"), body=SECURITY_ONLY),
    release("v4.3.0", assets("v4.3.0", "v0.5.1", "1.35.8")),
]
AUTO_TAG = "v0.5.2-standard-amd64-generic-v4.3.2-k3s-v1.35.9-k3s1"
REVIEW_TAG = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.35.10-k3s1"
NEXT_MINOR_TAG = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.36.6-k3s1"


class Upstream:
    """GitHub releases plus a Quay that has every tag asked for, pushed on
    `pushed` unless listed in `missing`."""

    def __init__(self, releases=RELEASES, pushed="Mon, 16 Nov 2026 10:00:00 -0000", missing=(), young=()):
        self.releases, self.pushed, self.missing, self.young = releases, pushed, set(missing), set(young)

    def __call__(self, url):
        if url.startswith(f"{ku.GITHUB_API}/repos/kairos-io/kairos/releases"):
            return self.releases
        if url.startswith(ku.QUAY_API):
            tag = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["specificTag"][0]
            if tag in self.missing:
                return {"tags": []}
            pushed = "Fri, 27 Nov 2026 10:00:00 -0000" if tag in self.young else self.pushed
            return {"tags": [{"name": tag, "manifest_digest": "sha256:" + "a" * 64, "last_modified": pushed}]}
        if url.startswith(ku.GITHUB_API):
            return []  # release notes for Hadron and k3s: none needed here
        raise AssertionError(url)


class FakeGit:
    """commits: newest first, as (sha, ISO date, {repo path: text})."""

    def __init__(self, commits=()):
        self._commits = list(commits)

    def commits(self, path):
        return [(sha, date) for sha, date, files in self._commits if any(p.startswith(path) for p in files)]

    def show(self, sha, path):
        for commit_sha, _, files in self._commits:
            if commit_sha == sha:
                return files.get(path)
        return None


def round_files(cluster, tag, name):
    manifest = MANIFEST.replace(CURRENT_TAG, tag).replace("hadron-prod-v0-5-1-k3s-v1-35-8", name)
    kustomization = KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8", name)
    base = f"clusters/{cluster}/upgrades"
    return {f"{base}/kustomization.yaml": kustomization, f"{base}/{name}.yaml": manifest}


def image(tag):
    return ku.Image.parse(f"quay.io/kairos/hadron:{tag}")


def policy(**prod):
    entry = {"enabled": True, "k3s_minor": "hold", **prod}
    return kp.Policy({"k8s-prod": kp.ClusterPolicy("k8s-prod", entry["enabled"], entry["k3s_minor"],
                                                   entry.get("after"), entry.get("soak_days", 0))}, 3)


class Classify(unittest.TestCase):
    def test_todays_real_round_needs_review(self):
        real = [release("v4.7.0"), release("v4.5.0"), release("v4.4.0", body=V440_BODY), release("v4.3.0")]
        lane, blocking, _ = kp.classify(
            image(CURRENT_TAG), image("v0.6.3-standard-amd64-generic-v4.7.0-k3s-v1.35.10-k3s1"), real
        )
        self.assertEqual(lane, "review")
        self.assertIn("Hadron minor v0.5.1 -> v0.6.3", blocking)
        self.assertIn("Kairos v4.4.0: Breaking changes, Important changes", blocking)

    def test_security_only_patch_is_auto(self):
        lane, blocking, info = kp.classify(image(CURRENT_TAG), image(AUTO_TAG), RELEASES)
        self.assertEqual((lane, blocking), ("auto", []))
        self.assertIn("k3s patch v1.35.8+k3s1 -> v1.35.9+k3s1", info)
        self.assertIn("Hadron patch v0.5.1 -> v0.5.2", info)

    def test_k3s_minor_needs_review(self):
        lane, blocking, _ = kp.classify(
            image(CURRENT_TAG), image("v0.5.1-standard-amd64-generic-v4.3.0-k3s-v1.36.0-k3s1"), RELEASES
        )
        self.assertEqual((lane, blocking), ("review", ["k3s minor v1.35 -> v1.36"]))

    def test_kairos_major_needs_review(self):
        releases = RELEASES + [release("v5.0.0", body=SECURITY_ONLY)]
        lane, blocking, _ = kp.classify(
            image(CURRENT_TAG), image("v0.5.1-standard-amd64-generic-v5.0.0-k3s-v1.35.9-k3s1"), releases
        )
        self.assertEqual(lane, "review")
        self.assertIn("Kairos major v4.3.0 -> v5.0.0", blocking)

    def test_unread_history_needs_review(self):
        lane, blocking, _ = kp.classify(image(CURRENT_TAG), image(AUTO_TAG), [release("v4.3.2")])
        self.assertEqual(lane, "review")
        self.assertIn("unknown", blocking[0])


class Lanes(RepoCase):
    def plan(self, upstream=None, pol=None, git=None):
        result = kp.plan(self.root, pol or policy(), upstream or Upstream(), git or FakeGit(), TODAY, NOW)
        return result["clusters"][0]

    def test_auto_and_review_from_one_run(self):
        entry = self.plan()
        self.assertEqual(entry["lanes"]["auto"]["target"], f"quay.io/kairos/hadron:{AUTO_TAG}")
        self.assertEqual(entry["lanes"]["review"]["target"], f"quay.io/kairos/hadron:{REVIEW_TAG}")
        self.assertEqual(entry["lanes"]["review"]["status"], "update")

    def test_deterministic(self):
        self.assertEqual(self.plan(), self.plan())

    def test_same_as_auto_when_the_newest_release_qualifies(self):
        entry = self.plan(Upstream(releases=RELEASES[1:]))
        self.assertEqual(entry["lanes"]["auto"]["target"], f"quay.io/kairos/hadron:{AUTO_TAG}")
        self.assertEqual(entry["lanes"]["review"]["status"], "same-as-auto")

    def test_young_image_waits(self):
        entry = self.plan(Upstream(young={AUTO_TAG, REVIEW_TAG}))
        self.assertEqual(entry["lanes"]["auto"]["status"], "none")
        self.assertTrue(any("days old" in r for r in entry["lanes"]["auto"]["reasons"]))
        self.assertEqual(entry["lanes"]["review"]["status"], "waiting")

    def test_missing_image_is_skipped_by_auto(self):
        entry = self.plan(Upstream(missing={AUTO_TAG}))
        self.assertEqual(entry["lanes"]["auto"]["status"], "none")

    def test_os_first_then_next_k3s_minor(self):
        pol = policy(k3s_minor="next")
        self.assertEqual(self.plan(pol=pol)["lanes"]["review"]["target"], f"quay.io/kairos/hadron:{REVIEW_TAG}")
        # Once the round runs the newest OS, the next k3s minor is proposed.
        self.write("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", MANIFEST.replace(CURRENT_TAG, REVIEW_TAG).replace(
            "hadron-prod-v0-5-1-k3s-v1-35-8", "hadron-prod-v0-6-3-k3s-v1-35-10"))
        os.rename(os.path.join(self.upgrades, "hadron-prod-v0-5-1-k3s-v1-35-8.yaml"),
                  os.path.join(self.upgrades, "hadron-prod-v0-6-3-k3s-v1-35-10.yaml"))
        self.write("kustomization.yaml", KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8", "hadron-prod-v0-6-3-k3s-v1-35-10"))
        review = self.plan(pol=pol)["lanes"]["review"]
        self.assertEqual(review["target"], f"quay.io/kairos/hadron:{NEXT_MINOR_TAG}")
        self.assertIn("k3s minor v1.35 -> v1.36", review["reasons"])

    def test_hold_never_moves_the_minor(self):
        self.write("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", MANIFEST.replace(CURRENT_TAG, REVIEW_TAG).replace(
            "hadron-prod-v0-5-1-k3s-v1-35-8", "hadron-prod-v0-6-3-k3s-v1-35-10"))
        os.rename(os.path.join(self.upgrades, "hadron-prod-v0-5-1-k3s-v1-35-8.yaml"),
                  os.path.join(self.upgrades, "hadron-prod-v0-6-3-k3s-v1-35-10.yaml"))
        self.write("kustomization.yaml", KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8", "hadron-prod-v0-6-3-k3s-v1-35-10"))
        self.assertEqual(self.plan()["lanes"]["review"]["status"], "up-to-date")


class DevBeforeProd(RepoCase):
    def policy(self, dev_enabled=True, soak=3, k3s_minor="after"):
        return kp.Policy(
            {
                "k8s-dev": kp.ClusterPolicy("k8s-dev", dev_enabled, "next"),
                "k8s-prod": kp.ClusterPolicy("k8s-prod", True, k3s_minor, "k8s-dev", soak),
            },
            3,
        )

    def dev_history(self, tag, name, days_ago):
        date = (NOW - datetime.timedelta(days=days_ago)).isoformat()
        return FakeGit([("d1", date, round_files("k8s-dev", tag, name))])

    def prod(self, git, pol):
        result = kp.plan(self.root, pol, Upstream(), git, TODAY, NOW)
        return next(c for c in result["clusters"] if c["cluster"] == "k8s-prod")

    def test_prod_waits_until_dev_soaked(self):
        git = self.dev_history(AUTO_TAG, "hadron-dev-v0-5-2-k3s-v1-35-9", days_ago=1)
        auto = self.prod(git, self.policy())["lanes"]["auto"]
        self.assertEqual(auto["status"], "none")
        self.assertTrue(any("waiting for k8s-dev" in r for r in auto["reasons"]))

    def test_prod_follows_once_dev_soaked(self):
        git = self.dev_history(AUTO_TAG, "hadron-dev-v0-5-2-k3s-v1-35-9", days_ago=5)
        auto = self.prod(git, self.policy())["lanes"]["auto"]
        self.assertEqual(auto["target"], f"quay.io/kairos/hadron:{AUTO_TAG}")

    def test_disabled_dev_does_not_block_prod_but_holds_its_minor(self):
        entry = self.prod(FakeGit(), self.policy(dev_enabled=False))
        self.assertEqual(entry["lanes"]["auto"]["target"], f"quay.io/kairos/hadron:{AUTO_TAG}")
        self.assertIn("k8s-dev is disabled, so k8s-prod does not wait for it", entry["warnings"])
        self.assertEqual(entry["lanes"]["review"]["target"], f"quay.io/kairos/hadron:{REVIEW_TAG}")

    def test_segments_track_how_long_an_image_held(self):
        old = (NOW - datetime.timedelta(days=10)).isoformat()
        new = (NOW - datetime.timedelta(days=2)).isoformat()
        git = FakeGit([
            ("b", new, round_files("k8s-dev", AUTO_TAG, "hadron-dev-v0-5-2-k3s-v1-35-9")),
            ("a", old, round_files("k8s-dev", CURRENT_TAG, "hadron-dev-v0-5-1-k3s-v1-35-8")),
        ])
        history = ku.rounds_in_history(git, self.root, os.path.join(self.root, "clusters", "k8s-dev", "upgrades"))
        segs = kp.segments(history)
        self.assertEqual([s.image.tag for s in segs], [CURRENT_TAG, AUTO_TAG])
        self.assertEqual(segs[0].lasted(NOW), datetime.timedelta(days=8))
        self.assertIsNone(segs[1].end)


class Bootstrap(RepoCase):
    """After the round was removed (ADR 0014), git history says what runs."""

    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.upgrades, "hadron-prod-v0-5-1-k3s-v1-35-8.yaml"))
        self.write("kustomization.yaml", "resources:\n  - namespace.yaml\n")
        self.git = FakeGit([
            ("removed", "2026-11-28T10:49:00+00:00", {"clusters/k8s-prod/upgrades/kustomization.yaml": "resources:\n  - namespace.yaml\n"}),
            ("added", "2026-09-14T23:00:00+00:00", round_files("k8s-prod", CURRENT_TAG, "hadron-prod-v0-5-1-k3s-v1-35-8")),
        ])

    def test_current_round_from_history(self):
        round_ = ku.current_round(self.root, self.upgrades, self.git)
        self.assertEqual((round_.image.tag, round_.listed, round_.source), (CURRENT_TAG, False, "git added"))

    def test_apply_adds_the_round(self):
        out, err = io.StringIO(), io.StringIO()
        policy_path = os.path.join(self.root, "policy.json")
        with open(policy_path, "w", encoding="utf-8") as handle:
            json.dump({"min_release_age_days": 3, "clusters": {"k8s-prod": {"k3s_minor": "hold"}}}, handle)
        notes = os.path.join(self.root, "body.md")
        code = kp.main(
            ["--root", self.root, "--policy", policy_path, "--cluster", "k8s-prod", "--lane", "auto", "--apply", "--notes", notes],
            fetch=Upstream(), git=self.git, today=TODAY, now=NOW, out=out, err=err,
        )
        self.assertEqual((code, err.getvalue()), (0, ""))
        self.assertEqual(self.files(), ["hadron-v0-5-2-amd64-kairos-v4-3-2-k3s-v1-35-9-k3s1.yaml", "kustomization.yaml", "namespace.yaml"])
        self.assertIn("  - hadron-v0-5-2-amd64-kairos-v4-3-2-k3s-v1-35-9-k3s1.yaml", self.read("kustomization.yaml"))
        self.assertIn(AUTO_TAG, self.read("hadron-v0-5-2-amd64-kairos-v4-3-2-k3s-v1-35-9-k3s1.yaml"))
        result = json.loads(out.getvalue())
        self.assertEqual(result["clusters"][0]["lanes"]["auto"]["name"], "hadron-v0-5-2-amd64-kairos-v4-3-2-k3s-v1-35-9-k3s1")
        with open(notes, encoding="utf-8") as handle:
            self.assertTrue(handle.read().startswith("Lane: auto"))

    def test_nothing_in_history_either(self):
        with self.assertRaisesRegex(ku.RepoStateError, "git history has none"):
            ku.current_round(self.root, self.upgrades, FakeGit())


class PolicyFile(RepoCase):
    def load(self, data):
        path = os.path.join(self.root, "p.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return kp.load_policy(path)

    def test_valid(self):
        loaded = self.load({"min_release_age_days": 3, "clusters": {
            "k8s-dev": {"enabled": False, "k3s_minor": "next"},
            "k8s-prod": {"k3s_minor": "after", "after": "k8s-dev", "soak_days": 3}}})
        self.assertEqual(loaded.clusters["k8s-prod"].after, "k8s-dev")
        self.assertTrue(loaded.clusters["k8s-prod"].enabled)
        self.assertEqual((loaded.unattended, loaded.min_round_gap_hours, loaded.block_label),
                         (False, 24, "kairos-upgrade-blocked"))

    def test_unattended_keys(self):
        loaded = self.load({"unattended": True, "min_round_gap_hours": 6, "block_label": "stop",
                            "clusters": {"c": {}}})
        self.assertEqual((loaded.unattended, loaded.min_round_gap_hours, loaded.block_label), (True, 6, "stop"))

    def test_refusals(self):
        bad = {
            "no clusters": {"clusters": {}},
            "unknown key": {"clusters": {"c": {"k3s": "next"}}},
            "bad minor policy": {"clusters": {"c": {"k3s_minor": "latest"}}},
            "after unknown": {"clusters": {"c": {"after": "x"}}},
            "after needs upstream": {"clusters": {"c": {"k3s_minor": "after"}}},
            "negative age": {"min_release_age_days": -1, "clusters": {"c": {}}},
            "unattended not bool": {"unattended": "yes", "clusters": {"c": {}}},
            "negative gap": {"min_round_gap_hours": -1, "clusters": {"c": {}}},
            "gap not int": {"min_round_gap_hours": 1.5, "clusters": {"c": {}}},
            "gap bool": {"min_round_gap_hours": True, "clusters": {"c": {}}},
            "empty block label": {"block_label": " ", "clusters": {"c": {}}},
            "block label not string": {"block_label": 3, "clusters": {"c": {}}},
        }
        for label, data in bad.items():
            with self.subTest(label), self.assertRaises(ku.RepoStateError):
                self.load(data)

    def test_repo_policy_file_is_valid(self):
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        policy = kp.load_policy(os.path.join(here, kp.POLICY_PATH))
        self.assertTrue(policy.unattended)


if __name__ == "__main__":
    unittest.main()
