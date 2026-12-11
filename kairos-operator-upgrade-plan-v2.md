# Kairos-operator + node-upgrade workflow for kairos-gitops — revision 2

Supersedes `kairos-operator-upgrade-plan.md`. Corrections driven by
`kairos-operator-upgrade-plan-VERDICT.md`; the original plan and the verdict
are both kept as the record of why this shape was chosen.

Unchanged from revision 1: the Kustomize `base/` + `clusters/<name>/apps/`
structure, the dedicated `AppProject`, immutable dated upgrade manifests with
an `active/`→`archive/` lifecycle, and the dev-before-prod rule. Changed: the
version-pinning mechanism, the sequencing mechanism, the security framing, and
everything the original called "zero risk".

Naming corrections applied throughout: the provisioning repo is
**`kairos-configs`** (`github.com/fam-melcher/kairos-configs`, checked out
locally as `homelab-kairos`), and the abandoned predecessor GitOps repo is
referred to as **the predecessor repo** (`github.com/fam-melcher/homelab-gitops`,
never deployed, superseded by this one).

---

## 1. Resolved decisions

### 1.1 Upgrade sequencing — **B for `k8s-prod`, A for `k8s-dev`**

| | A: one manifest per cluster | B: one manifest per node | C: external readiness gate |
| --- | --- | --- | --- |
| Safety vs. the quorum race | Unmitigated. Sequencing is `concurrency: 1` plus wall-clock luck; a node that never rejoins does not stop the next one. | Eliminated. Node *n+1*'s manifest does not exist in git until a human has confirmed node *n* is `Ready` and back at the target version. | Depends entirely on software you would have to write and operate. |
| Ops cost per upgrade round | 1 PR per cluster | 3 PRs + 1 archive PR per cluster | 1 PR, plus permanent maintenance of a bespoke controller |
| GitOps purity | Full | **Full — arguably higher than A.** The gate is expressed as repository state ("which files exist"), not as an out-of-band human action. Git history becomes an exact, timestamped record of each node's upgrade. | Reduced. Cluster state stops being a pure function of the repo; a second controller decides when things happen. |
| Blast radius of one merge | Entire cluster | **Exactly one node** | Entire cluster (gated by opaque runtime logic) |
| Recovery when it goes wrong | Restore etcd snapshot, rebuild nodes | Stop authoring PRs. The cluster is already in a consistent, partially-upgraded, fully-quorate state. | Debug the gate, then recover as in A |

**C is rejected on precedent, not just on cost.** `kairos-configs` ADR 0017
documents this project already destroying a cluster by building bespoke
hand-off machinery (a `PostSync` retirement hook) around a mechanism that did
not natively support what was being asked of it. The retirement hook failed
three times in three new ways before the mechanism itself was replaced. An
external readiness gate around `kairos-operator` is the same move: novel,
unshared, cluster-critical software, written to compensate for a missing
upstream feature. The lesson from ADR 0017 was to change the shape of the
problem, not to build machinery around it. Option B changes the shape of the
problem — the readiness gate is a human reading `kubectl get nodes`, and the
"software" is a text file that does not exist yet.

**B for `k8s-prod`.** Your intuition is right, and the reason it is right is
sharper than "compromise": per-node manifests make the *unit of commit* equal
to the *unit of blast radius*. That is what makes auto-sync tolerable for a
privileged operation (see 1.2). It is not a workaround for a missing feature;
it is the correct granularity for an operation whose failure mode is
unrecoverable.

**A for `k8s-dev`.** Deliberately run the risky path where it is cheap:

- `k8s-dev` is three Hyper-V VMs. Its worst case is "rebuild three VMs from an
  ISO", which this repo's tooling already does in one command.
- Running A on dev is the **only** way to measure the timings that tell you
  whether A would ever be viable — reboot-to-`Ready` versus job-start-to-reboot.
  Those numbers go into ADR 0007 as recorded evidence, not into a guess.
- A canary that runs a safer path than production is not a canary.

This asymmetry is expressible in the existing structure without strain — the
per-cluster overlay is exactly the axis this repo's ADR 0001/0005 layout exists
to express. Both clusters have an identical `upgrades/` directory shape; only
its contents differ.

If dev's measured timings ever show a large, stable margin, revisiting B for
prod is a legitimate future ADR. Do not pre-decide that here.

### 1.2 Auto-sync — **keep `commit = deploy` everywhere; move the gate to the PR**

Re-evaluated against the real threat model and the answer is *not* a manual
sync gate. Reasoning:

- A manual sync gate in the ArgoCD UI is an out-of-band human action that
  leaves no reviewable artifact. `kairos-configs` ADR 0017 records an
  improvised out-of-band ArgoCD action being the step that turned a stuck sync
  into a destroyed cluster. Adding more out-of-band actions to the most
  dangerous Application in the repo is the wrong direction.
- The predecessor repo used manual sync (`ops-upgrades`, no `automated:`
  block) *and* a required confirmation phrase in its `AGENTS.md`. Neither is
  enforceable, neither is auditable, and neither survived the repo.
- With option B, a merge authorises exactly one node. The blast radius is
  bounded **by construction**, not by policy. That is a stronger guarantee
  than a manual sync gate, which bounds nothing — one click still ships
  whatever the whole directory contains.

**Final policy:**

| Control | Applies to | Mechanism |
| --- | --- | --- |
| `automated.prune: true` | all Applications | unchanged |
| `automated.selfHeal: true` | `argocd`, `kairos-operator` | unchanged |
| `automated.selfHeal: **false**` | `kairos-upgrade` only | see below |
| Required PR review | `clusters/*/upgrades/**` | `CODEOWNERS` + branch protection |
| Required CI | all paths | `kustomize build` per cluster |
| Blast radius per merge | `k8s-prod` upgrades | one node, by manifest granularity |
| dev-before-prod | procedural | PR template checklist |

**Why `selfHeal: false` on `kairos-upgrade` specifically.** The abort
procedure for an upgrade going wrong is `kubectl delete nodeopupgrade …`. With
`selfHeal: true`, ArgoCD recreates the object within seconds — and because
the `NodeOp` was cascade-deleted with it, the recreated `NodeOpUpgrade` is
seen as new and **the upgrade re-runs**. `selfHeal: false` makes the abort
hold: the Application goes `OutOfSync` and stays there until a human lands the
archive PR, which is precisely the desired behaviour. `prune` stays `true` so
the archive PR still removes the object.

This is the one place in the repo where drift is a feature. Document it in
ADR 0007 or a future reader will "fix" it.

---

