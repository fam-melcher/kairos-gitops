# Verdict — review of `kairos-operator-upgrade-plan.md`

- Reviewer role: senior platform architect, adversarial read
- Date: 2026-07-25
- Verdict: **Do not implement as written.** The GitOps skeleton is sound and
  mostly correct. The operational safety model is not, and one load-bearing
  "verified fact" is factually wrong. Three blockers, ten majors below.

Everything in this document was checked against primary sources: the
`kairos-operator` repository at the exact tags `v0.1.0` and `v0.1.1`
(cloned, `kustomize build` run, controller Go source read), the Quay
registry API, `argoproj/argo-cd` `v3.4.5` `manifests/install.yaml`, and the
working trees of `kairos-gitops` and `kairos-configs` (the repo the plan
calls `homelab-kairos` — see M12). Line references are to those tags.

---

## Summary scorecard

| Area | Verdict |
| --- | --- |
| Repo structure / Kustomize layout | Correct, matches ADR 0002 + ADR 0005 |
| Namespace correction (`operator-system`) | Correct, well caught |
| `clusterResourceWhitelist` contents | Correct and complete (verified against build output) |
| Immutable dated manifest names | Correct, and correctly justified from controller source |
| Operator version pinning | **Wrong — see B1** |
| Node-upgrade safety on 3-node etcd | **Unsound — see B2** |
| First "zero-risk" upgrade manifest | **Likely to fail in practice — see B3** |
| `AppProject` design + rationale | Reasoning error, wrong threat model (M1, M2) |
| Drain safety assumptions | Not what the operator actually does (M3) |
| Backup / rollback / recovery | Absent (M6, M7) |
| ADR discipline vs. this repo's own conventions | Missing Considered Alternatives (M10) |

---

## Blockers

### B1 — The operator version pin does not do what the plan says it does

The plan asserts, as a verified fact:

> `config/default/kustomization.yaml` … pins the controller image to
> `quay.io/kairos/operator:v0.1.1` in-tree — the tag and the manifests move
> together, so pinning `targetRevision` alone is sufficient (no separate
> image override needed).

This is false. At git tag `v0.1.1`:

```
config/default/kustomization.yaml:51    value: quay.io/kairos/operator:v0.1.0
config/default/kustomization.yaml:62    value: quay.io/kairos/operator-node-labeler:v0.1.0
config/manager/kustomization.yaml:14    newTag: v0.1.0@sha256:08e8d5b1b9af44e0b59cda3960fdfc568ed359c2bdbfa792be01d67caa0eb866
```

`kustomize build config/default` at that tag emits:

```
- name: OPERATOR_IMAGE
  value: quay.io/kairos/operator:v0.1.0
- name: NODE_LABELER_IMAGE
  value: quay.io/kairos/operator-node-labeler:v0.1.0
image: quay.io/kairos/operator:v0.1.0
```

`quay.io/kairos/operator:v0.1.1` **does** exist on Quay. Upstream simply does
not reference it from its own manifests.

