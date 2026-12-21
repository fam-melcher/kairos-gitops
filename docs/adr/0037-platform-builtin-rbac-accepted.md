# 0037 — Platform built-in RBAC: accepted and watched

- Status: Accepted
- Date: 2026-12-21

## Context

A Kubescape scan of k3s v1.37.3 reports 302 RBAC failures across 19 controls,
counted as distinct (control, subject) pairs, where a subject is kind,
namespace and name. 122 of these pairs belong to 55 subjects that are not
ours: they belong to Kubernetes itself or to k3s. The newest,
`kube-system/storage-version-migrator-controller`, came with the 1.37 upgrade:
Kubernetes made `StorageVersionMigrator` generally available in 1.37 (locked
on), and its role comes from the bootstrap policy in
`bootstrappolicy/controller_policy.go`.

This ADR covers only these 55 subjects. Third-party operators, Cilium and
`kube-vip`, our own admin group and the NodeOp accounts each get their own
review.

## Decision

### The 55 subjects

48 kube-controller-manager controller ServiceAccounts in `kube-system`. k3s
runs kube-controller-manager with `use-service-account-credentials=true`, so
each controller has its own ServiceAccount. Their roles and bindings are API
server bootstrap policy, reconciled at every start.

- 39 running controllers. Their ServiceAccount exists, and the breadth is
  their job: the garbage collector deletes any kind, the namespace controller
  deletes everything in a namespace, and the storage version migrator lists
  and patches every resource.
- 9 dormant subjects: `bootstrap-signer`, `cloud-provider`,
  `kube-controller-manager`, `kube-dns`, `kube-scheduler`,
  `leader-election-controller`, `route-controller`,
  `selinux-warning-controller` and `service-controller`. They have a
  bootstrap binding but no ServiceAccount object. For six of them,
  kube-controller-manager creates a controller's ServiceAccount only when it
  starts that controller. The other three (`kube-controller-manager`,
  `kube-scheduler` and the legacy `kube-dns`) are bindings for components that
  k3s does not run as pods. Checked live: `bootstrap-signer`, `cloud-provider`,
  `route-controller` and `service-controller` are NotFound.
  - No token exists for them. Minting one needs create rights on
    ServiceAccounts in `kube-system`, which is already admin-level.
  - Disabling the controllers (`--controllers=-x`) would change nothing; the
    API server creates the bindings anyway.
  - If one of these ServiceAccounts ever appears, a controller was switched on.

Two control-plane component Users, also bootstrap policy:
`system:kube-controller-manager` and `system:kube-scheduler`.

`Group system:masters`. The API server authorises this group with a
hard-coded check that runs before RBAC, so the `cluster-admin` binding is
decoration. Removing the binding would change nothing, and these findings
cannot be fixed in RBAC at all. The real control is who holds a client
certificate with `O=system:masters`:

- the admin kubeconfig `/etc/rancher/k3s/k3s.yaml`, our break-glass path.
  Checked live: mode 600, `root:root` on all three nodes;
- the client CA key `/var/lib/rancher/k3s/server/tls/client-ca.key`. Checked
  live: mode 600 on all three nodes;
- root and SSH access on the server nodes.

Client certificates cannot be revoked. Only a CA rotation invalidates them.

Four k3s identities. Their bindings come from k3s' packaged manifests, which
k3s re-applies at start (k3s source at v1.37.3+k3s1):

- `User kube-apiserver`: `manifests/rolebindings.yaml`, ClusterRoleBinding
  `kube-apiserver-kubelet-admin` (kubelet API admin, for logs and exec).
- `User k3s-cloud-controller-manager`: `manifests/ccm.yaml`,
  ClusterRoleBindings `k3s-cloud-controller-manager` and
  `k3s-cloud-controller-manager-auth-delegator`, RoleBinding
  `kube-system/k3s-cloud-controller-manager-authentication-reader`.
- `ServiceAccount kube-system/metrics-server`: `manifests/metrics-server/`,
  ClusterRoleBindings `metrics-server:system:auth-delegator` and
  `system:metrics-server`, RoleBinding
  `kube-system/metrics-server-auth-reader`. Used on purpose (ADR 0032); it
  fails only C-0053.
- `ServiceAccount kube-system/coredns`: `manifests/coredns.yaml`,
  ClusterRoleBinding `system:coredns`. That binding carries the
  `rbac-defaults` label, but k3s applies it. Anyone can copy the label, so it
  is a heuristic, not proof of origin.

48 + 2 + 1 + 4 = 55.

### What "can't reduce" means

These permissions can be cut only by opting out of upstream reconciliation
(`rbac.authorization.kubernetes.io/autoupdate: "false"`) or by disabling a
k3s add-on. The first is documented, but then we own these roles, and
controllers break when an upgrade needs new permissions. The
second applies only to metrics-server and coredns, which we use. So we do not
cut them. We accept them and watch them.

### How they are watched

- One exception entry per control, `platform-builtin-rbac-<control>`, listing
  only the subjects that fail that control today. A subject that gains a new
  kind of permission fails a control it is not excepted for, so the change
  shows up. This matches the other per-control entries
  (`security-context-c0211`, `accepted-gaps-c0013`, `accepted-gaps-c0017`).
- Subjects are listed by exact name, never by pattern. A subject added by a
  future version shows up as an ordinary failure. That is how
  `storage-version-migrator-controller` was found.