## 2. Verified facts (corrected)

Everything below was re-verified against primary sources for this revision.
Claims from revision 1 that did not survive verification are marked.

### 2.1 kairos-operator

- Latest tag: `v0.1.1` (2026-07-22). Install mechanism is raw Kustomize at
  `config/default`; no Helm chart exists anywhere in the tree.
- **CORRECTED — the git tag does not carry its own image.** At tag `v0.1.1`,
  `config/default/kustomization.yaml:51` pins `quay.io/kairos/operator:v0.1.0`
  and `:62` pins `operator-node-labeler:v0.1.0`. At tag `v0.1.0` the same file
  pins `v0.1.0-beta8`. The v0.1.1 release notes contain *"Update
  quay.io/kairos/operator Docker tag to v0.1.0 by renovate[bot] (#134)"* —
  Renovate bumps the manifests to the previous release's image **after** each
  release is cut. `config/default` is structurally always one release behind
  its own tag. Revision 1's claim that "the tag and the manifests move
  together, so pinning `targetRevision` alone is sufficient" is false.
- `config/default`'s JSON6902 image patch also **discards** `config/manager`'s
  `newTag: v0.1.0@sha256:08e8…` digest pin, leaving a bare mutable tag
  alongside `imagePullPolicy: IfNotPresent`.
- Current digests (Quay API, 2026-07-25):

  | Image | Tag | Digest |
  | --- | --- | --- |
  | `quay.io/kairos/operator` | `v0.1.1` | `sha256:8044d346cbe48d1220997f1b5ed0c0be5d4bf1cd5c1b67efcb400b079349c8cc` |
  | `quay.io/kairos/operator-node-labeler` | `v0.1.1` | `sha256:8a1a8e6e639aa084baa269a6a9a6cafecb780f4f7e5d23a381066fe8cf2ebd38` |

- `kustomize build config/default` at `v0.1.1` renders **exactly**:
  - cluster-scoped: `Namespace/operator-system`, 3 × `CustomResourceDefinition`,
    7 × `ClusterRole`, 2 × `ClusterRoleBinding`
  - namespaced: `ServiceAccount`, `Role`, `RoleBinding`, `Service`, `Deployment`
  - total 333 KB → `ServerSideApply=true` genuinely required (262 KB
    last-applied-configuration limit).
  - all bases are in-repo relative paths (`../crd`, `../rbac`, `../manager`);
    no remote bases, no Helm inflation. ArgoCD builds it without special flags.
- `NodeOpUpgrade.spec.nodeSelector` is a `*metav1.LabelSelector`, so
  `matchLabels:` is correct.
- The operator's node-labeler applies `kairos.io/managed=true`
  (`cmd/node-labeler/labeler.go:18`).
- **Once-only child creation confirmed** (`nodeopupgrade_controller.go:62-93`):
  the controller `Get`s a `NodeOp` by the parent's own name and creates one
  only on `IsNotFound`; otherwise it copies status. Editing `spec.image` in
  place is a no-op. Immutable dated names are functionally required.
- **Preflight**: unless `force: true`, a Pod per node compares
  `KAIROS_VERSION` between the target image and the host's
  `/etc/kairos-release` and writes a skip reason to `/dev/termination-log` on
  match. The Pod uses the NodeOp's image by default
  (`nodeop_controller.go:1649-1652`) — so it pre-pulls the OS image, which is
  useful, and is bounded by `ActiveDeadlineSeconds` (below), which is not.
- **NEW — preflight deadline is hard-coded at 120 s.**
  `buildUpgradePreflight` sets `deadline := int32(120)`;
  `NodeOpUpgrade` exposes no field to change it. Pod-level
  `activeDeadlineSeconds` counts from Pod start and **includes image pull and
  unpack**. On expiry: Pod `Failed` → node `Failed`
  (`nodeop_controller.go:1554-1566`) → `stopOnFailure` halts the round → the
  `NodeOpUpgrade` is permanently stuck (child `NodeOp` exists) and must be
  replaced by a new dated file.
- **NEW — the concurrency slot frees at reboot initiation, not node recovery.**
  `countRunningJobs` (:1442-1455) holds the slot while `RebootStatus ==
  Pending`; `processRebootStatus` (:837-850) clears it once
  `isRebootPodCompleted` (:1190-1219) sees the reboot Pod `Succeeded` with the
  `kairos.io/reboot-state: completed` annotation — which the reboot Pod writes
  **itself, five seconds before calling `nsenter … reboot`**. There is no
  node-`Ready` gate, no etcd-health gate, and no rejoin check anywhere in the
  controller. `concurrency: 1` therefore limits concurrent *operator actions*;
  it does not guarantee node recovery before the next node starts.
- **NEW — "drain" is not a drain.** `drainNode` (:329-415) is a hand-rolled
  loop that lists all Pods and calls plain `Delete`. It does not use the
  Eviction API, so **PodDisruptionBudgets are ignored entirely**; it does not
  wait for termination (logs "Successfully drained node" immediately at :412);
  and `DrainOptions.DeleteEmptyDirData` is declared in the CRD and never read.
  It also cannot drain etcd — on k3s the control plane is a process, not Pods.
- **NEW — Jobs and Pods created by the operator are privileged.** Upgrade Job
  containers: `Privileged: true`, host root at `/host` (:450-470, :521-560).
  Reboot Pods: `Privileged: true`, `RunAsUser: 0`, `HostPID: true`, executing
  `nsenter -i -m -t 1 -- reboot` (:1059-1110). Preflight Pods: `hostPath: /`
  read-only (:1694-1701).
- **NEW — deleting a `NodeOp` does not uncordon.** `handleDeletion`
  (:1222-1252) removes only a `ClusterRoleBinding` and a finalizer. Aborting
  by deleting the CR leaves the node cordoned; uncordon is manual.
- **NEW — the operator creates an untracked cluster-scoped object.**
  `ensureClusterRBAC` (:935-959) creates `ClusterRole/nodeop-reboot` at
  runtime — no `operator-` prefix, no ArgoCD tracking labels. ArgoCD never
  sees it and `prune` never removes it.
- **NEW — an empty target set does not read as success.**
  `updateNodeOpStatus` (:742) requires `len(NodeStatuses) > 0` before phase can
  become `Completed`, so a `NodeOpUpgrade` created before the node-labeler has
  labelled nodes sits at `Running`, then self-corrects. Do not read that as a
  failure.

### 2.2 Kairos v4 / hadron

- Currently installed, from `kairos-configs/scripts/build-iso.sh`:
  `KAIROS_VERSION=4.1.2`, `HADRON_VERSION=v0.4.0`, `K8S_VERSION=v1.35.5-k3s1`
  → `quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1`.
  Tag verified live on Quay.
- **CORRECTED — a real upgrade target exists today.** Quay publishes, for the
  identical Kairos v4.1.2 / hadron v0.4.0 build:
  `…-k3s-v1.34.8-k3s1`, `…-k3s-v1.35.5-k3s1` (running), `…-k3s-v1.36.1-k3s1`.
  Revision 1's "once a new hadron/k3s release exists to target" was wrong;
  `v1.35.5 → v1.36.1` is one k3s minor, OS unchanged, available now, and is
  the ideal first real upgrade.
- The existence of three k3s variants of one OS build is itself the evidence
  that k3s is baked into the image — separate tags per k3s version would be
  pointless otherwise. This is stronger than revision 1's source (a search
  snippet).
