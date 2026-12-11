# Kairos-operator + node-upgrade workflow for kairos-gitops

## Context

`kairos-gitops` currently manages exactly one app (ArgoCD self-management,
per ADR 0001–0005). The user wants a second capability: a way to bump
Kairos/k3s versions on the running cluster(s) declaratively, driven from
this repo, using the official `kairos-operator`.

A previous attempt at this exact problem exists at `../homelab-gitops`.
It was built in two days (2026-06-01/02), never merged to `kairos-gitops`,
never run against a real cluster, and pins `kairos-operator` at `v0.0.7` —
a pre-1.0 tag against Kairos v3.7.2/Ubuntu-flavor images. Since then the
project has moved to Kairos v4 (hadron-only prebuilt images, per
`homelab-kairos`'s `docs/adr/` and `scripts/build-iso.sh`) and
`kairos-operator` has released through `v0.1.1`. The old repo's design
ideas are worth carrying forward; its exact manifests and version pin are
not, and were re-verified rather than copied.

Goal: install `kairos-operator` into both `k8s-dev` and `k8s-prod` via the
existing `base/<app>` + `clusters/<name>/apps/<app>` pattern, and add a
node-upgrade trigger mechanism (`NodeOpUpgrade`) that is safe to drive
through ArgoCD's full auto-sync (the user's explicit choice — see
Decisions below), with `k8s-dev` used as the canary before any change
reaches `k8s-prod`.

## Verified facts this plan relies on

**kairos-operator (current: `v0.1.1`, verified via GitHub API/CRD source,
not the docs prose, which still shows a stale `v0.0.7`/"Next" banner):**

- Install mechanism is a raw Kustomize tree, `config/default`, no Helm
  chart exists. `config/default/kustomization.yaml` sets
  `namespace: operator-system` + `namePrefix: operator-` and pins the
  controller image to `quay.io/kairos/operator:v0.1.1` in-tree — the tag
  and the manifests move together, so pinning `targetRevision` alone is
  sufficient (no separate image override needed).
- CRDs (`config/crd/bases/`): `operator.kairos.io_nodeops.yaml`,
  `operator.kairos.io_nodeopupgrades.yaml`, `build.kairos.io_osartifacts.yaml`.
- `NodeOpUpgrade` spec (from the actual CRD schema, not summarized docs):
  `image` (required), `imagePullSecrets`, `nodeSelector`, `concurrency`
  (int, default 0 = all at once), `stopOnFailure`, `upgradeActive`,
  `upgradeRecovery`, `force`, `debug`, `uncordonOnFailure`.
- **Critical, source-verified behavior**
  (`internal/controller/nodeopupgrade_controller.go:62-93`): the
  controller creates a child `NodeOp` **once**, named identically to the
  `NodeOpUpgrade`. If a `NodeOp` of that name already exists, Reconcile
  only copies status — it never re-creates or re-applies the child.
  **Editing `spec.image` on an existing `NodeOpUpgrade` object has no
  effect.** A new upgrade requires a new object name. This independently
  confirms why the old repo used dated, immutable manifest names
  (`kairos-upgrade-2026-02-23.yaml`) with an `active/` → `archive/`
  lifecycle instead of a mutable version-patch — that pattern is not just
  a style choice, it's the only way this CRD's controller works.
- Preflight behavior (`upgradePreflightScript`,
  `nodeopupgrade_controller.go:169-223`): unless `force: true`, each node
  compares `KAIROS_VERSION-...` between the target image and its own
  `/etc/kairos-release` and silently skips itself if already current. This
  gives a zero-risk way to test the whole pipeline: point the first
  `NodeOpUpgrade` at the version nodes are *already* running.
- Operator's own manager Deployment runs as non-root/restricted, no
  hostPath, and explicitly tolerates control-plane/etcd taints
  (`config/manager/manager.yaml`) — fits this cluster's all-server
  topology (ADR 0006 in `homelab-kairos`) with no extra tolerations needed.
- Operator's ClusterRole (`config/rbac/role.yaml`) needs, at cluster
  scope: `nodes` (get/list/patch/update/watch),
  `rbac.authorization.k8s.io` cluster/role bindings+roles (create/patch),
  plus namespaced `jobs`, `daemonsets`, `pods`, `serviceaccounts`,
  `secrets`, `configmaps`, and the `operator.kairos.io`/`build.kairos.io`
  CRDs themselves.

**Kairos v4 / hadron (verified against `homelab-kairos/scripts/build-iso.sh`,
the project's own single source of truth for these versions, plus
`kairos.io` blog posts):**

