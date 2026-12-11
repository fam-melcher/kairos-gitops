# architect-01 — Keycloak fit-and-plan

## 1. Upstream artifact: the official Keycloak Operator

Use `keycloak/keycloak-operator`'s own published Kustomize install
(release manifest set, or its published Helm chart
`quay.io/keycloak/keycloak-operator-helm` — either satisfies ADR 0004,
matching precedent for `argocd`/`metallb`/`kairos-operator`). Reject
Bitnami: a third party's transcription of upstream, the exact provenance
problem ADR 0004 named for `argo-helm` and ADR 0010 named for ceph-csi-rbd's
raw manifests. The operator ships `Keycloak` and `KeycloakRealmImport` CRDs,
which fits question 3's config split. **Needs verification by `keycloak`
agent**: exact install artifact/path at the pinned version, and whether it
ships its own Namespace (like `kairos-operator`'s `config/default`) —
determines `CreateNamespace=true`.

## 2. Database: CloudNativePG

CloudNativePG, not a generic Postgres chart nor the embedded option.
Keycloak's own operator does not embed a database (H2 is dev-only,
unsupported in production). CNPG is itself an officially-published
operator (satisfies ADR 0004), produces a `Cluster` CR with automatic
credential Secret generation, and is a materially better fit than a
generic chart needing hand-rolled init. k8s-prod already carries
`ceph-csi-rbd` (ADR 0010) for RWO block storage, which the `Cluster` CR
can request a PVC from. This is a second operator app plus a `Cluster` CR,
same base+cluster-content pattern as `kairos-operator`/`kairos-upgrade`.
**Needs verification**: CNPG's install artifact shape at the pinned
version, and the StorageClass name ceph-csi-rbd registers (out of this
brief's file list).

## 3. Base/overlay shape: three apps, following the metallb/cert-manager split

- `keycloak-operator` — version-only, upstream operator install
  (mirrors `kairos-operator`'s and `envoy-gateway`'s base shape: no
  per-cluster values beyond `targetRevision`).
- `keycloak-config` (or `keycloak-instance`) — content-carrying, this
  repo's `Keycloak` CR + `KeycloakRealmImport` CR(s), `source.path`
  patched per cluster exactly like `metallb-config`/`cert-manager-config`
  (ADR 0007). Per-cluster content: hostname, TLS secret name,
  ingress/HTTPRoute-facing config — anything referencing this cluster's
  Gateway or DNS suffix.
- `cnpg-operator` (or reuse if CloudNativePG becomes a shared base — not
  today, only one consumer) — version-only, same shape as
  `keycloak-operator`.

The `Cluster` (CNPG) and `Keycloak`/`KeycloakRealmImport` CRs can live in
one `keycloak-config`-style content app or be split further; given they
share one namespace and one lifecycle (Keycloak cannot start without its
DB), keeping them in one content app is consistent with `cert-manager-config`
holding two related `ClusterIssuer`s rather than splitting per-object.

Per ADR 0002/0010/0011: DB credentials generation, replica count, hostname,
TLS secret name, and issuer name all differ or are cluster-facing → overlay
`resources/`. Operator version, chart repo URL, whether `crds.enabled` →
base. Realm/client definitions are the same across environments only in the
degenerate case of one prod cluster; if `k8s-dev` is ever populated this
becomes a real per-cluster-content decision, not a hypothetical — track it
as a later revisit, same posture ADR 0010 took for ceph-csi-rbd on k8s-dev.

## 4. AppProject: yes, for the Keycloak Operator; `default` for CNPG unless proven otherwise

Apply ADR 0013's test directly: does the operator author cluster-scoped
RBAC it did not itself need scoped down, and is its blast radius
comparable to `kairos-operator`'s? The Keycloak Operator installs its own
CRDs (cluster-scoped), a ClusterRole/ClusterRoleBinding for its controller,
and reconciles `Keycloak`/`KeycloakRealmImport`/`KeycloakBackup` CRDs.
It does not cordon/reboot nodes, but it does hold write access to Secrets
(DB credentials, client secrets, admin bootstrap) cluster/namespace-wide
depending on RBAC scope, and it is the first app in this repo whose blast
radius is "every identity that trusts this cluster's Keycloak realm" —
a distinct tenant by ADR 0013's own framing ("distinct tenant" criterion),
even without a reboot-capable CRD. Give it a narrow `AppProject`
(`clusterResourceWhitelist`/`namespaceResourceWhitelist` measured off the
rendered install, same method as `kairos-operator`'s). CloudNativePG is
infrastructure plumbing much like `ceph-csi-rbd` (which stayed on
`project: default`) — no distinct tenant, no CRD that reboots anything or
grants itself privilege — so `default` is defensible unless the
`keycloak`/`k3s-kairos` agents find CNPG's RBAC grants self-escalating
privilege the way `kairos-operator`'s does. **Needs verification**: the
Keycloak Operator's actual `ClusterRole` verbs, measured the way ADR 0013
measured `kairos-operator`'s — this brief did not fetch that manifest.

## 5. Exposure: HTTPRoute on the existing per-cluster Gateway, cert-manager via the Gateway annotation

Hostname: `keycloak.k8s-prod.home.fam-melcher.net` (or `auth.` / `sso.`
— any label under the existing wildcard `*.k8s-prod.home.fam-melcher.net`,
no new DNS record, per ADR 0009/0011). No standalone `Certificate` and no
new Gateway: TLS already terminates at the shared `main` Gateway's `https`
listener via `cert-manager.io/cluster-issuer: letsencrypt` (ADR 0011); a
new `HTTPRoute` in `keycloak-config`'s namespace with `parentRefs: [main]`
and this exact hostname is all that's needed — Gateway API ranks
non-wildcard hostnames above the wildcard `not-found` catch-all (ADR 0009's
`httproute-not-found.yaml` comment), so no change to the Gateway or the
404 filter is required. Confirm the operator's `Keycloak` CR either
disables its own Ingress creation or is told to skip ingress entirely,
since this repo's convention is HTTPRoute, not an Ingress the operator
might create by default. **Needs verification**: default ingress behavior
of the Keycloak Operator's `Keycloak` CR.

## 6. Sync options: only what's forced, deferred where unmeasured

Following ADR 0003's rule (a sync option exists because something requires
it, not by default):

- `CreateNamespace=true` on `keycloak-operator` base — **only if** the
  operator's install manifests ship no Namespace object, exactly the
  `cert-manager`/`envoy-gateway` precedent. Needs checking against the
  actual artifact.
- `ServerSideApply=true` on `keycloak-operator` — **only if** any CRD in
  the rendered manifest exceeds 262,144 bytes (measured, not assumed, same
  as ADR 0003/0009/0012's method). Keycloak's CRDs (`Keycloak`,
  `KeycloakRealmImport`) are plausibly large given the realm-import schema
  can be extensive — this must be measured before deciding, not guessed.
- `SkipDryRunOnMissingResource=true` on `keycloak-config` — needed if its
  CRs (`Keycloak`, `KeycloakRealmImport`) can sync before the operator's
  CRDs register, the same edge ADR 0008 named for `metallb-config` and
  `gateway`. Applies here too since these are two independent Applications
  syncing concurrently on a fresh provision.
- `retry` block on `keycloak-config`, same shape as `metallb-config`/
  `gateway`/`cert-manager-config` (ADR 0008), for the same reconciliation
  race.
- No sync waves anywhere (ADR 0008's rule stands unconditionally here).
- CNPG: `CreateNamespace=true` if its own manifests don't ship one;
  `ServerSideApply=true` only if its CRDs (`Cluster`, `Pooler`, etc.)
  measure over the 262,144-byte limit — CNPG's CRDs are historically large
  and this is likely required, but must be measured against the pinned
  version, not assumed from memory.

**Later agents must measure**: exact byte size of every CRD in the pinned
Keycloak Operator and CloudNativePG releases; whether either ships its own
Namespace manifest; whether the Keycloak Operator's webhook (if any) is
`failurePolicy: Fail`, which would additionally require the
`SkipDryRunOnMissingResource` + retry treatment for `keycloak-config`
exactly as ADR 0008 did for MetalLB.

## 7. Hand-applied secrets

Per this repo's established pattern (ADR 0010's Ceph key, ADR 0011's
Cloudflare token — both out-of-band, `kubectl`-applied, no
sealed-secrets/SOPS):

- **CloudNativePG superuser/bootstrap credentials** — if CNPG's `Cluster`
  CR is not told to self-generate (it can auto-generate an `app` user
  Secret; if a fixed password is wanted instead, that Secret is hand-applied).
- **Keycloak admin bootstrap password** — the initial admin user's
  credential Secret the `Keycloak` CR references (`bootstrapAdmin` or
  equivalent field, verify exact name against the CR schema).
- **Any Keycloak client secret** for OIDC clients used later by the
  apiserver/other consumers — out of scope for *this* brief per its
  own exclusion, but the Secret objects themselves, once client(s) exist,
  join this list.
- **Cloudflare token** already exists cluster-wide (ADR 0011); no new one
  needed unless Keycloak needs its own DNS records (it doesn't — LAN-only,
  existing wildcard).

Do not invent an operator-managed secret-generation shortcut to dodge this;
hand-applying is the repo's accepted mechanism (ADR 0010's own "revisit
when a second secret appears" — a third and fourth have already appeared
without a tooling change, so this is settled practice, not a gap).

## 8. Out-of-scope temptations to log in OPEN-QUESTIONS.md

- Kubernetes apiserver OIDC trust configuration (explicitly excluded by
  this brief).
- RBAC ClusterRoleBindings mapping Keycloak groups to cluster permissions
  (explicitly excluded).
- CloudNativePG backup/WAL archiving (Barman Cloud, S3 target, retention) —
  not addressed here; this plan only covers a working `Cluster`.
- NetworkPolicy between Keycloak, CNPG and the apiserver.
- Workload identity federation / any SPIFFE-style extension.
- High availability / replica count for Keycloak or CNPG beyond a single
  instance — needs its own sizing decision.
- Whether `k8s-dev` ever gets Keycloak (it currently gets nothing per this
  brief's k8s-prod-only scope; ADR 0010 left the same question open for
  ceph-csi-rbd and it's unresolved there too).
- Rate-limiting / brute-force protection settings on the realm.
- Keycloak's own metrics/health endpoints and whether they're wired to
  anything (no monitoring stack exists in this repo yet).
- Whether the Keycloak Operator needs its own guard/CI check the way
  `kairos-operator` got one (ADR 0013) — Keycloak CRs don't reboot nodes,
  so this is likely unnecessary, but it's a judgment call for later, not
  this brief.

---

DONE — uncertain points flagged above need verification by `keycloak`/
`k3s-kairos` against the actual pinned-version upstream artifacts before
this plan is final (CRD byte sizes, install-manifest completeness, default
Ingress behavior, Keycloak Operator RBAC verbs).
