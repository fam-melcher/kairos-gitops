# 0022 — Disable k3s' packaged `local-storage` add-on, by a persistent `NodeOp`

- Status: Accepted
- Date: 2026-11-28

## Context

The cluster has two default StorageClasses:

- `local-path` (`rancher.io/local-path`), from k3s' packaged add-on
  `local-storage` (`/var/lib/rancher/k3s/server/manifests/local-storage.yaml`,
  Addon `kube-system/local-storage`, Deployment `local-path-provisioner`);
- `standard-rwo` (ceph-csi RBD), the one actually used.

No PV uses `local-path`. With two defaults, a PVC without a class gets
whichever the API server picks, so the state is ambiguous today. It gets
worse at the ceph-csi cutover (ADR 0020), which briefly deletes and recreates
`standard-rwo`: for that window `local-path` is the only default, and an
unclassed PVC created then lands on a node-local disk and is pinned to that
node.

k3s re-applies its packaged manifests on every start, so removing the
annotation or the StorageClass by hand is reverted.

## Decision

Disable the component in k3s. A drop-in
`/etc/rancher/k3s/config.yaml.d/95-disable-local-storage.yaml` containing

```yaml
disable+:
  - local-storage
```

is written from the `/oem` file `92-k3s-disable-local-storage.yaml` in the
`initramfs` stage, like the OIDC drop-in. `disable+` appends rather than
replaces (k3s "Value Merge Behavior"); no other file sets `disable` today, and
any later one must also use `+` or it overwrites this value.

k3s documents that disabled add-ons are removed: "Disabled AddOns are actively
uninstalled from the cluster, and the source files deleted from the `manifests`
directory." So the Addon, the Deployment and the StorageClass go away on the
restart; nothing is deleted by hand.

The persistent `NodeOp` `k3s-disable-local-storage` (ADR 0016) targets every
`kairos.io/managed` node, one at a time, with cordon and drain. It reboots each
node, because k3s reads `config.yaml.d` only at start. The preflight skips a
node whose file carries the marker line `# k3s-disable-local-storage v1` and
fails on a file without it. A newly joined node gets the file automatically.

## Consequences

- One reboot per node, rolling, once.
- `standard-rwo` becomes the only default; unclassed PVCs are safe during the
  ceph-csi cutover.
- The add-on is removed when the first server restarts with the flag; the
  objects are cluster-wide, so the rest of the rolling reboot is a no-op for
  them.
- Out of scope: fresh installs through `kairos-configs`. A node installed from
  scratch gets the drop-in from this `NodeOp` after it joins, so it runs one
  window with `local-storage` enabled. Baking it into the install config is
  separate work.
