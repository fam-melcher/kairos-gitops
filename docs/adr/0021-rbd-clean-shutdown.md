# 0021 — Unmount and unmap RBD volumes at shutdown, installed by a persistent `NodeOp`

- Status: Accepted
- Date: 2026-11-28

## Context

A node that reboots while a Ceph RBD volume (ceph-csi, kernel `rbd` client,
ext4) is still mapped takes about 8.5 minutes to shut down. A node with no
mapped volume takes about 1 minute; firmware POST is 18 seconds. The
correlation held in two separate upgrade rounds. The last journal lines before
the journal stops show systemd unmounting
`/var/lib/kubelet/plugins/kubernetes.io/csi/rbd.csi.ceph.com/...`.

The kairos-operator drains the node and then reboots it. It does not wait for
the CSI detach: upstream's `drainOptions` are `deleteEmptyDirData`, `enabled`,
`force`, `gracePeriodSeconds`, `ignoreDaemonSets` and `timeoutSeconds`, and
nothing there waits for `VolumeAttachment` objects. The volume is therefore
still mapped and mounted when the reboot starts.

Hypothesis, not proven: the kubelet CSI mounts are not ordered as network
filesystems, so the network goes down before the RBD filesystem is unmounted
and the device unmapped, and the kernel blocks on Ceph until a timeout.

## Decision

Install a systemd unit on every Kairos node that does the unmount and unmap
itself, at shutdown, while the network is still up.

`rbd-clean-shutdown.service` is `Type=oneshot`, `RemainAfterExit=yes`,
`ExecStart=/bin/true`, with `ExecStop=/etc/rbd-clean-shutdown.sh`,
`After=network-online.target network.target`, `Wants=network-online.target`,
`Before=k3s.service k3s-agent.service kubepods.slice` and `TimeoutStopSec=90`.
The unit exists for its stop: systemd stops units in the reverse of start
order, so the script runs after k3s and the pods have stopped and before the
network is torn down. Both k3s unit names are listed; the one not present on a
node is ignored.

`kubepods.slice` matters because `k3s.service` has `KillMode=process`: stopping
it does not stop the containers. The kubelet uses the systemd cgroup driver, so
each pod runs as a systemd scope (`cri-containerd-*.scope`) under
`kubepods.slice`, and the containers stop only when systemd stops that slice,
which waits for its child scopes. Ordering this unit before the slice means its
stop runs once no container holds the RBD mount, so a plain `umount` works. The
kubelet creates the slice at runtime; systemd applies a `Before=` on a unit
that is loaded after the one declaring it. `systemd-networkd-wait-online` is
enabled on the nodes, so `network-online.target` is meaningful.

The script, POSIX sh, reading only `/proc/self/mountinfo`:

1. unmounts every mount whose source is `/dev/rbd*`, deepest mount point
   first; `umount`, then `umount -l` if that fails;
2. writes each id in `/sys/bus/rbd/devices` to `remove_single_major` (else
   `remove`), retrying with `"<id> force"`;
3. logs each step with its duration to the journal;
4. always exits 0. `TimeoutStopSec=90` bounds the whole unit, so it cannot
   become the hang it is meant to remove.

It does not use the `rbd` CLI, which is not on the host.

Delivery follows ADR 0019. A persistent, self-guarding `NodeOp`
(`clusters/k8s-prod/node-ops/rbd-clean-shutdown.yaml`, ADR 0016) writes a yip
cloud-config to `/oem/91-rbd-clean-shutdown.yaml`. The preflight skips a node
whose file carries the `# rbd-clean-shutdown v1` marker and fails a node whose
file exists without it, rather than overwrite it.

The cloud-config uses the `initramfs` stage, like `/oem/90-k3s-oidc.yaml`.
Kairos documents it as running before the switch to the real root, but
chrooted into the target root once the immutable rootfs is set up, so files
written under `/etc` are the ones systemd reads
(kairos-docs, `docs/architecture/cloud-init.md`, "Stages"). The unit is enabled
by `ln -sf` into `multi-user.target.wants` in a `commands:` entry. yip does
have `systemctl: enable:` (mudler/yip README), but it is not established
that it works in `initramfs`, before systemd runs, so the symlink is made
explicitly.

It covers every reboot of the node, not only upgrade rounds, because it is a
property of the node's shutdown, not of the operator's reboot path.

The manifest passes `nodeop_common.check_bounded` by mode 3: no hostname, so
the selector must be a `NodeOp` with `spec.preflight` (present), and
`concurrency: 1`, `stopOnFailure: true` (both set); there is no
`matchExpressions` and no `force`. At most one node is cordoned, drained and
rebooted at a time, and a node already at v1 is skipped.

## Validation (2026-11-28)

The cause is confirmed in kairos-operator v0.4.0's source: `drainNode`
(`internal/controller/nodeop_controller.go`) posts an eviction for each Pod
and returns at once, skipping Pods already terminating. Unlike `kubectl
drain`, it never waits for an evicted Pod to be gone. A CNPG instance takes
up to `smartShutdownTimeout` (180 s) to stop while clients are connected, so
the reboot starts while PostgreSQL is still running on its RBD volume.

Reproduced with a temporary hostname-bound no-op `NodeOp` with
`rebootOnSuccess`, on the node holding the Keycloak database while Keycloak
ran on another node:

- At the reboot, the database Pod was still `Running` with a deletion
  timestamp, and `rbd0` was mapped. This is the same state that took about
  8.5 minutes in three earlier rounds.
- With this unit active, the previous boot's journal shows `umount ...
  rbd.csi.ceph.com/...`, `unmap rbd0 ok in 0s`, `done in 0s`, all at the
  moment of shutdown.
- Shutdown to the next kernel took 22 s, 17.5 s of it firmware.
- PostgreSQL restarted with `database system was shut down at ...`, a
  clean stop with no crash recovery: systemd stopped the Pod scopes before
  the unit ran.

Two control runs showed that a reboot with no RBD device still mapped is
fast with or without the unit. One was a run where the database had no
clients, and one a manual drain that waited for the Pod to go.

From kairos-operator v0.5.0 (2026-12-28 note): this supersedes the v0.4.0 drain
behaviour described in Context and Validation. The drain now waits for evicted
Pods to finish terminating, bounded by `drainOptions.timeoutSeconds` (default
5 minutes). It still does not wait for the CSI detach (`VolumeAttachment`).
`rbd-clean-shutdown` therefore stays: it also covers that gap, any reboot
without a drain, and a drain that times out. Not yet re-validated on v0.5.

## Consequences

- One more reboot per node, one node at a time, to activate the unit.
- Validation is the next reboot of a node that holds a volume: expect about
  1 minute, and `rbd-clean-shutdown:` lines in the previous boot's journal. If
  it still takes 8 minutes, the hypothesis or the ordering is wrong.
- This is a backstop. The root fix is upstream: the kairos-operator should wait
  for `VolumeAttachment` objects of the drained node to go before rebooting.
  That request should be filed; this unit stays useful for reboots the operator
  does not drive.
- Known doubts: `network-online.target` only blocks if a wait-online service
  is enabled on the image; `network.target` would be a stronger anchor. If the
  pods' containers are still running when k3s stops (`KillMode=process`), a
  plain `umount` can fail with EBUSY, and the lazy unmount then leaves the
  unmap to fail until the processes die; the forced unmap is the last resort.
- A config change means a new object name and file (ADR 0016); the marker
  version only guards against overwriting a foreign file.