- **Residual unverified premise, now a gating prerequisite.** Kairos persists
  `/usr/local`, `/etc/systemd`, `/var/lib/rancher`, `/var/lib/etcd` across
  upgrades (Kairos immutable-architecture docs). If k3s's binary lives under
  the persistent `/usr/local/bin`, an OS image bump will **not** change the
  running k3s version and the "one field bumps both" premise collapses. See
  prerequisite P1 in §7.
- Partition model: upgrade writes a new active image and flags the previous
  one passive; boot order is **active → passive → recovery**. Since this plan
  sets `upgradeRecovery: false`, the recovery partition deliberately stays at
  the older version as a second escape hatch.

### 2.3 kairos-gitops conventions

- `base/<app>/{application.yaml,kustomization.yaml}` + per-cluster
  `clusters/<name>/apps/<app>/{kustomization.yaml,version-patch.yaml}`, wired
  in by one line in `clusters/<name>/kustomization.yaml` (ADR 0002, ADR 0005).
- `targetRevision` is never set in `base/`; only the per-cluster patch sets it.
  That makes the per-cluster patch the natural home for the digest pins too.
- No `AppProject` exists yet; no `docs/adr/template.md`; ADRs follow the shape
  of 0001–0005 (Status/Date/Context/Problem/Considered Alternatives/Decision/
  Consequences/Rationale).
- **No `.github/` directory exists at all** — no CI, no workflows, no
  `CODEOWNERS`. `kairos-configs` has `.github/workflows/validate.yaml`; this
  repo has nothing.
- `README.md`'s layout diagram is stale (still shows ADR 0001's removed
  `<app>.yaml` pointer file).
- Node names are `node-<first 8 hex of SMBIOS product UUID>`
  (`kairos-configs` ADR 0010), used as the Kairos `hostname:` and therefore as
  the Kubernetes node name and `kubernetes.io/hostname` label value:
  - `k8s-dev`: `node-291f6c15`, `node-3d27d566`, `node-5eb586f2`
  - `k8s-prod`: `node-57415585`, `node-9c271a15`, `node-cf1b52c0`

---

## 3. The safety model, stated explicitly

Revision 1 claimed `concurrency: 1` prevented etcd quorum loss. It does not.
The actual model is layered, and each layer is named with what it does and
does not cover.

| Layer | What it guarantees | What it does not |
| --- | --- | --- |
| `concurrency: 1` | The operator will not start work on a second node while the first is still in preflight, running, or has a pending reboot. | Anything about whether node *n* came back. The slot frees when the reboot is *initiated*. |
| **Per-node manifests (`k8s-prod`)** | **Node *n+1* cannot be touched until a human has verified node *n* is `Ready`, rejoined etcd, and reports the target version.** This is the primary safety mechanism. | Nothing automatic — it is a human gate, and it fails if the human skips the check. Hence the runbook in §6.1. |
| `stopOnFailure: true` | No new nodes start after a *recorded* failure. | A node whose Job succeeded but which never rebooted back. That is not a recorded failure. |
| Preflight version check | A node already at the target version is skipped without cordon, drain, or reboot. | Anything, when `force: true`. |
| `upgradeRecovery: false` | The recovery partition stays at the previous version as a last-resort boot target. | Automatic use — booting it is manual. |
| Kairos A→B→recovery boot order | A node that fails to boot the new image falls back to the previous one on its own. | A node that boots fine but is broken at the k3s layer. |
| etcd snapshot taken before each round | A recovery path from quorum loss or corruption. | Prevention. It is a recovery tool, not a safety mechanism. |
| Branch protection + `CODEOWNERS` + CI | Nothing reaches a node without a reviewed, built PR. | Anything after merge — with auto-sync, merge is deploy. |

For `k8s-dev` the per-node layer is deliberately absent. Dev's safety model is
"it is three VMs and we can rebuild them", and its purpose is to produce the
timing measurements that quantify the gap this table describes.

---

## 4. File-by-file plan

### 4.1 Shared project (moved out of the operator's base)

Revision 1 put the `AppProject` in `base/kairos-operator/`, where
`kairos-upgrade` depended on it invisibly. Moved to its own base so the
dependency is explicit and either app can be disabled independently.

**`base/projects/kairos/appproject.yaml`** (new)

```yaml
apiVersion: argoproj.io/v1alpha1
kind: AppProject
metadata:
  name: kairos
  namespace: argocd
  annotations:
    # Wave -1: the project must exist before any Application that names it.
    # Without this, root's Kustomize output applies AppProject and Application
    # in an unspecified order (both are unknown kinds to ArgoCD's kind
    # ordering, and the name tiebreak collides), producing a red Application
    # on first bootstrap that only self-corrects on the next reconcile.
    argocd.argoproj.io/sync-wave: "-1"
spec:
  description: >-
    kairos-operator install plus the NodeOpUpgrade triggers that use it.
    NOTE ON SCOPE: this AppProject constrains what ArgoCD may sync from git.
    It does NOT constrain what the operator does at runtime — the privileged
    Jobs, reboot Pods and ServiceAccounts the operator creates are governed by
    its own ClusterRole and are invisible to this project. The real boundary
    protecting the nodes is git access control (CODEOWNERS + branch
    protection); see ADR 0007.
  sourceRepos:
    - https://github.com/kairos-io/kairos-operator
    - https://github.com/fam-melcher/kairos-gitops
  destinations:
    - server: https://kubernetes.default.svc
      namespace: operator-system
    - server: https://kubernetes.default.svc
      namespace: kairos-system
  # Exactly the cluster-scoped kinds `kustomize build config/default` emits at
  # v0.1.1 — verified against the build output, not assumed.
  clusterResourceWhitelist:
    - group: apiextensions.k8s.io
      kind: CustomResourceDefinition
    - group: rbac.authorization.k8s.io
      kind: ClusterRole
    - group: rbac.authorization.k8s.io
      kind: ClusterRoleBinding
    - group: ""
      kind: Namespace
  # Narrowed from revision 1's "*/*". These are exactly the namespaced kinds
  # the two Applications render: five from config/default, plus NodeOpUpgrade
  # from the trigger app. The operator's own runtime needs (Jobs, DaemonSets,
  # Pods, Secrets, ConfigMaps) are deliberately NOT listed — ArgoCD never
  # creates those, the operator does, and this whitelist has no bearing on it.
  namespaceResourceWhitelist:
    - group: ""
      kind: ServiceAccount
    - group: ""
      kind: Service
    - group: apps
      kind: Deployment
    - group: rbac.authorization.k8s.io
      kind: Role
    - group: rbac.authorization.k8s.io
      kind: RoleBinding
    - group: operator.kairos.io
      kind: NodeOpUpgrade
```

