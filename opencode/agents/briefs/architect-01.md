Goal:            Decide how Keycloak fits this repo's conventions and produce an
                 implementation plan the keycloak/k3s-kairos/security agents build on.

Inputs:          docs/adr/0001 through 0014 (all, you have summaries — re-read 0001,
                 0004, 0005, 0007, 0008, 0009, 0010, 0011, 0013, 0014 in full if any
                 point is unclear); README.md; base/cert-manager/**,
                 base/cert-manager-config/**, base/ceph-csi-rbd/**, base/kairos-operator/**,
                 base/gateway/**, base/envoy-gateway/** (as shape references — read the
                 application.yaml + kustomization.yaml in each, not every file);
                 clusters/k8s-prod/kustomization.yaml; clusters/k8s-prod/apps/gateway/**,
                 clusters/k8s-prod/apps/cert-manager-config/**.

Answer these:
1. What upstream artifact should install Keycloak itself — the official Keycloak
   Operator (quarkus-based, `keycloak/keycloak` upstream Kustomize/Helm), the
   Bitnami chart, or something else? Justify against ADR 0004/0010's rule: the
   artifact must be what the project itself officially publishes and complete
   (no missing Namespace/ConfigMap the way ceph-csi's raw manifests were).
2. What backs Keycloak's database — Postgres via a chart alongside Keycloak, the
   Keycloak Operator's own embedded option, or CloudNativePG? Note this repo has
   no CSI on k8s-dev and only ceph-csi-rbd on k8s-prod; this deploys to
   k8s-prod only.
3. What is the base/+overlay shape: one app or two (e.g. `keycloak` +
   `keycloak-config` for the realm, following the metallb/metallb-config,
   cert-manager/cert-manager-config split at ADR 0007)? Which values are
   per-cluster overlay vs. base, per ADR 0002/0010/0011's rule (differs per
   cluster → overlay; same everywhere → base)?
4. Does Keycloak need its own AppProject, per ADR 0013's criteria (privileged,
   cluster-scoped blast radius, distinct tenant) — or does `project: default`
   suffice? Justify against the actual RBAC/CRDs the chosen artifact installs.
5. How is Keycloak exposed: HTTPRoute on the existing per-cluster `Gateway`
   (ADR 0009) with a cert-manager annotation for TLS (ADR 0011's Gateway-API
   shim pattern), on what hostname? Note: LAN-only reachability, no public DNS
   record needed beyond what's already wildcard.
6. What sync options are actually necessary (ServerSideApply, CreateNamespace,
   retry/SkipDryRunOnMissingResource) — apply ADR 0003's rule: a sync option
   exists because something requires it, not by default. State what evidence
   (measured annotation size, or upstream's own stated requirement) would
   justify each, and flag which of these questions later agents must answer by
   measurement (you may not have exact byte counts without fetching the chart).
7. What secrets does this design need applied by hand out-of-band (DB
   credentials, Keycloak admin bootstrap password, any client secret)? List
   them; do not invent a mechanism to avoid this — hand-applied Secrets are
   this repo's established pattern.
8. Name every out-of-scope temptation you notice (workload identity
   federation, backups, NetworkPolicy, etc.) so the orchestrator can log them
   in OPEN-QUESTIONS.md rather than have you design them.

Output contract: A written plan, structured as numbered answers to the 8
questions above, each with its justification. State explicitly anywhere you
are uncertain and need `keycloak` or `k3s-kairos` to verify against upstream
source before this is final. End with the one status line.

Budget:          1400 words.

Out of scope:    Do not design the apiserver OIDC trust config (that's the
                 keycloak/k3s-kairos agents' job next); do not design Kubernetes
                 RBAC ClusterRoleBindings for Keycloak groups (later step); do
                 not write any files under opencode/human/ yet — this is a plan,
                 not the design doc.
