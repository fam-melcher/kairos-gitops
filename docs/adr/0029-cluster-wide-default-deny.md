# 0029 — Cluster-wide default deny with Cilium

- Status: Accepted
- Date: 2026-12-09

## Context

ADR 0028 moved the cluster to Cilium, which has a cluster-scoped policy kind.
Today every pod can talk to every other pod and to the outside. The few
Kubernetes NetworkPolicies we have only narrow a few namespaces.

Turning on default deny in one step would drop whatever flow we forgot, and
we do not know the full flow map yet. Cilium can run policies in audit mode:
a flow that a policy would drop is allowed and reported as verdict `AUDIT`.

## Decision

- A `CiliumClusterwideNetworkPolicy` named `default-deny` selects every pod
  endpoint and puts it into default deny for ingress and egress. It allows
  one thing: egress to kube-dns on port 53, UDP and TCP, at L4 only (audit mode
  covers L3 and L4; there is no DNS-name rule).
- `kube-system`, `kairos-system` and `operator-system` are excluded: the
  Kairos machinery and the cluster's own plumbing. They get their own policies
  later, once their flows are known. Host-network pods (kube-vip, the MetalLB
  speakers, the Ceph CSI node plugin, the Cilium agents) are not Cilium
  endpoints, so an endpoint policy does not reach them. Traffic from the node
  to pods, such as kubelet probes, stays allowed by Cilium.
- A separate Argo CD application, `cluster-network-policy`, owns the policy,
  in its own AppProject that may create this one cluster-scoped kind and
  nothing else (ADR 0013). It has no automated sync: it is synced by hand,
  only after every agent runs in audit mode.
- Cilium runs with `policyAuditMode: true` first. Audit mode is a setting of
  the whole agent, not of a single policy: while it is on, every policy only
  logs, including the existing NetworkPolicies. We accept that for a limited
  observation period; the namespaces they cover are less protected until it
  ends.
- Order: (1) merge audit mode, restart the agents by hand (the chart does not
  restart them on a ConfigMap change) and check that each reports
  `PolicyAuditMode Enabled`; (2) merge the policy and sync its application by
  hand. That is why these are two changes. The policy must never reach a
  cluster whose agents are not in audit mode yet.

## Observation

AUDIT flows are every flow that any policy would drop, not only the ones from
this policy. Two ways to look:

- Persistent: each agent writes its AUDIT verdicts to a file on its node
  through Hubble's static flow export (filter `verdict: AUDIT`, 10 MB times 5
  files). It survives agent restarts. Read it per node with
  `kubectl -n kube-system exec <cilium pod> -c cilium-agent -- tail` or `grep`
  on the file.
- Live: `hubble observe --verdict AUDIT`, or the Hubble UI.

For each namespace we write allow policies from what we see.

## Exit criteria

- Every namespace has the allow policies its flows need.
- No unexpected AUDIT entries in the export file of any node for several days.

Switching enforcement on (`policyAuditMode: false`, agent restart) is a
separate change. Until then the policy has no effect on traffic.

## Consequences

- Nothing is blocked while audit mode is on, so the change is safe to roll out
  and roll back: delete the policy, or the application.
- Existing NetworkPolicies are not enforced during the observation period.
- Every new workload needs an allow policy before enforcement is on, or its
  flows show up as AUDIT and would be dropped afterwards.