**`base/projects/kairos/kustomization.yaml`** (new)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - appproject.yaml
```

Referenced directly from each cluster's top-level `kustomization.yaml` (§4.5),
not from either app's overlay — it is shared by both, so it belongs to
neither.

### 4.2 App 1 — kairos-operator install

**`base/kairos-operator/application.yaml`** (new)

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-operator
  namespace: argocd
  annotations:
    # Wave 0: after the AppProject, before the upgrade trigger. ArgoCD waits
    # for a wave's resources to report Healthy before starting the next, and
    # an Application's health is "child app Synced+Healthy" — so wave 1 does
    # not begin until the CRDs this app installs actually exist.
    argocd.argoproj.io/sync-wave: "0"
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: kairos
  source:
    # Raw kustomize straight from upstream — no Helm chart exists for this
    # project (verified: no chart/ directory anywhere in the tree).
    #
    # IMPORTANT: upstream's git tags are SOURCE TEMPLATES, NOT DEPLOYMENT
    # ARTIFACTS. config/default pins the *previous* release's image (at tag
    # v0.1.1 it pins operator:v0.1.0; at v0.1.0 it pins v0.1.0-beta8) because
    # Renovate bumps the manifest after each release is cut. targetRevision
    # alone therefore does NOT pin what runs. Both images are pinned by digest
    # in the per-cluster version-patch. See ADR 0006.
    repoURL: https://github.com/kairos-io/kairos-operator
    path: config/default
    # targetRevision and the digest pins are intentionally absent — supplied
    # per cluster. This file alone is not a valid, deployable Application.
  destination:
    server: https://kubernetes.default.svc
    # Matches config/default's own namespace transform (`namespace:
    # operator-system` + `namePrefix: operator-`), confirmed against the
    # rendered build output.
    namespace: operator-system
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
    syncOptions:
      # No CreateNamespace: config/default renders Namespace/operator-system
      # itself. Verified in the build output.
      #
      # Same rationale as ADR 0004: the rendered tree is 333 KB, dominated by
      # the osartifacts CRD, over client-side apply's 262 KB
      # last-applied-configuration limit.
      - ServerSideApply=true
```

**`base/kairos-operator/kustomization.yaml`** (new)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - application.yaml
```

**`clusters/{k8s-dev,k8s-prod}/apps/kairos-operator/kustomization.yaml`** (new, identical)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../../../base/kairos-operator

patches:
  - path: version-patch.yaml
```

**`clusters/{k8s-dev,k8s-prod}/apps/kairos-operator/version-patch.yaml`** (new, identical on both to start)

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-operator
  namespace: argocd
spec:
  source:
    # The git tag selects the MANIFEST SHAPE (CRD schemas, RBAC, Deployment
    # structure). It does not select the image — see the note in
    # base/kairos-operator/application.yaml and ADR 0006.
    targetRevision: "v0.1.1"

    kustomize:
      # Rewrites the controller image, overriding config/default's in-tree
      # patch (which would otherwise deploy v0.1.0). Kustomize's image
      # transformer matches on image NAME, so it catches the JSON6902-patched
      # value regardless of the tag upstream left there. Digest-pinned because
      # config/default discards config/manager's own digest and the Deployment
      # runs imagePullPolicy: IfNotPresent.
      images:
        - quay.io/kairos/operator=quay.io/kairos/operator@sha256:8044d346cbe48d1220997f1b5ed0c0be5d4bf1cd5c1b67efcb400b079349c8cc

      # NODE_LABELER_IMAGE is a plain env value, NOT an image field — the
      # image transformer above cannot see it, so it needs its own patch.
      # Strategic merge (not JSON6902) deliberately: env entries merge by
      # `name` (patchMergeKey), so this does not depend on the index upstream
      # happens to append NODE_LABELER_IMAGE at.
      patches:
        - target:
            kind: Deployment
            # Pre-transform name: ArgoCD appends these patches to
            # config/default's kustomization, so namePrefix has not applied
            # yet. Same name upstream's own patches target.
            name: kairos-operator
          patch: |
            apiVersion: apps/v1
            kind: Deployment
            metadata:
              name: kairos-operator
            spec:
              template:
                spec:
                  containers:
                    - name: manager
                      env:
                        - name: NODE_LABELER_IMAGE
                          value: quay.io/kairos/operator-node-labeler@sha256:8a1a8e6e639aa084baa269a6a9a6cafecb780f4f7e5d23a381066fe8cf2ebd38
```

Post-sync assertion, added to the runbook and to CI's manual checklist:

```sh
kubectl -n operator-system get deploy operator-kairos-operator \
  -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
kubectl -n operator-system get deploy operator-kairos-operator \
  -o jsonpath='{range .spec.template.spec.containers[0].env[*]}{.name}={.value}{"\n"}{end}'
```

Both must show the digests above. `OPERATOR_IMAGE` is derived from the
container image by upstream's `replacements:` block, which runs after the
image transformer, so it follows the digest automatically.

### 4.3 App 2 — kairos-upgrade trigger