This is not a one-off typo — it is how this project releases. At tag
`v0.1.0`, `config/default` pins `v0.1.0-beta8`. The v0.1.1 release notes
contain the line *"Update quay.io/kairos/operator Docker tag to v0.1.0 by
renovate[bot] (#134)"* — Renovate bumps the manifest to the **previous**
release's image after each release is cut. **`config/default` is
structurally always one release behind its own git tag.**

Three consequences:

1. `targetRevision: "v0.1.1"` deploys the **v0.1.0** controller binary. Every
   behavioural claim in the plan that was read from source at tag `v0.1.1`
   is being asserted about a binary that will not be running. (I checked:
   the preflight mechanism and `uncordonOnFailure` both exist in `v0.1.0`
   source too, so the plan's specific claims happen to survive — by luck,
   not by design.)
2. The plan's stated reason for having no image override ("the tag and the
   manifests move together") is exactly backwards. They provably do not.
3. `config/default`'s JSON6902 image patch **overwrites** `config/manager`'s
   `newTag: v0.1.0@sha256:08e8…` with a bare, digest-free tag. The upstream
   digest pin is silently discarded, leaving a mutable tag plus
   `imagePullPolicy: IfNotPresent`.

**Required fix.** Add an explicit image override in
`base/kairos-operator/` (Kustomize `images:` on the rendered Application is
not possible — the Application wraps a remote source, so this must be a
`kustomize.images` entry in the Application's `spec.source.kustomize` block,
or an `--images` style override):

```yaml
spec:
  source:
    repoURL: https://github.com/kairos-io/kairos-operator
    path: config/default
    kustomize:
      images:
        - quay.io/kairos/operator=quay.io/kairos/operator:v0.1.1@sha256:<digest>
```

Note the `NODE_LABELER_IMAGE` env var is **not** covered by a Kustomize
image transform — it is a plain env value. Overriding it needs a
`kustomize.patches` entry on the Deployment, or you accept a v0.1.0
node-labeler alongside a v0.1.1 controller. Decide deliberately and write it
into the ADR; do not leave it implicit.

Also add an ADR consequence: **every operator bump requires checking the
rendered image, not just the tag.** That is a permanent tax this upstream
imposes.

### B2 — `concurrency: 1` does not prevent etcd quorum loss

The plan's Decision 2 states:

> `concurrency: 1` on every `NodeOpUpgrade` is still non-negotiable given the
> all-control-plane/all-etcd topology (ADR 0006) — draining two of three etcd
> members at once loses quorum.

`concurrency: 1` is necessary but **not sufficient**, and the plan treats it
as if it were the whole answer.

Traced through the controller (`internal/controller/nodeop_controller.go`):

- `countRunningJobs` (:1442-1455) holds the concurrency slot while a node is
  `Preflight`/`Pending`/`Running`, **or** `Completed` with
  `RebootStatus == Pending`.
- `RebootStatus` flips to `Completed` in `processRebootStatus` (:837-850) as
  soon as `isRebootPodCompleted` returns true.
- `isRebootPodCompleted` (:1190-1219) returns true when the reboot Pod has
  `phase == Succeeded` **and** carries the `kairos.io/reboot-state:
  completed` annotation.
- The reboot Pod (:1029-1110) writes that annotation itself, sleeps 5
  seconds, calls `nsenter -i -m -t 1 -- reboot`, `break`s, and exits 0.

So the slot is released **at the moment the reboot is initiated**, not when
the node comes back. There is no node-`Ready` gate, no etcd-health gate, and
no post-reboot rejoin check anywhere in this controller.

Failure mode on a 3-node all-etcd cluster:

1. Node A finishes its upgrade Job, annotates, reboots. Slot freed.
2. Controller immediately cordons, "drains", and starts the upgrade Job on
   node B while A is still down.
3. If A comes back within the several minutes B's job takes (image pull +
   partition write), you got away with it. If A does **not** come back —
   bad image, failed boot assessment, hardware — B reboots anyway.
4. Two of three etcd members down. Quorum lost. Cluster is dead, and the
   remaining node cannot serve the API you would use to stop it.

`stopOnFailure: true` does not save you: node A's status is `Completed` (its
Job succeeded), and "node never rejoined" is a condition the operator never
evaluates.

**Required before any real upgrade reaches `k8s-prod`:**

- Timing this on `k8s-dev` is mandatory, not optional. Measure wall-clock
  from node A's reboot to node A `Ready`, and from node B's job start to
  node B's reboot. If the first is not comfortably shorter than the second,
  the design has no margin.
- Even with margin, you have a race, not a guarantee. State that explicitly
  in ADR 0007 as an accepted risk with a named mitigation, or add one:
  - an etcd snapshot taken immediately before the upgrade (see M6), or
  - a manual node-by-node procedure for `k8s-prod` (one `NodeOpUpgrade` with
    a single-node `nodeSelector` per node, merged separately), which converts
    the race into a human gate at the cost of three PRs per upgrade, or
  - upstream issue / PR asking for a node-Ready gate.

Whatever you choose, the current text — which presents `concurrency: 1` as
closing this risk — must be corrected. It does not.

### B3 — The preflight deadline is hard-coded at 120s and covers the image pull

The plan's centrepiece safety idea is the first `NodeOpUpgrade` targeting
the version nodes already run, so preflight skips every node.

The preflight Pod is built at `nodeop_controller.go:1648-1704`:

```go
ActiveDeadlineSeconds: &deadline,   // :1681
Image: image                        // :1649-1652 → defaults to Spec.Image
```

