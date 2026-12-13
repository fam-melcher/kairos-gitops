# 0031 — Restrict hostNetwork with a ValidatingAdmissionPolicy

- Status: Accepted
- Date: 2026-12-12

## Context

A pod with `hostNetwork: true` shares the node's network namespace: it can
sniff or impersonate node-local endpoints (the EKS Pod Identity research of
2025 is one example) and bypasses pod network policy.

Pod Security Admission already enforces `restricted` cluster-wide (see
`node-ops/k3s-pod-security-v3.yaml`), which forbids `hostNetwork`. Two gaps
remain:

- `kube-system` is exempt from Pod Security.
- `metallb-system`, `ceph-csi-operator-system`, `ceph-csi-rbd` and
  `kairos-system` are labelled `privileged`.

Six workloads need `hostNetwork` today: Cilium agent, Cilium Envoy, Cilium
operator, kube-vip, the MetalLB speaker and the Ceph RBD node plugin.

## Decision

- A `ValidatingAdmissionPolicy` named `restrict-host-network` checks pod
  `CREATE` and `UPDATE`. `hostNetwork: true` is allowed only when
  `<namespace>/<serviceAccountName>` is one of:
  - `kube-system/cilium`
  - `kube-system/cilium-envoy`
  - `kube-system/cilium-operator`
  - `kube-system/kube-vip`
  - `metallb-system/speaker`
  - `ceph-csi-operator-system/ceph-csi-operator-rbd-nodeplugin-sa`
- It lives in its own Argo CD app and project, `cluster-admission-policy`,
  whose project may only manage ValidatingAdmissionPolicies and their
  bindings (same pattern as ADR 0029).
- Rollout in two steps. First the binding uses `validationActions: [Warn,
  Audit]`: violations show as warnings and in the API server audit log, and
  nothing is blocked. After a quiet observation period the binding switches
  to `[Deny]`.

## Observation

- Server dry run of a `hostNetwork` pod in `default` and `kube-system` shows
  the warning.
- Restarting each of the six workloads shows no warning.
- The audit log (`/var/lib/rancher/k3s/server/logs/audit.log`) has no
  `restrict-host-network` entry for a few days, including a full Argo CD sync.

## Consequences

- The allowlist trusts the service account named in the pod spec. Anyone who
  may create pods in an allowlisted namespace can name that service account.
  The policy stops mistakes and new workloads, not a cluster admin.
- A chart upgrade that renames one of the service accounts is blocked in
  `Deny` mode, and for Cilium or kube-vip that takes the node's network down.
  Before upgrading Cilium, kube-vip, MetalLB or Ceph CSI, compare the
  rendered service account names with the allowlist.
- Running pods are not re-checked.
- `hostPID`, `hostIPC`, privileged containers and added capabilities in the
  exempt and privileged namespaces are not covered yet; the same policy can
  take more validations later.
