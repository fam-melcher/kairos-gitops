# 0019 — An ephemeral `/usr/libexec`, applied by a persistent `NodeOp`

- Status: Accepted
- Date: 2026-11-28

## Context

Since Kairos v4.4, `/usr/libexec` is no longer persisted and `/usr` is a
read-only image. The kubelet on every node now logs
`Error initializing dynamic plugin prober ... mkdir /usr/libexec/kubernetes:
read-only file system`: its flexvolume plugin directory defaults to
`/usr/libexec/kubernetes/kubelet-plugins/volume/exec`, and it cannot create it.

Upstream documents a fix for nodes that are already installed
(`examples/cloud-configs/ephemeral-usr-libexec.yaml` in kairos): a file in
`/oem` that sets `CUSTOM_EPHEMERAL_MOUNTS: "/usr/libexec"`, which makes the
directory a tmpfs-backed overlay, writable and discarded at reboot. None of the
three nodes had `/oem/10_user_custom_mounts.yaml`.

## Decision

Add `clusters/k8s-prod/node-ops/usr-libexec-ephemeral.yaml`, a persistent,
self-guarding `NodeOp` (ADR 0016) that writes upstream's file to
`/oem/10_user_custom_mounts.yaml` and reboots. It selects `kairos.io/managed:
"true"`, so every Kairos node is covered, not only the control plane.

Upstream offers two options. This is the ephemeral one, rather than pointing
the kubelet at another directory, because it also covers anything else that
expects a writable `/usr/libexec`, not only the kubelet.

The preflight makes it idempotent and safe:

- file present with `CUSTOM_EPHEMERAL_MOUNTS` set to `/usr/libexec`, quoted or
  unquoted: node skipped,
  no cordon, drain or reboot;
- file present with any other content: the preflight exits non-zero and the
  node fails. The `NodeOp` never overwrites a custom mounts file an operator
  wrote; `stopOnFailure` halts the round until a person decides;
- file absent: write it.

## Consequences

- One reboot per node, one node at a time (`concurrency: 1`, cordon and drain).
- A node that joins later is reached within about five minutes (ADR 0016), with
  no change in this repository.
- Nodes installed from `kairos-configs` do not need this object to be in their
  profile: it only affects running nodes. kairos-configs sets
  `install.ephemeral_mounts` at install, and the preflight accepts the unquoted
  line that kairos-agent writes, so such a node is skipped without a reboot.
- Known limitation: this `NodeOp` and the persistent upgrade round (ADR 0018)
  are separate objects, each with its own `concurrency: 1`. On a freshly joined
  node both may act, and the node can be drained and rebooted twice, possibly
  at the same time as another node's operation.
- As with the OIDC `NodeOp`, a spec-only edit never re-runs on nodes already
  recorded in `status.nodeStatuses`; a changed file needs a new object name.