and the deadline comes from `buildUpgradePreflight`
(`nodeopupgrade_controller.go`), which hard-codes:

```go
deadline := int32(120)
```

`NodeOpUpgrade` exposes **no field** to change it. Pod-level
`activeDeadlineSeconds` starts counting at Pod start and **includes image
pull and unpack time**. The preflight image defaults to the NodeOp's image —
i.e. the full hadron OS image. The ISO built from that same image in
`kairos-configs/build/iso/` is 450 MB; the OCI image pulled and unpacked to
containerd is larger.

On deadline expiry: Pod → `Failed`, `advancePreflight` (:1554-1566) marks the
node `Failed`, and with `stopOnFailure: true` the whole upgrade halts
(`manageJobCreation` :1322-1325).

And because the child `NodeOp` already exists, the `NodeOpUpgrade` is
**permanently stuck** — the controller never re-creates the child
(`nodeopupgrade_controller.go:62-93`, correctly identified in the plan). You
must author a new dated file to retry.

There are only two escapes, and both are bad:

- `force: true` — disables preflight entirely
  (`buildUpgradePreflight` returns `nil` when Force is set). On the plan's
  first manifest this converts the "zero-risk no-op" into **a real upgrade of
  every node**. This is a loaded footgun sitting one field away from the
  documented recovery path; call it out explicitly in the manifest comment.
- Drop `NodeOpUpgrade` and hand-author a `NodeOp` with your own
  `preflight.activeDeadlineSeconds` and `command`. Loses the upgrade
  abstraction.

**Required:** stop describing the first manifest as "zero risk". It is a
registry-throughput test with a 120-second hard deadline and a non-idempotent
failure mode. Budget for it failing on the first node, and pre-pull the
image on `k8s-dev` nodes (`crictl pull`) before the first sync if you want
the wiring test to actually test the wiring. Record the 120s constraint as a
known upstream limitation in ADR 0007.

---

## Majors

### M1 — The `AppProject` rationale confuses two different things

The plan justifies `namespaceResourceWhitelist: */*` with:

> Namespaced kinds are left open (`*/*`) because the operator needs broad
> namespaced verbs — Jobs, DaemonSets, ServiceAccounts, ConfigMaps, Secrets —
> to function at all

This is a category error. An `AppProject` constrains **what ArgoCD may sync
from git**. It has no bearing on what the operator's own ServiceAccount may
do at runtime — that is governed by `operator-manager-role`, the ClusterRole
the operator ships. The Jobs, DaemonSets and ServiceAccounts the operator
creates are created *by the operator*, never by ArgoCD, and are outside the
AppProject entirely.

The correct namespaced whitelist is exactly what the two Applications render.
Verified from `kustomize build config/default` at v0.1.1, the complete
namespaced output is: `ServiceAccount`, `Role`, `RoleBinding`, `Service`,
`Deployment`. Plus `NodeOpUpgrade` for the trigger app. That's it.

As written, `*/*` means a malicious or mistaken commit under
`clusters/*/upgrades/` can make ArgoCD create **any namespaced resource** in
`kairos-system` — which is the one place privileged workloads already run.
The AppProject as specified provides close to zero containment.

Credit where due: the `clusterResourceWhitelist` **is** exactly right. Build
output confirms the only cluster-scoped kinds are `Namespace` (1),
`CustomResourceDefinition` (3), `ClusterRole` (7), `ClusterRoleBinding` (2).
Four entries, complete, nothing extra. Good work.

### M2 — The real threat model is never stated, and full auto-sync makes it the whole security boundary

The plan describes the operator's manager Deployment as
"non-root/restricted, no hostPath" and leaves it there. That is the wrong
object to characterise. The security surface is the workloads the operator
creates:

- Upgrade Job containers: `Privileged: true`, host root mounted at `/host`
  (`nodeop_controller.go:450-470`, :521-560).
- Reboot Pods: `Privileged: true`, `RunAsUser: 0`, `HostPID: true`, and they
  execute `nsenter -i -m -t 1 -- reboot` (:1059-1110).
- Preflight Pods: `hostPath: /` mounted (read-only) (:1694-1701).

