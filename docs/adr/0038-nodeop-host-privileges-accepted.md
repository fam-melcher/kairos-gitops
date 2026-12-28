# 0038 — NodeOp host privileges: accepted by label

- Status: Accepted
- Date: 2026-12-22

## Context

Every Job and Pod in the namespace `kairos-system` is created by the
kairos-operator for a `NodeOp` or a `NodeOpUpgrade`, and carries the label
`kairos.io/nodeop=<nodeop name>`. In the latest full scan (2026-12-22) that
is 32 Jobs (NodeOp Jobs and NodeOpUpgrade upgrade Jobs) and 18 Pods (the
operator's reboot Pods, which also carry `kairos.io/reboot=true`).

All of them run privileged, with `hostPID` and the host filesystem mounted.
Eight Kubescape controls fail on them:

| Control | Failing in `kairos-system` |
| --- | --- |
| C-0057 Privileged container | 32 Jobs, 18 Pods |
| C-0038 Host PID/IPC privileges | 18 Pods |
| C-0275 CIS-5.2.3 Minimize admission of containers sharing host PID | 18 Pods |
| C-0048 HostPath mount | 32 Jobs |
| C-0045 Writable hostPath mount | 32 Jobs |
| C-0016 Allow privilege escalation | 32 Jobs, 18 Pods |
| C-0055 Linux hardening | 32 Jobs, 18 Pods |
| C-0210 CIS-5.6.2 seccomp profile docker/default | 32 Jobs, 18 Pods |

These findings are inherent. A NodeOp is a privileged operation on the node
itself: it upgrades the OS, changes node configuration or reboots the host.
That needs the host PID namespace and the host filesystem. The operator
generates the pod specs, and the `NodeOp` spec has no `securityContext`
fields, so we have nothing to harden in our manifests. The namespace is
privileged for this reason (ADR 0016, ADR 0025). NodeOp Jobs are kept on
purpose and never deleted, so every new NodeOp adds more of these findings.

*2026-12-28: amended by ADR 0040.* Finished NodeOp Jobs now expire 7
days after they finish, so the counts above are a snapshot.

## Decision

One exception entry, `nodeop-host-privileges`, disables the eight controls
above for resources that match all of:

- namespace `kairos-system`
- kind `Job` or `Pod`
- label `kairos.io/nodeop` present (any value)

### Why a label and not the whole namespace

The existing entries for C-0211, C-0013 and C-0017 (ADR 0035) except the
whole namespace `kairos-system`, and they stay as they are. For the
host-privilege controls that is too wide. A host-privilege control is the
one most worth seeing on an unrelated workload that is placed in
`kairos-system` later. Matching on the label that the operator sets keeps
that workload reported and excepts only what the operator generates.

### How the match works

Kubescape 4.0.21 treats extra attribute keys in a designator as label
matchers, and the value is an anchored regular expression on the label
value. So `"kairos.io/nodeop": ".+"` means the label exists with a
non-empty value, and `"kind": "Job|Pod"` matches either kind.

### Live test, Kubescape 4.0.21

- Positive: with the designator above and action `disable`, the 50
  `kairos-system` findings of C-0057, C-0038 and C-0048 turned into
  `passed` / `w/exceptions`.
- Negative: the same designator with a label key that does not exist matched
  nothing. The label axis is enforced.
- Other namespaces (`ceph-csi-operator-system`, `kube-system`,
  `node-exporter`, `operator-system`) stayed failed in the same test. They
  are not part of this exception.

### Controls left out on purpose

These also fail on the NodeOp workloads but are not host privileges, and
they are handled separately:

- Service account token controls C-0034, C-0190, C-0261.
- Resource limits C-0004, C-0009, C-0050, C-0268 to C-0271.
- Probes C-0018, C-0056.
- Labels C-0076, C-0077.
- Image signatures C-0236, C-0237, and C-0234.

## Consequences

- About half of every host-privilege High control disappears from the
  report, and the rest of those counts are the real findings from other
  namespaces.
- New NodeOps are covered automatically, because the operator sets the label
  on everything it creates.
- Host-privilege findings of ceph-csi, node-exporter and kube-system stay
  visible.
- If the operator ever stops setting the label, the findings reappear. That
  is the safe direction: the exception fails visible, not hidden.
- The exception only hides what the scanner reports. A NodeOp still runs as
  root on the host, so who may create NodeOps stays a question for RBAC.
