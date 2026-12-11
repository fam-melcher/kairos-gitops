# Design: Keycloak as `k8s-prod`'s identity provider

Status: design complete, pending implementer manifests + verifier `kustomize build`.
See `opencode/agents/` for the full agent trail this synthesizes
(`reports/architect-01.md`, `reports/keycloak-01.md`, `reports/k3s-kairos-01.md`,
`reports/architect-02.md`, `reports/keycloak-02.md`, `findings/security-01.md`,
`reports/security-02.md`).

**Post-implementation update**: the realm and groups below are described
under their *original* design-time names (`kairos`, `cluster-admins`,
`cluster-viewers`). After rollout, the realm was renamed to `fam-melcher`
and the groups to `k8s-admins`/`k8s-users` — to generalize the realm beyond
Kubernetes-only auth (Proxmox and other services planned) while
deliberately keeping it separate from Keycloak's own `master` realm.
Separation of concerns for different trust levels is by **account**
(`michael` vs. an admin account), not by realm. See
`OPEN-QUESTIONS.md` #6 and the live manifests under
`clusters/k8s-prod/apps/keycloak-config/resources/` for the current,
correct names — this section is left as the original decision record
rather than rewritten, since the reasoning (why a realm, why these groups,
why this RBAC shape) is unchanged by the rename.

## 1. Shape: three ArgoCD Applications, following this repo's existing pattern

| Application | Project | Namespace | Shape |
|---|---|---|---|
| `keycloak-operator` | new `keycloak-operator` AppProject | `keycloak` (created by app) | version-only, upstream Kustomize dir, same shape as `kairos-operator` |
| `cnpg-operator` | `default` | `cnpg-system` (created by manifest) | version-only, upstream single-file manifest |
| `keycloak-config` | `default` | `keycloak` | content-carrying: `Keycloak` CR, `KeycloakRealmImport` CR, CNPG `Cluster` CR, `HTTPRoute`, `ClusterRoleBinding`s — same shape as `cert-manager-config`/`metallb-config` |

Rationale for the 3-way split and each decision below is architect-01's
(`reports/architect-01.md`), verified against pinned upstream artifacts by
keycloak-01 (`reports/keycloak-01.md`).

### 1.1 `keycloak-operator`