**`base/kairos-upgrade/application.yaml`** (new — revision 1 argued for no
base; a base is warranted now, because everything except one path string is
identical, and that path is exactly the kind of per-cluster value
`version-patch.yaml` already exists to supply)

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-upgrade
  namespace: argocd
  annotations:
    # Wave 1: after kairos-operator reports Healthy, so the NodeOpUpgrade CRD
    # exists before this app dry-runs a NodeOpUpgrade against it.
    argocd.argoproj.io/sync-wave: "1"
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: kairos
  source:
    # Self-referencing, same repo root syncs. HEAD matches root's convention.
    repoURL: https://github.com/fam-melcher/kairos-gitops
    targetRevision: HEAD
    # path supplied per cluster.
  destination:
    server: https://kubernetes.default.svc
    namespace: kairos-system
  syncPolicy:
    automated:
      prune: true
      # DELIBERATELY false — the only Application in this repo where drift is
      # a feature. The documented abort for an upgrade going wrong is
      # `kubectl delete nodeopupgrade …`. With selfHeal, ArgoCD recreates it
      # within seconds; because the child NodeOp was cascade-deleted with it,
      # the recreated object looks new to the controller and THE UPGRADE
      # RE-RUNS. With selfHeal off, the abort holds and the Application sits
      # OutOfSync until a human lands the archive PR. See ADR 0007.
      selfHeal: false
    syncOptions:
      # No CreateNamespace: kairos-system is an explicit manifest in
      # upgrades/, so it can carry Pod Security Admission labels.
      - ServerSideApply=true
```

**`base/kairos-upgrade/kustomization.yaml`** (new)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - application.yaml
```

**`clusters/<name>/apps/kairos-upgrade/kustomization.yaml`** (new, identical)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - ../../../../base/kairos-upgrade

patches:
  - path: path-patch.yaml
```

**`clusters/k8s-dev/apps/kairos-upgrade/path-patch.yaml`** (new)

```yaml
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: kairos-upgrade
  namespace: argocd
spec:
  source:
    path: clusters/k8s-dev/upgrades
```

Same with `clusters/k8s-prod/upgrades` for prod.

### 4.4 The upgrades directory

**`clusters/{k8s-dev,k8s-prod}/upgrades/namespace.yaml`** (new, identical)

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: kairos-system
  labels:
    # The operator runs privileged, HostPID, hostPath:/ Jobs and reboot Pods
    # in this namespace (nodeop_controller.go:450-470, :1059-1110). k3s
    # enforces no restricted PSA baseline today, so this is currently a no-op
    # — it is here so that enabling PSA cluster-wide later does not silently
    # break node upgrades.
    pod-security.kubernetes.io/enforce: privileged
    pod-security.kubernetes.io/audit: privileged
    pod-security.kubernetes.io/warn: privileged
```

Keeping this file here also means `upgrades/` is never an empty Kustomize
build between upgrade rounds.

**`clusters/{k8s-dev,k8s-prod}/upgrades/kustomization.yaml`** (new — the file
edited to start, extend, or end an upgrade round)

```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - namespace.yaml
  # Active upgrade manifests, appended one PR at a time (prod) or one entry
  # per round (dev). Empty between rounds. See ADR 0007.
```

**`clusters/{k8s-dev,k8s-prod}/upgrades/archive/.gitkeep`** (new, empty)

#### `k8s-dev` — one manifest per round (option A)

`clusters/k8s-dev/upgrades/active/kairos-upgrade-2026-07-25-v4-1-2.yaml`

```yaml
---
# WIRING VALIDATION MANIFEST — not an upgrade, and not "zero risk".
#
# WHAT THIS VALIDATES:
#   root Application -> Kustomize build -> kairos-upgrade Application
#   -> NodeOpUpgrade CR -> NodeOp CR -> preflight Pod scheduled per node
#   -> OS image pulled onto the node -> version compared -> node skipped.
#
# WHAT THIS DOES NOT VALIDATE:
#   cordon, drain, the upgrade Job, the sentinel handshake, the reboot Pod,
#   reboot ordering between nodes, node recovery, or rollback. Every part of
#   the chain that can take the cluster down is untested by this manifest.
#   The first real exercise of those is the v1.36.1 upgrade (ADR 0007 §rollout).
#
# KNOWN FAILURE MODE — THE 120 SECOND PREFLIGHT DEADLINE:
#   The preflight Pod runs the image below (NodeOpUpgrade has no separate
#   preflight image field) under a HARD-CODED activeDeadlineSeconds of 120
#   (kairos-operator buildUpgradePreflight; not configurable from this CRD).
#   That budget covers the full OS image pull AND unpack. The ISO built from
#   this same image is 450 MB. If a node cannot pull and unpack within 120 s,
#   its preflight Pod is killed, the node is marked Failed, stopOnFailure
#   halts the round, and THIS OBJECT CANNOT BE RETRIED — the controller
#   creates its child NodeOp exactly once per object name. Recovery is a new,
#   differently-named file.
#
#   Mitigation, do this BEFORE merging: pre-pull on each dev node
#     sudo k3s crictl pull quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1
#
#   DO NOT "fix" a preflight timeout with `force: true`. force disables
#   preflight entirely, which turns this no-op into a real upgrade and reboot
#   of every node in the cluster.
#
# Image is the version these nodes already run, per
# kairos-configs/scripts/build-iso.sh — so preflight skips every node.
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
  # Limits concurrent OPERATOR ACTIONS to one node. It does NOT guarantee a
  # rebooted node is back before the next one starts — the concurrency slot
  # frees when the reboot is initiated, not when the node is Ready
  # (nodeop_controller.go:1442-1455, :1190-1219). On k8s-dev that residual
  # race is accepted deliberately: dev is the instrument that measures it,
  # and its worst case is rebuilding three VMs. k8s-prod uses per-node
  # manifests instead. See ADR 0007.
  concurrency: 1
  stopOnFailure: true
  upgradeActive: true
  # Leaves the recovery partition on the previous version as a last-resort
  # boot target (Kairos boot order: active -> passive -> recovery).
  upgradeRecovery: false
  # Failed nodes stay cordoned for inspection. Uncordon is manual — note that
  # deleting the NodeOp does NOT uncordon (handleDeletion only removes a
  # ClusterRoleBinding and a finalizer). See the abort runbook.
  uncordonOnFailure: false
  force: false
```

#### `k8s-prod` — one manifest per node (option B)

Three files, added by three separate PRs, in this fixed order. Each is
appended to `kustomization.yaml`; **earlier entries are not removed**
mid-round. Additive-only means no prune churn while an upgrade is in flight,
and a completed `NodeOpUpgrade` is inert (the controller only copies status
once its child exists).

`clusters/k8s-prod/upgrades/active/kairos-upgrade-<date>-<ver>-node-57415585.yaml`

