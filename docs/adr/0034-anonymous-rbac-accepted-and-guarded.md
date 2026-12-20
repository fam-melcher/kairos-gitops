# 0034 — Anonymous RBAC: one accepted binding, guarded by admission

- Status: Accepted
- Date: 2026-12-20

## Context

Kubescape control C-0262 (High) flags every RBAC binding that names an
anonymous user or group, whatever role it grants. The cluster has exactly one:
the Kubernetes default ClusterRoleBinding `system:public-info-viewer`, which
binds the ClusterRole of the same name to `system:authenticated` and
`system:unauthenticated`. The role allows `get` on `/healthz`, `/livez`,
`/readyz`, `/version` and `/version/` only, so it exposes version and health
and nothing else. The API server is reachable from the LAN only.

## Decision

- Accept this one binding with a narrow Kubescape exception: one control
  (C-0262), one named object.
- Guard what the exception hides with two `ValidatingAdmissionPolicy` objects,
  `restrict-anonymous-rbac-bindings` and `restrict-anonymous-rbac-role`, in the
  `cluster-admission-policy` app (ADR 0031; split so each kind type-checks):
  - No other ClusterRoleBinding or RoleBinding may name `system:anonymous` or
    `system:unauthenticated`.
  - The accepted binding must keep its role and its two groups.
  - The ClusterRole `system:public-info-viewer` cannot grow beyond `get` on
    the five URLs.
  - Requests from the API server itself (`system:apiserver`) are exempt: it
    reconciles these default objects at startup and must never be blocked.
- Rollout as in ADR 0031: the binding starts with `validationActions: [Warn,
  Audit]` and switches to `[Deny]` after the checks in
  `docs/runbooks/kubescape-scan.md` pass and a k3s restart shows no warning.

## Consequences

- Removing the binding was rejected: health checks or tools may read
  `/healthz` or `/version` anonymously, and the API server restores it at
  startup anyway.
- The exception file cannot see a new anonymous binding. The admission policy
  and the runbook checks do.
- The policy checks requests, not stored objects. Objects created before it
  existed are covered by the runbook checks only.