So: **anyone who can land a commit under `clusters/*/upgrades/` can run an
arbitrary container image, privileged, with the host filesystem mounted and
host PID namespace, on every node of both clusters** — and with Decision 2
(full auto-sync, commit = deploy) it happens without any further human act.

The plan's own Decision 1 says the AppProject exists "since `NodeOpUpgrade`
can cordon/drain/reboot every node in the cluster." Correct instinct, wrong
control. An AppProject does not gate who may commit.

What actually gates it: branch protection, required review, and `CODEOWNERS`.
`kairos-gitops` currently has **no `.github/` directory at all** — no CI, no
workflows, no CODEOWNERS. (`kairos-configs` has
`.github/workflows/validate.yaml`; this repo has nothing.) The plan's
verification step 1 is "run `kustomize build` locally", which is a
convention, not a control.

**Required additions to the plan:**

- A `.github/workflows/validate.yaml` running `kustomize build` on both
  clusters for every PR. This is also the only thing standing between a typo
  in `clusters/<name>/kustomization.yaml` and the root Application failing to
  render *anything* for that cluster.
- `CODEOWNERS` covering `clusters/*/upgrades/**`.
- Branch protection on `main` requiring both.
- State the threat model in ADR 0007 in these terms. "Scoped narrowly" in an
  AppProject description is not a threat model.

### M3 — The operator's "drain" is not a drain

