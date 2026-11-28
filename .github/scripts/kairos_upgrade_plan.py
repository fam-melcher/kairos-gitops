#!/usr/bin/env python3
"""Plan the next Kairos OS upgrade round for every cluster, in two lanes (ADR 0018).

Built on kairos_upgrade.py, which reads the round, maps a Kairos release to
the Hadron image it ships and verifies the exact tag on Quay. This adds what
an unattended run needs:

- Two lanes from one set of upstream data, so a daily and a weekly run can
  never propose different versions for the same thing:
  - auto: the newest release whose change from the current round is
    auto-class (see classify);
  - review: the newest release within policy, for a human.
- Per-cluster policy from .github/kairos-upgrade.json: which clusters are
  enabled, how far k3s may move, and which cluster must have run a version
  for how long first ("after", "soak_days").
- A minimum release age, from the image's push date on Quay.

Read-only by default: prints the plan as JSON. With --apply it writes one
lane's change for one cluster to the working tree, which is all the workflow
needs to commit it. Nothing here talks to a cluster.
"""

import argparse
import dataclasses
import datetime
import json
import os
import sys

import kairos_release_notes
import kairos_upgrade as ku

POLICY_PATH = ".github/kairos-upgrade.json"
K3S_MINOR_POLICIES = ("hold", "next", "after")


# --- policy -----------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ClusterPolicy:
    name: str
    enabled: bool
    k3s_minor: str
    after: str = None
    soak_days: int = 0


@dataclasses.dataclass(frozen=True)
class Policy:
    clusters: dict
    min_release_age_days: int
    unattended: bool = False
    min_round_gap_hours: int = 24
    block_label: str = "kairos-upgrade-blocked"