```yaml
---
# Per-node upgrade manifest, 1 of 3 for this round. See ADR 0007.
#
# THE SAFETY MECHANISM IS THIS FILE'S EXISTENCE. Node 2's manifest must not be
# authored until node 1 is verified Ready, rejoined to etcd, and reporting the
# target version — see the verification gate in ADR 0007 / the upgrade
# runbook. concurrency:1 does not provide this; the operator frees its
# concurrency slot when a reboot is INITIATED, not when the node returns.
#
# Prerequisites checked before this PR was opened:
#   - identical change verified end-to-end on k8s-dev
#   - etcd snapshot taken and copied off-node
#   - all three nodes Ready, etcd reporting 3 healthy members
apiVersion: operator.kairos.io/v1alpha1
kind: NodeOpUpgrade
metadata:
  name: kairos-upgrade-2026-08-xx-v1-36-1-node-57415585
  namespace: kairos-system
spec:
  image: quay.io/kairos/hadron:v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.36.1-k3s1
  nodeSelector:
    matchLabels:
      kairos.io/managed: "true"
      # Single-node targeting. Kairos sets hostname = node ID
      # (kairos-configs ADR 0010), which k3s uses as the node name.
      kubernetes.io/hostname: node-57415585
  # Redundant with a single-node selector, but kept explicit so that a
  # mistaken selector edit cannot silently become an all-node upgrade.
  concurrency: 1
  stopOnFailure: true
  upgradeActive: true
  upgradeRecovery: false
  uncordonOnFailure: false
  force: false
```

Then `…-node-9c271a15.yaml` and `…-node-cf1b52c0.yaml`, identical but for the
name and the hostname selector. A fourth PR moves all three to `archive/` and
trims `kustomization.yaml` back to `namespace.yaml` only.

### 4.5 Cluster wiring

**Edit `clusters/{k8s-dev,k8s-prod}/kustomization.yaml`:**

```yaml
resources:
  - ../../base/projects/kairos   # AppProject, sync-wave -1
  - apps/argocd
  - apps/kairos-operator         # sync-wave 0
  - apps/kairos-upgrade          # sync-wave 1
```

### 4.6 README

Fix the stale layout diagram (drop the removed `<app>.yaml` pointer-file line,
ADR 0005), add `base/projects/` to the diagram, and extend "Current state" to
cover `kairos-operator` and `kairos-upgrade` — including the one-sentence
statement that merging into `clusters/*/upgrades/` reboots production nodes.

---

## 5. GitHub controls

These are not follow-up work. With `commit = deploy` retained, they are the
security boundary, and the plan is incomplete without them.

**`.github/workflows/validate.yaml`** (new — this repo currently has no CI at all)

```yaml
name: validate

on:
  pull_request:
  push:
    branches: [main]

jobs:
  kustomize:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Install kustomize
        run: |
          curl -fsSL https://raw.githubusercontent.com/kubernetes-sigs/kustomize/master/hack/install_kustomize.sh | bash
          sudo mv kustomize /usr/local/bin/

      - name: Build every cluster
        run: |
          set -euo pipefail
          for dir in clusters/*/; do
            echo "::group::$dir"
            kustomize build "$dir"
            echo "::endgroup::"
          done

      # A broken clusters/<name>/kustomization.yaml does not fail one app — it
      # fails the root Application's entire render for that cluster, so every
      # app stops reconciling. That is what this job exists to prevent.
      - name: Build every upgrades directory
        run: |
          set -euo pipefail
          for dir in clusters/*/upgrades/; do
            echo "::group::$dir"
            kustomize build "$dir"
            echo "::endgroup::"
          done

      # Guards the invariant that makes per-node manifests a safety mechanism:
      # a manifest without a hostname selector targets every node.
      - name: Require single-node selector on k8s-prod upgrade manifests
        run: |
          set -euo pipefail
          shopt -s nullglob
          for f in clusters/k8s-prod/upgrades/active/*.yaml; do
            grep -q 'kubernetes.io/hostname:' "$f" \
              || { echo "FAIL: $f has no kubernetes.io/hostname selector"; exit 1; }
            grep -q 'force: *true' "$f" \
              && { echo "FAIL: $f sets force:true (disables preflight)"; exit 1; }
          done
          echo "ok"
```

**`.github/CODEOWNERS`** (new)

```
# Everything needs review.
*                               @fam-melcher

# Privileged node operations. Merging a file under upgrades/ causes ArgoCD to
# create a NodeOpUpgrade, which runs a privileged, HostPID container with the
# host filesystem mounted on the targeted nodes, and reboots them. Treat every
# change here as a production change.
/clusters/*/upgrades/**         @fam-melcher
/base/kairos-upgrade/**         @fam-melcher
/base/kairos-operator/**        @fam-melcher
/base/projects/**               @fam-melcher
```

**Branch protection on `main`** (configure in repo settings, record in ADR 0007):

- Require a pull request before merging; require at least one approving review.
- Require review from Code Owners.
- Require the `validate` status check to pass.
- Do not allow bypassing the above (including for administrators — this repo's
  own history shows the danger of improvised direct action).
- No force pushes, no deletions.

**`.github/pull_request_template.md`** (new) — a checklist that makes the
dev-first rule and the per-node gate visible at review time:

