# 0025 — Pod Security: restricted by default

- Status: Accepted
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
- A namespace that needs more says so with a label. Only a namespace that
  needs more and cannot be labelled from git is exempted in the
  `AdmissionConfiguration` instead: `kube-system`, owned by k3s, and
  `operator-system`, whose Namespace object comes from upstream (ADR 0012)
  while its node labeler mounts host paths.
- `kairos-system` stays `privileged`: NodeOps and node upgrades run there. So
  does `ceph-csi-operator-system`, where the RBD node plugin runs with host
  access; its label is set by patching the wrapped upstream manifest. These
  labels are load-bearing.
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
  default is a new NodeOp round.
- Deleting the NodeOp reverts nothing. `/etc/rancher` persists on Kairos, so a
  revert removes the `/oem` file and both files it wrote, then reboots.
- Until the reboot round reaches a server, including a newly joined one, its
  API server still applies the built-in default.
- A chart update that drops a `securityContext` does not fail the sync:
  Argo CD gets a warning, the controller cannot create the pods
  (`FailedCreate`), and the application turns Degraded. The old pods keep
  running until they are replaced.
- Answers ADR 0012's open question on `operator-system`.

## Update 2026-12-20

Namespaces owned in git now also carry the `restricted` labels explicitly. The
applications that create their namespace set them through
`managedNamespaceMetadata`, the wrapped CloudNativePG manifest gets a patch on
its Namespace, and the `cluster-baseline` application labels `default`,
`kube-node-lease` and `kube-public` without ever deleting them. Scanners read
only labels and cannot see the `AdmissionConfiguration`, and a server that
joins before its reboot round would otherwise apply the built-in default.
Namespaces that need more keep their `privileged` label or their exemption
unchanged.
