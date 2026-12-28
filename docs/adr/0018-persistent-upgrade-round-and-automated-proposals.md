# 0018 — A persistent upgrade round, and automated proposals for the next one

- Status: Accepted
- Date: 2026-11-28

## Context

ADR 0014 made an OS upgrade one reviewed `NodeOpUpgrade` per cluster and ended
every round with a pull request that removes the manifest. That model has a
gap: once the manifest is gone, nothing upgrades a node that joins later. A
node replaced after the round, or reinstalled from an ISO that is older than
the cluster, comes up on the old version and stays there until the next round.
The September round (Hadron v0.5.1, k3s v1.35.8) was closed that way in
PR #45.

The operator makes the removal unnecessary. Read against kairos-operator
v0.4.0, the same mechanism ADR 0016 relies on for a cluster-wide `NodeOp`:

- `Reconcile` returns `RequeueAfter: time.Minute * 5` in every phase
  (`internal/controller/nodeop_controller.go`), so a finished object is
  reconciled again every five minutes.
- Each reconcile re-lists the current nodes and starts any matching node that
  has no entry in `status.nodeStatuses`. A new node has none.
- The `NodeOpUpgrade` preflight compares the target Kairos version with the
  node's `/etc/kairos-release`. A node already at the target is marked
  `Completed` with no cordon, no drain and no reboot.

A round that stays in place therefore upgrades new and replaced nodes by
itself, and costs nothing on nodes that are already current.

There is also a wish to stop assembling rounds by hand. Finding the right
release, mapping it to a Hadron image, verifying the image on Quay and
writing the header is mechanical, and `kairos_upgrade.py` already does it for
one step.

## Decision

### The round stays, the next round replaces it

Each cluster keeps exactly one `NodeOpUpgrade` listed under
`clusters/<cluster>/upgrades/`, permanently. The next round is one pull
request that adds the new file, deletes the old one and swaps the entry in
`kustomization.yaml`. The new file and object carry the target version in
their name, as before: a reused name is a spec update, whose behaviour
upstream declares undefined.

This supersedes one sentence of ADR 0014, "The round ends with a pull request
that removes the manifest". Everything else in 0014 stands: one object, one
node at a time, `stopOnFailure`, the header checklist, the `kairos-configs`
pairing and the guard in CI.

When no round is listed, `kairos_upgrade.py` takes the newest round from git
history as the starting point and adds the next one. That happens once, after
PR #45 removed the last round.

### Round names

A round is named after its image, in the order of the image tag with dots as
dashes: `hadron-<hadron>-<arch>-kairos-<kairos>-k3s-<k3s>-<build>`, for
example `hadron-v0-6-3-amd64-kairos-v4-8-0-k3s-v1-36-6-k3s1`.

The Kairos version is part of the name because a Kairos-only release reuses
the Hadron and k3s versions: v4.8.0 shipped the same Hadron v0.6.3 and k3s
v1.36.6 as v4.7.0, and a name built from those two alone would have been
reused. The image variant, the model and the cluster are left out. They are
constant per cluster, the directory already names the cluster, and a label
value is limited to 63 characters: the kairos-operator puts the round name in
the `kairos.io/nodeop` label of its Job. The architecture stays, because a
future arm64 node needs a round of its own. The tool therefore writes the
`standard`/`generic` names only and refuses any other image flavour.

The new manifest also pins `kubernetes.io/arch: <arch>` in
`spec.nodeSelector.matchLabels`, so a round only touches nodes the image
boots on. The tool adds the label when it is missing and refuses a different
arch already in the manifest.

Names of the older form, `<stem>-vX-Y-Z-k3s-vX-Y-Z`, stay readable. The next
proposal replaces the round and renames it to the new scheme.

### The planner and its two lanes

`.github/scripts/kairos_upgrade_plan.py` reads `.github/kairos-upgrade.json`
and proposes the next round per cluster, in two lanes from one run:

- **auto**: the newest release where k3s and Hadron stay on their current
  minor, Kairos keeps its major, and no Kairos release in the range carries
  Breaking, Important, Upgrade or Deprecation notes.