- Exceptions match a subject, not a binding. A later binding of ours to one
  of these subjects would be hidden. The runbook check "Checks the exceptions
  cannot do" lists every non-default binding that names one of the 55
  subjects, apart from the seven k3s bindings above, and must print nothing.
- After every scan, and always after a k3s upgrade (patch or minor), the
  runbook comparison lists failing pairs that are not excepted (new) and
  excepted pairs that no longer appear (stale). A new pair is added only after
  reading its role in the Kubernetes or k3s source for that version.
- Limit: growth inside a control a subject already fails stays hidden. If the
  garbage collector gains one more secret-reading rule, C-0015 is already
  failed and excepted for it, so nothing changes in the scan.

### Per-entry subject list

ServiceAccounts are in `kube-system`. `User k3s-cloud-controller-manager`
also has namespace `kube-system`; `Group system:masters`, `User kube-apiserver`
and the two component Users have no namespace.

- `platform-builtin-rbac-c0002` (C-0002, 1): Group system:masters.
- `platform-builtin-rbac-c0007` (C-0007, 20): Group system:masters, cronjob-controller, daemon-set-controller, deployment-controller, device-taint-eviction-controller, generic-garbage-collector, job-controller, legacy-service-account-token-cleaner, namespace-controller, node-controller, persistent-volume-binder, pod-garbage-collector, replicaset-controller, replication-controller, statefulset-controller, token-cleaner, ttl-after-finished-controller, User system:kube-controller-manager, User system:kube-scheduler, User k3s-cloud-controller-manager.
- `platform-builtin-rbac-c0015` (C-0015, 8): Group system:masters, bootstrap-signer, generic-garbage-collector, namespace-controller, resourcequota-controller, storage-version-migrator-controller, token-cleaner, User system:kube-controller-manager.
- `platform-builtin-rbac-c0031` (C-0031, 3): Group system:masters, generic-garbage-collector, namespace-controller.
- `platform-builtin-rbac-c0035` (C-0035, 1): Group system:masters.
- `platform-builtin-rbac-c0037` (C-0037, 4): Group system:masters, generic-garbage-collector, root-ca-cert-publisher, storage-version-migrator-controller.
- `platform-builtin-rbac-c0053` (C-0053, 50): attachdetach-controller, bootstrap-signer, certificate-controller, cloud-provider, clusterrole-aggregation-controller, coredns, cronjob-controller, daemon-set-controller, deployment-controller, device-taint-eviction-controller, disruption-controller, endpoint-controller, endpointslice-controller, endpointslicemirroring-controller, ephemeral-volume-controller, expand-controller, generic-garbage-collector, horizontal-pod-autoscaler, job-controller, kube-apiserver-serving-clustertrustbundle-publisher, kube-controller-manager, kube-dns, kube-scheduler, leader-election-controller, legacy-service-account-token-cleaner, metrics-server, namespace-controller, node-controller, persistent-volume-binder, pod-garbage-collector, podcertificaterequestcleaner, pv-protection-controller, pvc-protection-controller, replicaset-controller, replication-controller, resource-claim-controller, resourcequota-controller, root-ca-cert-publisher, route-controller, selinux-warning-controller, service-account-controller, service-cidrs-controller, service-controller, statefulset-controller, storage-version-migrator-controller, token-cleaner, ttl-after-finished-controller, ttl-controller, validatingadmissionpolicy-status-controller, volumeattributesclass-protection-controller.
- `platform-builtin-rbac-c0063` (C-0063, 1): Group system:masters.
- `platform-builtin-rbac-c0065` (C-0065, 1): Group system:masters.
- `platform-builtin-rbac-c0185` (C-0185, 1): Group system:masters.
- `platform-builtin-rbac-c0186` (C-0186, 8): Group system:masters, bootstrap-signer, generic-garbage-collector, namespace-controller, resourcequota-controller, storage-version-migrator-controller, token-cleaner, User system:kube-controller-manager.
- `platform-builtin-rbac-c0187` (C-0187, 1): Group system:masters.
- `platform-builtin-rbac-c0188` (C-0188, 7): Group system:masters, daemon-set-controller, job-controller, persistent-volume-binder, replicaset-controller, replication-controller, statefulset-controller.
- `platform-builtin-rbac-c0191` (C-0191, 2): Group system:masters, clusterrole-aggregation-controller.
- `platform-builtin-rbac-c0278` (C-0278, 2): Group system:masters, persistent-volume-binder.
- `platform-builtin-rbac-c0279` (C-0279, 4): Group system:masters, generic-garbage-collector, namespace-controller, User kube-apiserver.
- `platform-builtin-rbac-c0280` (C-0280, 3): Group system:masters, certificate-controller, generic-garbage-collector.
- `platform-builtin-rbac-c0281` (C-0281, 3): Group system:masters, generic-garbage-collector, namespace-controller.
- `platform-builtin-rbac-c0282` (C-0282, 2): Group system:masters, User system:kube-controller-manager.

## Consequences

- The scan shows these 122 pairs as passed with exceptions, not as fixed.
  The ADR and the exception file are the record.
- A new subject, a new control for a known subject, or a stale entry shows up
  in the post-scan comparison. Growth within an already failing control does
  not; that is the accepted limit.
- Removing `system:masters` from the picture is not possible in RBAC. Access
  to the admin kubeconfig, the client CA key and the server nodes is the
  control, and a leaked client certificate is only undone by a CA rotation.
- Each k3s upgrade needs the comparison run, because k3s and Kubernetes can
  add controllers and roles.