```markdown
## Checklist for changes under `clusters/*/upgrades/`

- [ ] The identical change has been applied and verified on `k8s-dev` first
- [ ] etcd snapshot taken and copied off-node (see `docs/runbooks/node-upgrade.md`)
- [ ] All nodes currently `Ready`; etcd reports 3 healthy members
- [ ] For `k8s-prod`: this manifest targets exactly ONE node via `kubernetes.io/hostname`
- [ ] For `k8s-prod`: the previous node in this round is verified `Ready` and at the target version
- [ ] `force: true` is NOT set
- [ ] Manifest name is new and has never been used before
```

---

## 6. Runbooks

New directory `docs/runbooks/`, referenced from ADR 0007.

### 6.1 `docs/runbooks/node-upgrade.md`

**Before the round (both clusters)**

1. Confirm all nodes `Ready` and etcd healthy:
   ```sh
   kubectl get nodes -o wide
   kubectl -n kube-system get pods    # nothing pending/crashlooping
   sudo k3s etcd-snapshot ls          # on any server node
   ```
2. Take an etcd snapshot and get it off the node (see 6.4):
   ```sh
   sudo k3s etcd-snapshot save --name pre-upgrade-$(date +%F)
   ```
3. Pre-pull the target image on every node to defuse the 120 s preflight
   deadline:
   ```sh
   sudo k3s crictl pull <target image>
   ```
4. Confirm the target tag exists and note its digest.

**`k8s-dev` (option A — one manifest, all nodes)**

5. Open a PR adding one dated manifest to `clusters/k8s-dev/upgrades/active/`
   and listing it in `kustomization.yaml`. Merge after review.
6. Watch, and **record the timings** — they are the evidence ADR 0007 rests on:
   ```sh
   kubectl -n kairos-system get nodeopupgrade,nodeop -w
   kubectl get nodes -w
   ```
   Record, per node: reboot initiation → node `Ready`; and next node's job
   start → its reboot. If the first is ever longer than the second, the race
   in §3 is live and must be written up.
7. Confirm every node reports the target version:
   ```sh
   kubectl get nodes -o custom-columns=NAME:.metadata.name,KUBELET:.status.nodeInfo.kubeletVersion
   ```

**`k8s-prod` (option B — one manifest per node)**

8. PR 1: add `…-node-57415585.yaml`, append to `kustomization.yaml`. Merge.
9. **Verification gate — all four must pass before PR 2 is authored:**
   ```sh
   kubectl get node node-57415585                       # Ready, not SchedulingDisabled
   kubectl -n kairos-system get nodeopupgrade            # phase Completed
   sudo k3s etcdctl endpoint status --cluster -w table   # 3 members, all healthy
   ssh node-57415585 'grep KAIROS_VERSION /etc/kairos-release; k3s --version'
   ```
10. PR 2: `…-node-9c271a15.yaml`. Repeat step 9.
11. PR 3: `…-node-cf1b52c0.yaml`. Repeat step 9.
12. PR 4: `git mv` all three to `archive/`, trim `kustomization.yaml` back to
    `namespace.yaml`.

**Never** archive while any node is mid-upgrade. `prune: true` deletes the
`NodeOpUpgrade`, which cascade-deletes the `NodeOp` and its Jobs via the owner
reference — and `handleDeletion` does **not** uncordon, so an in-flight node is
left cordoned with nothing left to release it.

### 6.2 `docs/runbooks/node-upgrade-abort.md`

Use when an upgrade must be stopped before the next node starts.

1. Delete the CR (`selfHeal: false` is what makes this hold):
   ```sh
   kubectl -n kairos-system delete nodeopupgrade <name>
   ```
2. `kairos-upgrade` now shows `OutOfSync`. That is expected and correct.
3. **Manually uncordon any node the operator cordoned** — deletion does not do
   this:
   ```sh
   kubectl get nodes    # look for SchedulingDisabled
   kubectl uncordon <node>
   ```
4. Land a PR removing the manifest from `kustomization.yaml` (move to
   `archive/`) to bring git back in line with the cluster.
5. The manifest name is now burned. Any retry uses a new, never-used name.

### 6.3 `docs/runbooks/node-upgrade-rollback.md`

Kairos boot order is **active → passive → recovery**. An upgrade writes a new
active image and flags the previous one passive; `upgradeRecovery: false`
keeps the recovery partition on the older version as a second escape hatch.

- **Node fails to boot the new image.** Kairos boot assessment falls back to
  the passive (previous) image on its own. Confirm after it comes up:
  ```sh
  ssh <node> 'cat /etc/kairos-release | grep KAIROS_VERSION'
  ```
  Then stop the round — do not author the next node's PR.
- **Node boots but k3s is broken.** Reboot into the passive entry from the
  GRUB menu (console/IPMI access required — this cannot be done from
  Kubernetes). The node rejoins at the previous version.
- **Node is unrecoverable.** With one node down out of three, quorum holds.
  Reinstall it from a `kairos-configs` ISO — note the ISO's baked
  `KAIROS_VERSION` must be bumped first if the rest of the cluster has already
  moved on (see §7, P3).
- **Two nodes down, quorum lost.** Restore from the snapshot taken in 6.1:
  ```sh
  sudo k3s server --cluster-reset --cluster-reset-restore-path=<snapshot>
  ```
  then rejoin the remaining nodes. This is why the snapshot is a prerequisite,
  not a nicety.

### 6.4 `docs/runbooks/etcd-snapshot.md`

`kairos-configs`'s role fragments currently pass only `--cluster-init`,
`--disable=traefik`, `--disable=servicelb` — **there is no automated etcd
backup on either cluster today.** Default k3s snapshots land in
`/var/lib/rancher/k3s/server/db/snapshots`, which is on the node being
rebooted, so an on-node snapshot alone does not protect against losing that
node.

Minimum viable, manual, before every round:

```sh
sudo k3s etcd-snapshot save --name pre-upgrade-$(date +%F)
sudo ls -la /var/lib/rancher/k3s/server/db/snapshots/
# copy OFF the node
scp <node>:/var/lib/rancher/k3s/server/db/snapshots/pre-upgrade-* ./backups/
```

Preferred, and tracked as prerequisite P2 in §7: enable
`--etcd-snapshot-schedule-cron` plus an off-node target
(`--etcd-s3` to the NAS/MinIO) in `kairos-configs/configs/roles/10-server-*.yaml`.
That is a `kairos-configs` change, not a `kairos-gitops` change, and it should
land before the first real `k8s-prod` upgrade.

---

## 7. Prerequisites before the first real upgrade

**P1 — verify the k3s binary actually lives in the immutable image.** This is
the premise the whole design rests on and it is the one thing not yet
confirmed. Kairos persists `/usr/local`, `/etc/systemd`, `/var/lib/rancher`
across upgrades. If k3s was installed to `/usr/local/bin/k3s`, an OS image bump
will not change the running k3s version at all. On any `k8s-dev` node:

```sh
readlink -f "$(command -v k3s)"        # must NOT be under /usr/local
systemctl cat k3s.service | grep ExecStart
```

If either points into `/usr/local`, stop — the "one field bumps both" premise
is false and ADR 0007 needs rewriting before anything else proceeds.

**P2 — etcd snapshot capability.** Manual procedure (6.4) is acceptable to
start. Automated `--etcd-snapshot-schedule-cron` with an off-node target in
`kairos-configs` before the first `k8s-prod` upgrade.

**P3 — decide and document the `kairos-configs` ↔ `kairos-gitops` version
pairing.** The upgrade image lives here in `clusters/*/upgrades/`; the install
image lives in `kairos-configs/scripts/build-iso.sh` as three defaults
(`KAIROS_VERSION`, `HADRON_VERSION`, `K8S_VERSION`). Nothing keeps them in
sync, so after any upgrade a node reinstalled from an existing ISO comes back
*older* than the cluster. `kairos-configs` ADR 0017 already documents this
class of problem for ArgoCD's version and resolves it as "a deliberate,
reviewed pair of changes". Adopt the same rule explicitly:

> Any PR that lands a new image tag in `kairos-gitops/clusters/*/upgrades/`
> must be paired with a PR bumping `build-iso.sh`'s defaults in
> `kairos-configs`, and ISOs rebuilt. Neither merges without the other.

Write this into ADR 0007's Consequences and into the PR template.

---

## 8. ADRs

**`docs/adr/0006-kairos-operator-install.md`** (new)

- Context/Problem: installing `kairos-operator` declaratively from this repo.
- Considered Alternatives: (1) upstream Kustomize at `config/default` pinned by
  git tag only — rejected, upstream tags do not carry their own image;
  (2) vendoring the rendered manifests into this repo — rejected, loses
  upstream fixes and duplicates 333 KB; (3) Helm — rejected, no chart exists;
  (4) upstream Kustomize plus explicit digest pins — chosen.
- Decision: raw Kustomize from `config/default`, `targetRevision` selecting the
  manifest shape, both images pinned by digest in the per-cluster
  `version-patch.yaml`.
- Key consequence, stated prominently: **upstream git tags are source
  templates, not deployment artifacts.** Every operator bump requires reading
  the rendered image, not just moving the tag. Include the v0.1.1→v0.1.0
  evidence and the Renovate mechanism.
- Also covers: `operator-system` (not `kairos-system`) as the operator's own
  namespace; why `CreateNamespace` is unnecessary; the `AppProject` living in
  `base/projects/kairos/` rather than inside either app's base; sync waves
  −1/0/1; the untracked runtime-created `ClusterRole/nodeop-reboot`.

**`docs/adr/0007-node-upgrade-versioning.md`** (new)

- Context/Problem: triggering Kairos OS + k3s upgrades from git, safely, on
  all-control-plane clusters with three etcd members.
- Considered Alternatives, argued rather than omitted:
  1. **Rancher `system-upgrade-controller`** — k3s's own documented mechanism,
     and notably it *does* gate on node readiness between nodes, which is the
     exact gap here. Rejected because it upgrades k3s only: the Kairos OS
     image would still need a separate mechanism, so adopting it means running
     two upgrade systems, and the k3s version is not independently selectable
     from the Kairos image anyway (both come from one tag). Record that the
     rejection is about scope, not about safety — SUC is safer at the
     sequencing layer and that is precisely why per-node manifests are needed
     here.
  2. **Manual `kairos-agent upgrade` per node over SSH** — genuinely
     competitive at three nodes and twice a year, and strictly safer than
     option A. Rejected because it leaves no reviewable artifact and no record
     of which node ran what when — the properties this repo exists to provide.
     Option B recovers most of its safety while keeping the record.
  3. **Manual-sync gate on the trigger Application** (the predecessor repo's
     choice) — rejected: an out-of-band, unrecorded human action on ArgoCD
     state, which is the exact class of action `kairos-configs` ADR 0017
     records destroying a cluster. Per-node manifests bound the blast radius by
     construction instead of by policy.
  4. **External readiness gate / custom controller** — rejected on ADR 0017's
     precedent: bespoke hand-off machinery built around a mechanism that does
     not natively support what is asked of it.
  5. **One manifest per cluster with `concurrency: 1` alone** — rejected for
     `k8s-prod`, adopted deliberately for `k8s-dev` as the measuring
     instrument.
- Decision: immutable dated manifests, `active/`→`archive/` lifecycle,
  additive within a round; per-node manifests on `k8s-prod`, per-cluster on
  `k8s-dev`; auto-sync retained everywhere with `selfHeal: false` on the
  trigger app; the git gate (CODEOWNERS + branch protection + CI) as the
  security boundary.
- Consequences must include, in these words: **`concurrency: 1` limits
  concurrent operator actions but does not guarantee node recovery before the
  next upgrade starts.** Plus: the 120 s preflight deadline and its
  non-retryable failure mode; `force: true` as a footgun; archiving mid-flight
  leaves nodes cordoned; the `kairos-configs` pairing rule (P3); the manual
  etcd snapshot prerequisite (P2).
- Rationale: the unit of commit is made equal to the unit of blast radius,
  which is what makes `commit = deploy` defensible for an operation that runs
  privileged containers and reboots production nodes.

---

## 9. Rollout order

0. **P1** — verify the k3s binary path on a dev node. Everything below is
   conditional on it.
1. PR: CI workflow, `CODEOWNERS`, PR template, branch protection. Merge first —
   these must be in force before anything that can reboot a node exists.
2. PR: `base/projects/kairos/`, `base/kairos-operator/`,
   `base/kairos-upgrade/`, both clusters' `apps/` overlays and `upgrades/`
   scaffolding (namespace only, no upgrade manifest), cluster
   `kustomization.yaml` edits, README fix, ADRs 0006 and 0007, runbooks.
   `kustomize build clusters/k8s-dev` and `clusters/k8s-prod` locally first;
   CI enforces it from here on.
3. Verify on `k8s-dev` only:
   ```sh
   kubectl get appproject kairos -n argocd
   kubectl -n operator-system get pods
   kubectl -n operator-system get deploy operator-kairos-operator \
     -o jsonpath='{.spec.template.spec.containers[0].image}'   # must be the digest
   kubectl get crd | grep kairos
   kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.labels.kairos\.io/managed}{"\n"}{end}'
   ```
4. Verify the same on `k8s-prod`. Operator install is low risk — it installs
   CRDs and a controller, and creates nothing until a `NodeOpUpgrade` exists.
5. Pre-pull the current image on dev nodes, then PR the wiring-validation
   manifest to `k8s-dev` only. Expect `Skipped by preflight` per node and
   **no reboot**. If preflight times out, the pre-pull did not work — fix that
   before going further, and retry under a new manifest name.
6. Archive the validation manifest on `k8s-dev`.
7. **First real upgrade — `k8s-dev`, option A**: target
   `…-k3s-v1.36.1-k3s1` (same Kairos v4.1.2, one k3s minor up). This is the
   first exercise of cordon, drain, Job, sentinel, reboot, and recovery.
   Record all timings per §6.1 step 6. Verify k3s actually changed version —
   this is also the empirical confirmation of P1.
8. Write the measured timings into ADR 0007 as evidence.
9. **First real upgrade — `k8s-prod`, option B**: three PRs, three verification
   gates, one archive PR, per §6.1 steps 8-12. Only after step 7 is confirmed
   healthy on `k8s-dev` and P2's snapshot procedure has been exercised at least
   once.
10. Pair with the `kairos-configs` `build-iso.sh` bump (P3) and rebuild ISOs.
