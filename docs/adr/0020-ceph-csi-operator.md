# 0020 — Move ceph-csi-rbd from the Helm chart to the Ceph-CSI Operator

- Status: Accepted (cutover done 2026-11-28)
- Date: 2026-11-28

Number 0020 was free on `origin/main` (the last ADR there is 0018).

Anything this ADR could not check from the repositories and release notes is
marked **unverified**. Nothing on the cluster was inspected while writing it:
there was no `kubectl`, no `ssh`, no manifest change. Every statement about live
objects below (PV fields, existing StorageClass, Secret namespace) is derived
from this repo's manifests and must be confirmed in step 0 of the plan.

## Context

### The deprecation

ADR 0010 installs `ceph-csi-rbd` from the upstream Helm chart
(`https://ceph.github.io/csi-charts`), pinned to `3.18.2` in
`clusters/k8s-prod/apps/ceph-csi-rbd/version-patch.yaml`, with per-cluster
values inline in `helm-values-patch.yaml`. Renovate tracks the chart version
(ADR 0017, `.github/renovate.json5`).

The ceph-csi v3.18.0 release notes
(`gh api repos/ceph/ceph-csi/releases/tags/v3.18.0 --jq .body`) say, verbatim:

> **Migration**: Ceph-CSI v3.17+ officially recommends using Ceph-CSI-Operator
> as the supported deployment mechanism. Refer to Migration.md for more details.
> **Deprecation**: Helm chart deployments are no longer validated by the e2e
> test suite and are **deprecated in v3.18** in favor of the Ceph-CSI Operator.
> Helm charts will be **removed in v3.19** (#6512).

The same notes list "Remove helm tests (#6512)" under CI. v3.18.2 is the
newest 3.18 release (2026-11-02); v3.17.2 was cut on 2026-11-06. **Unverified:**
whether a v3.19 release date exists. Consequence: the chart keeps working
today, but it gets no further testing, and once v3.19 ships there will be no
chart to bump to. Renovate will not notice anything — it proposes chart bumps
until the index stops listing new versions, and then stays silent.

### Our setup

- Driver: `rbd.csi.ceph.com`, one Application `ceph-csi-rbd`, namespace
  `ceph-csi-rbd`, project `default`, `CreateNamespace=true`,
  `managedNamespaceMetadata` carries the privileged PodSecurity labels.
- `csiConfig`: one cluster, `clusterID: dbab1dc0-8c07-11f1-82cc-0025904677a2`
  (the Ceph fsid), one monitor `192.168.30.147:6789`.
- StorageClass `standard-rwo`, default class, pool `k8s-prod-rbd`,
  `imageFeatures: layering`, all four secret parameters pointing at
  `ceph-csi-rbd-credentials` (created by hand with `kubectl`, holds
  `client.k8s-prod-rbd`). The chart creates the StorageClass.
- Provisioner `replicaCount: 3`.
- The Ceph cluster `mimir` runs Reef 18.2.8 and is HEALTH_OK.
- k3s v1.35.10 on k8s-prod (ADR 0018 and the Kairos upgrade PRs). No dev
  cluster currently runs these overlays.

### The one live volume

Exactly one RBD PV exists: the Keycloak CNPG database
(`keycloak/cnpg-keycloak-1`, 5 Gi, `standard-rwo`, `rbd.csi.ceph.com`).
Three properties of that PV decide the whole migration:

1. Its `spec.csi.driver` is `rbd.csi.ceph.com`, so the replacement driver must
   register under exactly that name.
2. Its `volumeHandle` embeds the clusterID (ceph-csi format
   `0001-<len>-<clusterID>-<poolID hex>-<image uuid>`). The new driver must
   resolve the same clusterID string to the same monitors, or every
   operation on the volume fails. **Unverified** against the live PV; the
   format is ceph-csi's, not read from the cluster.
3. Its `nodeStageSecretRef` and `controllerExpandSecretRef` are immutable and
   name the Secret and namespace the StorageClass pointed at when the PV was
   created, presumably `ceph-csi-rbd/ceph-csi-rbd-credentials`
   (**unverified**).

Because Keycloak runs as a single CNPG instance, any pod restart during the
migration is user-visible downtime for login.

## The operator, as found

Latest release at the time of writing: **`v1.1.0`**, published 2026-10-01
(<https://github.com/ceph/ceph-csi-operator/releases/tag/v1.1.0>). It follows
v1.0.5 (2026-09-11) and v1.0.0 (2026-05-18). The default plugin image in
v1.1.0 is ceph-csi **v3.18.1** (PR #632), one patch behind our chart's 3.18.2;
the image can be overridden with a ConfigMap image set (`docs/custom-images.md`,
`Driver.spec.imageSet`).

### Installation artifacts

Two upstream-supported routes, both documented in
`docs/installation.md` at v1.1.0:

| Route | Source | Status per upstream |
|---|---|---|
| Plain YAML | `deploy/all-in-one/install.yaml` (CRDs, RBAC, operator Deployment, NetworkPolicy, Namespace `ceph-csi-operator-system`; 17,629 lines). Also `deploy/multifile/{crd,csi-rbac,operator}.yaml` and `deploy/all-in-one/install-openshift.yaml`. | The "Kubernetes YAML Installation" method. |
| Helm | Repo `https://ceph.github.io/ceph-csi-operator/` (a `gh-pages` `index.yaml` pointing at `.tgz` release assets): chart `ceph-csi-operator` 1.1.0 (operator, CRDs, RBAC) and chart `ceph-csi-drivers` 1.1.0 (Driver, CephConnection, ClientProfile, StorageClass, Secret, ...). | Documented as "Helm Chart Installation (Experimental)": "may not support all production use cases yet". |

There is no OCI registry for the charts that I found. `config/default` in the
repo is **not** a standalone kustomization: it lists
`../crd ../rbac ../csi-rbac ../manager ../network-policy` and sets no
namespace, so unlike `kairos-operator` (ADR 0012) it cannot be pointed at
directly. The operator image is `quay.io/cephcsi/ceph-csi-operator:v1.1.0`.
Kubernetes requirement stated by the operator docs: **1.32+**.

### CRDs

All in API group `csi.ceph.io/v1`:

| Kind | Role | Replaces, in our Helm values |
|---|---|---|
| `Driver` | One per CSI driver; **its `metadata.name` is the CSI driver name**, e.g. `rbd.csi.ceph.com`. Spec carries `controllerPlugin.replicas`, `nodePlugin.*` (`kubeletDirPath`, tolerations, ...), `attachRequired`, `fsGroupPolicy`, `imageSet`, `generateOMapInfo`, `deployCsiAddons`, `log`, `encryption`. The operator also creates the Kubernetes `CSIDriver` object. | `provisioner.replicaCount: 3` (`controllerPlugin.replicas`), everything driver-shaped |
| `OperatorConfig` | Singleton in the operator namespace with `driverSpecDefaults` and operator logging. | chart-wide defaults |
| `CephConnection` | Monitor list (`spec.monitors`), optional read affinity and `rbdMirrorDaemonCount`. | `csiConfig[].monitors` |
| `ClientProfile` | References a `CephConnection`; carries `rbd.radosNamespace` (immutable), `rbd.cephCsiSecrets` and the CephFS/NFS/NVMe-oF equivalents. **Its `metadata.name` is the clusterID** used by StorageClasses, VolumeSnapshotClasses and PV volumeHandles. | `csiConfig[].clusterID`, `rbd.radosNamespace` |
| `ClientProfileMapping` | Maps clusterIDs and pool IDs between peer clusters (mirroring/DR). Not needed. | `cluster-mapping.json` |
| `ClientProfileReplication` | New in v1.1.0 (DR destination mapping). Not needed. | — |

The `ClientProfile` controller writes the legacy `ceph-csi-config` ConfigMap
itself, in the ClientProfile's namespace (`clientprofile_controller.go`), so the
operator reproduces ceph-csi's own configuration from the CRs. Driver,
CephConnection and ClientProfile all live in the **same namespace**
(the controller sets `cephConn.Namespace = clientProfile.Namespace`).

Mapping of our values:

| Today (Helm values) | Operator |
|---|---|
| `csiConfig[0].clusterID: dbab1dc0-...` | `ClientProfile` named `dbab1dc0-8c07-11f1-82cc-0025904677a2` (a UUID is a valid object name) |
| `csiConfig[0].monitors` | `CephConnection.spec.monitors: ["192.168.30.147:6789"]` |
| `provisioner.replicaCount: 3` | `Driver.spec.controllerPlugin.replicas: 3` |
| `storageClass.*` | A `StorageClass` we own (see below); parameters unchanged |
| Secret `ceph-csi-rbd-credentials` | unchanged, stays where it is |
| namespace labels (privileged PodSecurity) | unchanged, stay on the Application |

### The StorageClass

Not owned by the operator in the plain-YAML route: upstream's own guide says
"Create StorageClasses using the upstream Ceph-CSI examples" and requires that
`clusterID` equals the ClientProfile name. v1.1.0 added "automated storage
class creation" (PR #581) and the `ceph-csi-drivers` chart renders
`drivers.rbd.storageClasses`; **unverified** is how the `Driver` CR itself
exposes that, which is why this ADR keeps the StorageClass as a plain manifest
in this repo. StorageClass `parameters` are immutable, so the replacement must
be a verbatim copy of the live object (step 0 captures it).

### Does the existing PV keep working?

Upstream's guide says so, by design:

> The ClientProfile name **must exactly match** the `clusterID` value in your
> existing StorageClasses. This allows your existing StorageClasses to work
> seamlessly with the operator without modification.

and a `Driver` named `rbd.csi.ceph.com` registers the same driver name. The
plugin code is the same ceph-csi, reading the same RADOS omap journal in the
pool, so a PV whose volumeHandle names clusterID `dbab1dc0-...` resolves to the
same image. **Unverified on this cluster**; that is what step 3 proves before
anything irreversible happens to Keycloak.

### Official migration guide

`docs/migration.md` at v1.1.0
(<https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/docs/migration.md>),
"Ceph-CSI to Ceph-CSI-Operator Migration Guide", with a Helm track. Its
constraints, quoted:

> **1. Existing PersistentVolumes and Secret Namespace:** Existing
> PersistentVolumes contain **immutable** references to secrets in the old
> namespace [...] You **MUST keep** the old CSI secrets in the original
> namespace [...] You **CANNOT** delete the old namespace where secrets are
> referenced.
>
> **2. Migration Downtime:** After removing existing Ceph-CSI components: New
> Pods cannot mount PVCs until migration is completed. New PVCs or
> VolumeSnapshots cannot be created until drivers are running. Existing Pods
> using RBD/CephFS kernel mounter will continue to work (as long as they are
> not restarted). Any Pod that restarts or gets rescheduled before the new CSI
> driver is running will fail to mount volumes.

Its procedure for a Helm install is: back up the ConfigMaps, workloads, RBAC
and CSIDriver; `helm uninstall`; install the operator; create the
`CephConnection` and a `ClientProfile` named like the old clusterID; deploy the
`Driver`. Verification is: driver pods running, "existing PVCs remain in
`Bound`", new provisioning works.

### Can both run side by side?

**No, and the operator enforces it.** `LoadAndValidateDesiredState` in
`driver_controller.go` refuses to reconcile a `Driver` if a `CSIDriver` with
that name exists without the operator's `csi.ceph.io/ownerref` annotation
("Desired name already in use by a different CSI Driver"). The chart's
`csidriver-crd.yaml` template creates exactly such a `CSIDriver`. Independently,
two node plugins for `rbd.csi.ceph.com` would fight over
`/var/lib/kubelet/plugins/rbd.csi.ceph.com/csi.sock`. The old chart must be
gone before the new Driver comes up; the migration is a cutover, not a
rolling move. The operator itself (CRDs, controller) can be installed beforehand
because with no `Driver` CR it touches nothing.

### Compatibility

- **Ceph Reef 18.2.8.** ceph-csi's README support matrix at v3.18.2 lists
  Pacific (>= 16.2.0) as the minimum Ceph version for every RBD feature we use
  (layering images, expand, snapshots). Reef is above that. The operator docs
  state no Ceph requirement beyond "a supported version"
  (`kubernetes-installation.md`). No release notes of operator v0.6.0, v1.0.0,
  v1.0.5 or v1.1.0, and none of ceph-csi v3.18.0, mention Reef or any EOL.
  **Unverified:** the Reef end-of-life date, which is a Ceph project matter
  (docs.ceph.com/en/latest/releases/); if Reef is past EOL the real driver for
  upgrading mimir is Ceph, not the CSI driver, and nothing in these projects
  blocks Reef today.
- **Kubernetes / k3s.** ceph-csi v3.18.2 is tested on Kubernetes 1.34, 1.35 and
  1.36; v3.18.0 notes say CI "start[s] testing with Kubernetes 1.36". The
  operator's floor is 1.32. k3s v1.35.10 is inside both. k3s 1.36 is covered
  by ceph-csi's matrix; whether the *operator's* CI exercises 1.36 is
  **unverified**.
- **Image drift.** Operator v1.1.0 ships ceph-csi v3.18.1; today we run 3.18.2.
  Unless an image set override is added, the move is a one-patch downgrade of
  the driver code. Unverified whether anything in 3.18.2 matters for us.

## Options considered

### A. Stay on the 3.18 chart and freeze Renovate

Cheapest today: no change, nothing to break. The chart works at 3.18.2 and
`rbd` provisioning for one volume is not demanding. Costs: upstream no longer
tests it; the chart disappears at v3.19; ceph-csi security fixes continue to
land on the images, but the repo would need an image override on the chart or a
frozen chart with a stale image; and eventually the migration has to be done
anyway, possibly under pressure and with the chart already gone from the index
(it would remain downloadable, but unmaintained). Renovate needs a
`ceph-csi-rbd` `enabled: false` rule or it will start proposing a v3.19 that
does not exist as a chart. This is a deferral, not an alternative.

### B. The operator, installed from upstream's plain YAML (recommended)

`deploy/all-in-one/install.yaml` at tag `v1.1.0` from the git repo, plus our own
`Driver`, `CephConnection`, `ClientProfile` and `StorageClass` manifests. It is
the same shape ADR 0004 and ADR 0012 chose: deploy what the project publishes,
pinned by git tag, with a Renovate `github-tags` manager. The YAML route is the
one upstream does not label experimental. Our manifests are small, readable
and reviewable; nothing is a multi-line values string that kustomize cannot
validate (ADR 0010's complaint).

### C. The operator, installed from upstream's Helm charts

`ceph-csi-operator` and `ceph-csi-drivers` charts from
`https://ceph.github.io/ceph-csi-operator/`. Renovate has a native `helm`
datasource for it and the drivers chart can render StorageClass and Secret.
Rejected for now because upstream calls this route experimental, because it
reintroduces the inline-values pattern whose only check is `helm template`, and
because a `Secret` rendered from values would put a key into git (ADR 0010
keeps it out-of-band deliberately). Revisit when upstream drops the label.

### D. Other upstream methods

- **Plain ceph-csi manifests (`deploy/rbd/kubernetes`)**: ADR 0010 already
  rejected them (hardcoded `namespace: default`, missing ConfigMaps), and
  upstream lists the operator, not the manifests, as the supported route.
- **OLM / OperatorHub bundle**: upstream's docs do not describe this route for
  Kubernetes; this cluster has no OLM. Not pursued. **Unverified** whether a
  bundle is published.
- **Rook**: only relevant for Ceph clusters Rook manages; `mimir` is external.

## Decision

Take option B, in this order, over three pull requests, and do not combine
them. Do it in a planned window, not on a Renovate-driven schedule: the chart
works until v3.19, so the work is not urgent, but it should be finished before
v3.19 ships.

Concrete shape (ADR 0025 later wrapped `install.yaml` in a local Kustomization, to
patch it; the version now sits in its URL):

1. New Application `ceph-csi-operator`: source
   `https://github.com/ceph/ceph-csi-operator`, `path: deploy/all-in-one`,
   `directory.include: install.yaml` (the sibling `install-openshift.yaml`
   needs a `SecurityContextConstraints` CRD that k3s lacks),
   `targetRevision: v1.1.0` in `version-patch.yaml`, destination namespace
   `ceph-csi-operator-system`, `ServerSideApply=true` (the file is 17.6k
   lines of CRD; see ADR 0003 and ADR 0012 for the same constraint). The file
   carries its own `Namespace`, so no `CreateNamespace`. This Application gets
   either the `default` project or, following ADR 0013, its own `AppProject`
   with `sourceRepos` limited to the operator repository and a cluster
   resource allow-list measured from the rendered file (open question 2).
2. The existing Application `ceph-csi-rbd` is **kept** (same name, namespace
   `ceph-csi-rbd`, `CreateNamespace`, privileged labels) but its source
   changes from the chart to a path in this repo holding `Driver`
   `rbd.csi.ceph.com`, `CephConnection`, `ClientProfile` and `StorageClass`.
   Keeping the Application and the namespace is deliberate: the namespace is
   where the immutable Secret reference points and where the Secret lives, and
   it is never deleted by Argo.
3. Driver, CephConnection, ClientProfile and the image set ConfigMap go into
   namespace **`ceph-csi-operator-system`**, the operator's own namespace, and
   the plugins run there. See "Namespace design" below for why this replaced
   the first draft (CRs in `ceph-csi-rbd`). The credentials Secret stays in
   `ceph-csi-rbd`.
4. `ClientProfile` is named with the existing fsid, `StorageClass` is a
   verbatim copy of the live `standard-rwo`.
5. Renovate: a `github-tags` custom manager for
   `clusters/*/apps/ceph-csi-operator/version-patch.yaml`
   (`depNameTemplate: ceph/ceph-csi-operator`), and removal of the
   `ceph-csi-rbd` helm manager after PR 3.

### Namespace design

Found on the live cluster after step 1: the operator logs
`manager will only watch for resources in the operator deployed namespace
{"error": "WATCH_NAMESPACE must be set"}`. The first draft of this ADR assumed
the CRs could live in `ceph-csi-rbd`. Read at tag v1.1.0:

- `cmd/main.go`: the manager always caches `OPERATOR_NAMESPACE`; additionally,
  `WATCH_NAMESPACE` is split on `,` and each entry is added. Empty or unset is
  not "all namespaces": it only logs the error above and watches the operator
  namespace. `install.yaml` sets `WATCH_NAMESPACE: ""`.
- `driver_controller.go`: the controller and node plugin workloads are created
  in the Driver's own namespace. The ServiceAccount names default to
  `ceph-csi-operator-<type>-{ctrlplugin,nodeplugin}-sa`
  (`CSI_SERVICE_ACCOUNT_PREFIX=ceph-csi-operator-`). The image set ConfigMap is
  read from the Driver's namespace (per-Driver) or the operator namespace
  (OperatorConfig). An `OperatorConfig` is optional (NotFound is ignored).
- `clientprofile_controller.go`: the CephConnection is looked up in the
  ClientProfile's namespace and `ceph-csi-config` is written there; the plugins
  mount it from the Driver's namespace, so all three share one namespace.
- `deploy/all-in-one/install.yaml`: the plugin ServiceAccounts exist only in
  `ceph-csi-operator-system`, and every RoleBinding and ClusterRoleBinding for
  them has that namespace hard-coded as subject.
  `ceph-csi-operator-rbd-ctrlplugin-cr` grants `get,list,watch` on `secrets`
  cluster-wide, so the provisioner can read
  `ceph-csi-rbd/ceph-csi-rbd-credentials` from the other namespace.
  Upstream's own guide (`kubernetes-installation.md`) deploys Driver,
  CephConnection and ClientProfile into `ceph-csi-operator-system`.

Two designs:

- **(a)** all operator CRs in `ceph-csi-operator-system`, plugins running there.
  The documented standard; works with the stock install; no change to the
  operator Application.
- **(b)** keep CRs in `ceph-csi-rbd`, set `WATCH_NAMESPACE=ceph-csi-rbd` on the
  operator Deployment. Needs a patch of upstream's Deployment (our operator
  Application is a plain directory source, so this means a kustomize wrapper),
  and the plugins would run in `ceph-csi-rbd` where no ServiceAccount or
  binding exists: each plugin ServiceAccount, and every Role, RoleBinding and
  ClusterRoleBinding, would have to be re-created by us.

**Chosen: (a).** (b) swaps a supported layout for a hand-maintained fork of
upstream's RBAC that must be re-checked at each operator bump. The cost of (a)
is that the pods run in a namespace without our privileged PodSecurity labels;
k3s does not enforce PodSecurity today (see the Application comment), and if
that changes the label has to be added to `Namespace/ceph-csi-operator-system`.
The `ceph-csi-rbd` namespace stays (Application destination, labels, the
Secret) but holds no workload. The cross-namespace sync needs no AppProject
change: `ceph-csi-rbd` uses project `default`.

The immutable PV secret references are untouched: they name
`ceph-csi-rbd/ceph-csi-rbd-credentials`, the Secret does not move, and the
provisioner's cluster-wide `get secrets` reaches it.

## Migration plan

Downtime summary, up front: **zero for Keycloak if its pod does not restart
during the window; for provisioning, mounts and any pod restart or reschedule,
an outage of roughly the time the new node plugins need to start (minutes,
estimated, not measured).** Treat the window as a maintenance window, and pin
nothing else that restarts pods into it (no node upgrade round, no Kairos
`NodeOpUpgrade`, no CNPG or Keycloak rollout).

### Step 0 — Preparation (no repo change)

Read-only checks and a safety net, run by hand before PR 1:

- Capture, outside the repo:
  `kubectl get pv,pvc -A -o yaml`, the live StorageClass `standard-rwo`
  (`-o yaml`), the `CSIDriver rbd.csi.ceph.com`, the ConfigMap
  `ceph-csi-config` and `ceph-config`, and the Secret
  `ceph-csi-rbd-credentials` (to an encrypted location).
- Confirm from the PV: `spec.csi.volumeHandle` (clusterID part equals
  `dbab1dc0-...`), `nodeStageSecretRef` and `controllerExpandSecretRef`
  (namespace `ceph-csi-rbd`), `volumeAttributes`.
- Confirm Argo CD does not delete the `ceph-csi-rbd` namespace when the
  Application's source changes (it should not; the plan never deletes the
  Application). **Unverified.**
- Create a restorable copy of the Keycloak data: a CNPG backup if one is
  configured (**unverified** that one is), otherwise `rbd snap create` or
  `rbd export` of the image on mimir, or `pg_dump` from the pod.
- Confirm the `rbd` `client.k8s-prod-rbd` caps work with the operator-managed
  driver: they are the same ceph-csi, so they should; the check is step 3.

Rollback: nothing changed.

### Step 1 — PR 1: install the operator, idle

Repo: `base/ceph-csi-operator/application.yaml`,
`clusters/k8s-prod/apps/ceph-csi-operator/{kustomization,version-patch}.yaml`,
entry in the cluster's app list, Renovate manager. No `Driver`.

Cluster: Argo creates the operator namespace, CRDs and Deployment. The old
chart keeps serving. With no `Driver` CR the operator creates nothing else.

Verify: Application Healthy/Synced; Deployment
`ceph-csi-operator-controller-manager` Ready in `ceph-csi-operator-system`;
CRDs `drivers`, `operatorconfigs`, `cephconnections`, `clientprofiles`,
`clientprofilemappings`, `clientprofilereplications` exist;
`kubectl get pv`, Keycloak pod, `ceph-csi-rbd` pods unchanged; the existing
`CSIDriver` still has no `csi.ceph.io/ownerref` annotation (so the operator
cannot adopt it by accident).

Rollback: revert PR 1; Argo prunes the operator. CRDs are deleted with it;
safe, nothing references them. Keycloak downtime: none.

### Step 2 — Rehearse offline

Before PR 2, in a scratch directory (not committed): `kustomize build` the new
`ceph-csi-rbd` overlay, diff its `StorageClass` against the captured live one
(`diff` on the `parameters`, `provisioner`, `reclaimPolicy`,
`allowVolumeExpansion`, `volumeBindingMode`, `mountOptions`, annotations), and
check that every Secret reference in the StorageClass names
`ceph-csi-rbd-credentials` in `ceph-csi-rbd`. A non-empty parameter diff is a
stop.

**Result (done, 2026-11-28):**

- `kustomize build clusters/k8s-prod/apps/ceph-csi-rbd/resources` and
  `kustomize build clusters/k8s-prod` both succeed.
- The rendered `StorageClass` was compared field by field with the live values
  captured from the cluster (provisioner, reclaimPolicy, allowVolumeExpansion,
  volumeBindingMode, default-class annotation, all 12 parameters including the
  four secret name/namespace pairs): **no difference**, and no extra top-level
  fields (no `mountOptions`).
- `Driver`, `CephConnection` and `ClientProfile` were checked against the v1.1.0
  `install.yaml` CRD schemas: required fields present (`CephConnection`
  `spec.monitors`, `ClientProfile` `spec.cephConnectionRef`), all property names
  and types valid, namespaced scope. The `OperatorConfig` is not used.
- Image pinning: `Driver.spec.imageSet.name` references ConfigMap `rbd-images`
  in the Driver's namespace, with key `plugin` set to
  `quay.io/cephcsi/cephcsi:v3.18.2`. The v1.1.0 sidecar defaults
  (`defaults.go`) are csi-provisioner v6.3.0, csi-resizer v2.2.1,
  csi-snapshotter v8.6.0, csi-attacher v4.13.0 and csi-node-driver-registrar
  v2.18.0, equal to the chart 3.18.2 versions, so they are not overridden.
- Not rehearsable offline, still **unverified**: that Argo accepts the
  cross-namespace sync, the prune order, the `CSIDriver` handover and the
  `status.phase` values.

### Step 3 — PR 2: switch `ceph-csi-rbd` from chart to operator CRs

Repo: change `base/ceph-csi-rbd/application.yaml` from the Helm source to
`repoURL: https://github.com/fam-melcher/kairos-gitops`, `targetRevision: HEAD`
and `path: clusters/k8s-prod/apps/ceph-csi-rbd/resources`, containing
`kustomization.yaml`, `driver.yaml` (`Driver` `rbd.csi.ceph.com` in
`ceph-csi-operator-system`, `controllerPlugin.replicas: 3`,
`imageSet.name: rbd-images`), `imageset.yaml` (ConfigMap `rbd-images`, `plugin:
quay.io/cephcsi/cephcsi:v3.18.2`), `cephconnection.yaml` (`mimir`),
`clientprofile.yaml` (name = fsid, `cephConnectionRef.name: mimir`) and
`storageclass.yaml` (`standard-rwo`, cluster-scoped). Delete
`helm-values-patch.yaml`; `version-patch.yaml` now carries `path` and
`targetRevision`. The pods to verify are in `ceph-csi-operator-system`, not
`ceph-csi-rbd` (see "Namespace design"). Keep
`CreateNamespace=true` and the privileged `managedNamespaceMetadata`. The
mechanism for the per-cluster path follows ADR 0007 (`source.path` in the
overlay patch, as with `metallb-config`). Remove the chart-specific Renovate
manager in PR 3, not here, so this PR is only the cutover.

Merge during the window. What happens, in order:

1. Argo applies the new CRs. The operator reports "Desired name already in use
   by a different CSI Driver" and creates no workload (the guard above); this
   is the intended no-overlap behaviour.
2. Argo prunes the chart's resources: Deployment `csi-rbdplugin-provisioner`,
   DaemonSet `csi-rbdplugin`, the chart's ConfigMaps, RBAC, Services, **the
   `CSIDriver`** and **the `StorageClass`**. Pruning the StorageClass does not
   touch existing PVs. Existing mounts on nodes keep working because they are
   kernel RBD mappings.
3. The operator retries, finds no conflicting `CSIDriver`, creates its own
   (with the ownerref annotation), the `ceph-csi-config` ConfigMap and the
   controller and node plugins. Argo's apply of the new `StorageClass` lands
   (same object name as the pruned one; if Argo orders prune after apply, the
   apply either no-ops on the identical object or the prune removes it and the
   next self-heal recreates it. **Unverified** which; at worst the class is
   absent for one reconcile interval.)

Verify, in this order:

- `ClientProfile` and `CephConnection` `status.phase` Ready (field name from
  the CRD `status.phase`; expected value **unverified**).
- `kubectl -n ceph-csi-operator-system get pods`: `rbd.csi.ceph.com-ctrlplugin` x3 and
  `rbd.csi.ceph.com-nodeplugin` on each of the three nodes, all Ready (names
  per upstream's "Verify Installation" output).
- `kubectl get csidriver rbd.csi.ceph.com -o yaml` carries
  `csi.ceph.io/ownerref`.
- ConfigMap `ceph-csi-config` in `ceph-csi-operator-system` contains the fsid and monitor.
- Keycloak is still Running with no restart; `kubectl get pv` still Bound; the
  Keycloak login page answers.
- **Provisioning test:** a throwaway 1 Gi PVC in a scratch namespace with
  `standard-rwo`, a pod that writes to it, then delete both. This proves
  controller, node plugin and credentials. (An existing-PV test needs a pod
  that attaches the old image; the safest proof for the Keycloak PV is a
  controlled CNPG switchover, step 4.)
- The `volumeHandle` of the existing PV resolves: look in the nodeplugin and
  ctrlplugin logs for the first NodeStage/Expand against it after step 4 and for
  absence of `failed to get cluster` or `no monitors` errors.

Rollback for step 3: revert PR 2. Argo prunes the Driver and the CRs; the
operator removes its workloads and its `CSIDriver` (cluster-scoped objects
cannot carry namespaced owner references, so the operator tracks ownership by
annotation; whether it **deletes** its `CSIDriver` on `Driver` deletion is
**unverified**: if not, delete it by hand before the chart re-applies,
otherwise the chart's apply meets an object it did not create). Argo then
re-installs the chart at `3.18.2`, which matches what was captured in step 0.
The chart's own pre-existing Secret reference is unchanged.

Keycloak downtime: none while the pod keeps running. If the pod restarts (node
failure, eviction) before the node plugin on its node is Ready, the pod stays
`ContainerCreating` until it is, upstream's own stated limitation.

### Step 4 — Prove the Keycloak PV on the new driver

Still in the window. The point is to show that a pod can start on the existing
PV with the operator-managed driver, so a problem shows up now, not at the next
reschedule:

- Preferred: CNPG switchover or a controlled `kubectl delete pod` of
  `cnpg-keycloak-1`. With a single instance this is a database restart, so
  expect **Keycloak unavailable for about the CNPG restart time plus RBD
  detach/attach** (an estimate of 1 to 3 minutes; **unverified**, not
  measured). Do this only if step 0 produced a good backup.
- Confirm in the node plugin log that NodeStage succeeded for the PV and that
  the pod is Running with the same data.
- If the pod hangs in `ContainerCreating`, inspect `kubectl describe pod` for
  `failed to find the secret` (immutable Secret reference wrong) or a
  clusterID/monitor error (ClientProfile name wrong) and fix the manifests;
  the PV and the data are untouched.

Rollback for step 4: as step 3 (revert PR 2). The image on mimir is untouched
in either direction; the only state that moves is the kubelet mount.

### Step 5 — PR 3: clean up

Repo: remove the `ceph-csi-rbd` Helm manager from `.github/renovate.json5`;
update ADR 0010 `Status:` to `Superseded by 0020` with a pointer; flip this
ADR to **Accepted**; update docs that mention the chart
(`docs/` and base comments). Keep the Secret creation instructions: the Secret
still is not in git, and **still has to stay in `ceph-csi-rbd`** for as long as
the old PV exists.

Rollback: revert PR 3 (documentation and tooling only).

### What not to do

- Do not delete the `ceph-csi-rbd` namespace or the Secret at any point.
- Do not change the ClientProfile name, and do not use a "friendly" name: it
  has to equal the fsid.
- Do not run the old chart and a `Driver` together.
- Do not merge PR 2 in the same window as an OS upgrade round or a Keycloak
  change.

## Consequences

- The deployment mechanism is the one upstream supports and tests; the chart's
  removal in v3.19 no longer matters.
- Three new kinds of object appear in git (`Driver`, `CephConnection`,
  `ClientProfile`), all small and validated by their CRDs, replacing a
  multi-line values string.
- The credentials Secret stays out-of-band and, for now, in
  `ceph-csi-rbd`. A future move to a different namespace is possible only after
  the Keycloak PV is recreated (backup, restore into a new PVC).
- Two Applications and a second namespace to look after, plus an extra
  controller Deployment in the cluster.
- The driver image will be v3.18.1 until the operator or an image set moves it.
  Renovate will propose operator bumps (v1.1.x, which carry the ceph-csi bump),
  not ceph-csi bumps.
- A brief window where new volumes, mounts and pod restarts cannot happen, as
  quoted from upstream above.
- The operator brings NetworkPolicies of its own for the operator and
  controller pods; k3s ships a network-policy controller, but whether our CNI
  config enforces it is **unverified**. The node plugin is `hostNetwork` and
  exempt.

## Open questions

1. Is there a Keycloak database backup (CNPG `Backup` or object store), or do
   we take a one-off `rbd export` from mimir? Required before step 4.
2. A dedicated `AppProject` for the operator (ADR 0013) or `default`? The
   operator installs cluster-wide CRDs and ClusterRoles, which is what
   `kairos-operator` got a project for. The cluster-scoped kind list for
   v1.1.0 `install.yaml` needs to be measured by rendering it.
3. Should we pin the driver image to 3.18.2 with an `imageSet` ConfigMap, or
   accept 3.18.1 until the next operator release? Trade-off: one more object in
   the repo versus a patch-level difference.
4. Is the unverified behaviour real: does the operator delete its `CSIDriver`
   when the `Driver` goes away, and does Argo's prune order around the same-name
   StorageClass behave as described? Both are rehearsed only by doing it. A
   throwaway kind or k3d cluster outside this repo would settle them before the
   production window (there is no dev cluster).
5. Does the Argo CD version installed here (`base/argocd`) handle `directory`
   `include` plus `ServerSideApply` for a git directory source as the plan
   assumes, with `Replace`-free syncs on the 17.6k-line manifest?
6. Reef EOL: when does upstream Ceph stop maintaining 18.2, and is a mimir
   upgrade to Squid on the roadmap? It does not block this ADR, but ceph-csi
   v3.18's tested set is partly newer (Rook v1.19.9 in CI, per the release
   notes) and a Squid upgrade should come with its own plan.
7. Whether NetworkPolicy enforcement on k3s (kube-router, if enabled) could
   block the operator's own policies in a way that matters for the csi-addons
   or snapshot-metadata paths: not relevant while `deployCsiAddons` is off and
   `snapshotPolicy` is `none`, but worth a look if either is ever turned on.

## Sources

- <https://github.com/ceph/ceph-csi/releases/tag/v3.18.0> (deprecation text)
- <https://github.com/ceph/ceph-csi-operator/releases/tag/v1.1.0>
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/docs/migration.md>
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/docs/kubernetes-installation.md>
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/docs/installation.md>
- <https://github.com/ceph/ceph-csi-operator/tree/v1.1.0/deploy/all-in-one>
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/internal/controller/driver_controller.go>
  (`LoadAndValidateDesiredState`, `reconcileK8sCsiDriver`)
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/internal/controller/clientprofile_controller.go>
- <https://github.com/ceph/ceph-csi-operator/blob/v1.1.0/api/v1/driver_types.go>
- <https://ceph.github.io/ceph-csi-operator/index.yaml> (Helm repo index)
- <https://github.com/ceph/ceph-csi/blob/v3.18.2/README.md> (support matrix)
- <https://github.com/ceph/ceph-csi/tree/v3.18.2/charts/ceph-csi-rbd/templates/csidriver-crd.yaml>

## Outcome (2026-11-28)

- Step 1 (#67): the operator v1.1.0 runs idle in `ceph-csi-operator-system`.
- Step 3 (#68, merged 21:20:12 UTC):
  - About 40 s after Argo CD synced, the chart's pods were gone. The
    operator's three `ctrlplugin` pods (5/5) and one `nodeplugin` per node
    (2/2) were Ready.
  - The `CSIDriver` `rbd.csi.ceph.com` carries the operator's
    `csi.ceph.io/ownerref`.
  - The images are cephcsi v3.18.2 (the imageSet pin) and the same sidecar
    versions as the chart.
  - `ceph-csi-config` holds the fsid and the mimir monitor.
  - The StorageClass `standard-rwo` was never deleted: Argo CD kept the
    identical object.
- Provisioning: a throwaway 1 Gi PVC bound within seconds, and its pod wrote
  and read back through `/dev/rbd0`. Deleting it removed the RBD image, with
  nothing left in the trash.
- Step 4: `cnpg-keycloak-1` was deleted once.
  - CNPG's smart shutdown took 180 s, while Keycloak stayed connected.
  - The new pod started on another node, with its existing PV staged by the
    operator's node plugin, and was Ready after 205 s.
  - CNPG reported healthy, and Keycloak's discovery endpoint answered 200
    throughout.
  - The node plugin logs `All attempts fail: #1: failed to find device`
    before each map. That is ceph-csi looking for an existing mapping, and it
    is harmless: the map, stage and publish followed.
- Safety nets taken before the cutover:
  - RBD snapshots `pre-csi-operator-20261128` and
    `pre-csi-cutover-20261128T2119` of the Keycloak image;
  - `pg_dump`s;
  - captures of the PV, StorageClass and CSIDriver.
- Step 5:
  - Renovate's Helm-chart manager is replaced by one that tracks the pinned
    cephcsi image.
  - ADR 0010 is superseded.

