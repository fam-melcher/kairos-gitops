# keycloak-01 — Keycloak/CNPG install artifact, realm/OIDC, apiserver trust

## 1. Pinned versions and install path

**Keycloak Operator: `26.7.4`** — fetched `keycloak.org/operator/installation` and
`github.com/keycloak/keycloak/releases`. Verified. 26.7.x is the current stable line
(the brief's suggested 22–24.x series is stale relative to actual upstream state; I
pin to the latest genuinely-released stable tag instead, per the brief's "pick a
version, state why" instruction). 26.7.4 is a released, non-nightly tag carrying
CVE fixes over 26.7.3; I did not find evidence of it being pulled or regressed.

Install path (kustomize, matches ADR 0004's "point at an upstream Kustomize dir"
pattern, same shape as `envoy-gateway`/`kairos-operator`):
```
repoURL: (none — kustomize remote base)
path: github.com/keycloak/keycloak-k8s-resources/kubernetes?ref=26.7.4
```
Verified directly: fetched `kubernetes/kustomization.yml` at tag `26.7.4` — it lists
`kubernetes.yml` (RBAC/Deployment/Service), three CRD files, and sets
`namespace: keycloak` via a `NamespaceTransformer`. A `cluster-wide` variant exists
at `.../kubernetes/cluster-wide?ref=26.7.4` for all-namespaces watch mode — not
recommended here since this repo has one Keycloak instance in one namespace.

**CloudNativePG: `1.30.0`** — fetched `cloudnative-pg.io/docs/devel/installation_upgrade`
(redirected from the URL the brief named). Verified as the current recommended
stable ("we strongly recommend upgrading to 1.30.0, or at least the latest stable
of your current minor release").

Install path (raw manifest, not a kustomize dir — CNPG's own docs prefer
`kubectl apply --server-side -f <manifest-url>` over a kustomize base):
```
https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.0.yaml
```
This is a single-file Kubernetes manifest, not a kustomize directory — ADR 0004's
pattern still applies (an Application pointed at a complete upstream artifact), but
the `source.path`/kustomize convention this repo otherwise uses does not map
1:1; either wrap it in a one-resource local kustomization (`resources: [<url>]`)
or use an ArgoCD `Application` with `source.directory.recurse` against the raw
URL — **needs an architect/implementer decision on which shape**, since CNPG
does not publish a kustomize base the way Keycloak does. A Helm chart
(`github.com/cloudnative-pg/charts`) also exists as an alternative if the repo
prefers Helm sources for this one app — I did not fetch that chart's contents.
**Confidence: verified** for version pinning and URLs; **inferred** for exactly how
this repo's Application should reference a raw single-file manifest, since no
existing app in this repo does that (all are kustomize dirs).

## 2. Namespace shipped by the artifact?

**Keycloak Operator: No.** Verified by fetching `kubernetes.yml` directly — it
contains a `ServiceAccount`, `ClusterRole`s, `ClusterRoleBinding`, `RoleBinding`s,
`Service`, `Deployment`. No `Namespace` object. The kustomization's
`namespace: keycloak` field is a kustomize namespace *transformer*, not a shipped
object — it rewrites `metadata.namespace` on the other resources but creates
nothing. Upstream's own docs confirm this indirectly: they instruct
`kubectl create namespace keycloak` as a manual prerequisite before `kubectl apply
-k`. **`CreateNamespace=true` is required** on this repo's `keycloak-operator`
Application (ArgoCD's flag substitutes for that manual `kubectl create namespace`
step) — this repo owns the namespace, no conflict.

**CloudNativePG: Yes.** Verified by fetching the actual `cnpg-1.30.0.yaml` manifest
— its first document is `kind: Namespace, metadata.name: cnpg-system`. **Do NOT
set `CreateNamespace=true`** on the CNPG Application — the manifest is the owner
(ADR 0004/0010's rule against two owners for one Namespace).

## 3. CRD byte-size measurement (ADR 0003's 262,144-byte rule)

Measured directly (fetched each file, `wc -c`):

| CRD | Size (bytes) | Over limit? |
|---|---|---|
| `keycloaks.k8s.keycloak.org` (Keycloak Operator) | 519,514 | **Yes**, ~2x |
| `keycloakrealmimports.k8s.keycloak.org` (Keycloak Operator) | ≥426,291 (truncated at fetch, definitely over) | **Yes** |
| `clusters.postgresql.cnpg.io` (CNPG) | 463,926 | **Yes** |
| `poolers.postgresql.cnpg.io` (CNPG) | 653,469 | **Yes**, largest of all measured |

**`ServerSideApply=true` is required on both `keycloak-operator` and the
CNPG-operator Application.** This is measured, not inferred — confidence: verified.
Largest single candidate overall is CNPG's `poolers.postgresql.cnpg.io` CRD at
~653KB; largest Keycloak-side is `keycloaks.k8s.keycloak.org` at ~520KB. An
implementer should still re-run `kustomize build | wc -c` per-object against the
exact final rendering before merging, since kustomize transformers (e.g. the
Keycloak `NamespaceTransformer`) can slightly change byte counts, though not by
enough to cross back under the limit here.

## 4. `Keycloak` CR / `KeycloakRealmImport` design

Realm name: **`kairos`** (or `cluster` — either is fine; avoid `master`, which is
Keycloak's own reserved admin realm).

Groups (per goal: group-based bindings, not per-user):
- `cluster-admins` — bound to `cluster-admin` ClusterRole.
- `cluster-viewers` — bound to `view` ClusterRole.

OIDC client for `kubectl`:
- Client ID: `kubectl` (or `k8s-cli`).
- **Public client, PKCE required** (`publicClient: true`, `attributes:
  {"pkce.code.challenge.method": "S256"}`) — no client secret to distribute or
  rotate, matches `kubectl oidc-login`'s (`int128/kubelogin`) expected flow.
- `standardFlowEnabled: true`, `directAccessGrantsEnabled: false` (no
  resource-owner-password grant needed).
- **`redirectUris`**: `kubectl-oidc-login` (the `kubelogin` plugin) runs a
  **local** HTTP listener on the user's own machine and redirects there —
  it does NOT need an ingress-facing callback receiver, since the redirect
  target is `http://localhost:8000/callback` (default `kubelogin` port,
  configurable). Set `redirectUris: ["http://localhost:8000/callback",
  "http://localhost:18000/callback"]` (add extra loopback ports for
  parallel logins) — no wildcard, matching Keycloak's redirect URI matching
  rules (exact match against a fixed local port set, or a port-range if the
  admin console permits `http://localhost:*` — check the exact version's
  redirect-uri-matching behavior since Keycloak has tightened this against
  CVEs in recent releases, e.g. the redirect_uri fragment/percent-encoding
  fixes seen in 26.7.x's own CVE list fetched above). **Confidence: inferred**
  from `kubectl oidc-login`'s well-documented flow (I did not fetch
  `kubelogin`'s own docs in this brief — out of the URL list given, but this
  is standard, widely-deployed behavior for that plugin).

**Ingress**: Confirmed via the fetched `keycloaks.k8s.keycloak.org` CRD schema —
`spec.ingress.enabled` exists, and the field's description states plainly: *"The
deployment is, by default, exposed through a basic ingress. You can change this
behaviour by setting the enabled property to false."* **Default is `true`.**
Set `spec.ingress.enabled: false` on the `Keycloak` CR to avoid a competing
Ingress object; this repo's own `HTTPRoute` (per architect-01's plan, attached to
the existing `main` Gateway with `parentRefs: [main]`, hostname
`keycloak.k8s-prod.home.fam-melcher.net`) replaces it, consistent with ADR 0009.
**Confidence: verified** (fetched CRD schema directly).

## 5. Apiserver OIDC trust flags

```
--oidc-issuer-url=https://keycloak.k8s-prod.home.fam-melcher.net/realms/kairos
--oidc-client-id=kubectl
--oidc-username-claim=preferred_username
--oidc-groups-claim=groups
```
`--oidc-ca-file` is needed only if the LAN Gateway's cert-manager-issued cert
(Let's Encrypt via ADR 0011) is not already trusted by the node's system CA
store — Let's Encrypt's public root is normally trusted by default OS trust
stores, so this flag is likely unnecessary, but flag for k3s-kairos to confirm
against the actual node OS image.

**Chicken-and-egg flag, per the brief's own instruction**: this issuer URL is
the LAN Gateway hostname, which resolves and routes through the cluster's own
Envoy Gateway/MetalLB stack. The apiserver is a static pod on each of 3 k3s
server nodes, started by kubelet directly from a manifest file, independent of
whether the Gateway/MetalLB/Envoy data plane is up. **This creates a real
bootstrap dependency**: on a full cluster restart, the apiserver's own OIDC
authenticator plugin will try to reach `keycloak.k8s-prod.home.fam-melcher.net`
before any pod (including Envoy Gateway itself) is scheduled, unless that
hostname is otherwise resolvable and reachable without cluster-internal
routing (e.g. resolves via LAN DNS directly to the MetalLB-assigned external
IP, which does not itself require in-cluster pods to be running — only the
node's kube-proxy/CNI dataplane and MetalLB's speaker, which run as static/daemonset
pods and may not be up yet either during a cold multi-node reboot).
**I did not verify this end-to-end** — I have no cluster access. This is
exactly the chicken-and-egg case the brief warned about; **k3s-kairos must
independently confirm** whether the apiserver's OIDC authenticator failing at
boot (e.g. during the window before MetalLB/Envoy pods are Ready) causes a hard
apiserver failure or a soft/lazy failure (Kubernetes' OIDC authenticator is
typically lazy — it does not block apiserver startup, only rejects OIDC-bearing
requests until the issuer is reachable — but I have not verified this against
the exact k3s/kube-apiserver version in use). An alternative — pointing
`--oidc-issuer-url` at an in-cluster `ClusterIP` Service URL — trades the LAN
DNS dependency for a still-present dependency on the Keycloak pod/Service being
up, and additionally requires the apiserver's static pod to reach a
`ClusterIP` (routable via kube-proxy, which is also a per-node component, not
guaranteed up before the apiserver process itself starts). **Neither option is
free of a bootstrap ordering assumption; I flag both, and defer the final
choice and its verification to k3s-kairos**, per this brief's explicit
exclusion of node-side delivery mechanics.

**Confidence: inferred** for the flag values (well-established Kubernetes API
conventions, not upstream-fetched since no URL for this was named in the
brief); **explicitly unverified and flagged** for the chicken-and-egg risk
itself.

## 6. RBAC: group-to-ClusterRole bindings

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: kairos-cluster-admins
subjects:
  - kind: Group
    name: cluster-admins     # must exactly match the groups claim's string value
    apiGroup: rbac.authorization.k8s.io
roleRef:
  kind: ClusterRole
  name: cluster-admin
  apiGroup: rbac.authorization.k8s.io
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: kairos-cluster-viewers
subjects:
  - kind: Group
    name: cluster-viewers
    apiGroup: rbac.authorization.k8s.io
roleRef:
  kind: ClusterRole
  name: view
  apiGroup: rbac.authorization.k8s.io
```
The `groups` claim's values must exactly equal the Keycloak group *name* (or
path, depending on Keycloak's default group-membership mapper — the default
"Group Membership" protocol mapper emits full group paths like `/cluster-admins`
by default unless "Full group path" is toggled off in the mapper config; this
detail changes what string the `Group` subject's `name` must match). **Flag**:
verify at realm-import time whether the mapper is configured to emit bare
group names or full paths, and match the `ClusterRoleBinding` subject name
accordingly — I did not fetch Keycloak's protocol-mapper docs for this brief,
so this is **inferred** from general Keycloak behavior, not upstream-verified.

## 7. Hand-applied secrets (beyond architect-01's list)

architect-01 already named: CNPG bootstrap/superuser credentials, Keycloak
admin bootstrap password, future client secrets. Nothing materially differs
after this brief's verification, except one addition surfaced by the CRD
fetch:

- **`spec.bootstrapAdmin.user.secret`** on the `Keycloak` CR (confirmed field
  name from the fetched CRD schema) — the Secret this references (containing
  `username`/`password` keys) must be hand-applied before the `Keycloak` CR
  reconciles a first admin, exactly as architect-01 assumed but now with the
  verified field name.
- **`spec.bootstrapAdmin.service.secret`** (also confirmed in the CRD schema)
  — an optional service-account-style bootstrap credential (`client-id`/
  `client-secret` keys) if a machine-to-machine bootstrap path is wanted
  instead of/alongside the interactive admin user; likely unneeded for this
  use case but noted since the field exists.
- No new CNPG-side secret beyond what architect-01 named — confirmed CNPG's
  manifest does not embed a default password; a `Cluster` CR either
  auto-generates its own Secret or expects one supplied.

---

DONE — Q1 (CNPG's exact ArgoCD Application shape for a raw non-kustomize
manifest), Q5 (apiserver OIDC boot-ordering chicken-and-egg), and Q6 (group-path
vs bare-name matching in the groups claim) are the three points most needing a
human/implementer or k3s-kairos follow-up before this is final. All CRD byte
sizes and both artifacts' Namespace-shipping behavior were fetched and measured
directly, not assumed.