def load_policy(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as error:
        raise ku.RepoStateError(f"{path}: {error.strerror}") from error
    except ValueError as error:
        raise ku.RepoStateError(f"{path}: not JSON ({error})") from error

    def fail(message):
        raise ku.RepoStateError(f"{path}: {message}")

    if not isinstance(data, dict) or not isinstance(data.get("clusters"), dict) or not data["clusters"]:
        fail("expected a non-empty clusters object")
    age = data.get("min_release_age_days", 0)
    if not isinstance(age, int) or age < 0:
        fail("min_release_age_days must be a non-negative integer")
    unattended = data.get("unattended", False)
    if not isinstance(unattended, bool):
        fail("unattended must be true or false")
    gap = data.get("min_round_gap_hours", 24)
    if isinstance(gap, bool) or not isinstance(gap, int) or gap < 0:
        fail("min_round_gap_hours must be a non-negative integer")
    block_label = data.get("block_label", "kairos-upgrade-blocked")
    if not isinstance(block_label, str) or not block_label.strip():
        fail("block_label must be a non-empty string")
    clusters = {}
    for name, entry in data["clusters"].items():
        if not isinstance(entry, dict):
            fail(f"clusters.{name} must be an object")
        unknown = set(entry) - {"enabled", "k3s_minor", "after", "soak_days"}
        if unknown:
            fail(f"clusters.{name}: unknown keys {sorted(unknown)}")
        enabled = entry.get("enabled", True)
        k3s_minor = entry.get("k3s_minor", "hold")
        after = entry.get("after")
        soak = entry.get("soak_days", 0)
        if not isinstance(enabled, bool):
            fail(f"clusters.{name}.enabled must be true or false")
        if k3s_minor not in K3S_MINOR_POLICIES:
            fail(f"clusters.{name}.k3s_minor must be one of {', '.join(K3S_MINOR_POLICIES)}")
        if after is not None and after not in data["clusters"]:
            fail(f"clusters.{name}.after names {after!r}, which is not in clusters")
        if after == name:
            fail(f"clusters.{name}.after names itself")
        if k3s_minor == "after" and after is None:
            fail(f"clusters.{name}: k3s_minor 'after' needs an 'after' cluster")
        if not isinstance(soak, int) or soak < 0:
            fail(f"clusters.{name}.soak_days must be a non-negative integer")
        clusters[name] = ClusterPolicy(name, enabled, k3s_minor, after, soak)
    return Policy(clusters, age, unattended, gap, block_label)


# --- classification ---------------------------------------------------------


def major_minor(version):
    return version_tuple(version)[:2]


def version_tuple(version):
    return ku.version_key(version)


def classify(current, target, releases):
    """("auto" | "review", blocking reasons, other reasons) for moving the
    round from `current` to `target`.

    Auto-class: k3s and Hadron stay on their minor, Kairos keeps its major
    and no Kairos release in between has a breaking, important, upgrade or
    deprecation section. Kairos is judged by its notes, not by semver: it is
    the carrier of every k3s patch and makes no patch releases of its own.
    """
    blocking, info = [], []

    if ku.minor_of(current.k3s) != ku.minor_of(target.k3s):
        blocking.append(f"k3s minor {ku.minor_of(current.k3s)} -> {ku.minor_of(target.k3s)}")
    elif (current.k3s, current.build) != (target.k3s, target.build):
        info.append(f"k3s patch {current.k3s}+{current.build} -> {target.k3s}+{target.build}")

    if major_minor(current.hadron) != major_minor(target.hadron):
        blocking.append(f"{target.flavor.capitalize()} minor {current.hadron} -> {target.hadron}")
    elif current.hadron != target.hadron:
        info.append(f"{target.flavor.capitalize()} patch {current.hadron} -> {target.hadron}")

    if version_tuple(current.kairos)[0] != version_tuple(target.kairos)[0]:
        blocking.append(f"Kairos major {current.kairos} -> {target.kairos}")
    if current.kairos != target.kairos:
        known = {r["tag_name"] for r in releases}
        if current.kairos not in known and not any(
            version_tuple(r["tag_name"]) < version_tuple(current.kairos) for r in releases
        ):
            blocking.append(f"Kairos releases between {current.kairos} and the oldest one read are unknown")
        in_range = sorted(
            (
                r
                for r in releases
                if version_tuple(current.kairos) < version_tuple(r["tag_name"]) <= version_tuple(target.kairos)
            ),
            key=lambda r: version_tuple(r["tag_name"]),
        )
        flagged = False
        for release in in_range:
            headings = kairos_release_notes.blocking_sections(release.get("body"))
            if headings:
                flagged = True
                blocking.append(f"Kairos {release['tag_name']}: {', '.join(headings)}")
        if not flagged:
            info.append(
                f"Kairos {current.kairos} -> {target.kairos}: no breaking, important, upgrade "
                "or deprecation notes"
            )

    return ("review" if blocking else "auto"), blocking, info


def target_image(current, release, build):
    return dataclasses.replace(
        current, hadron=build.hadron, kairos=release["tag_name"], k3s=build.k3s, build=build.build
    )


# --- dev before prod --------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Segment:
    """One image an upstream cluster's round held on main, and for how long."""

    image: object
    start: datetime.datetime
    end: datetime.datetime = None

    def lasted(self, now):
        return (self.end or now) - self.start


def segments(history):
    """Turn rounds_in_history (newest first) into contiguous Segments."""
    result = []
    for round_, _, date in reversed(history):
        when = datetime.datetime.fromisoformat(date)
        if result and result[-1].image.reference == round_.image.reference:
            continue
        if result:
            result[-1] = dataclasses.replace(result[-1], end=when)
        result.append(Segment(round_.image, when))
    return result


def soak_gate(target, current, upstream_segments, upstream, days, now):
    """None when `upstream` has soaked what `target` changes, else why not."""
    soaked = [s for s in upstream_segments if s.lasted(now) >= datetime.timedelta(days=days)]
    if not any(s.image.kairos == target.kairos and s.image.hadron == target.hadron for s in soaked):
        return f"waiting for {upstream} to run Kairos {target.kairos} / {target.flavor} {target.hadron} for {days} days"
    if ku.minor_of(target.k3s) != ku.minor_of(current.k3s) and not any(
        ku.minor_of(s.image.k3s) == ku.minor_of(target.k3s) for s in soaked
    ):
        return f"waiting for {upstream} to run k3s {ku.minor_of(target.k3s)} for {days} days"
    return None


# --- the plan ---------------------------------------------------------------


def lane_update(verified, release, current, releases, extra=()):
    _, blocking, info = classify(current, verified.image, releases)
    return {
        "status": "update",
        "target": verified.image.reference,
        "name": None,
        "digest": verified.digest,
        "pushed": verified.pushed,
        "release": release["tag_name"],
        "release_url": release.get("html_url")
        or f"https://github.com/{ku.KAIROS_REPO}/releases/tag/{release['tag_name']}",
        "reasons": blocking + info + list(extra),
    }


def too_young(verified, policy, today):
    if not verified.pushed:
        return "Quay reports no push date, so the release age is unknown"
    age = (today - datetime.date.fromisoformat(verified.pushed)).days
    if age < policy.min_release_age_days:
        return f"{verified.image.reference} is {age} days old, below the {policy.min_release_age_days}-day minimum"
    return None


def plan_cluster(cluster, policy, releases, fetch, git, root, today, now, upstream=None):
    """The plan for one cluster. `upstream` is (name, Segments) of the cluster
    it must wait for, or None."""
    upgrades_dir = os.path.join(root, "clusters", cluster.name, "upgrades")
    round_ = ku.current_round(root, upgrades_dir, git)
    current = round_.image
    newest_first = [r for r in reversed(releases) if version_tuple(r["tag_name"]) >= version_tuple(current.kairos)]
    result = {
        "cluster": cluster.name,
        "current": current.reference,
        "listed": round_.listed,
        "source": round_.source,
        "warnings": [],
        "lanes": {},
    }

    def gate(target):
        if upstream is None:
            return None
        name, upstream_segments = upstream
        return soak_gate(target, current, upstream_segments, name, cluster.soak_days, now)

    # auto: walk back from the newest release to the newest one that qualifies.
    auto, notes = None, []
    for release in newest_first:
        try:
            build = ku.build_for(release, current, hold_minor=True)
        except ku.UpstreamError as error:
            notes.append(str(error))
            continue
        target = target_image(current, release, build)
        if target.sort_key() <= current.sort_key():
            break
        lane, blocking, _ = classify(current, target, releases)
        if lane != "auto":
            notes.append(f"{target.tag}: review only ({'; '.join(blocking)})")
            continue
        waiting = gate(target)
        if waiting:
            notes.append(f"{target.tag}: {waiting}")
            continue
        try:
            verified = ku.verify_on_quay(fetch, current, release["tag_name"], build)
        except ku.ImageUnavailable as error:
            notes.append(str(error))
            continue
        young = too_young(verified, policy, today)
        if young:
            notes.append(young)
            continue
        auto = lane_update(verified, release, current, releases)
        break
    result["lanes"]["auto"] = auto or {"status": "none", "reasons": notes or ["nothing newer qualifies"]}

    # review: the newest release within the k3s policy.
    # k3s may move a minor when policy says "next", or "after" and the upstream
    # cluster is enabled (the soak gate then decides). Upstream disabled: hold.
    minor_allowed = cluster.k3s_minor == "next" or (cluster.k3s_minor == "after" and upstream is not None)
    result["lanes"]["review"] = plan_review(
        cluster, current, releases, fetch, today, policy, gate, auto, minor_allowed
    )
    return result


def plan_review(cluster, current, releases, fetch, today, policy, gate, auto, minor_allowed):
    """The newest release within policy, one risky step at a time: first the
    newest OS on the current k3s minor; only once the cluster runs that, the
    next k3s minor. A Kubernetes minor upgrade is never bundled with an OS
    change that needs review of its own."""
    release = releases[-1]
    steps = [("hold", True)]
    if minor_allowed:
        steps.append(("next", False))
    reasons = []
    for step, hold in steps:
        try:
            build = ku.build_for(release, current, hold_minor=hold)
        except ku.UpstreamError as error:
            reasons.append(str(error))
            continue
        target = target_image(current, release, build)
        if target.sort_key() <= current.sort_key():
            continue
        if auto and auto["target"] == target.reference:
            return {"status": "same-as-auto", "reasons": []}
        if step == "next" and target.k3s == current.k3s:
            continue
        waiting = gate(target)
        if waiting:
            return {"status": "waiting", "reasons": [f"{target.tag}: {waiting}"]}
        verified = ku.verify_on_quay(fetch, current, release["tag_name"], build)
        young = too_young(verified, policy, today)
        if young:
            return {"status": "waiting", "reasons": [young]}
        extra = []
        if step == "hold" and not minor_allowed and cluster.k3s_minor == "after":
            extra.append(f"k3s minor held: {cluster.after} is disabled, so nothing has run the next one")
        return lane_update(verified, release, current, releases, extra)
    if not minor_allowed and cluster.k3s_minor != "hold":
        reasons.append(f"k3s minor held for {cluster.name}: {cluster.after or 'policy'} has to run it first")
    return {"status": "up-to-date", "reasons": reasons}


def plan(root, policy, fetch, git, today, now, only=None):
    releases = ku.stable_releases(fetch)
    clusters = []
    for name, cluster in policy.clusters.items():
        if only and name != only:
            continue
        if not cluster.enabled:
            clusters.append({"cluster": name, "enabled": False})
            continue
        upstream, warnings = None, []
        if cluster.after:
            upstream_policy = policy.clusters[cluster.after]
            if upstream_policy.enabled:
                upstream_dir = os.path.join(root, "clusters", cluster.after, "upgrades")
                history = ku.rounds_in_history(git, root, upstream_dir)
                upstream = (cluster.after, segments(history))
            else:
                warnings.append(f"{cluster.after} is disabled, so {name} does not wait for it")
        try:
            entry = plan_cluster(cluster, policy, releases, fetch, git, root, today, now, upstream)
        except ku.Failure as failure:
            entry = {"cluster": name, "error": str(failure), "exit_code": failure.exit_code}
        entry["enabled"] = True
        entry.setdefault("warnings", []).extend(warnings)
        clusters.append(entry)
    return {"clusters": clusters}


# --- applying one lane ------------------------------------------------------


def apply_lane(root, entry, lane, fetch, git, releases, notes_path=None):
    """Write the lane's change for one planned cluster; return the new name."""
    planned = entry["lanes"][lane]
    if planned["status"] != "update":
        raise ku.RepoStateError(f"{entry['cluster']} has no {lane} update ({planned['status']})")
    upgrades_dir = os.path.join(root, "clusters", entry["cluster"], "upgrades")
    round_ = ku.current_round(root, upgrades_dir, git)
    image = ku.Image.parse(planned["target"])
    verified = ku.Verified(image=image, digest=planned["digest"], pushed=planned["pushed"])
    change = ku.plan_change(round_, verified, planned["release_url"])
    if change is None:
        raise ku.RepoStateError(f"{entry['cluster']} already targets {planned['target']}")
    ku.apply_change(change)
    if notes_path:
        body = kairos_release_notes.release_notes(fetch, releases, round_.image, image, ku.ApiError)
        reasons = "\n".join(f"- {reason}" for reason in planned["reasons"])
        lane_text = (
            "auto: every change is patch-level and no Kairos release in range has breaking notes"
            if lane == "auto"
            else "review: needs a human"
        )
        with open(notes_path, "w", encoding="utf-8") as handle:
            handle.write(f"Lane: {lane_text}\n\n{reasons}\n\n{body}")
    return os.path.splitext(os.path.basename(change.new_path))[0]


# --- command line -----------------------------------------------------------


def main(argv=None, fetch=ku.fetch_json, git=None, today=None, now=None, out=sys.stdout, err=sys.stderr):
    parser = argparse.ArgumentParser(description="Plan Kairos OS upgrade rounds for every cluster (ADR 0018).")
    parser.add_argument("--cluster", help="plan only this cluster (required with --apply)")
    parser.add_argument("--lane", choices=("auto", "review"), help="with --apply: which lane's change to write")
    parser.add_argument("--apply", action="store_true", help="write one lane's change to the working tree")
    parser.add_argument("--notes", metavar="FILE", help="with --apply: write the pull request body to FILE")
    parser.add_argument(
        "--root",
        default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        help="repository root (default: the checkout this script lives in)",
    )
    parser.add_argument("--policy", help=f"policy file (default: <root>/{POLICY_PATH})")
    args = parser.parse_args(argv)
    if args.apply and not (args.cluster and args.lane):
        parser.error("--apply needs --cluster and --lane")

    git = git or ku.Git(args.root)
    today = today or datetime.date.today()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        policy = load_policy(args.policy or os.path.join(args.root, POLICY_PATH))
        if args.cluster and args.cluster not in policy.clusters:
            raise ku.RepoStateError(f"{args.cluster} is not in the policy file")
        result = plan(args.root, policy, fetch, git, today, now, only=args.cluster)
        if args.apply:
            entry = result["clusters"][0]
            if not entry.get("enabled"):
                raise ku.RepoStateError(f"{args.cluster} is disabled in the policy file")
            if "error" in entry:
                raise ku.RepoStateError(entry["error"])
            releases = ku.stable_releases(fetch)
            entry["lanes"][args.lane]["name"] = apply_lane(
                args.root, entry, args.lane, fetch, git, releases, args.notes
            )
    except ku.Failure as failure:
        print(f"error: {failure}", file=err)
        return failure.exit_code
    json.dump(result, out, indent=2)
    out.write("\n")
    codes = [c.get("exit_code", 0) for c in result["clusters"]]
    return max(codes, default=0)


if __name__ == "__main__":
    sys.exit(main())
