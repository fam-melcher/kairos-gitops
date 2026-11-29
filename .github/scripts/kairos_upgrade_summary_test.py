#!/usr/bin/env python3
"""Tests for kairos_upgrade_summary.py. Offline: the plan and previews are fixtures.

Run: python3 .github/scripts/kairos_upgrade_summary_test.py
"""

import unittest

import kairos_upgrade_summary as ks

CUR = "v0.5.1-standard-amd64-generic-v4.3.0-k3s-v1.35.8-k3s1"
TGT = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.35.10-k3s1"


def update(target):
    return {
        "status": "update",
        "reasons": ["newest in policy"],
        "target": target,
        "digest": "sha256:abc",
        "pushed": "2026-11-01",
        "release": "v4.4.0",
        "release_url": "https://example.test/v4.4.0",
    }


PLAN = {
    "clusters": [
        {
            "cluster": "k8s-prod",
            "current": CUR,
            "listed": True,
            "source": "listed",
            "warnings": ["Image has no digest on Quay"],
            "lanes": {"auto": update("AUTO-TARGET"), "review": update(TGT)},
        },
        {
            "cluster": "k8s-stage",
            "current": CUR,
            "listed": False,
            "source": "history",
            "warnings": [],
            "lanes": {
                "auto": {"status": "waiting", "reasons": ["soak: 1 of 3 days"]},
                "review": {"status": "same-as-auto", "reasons": ["identical"]},
            },
        },
        {"cluster": "k8s-dev", "enabled": False},
        {"cluster": "k8s-bad", "error": "no round found", "exit_code": 3},
    ]
}
PREVIEWS = {
    ("k8s-prod", "review"): {"body": "PR BODY review", "status": "M x", "diff": "+review-diff-line"},
    ("k8s-prod", "auto"): {"body": "PR BODY auto", "status": "M x", "diff": "+auto-diff-line"},
}


class RenderTest(unittest.TestCase):
    def test_both_lanes(self):
        md = ks.render(PLAN, "both", PREVIEWS, "schedule")
        for want in (
            "Trigger: `schedule`",
            "nothing was pushed",
            "Current image: `" + CUR + "` (from the listed manifest)",
            "(from git history)",
            "Warning: Image has no digest on Quay",
            "| review | update | `" + TGT + "` | newest in policy |",
            "| auto | waiting |",
            "same-as-auto",
            "soak: 1 of 3 days",
            "<details><summary>Pull request body</summary>",
            "PR BODY review",
            "+auto-diff-line",
            "k8s-dev",
            "Disabled",
            "**Error** (exit code 3): no round found",
        ):
            self.assertIn(want, md)

    def test_lane_filter(self):
        md = ks.render(PLAN, "review", PREVIEWS)
        self.assertIn("| review | update |", md)
        self.assertNotIn("| auto |", md)
        self.assertNotIn("AUTO-TARGET", md)
        self.assertNotIn("PR BODY auto", md)
        auto = ks.render(PLAN, "auto", PREVIEWS)
        self.assertNotIn("| review |", auto)
        self.assertIn("PR BODY auto", auto)

    def test_missing_and_failed_preview(self):
        md = ks.render(PLAN, "both", {("k8s-prod", "auto"): {"error": "boom"}})
        self.assertIn("**Preview failed:** boom", md)
        self.assertIn("_No preview was produced._", md)

    def test_mixed_plan_renders_healthy_and_errored(self):
        mixed = {"clusters": [
            {"cluster": "k8s-dev", "error": "no round found", "exit_code": 3},
            PLAN["clusters"][0],
        ]}
        md = ks.render(mixed, "review", PREVIEWS, "schedule", exit_code=3)
        self.assertIn("**Error** (exit code 3): no round found", md)
        self.assertIn("## k8s-prod", md)
        self.assertIn("PR BODY review", md)

    def test_fence_outgrows_backticks(self):
        md = ks.render(PLAN, "review", {("k8s-prod", "review"): {"body": "```x```", "status": "", "diff": ""}})
        self.assertIn("````markdown", md)

    def test_exit_code_noted(self):
        self.assertIn("exited with code 3", ks.render(PLAN, "auto", {}, exit_code=3))
        self.assertNotIn("exited with code", ks.render(PLAN, "auto", {}))

    def test_selected_lanes(self):
        self.assertEqual(ks.selected_lanes("both"), ("auto", "review"))
        self.assertEqual(ks.selected_lanes("auto"), ("auto",))


if __name__ == "__main__":
    unittest.main()