- **review**: the newest release within policy. The OS moves first on the
  current k3s minor; the next k3s minor is a later round. One risky step at a
  time.

Kairos is judged by its release notes, not by semver. Its version numbers say
little about what changes underneath: Kairos v4.4.0, v4.5.0, v4.5.2 and v4.7.0
all ship Hadron v0.6.3; k3s patches arrive only with Kairos minor releases; and
Kairos makes no patch releases on older minors, so there is no "patch only"
track to stay on. What matters is whether the maintainers flagged the release
as needing attention, and the notes are where they say so.

The policy file sets, per cluster, `enabled`, `k3s_minor` (`hold`, `next` or
`after`) and `after`, plus `soak_days`, and globally `min_release_age_days`.

- Prod waits until the round on dev, as merged to main, has held the same
  Kairos and Hadron versions (and k3s minor, if it changes) for `soak_days`.
  If the `after` cluster is disabled, prod does not wait but holds its k3s
  minor.
- A release must be at least `min_release_age_days` old, measured by the Quay
  push date of the image.
- A cluster whose planning fails is reported in the job summary and fails the
  run, but does not stop the pull requests for the other clusters.
- `k8s-dev` currently carries a placeholder round, because no dev cluster
  exists. It gives the dev review lane and the prod soak gate state to work from.

### Automation comes in phases

1. The planner and generation (this change).
2. A scheduled and manually dispatchable workflow, daily for the auto lane and
   weekly for both, in dry-run mode: it writes a job summary and nothing else.
3. A GitHub App that opens the pull requests for the review lane.
   Scheduled runs stay dry-run until phase 4; PR branches are
   `kairos-upgrade/<cluster>/<lane>` and are rewritten on each run.
4. Auto-merge of the auto lane, once `render` and `nodeop-guard` are required
   checks, and only if a minimum gap has passed since the cluster's last round
   merged and no open issue is labelled `kairos-upgrade-blocked`. Monitoring
   opens that issue when a node fails.

   Implemented. After the workflow opens or updates an auto-lane pull request
   it enables auto-merge only if `unattended` is true, the cluster's round file
   on `main` is at least `min_round_gap_hours` old, and no open issue or pull
   request carries the `kairos-upgrade-blocked` label; otherwise it holds, and
   turns auto-merge off if it was on. Scheduled runs are real runs while
   `unattended` is true, and setting it to false in `.github/kairos-upgrade.json`
   is the off switch. Review pull requests are never auto-merged.

GitHub cannot see the cluster, so it cannot tell whether the previous round
finished; the time gap and the blocking issue stand in for that. A
self-hosted runner inside the cluster could later replace the time gate with a
real check.

Before phase 4, the image pull needs attention. The preflight pod has a
120-second deadline that covers pulling and unpacking the image. A manual round
is preceded by pre-pulling the image on every node (the runbook); an unattended
one is not. Pull time must be measured, or a pre-pull added, before the auto
lane merges without a person.

## Consequences

- After a failure, `stopOnFailure: true` stops all new work, including new
  nodes, until a new round with a new name replaces the failed one. A node
  that joins during that time stays on the old version.
- A replacement node that reuses an old node name is skipped, because
  `status.nodeStatuses` keeps every name ever seen. Give replacement nodes new
  names, or start a new round.
- The round file must never be replaced while a round is running. Merging
  prunes the in-flight object, and the controller does not uncordon on
  deletion, so the node stays cordoned. The rule in the runbook applies to
  every round, now including the automated ones. From kairos-operator v0.5.0
  (2026-12-28 note): the controller does uncordon on deletion for a node that
  is still draining.
- The paired `kairos-configs` change to `scripts/build-iso.sh` stays useful:
  a node installed from a current ISO boots current and needs no extra
  reboot from the round.
- The header checklist in generated manifests still applies to review-lane
  rounds. A person reads it before merging; only the auto lane may skip that,
  and only in phase 4.
- `status.nodeStatuses` grows with every node ever seen and never shrinks on
  its own. At this cluster size that is harmless, but it is a history, not the
  current membership.
