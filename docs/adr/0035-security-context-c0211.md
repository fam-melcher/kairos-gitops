# 0035 — Security context: C-0211 excepted, C-0013 and C-0017 as the guard

- Status: Accepted
- Date: 2026-12-21

## Context

Kubescape control C-0211 ("Apply Security Context to Your Pods and
Containers") fails all 105 workloads checked. Two of its rules fail every
workload whatever we harden:

- `set-seLinuxOptions` passes for any present value, even an empty one
  (`seLinuxOptions: {}`). SELinux is off on all three nodes
  (`node_selinux_enabled == 0`), so the field has no effect here.
- `set-fsgroupchangepolicy-value` wants `fsGroupChangePolicy` on every pod.

The other fields C-0211 looks at are already covered. Pod Security Admission
at `restricted` (ADR 0025) enforces non-root UID, seccomp, no privilege
escalation, dropped capabilities and no privileged containers in every
non-privileged namespace. In the privileged namespaces the same properties
stay visible through their own controls (C-0057, C-0016, C-0046 and others).
The two remaining fields worth having, `runAsGroup` and
`readOnlyRootFilesystem`, are reported per workload by C-0013 (non-root
containers, including `runAsGroup` unset or 0) and C-0017 (immutable
container filesystem), which are already in the scan.

## Decision

### What we do not set

- No `seLinuxOptions`. Setting `seLinuxOptions: {}` on every pod would turn
  the control green with one line of YAML, and the value would do nothing.
  That is a bypass of the scanner, not hardening, and we refuse it.
- No `fsGroupChangePolicy` and no `fsGroup`. They only matter for pods that
  mount persistent volumes. The target pods mount only `emptyDir`, Secret,
  ConfigMap and projected volumes, so `fsGroup` would change nothing. A
  `fsGroupChangePolicy` without an `fsGroup` is again only for the scanner.

### Exceptions

- C-0211 is excepted per workload in the entry `security-context-c0211`:
  one namespace, kind and name each, generated from a scan. The exception
  file is the record of what is excepted and why.
- The accepted gaps for C-0013 and C-0017 are two separate entries,
  `accepted-gaps-c0013` and `accepted-gaps-c0017`. A workload that has a gap
  in only one control is listed in only that entry, so one control's gap
  never hides a regression in the other.
- C-0013 and C-0017 stay active and are the real guard. A new workload, a
  renamed workload or a removed `securityContext` field shows up there as a
  new failure. Hardened workloads never go into these two entries.

### Hardening that changes behaviour

Only two fields are worth setting, and only where they change what the
process can do or where a plain Helm value makes the existing image user
explicit:

- `readOnlyRootFilesystem: true` for the ARC controller and its listeners,
  keycloak-operator, and the Envoy proxy once a throwaway test proxy has
  run read-only without errors.
- `runAsGroup` where the process group is 0 today (keycloak-operator, 1000),
  or where the image already runs as that group and a plain chart value makes
  it explicit (cert-manager and ARC, 65532).

Each of these is a separate pull request, applied one at a time.

### Writable paths

Writable paths are avoided where possible:

1. Switch the write off first (a JVM flag, a framework setting by
   environment variable).
2. Only if a write cannot be switched off, mount an `emptyDir` with
   `medium: Memory` and a small `sizeLimit` at exactly that path, never at
   all of `/tmp`. Kubernetes cannot mount an `emptyDir` as `noexec`, so the
   path must stay as narrow as possible.

Every writable path that remains is named here:

- ARC controller: the chart hardcodes a disk-backed `emptyDir` at `/tmp`
  and has no values key to change it. Changing it would need a post-render
  patch that Argo CD's Helm source cannot do. It stays only because the
  chart hardcodes it. It is the one accepted writable path, and it is unused
  today: the live pre-check shows the controller writes nothing and the
  `emptyDir` is empty.
- keycloak-operator: no writable directory. It wrote only the JVM perf data
  and the Vert.x file cache. Both are switched off with
  `JAVA_TOOL_OPTIONS=-XX:-UsePerfData`, `QUARKUS_VERTX_CACHING=false` and
  `QUARKUS_VERTX_CLASSPATH_RESOLVING=false`. If the operator turns out to
  need classpath resolving, the fallback is a memory `emptyDir` at
  `/tmp/vertx-cache` with `sizeLimit: 16Mi`, inside the container's memory
  limit, with caching still off.
  Cost: without perf data and `/tmp` the JVM cannot be attached to, so
  `jcmd` and `jstat` no longer work in that container.

### Accepted gaps

These stay in `accepted-gaps-c0013` and/or `accepted-gaps-c0017`, each with a
reason:

- Harbor: the chart (1.20.0) has a single global `containerSecurityContext`
  that applies to every component, including redis, which runs as uid 999.
  It has no per-component key and no way to mount writable paths per
  component. So `readOnlyRootFilesystem` and `runAsGroup` can only be set for
  all components at once, and that has not been tested. Accepted until the
  chart offers per-component settings.
- Keycloak StatefulSet: Quarkus builds at start, and the image is built for
  group 0 (group-writable `/opt/keycloak`). `readOnlyRootFilesystem` and a
  non-zero group both break that.
- argocd: the upstream manifests already set `readOnlyRootFilesystem`.
  `runAsGroup` is unset, but the image group is 999, so the finding is
  scanner-only. Changing it means patching the GitOps controller that
  deploys itself.
- metallb: the namespace is privileged by design (the speaker needs host
  access, ADR 0025), and only C-0013 flags the controller and speaker.
  Hardening them gains little.
- Realm import Job: the Job for the `KeycloakRealmImport`
  `fam-melcher-realm` is generated by the Keycloak operator, not written in
  our manifests, so we have no field to set. It is owned by the
  `KeycloakRealmImport` in git, so deleting it could trigger a new import.
- `harbor-pull-test`: a test namespace, not a service.
- ARC runner pods: bare Pods with generated names, matched by pattern
  (`homelab-(s|m|l)-<id>-runner-<id>`, namespace `arc-runners`). Their
  contents are controlled by the workflows that run in them.
- Namespace `kairos-system`: excepted by namespace, because its workload
  names are generated. This means a future workload added there is hidden in
  C-0211, C-0013 and C-0017. That is acceptable because the namespace is
  privileged by design (upgrades need host access), the generated NodeOp Job
  and pod names cannot be listed one by one, and the controls that matter for
  privileged workloads (C-0057, C-0016) stay active and are not excepted for
  it.

### Evidence

Live pre-check, 2026-12-21. Method: on the node, the overlayfs upperdir of
each container plus every `emptyDir` of the pod. Both record all writes
since the container was created.

- ARC controller and listener: no writes.
- keycloak-operator: wrote only `/tmp/vertx-cache` and
  `/tmp/hsperfdata_keycloak`. Its process group is 0 today; all files it
  uses are owned by uid 1000 and world-readable.
- Envoy proxy: no writes to the root filesystem; the shutdown-manager's own
  `/tmp` `emptyDir` is empty.

### Verification per hardening step

Kept short; the pull request description holds the results.

- Pre-check (live, read-only): record which paths the container wrote since
  it started, whether the process depends on files that only its group can
  read or write, and how each write can be switched off.
- Copy outside prod where it cannot interfere (no shared leader election,
  no reconciliation of prod objects): run it with the exact target security
  context in a throwaway namespace under `restricted`, with its own
  namespaced RBAC, and repeat the write check after a soak. Where a copy is
  unsafe (cert-manager, ARC controller and listener), the render diff and the
  pre-check replace it.
- Post-check (after merge): the render diff shows only the intended change,
  the app is Synced and Healthy, pods are Ready with no restarts after 15
  minutes, the logs show no `read-only file system` or `permission denied`,
  one periodic path is triggered, and a scan shows the workload gone from
  C-0013/C-0017 with no other count changed. Rollback is a revert of the
  pull request.

## Consequences

- C-0211 reports 0 failures with the exceptions applied, but only because
  it is excepted, not because it passes. The ADR and the exception file are
  the honest record.
- C-0013 and C-0017 are the place to look. Their failure count only drops
  when a workload really changes.
- The Envoy proxy change touches the single ingress and gets its own test
  Gateway before the prod proxy is changed.
- `kairos-system` is a blind spot for these three controls. A review of
  that namespace has to be done by hand if its workloads change.
- Without `jcmd` and `jstat`, debugging the keycloak-operator JVM needs a
  temporary revert of the read-only setting.