The plan repeatedly leans on cordon/drain as the safety mechanism ("confirm
one node cordons/drains/reboots at a time"). What the operator actually does
(`nodeop_controller.go:329-415`) is a hand-rolled loop:

```go
podList := &corev1.PodList{}
r.List(ctx, podList)           // all pods, all namespaces
… filter to this node …
r.Delete(ctx, &pod)            // :409 — plain DELETE
```

Properties this has, that a real drain does not:

- **PodDisruptionBudgets are ignored entirely.** It calls DELETE, not the
  Eviction subresource. No PDB in the cluster can slow it down. (Low impact
  today — ArgoCD `v3.4.5`'s `install.yaml` ships no PDBs — but it is a
  property you are silently adopting for every future workload.)
- **It does not wait.** It deletes and immediately logs "Successfully drained
  node" (:412). The upgrade Job starts while pods are still terminating.
- **`DrainOptions.DeleteEmptyDirData` is declared in the CRD and never read.**
  Dead field. (Harmless here, but note five ArgoCD workloads use `emptyDir` —
  `argocd-server`, `argocd-repo-server`, `argocd-dex-server`,
  `argocd-applicationset-controller`, and the `argocd-application-controller`
  StatefulSet. A real `kubectl drain` would have refused without
  `--delete-emptydir-data`. This one won't.)
- **It does nothing for etcd.** On k3s the control plane is not pods — it is
  the `k3s` process. The "drain" cannot and does not cleanly remove an etcd
  member. Member shutdown happens via the reboot, abruptly.

None of that is fatal on its own. It is fatal to the plan's framing, which
implies drain provides safety it does not provide. Restate: **the only thing
sequencing this upgrade is `concurrency: 1` plus wall-clock luck (B2).**

### M4 — The `AppProject` is in the wrong place

`base/kairos-operator/appproject.yaml` is pulled in only by
`clusters/<name>/apps/kairos-operator/`. But `kairos-upgrade`'s Application
also sets `project: kairos-operator`.

So `kairos-upgrade` depends on a resource rendered by a directory it does not
reference. Per this repo's own ADR 0001/0005 convention, an app is disabled
for a cluster by its `apps/<app>/` directory and `resources:` line being
absent. Remove `- apps/kairos-operator` from a cluster's
`kustomization.yaml` and `kairos-upgrade` breaks with
`Application referencing project kairos-operator which does not exist` — and
because ArgoCD refuses to sync an Application in a missing project, the
existing live `NodeOpUpgrade` becomes unmanaged rather than removed.

Put shared cross-app resources in their own directory
(`base/projects/kairos/`, referenced by both overlays, or referenced once
from `clusters/<name>/kustomization.yaml`). Either way, make the dependency
visible.

### M5 — No sync ordering, and the plan explicitly dropped it

`root` renders all of `clusters/<name>/` in one Kustomize build, so on a
fresh cluster it applies simultaneously:

- the `kairos-operator` Application (which installs the CRDs), and
- the `kairos-upgrade` Application (which syncs a `NodeOpUpgrade` CR), and
- the `AppProject` both of them reference.

Two ordering hazards:

1. **AppProject after Application.** ArgoCD orders sync tasks by wave, then
   kind, then name. `AppProject` and `Application` are both unknown kinds to
   ArgoCD's kind-ordering table, so the tiebreak is name — and
   `kairos-operator` (the Application) and `kairos-operator` (the AppProject)
   collide. Ordering is effectively unspecified. Self-corrects on the next
   reconcile, but produces a red Application on first bootstrap.
2. **`NodeOpUpgrade` before its CRD.** `kairos-upgrade` will fail dry-run with
   `no matches for kind "NodeOpUpgrade"` until the operator app's CRDs land.
   Also self-corrects, also noisy.

The predecessor repo (`homelab-gitops`) had
`argocd.argoproj.io/sync-wave: "1"` on both Applications. The plan drops sync
waves without mentioning them. Add explicit waves (`AppProject` wave -1,
`kairos-operator` wave 0, `kairos-upgrade` wave 1), or add
`SkipDryRunOnMissingResource=true` to the trigger app and accept the
AppProject flap. Either is fine — silently having neither is not.

### M6 — No etcd backup anywhere in the picture

This plan rolls reboots across all three etcd members of both clusters. There
is no backup step, and — checked directly — no automated backup exists:
`kairos-configs/configs/roles/10-server-init.yaml` and `10-server-join.yaml`
pass only `--cluster-init`, `--disable=traefik`, `--disable=servicelb`. No
`--etcd-snapshot-schedule-cron`, no `--etcd-s3` target, nothing.

So today the cluster's only recovery path from an etcd failure during upgrade
is reinstalling nodes — which the `kairos-configs` history (ADR 0017) shows
has already happened once, for a smaller reason.

This is arguably out of scope for `kairos-gitops`. It is not out of scope for
the *decision to start rolling-rebooting production*. Either:

- add `--etcd-snapshot-schedule-cron` in `kairos-configs` as an explicit
  prerequisite for ADR 0007, or
- add a manual `k3s etcd-snapshot save` step to the upgrade runbook in ADR
  0007 and state plainly that it is manual.

Do not ship the plan silent on this.

### M7 — No rollback story, and failed nodes are left cordoned and empty

The plan sets `stopOnFailure: true` and omits `uncordonOnFailure` entirely,
which defaults to `false` (`nodeop_types.go`, `+kubebuilder:default=false`).

Consequence of a failed upgrade on node A of three: A stays cordoned, its
workloads have been deleted onto B and C, the `NodeOpUpgrade` is
permanently `Failed` and cannot be retried under the same name, and the plan
offers no documented next step.

Kairos has A/B partitions and a documented fallback boot path. `upgradeActive:
true` / `upgradeRecovery: false` are set but never explained. The ADR needs:

- what "failed" states look like and how to distinguish preflight failure
  (harmless, no cordon — `advancePreflight` :1554 records Failed without
  ever cordoning) from job failure (cordoned, drained, no reboot);
- the manual uncordon command;
- the Kairos fallback-boot procedure for a node that upgraded but won't come
  back;
- an explicit choice on `uncordonOnFailure` — `false` (inspect first) is
  defensible for a 3-node cluster where losing capacity matters less than
  losing evidence, but choose it, don't inherit it.

### M8 — Cross-repo version drift is unaddressed

The upgrade image lives in `kairos-gitops/clusters/*/upgrades/`. The install
image lives in `kairos-configs/scripts/build-iso.sh` as three defaults
(`KAIROS_VERSION=4.1.2`, `HADRON_VERSION=v0.4.0`, `K8S_VERSION=v1.35.5-k3s1`).
Nothing keeps them in sync.

After the first real upgrade, any node reinstalled from an existing ISO
installs an **older** OS than the running cluster, then gets picked up by the
next `NodeOpUpgrade` — or doesn't, if the old dated manifest was archived.

`kairos-configs` ADR 0017 already documents exactly this class of problem for
ArgoCD's version ("two things that must agree… a mismatch would surface
immediately"). This plan introduces a second instance and doesn't mention it.
Add it to ADR 0007's Consequences with the pairing rule spelled out.

### M9 — `active/` → `archive/` is a delete, and the plan documents the file move rather than the effect

The `kairos-upgrade` Application has `prune: true`. Moving a manifest out of
`upgrades/kustomization.yaml` removes it from the rendered output, so ArgoCD
**deletes the live `NodeOpUpgrade`**. The child `NodeOp` carries an
owner reference (`controllerutil.SetControllerReference`,
`nodeopupgrade_controller.go`), so it and its Jobs cascade-delete too.

Two things follow that the plan's comment block does not say:

- **Archiving mid-flight aborts the upgrade.** If you archive while a node is
  cordoned/draining/rebooting, the controlling objects vanish and the node is
  left cordoned with nothing left to uncordon it. The `git mv` step needs a
  hard precondition: *all nodes `Completed`, all nodes `Ready`, then archive.*
- **The "name can never be reused" rule is a convention here, not an
  enforcement.** Once archived, the object is gone from the cluster, so
  re-adding a same-named file *would* re-trigger. The plan states the rule
  correctly but implies the controller enforces it. It doesn't — the
  controller's once-only behaviour only applies while the object exists.

Also: `archive/` files are pure git history. That's fine, but say so — a
reader seeing `archive/` next to `active/` may assume both are synced.

### M10 — No Considered Alternatives, in a repo whose every ADR has one

`kairos-gitops` ADRs 0001, 0002, 0003, 0005 and `kairos-configs` ADRs 0006,
0009, 0012, 0017 all carry an explicit Considered Alternatives section, and
in several cases that section is where the actual reasoning lives. This plan
proposes writing two more ADRs and skips the discipline in the plan itself.

At minimum, the following must be weighed and rejected in writing:

- **Rancher's `system-upgrade-controller`** — k3s's own officially documented
  upgrade mechanism. Relevantly, its `Plan` CRD supports `drain` with real
  eviction semantics and gates on node readiness between nodes, which is
  precisely the gap in B2. Rejecting it in favour of `kairos-operator` is
  probably right (it upgrades k3s, not the Kairos OS, so you'd need both) —
  but it has to be an argued rejection, not an omission.
- **Manual `kairos-agent upgrade` per node**, node by node, out of band. Given
  a 3-node homelab with a 2-of-3 quorum and no etcd backups, "three SSH
  sessions twice a year" is a serious competitor to a full GitOps upgrade
  pipeline, and the plan should say why it loses.
- **Manual-sync gate on the trigger app** — the predecessor repo's choice
  (`homelab-gitops/argocd/applications/ops-upgrades-application.yaml`, no
  `automated:` block, "Manual sync only"). The plan records this as a user
  decision and moves on. Decision 2 is the highest-consequence decision in the
  document; the ADR must carry the trade-off, not just the outcome.

### M11 — The verification section oversells step 4 and is wrong about step 6

**Step 4** claims the preflight-skip run "proves the operator/CRD/ArgoCD
wiring end-to-end". It proves: root → Kustomize → Application →
`NodeOpUpgrade` → `NodeOp` → preflight Pod → image pull → skip verdict. It
does **not** exercise cordon, drain, the upgrade Job, the sentinel, the reboot
Pod, or reboot ordering — i.e. every part that can take the cluster down. Say
what it covers, and say what it doesn't.

Also note `NodeOp.status.phase` cannot become `Completed` while
`NodeStatuses` is empty (`nodeop_controller.go:742` requires
`len(...) > 0`). If nodes are not yet labelled `kairos.io/managed=true` when
the CR lands, the phase sits at `Running` indefinitely, then self-corrects
once the node-labeler DaemonSet catches up. Don't read that as a failure.

**Step 6** says a real upgrade test must wait "once a new hadron/k3s release
exists to target". That is factually wrong — a valid target exists right now.
Verified against the Quay tag list for `kairos/hadron`:

```
v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.34.8-k3s1
v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1   ← currently running
v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.36.1-k3s1   ← available now
```

Same Kairos v4.1.2, k3s v1.35.5 → v1.36.1, one minor version, no skew
problem. That is the ideal first real test: it changes k3s and nothing else,
on `k8s-dev`, today. Rewrite step 6 to use it.

(Incidentally this also *supports* the plan's k3s claim — see "What holds up"
below.)

### M12 — Repo naming in the plan is wrong and will mislead

The plan refers throughout to `homelab-kairos` and to `../homelab-gitops`.
Those are local checkout directory names. The actual remotes are:

- `/Users/michael/dev/homelab-kairos` → `github.com/fam-melcher/kairos-configs`
- `/Users/michael/dev/kairos-gitops` → `github.com/fam-melcher/kairos-gitops`

`kairos-gitops`'s own README and every one of its ADRs already call the
provisioning repo **`kairos-configs`**. A plan destined to become ADRs 0006
and 0007 in this repo must use `kairos-configs`, or the ADR series
immediately contradicts itself. Same for `../homelab-gitops` — name it by its
remote or describe it as "the abandoned predecessor GitOps repo".

---

## Minors

- **`CreateNamespace=true` is redundant on the operator app.**
  `config/default` renders a `Namespace/operator-system` object itself
  (confirmed in build output). Harmless, but the comment implies it's load-
  bearing. It isn't.
- **"both clusters identical" is stated then contradicted.** The
  `kairos-upgrade` Application's `path:` differs per cluster
  (`clusters/k8s-dev/upgrades` vs `clusters/k8s-prod/upgrades`). Minor, but
  it is the kind of copy-paste the repo's version-patch pattern exists to
  avoid — consider a `base/kairos-upgrade/` with a per-cluster path patch,
  which would also make the "no base needed" claim unnecessary.
- **The operator creates an untracked cluster-scoped object.**
  `ensureClusterRBAC` (`nodeop_controller.go:935-959`) creates a ClusterRole
  named `nodeop-reboot` at runtime — no `operator-` prefix, no ArgoCD
  tracking labels. ArgoCD will never see it, `prune` will never remove it,
  and it survives uninstalling the operator. Worth one line in ADR 0006 so a
  future reader isn't confused by an orphan ClusterRole.
- **`kairos-system` has no Pod Security Admission labels.** The Jobs that run
  there are privileged / hostPID / hostPath `/`. k3s does not enforce a
  restricted baseline by default so this works today, but the moment PSA is
  enabled cluster-wide the namespace needs
  `pod-security.kubernetes.io/enforce: privileged`. Add the label now while
  it costs nothing. (The predecessor repo had a `k3s-pod-security-nodeop`,
  suggesting this was on the radar before.)
- **ADR number collision.** This plan creates `kairos-gitops` ADR 0006
  ("kairos-operator install") while repeatedly citing `kairos-configs` ADR
  0006 ("HA control plane topology"). The plan qualifies it; the resulting
  ADR files must too, every single time, or use the repo name in the
  citation.
- **`kairos-configs` ADR 0006 says four nodes; both clusters have three.**
  Verified: `clusters/k8s-dev/nodes/` and `clusters/k8s-prod/nodes/` each hold
  three node directories. The plan's "two of three" arithmetic is right for
  today; the cited ADR says "currently planned: four" and notes four tolerates
  the same single failure as three. Phrase the quorum argument in terms of
  `floor(n/2)+1` rather than hardcoding "two of three", so it survives the
  fourth node.
- **`imagePullPolicy: IfNotPresent` + a mutable tag** (see B1) means a
  re-push of `quay.io/kairos/operator:v0.1.0` changes behaviour on
  newly-scheduled pods only, silently and inconsistently. Pin by digest.

---

## What holds up

Stated plainly, because it's most of the document and it was checked:

- **`nodeSelector` shape is correct.** `NodeOpUpgradeSpec.NodeSelector` is a
  `*metav1.LabelSelector` (`nodeopupgrade_types.go`), so `matchLabels:` is
  right — not the bare map an author working from memory would write.
- **`kairos.io/managed=true` is real and auto-applied.**
  `cmd/node-labeler/labeler.go:18` defines it; the node-labeler DaemonSet
  applies it (`nodelabeler_daemonset_controller.go:34-35`).
- **The `operator-system` correction is right and materially important.**
  Build output confirms `Namespace/operator-system`, `namePrefix: operator-`.
  The predecessor repo's `kairos-system` destination would have silently
  mismatched exactly as the plan says.
- **`clusterResourceWhitelist` is complete.** Four entries; build output has
  nothing cluster-scoped outside them. No cert-manager, no webhooks, no
  NetworkPolicy, no Prometheus — all those blocks are commented out in
  `config/default/kustomization.yaml` upstream.
- **`ServerSideApply=true` is genuinely needed.** `kustomize build
  config/default` emits 333 KB, dominated by the `osartifacts` CRD. The
  262 KB last-applied-configuration limit is a real constraint here, not a
  copied-forward habit.
- **Immutable dated names are functionally required, and the plan's source
  citation is correct.** `nodeopupgrade_controller.go:62-93` reads exactly as
  described: `Get` the child `NodeOp` by the parent's own name, create only on
  `IsNotFound`, otherwise copy status. Editing `spec.image` in place is a
  no-op. Deriving that from controller source rather than docs prose is the
  right instinct and the right result.
- **No Helm chart exists upstream.** Confirmed — `config/` is raw Kustomize
  with no `chart/` anywhere in the tree.
- **`path: config/default` will build under ArgoCD.** All of its bases
  (`../crd`, `../rbac`, `../manager`) are in-repo relative paths — no remote
  bases, no Helm inflation, nothing needing `--enable-helm` or a relaxed load
  restrictor.
- **The upgrade image tag exists.** Verified via the Quay API:
  `v0.4.0-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1` is a live tag.
- **The "one field bumps both OS and k3s" claim is supported.** The plan
  sourced it from a search snippet, which is weak. Stronger evidence: Quay
  publishes the *same* Kairos v4.1.2 / hadron v0.4.0 build against three
  different k3s versions (`v1.34.8`, `v1.35.5`, `v1.36.1`) plus three k0s
  variants. Separate tags per k3s version only make sense if the k3s binary
  is baked into the image. Residual unverified piece: that an in-place
  `kairos-agent upgrade` actually swaps the *running* k3s binary rather than
  leaving one on a persistent partition. That is exactly what the M11 step-6
  test (v1.35.5 → v1.36.1, OS unchanged) would prove, which is another reason
  to do it on `k8s-dev` now.
- **The preflight pull is a useful side effect.** Because the preflight Pod
  defaults to the NodeOp's image, it pre-pulls the OS image onto each node
  before the real work — good design, worth noting in the ADR (and see B3 for
  the deadline it collides with).
- **`README.md` really is stale.** It still documents the `<app>.yaml`
  pointer file that ADR 0005 removed. Fixing it while here is right.
- **The overall Kustomize shape is right.** `targetRevision` absent from
  `base/`, supplied by a per-cluster strategic-merge patch, one line added to
  `clusters/<name>/kustomization.yaml` — exactly ADR 0002 + ADR 0005, no new
  indirection invented.

---

## What I'd need to see before approving

1. **B1** fixed: explicit image pin (digest) for the controller and a stated
   decision on `NODE_LABELER_IMAGE`; the false "tag and manifests move
   together" claim removed and replaced with the real upstream behaviour.
2. **B2** honestly stated: `concurrency: 1` documented as necessary-not-
   sufficient, with measured timings from `k8s-dev` and a named mitigation
   for `k8s-prod`.
3. **B3** accounted for: the 120s hard-coded preflight deadline documented,
   the first manifest re-framed, `force: true`'s footgun called out in the
   manifest comment.
4. **M1** corrected: `namespaceResourceWhitelist` narrowed to the five kinds
   actually rendered plus `NodeOpUpgrade`, and the AppProject's rationale
   rewritten to say what an AppProject actually constrains.
5. **M2** addressed: CI running `kustomize build`, `CODEOWNERS` on
   `clusters/*/upgrades/**`, branch protection — as part of *this* change, not
   a follow-up. With full auto-sync these are the only controls that exist.
6. **M6/M7**: an etcd snapshot step (automated or explicitly manual) and a
   written rollback/recovery runbook in ADR 0007.
7. **M10**: a Considered Alternatives section covering
   `system-upgrade-controller`, manual per-node upgrade, and the
   manual-sync gate.
8. **M12**: `homelab-kairos` → `kairos-configs` throughout.

Items M3, M4, M5, M8, M9, M11 and the minors should land in the same pass but
are not, individually, approval gates.

The skeleton is good. The blast-radius reasoning is where the plan's
confidence outruns its evidence, and that is precisely the part that reboots
production.
