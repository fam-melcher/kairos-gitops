# 0039 — ServiceAccount tokens only where they are used

- Status: Accepted
- Date: 2026-12-22

## Context

Kubescape controls C-0261, C-0034 and C-0190 flag workloads that mount a
ServiceAccount token. 91 workloads are flagged, 50 of them in `kairos-system`.
A token that is mounted but never used is attack surface without a benefit, so
the question for each workload is whether it ever calls the Kubernetes API.

The evidence comes from the k3s API server audit logs on all three servers.
The audit policy logs every ServiceAccount request at Metadata level, except
leases and events, which are level None. The files cover 2026-12-17 to
2026-12-22, about five days, including a full node upgrade round with reboots
on 2026-12-21 and a NodeOp rollout. For each ServiceAccount, the number of
requests seen across the three nodes:

- `kairos-system:default`: 0
- `keycloak:default`: 0
- `kube-system:cilium-envoy`: 0

Every other flagged workload did call the API. Examples are `argocd-redis` (6
requests; its init container creates a Secret), `hubble-ui` (72) and the Ceph
nodeplugin (30).

## Decision

Stop mounting the token for these three workloads, each with the lever that
exists for it.

- **kairos-system NodeOp and NodeOpUpgrade Jobs.** They run as the ServiceAccount
  `default` and the pod spec leaves `automountServiceAccountToken` unset. The
  NodeOp CRD has no field for a ServiceAccount or for automount, so the only
  lever is the ServiceAccount itself. `serviceaccount-default.yaml` in the
  upgrades directory (prod and dev) sets `automountServiceAccountToken: false`
  on `kairos-system/default`; the AppProject `kairos-upgrade` allows the kind
  `ServiceAccount` for this (no RBAC kind, so the project still cannot grant
  anything). Kubescape honours the ServiceAccount setting when
  the pod spec leaves the field unset; patching the account live made the 32 Job
  findings disappear from all three controls.
- **Keycloak.** The operator (26.8.3) sets `automountServiceAccountToken: true`
  explicitly on the StatefulSet unless the Keycloak CR carries
  `spec.automountServiceAccountToken: false`. That is a first-class field of the
  CR, present in the installed CRD, so we set it in `keycloak.yaml`. The realm
  import Job is built from a copy of the StatefulSet pod template and follows.
  With the field set to false, the operator also sets
  `KC_TRUSTSTORE_KUBERNETES_ENABLED=false`, so the Kubernetes service CA is no
  longer added to Keycloak's truststore. That is harmless here: Keycloak's
  outbound TLS targets are public (for example the GitHub identity provider),
  and the database connection to `cnpg-keycloak-rw.keycloak.svc` sets no sslmode
  or verification.
- **cilium-envoy.** The Cilium chart (1.20.5) renders the DaemonSet's
  `automountServiceAccountToken` from `serviceAccounts.envoy.automount`, which
  defaults to true. We set it to false in the inline Helm values of both
  `version-patch.yaml` files, which Argo CD and `scripts/render-cilium.sh` both
  consume. Envoy gets its configuration from the Cilium agent over a local
  socket (xDS), not from the API.

### What keeps its token

- All other flagged workloads call the API: controllers, operators and agents.
- `kube-vip` shows 0 requests only because it uses leases, which the audit
  policy does not log. It needs its token.
- `hubble-generate-certs` shows 0 requests only because it is a CronJob that did
  not run in the window. It writes Secrets and keeps its token.
- `argocd-redis`: its init container creates the password Secret.
- The NodeOp reboot Pods use their own per-NodeOp ServiceAccounts, which call
  the API (10 to 19 requests each).

These remaining findings are not accepted as exceptions by this ADR. That is a
later decision.

## Consequences

- Expected finding counts: 32 fewer kairos-system Jobs on each of C-0261, C-0034
  and C-0190; 2 fewer for Keycloak (the StatefulSet and the realm import Job);
  1 fewer for cilium-envoy. The existing completed realm import Job keeps its old
  spec until the operator recreates it.
- Keycloak restarts once on rollout. With a single replica that is a short login
  outage, kubectl OIDC included. Break-glass is SSH to a node.
- A NodeOp script can no longer reach the API with a token. The NodeOp CRD has
  no ServiceAccount field, so a future NodeOp that needs the API means turning
  automount back on for `kairos-system/default` (and revisiting this ADR) or a
  ServiceAccount field upstream in the operator.
- The cilium-envoy DaemonSet rolls once, one node at a time. Ingress runs
  through Envoy Gateway, not cilium-envoy, so only L7 policy proxying on the
  node in question pauses briefly.
- To re-check, grep the audit logs on the servers for
  `system:serviceaccount:<namespace>:<name>`. Mind the caveats above: leases
  and events are not logged, and a short window can miss CronJobs.
