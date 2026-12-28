# 0040 — Finished NodeOp Jobs expire after 7 days

- Status: Accepted
- Date: 2026-12-28

## Context

The kairos-operator creates one Job per node for every `NodeOp` and
`NodeOpUpgrade`. Until now these Jobs stayed as long as their NodeOp existed
(kairos#6320), so they piled up: 32 Jobs in prod, each a Kubescape finding
(ADR 0038).

Operator v0.5.1 fixes this. `spec.jobTTLSecondsAfterFinished` on a NodeOp
(kairos-operator#356) sets the Kubernetes TTL on the Job of every node whose
outcome is final. The outcome stays in the NodeOp status after the Job is gone
(kairos-operator#219), so the NodeOp still reads `Completed` or `Failed`. Reboot
Pods are not Jobs and are not covered.

## Decision

Set `jobTTLSecondsAfterFinished: 604800` (7 days) on every NodeOp in
`clusters/*/node-ops/` and on the NodeOpUpgrade round files in
`clusters/*/upgrades/`. 7 days is long enough to read a Job's logs after a
round and short enough that Jobs do not pile up.

- Kubernetes counts the TTL from each Job's completion time. All 29 Jobs of the
  hand-written NodeOps finished more than 7 days ago, so they go at once. The
  statuses stay.
- A NodeOpUpgrade passes the TTL on only when it creates its NodeOp. The
  current round's NodeOp already exists without the TTL, so its 3 Jobs go when
  the next round replaces it. `kairos_upgrade.py`
  copies the previous round file, so the field carries into new rounds.
- A failed node's Job and logs also go after 7 days. The `Failed` status and
  the `KairosNodeOpFailed` alert stay.
- The operator sets the TTL only after a node's outcome is final, never on a
  running Job.
- Logs within the 7 days: `kubectl -n kairos-system logs job/<name>`. There is
  no log store in the cluster, so afterwards the status message is all that is
  left.
- The CI guard ignores this field since PR #213 (see ADR 0013). A TTL change
  starts no node work, so changing the value later is a normal single PR.
- Never delete NodeOp Jobs by hand still holds
  (`docs/runbooks/monitoring.md`). The TTL is how they go.

## Consequences

- Finished Jobs stop accumulating, and their Kubescape findings (ADR 0038)
  shrink to the Jobs of the last 7 days.
- Job logs older than 7 days are lost. The NodeOp status message is the only
  record.
- Reboot Pods stay as long as their NodeOp (18 today). Covering them needs an
  upstream change.

## Validation

- Each NodeOp and NodeOpUpgrade stores `spec.jobTTLSecondsAfterFinished` of
  604800.
- Within one reconcile the 29 old Jobs are gone, and all NodeOps are still
  `Completed` with unchanged per-node status.
- No new Job, preflight Pod or reboot Pod appears, and `KairosNodeOpFailed`
  does not fire.