- Currently pinned: `KAIROS_VERSION=4.1.2`, `HADRON_VERSION=v0.4.0`,
  `K8S_VERSION=v1.35.5-k3s1` → full image
  `quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1`.
- Confirmed (Kairos search results: "Standard images include k3s and the
  kairos provider") that k3s ships **inside** the release image at a
  pinned version — the image tag is the single source of truth for both
  the Kairos OS version and the k3s version simultaneously. This matches
  what `NodeOpUpgrade.spec.image` targets: one field bumps both.
  `kairos.io/docs/reference/configuration/` separately confirms the
  cloud-config `k3s:` block ("`k3s: enabled: true`", used in
  `homelab-kairos/configs/roles/10-server-*.yaml`) only applies **at
  install time** — it does not re-run on OS upgrade, so there's no
  conflict between the baked-in k3s binary being swapped by
  `kairos-agent upgrade` and the already-running k3s systemd service,
  which just restarts against the new binary after reboot.
- Kairos v3.7.2 was the last Ubuntu-flavor release; v4+ publishes hadron
  only — this is *why* the old repo's `quay.io/kairos/ubuntu:...` image
  reference in its `NodeOpUpgrade` is dead and must not be copied forward.

**kairos-gitops's existing conventions (read directly, not assumed):**

- `base/<app>/{application.yaml,kustomization.yaml}` + per-cluster
  `clusters/<name>/apps/<app>/{kustomization.yaml,version-patch.yaml}`,
  wired in by one line in `clusters/<name>/kustomization.yaml`'s
  `resources:` list (ADR 0002, ADR 0005).
- ArgoCD `Application` objects so far always use `ServerSideApply=true` +
  `CreateNamespace=true`, `project: default`, and never pin
  `targetRevision` in `base/` — only the per-cluster patch does.
- Currently **no `AppProject`** exists in this repo (`project: default`
  everywhere) and **no `docs/adr/template.md`** — ADRs freely follow the
  shape of `docs/adr/0001`–`0005` (Status/Date/Context/Problem/Decision/
  Consequences/Rationale).
- `README.md`'s layout diagram is stale — it still describes ADR 0001's
  removed per-app pointer file (`<app>.yaml` at the cluster's top level),
  which ADR 0005 eliminated. Worth a one-line fix while touching this repo.

**Old repo (`../homelab-gitops`) design ideas being reused, and why:**

- Dated, immutable upgrade-manifest naming with `active/`/`archive/`
  directories — reused, now known to be functionally required (see
  controller behavior above), not just good hygiene.
- A dedicated `AppProject` scoping exactly which CRD kinds/namespaces the
  operator and its upgrade triggers may touch — reused per the user's
  explicit decision below.
- Splitting operator-install (low risk) from upgrade-trigger (node
  drain/reboot risk) into separate `Application` objects — reused, but
  **not** the old repo's manual-sync-only gating for the trigger app (see
  Decisions).
- The old repo's `destination.namespace: kairos-system` for the operator
  itself is **not** reused — it doesn't match what `config/default`'s own
  Kustomize namespace transform actually produces (`operator-system`,
  confirmed by reading the file), so it would have silently mismatched.

## Decisions (from the user, this session)

1. **Add a dedicated `AppProject`** (not `project: default`) scoping the
   operator + upgrade-trigger `Application`s, since `NodeOpUpgrade` can
   cordon/drain/reboot every node in the cluster.
2. **Full auto-sync everywhere**, matching this repo's existing pattern
   (commit = deploy) — no manual-sync gate on the upgrade trigger.
   Safety net is procedural instead: **always land a version bump on
   `k8s-dev` first**, verify, then repeat the same change on `k8s-prod`.
   `concurrency: 1` on every `NodeOpUpgrade` is still non-negotiable given
   the all-control-plane/all-etcd topology (ADR 0006 in `homelab-kairos`)
   — draining two of three etcd members at once loses quorum.

## File-by-file plan

### AppProject (new, shared by both clusters — identical on dev/prod, so
no per-cluster patch needed)