- Upstream: `github.com/keycloak/keycloak-k8s-resources/kubernetes?ref=26.7.4`
  (Kustomize dir, matches ADR 0004's precedent). Rejected the Bitnami chart —
  third-party repackaging, the exact provenance problem ADR 0004/0010 already
  named.
- Ships no `Namespace` object (verified: fetched `kubernetes.yml`, only
  `ServiceAccount`/`ClusterRole`s/`ClusterRoleBinding`/`RoleBinding`s/
  `Service`/`Deployment`). `CreateNamespace=true` required.
- CRDs measured over the 262,144-byte `ServerSideApply` threshold:
  `keycloaks.k8s.keycloak.org` = 519,514 B, `keycloakrealmimports.k8s.keycloak.org`
  ≥ 426,291 B. `ServerSideApply=true` required, not assumed.
- `AppProject`: new, narrow (`keycloak-operator`), not `default`. Rationale
  (ADR 0013's "distinct tenant" test, applied by architect-01): this operator
  writes cluster/namespace-wide Secrets (DB/admin/client credentials) and its
  blast radius is "every identity that trusts this cluster's Keycloak realm" —
  a distinct tenant even though it doesn't reboot nodes. `clusterResourceWhitelist`
  / `namespaceResourceWhitelist` must be measured off the rendered v26.7.4
  install by the implementer (same method ADR 0013 used for `kairos-operator`),
  not copied from `kairos-operator`'s list.

### 1.2 `cnpg-operator`

- Upstream: single-file manifest,
  `https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.0.yaml`
  (pinned `1.30.0`, verified current stable per upstream docs).
- Ships its own `Namespace: cnpg-system` (verified: first document in the
  fetched manifest). `CreateNamespace=true` must NOT be set — two owners for
  one namespace is exactly ADR 0004's rejected failure mode.
- CRDs measured over the SSA threshold: `clusters.postgresql.cnpg.io` =
  463,926 B, `poolers.postgresql.cnpg.io` = 653,469 B (largest of all four
  measured CRDs in this design). `ServerSideApply=true` required.
- `project: default` — infrastructure plumbing, no distinct-tenant blast
  radius the way the Keycloak Operator has (no reboot-capable CRD, no
  self-escalating grant found in this design's review — but see RISKS.md
  finding #6, operator RBAC/webhook privileges were flagged unaudited by
  security-01 and must be checked by the implementer/verifier before this is
  a settled position).
- **Open point for implementer**: this repo has no existing precedent for an
  Application sourcing a raw single-file upstream manifest (every other app
  here is a Kustomize dir). Wrap it in a minimal local Kustomize base
  (`resources: [<pinned raw URL>]`) inside `base/cnpg-operator/`, matching
  this repo's kustomize-first convention rather than inventing a new source
  shape (`source.directory.recurse`) with no precedent. If the implementer
  finds this ambiguous per the pinned ADRs, it must return `NEEDS-INPUT`
  rather than invent a new Application source shape.

### 1.3 `keycloak-config`

Points back at this repo (`repoURL` = this repo), `source.path` per-cluster
repointed to `clusters/k8s-prod/apps/keycloak-config/resources`, exactly the
`cert-manager-config`/`metallb-config` shape (ADR 0007). Contains, all in one
content app (Keycloak cannot start without its DB — one lifecycle, same
reasoning `cert-manager-config` used to keep two `ClusterIssuer`s together):

- `Keycloak` CR — `spec.ingress.enabled: false` (default is `true`, verified
  from the fetched CRD schema; this repo's own `HTTPRoute` replaces it, per
  ADR 0009). References `spec.bootstrapAdmin.user.secret` (verified CRD
  field name) — a hand-applied Secret, see §4.
- `KeycloakRealmImport` CR — realm `kairos`. **Security-fixed shape**
  (keycloak-02, confirming BLOCKER #2 closed):
  ```yaml
  spec:
    keycloakCRName: keycloak
    realm:
      realm: kairos
      enabled: true
      registrationAllowed: false
      registrationEmailAsUsername: false
      groups:
        - name: cluster-admins
        - name: cluster-viewers
      # no defaultGroups key — omission is deliberate: neither privileged
      # group may ever be a default/self-service group.
  ```
  Public client `kubectl`: `publicClient: true`,
  `attributes: {"pkce.code.challenge.method": "S256"}`,
  `standardFlowEnabled: true`, `directAccessGrantsEnabled: false`,
  `redirectUris: ["http://localhost:8000/callback",
  "http://localhost:18000/callback"]` (loopback-only, matches `kubectl
  oidc-login`/`kubelogin`'s flow — exact redirect-URI matcher behavior on
  26.7.4 is unverified, see RISKS.md #1).
- CNPG `Cluster` CR — `storageClass: <ceph-csi-rbd's registered name>`
  (implementer must confirm exact name; architect-01 flagged this as not in
  this design's fetched file list).
- `HTTPRoute` — `parentRefs: [main]`, hostname
  `keycloak.k8s-prod.home.fam-melcher.net`, in the Keycloak namespace
  alongside its workload (this repo's convention, see the Gateway's own
  `ReferenceGrant` comment).
- Two `ClusterRoleBinding`s (subject name depends on the groups-claim mapper
  — see RISKS.md re: bare-name vs `/`-prefixed path, an unresolved flag from
  keycloak-01 §6):
  ```yaml
  apiVersion: rbac.authorization.k8s.io/v1
  kind: ClusterRoleBinding
  metadata:
    name: kairos-cluster-admins
  subjects:
    - kind: Group
      name: cluster-admins
      apiGroup: rbac.authorization.k8s.io
  roleRef: {kind: ClusterRole, name: cluster-admin, apiGroup: rbac.authorization.k8s.io}
  ---
  apiVersion: rbac.authorization.k8s.io/v1
  kind: ClusterRoleBinding
  metadata:
    name: kairos-cluster-viewers
  subjects:
    - kind: Group
      name: cluster-viewers
      apiGroup: rbac.authorization.k8s.io
  roleRef: {kind: ClusterRole, name: view, apiGroup: rbac.authorization.k8s.io}
  ```
- `SkipDryRunOnMissingResource=true` + `retry` block (same shape as
  `metallb-config`/`cert-manager-config`/`gateway`, ADR 0008) — this app's CRs
  can sync before `keycloak-operator`'s/`cnpg-operator`'s CRDs register.
- No sync waves (ADR 0008 stands unconditionally).

## 2. Gateway hostname isolation (fix for security-01 BLOCKER #1)

**Problem**: the existing `main` Gateway's wildcard listeners both set
`allowedRoutes.namespaces.from: All` (accepted in ADR 0009 for LAN-only,
non-identity-bearing hostnames). Applied unmodified to Keycloak, any
namespace's HTTPRoute author could attach a more-specific route for
`keycloak.k8s-prod.home.fam-melcher.net` and win Gateway API's route
precedence — hijacking the cluster's own authentication issuer.

**Fix** (architect-02, confirmed closed by security-02): add a **third
listener pair** to the existing `main` Gateway (not a new `Gateway` object —
that needs its own MetalLB address, deliberately deferred by ADR 0006/0009 to
the internet-facing-split case this isn't) with:
- exact hostname `keycloak.k8s-prod.home.fam-melcher.net` (no wildcard)
- `allowedRoutes.namespaces: {from: Selector, selector: {matchLabels:
  {kubernetes.io/metadata.name: <keycloak namespace>}}}` — the
  auto-populated namespace label, chosen specifically so it needs no
  coordination with however `keycloak-config`/`keycloak-operator` end up
  shipping the namespace object.
- its own TLS Secret/Certificate pair (e.g. `keycloak-tls`), distinct from
  `wildcard-k8s-prod-tls`, following the same cert-manager
  Gateway-API-annotation pattern (ADR 0011) — not tracked in git, same as the
  existing wildcard cert.

**File touched**: `clusters/k8s-prod/apps/gateway/resources/gateway.yaml` —
this is an **existing file**, so per G3 this must be a **unified diff under
`opencode/human/patches/`**, never a rewritten copy. The existing wildcard
`http`/`https` listeners and their `from: All` are untouched — ADR 0009's
acceptance stands for every other hostname.

security-02 confirmed: the exact-hostname listener is selected ahead of the
overlapping wildcard listener, and the immutable namespace-label selector
prevents a hostile-namespace Route from ever binding to it. A hostile Route
can still attach to the wildcard listener for some other hostname — unchanged,
pre-existing, accepted LAN-only risk (ADR 0009).

## 3. Realm registration/privileged-group boundary (fix for security-01 BLOCKER #2)

Covered in §1.3's `KeycloakRealmImport` shape above. Additionally, verification
that this actually holds (security-02's residual point: keycloak-02's original
"reviewed by name" check for pre-seeded privileged users was not
machine-verifiable) is a **VERIFY.md checklist item**, not a narrative review —
see VERIFY.md.

## 4. Hand-applied Secrets checklist (no secret-management tooling exists)

Per this repo's established pattern (Ceph key, Cloudflare token — both
hand-applied, no sealed-secrets/SOPS):

| Secret | Referenced by | Owner | Notes |
|---|---|---|---|
| Keycloak bootstrap admin (`username`/`password`) | `Keycloak.spec.bootstrapAdmin.user.secret` | human, applied once before first sync | Retire/rotate once initial admin is confirmed working and a second admin exists (security-01 finding #5) — no automated rotation mechanism exists in this repo, this is a manual runbook step. |
| CNPG superuser/app credentials | CNPG `Cluster` CR (auto-generated unless a fixed password is wanted) | CNPG operator (default) or human (if fixed) | Prefer CNPG's own auto-generation; only hand-apply if a fixed password is genuinely needed. |
| Keycloak `kubectl` client secret | N/A — public client, PKCE, no client secret exists or is needed | — | Not applicable to this client; noted only because a future confidential client would need one. |

Access restriction: whoever can `get`/`list` Secrets in the `keycloak`
namespace can read the bootstrap admin credential and self-assign
`cluster-admins` (security-01 finding #5, accepted residual risk — recorded in
RISKS.md, no compensating control exists in this repo's scope).

## 5. Node-level apiserver OIDC trust

See `NODE-CHANGES.md` in full. Summary: `--oidc-*` flags are delivered via
k3s's `kube-apiserver-arg` config mechanism (not a static-pod edit — k3s embeds
the apiserver in-process), durably owned by a Kairos `/oem` cloud-config file
materializing `/etc/rancher/k3s/config.yaml.d/90-oidc.yaml`, delivered by three
hostname-bounded `NodeOp`s (one per server node, one PR/merge each, per ADR
0013's single-hostname guard) requiring a **new NodeOp-scoped
Application/AppProject** this repo does not currently have. No `--oidc-ca-file`
— Let's Encrypt chains to public ISRG roots already in the host trust store
(unverified against the actual Kairos image, flagged in RISKS.md). OIDC issuer
unreachability at boot is non-fatal (Kubernetes' OIDC authenticator
initializes asynchronously with lazy retry) — consistent with ADR 0008's
convergence-by-retry philosophy, not a fatal bootstrap circularity.

## 6. Rejected alternatives

- **Bitnami Keycloak chart** — third-party repackaging of upstream, the exact
  provenance problem ADR 0004/0010 already rejected for `argo-helm` and
  ceph-csi-rbd's raw manifests.
- **Generic/hand-rolled Postgres chart for Keycloak's DB** — CloudNativePG is
  itself an officially-published operator (satisfies ADR 0004) and produces
  automatic credential-Secret generation; a generic chart needs hand-rolled
  init scripting this repo has no precedent for.
- **A second `Gateway` object for Keycloak's hostname isolation** — needs its
  own MetalLB address (this cluster has one `/32`), deterministic assignment,
  and its own DNS record; ADR 0006 explicitly defers that complexity to the
  internet-facing-split case, which this isn't. A listener-level fix on the
  existing Gateway achieves the same isolation without it.
- **`allowedRoutes.namespaces.from: Same` on the new listener** — "Same"
  means the *Gateway's* namespace (`envoy-gateway-system`), not Keycloak's;
  would force the HTTPRoute out of its workload's namespace, breaking this
  repo's HTTPRoute-beside-workload convention for no security gain.
  `Selector` matching the Keycloak namespace's own label was chosen instead.
- **Pointing `--oidc-issuer-url` at an in-cluster `ClusterIP` Service** —
  trades the LAN-DNS bootstrap dependency for a still-present dependency on
  kube-proxy and the Keycloak Service being up; k3s-kairos found neither
  option is free of a bootstrap-ordering assumption, and the LAN-hostname
  choice is what the rest of this design (Gateway, TLS, HTTPRoute) already
  assumes, so it was kept rather than introducing a second code path.
- **Editing `/etc/rancher/k3s/config.yaml` directly / systemd `ExecStart`
  override** — least reviewable, least reboot-persistent option on Kairos;
  rejected by k3s-kairos in favor of a durable `/oem` cloud-config file.
- **Cluster-wide single `NodeOp` (`concurrency` > 1 or no hostname bound)** —
  not permitted by this repo's existing guardrails (`NodeOpUpgrade`-only
  relaxation, ADR 0013); would also risk etcd quorum loss by restarting more
  than one of three server nodes at once.

## 7. Checklist for the human operator

1. Apply the Keycloak bootstrap admin Secret (`Keycloak.spec.bootstrapAdmin.user.secret`)
   by hand before first sync of `keycloak-config`.
2. Confirm the ceph-csi-rbd StorageClass's exact registered name (implementer
   flagged as unverified from this design's file list) before the CNPG
   `Cluster` CR syncs.
3. Merge three separate NodeOp PRs (one per server node), one at a time,
   confirming `kubectl get nodes` / apiserver health between each (informational
   note: this repo cannot verify this directly — no kubeconfig exists on this
   machine, see OPEN-QUESTIONS.md).
4. Before merging `keycloak-operator`/`cnpg-operator`, review each operator's
   measured `ClusterRole` verbs against the narrow AppProject (security-01
   finding #6) — this is a verifier/implementer gate, not merely a design
   note.
5. Verify the actual Kairos node image's CA trust store contains ISRG Root
   X1 before the first NodeOp reboot (security-01 finding #7) — a wrong
   assumption here produces a cluster-wide OIDC login outage after rollout.
</content>
