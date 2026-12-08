# 0025 — Pod Security: restricted by default

- Status: Proposed
- Date: 2026-12-08

## Context

Pod Security Admission checks each pod when it is created against a level
chosen by the namespace label `pod-security.kubernetes.io/enforce`. Without a
label, the cluster default applies, and Kubernetes' built-in default is
`privileged`. Only workloads that need root or host access should get it.

## Decision

- The cluster default is `restricted` for `enforce`, `audit` and `warn`. It is
  set by an `AdmissionConfiguration` shipped as the persistent NodeOp
  `k3s-pod-security` (ADR 0016), like the OIDC configuration. k3s reads it at
  start, so it rolls out as a reboot round.
- A namespace that needs more says so with a label. Namespaces whose Namespace
  object comes from upstream, and so cannot be labelled from git (ADR 0012),
  are exempted in the `AdmissionConfiguration` instead.
- `kairos-system` stays `privileged`: NodeOps and node upgrades run there. Its
  label is load-bearing.
- When an upstream chart's defaults fail `restricted` but the workload needs
  neither root nor host access, our values set the `securityContext` to meet
  `restricted`. The namespace is not loosened to fit the chart.
- Only where the chart offers no setting for this does a namespace stay at
  `baseline`, with `audit` and `warn` at `restricted`, so the gap stays visible.
- Labels are merged before the NodeOp, so no pod recreated during its drain is
  rejected.

## Consequences

- New namespaces are `restricted` without anyone labelling them.
- Loosening one namespace is a label change; changing an exemption or the
  default is a new NodeOp round. Deleting the NodeOp does not revert the file
  on the nodes.
- A chart update that drops or changes a `securityContext` is rejected at pod
  creation and shows up as a failed sync, not as a silently weaker pod.
- Answers ADR 0012's open question on `operator-system`.