**`base/kairos-operator/appproject.yaml`** (new)
```yaml
apiVersion: argoproj.io/v1alpha1
kind: AppProject
metadata:
  name: kairos-operator
  namespace: argocd
spec:
  description: >-
    kairos-operator install plus the NodeOpUpgrade triggers that use it.
    Scoped narrowly because NodeOpUpgrade can cordon/drain/reboot every
    node in the cluster (ADR 0006).
  sourceRepos:
    - https://github.com/kairos-io/kairos-operator
    - https://github.com/fam-melcher/kairos-gitops
  destinations:
    - server: https://kubernetes.default.svc
      namespace: operator-system
    - server: https://kubernetes.default.svc
      namespace: kairos-system
  clusterResourceWhitelist:
    - group: apiextensions.k8s.io
      kind: CustomResourceDefinition
    - group: rbac.authorization.k8s.io
      kind: ClusterRole
    - group: rbac.authorization.k8s.io
      kind: ClusterRoleBinding
    - group: ""
      kind: Namespace
  namespaceResourceWhitelist:
    - group: "*"
      kind: "*"
```
(`clusterResourceWhitelist` is the real boundary — only the four
cluster-scoped kinds the operator's own manifests create. Namespaced
kinds are left open (`*/*`) because the operator needs broad namespaced
verbs — Jobs, DaemonSets, ServiceAccounts, ConfigMaps, Secrets — to
function at all, and both destination namespaces are already
independently restricted to this project.)

Add `- appproject.yaml` to a new **`base/kairos-operator/kustomization.yaml`**
alongside the operator `application.yaml` below.

### App 1: kairos-operator install

**`base/kairos-operator/application.yaml`** (new)
```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-operator
  namespace: argocd
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: kairos-operator
  source:
    # Raw kustomize straight from upstream — no Helm chart exists for
    # this project (verified: github.com/kairos-io/kairos-operator has
    # no chart/ directory or Helm docs, only config/default kustomize).
    repoURL: https://github.com/kairos-io/kairos-operator
    path: config/default
    # targetRevision intentionally absent — set per cluster below.
  destination:
    server: https://kubernetes.default.svc
    # Must match config/default/kustomization.yaml's own namespace
    # transform (`namespace: operator-system`), confirmed by reading that
    # file at v0.1.1 — not the old repo's unverified "kairos-system".
    namespace: operator-system
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
    syncOptions:
      - CreateNamespace=true
      # Same rationale as ADR 0004: this install includes CRDs
      # (NodeOp/NodeOpUpgrade/OSArtifact) that can exceed client-side
      # apply's 262KB last-applied-configuration annotation limit.
      - ServerSideApply=true
```

**`base/kairos-operator/kustomization.yaml`** (new)
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - application.yaml
  - appproject.yaml
```

**`clusters/{k8s-dev,k8s-prod}/apps/kairos-operator/kustomization.yaml`** (new, both clusters identical)
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../../../base/kairos-operator

patches:
  - path: version-patch.yaml
```

**`clusters/k8s-dev/apps/kairos-operator/version-patch.yaml`** (new)
```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-operator
  namespace: argocd
spec:
  source:
    targetRevision: "v0.1.1"
```
Same content for `clusters/k8s-prod/apps/kairos-operator/version-patch.yaml`
(both clusters start pinned identically, exactly like `argocd`'s own
version-patch today).

**Edit** `clusters/{k8s-dev,k8s-prod}/kustomization.yaml`: add
`- apps/kairos-operator` to `resources:`.

### App 2: kairos-upgrade trigger (no `base/` — everything here is
per-cluster/per-event by nature; there is no shared definition to factor
out, which is the same "no unnecessary indirection" principle ADR 0005
already applies, just pointed the other way)

**`clusters/{k8s-dev,k8s-prod}/apps/kairos-upgrade/application.yaml`** (new, both clusters — only `name`/comments differ if you want, content identical)
```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-upgrade
  namespace: argocd
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: kairos-operator
  source:
    # Self-referencing source — same pattern root itself uses to sync
    # this repo. targetRevision HEAD matches root's own convention (this
    # repo's own commits, not an upstream project's tags).
    repoURL: https://github.com/fam-melcher/kairos-gitops
    targetRevision: HEAD
    path: clusters/k8s-dev/upgrades   # k8s-prod/upgrades on the prod copy
  destination:
    server: https://kubernetes.default.svc
    namespace: kairos-system
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
    syncOptions:
      - CreateNamespace=true
```

**`clusters/{k8s-dev,k8s-prod}/apps/kairos-upgrade/kustomization.yaml`** (new)
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - application.yaml
```

**Edit** `clusters/{k8s-dev,k8s-prod}/kustomization.yaml`: add
`- apps/kairos-upgrade` to `resources:`.

**`clusters/{k8s-dev,k8s-prod}/upgrades/kustomization.yaml`** (new — this
is the file you edit every time you want to trigger or stop triggering an
upgrade)
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - active/kairos-upgrade-2026-07-25-v4.1.2.yaml
```

**`clusters/{k8s-dev,k8s-prod}/upgrades/active/kairos-upgrade-2026-07-25-v4.1.2.yaml`**
(new — first upgrade manifest, deliberately targeting the version nodes
are *already* on, so the preflight skip path proves the whole chain works
with zero risk of an actual reboot)
```yaml
---
# Upgrade lifecycle (ADR 0007): exactly one file is listed in
# ../kustomization.yaml at a time — that is "the active upgrade" for this
# cluster. Once nodes report healthy at the target version, git mv this
# file to ../archive/ and point the kustomization at a newly created,
# never-reused file for the next upgrade. Never edit spec.image on an
# existing file after it's been synced — the NodeOpUpgrade controller
# only acts once per object name (verified in kairos-operator's
# controller source, nodeopupgrade_controller.go); reusing a name is a
# silent no-op, not a re-trigger.
#
# This first manifest intentionally targets the version nodes are
# already running (quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-
# v4.1.2-k3s-v1.35.5-k3s1, per homelab-kairos/scripts/build-iso.sh) so
# the per-node preflight check skips every node instead of upgrading —
# proves the operator/CRD/ArgoCD wiring end-to-end with no reboot risk.
apiVersion: operator.kairos.io/v1alpha1
kind: NodeOpUpgrade
metadata:
  name: kairos-upgrade-2026-07-25-v4-1-2
  namespace: kairos-system
spec:
  image: quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1
  nodeSelector:
    matchLabels:
      kairos.io/managed: "true"
  # Non-negotiable on this all-control-plane/all-etcd topology (ADR 0006
  # in homelab-kairos) — draining two of three etcd members at once loses
  # quorum. One node at a time, always.
  concurrency: 1
  stopOnFailure: true
  upgradeActive: true
  upgradeRecovery: false
  force: false
```

**`clusters/{k8s-dev,k8s-prod}/upgrades/archive/.gitkeep`** (new, empty —
mirrors the old repo's lifecycle convention)

### ADRs

**`docs/adr/0006-kairos-operator-install.md`** (new) — covers: raw
kustomize over Helm (no chart exists), the dedicated `kairos-operator`
`AppProject` and its exact whitelist boundaries, the `operator-system`
namespace correction vs. the old repo, and why `kairos-upgrade` has no
`base/` (nothing shared to factor out).

**`docs/adr/0007-node-upgrade-versioning.md`** (new) — covers: dated
immutable `NodeOpUpgrade` manifests with `active/`/`archive/` lifecycle,
backed by the controller-source finding that editing `spec.image` in
place is a no-op; full auto-sync decision and why (dev-then-prod
procedural rollout instead of a manual-sync gate); `concurrency: 1`
justified by the etcd quorum risk; the "first manifest targets the
current version" verification trick.

### README

**Edit** `README.md`: fix the stale layout diagram (drop the removed
`<app>.yaml` pointer-file line, ADR 0005 already removed that shape) and
add `kairos-operator`/`kairos-upgrade` to "Current state".

## Verification

1. `kustomize build clusters/k8s-dev` (and `k8s-prod`) locally — confirms
   every new/edited `kustomization.yaml` resolves before pushing anything.
2. Push to a branch, open a PR, merge to `main` (never commit to `main`
   directly, per standing project rule).
3. Watch `k8s-dev` only: `argocd app get kairos-operator`,
   `kubectl get pods -n operator-system`, `kubectl get crd | grep kairos`
   — operator running, CRDs installed, `kubectl get nodes -o
   jsonpath='{.items[*].metadata.labels.kairos\.io/managed}'` shows
   `true` on the dev node(s) (operator's own node-labeler at work).
4. Confirm `kairos-upgrade` app synced: `kubectl get nodeopupgrade -n
   kairos-system`, `kubectl get nodeop -n kairos-system` — expect
   `status.phase: Completed` with per-node messages indicating the
   preflight-skip path fired (no reboot occurred, nodes stayed on their
   current version) — this is the "safe no-op" proof for the whole chain.
5. Only after that's confirmed healthy on `k8s-dev`: repeat the identical
   file (same content, `k8s-prod` path) there, watch the same way.
6. Real upgrade test (separate, later, once a new hadron/k3s release
   exists to target): author a *new*, differently-named manifest in
   `upgrades/active/` on `k8s-dev` pointing at the new image tag, confirm
   one node cordons/drains/reboots at a time
   (`kubectl get nodes -w`), confirm quorum never drops below 2 of 3 via
   `kubectl -n kube-system exec ... etcdctl endpoint status`, then repeat
   on `k8s-prod` only after `k8s-dev` is verified healthy.
